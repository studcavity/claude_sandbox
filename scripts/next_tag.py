"""next_tag.py - the version the commits on main since the last release tag call for.

    python scripts/next_tag.py            # prints vX.Y.Z, or nothing if no release is due

Reads the git history in the current directory: the highest stable `vX.Y.Z` tag
reachable from HEAD, and the commits after it. Conventional commits decide the bump:
`type!:` or a `BREAKING CHANGE:` footer is major (minor while the major is 0, as
semver treats 0.x), `feat` is minor, `fix` and `perf` are patch; anything else
(docs, chore, test, ...) releases nothing. With no stable tag yet it prints nothing:
the first release is cut by hand. Commit text is data: it is only parsed, never
passed to a shell. Used by .github/workflows/autotag.yml; tests/test_next_tag.py.
"""
import re
import subprocess
import sys

from packaging.version import Version

STABLE_TAG = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")
SUBJECT = re.compile(r"^(\w+)(?:\([^)]*\))?(!)?:\s")
BREAKING_FOOTER = re.compile(r"^BREAKING[ -]CHANGE:", re.M)
SEP = "\x1e"


def level(message):
    """2 major, 1 minor, 0 patch, -1 releases nothing, for one commit message."""
    subject = message.split("\n", 1)[0]
    m = SUBJECT.match(subject)
    if not m:
        return -1
    if m.group(2) or BREAKING_FOOTER.search(message):
        return 2
    return {"feat": 1, "fix": 0, "perf": 0}.get(m.group(1), -1)


def bump(current, messages):
    """The next Version after `current` for these commit messages, or None."""
    top = max((level(m) for m in messages), default=-1)
    if top < 0:
        return None
    if current.major == 0 and top == 2:
        top = 1
    major, minor, patch = current.release
    if top == 2:
        return Version(f"{major + 1}.0.0")
    if top == 1:
        return Version(f"{major}.{minor + 1}.0")
    return Version(f"{major}.{minor}.{patch + 1}")


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def latest_tag():
    tags = [t for t in git("tag", "--merged", "HEAD", "--list", "v*").split() if STABLE_TAG.match(t)]
    return max(tags, key=lambda t: Version(t[1:]), default=None)


def main():
    tag = latest_tag()
    if tag is None:
        return 0
    out = git("log", "--format=%B" + SEP, f"{tag}..HEAD")
    nxt = bump(Version(tag[1:]), [m.strip() for m in out.split(SEP) if m.strip()])
    if nxt is not None:
        print(f"v{nxt}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
