"""ci_watch.py - wait for CI on the session's PRs before the session ends.

After the final check passes and the PRs are open, the launcher polls each
PR's check runs (host side, with the user's own `gh` login: the container never
holds a credential for it). If CI fails it reopens the session, in the same
container, with the failing jobs' logs, so the session that wrote the code can
fix it. Everything here is decisions on plain data: the callers pass in how to
fetch check runs, how to run git, and the clock, so it is all tested without
GitHub or a container.

Rules this module encodes:
- One resume covers every failure: wait until every branch that still matters
  has finished, rather than jumping back in for the first red PR.
- Every PR targets the default branch, so a branch stacked on another shows
  the parent's commits and fails with it. Only a branch with no failed ancestor
  matters: once an ancestor is fixed the branch is rebased and its CI starts
  over, so waiting for it (or reporting it) would be wasted.
- After a fix, `restack` rebases the branches stacked on a fixed branch onto it,
  parents first, so the fix never leaves a child to conflict.
- A runner outage must not hang the launcher: no check run starting within
  `start_timeout` ends the wait, and so does `total_timeout`. Ctrl-C (handled
  by the caller) skips the whole watch.
"""
import re
import time

from claude_sandbox import resume

POLL_SECONDS = 20
START_TIMEOUT = 5 * 60      # no check run left `queued` by then: runners down?
TOTAL_TIMEOUT = 30 * 60
MAX_ROUNDS = 3              # watches per session: a fix that keeps failing stops
MAX_JOBS_SHOWN = 4          # failed jobs whose logs go in the prompt, per branch

# States of one branch. The first three keep the wait going.
PENDING, WAITING = "pending", "waiting"
FAILED, PASSED = "failed", "passed"
INFRA = "infra"             # cancelled, timed out, needs approval: not the code
UNSTARTED = "unstarted"     # nothing ran within the start timeout
NO_CI = "no-ci"             # no check runs at all, ever (the repo has no CI)
TIMED_OUT = "timed-out"     # still running when the total timeout hit

_BAD = {"failure"}
_OK = {"success", "neutral", "skipped"}
SHA_RE = re.compile(r"[0-9a-f]{40}")


def state_of(runs):
    """The state of one branch from its check runs (dicts with `status` and
    `conclusion`): PENDING while any run is unfinished, then FAILED if any
    failed, INFRA if any ended some other way than success, else PASSED. None
    when there are no runs yet."""
    if not runs:
        return None
    if any(r.get("status") != "completed" for r in runs):
        return PENDING
    concl = {r.get("conclusion") for r in runs}
    if concl & _BAD:
        return FAILED
    if concl - _OK:
        return INFRA
    return PASSED


def started(runs):
    """Whether any check run has left the queue (a runner picked it up)."""
    return any(r.get("status") != "queued" for r in runs or [])


# -- the stack ------------------------------------------------------------------
def stack_parents(branches, is_ancestor):
    """{branch: its nearest ancestor among `branches`, or None}.
    `is_ancestor(a, b)`: a is strictly below b (same tip counts once, for the
    name that sorts first), so the relation has no cycles."""
    parents = {}
    for b in branches:
        below = [a for a in branches if a != b and is_ancestor(a, b)]
        nearest = sorted(a for a in below
                         if not any(o != a and is_ancestor(a, o) for o in below))
        parents[b] = nearest[0] if nearest else None
    return parents


def ancestors(parents, branch):
    out = []
    while parents.get(branch):
        branch = parents[branch]
        out.append(branch)
    return out


def depth(parents, branch):
    return len(ancestors(parents, branch))


def matters(parents, states, branch):
    """A branch whose ancestors have not failed (see the module docstring)."""
    return not any(states.get(a) == FAILED for a in ancestors(parents, branch))


def finished(parents, states):
    """Whether every branch that matters has a final state."""
    return not any(states.get(b) in (None, PENDING, WAITING)
                   for b in parents if matters(parents, states, b))


def failed_roots(parents, states):
    """The failed branches that matter, parents first."""
    return sorted((b for b in parents
                   if states.get(b) == FAILED and matters(parents, states, b)),
                  key=lambda b: (depth(parents, b), b))


def watch(parents, fetch, start_timeout, total_timeout, poll=POLL_SECONDS,
          clock=None, sleep=None, say=lambda s: None):
    """Poll until every branch that matters has finished -> {branch: state}.

    `fetch(branch) -> [check run dicts]` (may raise: that poll just keeps the
    branch's earlier state). Ends early with UNSTARTED when nothing for a
    branch left the queue by `start_timeout`, and with TIMED_OUT at
    `total_timeout`."""
    # looked up here, not as defaults, so a test's fake clock is the one used
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    t0 = clock()
    states: dict = {}
    seen_started: set = set()
    last = None
    while True:
        for b in sorted(parents, key=lambda b: (depth(parents, b), b)):
            if not matters(parents, states, b):
                continue
            try:
                runs = fetch(b)
            except Exception as e:  # a flaky poll must not end the watch
                say(f"couldn't read CI for {b}: {e}")
                continue
            if started(runs):
                seen_started.add(b)
            s = state_of(runs)
            if s is None:
                s = NO_CI if clock() - t0 >= start_timeout else WAITING
            elif s == PENDING and b not in seen_started \
                    and clock() - t0 >= start_timeout:
                s = UNSTARTED
            states[b] = s
        if finished(parents, states):
            return states
        if clock() - t0 >= total_timeout:
            return {b: (TIMED_OUT if s in (None, PENDING, WAITING) else s)
                    for b, s in states.items()}
        shown = {b: s for b, s in states.items() if matters(parents, states, b)}
        if shown != last:
            last = shown
            say("CI: " + ", ".join(f"{b.rsplit('/', 1)[-1]} {s}"
                                   for b, s in sorted(shown.items())))
        sleep(poll)


def summary_lines(states, parents):
    """One line per branch for the log."""
    out = []
    for b in sorted(parents, key=lambda b: (depth(parents, b), b)):
        s = states.get(b)
        if not matters(parents, states, b):
            out.append(f"  {b}: not waited for (an ancestor failed; it will "
                       "be rebased on the fix)")
        else:
            out.append(f"  {b}: {s or 'unknown'}")
    return out


def stuck(states):
    """Branches whose CI didn't run to a result: (branch, why) for the log.
    Never a reason to reopen the session: it is not the code's fault."""
    why = {UNSTARTED: "no check run started (runners down?)",
           NO_CI: "no check runs appeared (the repo may have no CI)",
           TIMED_OUT: "still running when the wait ended",
           INFRA: "cancelled, timed out or waiting for approval"}
    return [(b, why[s]) for b, s in sorted(states.items()) if s in why]


# -- the prompt -----------------------------------------------------------------
def _fence(text):
    return text.replace("```", "'''")


def resume_text(failures, parents, can_push=True):
    """The prompt that reopens the session after CI failed.

    `failures`: [(branch, [(job name, log text)])], parents first. The logs
    are CI output from code the session wrote, shown as data."""
    lines = ["CI ran on the pull requests the launcher opened for your "
             "branches, and it FAILED. The container and your push access "
             "are still alive, but only until you exit again. Fix each "
             "failure below, run the failing tests locally until they pass, "
             "then commit and push (new commits; never skip, weaken or "
             "delete a test or a CI job to make it pass) and stop.\n",
             "Do not edit anything under `.github/`: the launcher re-checks "
             "the branches after you stop, asks the user about every "
             "privileged file you changed, and closes the PR unless they "
             "approve.\n"]
    for branch, jobs in failures:
        kids = sorted(b for b in parents if branch in ancestors(parents, b))
        lines.append(f"## `{branch}`\nStart with `git switch {branch}`.")
        if kids:
            lines.append("Branches stacked on it, which the launcher rebases "
                         "onto your fix after you stop (leave them alone): "
                         + ", ".join(f"`{k}`" for k in kids))
        for name, log in jobs:
            lines.append(f"### failed job: {name}\n"
                         f"```\n{_fence(resume.tail_text(log))}\n```")
        if not jobs:
            lines.append("(No job log could be fetched: look at the PR's "
                         "checks.)")
        lines.append("")
    return "\n".join(lines)


def restack_text(conflicts):
    """The prompt for rebases the launcher could not finish: [(branch, why)]."""
    lines = ["After your fix, the launcher tried to rebase the branches "
             "stacked on the fixed one, and these did not go through:\n"]
    lines += [f"- `{b}`: {why}" for b, why in conflicts]
    lines += ["", "For each, in the order listed: `git switch` to it and "
              "`git rebase --onto <its parent branch> <the parent's old tip> "
              "<branch>` (the parent's old tip is the commit the branch was "
              "stacked on; `git reflog` shows it), resolve conflicts (never "
              "merge commits), run the tests, then `git push "
              "--force-with-lease`. Stop when every branch sits on its "
              "parent."]
    return "\n".join(lines)


# -- fixing a stack ---------------------------------------------------------------
def make_is_ancestor(git, tips):
    """`is_ancestor` for stack_parents, from the branches' tips and git."""
    def is_ancestor(a, b):
        if tips[a] == tips[b]:
            return a < b
        return git("merge-base", "--is-ancestor", tips[a], tips[b])[0] == 0
    return is_ancestor


def restack(git, parents, old_tips):
    """Rebase each branch stacked on one whose tip has moved since `old_tips`
    onto its parent's new tip, parents first -> (rebased, conflicts).
    `conflicts`: [(branch, why)]; a branch under a conflicted one is listed too.
    A rebase that stops is aborted, so the checkout is never left mid-rebase.
    Works on the local branches; the caller pushes `rebased`."""
    rebased: list = []
    conflicts: list = []
    bad: set = set()
    for b in sorted(parents, key=lambda b: (depth(parents, b), b)):
        p = parents[b]
        if p is None:
            continue
        if p in bad:
            bad.add(b)
            conflicts.append((b, f"blocked: its parent `{p}` didn't rebase"))
            continue
        rc, cur = git("rev-parse", "--verify", "-q", f"refs/heads/{p}^{{commit}}")
        cur = cur.strip()
        if rc != 0 or cur == old_tips[p]:
            continue            # the parent did not move
        if git("merge-base", "--is-ancestor", cur, f"refs/heads/{b}")[0] == 0:
            continue            # already sits on it
        rc, out = git("rebase", "--onto", p, old_tips[p], b)
        if rc != 0:
            git("rebase", "--abort")
            bad.add(b)
            conflicts.append((b, "conflicts rebasing onto "
                              f"`{p}`: " + resume.tail_text(out, 300)))
        else:
            rebased.append(b)
    return rebased, conflicts
