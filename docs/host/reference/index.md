# Reference

* [claude_sandbox_deps.yaml](repo-deps-file.md) - Schema, caching, base-OS choice and trust rules for the file a repo uses to get tooling installed in its sandbox.
* [The final check](final-check.md) - What runs when you exit Claude, and how failures resume the session so it can fix them before teardown.
* [The session's CLAUDE.md](sandbox-claude-md.md) - How the sandbox's ~/.claude/CLAUDE.md is rendered, why it is kept small, and where on-demand detail lives.
* [The per-repo config store](repo-config-store.md) - Flags, prompt answers and deps/host files the launcher remembers per repo on the host.
