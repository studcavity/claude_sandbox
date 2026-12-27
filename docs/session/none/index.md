---
okf_version: "0.3"
title: "claude_sandbox session guide (no-repo backend)"
description: "Situational guidance for a Claude Code session in a claude_sandbox container with no repository and no credentials (nothing leaves the container); consult it when a task touches hazardous scripts, host resources, nested containers or a missing capability."
---

# Session guide (no-repo backend)

Task-specific guidance for a Claude Code session inside a claude_sandbox
container. `~/.claude/CLAUDE.md` holds the rules that always apply; read a page
here when its situation comes up. There is no repository, so the pages about
commits, CI and handing back do not apply.

* [Gating hazardous scripts](hazard-guard.md) - The guard line to put at the top of any script that could damage a real machine; read before writing a script that uses sudo, deletes files, installs packages or touches credentials.
* [Host directories and USB devices](host-access.md) - How to find out what host resources this sandbox has, and how to ask for a USB device or mount; read before a task that needs hardware or host files.
* [Containers inside this sandbox](nesting.md) - Whether this sandbox can run nested containers (Incus), how to use them, and how to ask for the capability; read before a task that needs to start containers or VMs.
* [When the sandbox lacks something](missing-capabilities.md) - What to do instead of faking or giving up when a task needs a device, permission, host service, credential or tool this sandbox cannot provide.
