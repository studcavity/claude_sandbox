"""session_tool.py - install the commit checker in the sandbox as `sandbox-check`."""

import os
from claude_sandbox.container.incus import HOME


SESSION_TOOL_DIR = f"{HOME}/.local/share/claude-sandbox"


SESSION_TOOL_BIN = f"{HOME}/.local/bin/sandbox-check"


# All of portable/ (the checker's logic and what it imports) plus the empty
# package __init__, laid out as a package so the wrapper can run
# `python3 -P -m claude_sandbox.portable.check` with the directory on
# PYTHONPATH (-P: the repo being checked, which may be this one, must not
# shadow it). That works the same whether the launcher runs from a checkout or
# an installed wheel (no scripts/ directory there). portable/ is stdlib-only
# and imports nothing outside itself (a test enforces both).


SESSION_TOOL_PACKAGE = "claude_sandbox/portable"


SESSION_TOOL_WRAPPER = """#!/bin/sh
# Installed by claude_sandbox. Lints this session's own commits (everything
# since the remote's default branch) with the same rules CI and the launcher
# use. With arguments it is just `python3 -P -m claude_sandbox.portable.check`.
set -eu
PYTHONPATH="${HOME}/.local/share/claude-sandbox"
export PYTHONPATH
if [ "$#" -gt 0 ]; then exec python3 -P -m claude_sandbox.portable.check "$@"; fi
# Best effort: without a fresh origin the "behind" check would be stale.
timeout 30 git fetch -q origin || echo "sandbox-check: fetch failed; behind-check may be stale" >&2
base=$(git rev-parse --verify -q origin/HEAD || git rev-parse --verify -q origin/main \
       || git rev-parse --verify -q origin/master) || {
  echo "sandbox-check: can't find origin's default branch" >&2; exit 2; }
exec python3 -P -m claude_sandbox.portable.check --fresh "$base" HEAD
"""


def session_tool_archive(files):
    """The session tools as ONE gzipped tar (paths relative to `/`), so they
    arrive in a single exec instead of one per file. Deterministic (fixed
    mtime and owner), names are constants of ours, nothing user-controlled."""
    import io
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.USTAR_FORMAT,
                      compresslevel=6) as tar:
        for path, data, mode in files:
            info = tarfile.TarInfo(path.lstrip("/"))
            info.size, info.mode, info.mtime = len(data), int(mode, 8), 0
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def session_tool_files(src_dir):
    """[(path in the container, bytes, mode)] for the in-sandbox checker."""
    portable = sorted(n for n in os.listdir(os.path.join(src_dir, SESSION_TOOL_PACKAGE))
                      if n.endswith(".py"))
    rel = ["claude_sandbox/__init__.py",
           *(f"{SESSION_TOOL_PACKAGE}/{n}" for n in portable)]
    files = []
    for name in rel:
        with open(os.path.join(src_dir, name), "rb") as f:
            files.append((f"{SESSION_TOOL_DIR}/{name}", f.read(),
                          "0644"))
    files.append((SESSION_TOOL_BIN, SESSION_TOOL_WRAPPER.encode(), "0755"))
    return files
