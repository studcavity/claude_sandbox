---
type: Architecture
title: "claude_sandbox package"
description: "Module map and layout rules for the claude_sandbox package, including the tested import layering."
tags: [architecture, layout]
generated: { by: "claude-code/claude-sonnet-5-5", at: "2026-11-19T01:06:00Z" }
---

# claude_sandbox package

Source layout. For usage start at the repository's top-level `README.md`; the
reasoning behind this layout is in [Spec 09](../decisions/09-package-layout.md).

Outside the package: `scripts/` (`sandbox_check.py` for CI, `release_check.py`,
`smoke.sh`, `final-check.sh`), `rulesets/` (this repo's own GitHub rulesets; the
launcher's base ruleset is `claude_sandbox/data/rulesets/`), `tests/`, `docs/`, `todo/` (follow-up requests, filed as
issues by CI), `claude_sandbox_deps.yaml` (this repo's own sandbox deps).

## Rules of the layout
- **`portable/` is stdlib-only and imports nothing outside itself.** It is the
  code that also runs in CI and inside the sandbox (the commit checker and
  what it needs). The launcher copies the whole directory, plus the empty
  `claude_sandbox/__init__.py`, into the sandbox; a test enforces both rules.
  Keep `claude_sandbox/__init__.py` empty for the same reason.
- **`github/` is everything that talks to GitHub from the host.** Code that
  writes to GitHub (`github/issues.py`, `land.py`) stays out of `portable/`.
- **Locations come from `paths.py`**, never from `__file__` elsewhere.
- **Layering** (`tests/test_layering.py`): `container/` imports only the leaf
  modules (`paths`, `timing`, `util`, `portable/`); `github/` may also use
  `container/` and `sessions`; `backends/` may use those and `provenance`;
  nothing below `cli`, `sandbox` and `options` imports them.
- Modules are imported by their own name (`from claude_sandbox.github import
  protect`). Where that would clash with a local variable the import is
  aliased `<package>_<module>` (`container_deps`, `github_land`).

## Modules
| file | role |
| --- | --- |
| `__main__.py` | `python -m claude_sandbox`: calls `cli.main()` (the installed `csbx` command is `cli:main` directly; the environment is uv's business, there is no bootstrap) |
| `cli.py` | `main()` and the launch sequence (`_launch`), the background image refresh |
| `options.py` | command-line defaults, the argument parser, normalising and validating arguments |
| `sandbox.py` | `Sandbox`: one container's lifecycle (create, secrets, clone, session, teardown), backend choice, the USB prompt |
| `render.py` | render the session `CLAUDE.md` from its template |
| `resume.py` | the final check's failure text and resume prompt, and running check output streams |
| `ci_watch.py` | watching CI on the session's PRs before teardown: check-run states, which stacked branches matter, the resume prompt, restacking children onto a fix |
| `mergecheck.py` | the final check's built-in test that each session branch merges cleanly into its base (conflicts only; being behind is fine) |
| `shell.py` | the shell snippets run in the container (marker file, git config, secrets, the session command) |
| `update.py` | the boot-time update check and `--self-update`: GitHub Releases, channels, digest-checked wheel download, `uv tool install` |
| `session_tool.py` | install the commit checker in the sandbox as `sandbox-check` |
| `credentials.py` | the Claude OAuth token file and the secrets piped into a session |
| `paths.py` | where things live: the package, `data/` (everything read at run time, so a wheel carries it), and `is_checkout()` |
| `bootstrap.py` | stdlib-only: create `venv/`, install requirements, re-exec |
| `update.py` | offer to `git pull` when this checkout is behind |
| `sessions.py` | session ids (Docker-style names), branch prefix, stale-key reaping, protection check |
| `provenance.py` | per-session commit-signing keys (public half kept on the host) and the `sandbox/provenance` status |
| `skills.py` | Claude skills shipped to every session, kept as git submodules under `data/skills/` (checked out at the pinned commit on each launch; the launch stops only if that fails and none are checked out) and copied into the container's `~/.claude/skills/` |
| `claude_config.py` | pre-answers Claude Code's first-run dialogs (theme, onboarding, API key, trust for repos you own) |
| `repo_config.py` | the per-repo store on the host (saved flags, remembered prompt answers, local deps/host files); a leaf module |
| `timing.py` | `--timings`: stages and call counts |
| `util.py` | logging, subprocess and signal helpers |
| `backends/base.py` | `Backend`: the parts of a launch that depend on where the code comes from (credential, clone, CLAUDE.md access text, landing) |
| `backends/github.py` | the GitHub backend: deploy key, clone over SSH, PRs and provenance, protection and Actions checks |
| `backends/local.py` | the local backend (`--local`): bundle in, bundle out, import into the host repo, review report, `--recover` |
| `backends/none.py` | the no-repo backend (`--no-repo`): no repository, no credential, nothing comes out; its own short session `CLAUDE.md` (`data/sandbox_CLAUDE_none.md`) and docs (`data/session_docs/none/`) |
| `container/incus.py` | `Container`: thin wrapper over `incus` (or `lxc`) |
| `container/images.py` | cached base/deps images, applying deps into a container |
| `container/deps.py` | parse/validate/download `claude_sandbox_deps.yaml` |
| `container/files.py` | approve, verify and place the deps file's `files:` entries |
| `container/host.py` | parse/approve `claude_sandbox_host.yaml` (USB requests) |
| `container/volumes.py` | size-capped volumes over `/tmp` and the clone dir; sweep of leaked ones |
| `container/pool.py` | free-space check (and opt-in growth) of the incus storage pool |
| `github/gh.py` | GitHub access via the `gh` CLI (invoke), repo-name validation, concurrent prefetch of a launch's independent reads |
| `github/client.py` | typed GitHub operations through PyGithub (PR info, status, comments); auth is still your `gh` login |
| `github/protect.py` | offer and apply the default-branch rulesets (`rulesets/`) |
| `github/hardening.py` | checks (and, after a yes, tightens) the repo's Actions settings so session code's CI runs stay untrusted |
| `github/checks.py` | a commit's check runs and a failed job's log (read-only, host side) |
| `github/land.py` | open PRs for a session's branches (labelled, with the commits' `Not verified` lines), hold privileged ones |
| `github/issues.py` | files an issue for each `todo/` file a commit adds to the default branch (`python -m claude_sandbox.github.issues`; run by `file-issues.yml`) |
| `github/labels.py` | the labels on issues and PRs |
| `github/templates.py` | validated `data/templates/pr.md` and `issue.md` |
| `portable/check.py` | the commit linter (CI, and inside the sandbox as `sandbox-check`); `scripts/sandbox_check.py` is its command line |
| `portable/todo.py` | the `todo/<name>.md` follow-up request format (name, size, heading) |
| `portable/untrusted.py` | sanitising session text, and the credential scan |
| `portable/names.py` | session-name and branch-root rules shared with the checker |
| `session_docs.py` | assemble `data/session_docs/` (common + this backend) into the OKF bundle shipped to `~/.claude/docs/sandbox/` |
| `data/sandbox_CLAUDE.md` | template for the sandbox's `~/.claude/CLAUDE.md` |
| `data/templates/` | PR and issue text |
