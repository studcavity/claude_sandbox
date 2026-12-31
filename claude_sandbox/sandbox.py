"""sandbox.py - `Sandbox`: one container's lifecycle (create, secrets, clone, session, teardown)."""

import getpass
import os
import platform
import shlex
import threading
import subprocess
import sys
from claude_sandbox import claude_config
from claude_sandbox import provenance
from claude_sandbox import repo_config
from claude_sandbox import sessions
from claude_sandbox import timing
from claude_sandbox.container import deps as container_deps
from claude_sandbox.container import files as deps_files
from claude_sandbox.container import host
from claude_sandbox.container import mounts
from claude_sandbox.container import volumes
from claude_sandbox import paths
from claude_sandbox.container.incus import Container
from claude_sandbox.container.images import apply_deps
from claude_sandbox.github import checks as github_checks
from claude_sandbox.util import log, sigint_to_child
from claude_sandbox.backends.github import GitHubBackend
from claude_sandbox.backends.local import LocalBackend
from claude_sandbox.backends.none import NoRepoBackend
from claude_sandbox import ci_watch
from claude_sandbox import mergecheck
from claude_sandbox import options
from claude_sandbox import credentials
from claude_sandbox import render
from claude_sandbox import resume
from claude_sandbox import session_tool
from claude_sandbox import shell
from claude_sandbox import session_docs
from claude_sandbox import skills


# `incus/lxc exec` starts with a clean environment: only TERM is carried over
# from the client. Without the rest, Claude Code can't identify the outer
# terminal (or that it's running under tmux/screen) and falls back to
# conservative rendering, which can break native scrollback. Forward the
# terminal-identity variables so the session behaves like it does on the host.
# (LANG/LC_ALL are deliberately not forwarded: the host locale may not exist
# in the container; incus already sets LANG=C.UTF-8.)
TERM_ENV_VARS = ("TERM", "COLORTERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION",
                 "LC_TERMINAL", "LC_TERMINAL_VERSION")


# Tools listed in the sandbox's CLAUDE.md when present.
SANDBOX_TOOLS = ("git", "python3", "pip3", "rg", "fd", "jq", "tree", "gcc",
                 "make", "gdb", "strace", "lsof", "htop", "dig", "nc", "tmux",
                 "curl", "wget", "prek")


def choose_image(flag, repo_image):
    """(image, origin) for the base OS: --image beats the repo's `image:` in
    claude_sandbox_deps.yaml, which beats the default."""
    if flag:
        return flag, "--image"
    if repo_image:
        return repo_image, container_deps.DEPS_FILE
    return options.DEFAULT_IMAGE, "default"


# --------------------------------------------------------------------------- #
# sandbox
# --------------------------------------------------------------------------- #
# Run as root after deps install. Incus's default subuid range
# (1000000:1000000000) can't fit inside this container's own id map, so use a
# small one; the socket is world-accessible because the sandbox is throwaway
# and `ubuntu` already has passwordless sudo.
NESTING_SETUP = r"""
command -v incus >/dev/null || { echo "incus is not installed" >&2; exit 1; }
sed -i '/^root:/d' /etc/subuid /etc/subgid
echo root:100000:65536 | tee -a /etc/subuid >> /etc/subgid
mkdir -p /etc/systemd/system/incus.socket.d
printf '[Socket]\nSocketMode=0666\n' > /etc/systemd/system/incus.socket.d/mode.conf
systemctl daemon-reload
systemctl restart incus.socket incus
incus admin init --minimal
"""


# --nesting installs these itself, whatever the repo's deps file says. apt runs
# with --no-install-recommends, and `incus admin init --minimal` creates a
# bridge that needs the dnsmasq binary (only a Recommends of incus).
NESTING_APT = ("incus", "dnsmasq-base")


# Appended to the session's CLAUDE.md "Dependencies" text when nesting is on.
NESTING_NOTE = (
    "\nNested containers are ENABLED ({how}): `incus` ({pkgs}) is installed "
    "and initialised, so you can run containers inside this sandbox, e.g. "
    "`incus launch images:ubuntu/24.04 t1` then `incus exec t1 -- bash` "
    "(read `nesting.md` first; delete what you create, the disk is shared).")


def with_nesting(deps):
    """`deps` (parsed deps or None) plus the packages nested incus needs.

    Pure; the packages join the deps' apt section so they are baked into the
    cached deps image (its key covers apt) rather than fetched per launch."""
    deps = dict(deps) if deps else {
        "image": None, "apt_repos": [], "apt": [], "scripts": [], "binaries": [],
        "downloads": [], "files": [], "setup": [], "check": [],
        "last_generated": None, "platform": None, "warnings": []}
    deps["apt"] = list(deps["apt"]) + [
        p for p in NESTING_APT if p not in deps["apt"]]
    return deps


# The repo config prek reads (its own prek.toml is not run for you: only the
# pre-commit file, which is what the exit check and the skill key off).
PREK_CONFIG = ".pre-commit-config.yaml"
PREK_SKILL_DEST = ".claude/skills/prek/SKILL.md"   # under the session home
PREK_CHECK_TIMEOUT = 1800
# Guarded so a branch without the config passes (the check runs on each
# session branch). A fixed string: nothing is interpolated into it.
PREK_CHECK = {
    "name": "prek", "path": f"prek run --all-files ({PREK_CONFIG})", "args": [],
    "env": {}, "timeout": PREK_CHECK_TIMEOUT,
    "argv": ["timeout", "--kill-after=10", str(PREK_CHECK_TIMEOUT), "bash", "-c",
             f"[ -f {PREK_CONFIG} ] || exit 0; exec prek run --all-files"]}


def launch_config(args):
    """Instance config for `launch`. --nesting allows containers inside."""
    return {"security.nesting": "true"} if args.nesting else {}


class Sandbox:
    def __init__(self, args, backend=None):
        self.args = args
        self.cli = args.cli
        self.backend = backend or make_backend(args)
        self.store = repo_config.of(args)
        # The container name doubles as the session id (key title, branches).
        # Never reuse a name whose signing key is recorded for this repo: the
        # new key would vouch for the old session's branches.
        self.name = args.name or sessions.pick_name(
            Container.list_names(self.cli)
            | provenance.recorded_sessions(self.backend.key_repo,
                                                   self.backend.key_root))
        self.session_id = sessions.validate_session(self.name)
        self.box = Container(self.cli, self.name)
        self.container_up = False
        self._torn_down = False
        self._volumes_thread = None   # see teardown() / wait_volumes()
        self._release_kept = False    # land() said a kept volume's work is safe
        self._ci_rounds = 0           # CI watches so far (see watch_ci)
        self._ci_stack = None         # (parents, old tips) of the last failed watch
        self.deps = None
        self.deps_baked = False
        self.image = None
        self.usb_devices = []
        self.bind_mounts = []       # granted: --mount plus approved repo requests
        self.declined_mounts = []
        self.launch_files, self.declined_files = [], []
        self._host_cfg = None
        self.nesting_declined = None   # the repo's nesting request, if refused
        self.nesting_source = "flag" if args.nesting else None
        self.volumes = volumes.Volumes(self.cli, self.box, [], None)
        self.deps_note = ("No repo was cloned, so there is no "
                          f"`{container_deps.DEPS_FILE}`.")

    def launch(self, image):
        log(f"launching ephemeral container {self.name} ({image})")
        with timing.stage("incus launch"):
            self.box.launch(image, ephemeral=True, config=launch_config(self.args),
                            root_size=self.args.disk_size)
        self.container_up = True
        with timing.stage("wait for network"):
            self.box.wait_network()
        with timing.stage("self-check + marker + package probe"):
            self.box.self_check()  # fail fast, before any real work
            # The marker lets repo scripts refuse to run anywhere but inside a
            # sandbox; the package probe is a no-op from the cached image.
            # One exec for both.
            self.box.root(shell.marker_script(self.name) + "; "
                          "command -v git >/dev/null && command -v curl >/dev/null || "
                          "(apt-get update -qq && "
                          "apt-get install -y -qq git curl openssh-client)",
                          capture=True)

        if self.args.tmux:
            self.box.root("command -v tmux >/dev/null || "
                          "(apt-get update -qq && apt-get install -y -qq tmux)",
                          capture=True)
            self.box.user("cat > ~/.tmux.conf", input=shell.TMUX_CONF)

    def attach_volumes(self):
        """Mount size-capped volumes over /tmp and the clone directory."""
        mounts = volumes.plan(self.name, self.backend.workdir(),
                                      self.args.volume_size,
                                      keep_work=self.backend.keep_work(
                                          self.session_id))
        self.volumes = volumes.Volumes(
            self.cli, self.box, mounts, self.args.volume_size)
        self.volumes.attach()
        self.backend.work_kept = bool(self.volumes.kept())

    def disk_note(self):
        """Facts about this session's disks for the sandbox CLAUDE.md."""
        a = self.args
        root = (f"The root disk is capped at **{a.disk_size}**" if a.disk_size
                else "The root disk has no launcher-imposed cap")
        mounted = {m.path: m for m in self.volumes.mounts
                   if m.volume in self.volumes.created}
        vols = ", ".join(f"`{p}`" for p in mounted)
        return (f"- {root}. " + (
            f"{a.volume_size} volumes are mounted separately at {vols}, so "
            "filling one does not break the others or the OS."
            if mounted else "Everything shares that one disk."))

    def setup_nesting(self):
        """With --nesting, make a preinstalled incus usable inside the sandbox."""
        if self.args.nesting:
            log("configuring nested incus")
            self.box.root(NESTING_SETUP, capture=True)

    def resolve_nesting(self):
        """Decide whether containers may run inside this sandbox (host only,
        before the instance config and deps are decided).

        `--nesting` is the host user's own grant. The repo's
        claude_sandbox_host.yaml can only request it: that needs
        --allow-nesting or a yes at the prompt (no terminal and no flag means
        not granted), because it loosens the container's confinement. Sets
        `args.nesting`, which launch_config, load_deps and setup_nesting read.
        """
        a = self.args
        self.nesting_source = "flag" if a.nesting else None
        self.nesting_declined = None
        if a.nesting:
            return True
        req = self.host_config()["nesting"]
        if req is None:
            return False
        if getattr(a, "allow_nesting", False) or (
                sys.stdin.isatty() and self.store.ask("nesting", ask_nesting, req)):
            a.nesting, self.nesting_source = True, "repo"
            log("nesting: granted (requested by the repo)")
            return True
        self.nesting_declined = req
        log("nesting: requested by the repo, NOT granted")
        return False

    def load_deps(self):
        """The deps to install: the repo's file (see `_read_deps`) plus, with
        nesting, the packages nested incus needs (even under --no-deps)."""
        deps = self._read_deps()
        before = [b["name"] for b in (deps or {}).get("binaries", [])]
        deps = container_deps.with_prek(deps, platform.machine())
        if [b["name"] for b in deps["binaries"]] != before:
            self.deps_note += (
                f"\nInstalled in every sandbox: `prek` "
                f"{container_deps.PREK_VERSION} (/usr/local/bin; sha256 "
                "verified). If the repo has a "
                f"`{PREK_CONFIG}`, `prek run --all-files` also runs as part "
                "of the final check when you exit.")
        self.deps = deps
        if self.args.nesting:
            deps = with_nesting(deps)
            self.deps_note += (NESTING_NOTE.format(
                how="`--nesting`" if self.nesting_source == "flag"
                else "the repo's `nesting:` request (approved by the host user)",
                pkgs=", ".join(f"`{p}`" for p in NESTING_APT)))
            self.deps = deps
        elif self.nesting_declined is not None:
            self.deps_note += (
                "\nThe repo requests nested containers (`nesting:` in "
                f"`{host.HOST_FILE}`) but the host user did not grant it, so "
                "you cannot run containers here. If the task needs it, say so; "
                "the user relaunches with `--allow-nesting` (see `nesting.md`).")
        return deps

    def _read_deps(self):
        """Fetch and validate the repo's claude_sandbox_deps.yaml (host only).

        Returns the parsed deps, or None when there is nothing to install.
        Any invalid file aborts the launch (fail closed); --no-deps skips it.
        """
        f = container_deps.DEPS_FILE
        self.deps = None
        if not self.backend.has_repo:
            return None
        if self.args.no_deps:
            self.deps_note = f"Skipped (`--no-deps`): `{f}` was not applied."
            return None
        raw = self.store.read_file(f)
        saved = raw is not None
        if saved:
            log(f"{f}: using your saved copy in {self.store.dir} "
                "(the repo's own file, if any, is ignored)")
        else:
            raw = self.backend.read_file(f)
        if raw is None:
            self.deps_note = f"This repo has no `{f}`, so nothing extra was installed."
            return None
        deps = container_deps.parse(raw)
        for w in deps["warnings"]:
            log(f"warning: {f}: {w}")
        lines = container_deps.summary(deps)
        self.deps_note = (f"Installed from `{f}`"
                          + (" (the host user's own copy, not the repo's)"
                             if saved else "") + ":\n"
                          + "\n".join(f"  - {l}" for l in lines)
                          if lines else f"`{f}` is present but empty.")
        if deps["warnings"]:
            self.deps_note += ("\nIgnored (unknown to this launcher, so "
                               "not applied):\n" + "\n".join(
                                   f"  - {w}" for w in deps["warnings"]))
        for l in lines:
            log(f"deps: {l}")
        self.deps = deps if lines else None
        return self.deps

    def choose_image(self):
        """Pick the base image once the deps file (if any) has been read, and
        tell the session where it came from when that wasn't the default."""
        wanted = (self.deps or {}).get("image")
        self.image, origin = choose_image(self.args.image, wanted)
        log(f"base image: {self.image} ({origin})")
        if wanted and origin == "--image" and wanted != self.image:
            self.deps_note += (f"\n`image: {wanted}` in the file was "
                               f"overridden by the launcher flag "
                               f"`--image {self.image}`.")
        return self.image

    def resolve_usb(self):
        """Decide which USB devices to attach (host only, before any build).

        Requests come from the repo's claude_sandbox_host.yaml; grants come
        only from --usb, the host allowlist or an interactive yes. The host
        file is separate from the deps file, so it never affects image caches.
        """
        a = self.args
        self.usb_devices = []
        if a.no_usb:
            return []
        requests = self.host_config()["usb"]
        try:
            allow = host.load_allowlist(a.usb_allow)
        except ValueError as e:
            raise RuntimeError(f"USB allowlist: {e}") from None
        self.usb_devices = host.resolve_usb(
            requests, a.usb, allow, self.backend.key_repo,
            ask=(lambda r: self.store.ask(
                f"usb:{r['vendor_id']}:{r['product_id']}", ask_usb, r))
            if sys.stdin.isatty() else None)
        for d in self.usb_devices:
            log(f"usb: {d['vendor_id']}:{d['product_id']} "
                f"{'will be attached' if d['approved'] else 'NOT attached (not approved)'}"
                f" ({d['source']})")
        return self.usb_devices

    def resolve_mounts(self):
        """Decide which bind mounts to attach (host only, before any build).

        --mount grants directly. The repo's claude_sandbox_host.yaml can only
        request: each request needs --allow-mounts or a yes at the prompt
        (no TTY and no flag means not attached). --no-mounts ignores both.
        """
        a = self.args
        self.bind_mounts, self.declined_mounts = [], []
        if a.no_mounts:
            return []
        requests = self.host_config()["mounts"]
        granted, declined, skipped = mounts.resolve_requests(
            requests, a.mount, a.allow_mounts,
            (lambda m, d: self.store.ask(
                f"mount:{m.source}:{m.path}:{m.mode}", ask_mount, m, d))
            if sys.stdin.isatty() else None)
        for src, why in skipped:
            log(f"mount request {src!r} ignored: {why}")
        self.bind_mounts, self.declined_mounts = granted, declined
        return granted

    def host_config(self):
        """The parsed claude_sandbox_host.yaml (empty when absent), read and
        validated once per launch; ignored unknown keys are logged here."""
        if self._host_cfg is None:
            raw = self.store.read_file(host.HOST_FILE)
            if raw is None:
                raw = self.backend.read_file(host.HOST_FILE)
            self._host_cfg = host.parse(raw if raw is not None else "")
            for w in self._host_cfg["warnings"]:
                log(f"warning: {host.HOST_FILE}: {w}")
        return self._host_cfg

    def resolve_files(self):
        """Decide which pinned files this launch places (host only, before any
        build, so the prompt comes first).

        Candidates: the deps file's `downloads:` (sha256-pinned, no prompt, as
        for `binaries`) and the host file's `files:` (read from your disk, so
        they need --allow-files or a yes at the prompt; --no-files drops them).
        Entries join deps["files"]: they are installed with the deps and baked
        into the cached image, and their dest/mode/sha256 are part of its cache
        key. The exception is an `on_error: skip` entry that can't be loaded
        and verified right now: it is left out of the image (and its key) and
        placed after the clone on every launch instead.

        In the image refresher, which has no terminal, the host files approved
        are those the launch passed it (`args.approved_file`, see file_pin);
        a launch records them there.
        """
        a = self.args
        self.launch_files, self.declined_files = [], []
        entries = list((self.deps or {}).get("downloads") or [])
        if not getattr(a, "no_files", False):
            entries += self.host_config()["files"]
        elif self.host_config()["files"]:
            self.deps_note += "\n`--no-files`: the host file's `files:` were not placed."
        if not entries:
            return []
        names = [e["name"] for e in entries]
        if len(set(names)) != len(names):
            raise RuntimeError("a `downloads:` name is reused by a host `files:` entry")
        ask = None
        if a.refresh_images:
            def ask(e):
                return file_pin(e) in a.approved_file
        elif sys.stdin.isatty():
            def ask(e):
                return self.store.ask(f"file:{e['name']}:{file_pin(e)}",
                                      ask_file, e)
        granted, self.declined_files = deps_files.resolve(
            entries, getattr(a, "allow_files", False), ask)
        a.approved_file = [file_pin(e) for e in granted if e["url"] is None]
        for e in self.declined_files:
            log(f"file {e['name']} (host path {e['host_path']!r}) not "
                "approved: skipped")
        # (no repo: the work directory is the home itself, nothing to protect)
        workdir = self.backend.workdir() if self.backend.has_repo else None
        ok = []
        for e in granted:
            try:
                deps_files.check_dest(e, workdir)
            except container_deps.DepsError as err:
                if e["on_error"] != "skip":
                    raise
                log(f"warning: file {e['name']} skipped ({err})")
                self.declined_files.append(dict(e, reason=str(err)))
                continue
            ok.append(e)
        # `fail` entries are baked (a failure aborts the launch). `skip` ones
        # are tried here, on the host, before any image work: if the bytes
        # verify they are baked too; if not they stay out of the image, so a
        # transient failure is never frozen into it, and are retried after the
        # clone on every launch.
        bake = []
        for e in ok:
            if e["on_error"] == "skip":
                try:
                    deps_files.load(e)
                except container_deps.DepsError as err:
                    log(f"warning: file {e['name']} not available now "
                        f"({err}); it stays out of the image and is retried "
                        "after the clone")
                    self.launch_files.append(e)
                    continue
            bake.append(e)
        if bake:
            base = self.deps or container_deps.parse("")
            self.deps = dict(base, files=bake)
            self.deps_note += ("\nFiles installed with the deps (sha256-verified):\n"
                               + "\n".join(f"  - `{e['dest']}`" for e in bake))
        return ok

    def place_files(self, workdir):
        """Place the `on_error: skip` files that could not be baked under the
        session user's home (everything else went in with the deps). Called after the clone and before
        Claude credentials are pushed, so nothing placed here can read them. A
        failure is a note for the session, never an abort."""
        notes = deps_files.place(self.box, self.launch_files, workdir, log) \
            if self.launch_files else []
        for e in self.declined_files:
            why = e.get("reason") or (
                f"it reads `{e['host_path']}` on the host and the host user "
                "did not approve that (`--allow-files`)")
            notes.append(f"`{e['dest']}`: **not placed**: {why}")
        if notes:
            self.deps_note += "\nFiles this launch:\n" + "\n".join(
                f"  - {n}" for n in notes)

    def attach_usb(self):
        """Attach approved devices. Runs after install_deps so repo-supplied
        installers never run with hardware present, and before any credential
        exists in the container."""
        for d in self.usb_devices:
            if d["approved"]:
                self.box.add_usb(d["vendor_id"], d["product_id"])

    def attach_mounts(self, workdir):
        """Bind-mount the --mount directories (host-granted only). Same slot
        as USB: after install_deps, before any credential exists."""
        mnts = mounts.check_set(self.bind_mounts, workdir)
        for i, m in enumerate(mnts):
            log(f"mount: {m.source} -> {m.path} ({m.mode})")
            self.box.add_mount(i, m.source, m.path, m.readonly)

    def install_deps(self):
        """Install the deps into this container unless the image has them.

        Runs before the SSH key and Claude credentials exist in the container,
        so installers never see them.
        """
        if self.deps and not self.deps_baked:
            apply_deps(self.box, self.deps)

    def has_prek(self):
        """Whether prek is among the deps installed in this sandbox."""
        return any(b["name"] == "prek"
                   for b in (self.deps or {}).get("binaries", []))

    def has_prek_config(self, workdir):
        """Whether the clone has a `.pre-commit-config.yaml` at its root."""
        return self.box.user_argv(
            ["test", "-f", f"{workdir}/{PREK_CONFIG}"],
            check=False).returncode == 0

    def install_prek_skill(self, workdir):
        """When the repo has a `.pre-commit-config.yaml`, put prek's agent
        skill (one SKILL.md, pinned to the installed prek version by sha256)
        in ~/.claude/skills so the session knows how to drive prek. The host
        downloads and verifies it, so the container needs no `gh`.

        Same slot as run_setup: after the clone, before Claude credentials
        reach the container. Best effort: a failure (offline, hash mismatch)
        is a note for the session, never an abort.
        """
        if not (self.has_prek() and self.has_prek_config(workdir)):
            return
        log(f"installing the prek skill (the repo has a {PREK_CONFIG})")
        try:
            data = container_deps.fetch(container_deps.PREK_SKILL_URL,
                                        container_deps.PREK_SKILL_MAX,
                                        container_deps.PREK_SKILL_SHA256)
            self.box.put_user_file(PREK_SKILL_DEST, data, "0644")
        except (container_deps.DepsError, subprocess.CalledProcessError) as e:
            log(f"warning: couldn't install the prek skill ({e}); continuing")
            self.deps_note += (
                f"\nThe repo has a `{PREK_CONFIG}` but the `prek` skill could "
                "not be installed; use `prek --help`.")
            return
        self.deps_note += (f"\nThe repo has a `{PREK_CONFIG}`: the `prek` "
                           "skill was installed; use it.")

    def run_setup(self, workdir):
        """Run the repo's `setup:` scripts in the container (as the session
        user, in the clone, each launch).

        Called after the clone and before Claude credentials are pushed, so
        the scripts never see them; the repo's own deploy key is present. A
        failing script never aborts the launch: it is logged and reported in
        the sandbox CLAUDE.md so the session can tell the user.
        """
        if not self.deps or not self.deps.get("setup"):
            return
        notes = []
        for s in self.deps["setup"]:
            log(f"setup: running {s['path']} (timeout {s['timeout']}s)")
            r = self.box.user_argv(shell.setup_argv(s), env=s["env"], cwd=workdir,
                                   check=False, input="")  # never waits on a prompt
            if r.returncode == 0:
                notes.append(f"`{s['path']}`: succeeded")
            else:
                why = ("timed out" if r.returncode == 124
                       else f"exited with status {r.returncode}")
                log(f"warning: setup script {s['path']} {why}; continuing")
                notes.append(f"`{s['path']}`: **FAILED** ({why}); re-run it by "
                             "hand and tell the user")
        self.deps_note += "\nSetup results this launch:\n" + "\n".join(
            f"  - {n}" for n in notes)

    def provision_key(self):
        """The backend's network credential (if any), then known_hosts, every
        git setting and, where there are commits to sign, the session's
        signing key: one exec."""
        known = self.backend.provision(self.box, self.name, self.session_id)
        signing = self.backend.has_commits
        r = self.box.user(
            ("mkdir -p ~/.ssh && chmod 700 ~/.ssh && "
             "cat >> ~/.ssh/known_hosts && " if known else "")
            # known_hosts is GitHub's: only then is there an SSH key to use
            + shell.git_config_script(self.args.git_name, self.args.git_email,
                                github_ssh=bool(known))
            + (" && " + provenance.container_script() if signing else ""),
            input=known or None, capture=signing)
        if signing:
            self.record_signing_key(r.stdout)

    def record_signing_key(self, out):
        """Record the public half of the per-session commit-signing key (made
        in the container; the private half never leaves it) on the host, so
        the launcher can later prove which commits this session made. Never
        blocks the launch: without a recorded key its PRs fail the
        provenance check (closed)."""
        try:
            if provenance.save_key(self.backend.key_repo, self.session_id,
                                           (out.strip().splitlines() or [""])[0],
                                           root=self.backend.key_root):
                log(f"warning: replaced the recorded signing key of an earlier "
                    f"session named {self.session_id}; its unmerged PRs will "
                    "fail the provenance check")
        except (OSError, ValueError) as e:
            log(f"warning: couldn't record the session's signing key ({e}); "
                f"its PRs will fail {provenance.CONTEXT}")

    def install_claude(self):
        if self.box.user("command -v claude >/dev/null", check=False).returncode == 0:
            return  # baked into the cached image
        log("installing Claude Code")
        self.box.user(shell.CLAUDE_INSTALL, capture=True)

    def clone(self):
        """Put the code in the container (the backend decides how)."""
        return self.backend.populate(self.box, self.session_id)

    def install_session_tools(self):
        """Put the checker in the sandbox so the session can lint its own
        commits (`sandbox-check`). Only where there are commits to lint."""
        if not self.backend.has_commits:
            return
        # The directories are made as the session user (so they stay theirs);
        # the files then arrive as root in one tar stream: 2 execs, not 9.
        self.box.user("mkdir -p " + shlex.quote(session_tool.SESSION_TOOL_DIR) + " "
                      + shlex.quote(os.path.dirname(session_tool.SESSION_TOOL_BIN)))
        self.box.root_argv(["tar", "-xzf", "-", "-C", "/"],
                           input=session_tool.session_tool_archive(session_tool.session_tool_files(paths.ROOT)))

    def install_skills(self):
        """Copy the submodule skills (okf-generate, okf-consume, ...) into the
        container's ~/.claude/skills. The directories are made as the session
        user so they stay theirs; the files arrive as root in one tar stream."""
        files = skills.skill_files()
        if not files:
            return
        dirs = sorted({os.path.dirname(p) for p, _, _ in files})
        self.box.user("mkdir -p " + " ".join(shlex.quote(d) for d in dirs))
        self.box.root_argv(["tar", "-xzf", "-", "-C", "/"],
                           input=session_tool.session_tool_archive(files))
        log("skills: " + ", ".join(sorted(skills.find_skills())))

    def install_session_docs(self):
        """Copy the session's OKF docs (common/ plus this backend's kind) into
        ~/.claude/docs/sandbox. Directory made as the session user, files
        arrive as root in one tar stream (see session_docs)."""
        files = session_docs.session_doc_files(
            self.backend.kind, only=self.backend.common_docs)
        self.box.user("mkdir -p " + shlex.quote(session_docs.CONTAINER_DOCS))
        self.box.root_argv(["tar", "-xzf", "-", "-C", "/"],
                           input=session_tool.session_tool_archive(files))

    def write_claude_md(self, workdir):
        """Render the --claude-md template into ~/.claude/ in the container."""
        probe = self.box.user(
            "sudo -n true 2>/dev/null && echo sudo=yes || echo sudo=no; "
            "printf 'usb='; for d in /sys/bus/usb/devices/*; do "
            "[ -r $d/idVendor ] && [ -r $d/idProduct ] && "
            "printf '%s:%s ' $(cat $d/idVendor) $(cat $d/idProduct); done; echo; "
            "printf 'tools='; for t in " + " ".join(SANDBOX_TOOLS) + "; do "
            "command -v $t >/dev/null && printf '%s ' $t; done; echo; "
            f"printf 'branch='; git -C {shlex.quote(workdir)} "
            "rev-parse --abbrev-ref HEAD 2>/dev/null || echo",
            capture=True, check=False).stdout
        with open(self.args.claude_md
                  or os.path.join(paths.DATA, self.backend.template)) as f:
            template = f.read()
        md = render.render_claude_md(template, render.parse_probe(probe),
                              container=self.name, workdir=workdir,
                              repo=self.backend.label,
                              read_only=self.args.read_only,
                              access=self.backend.access_lines(
                                  workdir, render.parse_probe(probe)["branch"]),
                              kind=self.backend.kind,
                              deps_note=self.deps_note,
                              session=self.session_id,
                              usb_devices=self.usb_devices, cli=self.cli,
                              mounts=self.bind_mounts,
                              declined_mounts=self.declined_mounts,
                              disk_note=self.disk_note(),
                              ci_note=(render.MATRIX_CI_NOTE
                                       if self.backend.matrix_ci else ""))
        self.box.user("mkdir -p ~/.claude && cat > ~/.claude/CLAUDE.md",
                      input=md)

    def seed_claude(self, workdir, secrets):
        """Pre-answer Claude Code's first-run dialogs (see
        claude_config). Never blocks the launch."""
        state = claude_config.claude_state(
            workdir, secrets, self.backend.trusted())
        r = self.box.user_argv(["python3", "-c",
                                claude_config.MERGE_SCRIPT],
                               input=claude_config.merge_input(state),
                               capture=True, check=False)
        if r.returncode != 0:
            log("warning: couldn't pre-answer Claude Code's first-run "
                f"dialogs: {(r.stderr or '').strip()[-200:]}")

    def push_secrets(self, workdir):
        """Write credentials to a 0600 file in the container via stdin.

        `incus exec --env K=V` would put them on the host's process list.
        Returns a shell prefix that loads and removes the file.
        """
        secrets = credentials.claude_secrets(os.environ, self.args.token_file)
        self.seed_claude(workdir, secrets)
        if not secrets:
            log("no Claude credential found; run /login in the session "
                "(or create one with --setup-token)")
            return ""
        log("passing " + " and ".join(secrets) + " into the sandbox")
        self.box.user(f"umask 077 && cat > {shell.SECRETS_FILE}",
                      input=shell.secrets_script(secrets))
        return f". {shell.SECRETS_FILE} && rm -f {shell.SECRETS_FILE} && "

    def session(self, workdir):
        env = {k: os.environ[k] for k in TERM_ENV_VARS if os.environ.get(k)}
        prompt = None
        while True:
            script = shell.session_script(workdir, self.push_secrets(workdir),
                                    shell=self.args.shell,
                                    model=self.args.model,
                                    tmux=self.args.tmux, resume_prompt=prompt)
            cmd = self.box.user_cmd("bash", "-lc", script, env=env)
            cmd[cmd.index("--cwd") + 1] = workdir

            log("starting session (exit Claude Code to tear everything down)"
                if prompt is None else
                "resuming the session with the final check's failures")
            timing.mark("prompt")
            with sigint_to_child():
                subprocess.run(cmd)
            prompt = self.final_check(workdir)
            if prompt is None:
                prompt = self.watch_ci(workdir)
            if prompt is None:
                return

    def _git(self, workdir):
        """A `git(*args) -> (returncode, stdout)` running in the container."""
        def git(*args):
            argv = ["git", *args]
            if args[0] == "fetch":
                argv = ["timeout", mergecheck.FETCH_TIMEOUT, *argv]
            r = self.box.user_argv(argv, cwd=workdir, capture=True,
                                   check=False)
            return r.returncode, r.stdout or ""
        return git

    def merge_findings(self, workdir):
        """Branches of this session that won't land cleanly on the base (see
        mergecheck), run in the container. [] when all is well or there is
        nothing to land; never raises."""
        if not self.backend.has_commits:
            return []
        git = self._git(workdir)
        try:
            findings, notes = mergecheck.inspect(
                git, self.session_id, remote=self.backend.can_push)
        except Exception as e:  # a broken check must not trap the session
            log(f"warning: couldn't check the branches' mergeability: {e}")
            return []
        for n in notes:
            log(f"mergeability: {n}")
        return findings

    def check_branches(self, workdir):
        """The branches to run the `check:` scripts on: [None] (the checkout
        as it is) unless the session has several branches of its own, which
        each become a PR or import and so each get the scripts. Never raises."""
        if not self.backend.has_commits:
            return [None]
        try:
            branches = mergecheck.session_branches(self._git(workdir),
                                                   self.session_id)
        except Exception as e:
            log(f"warning: couldn't list the session's branches: {e}")
            return [None]
        return branches if len(branches) > 1 else [None]

    def run_checks(self, workdir, checks):
        """Run each script, on each session branch when there are several
        (restoring the checkout after). -> [(entry, code, output, branch)] for
        the failures; branch is None when run on the checkout as it is."""
        branches = self.check_branches(workdir)
        git = self._git(workdir)
        restore = None
        if branches != [None]:
            name = git("symbolic-ref", "--short", "-q", "HEAD")[1].strip()
            restore = (("switch", "-q", name) if name else
                       ("switch", "-q", "--detach",
                        git("rev-parse", "HEAD")[1].strip()))
        failures = []
        try:
            for branch in branches:
                if branch:
                    log(f"final check: switching to {branch}")
                    rc, out = git("switch", "-q", branch)
                    if rc != 0:
                        failures += [(s, rc, f"git switch failed (uncommitted "
                                      f"changes?):\n{out}", branch)
                                     for s in checks]
                        continue
                for s in checks:
                    log(f"final check: running {s['path']}"
                        + (f" on {branch}" if branch else "")
                        + f" (timeout {s['timeout']}s; "
                        "Ctrl-C skips it and tears down)")
                    cmd = self.box.user_cmd(*(s.get("argv") or shell.setup_argv(s)),
                                            env=s["env"])
                    cmd[cmd.index("--cwd") + 1] = workdir
                    code, out = resume.run_streaming(cmd)
                    if code != 0:
                        failures.append((s, code, out, branch))
        finally:
            if restore:
                git(*restore)
        return failures

    def final_check(self, workdir):
        """Run the repo's `check:` scripts, and the launcher's own
        mergeability check of the session's branches, now that Claude has
        exited, while the container and its deploy key are still alive.
        Returns the prompt to resume Claude with when something failed and the
        user wants that, else None. Ctrl-C skips the check (and tears down)."""
        a = self.args
        checks = list((self.deps or {}).get("check") or [])
        if a.shell or a.no_final_check:
            return None
        if self.has_prek() and self.has_prek_config(workdir):
            checks.append(PREK_CHECK)   # built in: after the repo's own checks
        failures = self.run_checks(workdir, checks) if checks else []
        merge = self.merge_findings(workdir)
        if not failures and not merge:
            if checks:
                log("final check passed")
            return None
        names = [s["path"] + (f" on {br}" if br else "")
                 for s, _, _, br in failures]
        if merge:
            names.append("mergeability: "
                         + ", ".join(sorted({b for b, _ in merge})))
        log(f"final check FAILED: {', '.join(names)}")
        if not resume.ask_resume(names):
            log("not resuming: tearing down with the check failing (what "
                + ("was pushed still becomes a PR" if self.backend.can_push
                   else "was committed is still imported")
                + "; say so in review)")
            return None
        return resume.resume_prompt(failures, can_push=self.backend.can_push,
                                    merge_findings=merge)

    def ci_watch_wanted(self):
        a = self.args
        if a.shell or a.no_watch_ci or not self.backend.ci_repo:
            return False
        if not sys.stdin.isatty():
            log("not watching CI: no terminal to ask on (the PRs open at exit)")
            return False
        return True

    def watch_ci(self, workdir):
        """Open the PRs while the session is alive, wait for CI on them, and
        return the prompt to resume Claude with when it failed and the user
        wants that, else None. Ctrl-C skips the wait (and tears down); it
        never raises. See ci_watch for the rules."""
        if not self.ci_watch_wanted():
            return None
        try:
            return self._watch_ci(workdir)
        except KeyboardInterrupt:
            log("CI watch skipped (Ctrl-C); tearing down")
        except Exception as e:  # a broken watch must not trap the session
            log(f"warning: CI watch failed, tearing down: {e}")
        return None

    def _watch_ci(self, workdir):
        be, git = self.backend, self._git(workdir)
        if self._ci_stack:
            prompt = self.restack(workdir, git, *self._ci_stack)
            if prompt:
                return prompt
            self._ci_stack = None
        if self._ci_rounds >= ci_watch.MAX_ROUNDS:
            log(f"CI still failing after {ci_watch.MAX_ROUNDS} watches: "
                "not watching again")
            return None
        first = not be.landed_early
        if not first:
            be.recheck_sensitive()   # the session pushed since the PRs opened
        log("opening the PRs now so CI can run before teardown")
        landed = be.land_early(self.session_id, interactive=first)
        if not landed:
            return None
        branches = [r.branch for r in landed if r.outcome in ("opened", "exists")
                    and r.branch in be.land_baseline]
        if not branches:
            return None
        rc, _ = git("fetch", "-q", "origin")
        if rc != 0:
            log("warning: couldn't fetch origin; not watching CI")
            return None
        tips = {}
        for b in branches:
            rc, out = git("rev-parse", "--verify", "-q",
                          f"refs/remotes/origin/{b}^{{commit}}")
            if rc == 0 and ci_watch.SHA_RE.fullmatch(out.strip()):
                tips[b] = out.strip()
        if not tips:
            return None
        parents = ci_watch.stack_parents(
            sorted(tips), ci_watch.make_is_ancestor(git, tips))
        self._ci_rounds += 1
        a = self.args
        log(f"watching CI on {len(tips)} PR(s) (Ctrl-C skips the wait and "
            f"tears down; gives up after {a.ci_start_timeout:g} min if "
            f"nothing starts, {a.ci_timeout:g} min overall)")
        states = ci_watch.watch(
            parents, lambda b: github_checks.check_runs(be.ci_repo, tips[b]),
            a.ci_start_timeout * 60, a.ci_timeout * 60, say=log)
        for line in ci_watch.summary_lines(states, parents):
            log(line)
        for b, why in ci_watch.stuck(states):
            log(f"CI for {b}: {why}; not reopening the session for that")
        roots = ci_watch.failed_roots(parents, states)
        if not roots:
            log("CI watch finished: nothing to fix")
            return None
        if not resume.ask_resume(roots, what="CI"):
            log("not resuming: tearing down with CI failing (the PRs stay "
                "open; say so in review)")
            return None
        failures = [(b, self.job_logs(be.ci_repo, tips[b])) for b in roots]
        self._ci_stack = (parents, tips)
        return ci_watch.resume_text(failures, parents)

    def job_logs(self, repo, sha):
        """[(job name, log)] for a commit's failed jobs (some may be missing:
        a log that can't be fetched is skipped)."""
        out: list = []
        for run in github_checks.check_runs(repo, sha):
            if run["conclusion"] != "failure" or len(out) >= ci_watch.MAX_JOBS_SHOWN:
                continue
            try:
                out.append((run["name"], github_checks.failed_log(repo, run["id"])))
            except Exception as e:
                log(f"couldn't fetch the log of {run['name']}: {e}")
        return out

    def restack(self, workdir, git, parents, old_tips):
        """After a CI fix: rebase the branches stacked on a fixed one onto it
        and push them. Returns a resume prompt for rebases that didn't go
        through, else None."""
        name = git("symbolic-ref", "--short", "-q", "HEAD")[1].strip()
        restore = (("switch", "-q", name) if name else
                   ("switch", "-q", "--detach", git("rev-parse", "HEAD")[1].strip()))
        try:
            rebased, conflicts = ci_watch.restack(git, parents, old_tips)
            for b in rebased:
                log(f"restacked {b}; pushing")
                rc, out = git("push", "--force-with-lease", "origin", b)
                if rc != 0:
                    conflicts.append((b, "rebased, but the push failed: "
                                      + resume.tail_text(out, 300)))
        finally:
            git(*restore)
        return ci_watch.restack_text(conflicts) if conflicts else None

    def setup_token(self):
        """Run `claude setup-token` interactively, then save the pasted token."""
        env = {k: os.environ[k] for k in TERM_ENV_VARS if os.environ.get(k)}
        log("running `claude setup-token`: sign in in your browser, then "
            "copy the token it prints")
        with sigint_to_child():
            subprocess.run(self.box.user_cmd("bash", "-lc",
                                             "claude setup-token", env=env))
        token = getpass.getpass(
            "\nPaste the token (input hidden, empty to cancel): ").strip()
        if not token:
            log("no token entered; nothing saved")
            return 1
        if not token.startswith("sk-ant-"):
            log("warning: that doesn't look like a Claude token; saving anyway")
        credentials.save_token_file(self.args.token_file, token)
        log(f"saved token to {self.args.token_file} (mode 600)")
        return 0

    def report_host_warnings(self):
        """Repeat the launch warnings at exit, where a long session hasn't
        scrolled them away. Never raises."""
        warnings = self.backend.host_warnings
        if warnings:
            print("\nrepo warnings (for you; the session was not told):\n"
                  + "\n".join(f"  - {w}" for w in warnings),
                  file=sys.stderr)

    def export(self):
        """Copy the work out of the still-running container (after the
        session, before teardown); a no-op for backends that push."""
        if self.container_up:
            self.backend.export(self.box, self.session_id)

    def land(self):
        """Bring the session's work back (PRs, or an import). Runs AFTER
        teardown, so nothing the session left running can change it. Never
        raises."""
        # A kept work volume goes once its work is safe, but only after the
        # background delete has finished (wait_volumes), never beside it.
        self._release_kept = bool(self.backend.land(self.session_id))

    def teardown(self):
        if self._torn_down:
            return
        self._torn_down = True
        self.backend.revoke()  # never raises: container cleanup always runs
        if self.container_up:
            self.box.delete()
            log(f"destroyed container {self.name}")
        # Volumes can only go once the instance no longer uses them, and
        # incus removes it asynchronously, so this can retry for a while.
        # Landing needs none of it: run it beside landing, and make
        # wait_volumes() (called last, in a finally) the point where it is
        # known to have finished.
        if self.volumes.created:
            self._volumes_thread = threading.Thread(
                target=self._delete_volumes, name="volume-delete")
            self._volumes_thread.start()

    def _delete_volumes(self):
        try:
            self.volumes.delete()
        except Exception as e:  # a thread's exception would otherwise vanish
            log(f"WARNING: volume cleanup failed ({e}); "
                "the next launch will sweep leaked volumes")

    def wait_volumes(self):
        """Block until the background volume delete has finished. Always call
        this before the launcher exits, so cleanup is never left half done."""
        t, self._volumes_thread = self._volumes_thread, None
        if t is not None:
            t.join()
        if self._release_kept:
            self._release_kept = False
            self.volumes.release()


def ask_usb(req):
    """Interactive approval of one repo-requested device (default: no)."""
    print(f"\nThe repo requests USB device "
          f"\033[1m{req['vendor_id']}:{req['product_id']}\033[0m "
          f"(name {req['name']!r}).\nIts description (from the repo, "
          f"untrusted): {host.display_text(req['description'])}\n"
          "Attach it to the sandbox? Only approve hardware you own and trust.",
          file=sys.stderr)
    try:
        return input("Attach? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return None  # a no, not to be remembered


def ask_mount(mount, description):
    """Interactive approval of one repo-requested bind mount (default: no)."""
    kind = ("\033[1mREAD-WRITE\033[0m: the session can change or delete "
            "these files" if not mount.readonly else "read-only")
    print(f"\nThe repo requests a host directory mount:\n"
          f"  host:      {host.display_text(mount.source)}\n"
          f"  container: {mount.path}  ({kind})\n"
          f"Its description (from the repo, untrusted): "
          f"{host.display_text(description)}\n"
          "Only approve directories you are happy for the session to see.",
          file=sys.stderr)
    try:
        return input("Mount? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return None  # a no, not to be remembered


def ask_nesting(request):
    """Interactive approval of the repo's nesting request (default: no)."""
    print("\nThe repo requests nested containers (containers inside the "
          "sandbox):\n"
          f"  its description (from the repo, untrusted): "
          f"{host.display_text(request['description']) or '(none)'}\n"
          "This sets security.nesting=true. It loosens the container's "
          "confinement: more of the host kernel (mounts, user namespaces, "
          "syscall filtering) is reachable by code running in the sandbox, so "
          "a kernel or Incus bug is easier to exploit from inside. Approve "
          "only for repos and sessions you trust.", file=sys.stderr)
    try:
        return input("Allow nesting? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return None  # a no, not to be remembered


def file_pin(entry):
    """What an approval of a host file covers: where it is read from and put,
    its mode and its content. Any change needs a new approval."""
    return repo_config.digest(entry["host_path"], entry["dest"], entry["mode"],
                              entry["sha256"])


def ask_file(entry):
    """Interactive approval of one repo-requested host file (default: no)."""
    print(f"\nThe repo asks to copy a file from this machine into the sandbox:\n"
          f"  host:      {host.display_text(entry['host_path'])}\n"
          f"  sandbox:   {entry['dest']}  (mode {entry['mode']})\n"
          f"  sha256:    {entry['sha256']}\n"
          "The content must match that hash exactly. Only approve files you "
          "are happy for the session (and anything it runs) to read.",
          file=sys.stderr)
    try:
        return input("Copy it? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return None  # a no, not to be remembered


def make_backend(args):
    """The Backend for these arguments (see backends_base)."""
    if getattr(args, "local", None):
        return LocalBackend(args)
    if getattr(args, "no_repo", False):
        return NoRepoBackend(args)
    return GitHubBackend(args)
