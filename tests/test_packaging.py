"""The release wheel: built offline from this checkout (setuptools + setuptools-scm
are dev requirements), then inspected. It is what `uv tool install` puts on a
host, so everything the launcher reads at run time must be inside it, and
nothing may assume the checkout is there."""
import os
import shutil
import subprocess
import sys
import zipfile

import pytest

from claude_sandbox import paths


@pytest.fixture(scope="module")
def wheel(tmp_path_factory):
    """Build from a copy holding only what the build needs (concurrent test
    workers never share a build/ directory). It is a git repository with
    everything added, like the release job's checkout: setuptools-scm then sees
    tracked files, which is what could smuggle extras into the wheel. The
    version comes from the environment, as the release job gets it from the tag."""
    src = tmp_path_factory.mktemp("src")
    out = tmp_path_factory.mktemp("wheel")
    for name in ("pyproject.toml", "requirements.txt", "README.md"):
        shutil.copy(os.path.join(paths.ROOT, name), src / name)
    shutil.copytree(paths.PACKAGE, src / "claude_sandbox", symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", ".git"))
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], cwd=src, check=True)
    subprocess.run([*git, "add", "-A", "-f"], cwd=src, check=True)
    subprocess.run([*git, "commit", "-qm", "x", "--no-gpg-sign"], cwd=src, check=True)
    code = ("from setuptools import build_meta; "
            f"print(build_meta.build_wheel({str(out)!r}))")
    p = subprocess.run([sys.executable, "-c", code], cwd=src, capture_output=True,
                       text=True, env={**os.environ, "SETUPTOOLS_SCM_PRETEND_VERSION": "9.8.7"})
    assert p.returncode == 0, p.stdout + p.stderr
    return zipfile.ZipFile(out / p.stdout.strip().splitlines()[-1])


def names(wheel):
    return set(wheel.namelist())


def test_the_wheel_is_named_for_the_tag_version(wheel):
    assert os.path.basename(wheel.filename) == "claude_sandbox-9.8.7-py3-none-any.whl"


def test_the_csbx_command_is_installed(wheel):
    ep = next(n for n in names(wheel) if n.endswith("entry_points.txt"))
    text = wheel.read(ep).decode()
    assert "[console_scripts]" in text and "csbx = claude_sandbox.cli:main" in text
    assert "run.sh" not in " ".join(names(wheel))


def test_runtime_data_is_inside_the_package(wheel):
    have = names(wheel)
    for need in (
        "claude_sandbox/data/sandbox_CLAUDE.md",
        "claude_sandbox/data/sandbox_CLAUDE_none.md",
        "claude_sandbox/data/rulesets/protect-main.json",
        "claude_sandbox/data/session_docs/github/index.md",
        "claude_sandbox/data/session_docs/local/index.md",
        "claude_sandbox/data/session_docs/none/index.md",
        "claude_sandbox/data/session_docs/common/deps-file.md",
        "claude_sandbox/data/skills/ponytail/ponytail/SKILL.md",
        "claude_sandbox/portable/check.py",
    ):
        assert need in have, need
    assert any(n.startswith("claude_sandbox/data/templates/") for n in have)


def test_the_pinned_skill_submodule_is_vendored_into_the_wheel(wheel):
    """A wheel has no git to fetch skills with, so the release build must
    initialise the submodule first. Without it checked out (a plain clone) there
    is nothing to vendor; the release workflow fails in that case."""
    sub = os.path.join(paths.DATA, "skills", "open-knowledge-format", "skills")
    if not os.path.isdir(sub):
        pytest.skip("skills submodule not initialised here (the release job requires it)")
    have = names(wheel)
    for skill in ("okf-generate", "okf-consume"):
        assert f"claude_sandbox/data/skills/open-knowledge-format/skills/{skill}/SKILL.md" in have


def test_nothing_from_the_checkout_leaks_in(wheel):
    bad = [n for n in names(wheel)
           if n.split("/")[0] not in ("claude_sandbox",) and ".dist-info" not in n.split("/")[0]]
    assert bad == []
    assert not [n for n in names(wheel) if "/.git" in n or n.endswith(".pyc")]


def test_the_wheel_declares_the_runtime_requirements_and_python(wheel):
    meta = next(n for n in names(wheel) if n.endswith("METADATA"))
    text = wheel.read(meta).decode()
    assert "Requires-Python: >=3.12" in text
    for dep in ("PyYAML", "invoke", "PyGithub", "packaging"):
        assert f"Requires-Dist: {dep}" in text
    assert "Operating System :: POSIX :: Linux" in text


def test_data_paths_resolve_inside_the_package():
    for p in (paths.DATA, paths.RULESETS, paths.SESSION_DOCS):
        assert p.startswith(paths.PACKAGE + os.sep) and os.path.isdir(p)


def test_only_the_listed_package_data_ships_not_every_tracked_file(wheel):
    """include-package-data is off: `package-data` in pyproject.toml is the whole
    list. claude_sandbox/README.md is tracked in git and must not be in the wheel."""
    assert "claude_sandbox/README.md" not in names(wheel)
    assert "claude_sandbox/__init__.py" in names(wheel)
    top = {n.split("/")[1] for n in names(wheel) if n.startswith("claude_sandbox/")}
    assert top - {"data", "backends", "container", "github", "portable"} <= {
        m for m in top if m.endswith(".py")}, top      # only modules beside the subpackages


def test_only_the_skills_that_get_shipped_to_sessions_are_in_the_wheel(wheel):
    """Not each upstream skills repo's tests, samples and source (the whole OKF
    repo was in the wheel before the package-data globs were narrowed)."""
    okf = "claude_sandbox/data/skills/open-knowledge-format/"
    have = [n for n in names(wheel) if n.startswith(okf)]
    if not have:
        pytest.skip("skills submodule not initialised here (the release job requires it)")
    assert not [n for n in have if not (n.startswith(okf + "skills/") or "LICENSE" in n)], have
    assert okf + "LICENSE.md" in have                  # the licence travels with the code
    assert not [n for n in names(wheel) if "/tests/" in n or n.endswith("conftest.py")]


def test_include_package_data_stays_off(repo_root):
    import tomllib
    with open(os.path.join(repo_root, "pyproject.toml"), "rb") as f:
        cfg = tomllib.load(f)
    assert cfg["tool"]["setuptools"]["include-package-data"] is False
