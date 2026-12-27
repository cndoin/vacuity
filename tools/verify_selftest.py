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

import base64
import hashlib
import io
import json
import os
import py_compile
import shutil
import signal
import subprocess
import sys
import tempfile
import time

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


def run_verify(root, target="tests", env_overrides=None, extra_args=()):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = ROOT + os.pathsep + root
    for key, value in (env_overrides or {}).items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    p = subprocess.run(
        [sys.executable, "-m", "vacuity", "verify", root,
         "--target", target, "--timeout", "90"] + list(extra_args),
        cwd=root, capture_output=True, env=env, timeout=600)
    out = p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")
    return p.returncode, out


def check_cache_isolation(root, caller_cache=False):
    """Reproduce a still-valid original .pyc after a same-size source edit."""
    lib_source = "def probe():\n    return 1\n"
    tests_source = r"""import json
import sys
from pathlib import Path
from lib import probe

def test_probe():
    with (Path(__file__).parents[1] / "observed.jsonl").open(
            "a", encoding="utf-8") as log:
        log.write(json.dumps([probe(), sys.pycache_prefix,
                              sys.dont_write_bytecode]) + "\n")
    assert probe() == 1
"""
    build(root, tests_source, lib_source=lib_source)
    path = os.path.join(root, "lib.py")
    stamp = 1609459200
    os.utime(path, (stamp, stamp))
    # Fix the timestamp before pytest imports lib in both processes so cache
    # validation is deterministic, rather than racing the wall-clock second.
    with io.open(os.path.join(root, "conftest.py"), "w", encoding="utf-8",
                 newline="") as fh:
        fh.write("import os\nfrom pathlib import Path\n\n"
                 "def pytest_sessionstart(session):\n"
                 "    os.utime(str(Path(__file__).parent / 'lib.py'), "
                 "(1609459200, 1609459200))\n")
    prefix = None
    if caller_cache:
        # A caller-provided prefix must not be borrowed either. Ask the same
        # interpreter to compute the platform-specific mirrored cache path
        # (Windows paths need not have the same structure as POSIX paths).
        prefix = os.path.join(root, "caller cache")
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        cache = subprocess.check_output(
            [sys.executable, "-B", "-X", "pycache_prefix=" + prefix,
             "-c", "import importlib.util,sys;"
             "print(importlib.util.cache_from_source(sys.argv[1]))", path],
            env=env, encoding="utf-8").rstrip("\r\n")
    else:
        cache = os.path.join(root, "__pycache__",
                             "lib." + sys.implementation.cache_tag + ".pyc")
    py_compile.compile(path, cfile=cache, doraise=True,
                       invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
    with io.open(cache, "rb") as fh:
        before = fh.read()
    cache_mtime = os.stat(cache).st_mtime_ns
    code, out = run_verify(
        root, env_overrides={"PYTHONPYCACHEPREFIX": prefix,
                             "PYTHONDONTWRITEBYTECODE": "1"})
    print("=== stale %s cache ===" % ("caller-prefix" if caller_cache else "project"))
    print(out)
    failures = []
    if code != 0 or "1 mutation(s), 1 caught, 0 survived, 0 inconclusive" not in out:
        failures.append("cached original code hid a real mutation: %d\n%s" %
                        (code, out))
    try:
        with io.open(os.path.join(root, "observed.jsonl"), "r",
                     encoding="utf-8") as fh:
            observations = [json.loads(line) for line in fh]
    except (IOError, ValueError):
        observations = []
    if len(observations) != 2 or [obs[0] for obs in observations] != [1, 3]:
        failures.append("baseline/mutant did not see original/modified source: %r"
                        % (observations,))
    else:
        prefixes = [obs[1] for obs in observations]
        if (not all(prefixes) or len(set(prefixes)) != 2 or prefix in prefixes or
                any(os.path.exists(item) for item in prefixes) or
                not all(obs[2] for obs in observations)):
            failures.append("test runs did not use separate, cleaned temporary "
                            "prefixes with bytecode writes disabled: %r"
                            % (observations,))
    with io.open(path, "rb") as fh:
        if fh.read() != lib_source.encode("utf-8"):
            failures.append("verification did not restore source bytes")
    with io.open(cache, "rb") as fh:
        if fh.read() != before or os.stat(cache).st_mtime_ns != cache_mtime:
            failures.append("verification changed an existing cache file")
    if os.path.exists(os.path.join(root, ".vacuity-journal.json")):
        failures.append("cache-isolation verification left a journal")
    return failures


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
        with io.open(os.path.join(good, "lib.py"), "rb") as fh:
            if fh.read() != LIB.encode("utf-8"):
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

    # ---- 5. cached original bytecode must not hide a real mutation ------
    for caller_cache in (False, True):
        cached = tempfile.mkdtemp()
        try:
            failures.extend(check_cache_isolation(cached, caller_cache))
        finally:
            shutil.rmtree(cached, ignore_errors=True)

    # ---- 6. exact bytes even with CRLF, BOM or Latin-1 -------------------
    for label, original in (
        ("LF", b"def probe():\n    return 1\n"),
        ("CRLF", b"def probe():\r\n    return 1\r\n"),
        ("UTF8-BOM", b"\xef\xbb\xbfdef probe():\r\n    return 1\r\n"),
        ("Latin1", b"# coding: latin-1\r\ndef probe():\r\n"
                   b"    caf\xe9 = 'ok'; return 1\r\n"),
    ):
        with tempfile.TemporaryDirectory() as fixture:
            build(fixture, "from lib import probe\ndef test_probe():\n"
                           "    assert probe() == 1\n")
            path = os.path.join(fixture, "lib.py")
            with io.open(path, "wb") as fh:
                fh.write(original)
            code, out = run_verify(fixture)
            print("=== byte-exact source %s ===" % label)
            print(out)
            with io.open(path, "rb") as fh:
                restored = fh.read()
            if (code != 0 or "1 mutation(s), 1 caught" not in out or
                    restored != original or
                    os.path.exists(os.path.join(fixture, ".vacuity-journal.json"))):
                failures.append("source %s was not mutated and restored safely: %s" %
                                (label, out))

    # A valid but unsupported encoding must be rejected without rewriting it.
    with tempfile.TemporaryDirectory() as fixture:
        build(fixture, "from lib import probe\ndef test_probe():\n"
                       "    assert probe() == 1\n")
        path = os.path.join(fixture, "lib.py")
        original = b"# coding: cp1252\r\ndef probe():\r\n    return 1\r\n"
        with io.open(path, "wb") as fh:
            fh.write(original)
        code, out = run_verify(fixture)
        print("=== unsupported source encoding ===")
        print(out)
        with io.open(path, "rb") as fh:
            restored = fh.read()
        if (code != 2 or "unsupported source encoding" not in out or
                "% caught" in out or restored != original or
                os.path.exists(os.path.join(fixture, ".vacuity-journal.json"))):
            failures.append("unsupported source was not safely skipped: " + out)

    # ---- 7. recovery cannot modify files outside the selected root -------
    for kind in ("absolute outside", "symlink outside", "legacy inside",
                 "source discovery symlink"):
        with tempfile.TemporaryDirectory() as fixture:
            root = os.path.join(fixture, "project")
            os.makedirs(root)
            build(root, "from lib import probe\ndef test_probe():\n"
                        "    assert probe() == 1\n",
                        lib_source="def probe():\n    return 1\n")
            inside = os.path.join(root, "lib.py")
            outside = os.path.join(fixture, "outside.py")
            with io.open(outside, "wb") as fh:
                fh.write(b"outside-sentinel")
            with io.open(inside, "rb") as fh:
                original = fh.read()
            if kind in ("symlink outside", "source discovery symlink"):
                candidate = os.path.join(root, "z.py")
                try:
                    os.symlink(outside, candidate)
                except (OSError, NotImplementedError):
                    print("SKIP boundary %s: symlinks unavailable" % kind)
                    continue
            elif kind == "legacy inside":
                candidate = inside
                with io.open(inside, "wb") as fh:
                    fh.write(original.replace(b"return 1", b"return 3"))
            else:
                candidate = outside
            journal_path = os.path.join(root, ".vacuity-journal.json")
            if kind != "source discovery symlink":
                saved = {"text": original.decode("ascii"),
                         "sha256": hashlib.sha256(original).hexdigest()}
                with io.open(journal_path, "w", encoding="utf-8") as fh:
                    json.dump({inside: saved, candidate: saved}, fh)
                with io.open(journal_path, "rb") as fh:
                    before_journal = fh.read()
            code, out = run_verify(root)
            print("=== project boundary %s ===" % kind)
            print(out)
            with io.open(inside, "rb") as fh:
                restored = fh.read()
            with io.open(outside, "rb") as fh:
                sentinel = fh.read()
            if restored != original or sentinel != b"outside-sentinel":
                failures.append("boundary %s changed protected fixture bytes" % kind)
            if kind == "legacy inside":
                if code != 0 or "restored 1 file(s)" not in out or os.path.exists(journal_path):
                    failures.append("valid legacy recovery failed: " + out)
            elif kind == "source discovery symlink":
                if code != 2 or "unsafe source path" not in out or os.path.exists(journal_path):
                    failures.append("unsafe source discovery was not stopped: " + out)
            else:
                if code != 2 or "journal retained" not in out or not os.path.exists(journal_path):
                    failures.append("unsafe journal was not retained: " + out)
                else:
                    with io.open(journal_path, "rb") as fh:
                        if fh.read() != before_journal:
                            failures.append("unsafe journal was rewritten")

    # ---- 8. exact operator and numeric token boundaries ------------------
    cases = (
        ("compare string", "def probe(value):\n    return '<' < value\n",
         "assert probe('<') is False"),
        ("boolean string", "def probe(flag):\n    return 'and' and flag\n",
         "assert probe(False) is False"),
        ("underscore literal", "def probe():\n    return 1_000\n",
         "assert probe() == 1000"),
        ("hex literal", "def probe():\n    return 0x10\n",
         "assert probe() == 16"),
        ("binary literal", "def probe():\n    return 0b1010\n",
         "assert probe() == 10"),
    )
    for label, source, assertion in cases:
        with tempfile.TemporaryDirectory() as fixture:
            build(fixture, "from lib import probe\ndef test_probe():\n    " +
                  assertion + "\n", lib_source=source)
            code, out = run_verify(fixture)
            print("=== exact token %s ===" % label)
            print(out)
            with io.open(os.path.join(fixture, "lib.py"), "rb") as fh:
                restored = fh.read()
            if (code != 0 or "1 mutation(s), 1 caught, 0 survived, 0 inconclusive" not in out
                    or restored != source.encode("utf-8")):
                failures.append("token mutation did not test the intended code: " + out)

    # ---- 9. an independent edit must never be silently overwritten ------
    with tempfile.TemporaryDirectory() as fixture:
        original = b"def probe():\r\n    return 1\r\n"
        edited = b"def probe():\r\n    return 42  # external fixture edit\r\n"
        build(fixture, """from pathlib import Path
import time
from lib import probe
def test_probe():
    if probe() == 3:
        root = Path(__file__).parents[1]
        (root / "ready").touch()
        until = time.monotonic() + 60
        while not (root / "edited").exists() and time.monotonic() < until:
            time.sleep(0.02)
        assert (root / "edited").exists()
    assert probe() == 1
""", lib_source=original.decode("ascii"))
        path = os.path.join(fixture, "lib.py")
        ready = os.path.join(fixture, "ready")
        ack = os.path.join(fixture, "edited")
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONPATH"] = ROOT + os.pathsep + fixture
        proc = subprocess.Popen([sys.executable, "-m", "vacuity", "verify",
                                 fixture, "--timeout", "90"], cwd=fixture,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=env)
        try:
            until = time.monotonic() + 120
            while (not os.path.exists(ready) and proc.poll() is None and
                   time.monotonic() < until):
                time.sleep(0.02)
            if not os.path.exists(ready):
                failures.append("external-edit fixture mutant did not start")
            else:
                with io.open(path, "rb") as fh:
                    if fh.read() != original.replace(b"return 1", b"return 3"):
                        failures.append("external-edit fixture did not see actual mutant")
                # This parent process, independent of vacuity/pytest, edits
                # only its own synthetic source while the mutant is running.
                with io.open(path, "wb") as fh:
                    fh.write(edited)
                with io.open(ack, "wb"):
                    pass
            stdout, stderr = proc.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
            failures.append("external-edit fixture timed out")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        out = stdout.decode("utf-8", "replace") + stderr.decode("utf-8", "replace")
        print("=== independent source edit ===")
        print(out)
        journal_path = os.path.join(fixture, ".vacuity-journal.json")
        with io.open(path, "rb") as fh:
            current = fh.read()
        if (proc.returncode != 2 or current != edited or "% caught" in out or
                "source changed outside" not in out or not os.path.exists(journal_path)):
            failures.append("independent edit was not preserved: " + out)
        else:
            with io.open(journal_path, "rb") as fh:
                before_journal = fh.read()
            # A new invocation must also refuse to overwrite the conflict.
            code, out = run_verify(fixture)
            print("=== recovery refuses independent edit ===")
            print(out)
            with io.open(path, "rb") as fh:
                current = fh.read()
            with io.open(journal_path, "rb") as fh:
                after_journal = fh.read()
            if (code != 2 or current != edited or before_journal != after_journal or
                    "journal retained" not in out):
                failures.append("recovery overwrote an independent edit: " + out)

    # A genuine crash leaves exactly the expected mutant; recovery is still
    # automatic for that known byte fingerprint.
    with tempfile.TemporaryDirectory() as fixture:
        original = b"def probe():\r\n    return 1\r\n"
        mutant = original.replace(b"return 1", b"return 3")
        build(fixture, "from lib import probe\ndef test_probe():\n"
                       "    assert probe() == 1\n", lib_source=mutant.decode("ascii"))
        path = os.path.join(fixture, "lib.py")
        journal_path = os.path.join(fixture, ".vacuity-journal.json")
        with io.open(journal_path, "w", encoding="utf-8") as fh:
            json.dump({path: {"bytes_b64": base64.b64encode(original).decode("ascii"),
                              "sha256": hashlib.sha256(original).hexdigest(),
                              "expected_sha256": hashlib.sha256(mutant).hexdigest()}}, fh)
        code, out = run_verify(fixture)
        print("=== exact guarded recovery ===")
        print(out)
        with io.open(path, "rb") as fh:
            current = fh.read()
        if (code != 0 or current != original or "restored 1 file(s)" not in out or
                os.path.exists(journal_path)):
            failures.append("known mutant recovery failed: " + out)

    # ---- 10. two cooperating CLI processes cannot share active recovery --
    with tempfile.TemporaryDirectory() as fixture:
        original = b"def probe():\r\n    return 1\r\n"
        mutant = original.replace(b"return 1", b"return 3")
        build(fixture, """from pathlib import Path
import time
from lib import probe
def test_probe():
    if probe() == 3:
        root = Path(__file__).parents[1]
        (root / "ready").touch()
        until = time.monotonic() + 60
        while not (root / "resume").exists() and time.monotonic() < until:
            time.sleep(0.02)
        assert (root / "resume").exists()
    assert probe() == 1
""", lib_source=original.decode("ascii"))
        path = os.path.join(fixture, "lib.py")
        journal_path = os.path.join(fixture, ".vacuity-journal.json")
        lock_path = os.path.join(fixture, ".vacuity.lock")
        ready = os.path.join(fixture, "ready")
        resume = os.path.join(fixture, "resume")
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONPATH"] = ROOT + os.pathsep + fixture
        cmd = [sys.executable, "-m", "vacuity", "verify", fixture, "--timeout", "90"]
        first = subprocess.Popen(cmd, cwd=fixture, env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
        lock_identity = None
        try:
            until = time.monotonic() + 120
            while (not os.path.exists(ready) and first.poll() is None and
                   time.monotonic() < until):
                time.sleep(0.02)
            if not os.path.exists(ready):
                failures.append("concurrent fixture mutant did not start")
            else:
                with io.open(path, "rb") as fh:
                    if fh.read() != mutant:
                        failures.append("concurrent fixture did not see actual mutant")
                with io.open(journal_path, "rb") as fh:
                    before_journal = fh.read()
                lock_identity = os.stat(lock_path)
                for extra in (["--dry-run"], []):
                    second = subprocess.run(cmd + extra, cwd=fixture, env=env,
                                            capture_output=True, timeout=30)
                    second_out = (second.stdout + second.stderr).decode("utf-8", "replace")
                    print("=== concurrent verifier %s ===" % ("dry-run" if extra else "normal"))
                    print(second_out)
                    with io.open(path, "rb") as fh:
                        current = fh.read()
                    if os.path.exists(journal_path):
                        with io.open(journal_path, "rb") as fh:
                            current_journal = fh.read()
                    else:
                        current_journal = None
                    if (second.returncode != 2 or current != mutant or
                            current_journal != before_journal or
                            "no recovery or mutations applied" not in second_out):
                        failures.append("second verifier touched active source/journal: " + second_out)
                with io.open(resume, "wb"):
                    pass
            stdout, stderr = first.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            first.kill()
            stdout, stderr = first.communicate()
            failures.append("concurrent fixture timed out")
        finally:
            if first.poll() is None:
                first.kill()
                first.wait()
        first_out = (stdout + stderr).decode("utf-8", "replace")
        print("=== first verifier finishes ===")
        print(first_out)
        with io.open(path, "rb") as fh:
            current = fh.read()
        if (first.returncode != 0 or current != original or os.path.exists(journal_path) or
                "1 mutation(s), 1 caught" not in first_out):
            failures.append("first verifier did not finish normally: " + first_out)
        else:
            third = subprocess.run(cmd + ["--dry-run"], cwd=fixture, env=env,
                                   capture_output=True, timeout=30)
            third_out = (third.stdout + third.stderr).decode("utf-8", "replace")
            print("=== lock reused after first verifier ===")
            print(third_out)
            if (third.returncode != 0 or lock_identity is None or not os.path.exists(lock_path) or
                    not os.path.samestat(lock_identity, os.stat(lock_path))):
                failures.append("project lock was not reusable: " + third_out)

    # A terminated process holding only the lock must leave a reusable file,
    # not a permanent stale lock that blocks a later legitimate recovery.
    with tempfile.TemporaryDirectory() as fixture:
        build(fixture, GOOD_TESTS)
        ready = os.path.join(fixture, "holder-ready")
        lock_path = os.path.join(fixture, ".vacuity.lock")
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONPATH"] = ROOT + os.pathsep + fixture
        script = ("import sys,time; from pathlib import Path; "
                  "from vacuity.runner import Journal,ProjectLock; "
                  "lock=ProjectLock(Journal(sys.argv[1])); lock.__enter__(); "
                  "Path(sys.argv[2]).touch(); time.sleep(120)")
        holder = subprocess.Popen([sys.executable, "-c", script, fixture, ready],
                                  cwd=fixture, env=env)
        try:
            until = time.monotonic() + 30
            while (not os.path.exists(ready) and holder.poll() is None and
                   time.monotonic() < until):
                time.sleep(0.02)
            if not os.path.exists(ready):
                failures.append("standalone lock holder did not acquire lock")
            else:
                identity = os.stat(lock_path)
                cmd = [sys.executable, "-m", "vacuity", "verify", fixture, "--dry-run"]
                blocked = subprocess.run(cmd, cwd=fixture, env=env, capture_output=True, timeout=30)
                print("=== lock held by independent process ===")
                print((blocked.stdout + blocked.stderr).decode("utf-8", "replace"))
                if blocked.returncode != 2:
                    failures.append("independent holder did not block CLI")
        finally:
            if holder.poll() is None:
                holder.terminate()
                holder.wait(timeout=30)
        if os.path.exists(ready):
            released = subprocess.run(cmd, cwd=fixture, env=env, capture_output=True, timeout=30)
            print("=== lock reused after holder termination ===")
            print((released.stdout + released.stderr).decode("utf-8", "replace"))
            if (released.returncode != 0 or not os.path.exists(lock_path) or
                    not os.path.samestat(identity, os.stat(lock_path))):
                failures.append("OS did not release stable lock after holder termination")

    # ---- 11. the direct pytest child must stop before its interrupted CLI --
    if os.name == "posix":
        with tempfile.TemporaryDirectory() as fixture:
            original = b"def probe():\r\n    return 1\r\n"
            build(fixture, """from pathlib import Path
import os,time
from lib import probe
def test_probe():
    if probe() == 3:
        root = Path(__file__).parents[1]
        tmp = root / "ready.tmp"
        tmp.write_text(str(os.getpid()))
        tmp.replace(root / "ready")
        until = time.monotonic() + 60
        while not (root / "release").exists() and time.monotonic() < until:
            time.sleep(0.02)
        if (root / "release").exists():
            (root / "late").write_text("fixture child continued")
    assert probe() == 1
""", lib_source=original.decode("ascii"))
            root = fixture
            path = os.path.join(root, "lib.py")
            ready = os.path.join(root, "ready")
            late = os.path.join(root, "late")
            journal_path = os.path.join(root, ".vacuity-journal.json")
            lock_path = os.path.join(root, ".vacuity.lock")
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONPATH"] = ROOT + os.pathsep + fixture
            # Keep this fixture on one direct pytest process even if the
            # developer has xdist or custom pytest options in their shell.
            env["PYTEST_ADDOPTS"] = ""
            env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
            cmd = [sys.executable, "-m", "vacuity", "verify", fixture, "--timeout", "90"]
            parent = subprocess.Popen(cmd, cwd=root, env=env, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE)
            child_pid = None
            try:
                until = time.monotonic() + 120
                while (not os.path.exists(ready) and parent.poll() is None and
                       time.monotonic() < until):
                    time.sleep(0.02)
                if not os.path.exists(ready):
                    failures.append("interrupt fixture mutant did not start")
                else:
                    with io.open(ready, "r", encoding="utf-8") as fh:
                        child_pid = int(fh.read())
                    with io.open(path, "rb") as fh:
                        if fh.read() != original.replace(b"return 1", b"return 3"):
                            failures.append("interrupt fixture did not see actual mutant")
                # Signal only the CLI process launched by this fixture, never
                # a process group or someone else's process.
                if parent.poll() is None:
                    parent.send_signal(signal.SIGINT)
                stdout, stderr = parent.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                parent.kill()
                stdout, stderr = parent.communicate()
                failures.append("interrupted fixture did not terminate promptly")
            finally:
                if parent.poll() is None:
                    parent.kill()
                    parent.wait()
            out = (stdout + stderr).decode("utf-8", "replace")
            print("=== interrupted verifier reaps direct child ===")
            print(out)
            child_alive = False
            if child_pid is not None:
                try:
                    # Signal zero observes only our recorded fixture PID.
                    os.kill(child_pid, 0)
                    child_alive = True
                except ProcessLookupError:
                    pass
            if child_alive:
                failures.append("pytest child still existed when its verifier exited")
            with io.open(path, "rb") as fh:
                current = fh.read()
            if (parent.returncode == 0 or child_pid is None or current != original or
                    not os.path.exists(journal_path) or "% caught" in out):
                failures.append("interrupt did not preserve source/journal correctly")
            # Let an old/leaked fixture child exit naturally if there is a
            # regression. A correctly terminated child cannot write this marker.
            with io.open(os.path.join(root, "release"), "wb"):
                pass
            until = time.monotonic() + 2
            while not os.path.exists(late) and time.monotonic() < until:
                time.sleep(0.02)
            if os.path.exists(late):
                failures.append("pytest child performed work after verifier exit")
                time.sleep(1)
            if os.path.exists(lock_path):
                identity = os.stat(lock_path)
                again = subprocess.run(cmd + ["--dry-run"], cwd=root, env=env,
                                       capture_output=True, timeout=30)
                print("=== recovery and lock after interrupt ===")
                print((again.stdout + again.stderr).decode("utf-8", "replace"))
                if (again.returncode != 0 or os.path.exists(journal_path) or
                        not os.path.samestat(identity, os.stat(lock_path))):
                    failures.append("lock/recovery failed after interrupted run")
            else:
                failures.append("interrupt did not leave the persistent lock file")
    else:
        print("SKIP real POSIX SIGINT fixture: this platform uses mock cleanup tests")

    # Verify the actual CLI help lists only implemented mutation families.
    env = dict(os.environ, PYTHONPATH=ROOT, PYTHONIOENCODING="utf-8")
    explained = subprocess.run([sys.executable, "-m", "vacuity", "explain",
                                "--show-mutations"], env=env, capture_output=True,
                               timeout=30)
    out = (explained.stdout + explained.stderr).decode("utf-8", "replace")
    print("=== supported mutation families ===")
    print(out[out.find("Supported mutation operators"):])
    if (explained.returncode != 0 or not all(x in out for x in
            ("constant   change a numeric literal", "compare    flip a comparison operator",
             "boolean    swap a boolean operator")) or
            "drop a return value" in out or "invert a branch test" in out):
        failures.append("operator documentation differs from implemented families")

    # ---- 12. common package and selected-target import workflows --------
    probe_source = "def probe():\n    return 1\n"
    direct = "from lib import probe\ndef test_probe():\n    assert probe() == 1\n"
    package_test = "from pkg import probe\ndef test_probe():\n    assert probe() == 1\n"
    scope_cases = (
        ("custom directory", {"lib.py": probe_source, "specs/test_probe.py": direct},
         "specs"),
        ("package re-export", {"pkg/__init__.py": "from .core import probe\n",
                               "pkg/core.py": probe_source,
                               "tests/test_probe.py": package_test}, "tests"),
        ("src package re-export", {"src/pkg/__init__.py": "from .core import probe\n",
                                   "src/pkg/core.py": probe_source,
                                   "tests/test_probe.py": package_test}, "tests"),
        ("narrow nodeid", {"a.py": "def probe_a():\n    return 1\n",
                           "b.py": "def probe_b():\n    return 1\n",
                           "tests/test_a.py": "# from b import probe_b\n"
                                              "from a import probe_a\n"
                                              "def test_a():\n    assert probe_a() == 1\n",
                           "tests/test_b.py": "from b import probe_b\n"
                                              "def test_b():\n    assert probe_b() == 1\n"},
         "tests/test_a.py::test_a"),
        ("literal dynamic alias", {"lib.py": probe_source,
                                   "tests/test_probe.py":
                                   "from importlib import import_module as load\n"
                                   "def test_probe():\n    assert load('lib').probe() == 1\n"},
         "tests"),
        ("unknown dynamic fallback", {"lib.py": probe_source,
                                      "tests/test_probe.py":
                                      "import importlib\nmodule = 'lib'\n"
                                      "def test_probe():\n"
                                      "    assert importlib.import_module(module).probe() == 1\n"},
         "tests"),
        ("explicit unconventional test file", {"lib.py": probe_source, "check.py": direct},
         "check.py::test_probe"),
        ("test oracle helper", {"lib.py": probe_source,
                                "tests/helpers.py": "from lib import probe\n"
                                                    "def expected():\n    return 1\n",
                                "tests/test_probe.py": "from helpers import probe, expected\n"
                                                       "def test_probe():\n"
                                                       "    assert probe() == expected()\n"},
         "tests"),
        ("ancestor conftest", {"lib.py": probe_source,
                               "conftest.py": "import pytest\nfrom lib import probe\n"
                                              "@pytest.fixture\ndef value():\n    return probe()\n",
                               "specs/test_fixture.py":
                               "def test_fixture(value):\n    assert value == 1\n"},
         "specs"),
    )
    for label, files, target in scope_cases:
        with tempfile.TemporaryDirectory() as fixture:
            for name, source in files.items():
                path = os.path.join(fixture, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with io.open(path, "wb") as fh:
                    fh.write(source.encode("utf-8"))
            env = {"PYTHONPATH": ROOT + os.pathsep + fixture + os.pathsep +
                                 os.path.join(fixture, "src"),
                   "PYTEST_ADDOPTS": "", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
            code, out = run_verify(fixture, target=target, env_overrides=env)
            print("=== selected import scope %s ===" % label)
            print(out)
            if code != 0 or "1 mutation(s), 1 caught, 0 survived, 0 inconclusive" not in out:
                failures.append("selected import scope missed tested code: " + out)
            if label == "unknown dynamic fallback" and "static import scope is undecidable" not in out:
                failures.append("unknown import scope was silently pruned")
            if label == "test oracle helper":
                code, out = run_verify(fixture, target=target, env_overrides=env,
                                       extra_args=["--all-py"])
                print("=== all-py still keeps test oracle fixed ===")
                print(out)
                if code != 0 or "1 mutation(s), 1 caught, 0 survived" not in out:
                    failures.append("all-py mutated test oracle: " + out)
            if label == "narrow nodeid":
                code, out = run_verify(fixture, target=target, env_overrides=env,
                                       extra_args=["--all-py"])
                print("=== explicit all-py overrides selected scope ===")
                print(out)
                if code != 1 or "2 mutation(s), 1 caught, 1 survived" not in out:
                    failures.append("all-py override no longer includes unrelated source: " + out)
            for name, source in files.items():
                with io.open(os.path.join(fixture, name), "rb") as fh:
                    if fh.read() != source.encode("utf-8"):
                        failures.append("selected scope fixture source changed: " + name)
            if os.path.exists(os.path.join(fixture, ".vacuity-journal.json")):
                failures.append("selected scope fixture retained a journal")

    # ---- 13. dry run must not modify anything ----------------------------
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
          "isolates stale bytecode caches, and dry-runs without executing tests")
    return 0


if __name__ == "__main__":
    sys.exit(main())
