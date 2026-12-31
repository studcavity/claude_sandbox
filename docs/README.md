# Documentation

Three OKF bundles, one per reader. Start at the repository
[README](../README.md) for the introduction.

| Bundle | For | Start |
| --- | --- | --- |
| [`host/`](host/index.md) | the operator who launches sandboxes | guides, deps-file reference, security model |
| `session/` ([github](../claude_sandbox/data/session_docs/github/index.md), [local](../claude_sandbox/data/session_docs/local/index.md), [none](../claude_sandbox/data/session_docs/none/index.md)) | the Claude session inside a sandbox | copied into every container at launch, one variant per the session's backend, chosen at each launch |
| [`dev/`](dev/index.md) | people changing the launcher | architecture, decisions, plans |

`session/` lives inside the package (`claude_sandbox/data/session_docs/`) so the
installed wheel carries it. It is source for what the launcher embeds, not a bundle to read in
place: its `common/` concepts and one backend directory are assembled at launch
(see [dev/architecture/session-docs.md](dev/architecture/session-docs.md)).
Operator pages never restate what a session is told; they link to it.
