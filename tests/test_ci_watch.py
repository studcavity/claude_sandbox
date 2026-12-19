"""ci_watch: state decisions on plain data, and restack against real git."""
import subprocess

import pytest

from claude_sandbox import ci_watch as cw

S = "quirky-hopper"
A, B, C, D = (f"sbx/{S}/0{i}-{n}" for i, n in enumerate("abcd", 1))


def run(status, conclusion=None, name="job"):
    return {"id": 1, "name": name, "status": status, "conclusion": conclusion}


def test_state_of_a_branch():
    assert cw.state_of([]) is None
    assert cw.state_of([run("completed", "success"), run("queued")]) == cw.PENDING
    assert cw.state_of([run("completed", "success"),
                        run("completed", "failure")]) == cw.FAILED
    assert cw.state_of([run("completed", "cancelled")]) == cw.INFRA
    assert cw.state_of([run("completed", "skipped"),
                        run("completed", "success")]) == cw.PASSED


def test_failure_beats_infra_but_pending_beats_both():
    mixed = [run("completed", "failure"), run("completed", "cancelled")]
    assert cw.state_of(mixed) == cw.FAILED
    assert cw.state_of(mixed + [run("in_progress")]) == cw.PENDING


STACK = {A: None, B: A, C: B, D: None}   # A <- B <- C, and D on its own


def test_descendants_of_a_failed_branch_do_not_matter():
    st = {A: cw.FAILED, B: cw.PENDING, C: cw.PENDING, D: cw.PASSED}
    assert cw.failed_roots(STACK, st) == [A]
    assert cw.finished(STACK, st)           # B and C are moot
    st[D] = cw.PENDING
    assert not cw.finished(STACK, st)       # an independent branch still runs


def test_a_failing_child_of_a_passing_parent_is_its_own_root():
    st = {A: cw.PASSED, B: cw.FAILED, C: cw.PASSED, D: cw.PASSED}
    assert cw.failed_roots(STACK, st) == [B]


def test_roots_are_ordered_by_depth_in_the_stack():
    st = {A: cw.PASSED, B: cw.FAILED, C: cw.PASSED, D: cw.FAILED}
    assert cw.failed_roots(STACK, st) == [D, B]


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def watch(fetch, start=300, total=1800, parents=None):
    clock = Clock()
    return cw.watch(parents or {A: None}, fetch, start, total, poll=20,
                    clock=clock, sleep=clock.sleep)


def test_waits_for_every_independent_branch_before_returning():
    polls = {A: iter([[run("in_progress")], [run("completed", "failure")]]),
             D: iter([[run("in_progress")], [run("in_progress")],
                      [run("completed", "success")]])}
    last = {}

    def fetch(b):
        last[b] = next(polls[b], last.get(b))
        return last[b]
    states = watch(fetch, parents={A: None, D: None})
    assert states == {A: cw.FAILED, D: cw.PASSED}


def test_does_not_poll_a_branch_whose_ancestor_failed():
    seen = []

    def fetch(b):
        seen.append(b)
        return [run("completed", "failure")] if b == A else [run("in_progress")]
    states = watch(fetch, parents={A: None, B: A})
    assert states == {A: cw.FAILED}
    assert seen == [A]      # B, stacked on the failed A, is never polled


def test_runners_down_gives_up_at_the_start_timeout():
    states = watch(lambda b: [run("queued")], start=300, total=1800)
    assert states == {A: cw.UNSTARTED}


def test_no_check_runs_at_all_means_no_ci():
    assert watch(lambda b: []) == {A: cw.NO_CI}


def test_a_started_job_is_waited_for_past_the_start_timeout():
    polls = [[run("in_progress")]] * 40 + [[run("completed", "success")]]
    it = iter(polls)
    assert watch(lambda b: next(it), start=60) == {A: cw.PASSED}


def test_total_timeout_stops_a_job_that_never_finishes():
    assert watch(lambda b: [run("in_progress")], total=100) == {A: cw.TIMED_OUT}


def test_a_flaky_poll_keeps_the_branch_going():
    calls = iter([RuntimeError("502"), [run("completed", "success")]])

    def fetch(b):
        v = next(calls)
        if isinstance(v, Exception):
            raise v
        return v
    assert watch(fetch) == {A: cw.PASSED}


def test_stuck_branches_are_not_failures():
    states = {A: cw.UNSTARTED, B: cw.INFRA, C: cw.PASSED}
    assert [b for b, _ in cw.stuck(states)] == [A, B]
    assert cw.failed_roots({A: None, B: None, C: None}, states) == []


def test_resume_text_has_the_logs_the_stack_and_the_workflow_warning():
    text = cw.resume_text([(A, [("tests", "boom\x1b[31m red ```x")])], STACK)
    assert f"git switch {A}" in text and "failed job: tests" in text
    assert B in text and C in text and D not in text.split("failed job")[0]
    assert "```x" not in text and "\x1b" not in text
    assert ".github/" in text


# -- real git --------------------------------------------------------------------
ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@e", "GIT_CONFIG_GLOBAL": "/dev/null",
       "GIT_CONFIG_SYSTEM": "/dev/null", "PATH": "/usr/bin:/bin"}


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        r = subprocess.run(["git", *args], cwd=tmp_path, env=ENV, text=True,
                           capture_output=True)
        return r.returncode, r.stdout + r.stderr
    git("init", "-q", "-b", "main")
    git.path = tmp_path

    def commit(name, text="x\n"):
        (tmp_path / name).write_text(text)
        git("add", name)
        assert git("commit", "-qm", name)[0] == 0

    git.commit = commit
    commit("base")
    return git


def stack(git):
    """A <- B <- C as real branches."""
    for br, f in ((A, "a"), (B, "b"), (C, "c")):
        git("switch", "-q", "-c", br)
        git.commit(f)
    git("switch", "-q", "main")
    tips = {b: git("rev-parse", b)[1].strip() for b in (A, B, C)}
    return tips


def test_stack_parents_from_real_ancestry(repo):
    tips = stack(repo)
    git = repo
    parents = cw.stack_parents(sorted(tips), cw.make_is_ancestor(git, tips))
    assert parents == {A: None, B: A, C: B}


def test_two_branches_on_one_commit_are_ordered_by_name(repo):
    git = repo
    git("switch", "-q", "-c", A)
    git.commit("a")
    git("branch", B)
    tips = {b: git("rev-parse", b)[1].strip() for b in (A, B)}
    assert cw.stack_parents([A, B], cw.make_is_ancestor(git, tips)) == {A: None, B: A}


def test_restack_moves_the_children_onto_a_fixed_parent(repo):
    git = repo
    tips = stack(git)
    parents = {A: None, B: A, C: B}
    git("switch", "-q", A)
    git.commit("fix")
    rebased, conflicts = cw.restack(git, parents, tips)
    assert (rebased, conflicts) == ([B, C], [])
    for child, parent in ((B, A), (C, B)):
        assert git("merge-base", "--is-ancestor", parent, child)[0] == 0
    assert git("show", f"{C}:fix")[0] == 0     # the fix reached the grandchild


def test_restack_is_a_no_op_when_nothing_moved_or_already_rebased(repo):
    git = repo
    tips = stack(git)
    parents = {A: None, B: A, C: B}
    assert cw.restack(git, parents, tips) == ([], [])
    git("switch", "-q", A)
    git.commit("fix")
    cw.restack(git, parents, tips)
    # run again with the same old tips: the children already sit on the fix
    assert cw.restack(git, parents, tips) == ([], [])


def test_restack_aborts_a_conflict_and_blocks_what_is_above_it(repo):
    git = repo
    git("switch", "-q", "-c", A)
    git.commit("a")
    git("switch", "-q", "-c", B)
    git.commit("shared", "from b\n")
    git("switch", "-q", "-c", C)
    git.commit("c")
    tips = {b: git("rev-parse", b)[1].strip() for b in (A, B, C)}
    git("switch", "-q", A)
    git.commit("shared", "from the fix\n")
    rebased, conflicts = cw.restack(git, {A: None, B: A, C: B}, tips)
    assert rebased == []
    assert [b for b, _ in conflicts] == [B, C]
    assert "blocked" in conflicts[1][1]
    assert git("status", "--porcelain=v1", "-b")[1].count("rebase") == 0
    assert not (git.path / ".git" / "rebase-merge").exists()
    assert git("rev-parse", B)[1].strip() == tips[B]
