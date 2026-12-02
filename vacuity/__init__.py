"""
vacuity — find tests that pass no matter what your code does.

The problem is not that tests fail. It is that tests which cannot fail still look
green, still count toward coverage, and still convince everyone the code is fine.

Three findings, in increasing order of severity:

    TAUTOLOGY    a test whose body cannot fail -- no assertion, or assertions on
                 values it computed itself
    UNREACHABLE  a test whose assertions never execute, because the body returns
                 or raises first
    VACUOUS      a test that only passes because it is skipped, xfail'd,
                 swallowed by a bare except, or never collected

`vacuity` finds these statically, without running anything, so it works on code
you cannot execute and cannot take minutes on a large repository.

The stronger tool is mutation testing: change the source and check the test goes
red. That is the ground truth, and `vacuity --verify` runs it. The static pass is
fast enough to run in an editor on every save, which is the point.
"""

from __future__ import annotations

__version__ = "0.1.0"

from . import _fsutil, astscan, report, runner  # noqa: F401
from .astscan import Finding, scan_file, scan_tree, Severity  # noqa: F401

__all__ = [
    "Finding", "Severity", "scan_file", "scan_tree",
    "astscan", "report", "runner",
]
