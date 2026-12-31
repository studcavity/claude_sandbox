"""repo_config.py - a per-repo store on the host, outside the repo. Stdlib only.

Each repo gets a directory under `$XDG_CONFIG_HOME/claude_sandbox/repos/`:
  config.json              remembered flags and remembered prompt answers
  claude_sandbox_deps.yaml   optional: used instead of the repo's own file
  claude_sandbox_host.yaml   optional: ditto, for repos you don't want to put
                             these files in

It lives on the host and only you write it, so what it holds is your grant, not
the repo's request. Answers are keyed by the *content* being approved (a mount's
paths and mode, a file's hash, ...), so a repo that changes its request is asked
again. `--forget-config` deletes the directory; `--no-saved-config` ignores it.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile

ROOT = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "claude_sandbox", "repos")

# Flags worth remembering: what you enable or decline for a repo. One-off
# things (--name, --shell, --timings, --rebuild, ...) are deliberately absent.
# So are the --allow-* flags: saved, they would approve whatever the repo asks
# for next, where a remembered answer covers only the request you saw.
SAVED_FLAGS = (
    "nesting", "mount", "no_mounts",
    "usb", "no_usb", "no_files", "no_deps", "tmux",
    "read_only", "no_pr", "no_final_check", "no_provenance",
    "no_hardening_prompt", "no_protect_prompt",
    "image", "model", "disk_size", "volume_size",
)


def store_name(key):
    """A directory name for a repo key (`owner/name` or a local path): safe
    characters, plus a hash so different keys never collide."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", key).strip("._")[:60] or "repo"
    return f"{slug}-{hashlib.sha256(key.encode()).hexdigest()[:8]}"


def key_of(args):
    """The repo a launch is about, or None (no repo, nothing to remember)."""
    return getattr(args, "repo", None) or getattr(args, "local", None) or None


def store_dir(key, root=None):
    return os.path.join(root or ROOT, store_name(key))


def forget(key, root=None):
    """Delete a repo's whole store, deps/host files included. Not a Store
    method: a corrupt config.json must not stop it being deleted."""
    try:
        shutil.rmtree(store_dir(key, root))
    except FileNotFoundError:
        pass


class Store:
    def __init__(self, key, root=None):
        self.key = key
        self.dir = store_dir(key, root)
        self.path = os.path.join(self.dir, "config.json")
        self.data = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except FileNotFoundError:
            d = {}
        except (OSError, ValueError) as e:
            raise ValueError(f"{self.path}: unreadable ({e}); fix or delete "
                             "it (or run with --forget-config)") from None
        if not isinstance(d, dict):
            raise ValueError(f"{self.path}: not a JSON object")
        for k in ("flags", "answers"):
            if not isinstance(d.get(k), dict):
                d[k] = {}
        return d

    def _update(self, section, change):
        """Replace one section with `change(its value on disk)`. Read and
        write happen under a lock, so sessions running at once don't drop each
        other's saves."""
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        with open(os.path.join(self.dir, "lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self._load()
            data[section] = change(data[section])
            fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, sort_keys=True)
                f.write("\n")
            os.replace(tmp, self.path)
            self.data = data

    # -- files that stand in for the repo's own ---------------------------------
    def read_file(self, name):
        try:
            with open(os.path.join(self.dir, name), "rb") as f:
                return f.read()
        except FileNotFoundError:
            return None

    # -- flags ----------------------------------------------------------------------
    def flags(self):
        return {k: v for k, v in self.data["flags"].items() if k in SAVED_FLAGS}

    def remember_flags(self, flags):
        self._update("flags", lambda _: dict(flags))

    # -- prompt answers -------------------------------------------------------------
    def remembered(self, key):
        v = self.data["answers"].get(key)
        return v if isinstance(v, bool) else None

    def remember(self, key, answer):
        self._update("answers", lambda old: {**old, key: bool(answer)})

    def ask(self, key, ask, *a):
        """`ask(*a)`'s answer, unless one is remembered for `key`."""
        known = self.remembered(key)
        if known is not None:
            return known
        answer = ask(*a)
        self.remember(key, answer)
        return answer


class NullStore:
    """No repo, or --no-saved-config: nothing is read, nothing is written."""
    key = None
    dir = None

    def read_file(self, name):
        return None

    def remembered(self, key):
        return None

    def ask(self, key, ask, *a):
        return ask(*a)


def of(args):
    """The store a launch uses (set by cli.main; a null one when absent)."""
    return getattr(args, "store", None) or NullStore()


def digest(*parts):
    """A short key part for content that may be long or odd (a hash, a list)."""
    return hashlib.sha256("\0".join(map(str, parts)).encode()).hexdigest()[:16]


# -- applying saved flags to parsed arguments ----------------------------------
def _convert(parser, dest, value, warn=print):
    """Saved JSON back to what argparse would have produced, so a saved value
    is validated by the same `type` a typed one is. A saved list item that no
    longer validates (a mount whose directory is gone) is dropped with a
    warning rather than blocking every launch."""
    act = next((x for x in parser._actions if x.dest == dest), None)
    conv = (act.type if act and act.type else (lambda v: v))
    if not isinstance(value, list):
        return conv(value) if isinstance(value, str) else value
    out = []
    for v in value:
        try:
            out.append(conv(v))
        except (argparse.ArgumentTypeError, ValueError) as e:
            warn(f"warning: saved --{dest.replace('_', '-')} {v!r} dropped: {e}")
    return out


def _jsonable(value):
    if hasattr(value, "source") and hasattr(value, "mode"):  # a BindMount
        return f"{value.source}:{value.path}:{value.mode}"
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    return value


def apply_saved(parser, args, saved):
    """Fill in flags the command line left at their default from `saved`
    (list flags are joined). Returns the flags in force, to save back."""
    in_force = {}
    for dest in SAVED_FLAGS:
        if not hasattr(args, dest):
            continue
        default, given = parser.get_default(dest), getattr(args, dest)
        if isinstance(given, list):
            old = _convert(parser, dest, saved.get(dest, []))
            merged = list(old) + [g for g in given if g not in old]
            setattr(args, dest, merged)
            if merged:
                in_force[dest] = _jsonable(merged)
        else:
            if given == default and dest in saved:
                setattr(args, dest, _convert(parser, dest, saved[dest]))
            if getattr(args, dest) != default:
                in_force[dest] = _jsonable(getattr(args, dest))
    return in_force
