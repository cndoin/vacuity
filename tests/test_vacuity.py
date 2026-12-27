"""Tests for vacuity.

The point of this file is not coverage. It is that every detector is shown to fire
where it should AND to stay quiet where it should not, so a detector that silently
degrades into a no-op is caught.
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from fixtures import sources  # noqa: E402
from vacuity import astscan, report, runner  # noqa: E402
from vacuity.astscan import Severity  # noqa: E402


def kinds(found):
    return sorted(f.kind for f in found)


def scan(src):
    return astscan.scan_source(src, "<test>")


class TestTautologyDetector(unittest.TestCase):
    """The detector that matters most: assertions comparing an expression to itself."""

    def test_same_call_both_sides(self):
        found = scan(sources.TAUTOLOGY_SAME_CALL)
        self.assertIn("TAUTOLOGY", kinds(found))

    def test_via_variable_bound_to_same_call(self):
        # `a = f(x); assert a == f(x)` is the same defect wearing a variable
        found = scan(sources.TAUTOLOGY_VIA_VARIABLE)
        self.assertIn("TAUTOLOGY", kinds(found))

    def test_different_call_arguments_both_sides(self):
        found = scan(sources.TAUTOLOGY_DIFFERENT_SIDES)
        self.assertIn("TAUTOLOGY", kinds(found))

    def test_severity_is_error(self):
        found = scan(sources.TAUTOLOGY_SAME_CALL)
        taut = [f for f in found if f.kind == "TAUTOLOGY"]
        self.assertTrue(taut)
        self.assertEqual(taut[0].severity, Severity.ERROR)

    def test_does_not_fire_on_literal(self):
        found = scan(sources.GOOD_COMPARES_LITERAL)
        self.assertNotIn("TAUTOLOGY", kinds(found))

    def test_does_not_fire_on_genuine_roundtrip(self):
        # decode(encode(7)) == 7: different expressions, must not be flagged
        found = scan(sources.GOOD_COMPARES_DIFFERENT_CALLS)
        self.assertNotIn("TAUTOLOGY", kinds(found))

    def test_does_not_fire_on_two_distinct_variables(self):
        found = scan(sources.GOOD_TWO_VARIABLES_DISTINCT)
        self.assertNotIn("TAUTOLOGY", kinds(found))


class TestNoAssertionDetector(unittest.TestCase):

    def test_flags_test_with_no_assertion(self):
        self.assertIn("NO_ASSERTION", kinds(scan(sources.NO_ASSERTION)))

    def test_is_only_info_severity(self):
        # a smoke test legitimately has no assertion, so this must not be an error
        found = [f for f in scan(sources.NO_ASSERTION)
                 if f.kind == "NO_ASSERTION"]
        self.assertEqual(found[0].severity, Severity.INFO)

    def test_unittest_assertion_method_counts(self):
        found = scan(sources.GOOD_ASSERTS_VIA_UNITTEST)
        self.assertNotIn("NO_ASSERTION", kinds(found))

    def test_pytest_raises_counts(self):
        found = scan(sources.GOOD_RAISES_IS_AN_ASSERTION)
        self.assertNotIn("NO_ASSERTION", kinds(found))

    def test_does_not_flag_non_test_function(self):
        found = scan(sources.GOOD_NOT_A_TEST_FUNCTION)
        self.assertNotIn("NO_ASSERTION", kinds(found))


class TestUnreachableDetector(unittest.TestCase):

    def test_assertion_after_return(self):
        self.assertIn("UNREACHABLE", kinds(scan(sources.UNREACHABLE_AFTER_RETURN)))

    def test_assertion_after_raise(self):
        self.assertIn("UNREACHABLE", kinds(scan(sources.UNREACHABLE_AFTER_RAISE)))

    def test_unreachable_is_an_error(self):
        found = [f for f in scan(sources.UNREACHABLE_AFTER_RETURN)
                 if f.kind == "UNREACHABLE"]
        self.assertEqual(found[0].severity, Severity.ERROR)

    def test_conditional_assertion_is_reachable(self):
        # an assertion inside `if value > 5:` can run; must not be flagged
        found = scan(sources.GOOD_ASSERTION_AFTER_CONDITIONAL)
        self.assertNotIn("UNREACHABLE", kinds(found))


class TestSuppressionDetector(unittest.TestCase):

    def test_skip_decorator(self):
        self.assertIn("SUPPRESSED", kinds(scan(sources.SUPPRESSED_SKIP)))

    def test_xfail_decorator(self):
        self.assertIn("SUPPRESSED", kinds(scan(sources.SUPPRESSED_XFAIL)))

    def test_runtime_skip(self):
        self.assertIn("SUPPRESSED", kinds(scan(sources.SUPPRESSED_RUNTIME_SKIP)))


class TestSwallowedExceptionDetector(unittest.TestCase):

    def test_bare_except_pass(self):
        self.assertIn("SWALLOWED", kinds(scan(sources.SWALLOWED_BARE_EXCEPT)))

    def test_typed_except_pass(self):
        self.assertIn("SWALLOWED", kinds(scan(sources.SWALLOWED_IMPORT_ERROR)))

    def test_swallowed_is_an_error(self):
        found = [f for f in scan(sources.SWALLOWED_BARE_EXCEPT)
                 if f.kind == "SWALLOWED"]
        self.assertEqual(found[0].severity, Severity.ERROR)

    def test_handler_that_reraises_is_fine(self):
        found = scan(sources.GOOD_EXCEPT_HANDLER_RERAISES)
        self.assertNotIn("SWALLOWED", kinds(found))

    def test_handler_that_asserts_is_fine(self):
        found = scan(sources.GOOD_EXCEPT_HANDLER_ASSERTS)
        self.assertNotIn("SWALLOWED", kinds(found))

    def test_handler_that_assigns_is_fine(self):
        found = scan(sources.GOOD_EMPTY_EXCEPT_WITH_STATEMENT)
        self.assertNotIn("SWALLOWED", kinds(found))


class TestCleanSourcesStayClean(unittest.TestCase):
    """The most important class: no false positives on reasonable tests."""

    CLEAN = [
        ("GOOD_COMPARES_LITERAL", sources.GOOD_COMPARES_LITERAL),
        ("GOOD_COMPARES_DIFFERENT_CALLS", sources.GOOD_COMPARES_DIFFERENT_CALLS),
        ("GOOD_TWO_VARIABLES_DISTINCT", sources.GOOD_TWO_VARIABLES_DISTINCT),
        ("GOOD_ASSERTS_VIA_UNITTEST", sources.GOOD_ASSERTS_VIA_UNITTEST),
        ("GOOD_RAISES_IS_AN_ASSERTION", sources.GOOD_RAISES_IS_AN_ASSERTION),
        ("GOOD_ASSERTION_AFTER_CONDITIONAL",
         sources.GOOD_ASSERTION_AFTER_CONDITIONAL),
        ("GOOD_EXCEPT_HANDLER_RERAISES", sources.GOOD_EXCEPT_HANDLER_RERAISES),
        ("GOOD_EXCEPT_HANDLER_ASSERTS", sources.GOOD_EXCEPT_HANDLER_ASSERTS),
        ("GOOD_HELPER_DEFINES_ASSERTION", sources.GOOD_HELPER_DEFINES_ASSERTION),
        ("GOOD_EMPTY_EXCEPT_WITH_STATEMENT",
         sources.GOOD_EMPTY_EXCEPT_WITH_STATEMENT),
        ("GOOD_ASSERT_IN_NESTED_FUNCTION",
         sources.GOOD_ASSERT_IN_NESTED_FUNCTION),
        ("GOOD_CLASS_SETUP", sources.GOOD_CLASS_SETUP),
    ]

    def test_no_false_positives(self):
        for name, src in self.CLEAN:
            with self.subTest(fixture=name):
                found = scan(src)
                errors = [f for f in found if f.severity >= Severity.WARNING]
                self.assertEqual(
                    [], [f.kind for f in errors],
                    msg="%s: unexpected finding %r" % (name, kinds(found)))

    def test_at_least_the_tautology_fixtures_are_clean(self):
        # guards against a detector that fires on everything, which the loop
        # above would not distinguish from a detector that works
        for name in ("GOOD_COMPARES_LITERAL", "GOOD_COMPARES_DIFFERENT_CALLS"):
            src = dict(self.CLEAN)[name]
            self.assertEqual([], [f for f in scan(src)
                                  if f.kind == "TAUTOLOGY"])


class TestMultipleFindings(unittest.TestCase):

    def test_finds_several_in_one_function(self):
        found = scan(sources.MULTIPLE_PROBLEMS)
        ks = set(kinds(found))
        self.assertIn("TAUTOLOGY", ks)
        self.assertIn("SWALLOWED", ks)
        self.assertIn("SUPPRESSED", ks)

    def test_line_numbers_are_populated(self):
        found = scan(sources.MULTIPLE_PROBLEMS)
        for f in found:
            self.assertGreater(f.line, 0, msg="%r has no line number" % f)

    def test_function_name_is_attributed(self):
        found = scan(sources.MULTIPLE_PROBLEMS)
        self.assertTrue(any(f.function == "test_everything_wrong"
                            for f in found))


class TestMutationGeneration(unittest.TestCase):
    """The verify path depends on mutations being generated and applicable."""

    SOURCE = (
        "def area(w, h):\n"
        "    if w < 0:\n"
        "        return 0\n"
        "    return w * h + 1\n"
    )

    def test_generates_mutations(self):
        muts = runner.mutations_for_source(self.SOURCE)
        self.assertTrue(muts, "no mutations generated for a function with "
                              "a comparison and two constants")

    def test_finds_a_constant_mutation(self):
        muts = runner.mutations_for_source(self.SOURCE)
        self.assertTrue(any(m.kind == "constant" for m in muts))

    def test_finds_a_comparison_mutation(self):
        muts = runner.mutations_for_source(self.SOURCE)
        self.assertTrue(any(m.kind == "compare" for m in muts))

    def test_applying_a_mutation_changes_the_source(self):
        muts = runner.mutations_for_source(self.SOURCE)
        applied = [runner.apply_mutation(self.SOURCE, m) for m in muts]
        changed = [a for a in applied if a != self.SOURCE]
        self.assertGreater(len(changed), 0)

    def test_every_applied_mutation_still_parses(self):
        # a mutation that breaks the syntax would make every test fail, which
        # would look like the tests caught it
        import ast
        for m in runner.mutations_for_source(self.SOURCE):
            out = runner.apply_mutation(self.SOURCE, m)
            if out == self.SOURCE:
                continue
            try:
                ast.parse(out)
            except SyntaxError as exc:
                self.fail("mutation %r produced invalid syntax: %s" % (m, exc))

    def test_unparseable_source_yields_no_mutations(self):
        self.assertEqual([], runner.mutations_for_source("def broken(:\n"))

    def test_mutation_is_actually_applied_at_the_right_place(self):
        # mutations are only collected inside function bodies, so the fixture
        # has to be a function. Module-level assignments are deliberately
        # excluded -- see _Mutator's docstring for why.
        src = (
            "def f():\n"
            "    x = 5\n"
            "    y = 7\n"
            "    return x + y\n"
        )
        muts = runner.mutations_for_source(src)
        first = [m for m in muts if m.lineno == 2]
        self.assertTrue(first, "expected a mutation on line 2, got %r" % (muts,))
        out = runner.apply_mutation(src, first[0])
        self.assertNotEqual(out.splitlines()[1], "    x = 5")
        self.assertEqual(out.splitlines()[2], "    y = 7",
                         "mutated the wrong line")

    def test_unicode_byte_columns_and_line_separators(self):
        source = "def probe():\r\n    名 = 'x\u2028y'; return 1\r\n"
        mutations = runner.mutations_for_source(source)
        self.assertEqual(1, len(mutations))
        self.assertEqual(source.replace("return 1", "return 3"),
                         runner.apply_mutation(source, mutations[0]))

    def test_operator_mutations_do_not_change_operand_strings(self):
        cases = [
            ("def f(value):\n    return '<' < value\n",
             "def f(value):\n    return '<' <= value\n", "compare"),
            ("def f(flag):\n    return 'and' and flag\n",
             "def f(flag):\n    return 'and' or flag\n", "boolean"),
            ("def f(value):\n    return ('é<') < value\n",
             "def f(value):\n    return ('é<') <= value\n", "compare"),
        ]
        for source, expected, kind in cases:
            with self.subTest(source=source):
                muts = runner.mutations_for_source(source)
                self.assertEqual(1, len(muts))
                self.assertEqual(kind, muts[0].kind)
                self.assertEqual(expected, runner.apply_mutation(source, muts[0]))

    def test_numeric_literals_replace_complete_token(self):
        cases = [
            ("1_000", "1001"), ("0x10", "17"), ("0o10", "9"),
            ("0b1010", "11"), ("1e2", "101.0"), (".5", "1.5"),
            ("3.", "4.0"), ("-1", "-3"), ("-0x10", "-17"),
        ]
        for before, after in cases:
            with self.subTest(before=before):
                source = "def f():\n    return %s\n" % before
                muts = runner.mutations_for_source(source)
                self.assertEqual(1, len(muts))
                self.assertEqual(before.lstrip("-"), muts[0].before)
                self.assertEqual("def f():\n    return %s\n" % after,
                                 runner.apply_mutation(source, muts[0]))

    def test_numeric_token_does_not_fall_through_to_next_operand(self):
        source = "def f():\n    return 0x10 + 16\n"
        muts = runner.mutations_for_source(source)
        self.assertEqual(["0x10", "16"], [m.before for m in muts])
        self.assertEqual(["def f():\n    return 17 + 16\n",
                          "def f():\n    return 0x10 + 17\n"],
                         [runner.apply_mutation(source, m) for m in muts])

    def test_ordinary_chain_and_multiline_operator_ranges(self):
        cases = [
            ("def f(a,b):\n    return a in b\n",
             "def f(a,b):\n    return a not in b\n"),
            ("def f(a,b):\n    return a is b\n",
             "def f(a,b):\n    return a is not b\n"),
            ("def f(a,b):\n    return a not  in b\n",
             "def f(a,b):\n    return a in b\n"),
            ("def f(a,b):\n    return a is    not b\n",
             "def f(a,b):\n    return a is b\n"),
            ("def f(a,b,c):\n    return a != b < c\n",
             "def f(a,b,c):\n    return a == b < c\n"),
            ("def f(a,b,c):\n    return a < b < c\n",
             "def f(a,b,c):\n    return a <= b < c\n"),
            ("def f(a,b):\n    return (a\n            < b)\n",
             "def f(a,b):\n    return (a\n            <= b)\n"),
            ("def f(a,b):\n    return (a\n            and b)\n",
             "def f(a,b):\n    return (a\n            or b)\n"),
        ]
        for source, expected in cases:
            with self.subTest(source=source):
                muts = runner.mutations_for_source(source)
                self.assertEqual(1, len(muts))
                self.assertEqual(expected, runner.apply_mutation(source, muts[0]))

    def test_multiline_multiword_operator_is_skipped(self):
        source = "def f(a,b):\n    return (a is\n            not b)\n"
        self.assertEqual([], runner.mutations_for_source(source))

    def test_stale_coordinate_does_not_search_later_on_line(self):
        source = "def f():\n    return 1\n"
        stale = runner.Mutation(2, 0, "constant", "1", "3")
        self.assertEqual(source, runner.apply_mutation(source, stale))

    def test_rounded_or_infinite_float_is_not_a_mutation(self):
        source = "def f():\n    return 1e308, 1e309\n"
        self.assertEqual([], runner.mutations_for_source(source))

    def test_module_level_constants_are_not_mutated(self):
        # a default like M_DEFAULT is overridden by every caller; reporting its
        # survivor as an untested branch is noise
        src = "M_DEFAULT = 1.0\n\n\ndef f():\n    return M_DEFAULT * 2.0\n"
        muts = runner.mutations_for_source(src)
        self.assertTrue(muts, "should still mutate inside the function")
        self.assertFalse([m for m in muts if m.lineno == 1],
                         "module-level M_DEFAULT must not be mutated: %r"
                         % (muts,))


class TestMutationOutcomes(unittest.TestCase):
    """Only conclusive pytest exit codes prove something about a mutant."""

    def test_only_exit_zero_and_one_are_conclusive(self):
        cases = [(0, "survived"), (1, "caught")]
        cases += [(code, "inconclusive")
                  for code in (2, 3, 4, 5, 6, 124, -15, 42)]
        for code, expected in cases:
            with self.subTest(returncode=code):
                result = runner.TestResult(code, 0.0, "")
                self.assertEqual(expected, result.outcome)
                self.assertEqual(code == 0, result.passed)


class TestSelectedImportReachability(unittest.TestCase):
    def scope(self, files, target):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, source in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(source.encode("utf-8"))
            result = runner.reachable_test_sources(
                directory, target, [str(root / name) for name in files],
                runner.Journal(root).validate_source_path)
            if result is None:
                return None
            return {Path(path).relative_to(root).as_posix() for path in result}

    def test_transitive_relative_imports_and_reexports(self):
        files = {
            "src/pkg/__init__.py": "from .sub import probe\n",
            "src/pkg/sub/__init__.py": "from .core import probe\n",
            "src/pkg/sub/core.py": "from ..util import value\ndef probe():\n    return value()\n",
            "src/pkg/util.py": "def value():\n    return 1\n",
            "noise.py": "def unrelated():\n    return 2\n",
            "specs/test_api.py": "# import noise\nfrom pkg import probe\n",
        }
        self.assertEqual(set(files) - {"noise.py"}, self.scope(files, "specs"))

    def test_selected_nodeid_uses_ancestors_not_sibling_test_files(self):
        files = {
            "conftest.py": "from fixture_helper import value\n",
            "fixture_helper.py": "def value():\n    return 1\n",
            "tests/sub/conftest.py": "pytest_plugins = ['local_plugin']\n",
            "local_plugin.py": "from support import helper\n",
            "support.py": "def helper():\n    return 1\n",
            "tests/sub/test_chosen.py": "from chosen import probe\n",
            "chosen.py": "def probe():\n    return 1\n",
            "tests/test_other.py": "from other import probe\n",
            "other.py": "def probe():\n    return 1\n",
        }
        self.assertEqual(set(files) - {"tests/test_other.py", "other.py"},
                         self.scope(files, "tests/sub/test_chosen.py::test_one"))

    def test_literal_dynamic_alias_and_unresolved_dynamic_fallback(self):
        files = {"lib.py": "def probe():\n    return 1\n",
                 "test_custom.py": "from importlib import import_module as load\n"
                                   "probe = load('lib').probe\n"}
        self.assertEqual(set(files), self.scope(files, "test_custom.py"))
        files["test_custom.py"] = "import importlib\nname = 'lib'\nimportlib.import_module(name)\n"
        self.assertIsNone(self.scope(files, "test_custom.py"))
        files["test_custom.py"] = "__import__('pkg', fromlist=['core'])\n"
        self.assertIsNone(self.scope(files, "test_custom.py"))

    def test_missing_or_custom_unknown_directory_does_not_prove_unreachability(self):
        files = {"lib.py": "def probe():\n    return 1\n",
                 "specs/check.py": "from lib import probe\n"}
        self.assertIsNone(self.scope(files, "does-not-exist"))
        self.assertIsNone(self.scope(files, "specs"))
        self.assertEqual(set(files), self.scope(files, "specs/check.py::test_probe"))



class TestProcessCleanup(unittest.TestCase):
    """Ensure cleanup waits for our own Popen child, including repeated Ctrl-C."""

    def test_interrupt_kills_and_reaps_before_propagating(self):
        import tempfile
        from unittest.mock import Mock, patch, call
        proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = [KeyboardInterrupt(), KeyboardInterrupt(), -9]
        with tempfile.TemporaryDirectory() as directory:
            with patch("vacuity.runner.subprocess.Popen", return_value=proc):
                with self.assertRaises(KeyboardInterrupt):
                    runner.run_test_target("tests", directory, timeout=1)
        proc.kill.assert_called_once_with()
        self.assertEqual([call(timeout=1), call(), call()], proc.wait.call_args_list)

    def test_timeout_remains_inconclusive_after_kill_and_reap(self):
        import subprocess
        import tempfile
        from unittest.mock import Mock, patch, call
        proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = [subprocess.TimeoutExpired("pytest", 1), -9]
        with tempfile.TemporaryDirectory() as directory:
            with patch("vacuity.runner.subprocess.Popen", return_value=proc):
                result = runner.run_test_target("tests", directory, timeout=1)
        proc.kill.assert_called_once_with()
        self.assertEqual([call(timeout=1), call()], proc.wait.call_args_list)
        self.assertEqual(124, result.returncode)
        self.assertEqual("inconclusive", result.outcome)

    def test_child_exit_race_still_waits(self):
        from unittest.mock import Mock
        proc = Mock()
        proc.poll.return_value = None
        proc.kill.side_effect = ProcessLookupError()
        proc.wait.return_value = 0
        runner._terminate_and_wait(proc)
        proc.wait.assert_called_once_with()

    def test_signalling_failure_still_waits_before_escaping(self):
        from unittest.mock import Mock
        proc = Mock()
        proc.poll.return_value = None
        proc.kill.side_effect = PermissionError("fixture signalling failure")
        proc.wait.return_value = 0
        with self.assertRaises(PermissionError):
            runner._terminate_and_wait(proc)
        proc.wait.assert_called_once_with()

    def test_already_exited_child_is_not_signalled(self):
        from unittest.mock import Mock
        proc = Mock()
        proc.poll.return_value = 0
        proc.wait.return_value = 0
        runner._terminate_and_wait(proc)
        proc.kill.assert_not_called()
        proc.wait.assert_called_once_with()


class TestJournalRecovery(unittest.TestCase):
    """A killed run must not leave source modified."""

    def test_journal_restores_modified_file(self):
        import tempfile
        import io
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "mod.py")
            original = "a = 1\n"
            with io.open(path, "w", encoding="utf-8") as fh:
                fh.write(original)
            j = runner.Journal(d)
            j.record(path, original)
            # simulate a crash after the file was mutated
            with io.open(path, "w", encoding="utf-8") as fh:
                fh.write("a = 2\n")
            restored = j.restore_pending()
            self.assertIn(path, restored)
            with io.open(path, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), original)
        finally:
            import shutil
            shutil.rmtree(d, ignore_errors=True)

    def test_journal_preserves_unknown_result_and_exit_code(self):
        import tempfile
        import io
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "mod.py")
            original = "x = 1\n"
            j = runner.Journal(directory)
            j.record(path, original)
            mut = runner.Mutation(1, 4, "constant", "1", "2")
            # The legacy boolean result remains supported.
            j.add_result(path, mut, True)
            j.add_result(path, mut, None, returncode=5)
            results = j.load()[path]["results"]
            self.assertIs(results[0]["caught"], True)
            self.assertIsNone(results[1]["caught"])
            self.assertEqual(5, results[1]["returncode"])
            with io.open(path, "w", encoding="utf-8") as fh:
                fh.write("x = 2\n")
            self.assertEqual([path], j.restore_pending())
            with io.open(path, "r", encoding="utf-8") as fh:
                self.assertEqual(original, fh.read())
            self.assertFalse(os.path.exists(j.path))

    def test_binary_and_legacy_journals_restore_exact_bytes(self):
        import hashlib
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mod.py"
            j = runner.Journal(directory)
            original = b"\xef\xbb\xbf# source\r\nx = 1\r\n"
            j.record(str(path), original)
            path.write_bytes(b"x = 3\n")
            self.assertEqual([str(path)], j.restore_pending())
            self.assertEqual(original, path.read_bytes())
            self.assertFalse(os.path.exists(j.path))
            legacy = "x = 1\n"
            j.save({str(path): {"text": legacy, "sha256":
                hashlib.sha256(legacy.encode("utf-8")).hexdigest()}})
            self.assertEqual([str(path)], j.restore_pending())
            self.assertEqual(legacy.encode("utf-8"), path.read_bytes())
            # A legacy record has only normalized text. Do not destroy an
            # already-restored file just because its actual line ending differs.
            j.save({str(path): {"text": legacy, "sha256":
                hashlib.sha256(legacy.encode("utf-8")).hexdigest()}})
            path.write_bytes(b"x = 1\r\n")
            self.assertEqual([], j.restore_pending())
            self.assertEqual(b"x = 1\r\n", path.read_bytes())

    def test_invalid_journal_never_changes_files_or_disappears(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mod.py"
            path.write_bytes(b"x = 3\r\n")
            j = runner.Journal(directory)
            j.record(str(path), b"x = 1\r\n")
            data = j.load()
            data[str(path)]["sha256"] = "bad hash"
            j.save(data)
            with self.assertRaises(ValueError):
                j.restore_pending()
            self.assertEqual(b"x = 3\r\n", path.read_bytes())
            self.assertEqual(data, j.load())
            Path(j.path).write_bytes(b"{invalid json")
            with self.assertRaises(ValueError):
                j.restore_pending()
            self.assertEqual(b"{invalid json", Path(j.path).read_bytes())

    def test_restore_error_retains_journal(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mod.py"
            j = runner.Journal(directory)
            j.record(str(path), b"x = 1\r\n")
            path.write_bytes(b"x = 3\r\n")
            import io
            real_open = io.open
            def selective_open(name, mode, *args, **kwargs):
                if name == str(path) and mode == "wb":
                    raise PermissionError("simulated restore failure")
                return real_open(name, mode, *args, **kwargs)
            with patch("vacuity.runner.io.open", side_effect=selective_open):
                with self.assertRaises(PermissionError):
                    j.restore_pending()
            self.assertTrue(os.path.exists(j.path))
            self.assertEqual(b"x = 3\r\n", path.read_bytes())

    def test_interrupted_mutation_restores_bytes_and_can_recover(self):
        import contextlib
        import io
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from vacuity import cli
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "lib.py"
            original = b"\xef\xbb\xbfdef probe():\r\n    return 1\r\n"
            path.write_bytes(original)
            (root / "tests").mkdir()
            (root / "tests" / "test_lib.py").write_text("from lib import probe")
            results = iter((runner.TestResult(0, 0, ""), KeyboardInterrupt()))
            def interrupted(*args, **kwargs):
                item = next(results)
                if isinstance(item, KeyboardInterrupt):
                    self.assertEqual(original.replace(b"return 1", b"return 3"),
                                     path.read_bytes())
                    raise item
                return item
            args = cli.build_parser().parse_args(["verify", directory])
            with patch("vacuity.runner.pytest_available", return_value=True), \
                    patch("vacuity.runner.run_test_target", side_effect=interrupted), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(KeyboardInterrupt):
                    cli.cmd_verify(args)
            self.assertEqual(original, path.read_bytes())
            j = runner.Journal(directory)
            self.assertTrue(os.path.exists(j.path))
            self.assertEqual([], j.restore_pending())
            self.assertFalse(os.path.exists(j.path))

    def test_recovery_validates_all_paths_before_writing_any(self):
        import hashlib
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "project"
            other = base / "project-other"
            root.mkdir()
            other.mkdir()
            inside, outside = root / "a.py", other / "b.py"
            inside.write_bytes(b"inside")
            outside.write_bytes(b"outside")
            saved = {"text": "fixture", "sha256": hashlib.sha256(b"fixture").hexdigest()}
            journal = runner.Journal(root)
            for invalid in (str(outside), "a.py", str(root / ".." / "project" / "a.py"),
                            str(root / "note.txt")):
                with self.subTest(invalid=invalid):
                    journal.save({str(inside): saved, invalid: saved})
                    journal_before = Path(journal.path).read_bytes()
                    with self.assertRaises(ValueError):
                        journal.restore_pending()
                    self.assertEqual(b"inside", inside.read_bytes())
                    self.assertEqual(b"outside", outside.read_bytes())
                    self.assertEqual(journal_before, Path(journal.path).read_bytes())

    def test_linked_recovery_and_staging_paths(self):
        import hashlib
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "project"
            root.mkdir()
            target = base / "sentinel.py"
            target.write_bytes(b"outside")
            link = root / "b.py"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links unavailable on this host")
            j = runner.Journal(root)
            saved = {"text": "fixture", "sha256": hashlib.sha256(b"fixture").hexdigest()}
            j.save({str(link): saved})
            before = Path(j.path).read_bytes()
            with self.assertRaises(ValueError):
                j.restore_pending()
            self.assertEqual(before, Path(j.path).read_bytes())
            self.assertEqual(b"outside", target.read_bytes())
            # A symlink at the old fixed temporary filename must not be followed.
            tmp_link = Path(j.path + ".tmp")
            tmp_link.symlink_to(target)
            j.save({})
            self.assertEqual(b"outside", target.read_bytes())
            self.assertTrue(tmp_link.is_symlink())
            Path(j.path).unlink()
            Path(j.path).symlink_to(target)
            with self.assertRaises(ValueError):
                j.load()
            self.assertEqual(b"outside", target.read_bytes())

    def test_linked_parent_and_hardlink_fail_closed(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root, outside = base / "project", base / "outside"
            root.mkdir()
            outside.mkdir()
            sentinel = outside / "fixture.py"
            sentinel.write_bytes(b"sentinel")
            j = runner.Journal(root)
            link = root / "alias"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links unavailable on this host")
            with self.assertRaises(ValueError):
                j.record(str(link / "fixture.py"), b"sentinel")
            hard = root / "hard.py"
            try:
                os.link(sentinel, hard)
            except (OSError, NotImplementedError):
                self.skipTest("hard links unavailable on this host")
            with self.assertRaises(ValueError):
                j.record(str(hard), b"sentinel")
            self.assertEqual(b"sentinel", sentinel.read_bytes())
            self.assertFalse(os.path.exists(j.path))

    def test_guarded_record_recovery_requires_expected_mutant(self):
        import hashlib
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.py"
            original = b"x = 1\r\n"
            mutant = b"x = 3\r\n"
            path.write_bytes(original)
            j = runner.Journal(directory)
            j.record(str(path), original, expected=mutant)
            self.assertEqual(hashlib.sha256(mutant).hexdigest(),
                             j.load()[str(path)]["expected_sha256"])
            path.write_bytes(mutant)
            self.assertEqual([str(path)], j.restore_pending())
            self.assertEqual(original, path.read_bytes())
            self.assertFalse(os.path.exists(j.path))

    def test_guarded_conflict_preflights_all_files(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = root / "a.py", root / "b.py"
            original, mutant = b"x = 1\r\n", b"x = 3\r\n"
            j = runner.Journal(directory)
            for path in (first, second):
                path.write_bytes(original)
                j.record(str(path), original, expected=mutant)
                path.write_bytes(mutant)
            second.write_bytes(b"x = 42  # external edit\r\n")
            before_journal = Path(j.path).read_bytes()
            with self.assertRaises(ValueError):
                j.restore_pending()
            self.assertEqual(mutant, first.read_bytes())
            self.assertEqual(b"x = 42  # external edit\r\n", second.read_bytes())
            self.assertEqual(before_journal, Path(j.path).read_bytes())
            second.unlink()
            with self.assertRaises(ValueError):
                j.restore_pending()
            self.assertFalse(second.exists())
            self.assertEqual(mutant, first.read_bytes())

    def test_guarded_completed_mutant_cannot_authorize_later_edit(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.py"
            original, mutant = b"x = 1\n", b"x = 3\n"
            path.write_bytes(original)
            j = runner.Journal(directory)
            j.record(str(path), original, expected=mutant)
            path.write_bytes(mutant)
            j.restore_after_mutation(str(path), original, mutant)
            self.assertEqual(original, path.read_bytes())
            mut = runner.Mutation(1, 4, "constant", "1", "3")
            j.add_result(str(path), mut, True)
            self.assertIsNone(j.load()[str(path)]["expected_sha256"])
            # Even an identical value to an earlier mutant may now be an edit.
            path.write_bytes(mutant)
            with self.assertRaises(ValueError):
                j.restore_pending()
            self.assertEqual(mutant, path.read_bytes())
            self.assertTrue(os.path.exists(j.path))

    def test_guarded_record_rejects_preexisting_edit(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.py"
            edited = b"x = 42\n"
            path.write_bytes(edited)
            j = runner.Journal(directory)
            with self.assertRaises(ValueError):
                j.record(str(path), b"x = 1\n", expected=b"x = 3\n")
            self.assertEqual(edited, path.read_bytes())
            self.assertFalse(os.path.exists(j.path))

    def test_guarded_mutant_reverted_during_tests_is_inconclusive(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.py"
            original, mutant = b"x = 1\n", b"x = 3\n"
            path.write_bytes(original)
            j = runner.Journal(directory)
            j.record(str(path), original, expected=mutant)
            with self.assertRaises(ValueError):
                j.restore_after_mutation(str(path), original, mutant)
            self.assertEqual(original, path.read_bytes())
            self.assertTrue(os.path.exists(j.path))
            self.assertEqual([], j.restore_pending())

    def test_journal_leaves_untouched_file_alone(self):
        import tempfile
        import io
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "ok.py")
            with io.open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write("a = 1\n")
            j = runner.Journal(d)
            j.record(path, "a = 1\n")
            self.assertEqual([], j.restore_pending())
        finally:
            import shutil
            shutil.rmtree(d, ignore_errors=True)


class TestProjectLock(unittest.TestCase):

    def test_lock_keeps_stable_file_and_noninherited_descriptor(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / runner.LOCK_NAME
            path.write_bytes(b"existing lock contents")
            before = path.stat()
            journal = runner.Journal(root)
            with runner.ProjectLock(journal) as lock:
                self.assertFalse(os.get_inheritable(lock.fd))
            self.assertIsNone(lock.fd)
            self.assertTrue(os.path.samestat(before, path.stat()))
            self.assertEqual(b"existing lock contents", path.read_bytes())
            with runner.ProjectLock(journal):
                self.assertTrue(os.path.samestat(before, path.stat()))

    def test_lock_failure_never_recovers_active_journal(self):
        import contextlib
        import io
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from vacuity import cli
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "lib.py"
            original = b"def probe():\n    return 1\n"
            mutant = original.replace(b"return 1", b"return 3")
            path.write_bytes(original)
            journal = runner.Journal(directory)
            journal.record(str(path), original, expected=mutant)
            path.write_bytes(mutant)
            before = Path(journal.path).read_bytes()
            args = cli.build_parser().parse_args(["verify", directory, "--dry-run"])
            for target, error in (
                ("vacuity.runner.os.open", PermissionError("fixture permission denied")),
                ("vacuity.runner.ProjectLock._acquire", OSError("fixture lock unavailable")),
                ("vacuity.runner.ProjectLock._acquire", ImportError("fixture missing backend")),
            ):
                with self.subTest(target=target, error=error):
                    out = io.StringIO()
                    with patch(target, side_effect=error), contextlib.redirect_stdout(out):
                        self.assertEqual(2, cli.cmd_verify(args))
                    self.assertIn("no recovery or mutations applied", out.getvalue())
                    self.assertEqual(mutant, path.read_bytes())
                    self.assertEqual(before, Path(journal.path).read_bytes())
            # Failing to acquire must not leave our descriptor locked.
            with runner.ProjectLock(journal):
                self.assertEqual([str(path)], journal.restore_pending())
            self.assertEqual(original, path.read_bytes())

    def test_symlink_lock_file_is_refused_unchanged(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "project"
            root.mkdir()
            sentinel = base / "sentinel"
            sentinel.write_bytes(b"fixture only")
            link = root / runner.LOCK_NAME
            try:
                link.symlink_to(sentinel)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links unavailable on this host")
            with self.assertRaises(runner.ProjectLockError):
                with runner.ProjectLock(runner.Journal(root)):
                    self.fail("unsafe project lock acquired")
            self.assertTrue(link.is_symlink())
            self.assertEqual(b"fixture only", sentinel.read_bytes())


class TestReportFormats(unittest.TestCase):

    def test_text_report_contains_location_and_kind(self):
        found = scan(sources.TAUTOLOGY_SAME_CALL)
        text = report.format_text(found)
        # the message must carry enough to identify the problem, since the kind
        # code alone is not shown in the default text format
        self.assertIn("same expression", text)
        self.assertIn("<test>", text)
        self.assertIn("ERROR", text)

    def test_json_report_is_valid_json(self):
        import json
        found = scan(sources.MULTIPLE_PROBLEMS)
        data = json.loads(report.format_json(found))
        self.assertEqual(len(data["findings"]), len(found))
        self.assertIn("counts", data)
        for f in data["findings"]:
            self.assertIn("severity", f)
            self.assertIn("line", f)

    def test_github_format_has_workflow_commands(self):
        found = scan(sources.TAUTOLOGY_SAME_CALL)
        out = report.format_github(found)
        self.assertTrue(out.startswith("::"))
        self.assertIn("file=", out)

    def test_counts_add_up(self):
        found = scan(sources.MULTIPLE_PROBLEMS)
        c = report.counts(found)
        self.assertEqual(sum(c.values()), len(found))

    def test_empty_findings_format_cleanly(self):
        self.assertIn("0 finding", report.format_text([]))
        self.assertIsNone(report.worst([]))


class TestPython38Compatibility(unittest.TestCase):
    """The tautology detector must not depend on ast.unparse (3.9+ only).

    This is a regression test for a real bug that shipped: the canonicalisation
    rendered the expression with ast.unparse, parsed it back, and substituted.
    On 3.8 that function does not exist, the fallback produced a string ast.parse
    rejected, a bare `except` swallowed it, and `assert result == area(2, 3)` was
    no longer recognised as a tautology. Three py3.8 CI jobs went red while every
    newer job passed.

    Deleting ast.unparse for the duration of the test is the only way to exercise
    that path from a modern interpreter.
    """

    def setUp(self):
        self._had = hasattr(ast_module(), "unparse")
        if self._had:
            self._saved = ast_module().unparse
            del ast_module().unparse

    def tearDown(self):
        if self._had:
            ast_module().unparse = self._saved

    def test_same_call_without_unparse(self):
        found = scan(sources.TAUTOLOGY_SAME_CALL)
        self.assertIn("TAUTOLOGY", kinds(found))

    def test_via_variable_without_unparse(self):
        # this is the case that broke
        found = scan(sources.TAUTOLOGY_VIA_VARIABLE)
        self.assertIn("TAUTOLOGY", kinds(found),
                      msg="tautology via a bound variable is missed when "
                          "ast.unparse is unavailable")

    def test_no_false_positive_without_unparse(self):
        found = scan(sources.GOOD_COMPARES_DIFFERENT_CALLS)
        self.assertNotIn("TAUTOLOGY", kinds(found))


def ast_module():
    import ast
    return ast


class TestSelfScan(unittest.TestCase):
    """vacuity must survive being pointed at its own test suite."""

    def test_own_suite_has_no_errors(self):
        here = os.path.dirname(os.path.abspath(__file__))
        found = astscan.scan_tree(here)
        errors = [f for f in found if f.severity >= Severity.ERROR]
        self.assertEqual(
            [], [str(f) for f in errors],
            msg="vacuity reports errors in its own tests")


if __name__ == "__main__":
    unittest.main(verbosity=2)
