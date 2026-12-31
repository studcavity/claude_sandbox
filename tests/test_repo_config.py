import argparse
import os
import threading

import pytest

from claude_sandbox import cli, options, repo_config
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


def test_saved_flags_apply_and_command_line_wins():
    p, args = parse(["o/r", "--nesting", "--model", "opus", "--tmux"])
    flags = repo_config.apply_saved(p, args, {})
    assert flags == {"nesting": True, "model": "opus", "tmux": True}
    p, args = parse(["o/r", "--model", "haiku"])
    flags = repo_config.apply_saved(p, args, flags)
    assert args.nesting and args.tmux       # remembered
    assert args.model == "haiku"            # command line wins
    assert flags["model"] == "haiku"


def test_one_off_flags_are_not_saved():
    p, args = parse(["o/r", "--shell", "--name", "x", "--rebuild", "--timings"])
    assert repo_config.apply_saved(p, args, {}) == {}


def test_saved_mounts_join_and_vanished_ones_drop(tmp_path, capsys):
    keep, gone = tmp_path / "keep", tmp_path / "gone"
    keep.mkdir()
    gone.mkdir()
    spec = f"{keep}:/mnt/keep:rw"
    p, args = parse(["o/r", "--mount", spec])
    assert repo_config.apply_saved(p, args, {})["mount"] == [spec]
    gone.rmdir()
    p, args = parse(["o/r", "--mount", spec])
    flags = repo_config.apply_saved(
        p, args, {"mount": [spec, f"{gone}:/mnt/gone:ro"]})
    assert [m.path for m in args.mount] == ["/mnt/keep"]
    assert "dropped" in capsys.readouterr().out
    assert flags["mount"] == [spec]


def test_saved_size_goes_through_the_same_validator():
    p, args = parse(["o/r"])
    repo_config.apply_saved(p, args, {"disk_size": "50GiB"})
    assert args.disk_size == "50GiB"
    p, args = parse(["o/r"])
    with pytest.raises(argparse.ArgumentTypeError):
        repo_config.apply_saved(p, args, {"disk_size": "lots"})


def test_open_store_saves_then_reuses_then_forgets(root):
    def run(*argv):
        p, args = parse(["o/r", *argv])
        args.repo = "o/r"
        cli.open_store(p, args)
        return args
    run("--nesting")
    assert run().nesting is True
    off = run("--no-saved-config")
    assert off.nesting is False and off.store is None
    gone = run("--forget-config")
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


def test_blanket_approvals_are_never_saved():
    """--allow-* approves requests not made yet, so it must be typed each time."""
    allows = ["--allow-nesting", "--allow-mounts", "--allow-files"]
    p, args = parse(["o/r", *allows])
    assert repo_config.apply_saved(p, args, {}) == {}
    p, args = parse(["o/r"])
    repo_config.apply_saved(p, args, {"allow_nesting": True,
                                      "allow_mounts": True,
                                      "allow_files": True})
    assert not (args.allow_nesting or args.allow_mounts or args.allow_files)


def test_forget_config_repairs_a_corrupt_store(root):
    s = Store("o/r")
    os.makedirs(s.dir)
    with open(s.path, "w") as f:
        f.write("{nope")
    p, args = parse(["o/r", "--forget-config"])
    args.repo = "o/r"
    cli.open_store(p, args)
    assert not os.path.exists(s.path)


def test_forget_config_and_no_saved_config_clash():
    _, args = parse(["o/r", "--forget-config", "--no-saved-config"])
    with pytest.raises(ValueError, match="can't be combined"):
        options.normalize_args(args)


def test_a_save_keeps_what_another_session_saved(root):
    first, second = Store("o/r"), Store("o/r")     # both loaded before either saves
    first.remember("a", True)
    second.remember_flags({"tmux": True})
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
