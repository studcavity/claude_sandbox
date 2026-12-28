"""Smoke test: the launcher's own lifecycle in a REAL container.

Runs Sandbox.launch, provision_key, clone, write_claude_md, session and
teardown unmodified against real incus, for the GitHub backend and for
--local (whose bundle in, export and import then run for real too). Only GitHub is faked (`gh_api`), and
the clone is pointed at a local bare repo inside the container with a git
`insteadOf` rule, so the real `git clone git@github.com:o/r.git` path runs
without network access to GitHub or a real deploy key.

This is the layer unit tests can't see: bugs *between* the pieces (an
attribute shadowing a method, a probe script that only fails in a real shell, a
secrets file that isn't removed, a session started in the wrong directory).

Opt-in like the other integration tests: CS_INTEGRATION=1 plus incus.
Needs an Ubuntu image (the session user, bash -l, apt); override with
CS_SMOKE_IMAGE. Skipped volumes/pool/image-cache steps have their own tests.
"""
import os
import shutil
import subprocess
import uuid

import pytest

from claude_sandbox import cli as cs
from claude_sandbox import options
from claude_sandbox import sandbox
from claude_sandbox import shell
from claude_sandbox.backends import github as bg
pytestmark = [pytest.mark.incus, pytest.mark.smoke]

CLI = next((c for c in ("incus", "lxc") if shutil.which(c)), None)
if os.environ.get("CS_INTEGRATION") != "1" or CLI is None:
    pytest.skip("set CS_INTEGRATION=1 and install incus to run",
                allow_module_level=True)

IMAGE = os.environ.get("CS_SMOKE_IMAGE", "images:ubuntu/24.04")
ORIGIN = "/home/ubuntu/origin.git"
FAKE_TOKEN = "sk-ant-smoke-test-not-a-secret"

# Fed to the session's `bash -l` on stdin: report what the session sees, make
# a commit on the session branch and push it.
SESSION_PROBE = """\
echo "pwd=$(pwd)"
echo "branch=$(git rev-parse --abbrev-ref HEAD)"
echo "token=${CLAUDE_CODE_OAUTH_TOKEN:-unset}"
echo "secrets_file=$(test -e ~/.sandbox_secrets && echo present || echo gone)"
echo smoke >> smoke.txt && git add smoke.txt && git commit -qm "smoke commit"
git push -q && echo "pushed=yes" || echo "pushed=no"
exit
"""


def kv(text):
    return dict(l.split("=", 1) for l in text.splitlines() if "=" in l)


@pytest.fixture
def box(tmp_path, monkeypatch, request):
    name = f"cs-smoke-{uuid.uuid4().hex[:6]}"
    args = options.build_parser().parse_args([
        "o/r", "--name", name, "--shell", "--cli", CLI, "--no-update-check",
        "--no-usb", "--no-deps", "--disk-size", "0",  # dir pools have no quota
        "--token-file", str(tmp_path / "tok"),
        "--usb-allow", str(tmp_path / "allow"),
        *getattr(request, "param", [])])
    options.normalize_args(args)

    calls = []

    def fake_gh(method, path, body=None, raw=False):
        calls.append((method, path))
        if path == "/meta":
            return {"ssh_keys": []}
        if method == "POST" and path.endswith("/keys"):
            return {"id": 1}
        return None  # DELETE
    monkeypatch.setattr(bg, "gh_api", fake_gh)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", FAKE_TOKEN)

    sb = sandbox.Sandbox(args)
    sb.gh_calls = calls
    try:
        yield sb
    finally:
        sb.teardown()


def seed_origin(sb):
    """A bare repo in the container that stands in for github.com:o/r."""
    sb.box.user(
        "git config --global user.name smoke && "
        "git config --global user.email smoke@example.invalid && "
        f"git init -q --bare -b main {ORIGIN} && "
        "git clone -q " + ORIGIN + " /tmp/seed && cd /tmp/seed && "
        "echo hello > README && git add README && "
        "git commit -qm init && git push -q origin main && cd / && "
        f'git config --global url."{ORIGIN}".insteadOf git@github.com:o/r.git')


@pytest.mark.parametrize("box", [["--nesting"]], indirect=True)
def test_nesting_installs_and_initialises_incus(box):
    """--nesting alone (no repo deps) must yield a working nested incus. The
    apt install uses --no-install-recommends, so this fails if a package that
    `incus admin init --minimal` needs (dnsmasq) is missing."""
    box.load_deps()
    box.launch(IMAGE)
    box.install_deps()   # the real --no-install-recommends path
    box.setup_nesting()
    out = box.box.user("incus network list --format csv",
                       capture=True).stdout
    assert "incusbr0" in out


def test_full_lifecycle_in_a_real_container(box, monkeypatch):
    box.launch(IMAGE)
    seed_origin(box)
    box.install_deps()
    box.provision_key()
    workdir = box.clone()
    box.run_setup(workdir)
    box.write_claude_md(workdir)

    # the real clone landed on the session's own branch, not main
    branch = f"sbx/{box.name}/work"
    out = box.box.user(f"git -C {workdir} rev-parse --abbrev-ref HEAD",
                       capture=True).stdout.strip()
    assert out == branch

    # the real probe and template rendered, with no leftover placeholders
    md = box.box.user("cat ~/.claude/CLAUDE.md", capture=True).stdout
    assert box.name in md and f"sbx/{box.name}/" in md
    assert "$session" not in md and "$prefix" not in md and "$repo" not in md

    # the sandbox marker exists and names this session
    marker = box.box.root_argv(["cat", shell.SANDBOX_MARKER]).stdout.decode()
    assert marker.strip() == box.name

    # run the real session() with a scripted stdin instead of a terminal; it
    # is the only call made without keyword arguments
    real_run, seen = subprocess.run, {}

    def run(cmd, **kw):
        if kw:
            return real_run(cmd, **kw)
        seen["p"] = real_run(cmd, input=SESSION_PROBE, text=True,
                             capture_output=True)
        return seen["p"]
    monkeypatch.setattr(cs.subprocess, "run", run)
    box.session(workdir)
    p = seen["p"]
    assert p.returncode == 0, p.stderr
    facts = kv(p.stdout)
    assert facts["pwd"] == workdir
    assert facts["branch"] == branch
    assert facts["token"] == FAKE_TOKEN        # the credential reached the session...
    assert facts["secrets_file"] == "gone"     # ...and its file was removed
    assert facts["pushed"] == "yes", p.stderr

    # the push landed on the session branch of the (local) origin only
    heads = box.box.user(f"git --git-dir={ORIGIN} branch --format='%(refname:short)'",
                         capture=True).stdout.split()
    assert sorted(heads) == sorted(["main", branch])

    box.teardown()
    assert ("DELETE", "/repos/o/r/keys/1") in box.gh_calls
    gone = subprocess.run([CLI, "info", box.name], capture_output=True)
    assert gone.returncode != 0, "container should have been destroyed"


# --------------------------------------------------------------------------- #
# pinned files: baked into a real deps image, and placed after a real clone
# --------------------------------------------------------------------------- #
def test_pinned_files_are_baked_into_the_image_and_placed_per_launch(
        box, tmp_path, monkeypatch):
    """A `downloads:` entry, an approved host `files:` entry and a fail-open
    entry that works are baked into a real deps image; one that can't be
    fetched is left out of it and placed after the clone once it can."""
    import hashlib
    from claude_sandbox.container import deps as container_deps
    from claude_sandbox.container import files as pinned
    from claude_sandbox.container import images

    sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731
    web, flaky, local = b"from the web\n", b"flaky\n", b"from the host\n"
    host_file = tmp_path / "host.cfg"
    host_file.write_bytes(local)
    online = {"flaky": False}

    def fetch(url, cap, want):
        if url.endswith("/flaky") and not online["flaky"]:
            raise container_deps.DepsError("offline")
        return {"/web": web, "/flaky": flaky}[url[url.rindex("/"):]]
    monkeypatch.setattr(container_deps, "fetch", fetch)
    pinned._VERIFIED.clear()

    def entry(name, dest, url=None, host_path=None, data=b"", **kw):
        return {"name": name, "dest": dest, "url": url, "host_path": host_path,
                "sha256": sha(data), "mode": "0644", "on_error": "fail", **kw}
    downloads = [
        entry("web", "~/.config/smoke/web.cfg", url="https://x.invalid/web",
              data=web, mode="0600"),
        entry("flaky", "~/.config/smoke/flaky.cfg",
              url="https://x.invalid/flaky", data=flaky, on_error="skip")]
    host_files = [entry("host", "~/.local/share/smoke/host.cfg",
                        host_path=str(host_file), data=local)]
    box.args.allow_files = True
    box.deps = dict(container_deps.parse(""), downloads=downloads)
    monkeypatch.setattr(box, "host_config", lambda: {"files": host_files})

    box.resolve_files()
    assert [e["name"] for e in box.deps["files"]] == ["web", "host"]
    assert [e["name"] for e in box.launch_files] == ["flaky"]   # not baked

    alias = images.ensure_deps_image(CLI, IMAGE, box.deps, 7, True)
    try:
        assert alias, "files-only deps must be cacheable"
        box.deps_baked = True
        box.launch(alias)
        seed_origin(box)
        box.install_deps()          # a no-op: the image has them
        box.provision_key()
        workdir = box.clone()

        def stat(path):
            r = box.box.user(f'stat -c "%U %a" {path} && cat {path}',
                             capture=True, check=False)
            return r.stdout if r.returncode == 0 else None
        # baked: present before any per-launch placement, owned by the session user
        assert stat("~/.config/smoke/web.cfg") == "ubuntu 600\n" + web.decode()
        assert stat("~/.local/share/smoke/host.cfg") == \
            "ubuntu 644\n" + local.decode()
        assert stat("~/.config/smoke/flaky.cfg") is None

        box.place_files(workdir)    # still offline: noted, launch carries on
        assert stat("~/.config/smoke/flaky.cfg") is None
        assert "`~/.config/smoke/flaky.cfg`: **not placed**" in box.deps_note

        online["flaky"] = True      # the per-launch retry now works
        pinned._VERIFIED.clear()
        box.place_files(workdir)
        assert stat("~/.config/smoke/flaky.cfg") == "ubuntu 644\n" + flaky.decode()
    finally:
        if alias:
            images.delete_images(CLI, [alias], "smoke deps image")


# --------------------------------------------------------------------------- #
# --local: no GitHub at all; the base goes in and the work comes out as bundles
# --------------------------------------------------------------------------- #
LOCAL_PROBE = """\
echo "branch=$(git rev-parse --abbrev-ref HEAD)"
echo "base=$(git rev-parse origin/HEAD)"
echo "key=$(test -e ~/.ssh/id_ed25519 && echo present || echo none)"
echo smoke >> smoke.txt && git add smoke.txt && git commit -qm "smoke commit" && echo committed=yes
git branch -f main HEAD    # a session moving its own main must not reach the host
exit
"""


def test_local_lifecycle_in_a_real_container(tmp_path, monkeypatch, capfd):
    for k, v in dict(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e.invalid",
                     GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e.invalid").items():
        monkeypatch.setenv(k, v)
    primary = tmp_path / "proj"
    subprocess.run(["git", "init", "-q", "-b", "main", str(primary)], check=True)
    (primary / "README").write_text("hello\n")
    subprocess.run(["git", "-C", str(primary), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(primary), "commit", "-qm", "init"], check=True)
    main_before = subprocess.run(["git", "-C", str(primary), "rev-parse", "main"],
                                 check=True, capture_output=True, text=True).stdout

    name = f"cs-smoke-{uuid.uuid4().hex[:6]}"
    args = options.build_parser().parse_args([
        "--local", str(primary), "--name", name, "--shell", "--cli", CLI,
        "--no-update-check", "--no-usb", "--no-deps", "--disk-size", "0",
        "--token-file", str(tmp_path / "tok"), "--usb-allow", str(tmp_path / "allow")])
    options.normalize_args(args)
    sb = sandbox.Sandbox(args)
    try:
        assert sb.backend.check_host() is None
        sb.launch(IMAGE)
        sb.install_deps()
        sb.provision_key()
        workdir = sb.clone()
        sb.write_claude_md(workdir)
        md = sb.box.user("cat ~/.claude/CLAUDE.md", capture=True).stdout
        assert "<!--" not in md and "deploy key" not in md

        real_run, seen = subprocess.run, {}

        def run(cmd, **kw):
            if kw:
                return real_run(cmd, **kw)
            seen["p"] = real_run(cmd, input=LOCAL_PROBE, text=True,
                                 capture_output=True)
            return seen["p"]
        monkeypatch.setattr(cs.subprocess, "run", run)
        sb.session(workdir)
        monkeypatch.setattr(cs.subprocess, "run", real_run)
        facts = kv(seen["p"].stdout)
        assert facts["branch"] == f"sbx/{name}/work"
        assert facts["base"] == main_before.strip()
        assert facts["key"] == "none"            # no network credential at all
        assert facts["committed"] == "yes", seen["p"].stderr

        sb.export()
        assert sb.backend.exported, "export produced no bundle"
    finally:
        sb.teardown()
    sb.land()

    git = lambda *a: real_run(["git", "-C", str(primary), *a], check=True,  # noqa: E731
                              capture_output=True, text=True).stdout
    assert git("rev-parse", "main") == main_before          # untouched
    assert git("show", f"sbx/{name}/work:smoke.txt") == "smoke\n"
    err = capfd.readouterr().err
    assert f"branches imported from session {name}" in err
    assert "signed by session" in err                       # provenance checked
    gone = subprocess.run([CLI, "info", name], capture_output=True)
    assert gone.returncode != 0, "container should have been destroyed"


NO_REPO_PROBE = """\
echo "pwd=$(pwd)"
echo "key=$(ls ~/.ssh/id_* 2>/dev/null | head -1 || true)"
echo "rewrite=$(git config --global --get 'url.git@github.com:.insteadof' || echo none)"
exit
"""


def test_no_repo_lifecycle_in_a_real_container(tmp_path, monkeypatch):
    """--no-repo: no GitHub, no key; the session starts in the home directory
    with the short no-repo CLAUDE.md; the container is destroyed after."""
    name = f"cs-smoke-{uuid.uuid4().hex[:6]}"
    args = options.build_parser().parse_args([
        "--no-repo", "--name", name, "--shell", "--cli", CLI,
        "--no-update-check", "--no-usb", "--no-deps", "--disk-size", "0",
        "--token-file", str(tmp_path / "tok"), "--usb-allow", str(tmp_path / "allow")])
    options.normalize_args(args)
    sb = sandbox.Sandbox(args)
    real_run, seen = subprocess.run, {}
    try:
        assert sb.backend.check_host() is None
        sb.launch(IMAGE)
        sb.install_deps()
        sb.provision_key()
        workdir = sb.clone()
        assert workdir == "/home/ubuntu"
        sb.write_claude_md(workdir)
        md = sb.box.user("cat ~/.claude/CLAUDE.md", capture=True).stdout
        assert "<!--" not in md and "$container" not in md and "$access" not in md
        assert "no repository" in md.lower() and "PR-Title" not in md

        def run(cmd, **kw):
            if kw:
                return real_run(cmd, **kw)
            seen["p"] = real_run(cmd, input=NO_REPO_PROBE, text=True,
                                 capture_output=True)
            return seen["p"]
        monkeypatch.setattr(cs.subprocess, "run", run)
        sb.session(workdir)
        monkeypatch.setattr(cs.subprocess, "run", real_run)
        facts = kv(seen["p"].stdout)
        assert facts["pwd"] == "/home/ubuntu"
        assert facts["key"] == "" and facts["rewrite"] == "none"   # no GitHub ssh
    finally:
        sb.teardown()
    gone = subprocess.run([CLI, "info", name], capture_output=True)
    assert gone.returncode != 0, "container should have been destroyed"
