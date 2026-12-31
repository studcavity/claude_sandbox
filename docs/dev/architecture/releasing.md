---
type: Procedure
title: "Cutting a release"
description: "How a tag becomes a signed wheel on a GitHub release, how pre-release and stable are decided, and the one-time repository settings that make tags and releases immutable."
tags: [releases, ci, supply-chain]
generated: { by: "claude-code/claude-sonnet-5-5", at: "2026-12-31T00:00:00Z" }
sources:
  - id: workflow
    resource: https://github.com/studcavity/claude_sandbox/blob/main/.github/workflows/release.yml
    title: The release workflow
  - id: check
    resource: https://github.com/studcavity/claude_sandbox/blob/main/scripts/release_check.py
    title: Tag and wheel checks
---

csbx is distributed as one wheel per GitHub release (see
[Install and update](../../host/guides/install-and-update.md) for the users' side).
Nothing is published to PyPI.

# One-time repository setup

These are settings, so they cannot be made from a sandbox; do them on the host.

1. **Settings > General > Releases: enable "Immutable releases".** Once a release is
   published its tag and assets can no longer be changed or deleted.
2. Apply the tag ruleset: `gh api -X POST repos/OWNER/REPO/rulesets --input
   rulesets/optional/immutable-release-tags.json`. `v*` tags cannot be moved or deleted
   by anyone (there is deliberately no admin bypass), including before publication.
3. Merge the release workflow through a PR. The launcher holds any branch that touches
   `.github/` until you confirm it, because workflows run with extra privilege.

# The version is the tag

The wheel's version comes from the git tag (`setuptools-scm`): `v1.2.3` builds
`claude_sandbox-1.2.3-py3-none-any.whl`. `v1.3.0rc1` (or `v1.3.0-rc.1`) is also accepted
for an early build. There is no version number in the source to bump.

# Procedure

1. Make sure `main` is green (`tests-passed`) and contains what you want to ship.
2. From your own machine, not a sandbox (a session's deploy key must never push tags):
   `git fetch origin && git tag v1.2.3 origin/main && git push origin v1.2.3`.
3. The `release` workflow runs on the tag. It refuses a tag that is not a release tag or
   not on `main`, runs the tests, builds the wheel with the skills vendored in, checks the
   wheel's version equals the tag, installs it as a uv tool and runs `csbx --version`,
   attests it (sigstore build provenance), and creates a **draft pre-release** with the
   wheel attached. It never publishes.
4. Open the draft on GitHub. Check the notes and the asset. **Leave "Set as a
   pre-release" ticked** to ship to the pre-release channel only, or **untick it** to make
   the release stable. Publish.
5. Verify: `gh attestation verify <wheel> --repo OWNER/REPO`, then `csbx --self-update`
   on a host.

Stable vs pre-release is only that checkbox; the version number does not decide it. The
update check ([update.py](../../../claude_sandbox/update.py)) reads the flag from the
GitHub API, and ignores any release whose wheel is not named for the tag's version, is
not served from this repository's release downloads, or lacks the SHA-256 digest GitHub
records, because it could not be verified.

# Automatic tagging

`.github/workflows/autotag.yml` runs on every push to `main` (a merged PR). It runs
`scripts/next_tag.py`, which reads the conventional commits since the highest stable `vX.Y.Z`
tag: `type!:` or a `BREAKING CHANGE:` footer bumps major (minor while major is 0), `feat`
bumps minor, `fix`/`perf` bump patch, and anything else releases nothing. If a release is
due it pushes the tag and dispatches `release.yml` on it (a tag pushed with the workflow
token starts no workflow, hence the `workflow_dispatch` trigger). You still review and
publish the draft. It needs:
- the `no-tag-pushes` ruleset **not** applied (or `github-actions` added as a bypass actor);
  `immutable-release-tags` is fine, it only blocks moving or deleting tags;
- a first stable tag made by hand; with none, nothing is tagged.
Delete the workflow to go back to tagging by hand.

# Mistakes

- **Bad tag, nothing published**: delete the draft release, disable the tag ruleset for a
  moment, delete and re-push the tag.
- **Bad release, already published**: it cannot be changed. Publish a fixed version; if
  the bad one is stable, make sure the new one is stable too (the newest version wins).
  A published release can still be re-marked as pre-release to take it off the stable
  channel, unless GitHub refuses that for immutable releases; if it does, ship the fix.
- **Workflow fails after the tag exists**: fix on `main` and tag the next version; do not
  reuse the tag.

# Why a draft, not a published release

With immutable releases, assets can only be attached while a release is still a draft, so
the workflow creates the draft, and a person publishes it. That also keeps a human between
a pushed tag and anything users can install.
