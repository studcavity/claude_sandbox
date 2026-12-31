"""update.py: release parsing, channels, the cache, digest-checked downloads and
the boot-time / --self-update flows. No network, no uv: every I/O is faked."""
import hashlib
import io
import json
import os
import subprocess
import sys

import pytest
from packaging.version import Version

from claude_sandbox import update as up

BASE = f"https://github.com/{up.REPO}/releases/download"


def asset(version, **overrides):
    name = f"claude_sandbox-{version}-py3-none-any.whl"
    a = {"name": name, "state": "uploaded", "size": 1000,
         "browser_download_url": f"{BASE}/v{version}/{name}",
         "digest": "sha256:" + "a" * 64}
    a.update(overrides)
    return a


def raw(version, prerelease=False, **kw):
    r = {"tag_name": f"v{version}", "draft": False, "prerelease": prerelease,
         "assets": [asset(version)]}
    r.update(kw)
    return r


def rel(version, prerelease=False):
    return up.parse_release(raw(version, prerelease))


# -- parsing ---------------------------------------------------------------- #
def test_a_release_with_a_matching_wheel_parses():
    r = rel("1.2.3")
    assert (r.version, r.tag, r.prerelease) == (Version("1.2.3"), "v1.2.3", False)
    assert r.filename == "claude_sandbox-1.2.3-py3-none-any.whl"
    assert r.sha256 == "a" * 64 and r.url.startswith(up.DOWNLOAD_PREFIX)


def test_the_prerelease_flag_is_github_s_not_the_version_s():
    """Stable vs pre-release is the checkbox in GitHub, so v1.3.0 can be either."""
    assert rel("1.3.0", prerelease=True).prerelease is True
    assert rel("1.3.0", prerelease=False).prerelease is False


def test_a_pep440_prerelease_tag_matches_its_wheel():
    r = up.parse_release(raw("1.3.0rc1", True, tag_name="v1.3.0-rc.1"))
    assert r and r.version == Version("1.3.0rc1")


@pytest.mark.parametrize("change", [
    dict(draft=True),                                  # unpublished
    dict(tag_name="nightly"),                          # not a version
    dict(tag_name="v1.2.4"),                           # wheel is for another version
    dict(tag_name=None),
    dict(assets=[]),
    dict(assets=[asset("1.2.3", digest=None)]),        # nothing to verify against
    dict(assets=[asset("1.2.3", digest="md5:abc")]),
    dict(assets=[asset("1.2.3", size=0)]),
    dict(assets=[asset("1.2.3", size=up.MAX_WHEEL_BYTES + 1)]),
    dict(assets=[asset("1.2.3", state="starter")]),
    dict(assets=[asset("1.2.3", browser_download_url=
                       "https://evil.test/claude_sandbox-1.2.3-py3-none-any.whl")]),   # right name, wrong host
    dict(assets=[asset("1.2.3", browser_download_url=
                       "https://github.com/someone/else/releases/download/v1.2.3/"
                       "claude_sandbox-1.2.3-py3-none-any.whl")]),                     # another repo
    dict(assets=[asset("1.2.3", name="other-1.2.3-py3-none-any.whl")]),
    dict(assets=[asset("1.2.3", name="claude_sandbox-1.2.3.tar.gz")]),
    dict(assets=["not a dict"]),
])
def test_anything_that_cannot_be_verified_or_trusted_is_ignored(change):
    assert up.parse_release(raw("1.2.3", **change)) is None


def test_the_download_url_must_end_in_the_wheel_name():
    a = asset("1.2.3")
    a["browser_download_url"] = f"{BASE}/v1.2.3/something-else.whl"
    assert up.parse_release(raw("1.2.3", assets=[a])) is None


def test_parse_releases_skips_junk_and_tolerates_a_non_list():
    assert [r.tag for r in up.parse_releases([raw("1.0.0"), {"x": 1}, None])] == ["v1.0.0"]
    assert up.parse_releases({"message": "rate limited"}) == []


# -- channels --------------------------------------------------------------- #
@pytest.fixture
def releases():
    return [rel("1.0.0"), rel("1.1.0"), rel("1.2.0", True), rel("1.1.5")]


def test_stable_ignores_prereleases(releases):
    assert up.latest(releases, up.STABLE).version == Version("1.1.5")


def test_the_prerelease_channel_takes_the_highest_of_any_kind(releases):
    assert up.latest(releases, up.PRE_RELEASE).version == Version("1.2.0")
    # ...stable ones too, when a stable is the newest
    assert up.latest(releases + [rel("1.3.0")], up.PRE_RELEASE).version == Version("1.3.0")


def test_no_releases_no_update():
    assert up.latest([], up.STABLE) is None
    assert up.newer([], up.PRE_RELEASE, Version("1.0.0")) is None


def test_only_a_strictly_newer_release_is_offered(releases):
    assert up.newer(releases, up.STABLE, Version("1.1.0")).version == Version("1.1.5")
    assert up.newer(releases, up.STABLE, Version("1.1.5")) is None   # up to date
    assert up.newer(releases, up.STABLE, Version("2.0.0")) is None   # ahead of stable
    assert up.newer(releases, up.STABLE, Version("1.2.0")) is None   # on a pre-release already
    assert up.newer(releases, up.PRE_RELEASE, Version("1.1.5")).version == Version("1.2.0")


def test_versions_compare_numerically_not_as_text():
    assert up.latest([rel("1.9.0"), rel("1.10.0")], up.STABLE).version == Version("1.10.0")


# -- saved channel ---------------------------------------------------------- #
def test_the_channel_defaults_to_stable_and_round_trips(tmp_path):
    path = str(tmp_path / "cfg" / "settings.json")
    assert up.load_channel({}, path) == up.STABLE
    up.save_channel(up.PRE_RELEASE, path)
    assert up.load_channel({}, path) == up.PRE_RELEASE
    assert oct(os.stat(os.path.dirname(path)).st_mode & 0o777) == "0o700"


def test_the_environment_overrides_the_saved_channel(tmp_path):
    path = str(tmp_path / "settings.json")
    up.save_channel(up.PRE_RELEASE, path)
    assert up.load_channel({up.CHANNEL_ENV: "stable"}, path) == up.STABLE
    assert up.load_channel({up.CHANNEL_ENV: "bogus"}, path) == up.PRE_RELEASE


@pytest.mark.parametrize("text", ["", "{", "[]", '{"update_channel": "nightly"}'])
def test_a_damaged_settings_file_means_stable(tmp_path, text):
    path = tmp_path / "settings.json"
    path.write_text(text)
    assert up.load_channel({}, str(path)) == up.STABLE


def test_saving_keeps_other_settings_and_rejects_unknown_channels(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"other": 1}')
    up.save_channel(up.STABLE, str(path))
    assert json.loads(path.read_text()) == {"other": 1, "update_channel": "stable"}
    with pytest.raises(ValueError):
        up.save_channel("nightly", str(path))


# -- install mode ------------------------------------------------------------ #
def test_a_git_checkout_is_detected(tmp_path):
    from claude_sandbox import paths
    assert not paths.is_checkout(str(tmp_path))
    (tmp_path / ".git").mkdir()
    assert not paths.is_checkout(str(tmp_path))          # no pyproject.toml
    (tmp_path / "pyproject.toml").write_text("")
    assert paths.is_checkout(str(tmp_path))


def test_install_mode(tmp_path):
    assert up.install_mode(checkout=True) == "checkout"
    assert up.install_mode(prefix=str(tmp_path), checkout=False) == "other"
    (tmp_path / "uv-receipt.toml").write_text("")
    assert up.install_mode(prefix=str(tmp_path), checkout=False) == "uv-tool"


def test_these_tests_run_in_a_checkout():
    """So no test can reach the network through check_for_updates by accident."""
    assert up.install_mode() == "checkout"


def test_install_and_restart_commands():
    assert up.install_argv("/w/x.whl", "/bin/uv") == [
        "/bin/uv", "tool", "install", "--force", "--reinstall", "/w/x.whl"]
    assert up.reexec_argv(["/p/csbx", "proj", "--model", "opus"], "/py") == [
        "/py", "-m", "claude_sandbox", "proj", "--model", "opus"]


# -- the cache --------------------------------------------------------------- #
class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Net:
    def __init__(self, result=None, exc=None):
        self.result, self.exc, self.calls = result or [], exc, 0

    def __call__(self):
        self.calls += 1
        if self.exc:
            raise self.exc
        return self.result


def test_a_fresh_cache_is_used_without_the_network(tmp_path):
    path, clock, net = str(tmp_path / "c.json"), Clock(), Net([raw("1.0.0")])
    first, err = up.known_releases(clock, net, path)
    clock.t += up.CACHE_TTL - 1
    second, err2 = up.known_releases(clock, net, path)
    assert net.calls == 1 and err is None and err2 is None
    assert [r.tag for r in second] == ["v1.0.0"]
    assert second[0].sha256 == first[0].sha256         # survives the JSON round trip


def test_an_old_cache_is_refreshed_and_force_always_refreshes(tmp_path):
    path, clock, net = str(tmp_path / "c.json"), Clock(), Net([raw("1.0.0")])
    up.known_releases(clock, net, path)
    clock.t += up.CACHE_TTL + 1
    up.known_releases(clock, net, path)
    up.known_releases(clock, net, path, force=True)
    assert net.calls == 3


def test_a_failed_fetch_keeps_the_stale_list_and_backs_off(tmp_path):
    path, clock = str(tmp_path / "c.json"), Clock()
    up.known_releases(clock, Net([raw("1.0.0")]), path)
    clock.t += up.CACHE_TTL + 1
    down = Net(exc=up.UpdateError("offline"))
    got, err = up.known_releases(clock, down, path)
    assert [r.tag for r in got] == ["v1.0.0"] and err == "offline"   # the stale list survives
    clock.t += up.RETRY_AFTER - 1                      # still backing off: no new request
    got2, err2 = up.known_releases(clock, down, path)
    assert down.calls == 1 and err2 is None and [r.tag for r in got2] == ["v1.0.0"]
    clock.t += 2                                       # backoff over: try again
    up.known_releases(clock, down, path)
    assert down.calls == 2


@pytest.mark.parametrize("text", ["", "{", "[]", '{"checked_at": "x"}',
                                  '{"checked_at": 1, "ok": true, "releases": "nope"}',
                                  '{"checked_at": 1, "ok": true, "releases": []}'])   # long expired
def test_a_damaged_cache_is_just_a_miss(tmp_path, text):
    path = tmp_path / "c.json"
    path.write_text(text)
    net = Net([raw("1.0.0")])
    got, err = up.known_releases(Clock(), net, str(path))
    assert net.calls == 1 and [r.tag for r in got] == ["v1.0.0"]


def test_a_fresh_cache_with_junk_in_it_is_checked_like_a_fresh_answer(tmp_path):
    """The raw list is cached, so a tampered or stale-format entry goes through
    parse_releases (wrong host, no digest, ...) and is simply not a release."""
    path = tmp_path / "c.json"
    bad = raw("1.2.3", assets=[asset("1.2.3", browser_download_url="https://evil.test/x.whl")])
    path.write_text(json.dumps({"checked_at": 1_000_000.0, "ok": True,
                                "releases": [bad, 5, None, raw("1.0.0")]}))
    net = Net()
    got, err = up.known_releases(Clock(), net, str(path))
    assert [r.tag for r in got] == ["v1.0.0"] and net.calls == 0 and err is None


def test_an_unwritable_cache_does_not_break_the_check(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    got, err = up.known_releases(Clock(), Net([raw("1.0.0")]), str(blocker / "c.json"))
    assert err is None and len(got) == 1


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def test_fetch_releases_reads_the_api_with_a_generic_agent():
    seen = {}

    def urlopen(req, timeout):
        seen.update(url=req.full_url, headers=dict(req.header_items()), timeout=timeout)
        return Resp(json.dumps([raw("1.0.0"), raw("1.1.0", True)]).encode())
    got = up.fetch_releases(urlopen)
    assert [r["tag_name"] for r in got] == ["v1.0.0", "v1.1.0"]      # as GitHub sent it
    assert seen["url"] == up.API_URL and seen["timeout"] == up.FETCH_TIMEOUT
    assert seen["headers"]["User-agent"] == "csbx-update-check"      # nothing about the user
    assert "Authorization" not in seen["headers"]


@pytest.mark.parametrize("body,exc", [(b"not json", None), (b"x" * (up.MAX_API_BYTES + 1), None),
                                      (b'{"message": "API rate limit exceeded"}', None),
                                      (None, OSError("down")), (None, TimeoutError())])
def test_fetch_failures_become_update_errors(body, exc):
    def urlopen(req, timeout):
        if exc:
            raise exc
        return Resp(body)
    with pytest.raises(up.UpdateError):
        up.fetch_releases(urlopen)


# -- downloading ------------------------------------------------------------- #
def wheel_release(data):
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    return up.parse_release(raw("2.0.0", assets=[asset("2.0.0", digest=digest, size=len(data))]))


def opener(data):
    def urlopen(req, timeout):
        return Resp(data)
    return urlopen


def test_a_download_that_matches_the_digest_is_kept_under_its_real_name(tmp_path):
    data = b"wheel bytes"
    (tmp_path / "claude_sandbox-1.0.0-py3-none-any.whl").write_bytes(b"old")
    path = up.download_wheel(wheel_release(data), str(tmp_path), opener(data))
    assert path == str(tmp_path / "claude_sandbox-2.0.0-py3-none-any.whl")
    assert open(path, "rb").read() == data
    # the old wheel is what uv's receipt points at until the install has worked
    assert sorted(os.listdir(tmp_path)) == ["claude_sandbox-1.0.0-py3-none-any.whl",
                                            "claude_sandbox-2.0.0-py3-none-any.whl"]


@pytest.mark.parametrize("served", [
    b"wheel bytez",                      # same length: only the digest can tell
    b"tampered!!!!", b"short", b"wheel bytes plus a lot more"])
def test_a_download_that_does_not_match_is_refused_and_leaves_nothing(tmp_path, served):
    r = wheel_release(b"wheel bytes")
    with pytest.raises(up.UpdateError):
        up.download_wheel(r, str(tmp_path), opener(served))
    assert os.listdir(tmp_path) == []


def test_an_endless_download_is_cut_off_instead_of_filling_the_disk(tmp_path):
    served = []

    class Endless:
        def read(self, n=-1):
            served.append(n)
            return b"x" * 65536

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass
    r = wheel_release(b"wheel bytes")                    # promised: 11 bytes
    with pytest.raises(up.UpdateError, match="larger"):
        up.download_wheel(r, str(tmp_path), lambda req, timeout: Endless())
    assert len(served) == 1 and os.listdir(tmp_path) == []   # stopped at the first chunk


def test_a_network_error_during_download_is_an_update_error(tmp_path):
    def urlopen(req, timeout):
        raise OSError("connection reset")
    with pytest.raises(up.UpdateError, match="download failed"):
        up.download_wheel(wheel_release(b"x"), str(tmp_path), urlopen)
    assert os.listdir(tmp_path) == []


class Run:
    def __init__(self, rc=0, exc=None):
        self.rc, self.exc, self.calls = rc, exc, []

    def __call__(self, argv, timeout):
        self.calls.append((argv, timeout))
        if self.exc:
            raise self.exc
        return subprocess.CompletedProcess(argv, self.rc)


@pytest.fixture
def lockfile(tmp_path):
    return str(tmp_path / "locks" / "session.lock")


def test_install_downloads_then_runs_uv_on_the_verified_file(monkeypatch, tmp_path, lockfile):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    run, got = Run(), []

    def download(release, dest):
        got.append(dest)
        return "/cache/x.whl"
    up.install(wheel_release(b"x"), run=run, which=lambda n: "/u/uv", download=download,
               path=lockfile)
    assert got == [str(tmp_path / "claude_sandbox" / "wheels")]
    assert run.calls == [(["/u/uv", "tool", "install", "--force", "--reinstall", "/cache/x.whl"],
                          up.INSTALL_TIMEOUT)]


@pytest.mark.parametrize("kw,which,needle", [
    (dict(rc=2), "/u/uv", "exited 2"),
    (dict(exc=subprocess.TimeoutExpired("uv", 1)), "/u/uv", "uv failed"),
    (dict(), None, "uv"),
])
def test_install_failures_are_update_errors_and_never_download_without_uv(kw, which, needle, lockfile):
    downloads = []
    with pytest.raises(up.UpdateError, match=needle):
        up.install(wheel_release(b"x"), run=Run(**kw), which=lambda n: which,
                   download=lambda r, d: downloads.append(1) or "/x.whl", path=lockfile)
    assert downloads == ([] if which is None else [1])


def test_old_wheels_are_deleted_only_after_uv_has_installed_the_new_one(tmp_path, lockfile):
    """uv's receipt points at the old wheel: deleting it before a failed install
    would leave the working tool with a receipt for a file that is gone."""
    old, new = tmp_path / "claude_sandbox-1.0.0-py3-none-any.whl", tmp_path / "claude_sandbox-2.0.0-py3-none-any.whl"
    old.write_bytes(b"old")
    new.write_bytes(b"new")
    with pytest.raises(up.UpdateError):
        up.install(wheel_release(b"x"), run=Run(rc=1), which=lambda n: "/u/uv",
                   download=lambda r, d: str(new), path=lockfile)
    assert old.exists() and new.exists()                  # failed: nothing removed
    up.install(wheel_release(b"x"), run=Run(), which=lambda n: "/u/uv",
               download=lambda r, d: str(new), path=lockfile)
    assert not old.exists() and new.exists()              # worked: only the stale one goes


def test_pruning_a_missing_directory_is_harmless():
    up.prune_wheels("/nonexistent/dir/x.whl")


# -- not while other csbx sessions run ------------------------------------------ #
def test_install_is_refused_while_another_session_holds_the_lock(lockfile):
    up.hold_session_lock(lockfile)                        # a running csbx
    downloads, runs = [], Run()
    with pytest.raises(up.UpdateError, match="other csbx sessions are running"):
        up.install(wheel_release(b"x"), run=runs, which=lambda n: "/u/uv",
                   download=lambda r, d: downloads.append(1) or "/x.whl", path=lockfile)
    assert downloads == [] and runs.calls == []           # nothing downloaded, nothing replaced


def test_install_goes_ahead_once_the_sessions_have_ended(lockfile):
    up.hold_session_lock(lockfile)
    up._held.pop().close()                                # the session exits
    runs = Run()
    up.install(wheel_release(b"x"), run=runs, which=lambda n: "/u/uv",
               download=lambda r, d: "/x.whl", path=lockfile)
    assert len(runs.calls) == 1


def test_a_session_cannot_start_in_the_middle_of_an_install(lockfile):
    """The install holds the lock exclusively while uv runs: a launch that
    started then would import from a half-replaced environment."""
    import fcntl
    seen = []

    class Probe(Run):
        def __call__(self, argv, timeout):
            other = open(lockfile, "a")
            try:
                fcntl.flock(other, fcntl.LOCK_SH | fcntl.LOCK_NB)
                seen.append("acquired")
            except BlockingIOError:
                seen.append("blocked")
            finally:
                other.close()
            return super().__call__(argv, timeout)
    up.install(wheel_release(b"x"), run=Probe(), which=lambda n: "/u/uv",
               download=lambda r, d: "/x.whl", path=lockfile)
    assert seen == ["blocked"]
    up.hold_session_lock(lockfile)                        # and afterwards the lock is free again
    assert len(up._held) == 1


def test_an_unlockable_file_does_not_stop_a_launch(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    up.hold_session_lock(str(blocker / "session.lock"))   # directory can't be made
    assert up._held == []


def test_the_launch_holds_the_lock_only_after_the_update_check(monkeypatch):
    """The update needs the lock free, and this process must not count as a
    running session before it has had its chance to update."""
    from claude_sandbox import cli, options
    order = []
    monkeypatch.setattr(up, "check_for_updates", lambda *a, **k: order.append("check"))
    monkeypatch.setattr(up, "hold_session_lock", lambda *a, **k: order.append("hold"))
    monkeypatch.setattr(cli.backends_github, "land_all", lambda args: order.append("work") or 0)
    args = options.build_parser().parse_args(["o/r", "--land-all"])
    assert cli._launch(args) == 0
    assert order == ["check", "hold", "work"]


def test_the_background_image_refresher_holds_the_lock_too(monkeypatch):
    from claude_sandbox import cli, options
    order = []
    monkeypatch.setattr(up, "hold_session_lock", lambda *a, **k: order.append("hold"))
    monkeypatch.setattr(cli, "refresh_images", lambda args: order.append("refresh") or 0)
    assert cli._launch(options.build_parser().parse_args(["--refresh-images"])) == 0
    assert order == ["hold", "refresh"]


# -- boot-time check ---------------------------------------------------------- #
class Spy:
    def __init__(self, answer=""):
        self.answer, self.prompts, self.execs, self.installed = answer, [], [], []

    def ask(self, prompt):
        self.prompts.append(prompt)
        return self.answer

    def execv(self, path, argv):
        self.execs.append((path, argv))

    def install(self, release):
        self.installed.append(release.tag)


def boot(spy, found, current="1.0.0", mode="uv-tool", interactive=True, environ=None,
         err=None, install=None):
    env = {} if environ is None else environ
    up.check_for_updates(["/p/csbx", "proj", "--shell"], interactive, spy.ask, env,
                         execv=spy.execv, mode=mode, current=Version(current),
                         releases=lambda **kw: (found, err),
                         do_install=install or spy.install)
    return env


def test_yes_installs_then_restarts_with_the_same_arguments(capsys):
    spy, env = Spy("y"), {}
    boot(spy, [rel("1.1.0")], environ=env)
    assert spy.installed == ["v1.1.0"]
    (path, argv), = spy.execs
    assert path == sys.executable
    assert argv == [sys.executable, "-m", "claude_sandbox", "proj", "--shell"]
    assert env[up.SKIP_ENV] == "1"                      # the restart must not ask again
    err = capsys.readouterr().err
    assert "csbx 1.1.0 (stable release) is available; you have 1.0.0 [stable channel]" in err


@pytest.mark.parametrize("answer", ["", "n", "no", "maybe"])
def test_anything_but_yes_continues_without_installing(answer):
    spy = Spy(answer)
    boot(spy, [rel("1.1.0")])
    assert spy.installed == [] and spy.execs == []


def test_non_tty_notifies_but_never_prompts_or_installs(capsys):
    spy = Spy("y")
    boot(spy, [rel("1.1.0")], interactive=False)
    assert spy.prompts == [] and spy.installed == [] and spy.execs == []
    assert "csbx --self-update" in capsys.readouterr().err


def test_a_failed_install_continues_with_the_current_version(capsys):
    def boom(release):
        raise up.UpdateError("digest mismatch")
    spy = Spy("y")
    boot(spy, [rel("1.1.0")], install=boom)
    assert spy.execs == []
    assert "update failed (digest mismatch); continuing" in capsys.readouterr().err


def test_up_to_date_is_silent(capsys):
    spy = Spy("y")
    boot(spy, [rel("1.0.0"), rel("0.9.0")])
    assert capsys.readouterr().err == "" and spy.prompts == []


def test_a_prerelease_is_only_offered_on_the_prerelease_channel(capsys):
    spy = Spy()
    boot(spy, [rel("1.0.0"), rel("1.1.0", True)])
    assert spy.prompts == []
    boot(spy, [rel("1.0.0"), rel("1.1.0", True)], environ={up.CHANNEL_ENV: up.PRE_RELEASE})
    assert len(spy.prompts) == 1
    assert "(pre-release) is available" in capsys.readouterr().err


def test_skip_env_disables_everything(capsys):
    spy = Spy("y")
    boot(spy, [rel("1.1.0")], environ={up.SKIP_ENV: "1"})
    assert capsys.readouterr().err == "" and spy.prompts == []


def test_a_checkout_never_checks_or_updates():
    spy = Spy("y")
    up.check_for_updates(["csbx"], True, spy.ask, {}, execv=spy.execv, mode="checkout",
                         current=Version("0.0.1"),
                         releases=lambda **kw: pytest.fail("a checkout must not touch the network"))
    assert spy.prompts == []


def test_an_unknown_installed_version_is_quiet(monkeypatch):
    monkeypatch.setattr(up, "current_version", lambda: None)
    spy = Spy("y")
    up.check_for_updates(["csbx"], True, spy.ask, {}, mode="uv-tool",
                         releases=lambda **kw: pytest.fail("no version, no check"))
    assert spy.prompts == []


def test_current_version_reads_the_installed_metadata(monkeypatch):
    monkeypatch.setattr(up.importlib.metadata, "version", lambda name: "1.4.2")
    assert up.current_version() == Version("1.4.2")
    assert up.version_string() == "csbx 1.4.2"
    monkeypatch.setattr(up.importlib.metadata, "version", lambda name: "not a version")
    assert up.current_version() is None


def test_current_version_is_none_when_not_installed(monkeypatch):
    def missing(name):
        raise up.importlib.metadata.PackageNotFoundError(name)
    monkeypatch.setattr(up.importlib.metadata, "version", missing)
    assert up.current_version() is None


def test_other_installs_get_instructions_not_an_install(capsys):
    spy = Spy("y")
    boot(spy, [rel("1.1.0")], mode="other")
    err = capsys.readouterr().err
    assert spy.prompts == [] and spy.installed == []
    assert "uv tool install --force https://github.com/" in err


def test_offline_is_a_note_not_an_error(capsys):
    spy = Spy("y")
    boot(spy, [], err="timed out")
    assert "couldn't check for updates (timed out)" in capsys.readouterr().err
    assert spy.prompts == []


# -- csbx --self-update -------------------------------------------------------- #
def run_self_update(found, current="1.0.0", mode="uv-tool", err=None, install=None, environ=None):
    spy = Spy()
    forced = []

    def releases(force=False):
        forced.append(force)
        return found, err
    rc = up.self_update(environ or {}, mode=mode, current=Version(current),
                        releases=releases, do_install=install or spy.install)
    return rc, spy, forced


def test_self_update_installs_without_asking_and_ignores_the_cache(capsys):
    rc, spy, forced = run_self_update([rel("1.1.0")])
    assert rc == 0 and spy.installed == ["v1.1.0"] and forced == [True]
    assert "updated to 1.1.0" in capsys.readouterr().err


def test_self_update_when_current_says_so(capsys):
    rc, spy, _ = run_self_update([rel("1.0.0")])
    assert rc == 0 and spy.installed == []
    assert "is the latest stable release" in capsys.readouterr().err


def test_self_update_follows_the_channel():
    found = [rel("1.0.0"), rel("1.1.0", True)]
    assert run_self_update(found)[1].installed == []
    assert run_self_update(found, environ={up.CHANNEL_ENV: up.PRE_RELEASE})[1].installed == ["v1.1.0"]


@pytest.mark.parametrize("mode,needle", [("checkout", "git"), ("other", "uv tool install")])
def test_self_update_refuses_what_it_does_not_manage(mode, needle, capsys):
    rc, spy, _ = run_self_update([rel("1.1.0")], mode=mode)
    assert rc == 1 and spy.installed == [] and needle in capsys.readouterr().err


def test_self_update_reports_a_failed_lookup_and_a_failed_install(capsys):
    assert run_self_update([], err="rate limited")[0] == 1
    assert "rate limited" in capsys.readouterr().err

    def boom(release):
        raise up.UpdateError("uv exited 2")
    assert run_self_update([rel("1.1.0")], install=boom)[0] == 1
    assert "uv exited 2" in capsys.readouterr().err


# -- the command line ----------------------------------------------------------- #
@pytest.fixture
def cli_env(monkeypatch, tmp_path):
    from claude_sandbox import cli
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv(up.CHANNEL_ENV, raising=False)
    return cli


def test_version_flag_prints_the_installed_version(cli_env, monkeypatch, capsys):
    monkeypatch.setattr(up.importlib.metadata, "version", lambda name: "3.1.4")
    with pytest.raises(SystemExit) as e:
        cli_env.main(["--version"])
    assert e.value.code == 0 and capsys.readouterr().out.strip() == "csbx 3.1.4"


def test_self_update_needs_no_repository_and_returns_its_status(cli_env, monkeypatch):
    monkeypatch.setattr(up, "self_update", lambda: 7)
    assert cli_env.main(["--self-update"]) == 7


def test_update_channel_alone_saves_it_and_exits(cli_env, monkeypatch):
    monkeypatch.setattr(cli_env, "_launch", lambda args: pytest.fail("must not launch"))
    assert cli_env.main(["--update-channel", "pre-release"]) == 0
    assert up.load_channel({}) == up.PRE_RELEASE
    assert cli_env.main(["--update-channel", "stable"]) == 0
    assert up.load_channel({}) == up.STABLE


def test_update_channel_with_a_repository_saves_it_then_launches(cli_env, monkeypatch):
    launched = []
    monkeypatch.setattr(cli_env, "_launch", lambda args: launched.append(args.repo) or 0)
    assert cli_env.main(["o/r", "--update-channel", "pre-release", "--no-saved-config"]) == 0
    assert launched == ["o/r"] and up.load_channel({}) == up.PRE_RELEASE


def test_an_unknown_channel_is_rejected_by_the_parser(cli_env):
    with pytest.raises(SystemExit):
        cli_env.main(["--update-channel", "nightly"])


def test_the_update_flags_are_never_remembered_per_repo():
    from claude_sandbox import repo_config
    assert not {"update_channel", "self_update", "no_update_check"} & set(repo_config.SAVED_FLAGS)
