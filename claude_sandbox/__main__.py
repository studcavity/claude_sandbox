"""`python -m claude_sandbox`: the same program as the installed `csbx` command.

Dependencies are the environment's business (uv installs the wheel with them;
a development checkout uses `uv run csbx` or its own venv), so there is no
bootstrap here.
"""
import sys

from claude_sandbox import cli

if __name__ == "__main__":
    sys.exit(cli.main())
