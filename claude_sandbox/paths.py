"""paths.py - where things live, in a checkout and in an installed wheel. Stdlib only.

One place for every location the code derives from its own file, so moving a
directory is a one-line change here instead of a hunt for `__file__`.

Everything the launcher reads at run time (session docs, the base ruleset,
templates, skills) lives under `DATA`, inside the package, so a wheel carries
it and a checkout finds it at the same relative place. `ROOT` (the directory
holding the package) is only a git checkout when `is_checkout()`; installed, it
is site-packages, so nothing may assume it holds the repo's other files.
"""
import os

PACKAGE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(PACKAGE)
DATA = os.path.join(PACKAGE, "data")  # session CLAUDE.md, deps reference, templates/
RULESETS = os.path.join(DATA, "rulesets")  # the launcher's base ruleset
SESSION_DOCS = os.path.join(DATA, "session_docs")  # the session's embedded docs


def is_checkout(root=ROOT):
    """True when this code runs from a git working copy of the project (a
    development checkout, editable or not) rather than an installed wheel."""
    return (os.path.exists(os.path.join(root, ".git"))
            and os.path.isfile(os.path.join(root, "pyproject.toml")))
