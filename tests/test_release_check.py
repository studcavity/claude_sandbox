"""scripts/release_check.py: what the release workflow accepts as a tag and a wheel."""
import importlib.util
import os

import pytest
from packaging.version import Version

from claude_sandbox import paths


@pytest.fixture(scope="module")
def rc():
    spec = importlib.util.spec_from_file_location(
        "release_check", os.path.join(paths.ROOT, "scripts", "release_check.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("tag,version", [
    ("v1.2.3", "1.2.3"), ("v0.10.0", "0.10.0"), ("v1.3.0rc1", "1.3.0rc1"),
    ("v1.3.0-rc.1", "1.3.0rc1"), ("v2.0.0b2", "2.0.0b2"), ("v2.0.0-a.3", "2.0.0a3")])
def test_release_tags_name_their_version(rc, tag, version):
    assert rc.tag_version(tag) == Version(version)


@pytest.mark.parametrize("tag", [
    "1.2.3", "v1.2", "v1.2.3.4", "v1.2.3-dirty", "latest", "v1.2.3+local", "v1.2.3.dev1",
    "refs/tags/v1.2.3", "v1.2.3 ", "", "V1.2.3"])
def test_anything_else_is_not_a_release_tag(rc, tag):
    with pytest.raises(ValueError):
        rc.tag_version(tag)


def test_the_wheel_must_match_the_tag(rc):
    rc.check_wheel("v1.2.3", "dist/claude_sandbox-1.2.3-py3-none-any.whl")
    rc.check_wheel("v1.3.0-rc.1", "dist/claude_sandbox-1.3.0rc1-py3-none-any.whl")


@pytest.mark.parametrize("wheel", [
    "claude_sandbox-1.2.4-py3-none-any.whl",                   # tag is on another commit
    "claude_sandbox-1.2.3.dev1+gabc123-py3-none-any.whl",      # tag missing at build time
    "other_project-1.2.3-py3-none-any.whl",
    "claude_sandbox-1.2.3-cp312-cp312-linux_x86_64.whl",       # not pure Python
    "claude_sandbox-1.2.3.tar.gz",
])
def test_a_wheel_that_is_not_the_tags_is_refused(rc, wheel):
    with pytest.raises(ValueError):
        rc.check_wheel("v1.2.3", wheel)


def test_the_command_line_exit_codes(rc, capsys):
    assert rc.main(["v1.2.3"]) == 0
    assert rc.main(["v1.2.3", "claude_sandbox-1.2.3-py3-none-any.whl"]) == 0
    assert rc.main(["nope"]) == 1 and "not a release tag" in capsys.readouterr().err
    assert rc.main(["v1.2.3", "claude_sandbox-9.9.9-py3-none-any.whl"]) == 1
    assert rc.main([]) == 2
