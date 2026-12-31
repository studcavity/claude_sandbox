"""Guards on the repo's own safety nets (type checking, strict shell, CI).

These exist because each safety net can be weakened silently: drop one flag
and everything stays green while a whole class of bug stops being caught.
"""
import glob
import os
import re
import subprocess
import sys
import tomllib

import pytest
import yaml

STRICT = "set -euo pipefail"


def shell_scripts(root):
    found = [os.path.join(root, "scripts/smoke.sh")]
    found += sorted(glob.glob(os.path.join(root, ".githooks", "*")))
    found += sorted(glob.glob(os.path.join(root, "scripts", "*.sh")))
    return sorted(set(found))


def test_every_shell_script_runs_in_strict_mode(repo_root):
    """`set -euo pipefail` near the top, so a failing stage of `a | b` can't
    be hidden by `b` succeeding (the `pytest | tail` trap)."""
    scripts = shell_scripts(repo_root)
    assert len(scripts) >= 3
    for path in scripts:
        head = open(path).read().splitlines()[:25]
        assert any(l.strip() == STRICT for l in head), f"{path}: no '{STRICT}'"


def test_run_sh_is_gone_and_csbx_is_the_entry_point(repo_root):
    """The launcher is an installed command (`uv tool install` of a release
    wheel), not a checkout shim."""
    assert not os.path.exists(os.path.join(repo_root, "run.sh"))
    with open(os.path.join(repo_root, "pyproject.toml"), "rb") as f:
        cfg = tomllib.load(f)
    assert cfg["project"]["scripts"] == {"csbx": "claude_sandbox.cli:main"}


# -- the pre-push hook keeps working under pipefail ------------------------- #
@pytest.fixture
def hook_repo(tmp_path, repo_root):
    def git(*a):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t",
                               *a], cwd=tmp_path, check=True, text=True,
                              capture_output=True).stdout.strip()
    git("init", "-q")
    (tmp_path / "README").write_text("x")
    git("add", "."), git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")

    def commit_touching(path, message):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("changed")
        git("add", "."), git("commit", "-qm", message)
        return git("rev-parse", "HEAD")

    def push(local, remote):
        p = subprocess.run(
            ["bash", os.path.join(repo_root, ".githooks", "pre-push")],
            input=f"refs/heads/x {local} refs/heads/x {remote}\n",
            cwd=tmp_path, capture_output=True, text=True)
        return p.returncode, p.stderr
    return base, commit_touching, push


def test_hook_warns_on_unverified_container_code(hook_repo):
    base, commit_touching, push = hook_repo
    rc, err = push(commit_touching("claude_sandbox/container/images.py", "tweak images"), base)
    assert rc == 0 and "WARNING" in err and "smoke.sh" in err


def test_hook_silent_when_verified_or_unrelated(hook_repo):
    base, commit_touching, push = hook_repo
    rc, err = push(commit_touching("claude_sandbox/container/deps.py",
                                   "x\n\nVerified: ./smoke.sh"), base)
    assert (rc, err) == (0, "")
    head = commit_touching("docs.md", "docs only")
    mid = head  # nothing watched between mid and head
    rc, err = push(commit_touching("docs2.md", "more docs"), mid)
    assert (rc, err) == (0, "")


def test_hook_never_blocks_a_push_even_on_garbage(hook_repo):
    _, _, push = hook_repo
    assert push("0" * 40, "0" * 40)[0] == 0           # branch delete
    assert push("deadbeef" * 5, "cafebabe" * 5)[0] == 0  # unknown shas


# -- ruff: replaces pyflakes with the same rule set ------------------------- #
def test_ruff_config_selects_the_pyflakes_rules(repo_root):
    with open(os.path.join(repo_root, "pyproject.toml"), "rb") as f:
        cfg = tomllib.load(f)
    assert "F" in cfg["tool"]["ruff"]["lint"]["select"]


def test_ruff_flags_an_unused_import(repo_root, tmp_path):
    src = tmp_path / "unused.py"
    src.write_text("import os\n")
    p = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--no-cache", "--config",
         os.path.join(repo_root, "pyproject.toml"), str(src)],
        capture_output=True, text=True, cwd=tmp_path)
    assert p.returncode != 0 and "F401" in p.stdout


def test_ruff_passes_on_the_repo(repo_root):
    p = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--no-cache",
         "claude_sandbox", "scripts", "tests"],
        capture_output=True, text=True, cwd=repo_root)
    assert p.returncode == 0, p.stdout


def test_dev_requirements_use_ruff_not_pyflakes(repo_root):
    reqs = open(os.path.join(repo_root, "requirements-dev.txt")).read()
    assert "ruff" in reqs and "pyflakes" not in reqs


# -- mypy: the setting that makes it catch the shadowing bug ---------------- #
def test_mypy_config_checks_untyped_defs(repo_root):
    with open(os.path.join(repo_root, "pyproject.toml"), "rb") as f:
        cfg = tomllib.load(f)
    assert cfg["tool"]["mypy"]["check_untyped_defs"] is True


def test_mypy_catches_an_attribute_shadowing_a_method(repo_root, tmp_path):
    """The exact bug that crashed every launch: `self.session = ...` hid the
    session() method. With the repo's pyproject.toml, mypy must flag it."""
    src = tmp_path / "shadow.py"
    src.write_text("class Sandbox:\n"
                   "    def __init__(self, name):\n"
                   "        self.session = name\n"
                   "    def session(self, workdir):\n"
                   "        return workdir\n")
    p = subprocess.run(
        [sys.executable, "-m", "mypy", "--config-file",
         os.path.join(repo_root, "pyproject.toml"), "--cache-dir", os.devnull,
         str(src)], capture_output=True, text=True, cwd=tmp_path)
    assert p.returncode != 0
    assert "method-assign" in p.stdout or "Cannot assign to a method" in p.stdout


# -- CI workflow ------------------------------------------------------------ #
@pytest.fixture
def workflow(repo_root):
    with open(os.path.join(repo_root, ".github", "workflows", "tests.yml")) as f:
        return yaml.safe_load(f)


def test_ci_default_shell_is_strict(workflow):
    """GitHub's default is `bash -e {0}` (no pipefail), which would let
    `pytest | tee out` pass while pytest fails."""
    shell = workflow["defaults"]["run"]["shell"]
    flags = "".join(re.findall(r"\s-([a-z]+)", shell))  # "-euo" -> "euo"
    assert "e" in flags and "u" in flags and "pipefail" in shell


def test_ci_runs_mypy_and_the_smoke_step(workflow):
    steps = [s for j in workflow["jobs"].values() for s in j["steps"]]
    runs = "\n".join(s.get("run", "") for s in steps)
    assert "mypy" in runs and "ruff check" in runs and "pyflakes" not in runs
    assert "pytest -m smoke tests/integration/test_launch.py" in runs
    # no step overrides the strict default
    assert not [s for s in steps if "shell" in s]


def test_dev_requirements_include_mypy(repo_root):
    reqs = open(os.path.join(repo_root, "requirements-dev.txt")).read()
    assert "mypy" in reqs


# -- package layout (spec 09) ----------------------------------------------- #
def test_package_init_files_stay_empty(repo_root):
    """claude_sandbox/__init__.py is copied into the sandbox beside portable/
    and must not import anything; the subpackage ones are empty too."""
    for sub in ("", "backends", "container", "github", "portable"):
        init = os.path.join(repo_root, "claude_sandbox", sub, "__init__.py")
        assert os.path.getsize(init) == 0, init


def test_nothing_but_the_package_lives_at_the_root_as_python(repo_root):
    """The root is for entry shims, docs and config, not modules."""
    assert glob.glob(os.path.join(repo_root, "*.py")) == []


def test_ci_has_a_stable_gate_job_over_the_matrix(workflow):
    """Branch protection requires `tests-passed`, not `test (3.12)` etc., so the
    matrix can change. It must run `if: always()`: otherwise a failed needed
    job skips it, and a skipped required check counts as passing."""
    jobs = workflow["jobs"]
    gate = jobs["tests-passed"]
    assert set(gate["needs"]) == set(jobs) - {"tests-passed"}
    assert "always()" in str(gate["if"])


def test_only_the_incus_and_release_jobs_are_on_github_hosted_runners(repo_root):
    """Everything runs on the self-hosted ARC runner; `integration` needs a
    VM for real incus, which an ARC pod isn't."""
    runners = {}
    for path in glob.glob(os.path.join(repo_root, ".github", "workflows", "*.yml")):
        with open(path) as f:
            for name, job in yaml.safe_load(f)["jobs"].items():
                runners[name] = job["runs-on"]
    assert runners.pop("integration") == "ubuntu-24.04"
    # `release` signs and uploads the wheel users install, so it runs on a
    # fresh GitHub-hosted VM, not on the long-lived self-hosted pod.
    assert runners.pop("release") == "ubuntu-24.04"
    assert runners.pop("autotag") == "ubuntu-24.04"       # pushes tags: same reason
    assert set(runners.values()) == {"claude-sandbox"}


def test_live_github_checks_run_in_the_test_job_not_on_the_vm(workflow):
    """They need no container, so they run on the self-hosted runner, and a skip
    (no `gh` there) fails the step. The VM job keeps only the incus tests."""
    jobs = workflow["jobs"]
    (step,) = [s for s in jobs["test"]["steps"] if "CS_GH_LIVE" in s.get("env", {})]
    install = next(s for s in jobs["test"]["steps"]
                   if s.get("name") == "Install gh and openssl")
    steps = jobs["test"]["steps"]
    assert steps.index(install) < steps.index(step)
    assert "gh openssl" in install["run"] and "apt-get install" in install["run"]
    assert "-k live" in step["run"] and "grep -q SKIPPED" in step["run"]
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    for s in jobs["integration"]["steps"]:
        assert "CS_GH_LIVE" not in s.get("env", {})
        assert "gh" not in s.get("run", "").split("-m ")[-1].split()[:1]
