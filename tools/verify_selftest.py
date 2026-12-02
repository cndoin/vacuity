"""
Prove `vacuity verify` actually works: plant a defect, check it is caught.

The unit tests cover mutation *generation* and the journal. None of them run a
real test suite against real mutated source, so if the subprocess invocation, the
file rewriting, or the pass/fail interpretation broke, every unit test would still
pass. This builds a tiny project whose test suite is known-good, runs the real
verify pass, and requires that the mutants are caught.

It also requires that a *known-vacuous* test lets mutants through, because a tool
that reports everything caught is as broken as one that reports nothing caught --
in a way that is much easier to miss.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

LIB = '''\
def add(a, b):
    return a + b


def is_adult(age):
    if age < 18:
        return False
    return True
'''

GOOD_TESTS = '''\
from lib import add, is_adult


def test_add():
    assert add(2, 3) == 5
    assert add(-1, 1) == 0


def test_adult_boundary():
    assert is_adult(18) is True
    assert is_adult(17) is False
'''

# A suite that looks reasonable, asserts against literals, and still misses the
# boundary -- the failure mode this whole tool exists to find.
VACUOUS_TESTS = '''\
from lib import add, is_adult


def test_add():
    assert add(2, 3) == 5


def test_adult_obvious():
    assert is_adult(30) is True
    assert is_adult(5) is False
'''


def build(root, tests_source):
    with io.open(os.path.join(root, "lib.py"), "w", encoding="utf-8",
                 newline="") as fh:
        fh.write(LIB)
    os.makedirs(os.path.join(root, "tests"), exist_ok=True)
    with io.open(os.path.join(root, "tests", "test_lib.py"), "w", encoding="utf-8",
                 newline="") as fh:
        fh.write(tests_source)


def run_verify(root):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = ROOT + os.pathsep + root
    p = subprocess.run(
        [sys.executable, "-m", "vacuity", "verify", root,
         "--target", "tests", "--timeout", "90"],
        cwd=root, capture_output=True, env=env, timeout=600)
    out = p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")
    return p.returncode, out


def main():
    failures = []

    # ---- 1. a good suite must catch its mutants -------------------------
    good = tempfile.mkdtemp()
    try:
        build(good, GOOD_TESTS)
        code, out = run_verify(good)
        print("=== known-good suite ===")
        print(out)
        print("-" * 70)
        if "every mutation was caught" not in out:
            failures.append(
                "a test suite with real boundary checks did not catch every "
                "mutation; verify is under-reporting. Output tail:\n"
                + out[-1200:])
        if code != 0:
            failures.append("good suite: expected exit 0, got %d" % code)
        # the source must be byte-identical afterwards
        with io.open(os.path.join(good, "lib.py"), "r", encoding="utf-8") as fh:
            if fh.read() != LIB:
                failures.append("verify did not restore lib.py byte-for-byte")
        if os.path.exists(os.path.join(good, ".vacuity-journal.json")):
            failures.append("verify left a journal file behind")
    finally:
        shutil.rmtree(good, ignore_errors=True)

    # ---- 2. a vacuous suite must let some through -----------------------
    vac = tempfile.mkdtemp()
    try:
        build(vac, VACUOUS_TESTS)
        code, out = run_verify(vac)
        print("=== suite that misses the boundary ===")
        print(out)
        print("-" * 70)
        if "SURVIVED" not in out:
            failures.append(
                "a suite with no boundary test caught every mutation; verify is "
                "over-reporting. Output tail:\n" + out[-1200:])
        if code != 1:
            failures.append("vacuous suite: expected exit 1, got %d" % code)
        if os.path.exists(os.path.join(vac, ".vacuity-journal.json")):
            failures.append("verify left a journal file behind")
    finally:
        shutil.rmtree(vac, ignore_errors=True)

    # ---- 3. dry run must not modify anything ----------------------------
    dry = tempfile.mkdtemp()
    try:
        build(dry, GOOD_TESTS)
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONPATH"] = ROOT + os.pathsep + dry
        p = subprocess.run(
            [sys.executable, "-m", "vacuity", "verify", dry, "--dry-run"],
            cwd=dry, capture_output=True, env=env, timeout=180)
        with io.open(os.path.join(dry, "lib.py"), "r", encoding="utf-8") as fh:
            if fh.read() != LIB:
                failures.append("--dry-run modified the source")
        if b"would mutate" not in p.stdout:
            failures.append("--dry-run reported no planned mutations")
        if os.path.exists(os.path.join(dry, ".vacuity-journal.json")):
            failures.append("--dry-run created a journal")
    finally:
        shutil.rmtree(dry, ignore_errors=True)

    print()
    if failures:
        print("FAILED:")
        for f in failures:
            print("  - " + f)
        return 1
    print("verify self-checks passed: catches planted defects, restores source, "
          "and reports nothing for dry runs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
