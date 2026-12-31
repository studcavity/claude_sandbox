"""backends/none.py - the no-repo backend (`--no-repo`): a container for prompting.

No repository, no GitHub, no network credential, and nothing comes back out:
the work is gone when the session ends unless a host directory was mounted
(`--mount DIR:rw`). Everything else in the launch is the base class's no-ops.
"""
from claude_sandbox.backends.base import Backend
from claude_sandbox.container.incus import HOME


class NoRepoBackend(Backend):
    kind = "none"
    template = "sandbox_CLAUDE_none.md"
    # the other common pages are about commits, tests and the deps file
    common_docs = ("hazard-guard.md", "host-access.md", "nesting.md",
                   "missing-capabilities.md")
    label = "(no repo)"
    has_repo = False

    def read_file(self, path):
        return None

    def populate(self, box, session_id):
        return HOME

    def access_lines(self, workdir, branch):
        return [f"- Working directory: `{workdir}`. There is no repository and "
                "no GitHub access, and nothing leaves this container: anything "
                "you want to keep must be in a host directory mounted "
                "read-write (see Host directories below), or the user must "
                "copy it out before the session ends."]

    def trusted(self):
        return True   # nothing was cloned, so there is nothing to be wary of
