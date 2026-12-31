---
type: Decision
title: "Spec 10: csbx as an installed wheel from GitHub releases"
description: "Replace run.sh and the checkout-with-a-venv with a uv-installed csbx command from release wheels, with a release-based update check and immutable tags."
tags: [decision, spec, packaging, releases]
generated: { by: "claude-code/claude-sonnet-5-5", at: "2026-12-31T00:00:00Z" }
---

# Spec 10: csbx as an installed wheel from GitHub releases

**Status:** implemented.

## Problem

The launcher ran from a git checkout through `run.sh`, which built a `./venv` on first
use and offered `git pull` when the checkout was behind its upstream. That check followed
the current branch's upstream, so a checkout on a branch without one never noticed it was
stale, and there was no way to name, pin or roll back a version.

## Decision

- **Install** with `uv tool install <release wheel>`. Linux only (it drives Incus);
  uv also supplies Python 3.12+. The command is `csbx`; `python -m claude_sandbox` is the
  same program. `run.sh` and the venv bootstrap are gone: nothing in `run.sh` was logic
  (a test enforced that), and the venv is now uv's.
- **Distribute** only through GitHub releases, not PyPI. Releases are cut from a `v*`
  tag; the workflow builds the wheel and creates a *draft* pre-release (attested), a
  person publishes it. "Immutable releases" plus a no-bypass tag ruleset freeze the tag
  and asset after that. The version is the tag (setuptools-scm).
- **Stable vs pre-release is GitHub's flag** on the release, not the version string:
  untick "pre-release" to make a release stable. Two channels: `stable` (default) and
  opt-in `pre-release`.
- **Update on boot** from the releases API (cached six hours), offered on a terminal and
  applied by `uv tool install --force --reinstall` of the downloaded wheel, then a
  restart. A git checkout is never updated by this (developers use git). An update
  replaces the environment running sessions import from (they load modules lazily
  while landing PRs and tearing down), so every running csbx holds a shared `flock`
  and an install takes it exclusively without blocking: it is refused, with a note,
  while any session runs. The old wheel (which uv's receipt points at) is deleted
  only after the new one installed.
- **Self-contained wheel.** What the launcher reads at run time (session docs, the base
  ruleset, templates) moved under `claude_sandbox/data/`; the skills (git submodules in
  a checkout) are vendored into the wheel at the pinned commit by the release build,
  only the parts a session receives (`skills/`) and the licences. `package-data` is the
  whole list of what ships (`include-package-data = false`). The
  in-container `sandbox-check` runs `python -m claude_sandbox.portable.check`, so it no
  longer needs `scripts/`.

## Options not taken

- **PyPI**: public, but the project is meant to be run from the repository's own
  releases; one distribution channel is fewer places to get wrong.
- **`uv tool upgrade`**: a tool installed from a URL is pinned to it, so it never upgrades.
- **uv's `#sha256=` fragment** to verify the download: uv accepted a wrong hash in testing,
  so the updater downloads the wheel itself and compares it with the digest GitHub
  records for the asset.
- **A `.deb`**: only worth it with a hosted apt repository for updates; `uv tool` covers
  the need on Linux.
- **`gh` for the update check**: the check must work before any login, so it is one
  unauthenticated `urllib` read.

## Verified by

`tests/test_update.py` (channels, cache, digest check, boot and `--self-update` flows),
`tests/test_packaging.py` (the built wheel's contents), `tests/test_release_check.py`,
`tests/test_release_workflow.py`.
