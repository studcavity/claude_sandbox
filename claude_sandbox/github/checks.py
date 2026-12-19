"""github/checks.py - read a commit's CI check runs and failed job logs.

Read-only, on the host, with the user's own `gh` login: the sandbox never
holds a credential for it. Used by `ci_watch` after the PRs are open.
"""
import re

from claude_sandbox.github import gh
from claude_sandbox.github.gh import gh_api

SHA_RE = re.compile(r"[0-9a-f]{40}")
_FIELDS = ("id", "name", "status", "conclusion", "html_url")


def check_runs(repo, sha):
    """The check runs of one commit: [{id, name, status, conclusion, html_url}].
    `sha` is a full commit id (a branch name would follow pushes mid-poll)."""
    if not SHA_RE.fullmatch(sha or ""):
        raise ValueError(f"not a full commit id: {sha!r}")
    data = gh_api("GET", f"/repos/{repo}/commits/{sha}/check-runs?per_page=100")
    return [{k: c.get(k) for k in _FIELDS}
            for c in (data or {}).get("check_runs", [])]


def failed_log(repo, job_id):
    """The log of a job's failed steps (what `gh run view --log-failed` shows).
    Untrusted text: the code under test wrote it."""
    return gh.run_log(repo, job_id)
