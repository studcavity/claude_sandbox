"""backends/none.py: the no-repo backend (`--no-repo`)."""
import os
import re
import subprocess

import pytest

from claude_sandbox import options
from claude_sandbox import render
from claude_sandbox import sandbox
from claude_sandbox import session_docs
from claude_sandbox.backends.none import NoRepoBackend
from claude_sandbox.container.incus import HOME


def test_it_has_no_repo_credential_commits_or_landing(make_args):
    b = NoRepoBackend(make_args(no_repo=True))
    assert (b.has_repo, b.has_commits, b.can_push, b.key_repo) == (False,) * 3 + (None,)
    assert b.read_file("claude_sandbox_deps.yaml") is None
    assert b.workdir() == HOME and b.populate(None, "s") == HOME
    assert b.provision(None, "n", "s") == ""
    assert b.trusted() is True


def test_make_backend_picks_it_only_for_no_repo(make_args):
    assert isinstance(sandbox.make_backend(make_args(no_repo=True)), NoRepoBackend)
    assert not isinstance(sandbox.make_backend(make_args(repo="o/r")), NoRepoBackend)


def parse(*argv):
    return options.normalize_args(options.build_parser().parse_args(list(argv)))


def test_no_repo_is_a_complete_mode_by_itself():
    assert parse("--no-repo").no_repo


@pytest.mark.parametrize("extra, named", [
    (["o/r"], "a repository"), (["--repo", "o/r"], "a repository"),
    (["--account-key"], "--account-key"), (["--read-only"], "--read-only"),
    (["--land-all"], "--land-all"),
])
def test_no_repo_refuses_to_mix_with_github_modes(extra, named):
    with pytest.raises(ValueError, match=re.escape(named)):
        parse("--no-repo", *extra)


def test_no_repo_refuses_local(tmp_path):
    # a real git repo, so --local's own path check passes and only the clash can fail
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@e.invalid",
                    "commit", "-q", "--allow-empty", "-m", "i"], check=True)
    with pytest.raises(ValueError, match="can't be combined with --local"):
        parse("--no-repo", "--local", str(tmp_path))


def test_the_no_repo_session_text_renders_and_points_at_pages_it_ships(repo_root, make_args):
    b = NoRepoBackend(make_args(no_repo=True))
    with open(os.path.join(repo_root, "claude_sandbox", "data", b.template)) as f:
        template = f.read()
    md = render.render_claude_md(
        template, render.parse_probe("sudo=yes\ntools=git\nbranch="), "q", HOME,
        b.label, False, "", session="q", kind=b.kind,
        access=b.access_lines(HOME, ""))
    assert not re.search(r"\$[a-z_{]", md), "unsubstituted placeholder"
    assert "the **none** backend" in md
    shipped = {p.rsplit("/", 1)[1] for p, _, _ in session_docs.session_doc_files(b.kind, only=b.common_docs)}
    pages = set(re.findall(r"`([a-z-]+\.md)`", md))
    assert pages and pages <= shipped, pages - shipped
    # the shared template would tell this session about branches and PRs
    assert "PR-Title" not in md and "sbx/" not in md
