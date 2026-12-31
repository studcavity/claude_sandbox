"""The release workflow runs with write access and signs what users install, so
its shape is pinned here: a tag trigger only, a draft (never a published
release), minimal permissions, and pinned third-party actions."""
import os
import re

import pytest
import yaml

PATH = os.path.join(".github", "workflows", "release.yml")


@pytest.fixture
def wf(repo_root):
    return yaml.safe_load(open(os.path.join(repo_root, PATH)))


@pytest.fixture
def steps(wf):
    return wf["jobs"]["release"]["steps"]


def runs(steps):
    return "\n".join(s.get("run", "") for s in steps)


def test_it_runs_only_for_pushed_version_tags_or_a_dispatch_on_one(wf):
    on = wf[True] if True in wf else wf["on"]       # YAML reads a bare `on:` as True
    # workflow_dispatch exists because a tag pushed with GITHUB_TOKEN (autotag.yml)
    # triggers nothing; run on a branch it fails release_check, which wants a v* ref.
    assert set(on) == {"push", "workflow_dispatch"} and on["push"] == {"tags": ["v*"]}


def test_permissions_are_read_only_except_for_what_the_one_job_needs(wf):
    assert wf["permissions"] == {"contents": "read"}
    assert wf["jobs"]["release"]["permissions"] == {
        "contents": "write", "id-token": "write", "attestations": "write"}


def test_third_party_actions_are_pinned_to_a_commit(steps):
    for s in steps:
        if "uses" in s:
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", s["uses"]), s["uses"]


def test_it_only_ever_creates_a_prerelease_draft_for_an_existing_tag(steps):
    text = runs(steps).replace("\\\n", " ")        # join line continuations
    (create,) = re.findall(r"gh release create[^\n]*", text)
    for flag in ("--draft", "--prerelease", "--verify-tag"):
        assert flag in create, flag
    assert "gh release edit" not in text and "--latest" not in text
    assert "git push" not in text and "gh release upload" not in text


def test_the_build_inputs_are_complete_and_the_ref_is_checked(wf, steps):
    checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["submodules"] == "recursive"      # the skills ship in the wheel
    assert checkout["with"]["fetch-depth"] == 0                # the tag's version, and main's history
    assert checkout["with"]["persist-credentials"] is False
    text = runs(steps)
    assert "scripts/release_check.py \"$TAG\"" in text         # tag format
    assert "merge-base --is-ancestor" in text and "origin/main" in text   # releases come from main
    assert "release_check.py \"$TAG\" \"$wheel\"" in text      # wheel matches the tag
    assert "pytest" in text                                    # tests run before anything is built


def test_the_wheel_is_attested_and_smoke_tested_as_a_uv_tool(steps):
    attest = next(s for s in steps if s.get("uses", "").startswith("actions/attest-build-provenance@"))
    assert attest["with"]["subject-path"] == "dist/*.whl"
    text = runs(steps)
    assert "uv tool install" in text and 'csbx" --version' in text
    assert steps.index(attest) < steps.index(next(s for s in steps if "gh release create" in s.get("run", "")))


def test_the_tag_name_reaches_the_shell_through_the_environment_not_the_script(wf):
    """`${{ github.ref_name }}` expanded into a script is shell injection by tag name."""
    assert wf["jobs"]["release"]["env"]["TAG"] == "${{ github.ref_name }}"
    for s in wf["jobs"]["release"]["steps"]:
        assert "${{" not in s.get("run", ""), s
