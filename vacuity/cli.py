"""Command line: vacuity scan, vacuity verify, vacuity explain."""

from __future__ import annotations

import argparse
import io
import os
import sys
from typing import List, Optional

from . import astscan, report, runner
from .astscan import Severity


def _force_utf8_stdio() -> None:
    """Windows consoles default to cp1252/cp936; do not crash on output."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (TypeError, ValueError, OSError):
                pass


def _emit(text: str) -> None:
    stream = sys.stdout
    try:
        stream.write(text + "\n")
    except UnicodeEncodeError:
        enc = getattr(stream, "encoding", None) or "utf-8"
        stream.write(text.encode(enc, "replace").decode(enc, "replace") + "\n")


# --------------------------------------------------------------------------
# scan
# --------------------------------------------------------------------------

def cmd_scan(args) -> int:
    root = args.path
    if os.path.isfile(root):
        findings = astscan.scan_file(root)
    else:
        findings = astscan.scan_tree(root, include_all_py=args.all_py)

    if args.min_severity:
        floor = getattr(Severity, args.min_severity.upper(), Severity.INFO)
        findings = [f for f in findings if f.severity >= floor]

    allowed = set(args.allow or ())
    if allowed:
        findings = [f for f in findings if f.kind not in allowed]

    findings.sort(key=lambda f: (f.path, f.line, -int(f.severity)))

    if args.json:
        _emit(report.format_json(findings))
    elif args.github:
        text = report.format_github(findings)
        if text:
            _emit(text)
    else:
        _emit(report.format_text(findings, sys.stdout))

    worst = report.worst(findings)
    if worst is None:
        return 0
    if worst >= Severity.ERROR and not args.no_fail:
        return 1
    return 0


# --------------------------------------------------------------------------
# verify
# --------------------------------------------------------------------------

def cmd_verify(args) -> int:
    root = os.path.abspath(args.path)
    journal = runner.Journal(root)
    try:
        with runner.ProjectLock(journal):
            return _cmd_verify_locked(args, root, journal)
    except runner.ProjectLockError as exc:
        _emit("project lock unavailable; no recovery or mutations applied: " + str(exc))
        return 2


def _cmd_verify_locked(args, root, journal) -> int:
    try:
        restored = journal.restore_pending()
    except (OSError, ValueError) as exc:
        _emit("could not recover source from journal; journal retained: " + str(exc))
        return 2
    if restored:
        _emit("restored %d file(s) left modified by a previous run:" % len(restored))
        for p in restored:
            _emit("  " + p)
        _emit("")

    if not runner.pytest_available():
        _emit("vacuity verify needs pytest, which is not importable here.")
        _emit("  install it:  pip install pytest")
        _emit("  or use:      vacuity scan   (no dependencies, no execution)")
        return 2

    target = args.target or "tests"
    explicit_target = runner.target_path(root, target)
    # Discover both source candidates and local Python files that may form
    # import chains from the selected test target.
    sources = []
    python_paths = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in astscan.DEFAULT_EXCLUDE]
        for name in sorted(filenames):
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            python_paths.append(path)
            relative = os.path.relpath(path, root).split(os.sep, 1)
            test_support = (len(relative) == 2 and
                            os.path.normcase(relative[0]) in ("tests", "test", "specs"))
            # Helpers/fixtures under a conventional top-level test tree are
            # part of the oracle, not production mutants. Keep them in the
            # import graph so their production dependencies are still found.
            if (test_support or astscan._looks_like_test_file(name) or
                    os.path.normcase(path) == os.path.normcase(explicit_target)):
                continue
            try:
                journal.validate_source_path(path)
            except (OSError, ValueError) as exc:
                _emit("unsafe source path; no mutations applied: " + str(exc))
                return 2
            sources.append(path)

    if not sources:
        _emit("no non-test python files under " + root)
        return 2

    # Follow the selected test path's local import graph, not every test in
    # the repository. Static analysis is an approximation; if the graph is
    # undecidable we retain candidates instead of claiming they are unreachable.
    if not args.all_py:
        scope = runner.reachable_test_sources(
            root, target, python_paths, journal.validate_source_path)
        if scope is None:
            _emit("static import scope is undecidable; keeping all candidate source files")
            _emit("")
        else:
            skipped_unimported = [p for p in sources if p not in scope]
            sources = [p for p in sources if p in scope]
            if skipped_unimported:
                _emit("skipping %d file(s) without a static import path from the selected test target:"
                      % len(skipped_unimported))
                for path in skipped_unimported:
                    _emit("  " + os.path.relpath(path, root))
                _emit("  (pass --all-py to mutate them anyway)")
                _emit("")

    if not sources:
        _emit("no test-reachable source files to mutate")
        return 2

    if not args.dry_run:
        # A mutant failing proves nothing if the unmodified suite already
        # fails, cannot collect tests, or times out. Run exactly the same test
        # target as each mutant before journalling or rewriting any source.
        baseline = runner.run_test_target(target, cwd=root,
                                          timeout=args.timeout)
        if not baseline.passed:
            _emit("baseline tests did not pass (exit %d); no mutations applied."
                  % baseline.returncode)
            if baseline.output.strip():
                _emit(baseline.output.rstrip())
            _emit("Fix the baseline test target before running verify.")
            return 2

    total = 0
    caught_total = 0
    survived_total = 0
    inconclusive_total = 0
    results = []

    _emit("verifying %d source file(s) under %s" % (len(sources), root))
    _emit("")

    skipped_source = 0
    for path in sources:
        rel = os.path.relpath(path, root)
        try:
            journal.validate_source_path(path)
            original_bytes, original, encoding = runner.read_source(path)
        except (OSError, SyntaxError, LookupError, ValueError) as exc:
            _emit("  SKIPPED %s: cannot safely read source: %s" % (rel, exc))
            skipped_source += 1
            continue
        muts = runner.mutations_for_source(original)
        if not muts:
            continue
        if args.max_per_file:
            muts = muts[:args.max_per_file]

        survived = []
        attempted_file = 0
        for mut in muts:
            mutated = runner.apply_mutation(original, mut)
            if mutated == original:
                continue
            if args.dry_run:
                _emit("  would mutate %s:%d  %s -> %s"
                      % (rel, mut.lineno, mut.before, mut.after))
                total += 1
                continue

            # Record the exact intended mutant before writing. Recheck the
            # original after journalling as a concurrent editor may have
            # changed it while the record was being saved.
            mutant_bytes = mutated.encode(encoding)
            if mutant_bytes == original_bytes:
                continue
            journal.record(path, original_bytes, expected=mutant_bytes)
            try:
                journal.require_current(path, original_bytes)
                with io.open(path, "wb") as fh:
                    fh.write(mutant_bytes)
                res = runner.run_test_target(target, cwd=root,
                                             timeout=args.timeout)
            finally:
                journal.restore_after_mutation(path, original_bytes, mutant_bytes)

            total += 1
            attempted_file += 1
            outcome = res.outcome
            journal.add_result(path, mut,
                               None if outcome == "inconclusive" else outcome == "caught",
                               returncode=res.returncode)
            if outcome == "survived":
                survived_total += 1
                survived.append(mut)
                results.append({"file": rel, "mutation": mut.as_dict()})
                _emit("  SURVIVED  %s:%d  %s -> %s  (%s)"
                      % (rel, mut.lineno, mut.before, mut.after, mut.kind))
            elif outcome == "caught":
                caught_total += 1
                if args.verbose:
                    _emit("  caught    %s:%d  %s -> %s"
                          % (rel, mut.lineno, mut.before, mut.after))
            else:
                inconclusive_total += 1
                _emit("  INCONCLUSIVE  %s:%d  %s -> %s  (%s; test command exit %d)"
                      % (rel, mut.lineno, mut.before, mut.after,
                         mut.kind, res.returncode))
                if args.verbose and res.output.strip():
                    _emit(res.output.rstrip())

        if survived and not args.dry_run:
            _emit("")
            _emit("  %s: %d/%d mutations survived -- your tests did not notice"
                  % (rel, len(survived), attempted_file))
            _emit("")

    journal.clear()

    if args.dry_run:
        _emit("")
        _emit("%d mutation(s) would be applied. No source mutation was applied." % total)
        return 2 if skipped_source else 0

    _emit("")
    if total == 0:
        _emit("no mutations could be generated; nothing was verified")
        return 2
    summary = "%d mutation(s), %d caught, %d survived, %d inconclusive" % (
        total, caught_total, survived_total, inconclusive_total)
    if not inconclusive_total and not skipped_source:
        summary += ", %.1f%% caught" % (100.0 * caught_total / total)
    _emit(summary)
    if survived_total:
        _emit("")
        _emit("A surviving mutation means the code changed and every test still passed.")
        _emit("Those are the lines your suite does not actually check.")
    if skipped_source:
        _emit("Verification incomplete: %d source file(s) could not be read safely. "
              "No percentage reported." % skipped_source)
        return 2
    if inconclusive_total:
        _emit("")
        _emit("Verification incomplete: an inconclusive run does not prove "
              "that a mutation was caught. No percentage reported.")
        _emit("Check test command exit codes and use --verbose for test output.")
        return 2
    if survived_total:
        return 1
    _emit("every mutation was caught -- the tests do constrain the code")
    return 0


# --------------------------------------------------------------------------
# explain
# --------------------------------------------------------------------------

_EXPLAIN = """\
vacuity: tests that pass no matter what the code does.

WHY THIS EXISTS

A green test suite is evidence of nothing unless the tests can go red. In practice
four things make a test unable to fail, and all four look identical in a CI badge:

  TAUTOLOGY    assert f(x) == f(x)
               Both sides are the same expression. Passes for every f.

  TAUTOLOGY    a = f(x); assert a == f(x)
               Also the same expression. The variable is not an independent value.

  NO_ASSERTION the test calls the code and checks nothing
               Common in generated tests: the call is made, nothing is compared.

  UNREACHABLE  the assertion sits after a return, or inside `if False:`
               It exists, so coverage may count it, and it never executes.

  SWALLOWED    try: ... except Exception: pass
               The handler discards exactly the signal the test exists to catch.

  SUPPRESSED   @skip, @xfail, or a runtime skip
               A test that does not run cannot fail.

WHAT IT DOES NOT CLAIM

The static scan finds shapes. It cannot know that `assert result == 42` is wrong
when the right answer is 43. That requires changing the code and watching the test,
which is what `vacuity verify` does:

    vacuity scan .            fast, static, no dependencies, no execution
    vacuity verify .          mutation testing: change the code, run the tests
    vacuity verify . --dry-run   show what would be mutated, touch nothing

The static scan is the one you can run on every save. The verify pass is the
ground truth, and it is slower because it runs your suite once per mutation.

KI COMMIT

`--no-fail` reports findings without a non-zero exit.
`--allow NO_ASSERTION` silences a detector you have decided is fine.
`--min-severity warning` hides the info-level findings.

A NOTE ON NO_ASSERTION

A test that only calls a function can still be useful: it proves the code does not
raise. That is why NO_ASSERTION is INFO and not an error. If a test is a smoke
test, the honest fix is a comment saying so, or `--allow NO_ASSERTION`.
"""


def cmd_explain(args) -> int:
    _emit(_EXPLAIN)
    if args.show_mutations:
        _emit(runner._MUTATIONS_DESC)
    return 0


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vacuity",
        description="Find tests that cannot fail.")
    sub = p.add_subparsers(dest="command")

    s = sub.add_parser("scan", help="static scan, no execution")
    s.add_argument("path", nargs="?", default=".")
    s.add_argument("--json", action="store_true")
    s.add_argument("--github", action="store_true",
                   help="GitHub Actions annotations")
    s.add_argument("--all-py", action="store_true",
                   help="scan every .py, not only test_*.py")
    s.add_argument("--min-severity", choices=["info", "warning", "error"])
    s.add_argument("--allow", action="append", metavar="KIND",
                   help="ignore a detector, repeatable")
    s.add_argument("--no-fail", action="store_true",
                   help="always exit 0")
    s.set_defaults(func=cmd_scan)

    v = sub.add_parser("verify",
                       help="mutation testing: prove the tests can fail")
    v.add_argument("path", nargs="?", default=".")
    v.add_argument("--target", default=None,
                   help="pytest target, default 'tests'")
    v.add_argument("--timeout", type=float, default=120.0,
                   help="seconds per test run")
    v.add_argument("--max-per-file", type=int, default=0,
                   help="cap mutations per file (0 = no cap)")
    v.add_argument("--dry-run", action="store_true")
    v.add_argument("--verbose", "-v", action="store_true")
    v.add_argument("--all-py", action="store_true",
                   help="mutate every candidate source .py, not only statically reachable ones")
    v.set_defaults(func=cmd_verify)

    e = sub.add_parser("explain", help="what each finding means")
    e.add_argument("--show-mutations", action="store_true")
    e.set_defaults(func=cmd_explain)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    _force_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    try:
        return args.func(args)
    except (OSError, ValueError) as exc:
        if args.func is not cmd_verify:
            raise
        _emit("verification stopped: %s; any recovery journal was retained" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
