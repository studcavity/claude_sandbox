"""repo_config.py - a per-repo store on the host, outside the repo. Stdlib only.

Each repo gets a directory under `$XDG_CONFIG_HOME/claude_sandbox/repos/`:
  config.json              remembered flags and remembered prompt answers
  claude_sandbox_deps.yaml   optional: used instead of the repo's own file
  claude_sandbox_host.yaml   optional: ditto, for repos you don't want to put
                             these files in

It lives on the host and only you write it, so what it holds is your grant, not
the repo's request. Answers are keyed by the *content* being approved (a mount's
paths and mode, a file's hash, ...), so a repo that changes its request is asked
again. `--forget-config` deletes config.json, never your two files;
`--no-saved-config` ignores all three.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import tempfile

from claude_sandbox.util import log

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

# Typing the first asks for something, so it drops a saved second ("none").
OVERRIDES = {"mount": "no_mounts", "allow_mounts": "no_mounts",
             "usb": "no_usb", "allow_files": "no_files"}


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
    """Delete a repo's saved flags and answers. The deps/host files put there
    by hand stay: they may be the only copy. Not a Store method: a corrupt
    config.json must not stop it being deleted."""
    try:
        os.unlink(os.path.join(store_dir(key, root), "config.json"))
    except FileNotFoundError:
        pass


class Store:
    pending: tuple = ({}, ())   # (typed, unsave) flags commit() will write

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
        other's saves. A failure is only a warning: by now a launch may have
        built everything, and losing a saved setting beats losing that."""
        try:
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
        except (OSError, ValueError) as e:
            log(f"warning: couldn't save to {self.path}: {e}")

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

    def keep(self, typed, unsave=()):
        """Hold this launch's flag changes until commit()."""
        self.pending = (typed, unsave)

    def commit(self):
        """Write the flag changes, once the launch has worked: a mistyped image
        or a clashing mount is never saved. -> the flags now saved if they
        changed, else None."""
        typed, unsave = self.pending
        if not (typed or unsave):
            return None
        before = self.flags()
        self._update("flags", lambda old: merge_flags(old, typed, unsave))
        return self.flags() if self.flags() != before else None

    # -- prompt answers -------------------------------------------------------------
    def remembered(self, key):
        v = self.data["answers"].get(key)
        return v if isinstance(v, bool) else None

    def remember(self, key, answer):
        self._update("answers", lambda old: {**old, key: bool(answer)})

    def ask(self, key, ask, *a, replay_yes=True):
        """`ask(*a)`'s answer as a bool, unless one is remembered for `key`.
        None from `ask` (no input) is a no that isn't remembered.
        replay_yes=False is for a yes that changes something outside the
        sandbox: only a no is remembered, so the change is never made again
        without asking."""
        known = self.remembered(key)
        if known is False or (known and replay_yes):
            shown = "".join(c if c.isprintable() else "?" for c in key)
            log(f"using your saved {'yes' if known else 'no'} for {shown} "
                f"({self.path}; --forget-config asks again)")
            return known
        answer = ask(*a)
        if answer is not None and (replay_yes or not answer):
            self.remember(key, answer)
        return bool(answer)


class NullStore:
    """No repo, or --no-saved-config: nothing is read, nothing is written."""
    key = None
    dir = None

    def read_file(self, name):
        return None

    def remembered(self, key):
        return None

    def ask(self, key, ask, *a, replay_yes=True):
        return bool(ask(*a))

    def commit(self):
        return None


def of(args):
    """The store a launch uses (set by cli.main; a null one when absent)."""
    return getattr(args, "store", None) or NullStore()


def digest(*parts):
    """A short key part for content that may be long or odd (a hash, a list)."""
    return hashlib.sha256("\0".join(map(str, parts)).encode()).hexdigest()[:16]


# -- saved flags and typed ones ------------------------------------------------- #
def typed_flags(parser, argv):
    """The SAVED_FLAGS and OVERRIDES that are on the command line, parsed.
    Comparing with the defaults can't tell: a default may be typed, and
    `--disk-size 0` is None. Changes `parser`'s defaults, so pass one made for
    this."""
    wanted = {*SAVED_FLAGS, *OVERRIDES}
    for action in parser._actions:
        if action.dest in wanted:
            action.default = argparse.SUPPRESS
    return {k: v for k, v in vars(parser.parse_args(argv)).items()
            if k in wanted}


def _jsonable(value):
    if hasattr(value, "source") and hasattr(value, "mode"):  # a BindMount
        return f"{value.source}:{value.path}:{value.mode}"
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    return value


def _replaces(dest, new, old):
    """Whether a typed list item takes a saved one's place: the same USB
    device, or a mount (`source:path:mode`) on an overlapping container path."""
    if dest != "mount":
        return new == old
    a, b = (s.split(":")[1:2] for s in (new, old))
    if not (a and b):                   # hand-edited, without a container path
        return new == old
    a, b = a[0] + "/", b[0] + "/"
    return a.startswith(b) or b.startswith(a)


def merge_flags(saved, typed, unsave=()):
    """The flags to keep, in their JSON form: `saved` without `unsave`, with
    what was typed on top."""
    flags = {k: v for k, v in saved.items()
             if k in SAVED_FLAGS and k not in unsave}
    for dest, value in typed.items():
        if dest not in SAVED_FLAGS:
            continue
        value = _jsonable(value)
        if isinstance(value, list):
            value = [old for old in flags.get(dest, [])
                     if not any(_replaces(dest, new, old) for new in value)
                     ] + value
        flags[dest] = value
    for dest, off in OVERRIDES.items():
        if dest in typed and off not in typed:
            flags.pop(off, None)
    return flags


def _convert(parser, dest, value, warn=print):
    """Saved JSON back to what argparse would have produced, so a saved value
    is validated by the same `type` a typed one is. A saved list item that no
    longer validates (a mount whose directory is gone) is skipped with a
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
            warn(f"warning: saved --{dest.replace('_', '-')} {v!r} skipped: {e}")
    return out


def apply_flags(parser, args, flags, typed):
    """Set `args` from `flags` (see merge_flags). $CLAUDE_SANDBOX_MODEL, like a
    typed --model, beats the saved one."""
    for dest, value in flags.items():
        if (dest == "model" and dest not in typed
                and os.environ.get("CLAUDE_SANDBOX_MODEL")):
            continue
        setattr(args, dest, _convert(parser, dest, value))
