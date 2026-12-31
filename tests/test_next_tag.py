"""scripts/next_tag.py: which version the conventional commits since a tag call for."""
import importlib.util
import os
import subprocess

import pytest
from packaging.version import Version

from claude_sandbox import paths


@pytest.fixture(scope="module")
def nt():
    spec = importlib.util.spec_from_file_location(
        "next_tag", os.path.join(paths.ROOT, "scripts", "next_tag.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("current,messages,want", [
    ("1.2.3", ["fix: a"], "1.2.4"),
    ("1.2.3", ["perf(x): a"], "1.2.4"),
    ("1.2.3", ["fix: a", "feat: b"], "1.3.0"),
    ("1.2.3", ["feat!: a", "fix: b"], "2.0.0"),
    ("1.2.3", ["fix: a\n\nBREAKING CHANGE: gone"], "2.0.0"),
    ("1.2.3", ["feat(api)!: a"], "2.0.0"),
    ("0.1.0", ["feat!: a"], "0.2.0"),           # breaking in 0.x is a minor bump
    ("0.1.0", ["feat: a"], "0.2.0"),
    ("1.2.3", ["docs: a", "chore: b", "test: c", "not conventional"], None),
    ("1.2.3", [], None),
    ("1.2.3", ["fix:no space"], None),
])
def test_bump(nt, current, messages, want):
    got = nt.bump(Version(current), messages)
    assert (str(got) if got else None) == want


def test_main_reads_the_history_after_the_highest_stable_tag(nt, tmp_path, monkeypatch, capsys):
    def g(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c",
                        "commit.gpgsign=false", "-c", "tag.gpgsign=false", *a],
                       cwd=tmp_path, check=True, capture_output=True)
    g("init", "-q")
    for msg, tag in [("feat: one", "v0.1.0-rc1"), ("fix: two", "v0.1.1-rc1"), ("feat: three", None)]:
        g("commit", "-q", "--allow-empty", "-m", msg)
        if tag:
            g("tag", tag)
    monkeypatch.chdir(tmp_path)
    assert nt.main() == 0 and capsys.readouterr().out == ""   # no stable tag: nothing
    g("tag", "v0.1.0", "HEAD~2")
    assert nt.main() == 0 and capsys.readouterr().out == "v0.2.0\n"   # rc tag ignored
    g("tag", "v0.2.0")
    assert nt.main() == 0 and capsys.readouterr().out == ""   # HEAD already released
