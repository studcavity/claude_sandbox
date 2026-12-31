"""release_check.py - the release workflow's checks on a tag and its wheel.

    python scripts/release_check.py TAG [WHEEL]

Exits 1 (printing why) unless TAG is a release tag (`v1.2.3`, or a PEP 440
pre-release spelling such as `v1.3.0rc1` / `v1.3.0-rc.1`) and, when WHEEL is
given, the wheel is this project's and carries exactly the tag's version. It is
logic kept out of the workflow YAML so it can be tested; tests/test_release_check.py.
Whether the release is "pre-release" or stable is not decided here: that is the
checkbox on the GitHub release, and the update check reads it from there.
"""
import os
import re
import sys

from packaging.utils import InvalidWheelFilename, parse_wheel_filename
from packaging.version import InvalidVersion, Version

TAG_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+(?:[.-]?(?:a|b|rc)[.-]?[0-9]+)?$")
DIST = "claude-sandbox"


def tag_version(tag):
    """The Version a release tag names; ValueError if it isn't a release tag."""
    if not TAG_RE.match(tag):
        raise ValueError(f"{tag!r} is not a release tag (expected v1.2.3, or v1.2.3rc1 for an "
                         "early build)")
    try:
        return Version(tag[1:])
    except InvalidVersion as e:
        raise ValueError(f"{tag!r}: {e}") from None


def check_wheel(tag, wheel_path):
    """ValueError unless the wheel is claude-sandbox at the tag's version, as a
    pure-Python wheel (what `uv tool install` of the release expects)."""
    want = tag_version(tag)
    name = os.path.basename(wheel_path)
    try:
        dist, version, _build, tags = parse_wheel_filename(name)
    except InvalidWheelFilename as e:
        raise ValueError(str(e)) from None
    if str(dist) != DIST:
        raise ValueError(f"{name}: not a {DIST} wheel")
    if version != want:
        raise ValueError(f"{name}: version {version} does not match tag {tag} "
                         f"(is the tag on the commit that was built?)")
    if not all(t.abi == "none" and t.platform == "any" for t in tags):
        raise ValueError(f"{name}: not a pure-Python wheel")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) not in (1, 2):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        tag_version(argv[0])
        if len(argv) == 2:
            check_wheel(*argv)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
