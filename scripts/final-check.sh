#!/bin/bash
# The sandbox's final check (`check:` in claude_sandbox_deps.yaml): CI's lint and
# unit tests, run in the container when Claude exits so a failure can be fixed
# in the same session. Exits non-zero on any failure. The real-container tests
# (tests/integration) are slow and left to CI's `integration` job; run
# ./scripts/smoke.sh to run them by hand.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
[ -d .venv ] || python3 -m venv .venv
# shellcheck disable=SC1091
. .venv/bin/activate
pip install -q -r requirements-dev.txt
ruff check claude_sandbox scripts tests
python -m mypy claude_sandbox scripts/*.py
shellcheck run.sh scripts/*.sh .githooks/*
python -m pytest -q -p no:cacheprovider -n auto
