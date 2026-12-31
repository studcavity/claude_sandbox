"""update.py - keep the installed `csbx` current from GitHub Releases. Host side;
never blocks a launch.

csbx is installed with `uv tool install` from a release wheel. A release is a
tag plus one `claude_sandbox-<version>-py3-none-any.whl` asset; it is a
pre-release until someone unchecks that box in GitHub, which is what makes it
stable. Two channels follow from that:

  stable       the highest-versioned release that is not marked pre-release
  pre-release  the highest-versioned release of any kind (opt-in)

On boot the launcher asks the releases API (at most every few hours, cached),
and on a terminal offers to install a newer one; `--self-update` does it
without asking. Installing = download the wheel, check its sha256 against the
digest GitHub computed for the asset, then `uv tool install --force` that file
and re-exec. A development checkout (git working copy) is never touched: it is
updated with git.

Why this is its own small module and not PyGithub or `gh`: it is one
unauthenticated read of a public repo that must work before any login, with a
short timeout, so stdlib `urllib` is all it needs. Pure decisions (parsing,
channel choice, install-mode detection) are separate from the I/O so they are
tested without a network.
"""
import dataclasses
import fcntl
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

from packaging.utils import InvalidWheelFilename, parse_wheel_filename
from packaging.version import InvalidVersion, Version

from claude_sandbox import paths
from claude_sandbox.util import log

REPO = "studcavity/claude_sandbox"
API_URL = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
DIST_NAME = "claude-sandbox"

STABLE, PRE_RELEASE = "stable", "pre-release"
CHANNELS = (STABLE, PRE_RELEASE)

SKIP_ENV = "CSBX_SKIP_UPDATE_CHECK"       # set on the post-update re-exec
CHANNEL_ENV = "CSBX_UPDATE_CHANNEL"       # overrides the saved channel

FETCH_TIMEOUT = 5            # seconds: the boot-time check must not hang a launch
DOWNLOAD_TIMEOUT = 120
INSTALL_TIMEOUT = 300
CACHE_TTL = 6 * 3600         # a successful answer is reused this long
RETRY_AFTER = 15 * 60        # after a failed fetch, don't try again for this long
MAX_API_BYTES = 2_000_000
MAX_WHEEL_BYTES = 50_000_000

DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")


class UpdateError(Exception):
    """An update step failed in a way worth telling the user about."""


@dataclasses.dataclass(frozen=True)
class Release:
    version: Version
    tag: str
    prerelease: bool
    filename: str     # the wheel's file name (uv needs it intact)
    url: str
    sha256: str       # hex, from GitHub's digest of the asset
    size: int


# --- pure decisions -------------------------------------------------------- #
def current_version():
    """The installed version, or None (not installed, or not a real version)."""
    try:
        return Version(importlib.metadata.version(DIST_NAME))
    except (importlib.metadata.PackageNotFoundError, InvalidVersion):
        return None


def version_string():
    v = current_version()
    return f"csbx {v}" if v else "csbx (not installed from a release)"


def parse_release(raw):
    """One entry of the releases API -> Release, or None when it is not one we
    would install: a draft, a tag that isn't a version, or no usable wheel.

    The wheel must be named for this project and the tag's version, be served
    from this repo's own release downloads, and carry a sha256 digest: anything
    less could not be verified, so it is ignored rather than trusted."""
    if not isinstance(raw, dict) or raw.get("draft"):
        return None
    tag = raw.get("tag_name")
    if not isinstance(tag, str):
        return None
    try:
        version = Version(tag[1:] if tag[:1] in "vV" else tag)
    except InvalidVersion:
        return None
    for asset in raw.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name, url = asset.get("name"), asset.get("browser_download_url")
        digest, size = asset.get("digest"), asset.get("size")
        if not (isinstance(name, str) and name.endswith(".whl")
                and isinstance(url, str) and isinstance(digest, str)
                and isinstance(size, int) and 0 < size <= MAX_WHEEL_BYTES):
            continue
        try:
            dist, wheel_version, _, _ = parse_wheel_filename(name)
        except InvalidWheelFilename:
            continue
        m = DIGEST_RE.match(digest)
        if (str(dist) != DIST_NAME or wheel_version != version or not m
                or not url.startswith(DOWNLOAD_PREFIX)
                or url.rsplit("/", 1)[-1] != name or asset.get("state") not in (None, "uploaded")):
            continue
        return Release(version, tag, bool(raw.get("prerelease")), name, url,
                       m.group(1), size)
    return None


def parse_releases(payload):
    return [r for r in map(parse_release, payload if isinstance(payload, list) else [])
            if r]


def latest(releases, channel):
    """The highest-versioned release the channel allows, or None."""
    allowed = [r for r in releases if channel == PRE_RELEASE or not r.prerelease]
    return max(allowed, key=lambda r: r.version, default=None)


def newer(releases, channel, current):
    """The release to offer, or None when `current` is at or past the channel's latest."""
    best = latest(releases, channel)
    return best if best and best.version > current else None


def install_mode(prefix=None, checkout=None):
    """How this copy got here: 'checkout' (a git working copy: git updates it),
    'uv-tool' (installed with `uv tool install`: uv leaves a receipt in the
    environment) or 'other' (pip, pipx, a system package: not ours to touch)."""
    if paths.is_checkout() if checkout is None else checkout:
        return "checkout"
    prefix = sys.prefix if prefix is None else prefix
    return "uv-tool" if os.path.isfile(os.path.join(prefix, "uv-receipt.toml")) else "other"


def install_argv(wheel_path, uv="uv"):
    """`--force` replaces the executable; `--reinstall` makes uv rebuild the
    environment from this file even when it thinks the package is satisfied."""
    return [uv, "tool", "install", "--force", "--reinstall", wheel_path]


def reexec_argv(argv, python=None):
    """The command that restarts this launch under the (new) install."""
    return [python or sys.executable, "-m", "claude_sandbox", *argv[1:]]


# --- state on the host ------------------------------------------------------ #
def _dir(env_var, fallback):
    return os.path.join(os.environ.get(env_var) or os.path.expanduser(fallback),
                        "claude_sandbox")


def cache_dir():
    return _dir("XDG_CACHE_HOME", "~/.cache")


def settings_path():
    return os.path.join(_dir("XDG_CONFIG_HOME", "~/.config"), "settings.json")


def load_channel(environ=None, path=None):
    """The channel in force: $CSBX_UPDATE_CHANNEL, else the saved one, else stable."""
    environ = os.environ if environ is None else environ
    if environ.get(CHANNEL_ENV) in CHANNELS:
        return environ[CHANNEL_ENV]
    try:
        with open(path or settings_path()) as f:
            channel = json.load(f).get("update_channel")
    except (OSError, ValueError, AttributeError):
        return STABLE
    return channel if channel in CHANNELS else STABLE


def save_channel(channel, path=None):
    if channel not in CHANNELS:
        raise ValueError(f"unknown update channel {channel!r} (use one of {', '.join(CHANNELS)})")
    path = path or settings_path()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    try:
        with open(path) as f:
            settings = json.load(f)
        if not isinstance(settings, dict):
            settings = {}
    except (OSError, ValueError):
        settings = {}
    settings["update_channel"] = channel
    _write_json(path, settings)


def _write_json(path, data):
    """Atomic: a concurrent launch sees the old file or the new one, never half."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def read_cache(path):
    """-> (checked_at, ok, raw API list); (0, False, []) when absent or unreadable.
    The raw list is cached, not the parsed releases, so what is read back goes
    through the same checks (`parse_releases`) as a fresh answer."""
    try:
        with open(path) as f:
            d = json.load(f)
        raw = d["releases"]
        if not isinstance(raw, list):
            raise TypeError("releases is not a list")
        return float(d["checked_at"]), bool(d["ok"]), raw
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0, False, []


def cache_is_fresh(checked_at, ok, now):
    return now - checked_at < (CACHE_TTL if ok else RETRY_AFTER)


# --- network ---------------------------------------------------------------- #
def _read_capped(resp, limit):
    data = resp.read(limit + 1)
    if len(data) > limit:
        raise UpdateError(f"response larger than {limit} bytes")
    return data


def fetch_releases(urlopen=urllib.request.urlopen):
    """The public releases list as GitHub sent it (a list of dicts).
    UpdateError on any failure."""
    req = urllib.request.Request(API_URL, headers={
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "csbx-update-check",   # generic: nothing about the user
    })
    try:
        with urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            raw = json.loads(_read_capped(resp, MAX_API_BYTES))
    except (OSError, ValueError, UpdateError) as e:
        raise UpdateError(str(e) or type(e).__name__) from None
    if not isinstance(raw, list):
        raise UpdateError("unexpected response from the releases API")
    return raw


def known_releases(now=time.time, fetch=fetch_releases, cache_path=None, force=False):
    """The releases, from the cache when it is fresh, else the network (the
    stale list is kept when that fails). -> ([Release], error or None)."""
    path = cache_path or os.path.join(cache_dir(), "update-check.json")
    checked_at, ok, cached = read_cache(path)
    if not force and cache_is_fresh(checked_at, ok, now()):
        return parse_releases(cached), None
    try:
        raw, err = fetch(), None
    except UpdateError as e:
        raw, err = cached, str(e)
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        _write_json(path, {"checked_at": now(), "ok": err is None, "releases": raw})
    except OSError:
        pass                      # a cache that can't be written is only slower
    return parse_releases(raw), err


def download_wheel(release, dest_dir, urlopen=urllib.request.urlopen):
    """Download the release's wheel into `dest_dir` and check it against GitHub's
    digest before it is ever handed to uv. -> the file's path. Older wheels stay
    until the install has worked (`prune_wheels`): uv's receipt for the tool
    still points at one of them."""
    os.makedirs(dest_dir, mode=0o700, exist_ok=True)
    final = os.path.join(dest_dir, release.filename)
    sha = hashlib.sha256()
    fd, tmp = tempfile.mkstemp(dir=dest_dir, prefix=".download-")
    try:
        with os.fdopen(fd, "wb") as out, urlopen(
                urllib.request.Request(release.url, headers={"User-Agent": "csbx-update"}),
                timeout=DOWNLOAD_TIMEOUT) as resp:
            total = 0
            for chunk in iter(lambda: resp.read(65536), b""):
                total += len(chunk)
                if total > release.size or total > MAX_WHEEL_BYTES:
                    raise UpdateError("download is larger than the release says")
                sha.update(chunk)
                out.write(chunk)
        if total != release.size or sha.hexdigest() != release.sha256:
            raise UpdateError(f"{release.filename} does not match the digest GitHub "
                              "published for it; not installing")
        os.replace(tmp, final)
    except OSError as e:
        raise UpdateError(f"download failed: {e}") from None
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return final


def prune_wheels(keep):
    """Delete the other wheels beside `keep`: the one uv's receipt points at now."""
    dest = os.path.dirname(keep)
    try:
        for name in os.listdir(dest):
            if name.endswith(".whl") and name != os.path.basename(keep):
                os.unlink(os.path.join(dest, name))
    except OSError:
        pass                      # leftovers only cost disk


_held: list = []   # open lock files: a lock lasts as long as its file stays open


def lock_path():
    return os.path.join(cache_dir(), "session.lock")


def hold_session_lock(path=None):
    """Mark this process as a running csbx: a shared lock held until it exits.
    An update replaces the tool's whole environment, which a running session
    still imports from (it loads modules lazily while landing PRs and tearing
    down), so `install` refuses while any such lock is held. Waits only while an
    install is in progress. Best effort: if the file can't be locked, carry on."""
    path = path or lock_path()
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        f = open(path, "a")
        fcntl.flock(f, fcntl.LOCK_SH)
    except OSError:
        return
    _held.append(f)


def install(release, run=subprocess.run, which=shutil.which, download=download_wheel,
            path=None):
    """Install `release` over this tool environment. UpdateError if it can't,
    including when other csbx processes are running (see hold_session_lock)."""
    uv = which("uv")
    if not uv:
        raise UpdateError("`uv` is not on PATH (https://docs.astral.sh/uv/)")
    path = path or lock_path()
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        lock = open(path, "a")
    except OSError as e:
        raise UpdateError(f"couldn't open the update lock: {e}") from None
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        lock.close()
        if isinstance(e, BlockingIOError):
            raise UpdateError("other csbx sessions are running: update when they have "
                              "finished (it replaces the code they are running)") from None
        raise UpdateError(f"couldn't take the update lock: {e}") from None
    with lock:                    # held through the install; closing it releases it
        wheel = download(release, os.path.join(cache_dir(), "wheels"))
        try:
            r = run(install_argv(wheel, uv), timeout=INSTALL_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise UpdateError(f"uv failed: {e}") from None
        if r.returncode:
            raise UpdateError(f"uv tool install exited {r.returncode}")
        prune_wheels(wheel)


# --- the two entry points ---------------------------------------------------- #
def describe(release, current, channel):
    kind = "pre-release" if release.prerelease else "stable release"
    return (f"csbx {release.version} ({kind}) is available; you have {current} "
            f"[{channel} channel].")


def check_for_updates(argv, interactive, ask, environ=None, execv=os.execv,
                      mode=None, current=None, releases=known_releases,
                      do_install=install):
    """On boot: tell the user about a newer release and, on a terminal, offer to
    install it and restart. Declined, offline or failed all just continue with
    the current version."""
    environ = os.environ if environ is None else environ
    if environ.get(SKIP_ENV):
        return
    mode = mode or install_mode()
    current = current or current_version()
    if mode == "checkout" or current is None:
        return                              # developers update with git
    channel = load_channel(environ)
    found, err = releases()
    if err:
        log(f"note: couldn't check for updates ({err})")
    release = newer(found, channel, current)
    if release is None:
        return
    log("NOTICE: " + describe(release, current, channel))
    if mode != "uv-tool":
        log(f"not a `uv tool` install, so csbx won't touch it: reinstall with `uv tool install --force {release.url}`")
        return
    if not interactive:
        log("run `csbx --self-update` to install it.")
        return
    if ask("Update now? [y/N] ").strip().lower() not in ("y", "yes"):
        log("continuing with the current version.")
        return
    try:
        do_install(release)
    except UpdateError as e:
        log(f"update failed ({e}); continuing with the current version.")
        return
    log(f"updated to {release.version}; restarting.")
    environ[SKIP_ENV] = "1"
    execv(sys.executable, reexec_argv(argv))


def self_update(environ=None, mode=None, current=None, releases=known_releases,
                do_install=install):
    """`csbx --self-update`: install the channel's latest now (no prompt, cache
    ignored). -> exit status."""
    environ = os.environ if environ is None else environ
    mode = mode or install_mode()
    current = current or current_version()
    if mode == "checkout":
        print("this is a development checkout: update it with git.", file=sys.stderr)
        return 1
    if mode != "uv-tool" or current is None:
        print("csbx wasn't installed with `uv tool install`, so it can't update "
              "itself: reinstall from the latest release (docs/host/guides/"
              "install-and-update.md).", file=sys.stderr)
        return 1
    channel = load_channel(environ)
    found, err = releases(force=True)
    if err:
        print(f"error: couldn't read the releases ({err})", file=sys.stderr)
        return 1
    release = newer(found, channel, current)
    if release is None:
        log(f"csbx {current} is the latest {channel} release.")
        return 0
    log(describe(release, current, channel))
    try:
        do_install(release)
    except UpdateError as e:
        print(f"error: update failed: {e}", file=sys.stderr)
        return 1
    log(f"updated to {release.version}.")
    return 0
