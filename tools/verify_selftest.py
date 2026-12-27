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

# A red baseline cannot prove anything about a mutant's test result.
BROKEN_TESTS = "from lib import add\n\n" \
               "def test_already_broken():\n" \
               "    assert add(2, 3) == 99\n"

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


def build(root, tests_source, lib_source=LIB):
    with io.open(os.path.join(root, "lib.py"), "w", encoding="utf-8",
                 newline="") as fh:
        fh.write(lib_source)
    os.makedirs(os.path.join(root, "tests"), exist_ok=True)
    with io.open(os.path.join(root, "tests", "test_lib.py"), "w", encoding="utf-8",
                 newline="") as fh:
        fh.write(tests_source)


def run_verify(root, target="tests"):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = ROOT + os.pathsep + root
    p = subprocess.run(
        [sys.executable, "-m", "vacuity", "verify", root,
         "--target", target, "--timeout", "90"],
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

    # ---- 3. a red baseline cannot prove that any mutant was caught ------
    broken = tempfile.mkdtemp()
    try:
        build(broken, BROKEN_TESTS)
        code, out = run_verify(broken)
        print("=== already failing baseline ===")
        print(out)
        if code != 2 or "baseline tests did not pass (exit 1)" not in out:
            failures.append("broken baseline: expected exit 2 with the "
                            "pytest baseline failure, got %d\n%s" % (code, out))
        if "% caught" in out or "SURVIVED" in out:
            failures.append("broken baseline produced a mutation score")
        # A missing test target also fails before mutation, even when another
        # directory contains tests importing the candidate source file.
        os.mkdir(os.path.join(broken, "empty"))
        code, out = run_verify(broken, target="empty")
        print("=== empty baseline target ===")
        print(out)
        if code != 2 or "baseline tests did not pass (exit 5)" not in out:
            failures.append("empty baseline: expected exit 2 with no tests "
                            "collected, got %d\n%s" % (code, out))
        if "% caught" in out or "SURVIVED" in out:
            failures.append("empty baseline produced a mutation score")
        with io.open(os.path.join(broken, "lib.py"), "r", encoding="utf-8") as fh:
            if fh.read() != LIB:
                failures.append("baseline rejection modified the source")
        if os.path.exists(os.path.join(broken, ".vacuity-journal.json")):
            failures.append("baseline rejection created a journal")
    finally:
        shutil.rmtree(broken, ignore_errors=True)

    # ---- 4. a green baseline can still yield inconclusive mutant runs ---
    # A mutation of the first tuple item prevents pytest collection entirely.
    # Mutation of the second item is genuinely detected by a test, while the
    # third is unchecked. The one-item case catches the old false green exit.
    no_tests = """from lib import probe
if probe() == 1:
    def test_probe():
        assert probe() == 1
"""
    mixed_tests = """from lib import probe
if probe()[0] == 1:
    def test_probe():
        assert probe()[1] == 2
"""
    cases = (
        ("def probe():\n    return 1\n", no_tests,
         "1 mutation(s), 0 caught, 0 survived, 1 inconclusive"),
        ("def probe():\n    return (1, 2, 3)\n", mixed_tests,
         "3 mutation(s), 1 caught, 1 survived, 1 inconclusive"),
    )
    for index, (lib_source, tests_source, summary) in enumerate(cases):
        uncertain = tempfile.mkdtemp()
        try:
            build(uncertain, tests_source, lib_source=lib_source)
            code, out = run_verify(uncertain)
            print("=== inconclusive mutant case %d ===" % (index + 1))
            print(out)
            if code != 2 or summary not in out or "test command exit 5" not in out:
                failures.append("inconclusive mutant: expected exit 2 and "
                                "accurate counts, got %d\n%s" % (code, out))
            if "% caught" in out or "every mutation was caught" in out:
                failures.append("inconclusive mutant produced a conclusive score")
            # Read bytes to detect line-ending changes as well as source edits.
            with io.open(os.path.join(uncertain, "lib.py"), "rb") as fh:
                if fh.read() != lib_source.encode("utf-8"):
                    failures.append("inconclusive mutation did not restore source")
            if os.path.exists(os.path.join(uncertain, ".vacuity-journal.json")):
                failures.append("inconclusive mutation left a journal")
        finally:
            shutil.rmtree(uncertain, ignore_errors=True)

    # ---- 5. dry run must not modify anything ----------------------------
    dry = tempfile.mkdtemp()
    try:
        # A red suite must still be able to inspect the planned mutations.
        build(dry, BROKEN_TESTS)
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONPATH"] = ROOT + os.pathsep + dry
        p = subprocess.run(
            [sys.executable, "-m", "vacuity", "verify", dry, "--dry-run"],
            cwd=dry, capture_output=True, env=env, timeout=180)
        with io.open(os.path.join(dry, "lib.py"), "r", encoding="utf-8") as fh:
            if fh.read() != LIB:
                failures.append("--dry-run modified the source")
        if p.returncode != 0:
            failures.append("--dry-run unexpectedly ran the red baseline")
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
          "rejects invalid baselines and inconclusive mutants, "
          "and dry-runs without executing tests")
    return 0


if __name__ == "__main__":
    sys.exit(main())
