import argparse
import os
import threading

import pytest

from claude_sandbox import cli, options, repo_config, sandbox
from claude_sandbox.backends import base
from claude_sandbox.repo_config import NullStore, Store


def parse(argv):
    p = options.build_parser()
    return p, p.parse_args(argv)


@pytest.fixture
def root(tmp_path, monkeypatch):
    """Point every Store at a temp root."""
    monkeypatch.setattr(repo_config, "ROOT", str(tmp_path))
    return str(tmp_path)


def test_store_names_never_collide_and_are_path_safe():
    a, b = repo_config.store_name("o/a-b"), repo_config.store_name("o/a_b")
    assert a != b
    assert "/" not in repo_config.store_name("../../x")


def test_answers_are_remembered_and_keyed(root):
    s = Store("o/r")
    calls = []

    def ask(x):
        calls.append(x)
        return x == "yes"
    assert s.ask("k1", ask, "yes") is True
    assert s.ask("k1", ask, "no") is True       # remembered, not asked
    assert s.ask("k2", ask, "no") is False      # another key: asked
    assert calls == ["yes", "no"]
    assert Store("o/r").remembered("k1") is True  # on disk


def test_null_store_always_asks():
    n, calls = NullStore(), []
    n.ask("k", lambda: calls.append(1) or True)
    n.ask("k", lambda: calls.append(1) or True)
    assert len(calls) == 2


def launch(*argv, commit_now=True):
    """open_store as main() does it, then (by default) a launch that worked."""
    p, args = parse(["o/r", *argv])
    args.repo = "o/r"
    cli.open_store(p, args, ["o/r", *argv])
    if commit_now and args.store:
        args.store.commit()
    return args


def saved():
    return Store("o/r").flags()


def test_saved_flags_apply_and_command_line_wins(root):
    launch("--nesting", "--model", "opus", "--tmux")
    assert saved() == {"nesting": True, "model": "opus", "tmux": True}
    args = launch("--model", "haiku")
    assert args.nesting and args.tmux       # remembered
    assert args.model == "haiku"            # command line wins
    assert saved()["model"] == "haiku"


@pytest.mark.parametrize("flag, dest, first, then", [
    ("--model", "model", "opus", options.DEFAULT_MODEL),
    ("--disk-size", "disk_size", "60GiB", options.DEFAULT_DISK_SIZE),
    ("--disk-size", "disk_size", "60GiB", "0"),
])
def test_a_typed_value_wins_even_if_it_looks_like_no_value(root, flag, dest,
                                                          first, then):
    launch(flag, first)
    want = None if then == "0" else then
    assert getattr(launch(flag, then), dest) == want
    assert getattr(launch(), dest) == want


def test_the_model_variable_beats_the_saved_model(root, monkeypatch):
    launch("--model", "opus")
    monkeypatch.setenv("CLAUDE_SANDBOX_MODEL", "haiku")
    assert launch().model == "haiku"
    assert launch("--model", "sonnet").model == "sonnet"


def test_one_off_and_blanket_approval_flags_are_not_saved(root):
    """--allow-* approves requests not made yet, so it must be typed each time."""
    launch("--shell", "--name", "x", "--rebuild", "--timings",
           "--allow-nesting", "--allow-mounts", "--allow-files")
    assert saved() == {}
    Store("o/r")._update("flags", lambda _: {"allow_mounts": True})
    assert not launch().allow_mounts


def test_flags_are_saved_only_once_the_launch_works(root):
    launch("--image", "images:typo", commit_now=False)
    assert saved() == {}


def test_unsave_drops_one_flag(root):
    launch("--tmux", "--no-pr")
    args = launch("--unsave", "tmux")
    assert not args.tmux and args.no_pr
    assert saved() == {"no_pr": True}
    assert launch("--unsave", "no-pr").no_pr is False and saved() == {}


def test_a_typed_mount_replaces_the_saved_one_it_overlaps(root, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    launch("--mount", f"{a}:/mnt/d", "--mount", f"{b}:/mnt/other")
    args = launch("--mount", f"{a}:/mnt/d:rw")          # the mode changed
    assert [(m.path, m.mode) for m in args.mount] == [("/mnt/other", "ro"),
                                                      ("/mnt/d", "rw")]
    args = launch("--mount", f"{b}:/mnt/d/sub")         # nested: also clashes
    assert [m.path for m in args.mount] == ["/mnt/other", "/mnt/d/sub"]
    assert saved()["mount"] == [f"{b}:/mnt/other:ro", f"{b}:/mnt/d/sub:ro"]


def test_a_missing_mount_is_skipped_but_stays_saved(root, tmp_path, capsys):
    gone = tmp_path / "gone"
    gone.mkdir()
    launch("--mount", str(gone))
    gone.rmdir()
    assert launch().mount == []
    assert "skipped" in capsys.readouterr().out
    assert saved()["mount"] == [f"{gone}:/mnt/gone:ro"]


@pytest.mark.parametrize("off, asking", [
    ("no_mounts", ["--mount", "/"+"usr:/mnt/usr"]),
    ("no_mounts", ["--allow-mounts"]),
    ("no_usb", ["--usb", "2e8a:000c"]),
    ("no_files", ["--allow-files"]),
])
def test_asking_for_something_drops_a_saved_no(root, off, asking):
    launch("--" + off.replace("_", "-"))
    assert getattr(launch(*asking), off) is False
    assert off not in saved()


def test_a_typed_no_still_beats_the_allow_flag(root):
    assert launch("--allow-mounts", "--no-mounts").no_mounts is True
    assert saved() == {"no_mounts": True}


def test_a_saved_value_is_validated_like_a_typed_one(root):
    Store("o/r")._update("flags", lambda _: {"disk_size": "lots"})
    with pytest.raises(argparse.ArgumentTypeError):
        launch()


def test_open_store_saves_then_reuses_then_forgets(root):
    launch("--nesting")
    assert launch().nesting is True
    off = launch("--no-saved-config")
    assert off.nesting is False and off.store is None
    gone = launch("--forget-config")
    assert gone.nesting is False and not os.path.exists(gone.store.path)


def test_store_file_is_read_from_its_directory(root):
    s = Store("o/r")
    assert s.read_file("claude_sandbox_deps.yaml") is None
    os.makedirs(s.dir)
    with open(os.path.join(s.dir, "claude_sandbox_deps.yaml"), "wb") as f:
        f.write(b"apt: [jq]\n")
    assert s.read_file("claude_sandbox_deps.yaml") == b"apt: [jq]\n"


def test_corrupt_store_is_an_error_not_a_silent_reset(root):
    s = Store("o/r")
    os.makedirs(s.dir)
    with open(s.path, "w") as f:
        f.write("{nope")
    with pytest.raises(ValueError, match="unreadable"):
        Store("o/r")


def test_forget_config_repairs_a_corrupt_store(root):
    s = Store("o/r")
    os.makedirs(s.dir)
    with open(s.path, "w") as f:
        f.write("{nope")
    launch("--forget-config", commit_now=False)
    assert not os.path.exists(s.path)


def test_forget_config_and_no_saved_config_clash():
    _, args = parse(["o/r", "--forget-config", "--no-saved-config"])
    with pytest.raises(ValueError, match="can't be combined"):
        options.normalize_args(args)


def test_a_save_keeps_what_another_session_saved(root):
    first, second = Store("o/r"), Store("o/r")     # both loaded before either saves
    first.remember("a", True)
    second.keep({"tmux": True})
    second.commit()
    second.remember("b", False)
    now = Store("o/r")
    assert (now.remembered("a"), now.remembered("b")) == (True, False)
    assert now.flags() == {"tmux": True}


def test_parallel_saves_lose_nothing(root):
    errors = []

    def session(n):
        try:
            store = Store("o/r")
            for i in range(50):
                store.remember(f"{n}-{i}", True)
        except Exception as e:  # a thread's exception would otherwise be lost
            errors.append(e)
    threads = [threading.Thread(target=session, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(Store("o/r").data["answers"]) == 200


def test_reusing_an_answer_is_logged(root, capsys):
    store = Store("o/r")
    store.ask("nesting", lambda: False)
    assert "saved" not in capsys.readouterr().err
    store.ask("nesting", lambda: pytest.fail("asked"))
    assert "using your saved no for nesting" in capsys.readouterr().err


def test_end_of_input_at_a_prompt_is_not_remembered(root, monkeypatch):
    def eof(prompt=""):
        raise EOFError
    monkeypatch.setattr("builtins.input", eof)
    store = Store("o/r")
    assert store.ask("nesting", sandbox.ask_nesting, {"description": ""}) is False
    assert store.remembered("nesting") is None


def test_a_yes_that_changes_things_outside_is_never_replayed(root):
    store, asked = Store("o/r"), []

    def yes():
        asked.append(1)
        return True
    store.remember("k", True)       # e.g. saved by an earlier version
    for _ in range(2):
        assert store.ask("k", yes, replay_yes=False) is True
    assert len(asked) == 2


@pytest.mark.parametrize("mode", ["--refresh-images", "--land-all"])
def test_refresh_and_land_all_read_saved_files_but_not_saved_flags(root, mode):
    launch("--tmux")
    args = launch(mode, commit_now=False)
    assert not args.tmux and args.store.dir == Store("o/r").dir
    assert launch(mode, "--no-saved-config", commit_now=False).store is None


def test_the_refresher_is_told_to_ignore_the_store(make_args):
    argv = cli.refresh_argv(make_args(repo="o/r", no_saved_config=True),
                            "py", "s")
    assert "--no-saved-config" in argv


def test_setup_scripts_of_a_saved_deps_file_are_named(root, make_args):
    args = make_args(repo="o/r", store=Store("o/r"))
    assert base.saved_setup_paths(args) == []
    os.makedirs(args.store.dir)
    with open(os.path.join(args.store.dir, "claude_sandbox_deps.yaml"), "w") as f:
        f.write("setup:\n  - {name: s, path: tools/setup.sh}\n")
    assert base.saved_setup_paths(args) == ["tools/setup.sh"]


def test_forget_config_keeps_the_hand_written_files(root):
    """They may be the only copy, and the launcher itself suggests the flag."""
    store = Store("o/r")
    store.remember("nesting", False)
    names = ("claude_sandbox_deps.yaml", "claude_sandbox_host.yaml")
    for name in names:
        with open(os.path.join(store.dir, name), "w") as f:
            f.write("# mine\n")
    launch("--forget-config")
    assert Store("o/r").remembered("nesting") is None
    assert [Store("o/r").read_file(n) for n in names] == [b"# mine\n"] * 2


@pytest.mark.parametrize("how", ["unwritable", "broken meanwhile"])
def test_a_failed_save_is_a_warning_not_a_crash(root, monkeypatch, capsys, how):
    """It happens after the image build: the launch must carry on."""
    args = launch("--tmux", commit_now=False)
    if how == "unwritable":
        def refuse(**kw):
            raise PermissionError("read-only")
        monkeypatch.setattr(repo_config.tempfile, "mkstemp", refuse)
    else:
        os.makedirs(args.store.dir, exist_ok=True)
        with open(args.store.path, "w") as f:
            f.write("{oops")
    assert args.store.commit() is None
    assert args.store.ask("k", lambda: True) is True
    assert capsys.readouterr().err.count("couldn't save") == 2
