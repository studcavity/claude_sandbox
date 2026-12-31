---
type: Reference
title: "The final check (check: scripts and merge check)"
description: "What runs when you exit Claude, and how failures resume the session so it can fix them before teardown."
tags: [deps, check, teardown]
generated: { by: "claude-code/claude-sonnet-5-5", at: "2026-11-19T01:06:00Z" }
sources:
  - id: resume
    resource: https://github.com/studcavity/claude_sandbox/blob/main/claude_sandbox/resume.py
    title: Failure text and resume prompt
  - id: merge
    resource: https://github.com/studcavity/claude_sandbox/blob/main/claude_sandbox/mergecheck.py
    title: Built-in branch merge check
---

Exiting Claude does not tear the sandbox down at once. Scripts under `check:` in
[the deps file](repo-deps-file.md) (same entry shape as `setup:`) run first, in
the still-live container, in the clone, in order, each under its `timeout`,
streaming output to your terminal.[^resume]

If one fails you are asked `Resume the Claude session to fix it? [Y/n]`. Yes
reopens the same conversation (`claude --continue`: no new session, no adopting
branches) with a prompt holding each failing script's last ~6000 characters of
output. Claude fixes, commits and pushes (the deploy key is still valid), you
exit, and the check runs again, until it passes or you say no. Answering no, or
having no terminal, tears down as before with a warning in the log; what was
pushed still becomes a PR. Ctrl-C during the check skips it and tears down.
`--no-final-check`, `--no-deps` and `--shell` skip it.

# Watching CI

On GitHub, once the final check passes, the launcher opens the PRs *while the
session is still alive* and watches their check runs (on the host, with your
`gh` login; the sandbox never gets a credential for it). If CI fails you are
asked `CI failed (<branches>). Resume the Claude session to fix it? [Y/n]`, and
yes reopens the same conversation with the failed jobs' logs (the last ~6000
characters each, at most four jobs per branch).

- **One resume for everything.** It waits until every branch that matters has
  finished. A branch stacked on one that failed doesn't matter: it will be
  rebased on the fix and its CI starts over, so it is neither waited for nor
  reported.
- **Stacks.** After the fix, the launcher rebases each branch stacked above it
  onto it, parents first (`git rebase --onto <parent> <parent's old tip>
  <child>`), and pushes with `--force-with-lease`. A rebase that conflicts is
  aborted and handed back to the session to finish.
- **Runners down.** If no check has left the queue after `--ci-start-timeout`
  minutes (default 5), or nothing has finished after `--ci-timeout` (default
  30), the watch ends without reopening the session. So does a run that was
  cancelled, timed out or needs approval: that isn't the code's fault.
- **Ctrl-C** skips the watch and tears down; so does having no terminal.
  `--no-watch-ci` turns it off. A branch that was held opens no PR and isn't
  watched. At most three watches per session.
- **Privileged files.** A yes to a branch that touches `.github/`, hooks, deps
  or setup files covers those files as they were then. After each resumed push,
  and again at exit, the launcher asks `Keep its PR open? [y/N/d = show diff]` for any branch
  that added, edited, renamed or deleted one since, and closes the PR unless you
  say yes (without a terminal it closes it). The CI run that push triggered has
  already started, so a session told to fix CI is also told not to edit
  workflows.
- **Reviewing without leaving the terminal.** `d` at either prompt shows the
  diff from the default branch to the exact commit you'd be approving, in
  `less` (from GitHub, not from the container, which the session controls).
  Control and invisible characters are spelled out (`\x1b`, `\u202e`), and it
  says `INCOMPLETE` when GitHub didn't send every changed file.

# prek

When the clone has a `.pre-commit-config.yaml` at its root, `prek run --all-files`
(prek is installed in every sandbox, see [the deps file](repo-deps-file.md)) runs
after the repo's `check:` scripts, in the clone, on each session branch (a branch
without the file passes), with a 1800s timeout. A failure resumes the session like
a failing script. Hooks that fetch their own tools need network access.

# The launcher's own check

Whether or not the repo has `check:` scripts, the launcher judges each of the
session's branches alone against its base and reports a conflict (being behind is
fine).[^merge] On GitHub it covers the session's *pushed* `sbx/<session>/*`
branches after a fetch, each against the default branch (what its PR will
target); local branches never pushed, or moved since, are reported too. With
`--local` it covers the session's local branches against the base it started
from. Empty branches and other sessions' branches are ignored. Findings resume
the session like a failed script, and after the rebase the scripts run again.

# Writing a good check script

Point `check:` at one script that runs the repo's whole lint and test suite and
exits non-zero on any failure. Only the script's *path* comes from the default
branch; its contents come from the session's checkout, so this catches honest
mistakes. It is not a security boundary: the PR's CI is the real gate. This
repo's `scripts/final-check.sh` also runs the real-container tests in `tests/integration`
(including the smoke test) when the sandbox has a working Incus, and warns loudly when
it skips them. The repo's `claude_sandbox_host.yaml` requests nesting for that; launch
with `--allow-nesting` (or `--nesting`) to grant it. The check's timeout is 3600s because
the first nested run pulls images.

[^resume]: Failure text and resume prompt
[^merge]: Built-in branch merge check
