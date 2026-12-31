---
type: Reference
title: "The per-repo config store"
description: "What the launcher remembers for each repo on the host: flags, prompt answers, and deps/host files kept outside the repo."
tags: [config, deps, prompts]
generated: { by: "claude-code/claude-sonnet-5-5", at: "2026-12-13T00:00:00Z" }
---

# The per-repo config store

Each repo (`owner/name`, or the resolved path with `--local`) gets a directory
on the host: `~/.config/claude_sandbox/repos/<name>-<hash>/` (under
`$XDG_CONFIG_HOME` when set). Only you write it; the repo never sees it.

| file | what it is |
| --- | --- |
| `config.json` | remembered flags and remembered prompt answers |
| `claude_sandbox_deps.yaml` | optional; used **instead of** the repo's own file |
| `claude_sandbox_host.yaml` | optional; ditto (requests still need your approval) |

The last two are for repos you don't want to put those files in. Drop the file
in the directory; it is validated exactly like a repo's. For the deps file the
session is told it came from the host user (nothing tells it about the host
file). Scripts your deps file names under `setup:` hold a PR for review like the
repo's own, and the background image refresh builds from your copy.

## Remembered flags
Flags that enable or decline something are saved when you pass them and applied
on later launches: `--nesting`, `--mount`, `--usb`, `--no-*` (mounts, usb,
files, deps, pr, final-check, provenance, prompts), `--tmux`, `--read-only`,
`--image`, `--model`, `--disk-size`, `--volume-size`. One-offs (`--name`,
`--shell`, `--rebuild`, `--timings`, ...) are never saved. `--allow-nesting`,
`--allow-mounts` and `--allow-files` are never saved: they approve whatever the
repo asks, including requests it has not made yet.

- What you type wins, even if it is the default value. For the model,
  `$CLAUDE_SANDBOX_MODEL` also wins over the saved one.
- `--unsave FLAG` forgets one saved flag (`--unsave tmux`, `--unsave mount`).
- `--mount` and `--usb` add to the saved list. A mount replaces a saved one on
  the same (or an overlapping) container path. Typing either also drops a saved
  `--no-mounts` or `--no-usb`, as `--allow-mounts` and `--allow-files` drop a
  saved `--no-mounts` and `--no-files`.
- Flags are saved only once a launch gets as far as starting the session.
- A saved mount whose directory is missing is skipped with a warning, and stays
  saved.

## Remembered answers
Yes/no answers to the launch prompts are saved, and the launch log says when a
saved one is used. Each is keyed by *what was asked about* (a mount's paths and
mode, a host file's hash, a ruleset's effects), so if the repo changes its
request you are asked again.

| prompt | remembered |
| --- | --- |
| nesting, USB devices, mounts, host files | yes and no |
| branch protection, rulesets, required checks, Actions hardening | **no** only |

A yes to the second group changes the repo's settings on GitHub. If you later
undo that change there, you are asked again rather than have it made silently.
Ending input at a prompt (Ctrl-D) counts as no for that launch and is not saved.
Not remembered at all: the held-PR, resume and update prompts, which are about
one event.

## Control
- `--no-saved-config`: ignore the store for this launch and write nothing.
- `--unsave FLAG`: forget one saved flag (see above).
- `--forget-config`: delete the repo's saved flags and answers, then launch. It
  works on a corrupt `config.json` too. Your deps and host files stay; delete
  those by hand.
- To change one answer, edit `config.json`. A corrupt file stops the launch
  rather than silently resetting.
- A corrupt or unreadable store stops a launch at the start. If saving fails
  later (no write access, a file broken meanwhile), you get a warning and the
  launch goes on.
- Sessions of one repo can run at once: each save takes a lock and merges
  with what is on disk.
