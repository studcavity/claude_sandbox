---
type: Guide
title: "Install and update csbx"
description: "Install the csbx command from a GitHub release wheel with uv, how it updates itself on launch, and how to follow the pre-release channel or run from a checkout."
tags: [usage, setup, releases]
generated: { by: "claude-code/claude-sonnet-5-5", at: "2026-12-31T00:00:00Z" }
sources:
  - id: update
    resource: https://github.com/studcavity/claude_sandbox/blob/main/claude_sandbox/update.py
    title: The update check and installer
  - id: releases
    resource: https://github.com/studcavity/claude_sandbox/releases
    title: Releases
---

csbx runs on **Linux hosts only** (it drives Incus). It is installed as a
[uv tool](https://docs.astral.sh/uv/concepts/tools/) from the wheel attached to a
[GitHub release](https://github.com/studcavity/claude_sandbox/releases). It is not on
PyPI. uv fetches a suitable Python (3.12 or newer) if the host has none.

# Install

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) first, then
install the newest **stable** release (`/releases/latest` is GitHub's newest release
that is not marked pre-release):

```
uv tool install "$(curl -fsSL https://api.github.com/repos/studcavity/claude_sandbox/releases/latest \
  | jq -r '.assets[] | select(.name | endswith(".whl")) | .browser_download_url')"
```

Make sure uv's tool directory is on `PATH` (`uv tool update-shell`), then `csbx --version`.
To start on the pre-release channel instead, install the newest release of any kind
(`.../releases?per_page=1`, then `.[0].assets`) and run `csbx --update-channel pre-release`.

Every wheel has a build attestation (it was built by this repository's release
workflow from the tagged commit). To check one you downloaded:

```
gh attestation verify claude_sandbox-X.Y.Z-py3-none-any.whl --repo studcavity/claude_sandbox
```

# How it updates

Each launch checks GitHub Releases (at most every six hours; the answer is cached in
`~/.cache/claude_sandbox/update-check.json`, with a 5 second timeout, so being offline
only costs a note). When a newer release exists:

- on a terminal it asks `Update now? [y/N]`; yes installs it with `uv tool install` and
  restarts the same command, so the launch you asked for runs on the new version;
- without a terminal it only prints a notice.

`csbx --self-update` installs the latest release of your channel immediately, with no
question and ignoring the cache. `--no-update-check` skips the boot check.

An update replaces the code that running sessions import from, so it **waits for them**:
every running csbx holds a shared lock (`~/.cache/claude_sandbox/session.lock`), and an
update is refused with a note ("other csbx sessions are running") while any is held. Finish
or exit those sessions, then update; the launch you started carries on on the current version.

The installer downloads the wheel itself and compares its SHA-256 with the digest GitHub
recorded for that release asset before uv sees it; a mismatch aborts the update and the
current version keeps running. Releases whose asset has no digest are ignored.

# Channels

A release is published as a **pre-release** by default and becomes **stable** when
someone unticks "Set as a pre-release" on it in GitHub. The channel decides which
releases are offered:

| channel | offered |
| --- | --- |
| `stable` (default) | the highest version among releases not marked pre-release |
| `pre-release` | the highest version among all releases |

`csbx --update-channel pre-release` (or `stable`) saves the choice in
`~/.config/claude_sandbox/settings.json`; `CSBX_UPDATE_CHANNEL` overrides it for one
run. Switching back to `stable` never downgrades: you stay on what you have until a
newer stable release appears. A release promoted to stable reaches the stable channel at
the next uncached check (up to six hours, or `--self-update`).

# Running from a checkout

For working on csbx itself, not for everyday use. A git checkout never checks for or
installs releases (`csbx --self-update` says so); update it with git.

```
git clone --recurse-submodules https://github.com/studcavity/claude_sandbox
cd claude_sandbox
uv run csbx --help                # uv builds an environment from pyproject.toml
uv pip install -r requirements-dev.txt && uv run pytest -n auto
```

`python -m claude_sandbox ...` is the same program as `csbx ...`. The skills are git
submodules in a checkout (refreshed on each launch); a release wheel carries them,
vendored at the commit the release was built from.

# If something is off

- **`uv` is not on PATH when updating**: install it, or reinstall by hand as above.
- **"wasn't installed with `uv tool install`"**: it was installed another way (pip,
  pipx); reinstall with uv, or update with that tool.
- **"other csbx sessions are running"**: close them (or let them finish), then run
  `csbx --self-update`.
- **Rate limited / offline**: the launch continues with a note; try `csbx --self-update`
  later.
