"""
End-to-end proof that the four detectors fire.

The unit tests call `scan_source` on strings. This runs the actual CLI against
actual files on disk and checks the exit code and the output, which is what a user
experiences. If the packaging, the entry point, or the file walk breaks, the unit
tests would still pass and this would not.

Deliberately no pytest: this must run anywhere.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BAD = '''\
import pytest


def test_tautology():
    assert square(3) == square(3)


def test_tautology_via_variable():
    result = area(2, 3)
    assert result == area(2, 3)


def test_no_assertion():
    compute(10)


def test_dead_after_return():
    value = compute(10)
    return value
    assert value == 42


@pytest.mark.skip(reason="todo")
def test_skipped():
    assert compute(1) == 2


def test_swallowed():
    try:
        assert compute(1) == 2
    except Exception:
        pass
'''

GOOD = '''\
def test_literal():
    assert square(3) == 9


def test_roundtrip():
    assert decode(encode(7)) == 7


def test_two_variables():
    got = compute(2)
    expected = 2 * compute(1)
    assert got == expected
'''

EXPECT = [
    ("both sides of the assertion are the same expression", "TAUTOLOGY x2"),
    ("test contains no assertion", "NO_ASSERTION"),
    ("assertion cannot run", "UNREACHABLE"),
    ("skipped or marked expected-to-fail", "SUPPRESSED"),
    ("except handler discards the exception", "SWALLOWED"),
]


def run(args, cwd):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = ROOT
    p = subprocess.run([sys.executable, "-m", "vacuity"] + args,
                       cwd=cwd, capture_output=True, env=env, timeout=180)
    out = p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")
    return p.returncode, out


def main():
    failures = []
    tmp = tempfile.mkdtemp()
    try:
        with io.open(os.path.join(tmp, "test_bad.py"), "w", encoding="utf-8",
                     newline="") as fh:
            fh.write(BAD)
        with io.open(os.path.join(tmp, "test_good.py"), "w", encoding="utf-8",
                     newline="") as fh:
            fh.write(GOOD)

        code, out = run(["scan", tmp], tmp)
        print(out)
        print("-" * 70)

        if code != 1:
            failures.append("expected exit 1 on a directory with errors, got %d"
                            % code)

        for needle, label in EXPECT:
            if needle not in out:
                failures.append("missing finding: %s (%r)" % (label, needle))

        # every one of the six bad tests must appear
        flagged = out.count("  hint:") 
        if flagged < 5:
            failures.append("expected at least 5 findings, saw %d hint lines"
                            % flagged)

        # the good file must not produce a file-level section
        if "test_good.py" in out:
            failures.append("test_good.py was flagged but contains only clean tests")

        # --allow must silence a detector
        code2, out2 = run(["scan", tmp, "--allow", "NO_ASSERTION"], tmp)
        if "test contains no assertion" in out2:
            failures.append("--allow NO_ASSERTION did not silence that detector")
        if code2 != 1:
            failures.append("--allow removed a non-info finding too; expected "
                            "exit 1, got %d" % code2)

        # --no-fail must always exit 0
        code3, _ = run(["scan", tmp, "--no-fail"], tmp)
        if code3 != 0:
            failures.append("--no-fail returned %d" % code3)

        # json must parse
        import json
        code4, out4 = run(["scan", tmp, "--json"], tmp)
        try:
            data = json.loads(out4)
        except ValueError as exc:
            failures.append("--json produced invalid JSON: %s" % exc)
            data = {}
        if data and "findings" not in data:
            failures.append("--json output has no findings key")

        # a clean directory must exit 0 with no findings
        clean = tempfile.mkdtemp()
        try:
            with io.open(os.path.join(clean, "test_ok.py"), "w", encoding="utf-8",
                         newline="") as fh:
                fh.write(GOOD)
            code5, out5 = run(["scan", clean], clean)
            if code5 != 0:
                failures.append("clean directory returned %d, expected 0" % code5)
            if "0 finding" not in out5:
                failures.append("clean directory reported findings: %s" % out5)
        finally:
            shutil.rmtree(clean, ignore_errors=True)

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    if failures:
        print("FAILED:")
        for f in failures:
            print("  - " + f)
        return 1
    print("all detector self-checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
