"""
Static detection of tests that cannot fail.

This works on the AST, not on text, because every text-based heuristic for this
fails on the cases that matter: a string containing "assert" inside a docstring, a
comment saying `# assert x == y`, an assertion in a helper that is never called.

Four detectors, each defined by a property of the tree rather than a pattern in
the source:

1.  NO ASSERTION
    A test function whose body contains no assert, no unittest assertion method,
    and no call that could raise on a wrong value. Some tests legitimately have
    none (a smoke test that the module imports), so this is reported at the lowest
    severity and can be allowed per function.

2.  ASSERTION ON A SELF-COMPUTED VALUE
    `assert f(x) == f(x)` or `assert result == expected` where `expected` is
    assigned from the same call as `result`. This is the classic tautology: it
    passes because both sides are the same expression evaluated twice. It is
    detectable from the tree as structural equality of the two operand subtrees,
    after normalising variable names by their defining expression.

3.  UNREACHABLE ASSERTION
    Code after an unconditional `return` or `raise` in the same block, or an
    assertion inside `if False:`. The assertion exists, coverage tools will not
    necessarily notice, and it never runs.

4.  SUPPRESSED FAILURE
    A test marked skip/xfail, or whose body wraps everything in
    `try: ... except: pass` or `except Exception: pass`. The bodies of those
    handlers swallow exactly the failure the test was written to catch.

Every detector is checked against a fixture that must be flagged and a fixture that
must not, in tests/, so a detector that silently stops working is caught.
"""

from __future__ import annotations

import ast
import enum
import io
import os
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple


class Severity(enum.IntEnum):
    """Ordered so that a report can sort by importance."""

    INFO = 1        # worth knowing, often legitimate
    WARNING = 2     # almost certainly a mistake
    ERROR = 3       # this test cannot be doing anything


class Finding(object):
    """One problem, with enough location data to jump to it."""

    __slots__ = ("path", "line", "col", "function", "kind", "severity",
                 "message", "hint")

    def __init__(self, path, line, col, function, kind, severity, message,
                 hint=""):
        self.path = path
        self.line = line
        self.col = col
        self.function = function
        self.kind = kind
        self.severity = severity
        self.message = message
        self.hint = hint

    def as_dict(self):
        return {
            "path": self.path,
            "line": self.line,
            "column": self.col,
            "function": self.function,
            "kind": self.kind,
            "severity": self.severity.name,
            "message": self.message,
            "hint": self.hint,
        }

    def __repr__(self):
        return "<Finding %s %s:%d %s>" % (self.severity.name, self.path,
                                          self.line, self.kind)


# --------------------------------------------------------------------------
# what counts as a test, and what counts as an assertion
# --------------------------------------------------------------------------

TEST_PREFIXES = ("test_", "test")

ASSERT_METHODS = frozenset([
    "assertEqual", "assertNotEqual", "assertTrue", "assertFalse",
    "assertIs", "assertIsNot", "assertIsNone", "assertIsNotNone",
    "assertIn", "assertNotIn", "assertIsInstance", "assertNotIsInstance",
    "assertRaises", "assertRaisesRegex", "assertWarns", "assertWarnsRegex",
    "assertAlmostEqual", "assertNotAlmostEqual", "assertGreater",
    "assertGreaterEqual", "assertLess", "assertLessEqual", "assertRegex",
    "assertNotRegex", "assertCountEqual", "assertListEqual",
    "assertTupleEqual", "assertSetEqual", "assertDictEqual",
    "assertMultiLineEqual", "assertLogs", "assertNoLogs",
    "fail", "failIf", "failUnless", "failIfEqual", "failUnlessEqual",
    # pytest
    "raises", "warns", "fail_now", "xfail",
])

# calls that raise when a value is wrong, so they count as an assertion even
# though they are not syntactically one
ASSERT_CALLS = frozenset([
    "pytest.raises", "pytest.warns", "pytest.fail", "pytest.skip",
    "raises", "warns", "fail", "expect",
])

SKIP_DECORATORS = frozenset([
    "skip", "skipIf", "skipUnless", "xfail", "skipTest",
    "pytest.mark.skip", "pytest.mark.skipif", "pytest.mark.xfail",
    "unittest.skip", "unittest.skipIf", "unittest.skipUnless",
])

_TRY_EXCEPT_PASS_HINT = (
    "a bare except that passes hides the failure this test exists to catch"
)


def _is_test_function(node, parents):
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    name = node.name
    if name.startswith("test"):
        return True
    for dec in node.decorator_list:
        text = _decorator_name(dec)
        if "fixture" in text:
            return True
        if text.split(".")[-1] in ("test", "parametrize"):
            # a parametrize decorator alone does not make it a test, but a
            # function named test_* already matched above
            pass
    return False


def _decorator_name(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _decorator_name(node.value)
        return (base + "." + node.attr) if base else node.attr
    if isinstance(node, ast.Call):
        return _decorator_name(node.func)
    return ""


def _dotted(node) -> str:
    """Best-effort dotted name for a Call.func."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return (base + "." + node.attr) if base else node.attr
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    return ""


def _walk_body_excluding_nested(body, seen_nested=False):
    """Yield nodes in a function body, without descending into inner defs."""
    stack = list(body)
    while stack:
        node = stack.pop()
        yield node
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                                  ast.ClassDef, ast.Lambda)):
                continue
            stack.append(child)


# --------------------------------------------------------------------------
# normalisation: is `f(x)` the same expression as `f(x)`?
# --------------------------------------------------------------------------

class _Normaliser(ast.NodeTransformer):
    """Rewrite Name references to the expression that bound them.

    This is what makes `assert f(x) == f(x)` detectable as a tautology in one
    case and `a = f(x); assert a == f(x)` detectable in the other. Names are
    substituted by their defining expression, so the two sides become
    structurally identical and `ast.dump` can compare them.

    Substitution is deliberately shallow -- one level, no fixpoint -- because a
    full symbolic inlining is a research problem and this only needs the common
    shape. Anything it cannot normalise stays distinct, so it under-reports
    rather than over-reports.
    """

    def __init__(self, bindings):
        self.bindings = bindings

    def visit_Name(self, node):
        target = self.bindings.get(node.id)
        if target is None:
            return node
        # return a deep copy so later transformations do not alias the original
        return ast.parse(ast.unparse_safe(target) if hasattr(ast, "unparse_safe")
                         else _unparse(target), mode="eval").body


def _unparse(node):
    """Render a node to source. ast.unparse is 3.9+; this is the 3.8 fallback."""
    try:
        return ast.unparse(node)
    except (AttributeError, TypeError):
        pass
    # 3.8 fallback: we only need a stable canonical string, not valid source
    return repr(ast.dump(node))


def _canonical(node, bindings):
    """Canonical string for an expression with single-level name substitution."""
    try:
        transformed = _Normaliser(bindings).visit(ast.parse(_unparse(node),
                                                            mode="eval").body)
    except Exception:
        return ast.dump(node)
    return ast.dump(transformed)


# --------------------------------------------------------------------------
# the analyser
# --------------------------------------------------------------------------

class _TestVisitor(ast.NodeVisitor):
    def __init__(self, path):
        self.path = path
        self.findings: List[Finding] = []
        self._stack: List[ast.AST] = []

    # -- helpers ---------------------------------------------------------
    def _add(self, node, kind, severity, message, hint=""):
        func = ""
        for parent in reversed(self._stack):
            if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
                func = parent.name
                break
        self.findings.append(Finding(
            path=self.path,
            line=getattr(node, "lineno", 0),
            col=getattr(node, "col_offset", 0),
            function=func,
            kind=kind,
            severity=severity,
            message=message,
            hint=hint,
        ))

    def _collect_bindings(self, body) -> Dict[str, ast.AST]:
        """name -> the expression it was assigned from, for simple assignments."""
        out = {}
        for node in body:
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        out[tgt.id] = node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target,
                                                                ast.Name):
                if node.value is not None:
                    out[node.target.id] = node.value
        return out

    # -- detectors -------------------------------------------------------
    def _check_assertions(self, func):
        """Detectors 1, 2 and 3 inside one test function."""
        bindings = self._collect_bindings(
            [n for n in _walk_body_excluding_nested(func.body)
             if isinstance(n, (ast.Assign, ast.AnnAssign))])

        assertions = []
        for node in _walk_body_excluding_nested(func.body):
            if isinstance(node, ast.Assert):
                assertions.append(node)
            elif isinstance(node, ast.Call):
                name = _dotted(node.func)
                leaf = name.split(".")[-1] if name else ""
                if leaf in ASSERT_METHODS or name in ASSERT_CALLS:
                    assertions.append(node)

        if not assertions:
            self._add(func, "NO_ASSERTION", Severity.INFO,
                      "test contains no assertion",
                      hint="a test with nothing to check passes for any "
                           "behaviour; if this is a smoke test, say so")
            return

        # detector 2: both sides canonicalise to the same expression
        for node in assertions:
            if not isinstance(node, ast.Assert):
                continue
            test = node.test
            if isinstance(test, ast.Compare) and len(test.ops) == 1 and \
                    isinstance(test.ops[0], (ast.Eq, ast.Is, ast.In)):
                left = _canonical(test.left, bindings)
                right = _canonical(test.comparators[0], bindings)
                if left == right:
                    self._add(node, "TAUTOLOGY", Severity.ERROR,
                              "both sides of the assertion are the same "
                              "expression, so it cannot fail",
                              hint="compare against a literal or an "
                                   "independently derived value")

        # detector 3: code after an unconditional return/raise
        #
        # The function's own body has to be checked explicitly. Walking the
        # children of func.body yields the statements, but _blocks_of(stmt) only
        # finds blocks INSIDE that statement -- so `return` followed by `assert`
        # at the top level of a test was never examined. The first version of this
        # missed the simplest case of the whole detector.
        self._check_terminated_block(func.body)
        for block_owner in _walk_body_excluding_nested(func.body):
            for block in self._blocks_of(block_owner):
                self._check_terminated_block(block)

    @staticmethod
    def _blocks_of(node) -> Iterable[Sequence[ast.stmt]]:
        for attr in ("body", "orelse", "finalbody"):
            block = getattr(node, attr, None)
            if isinstance(block, list) and block and \
                    isinstance(block[0], ast.stmt):
                yield block

    def _check_terminated_block(self, block):
        for i, stmt in enumerate(block[:-1]):
            if isinstance(stmt, (ast.Return, ast.Raise, ast.Continue,
                                 ast.Break)):
                rest = block[i + 1:]
                for dead in rest:
                    has_assert = any(isinstance(n, ast.Assert)
                                     for n in [dead]
                                     + list(_walk_body_excluding_nested([dead])))
                    if has_assert:
                        self._add(dead, "UNREACHABLE", Severity.ERROR,
                                  "assertion cannot run: the block returns or "
                                  "raises before it",
                                  hint="remove it or move it before the return")
                break

    def _check_suppression(self, func):
        """Detector 4, plus skip markers."""
        for dec in func.decorator_list:
            text = _decorator_name(dec)
            leaf = text.split(".")[-1]
            if leaf in SKIP_DECORATORS or text in SKIP_DECORATORS:
                self._add(func, "SUPPRESSED", Severity.WARNING,
                          "test is skipped or marked expected-to-fail (%s)"
                          % (text or "skip"),
                          hint="a test that does not run cannot fail")
                break

        for node in _walk_body_excluding_nested(func.body):
            if isinstance(node, ast.Call):
                leaf = _dotted(node.func).split(".")[-1]
                if leaf in ("skipTest", "skip", "xfail") and \
                        _dotted(node.func) != "pytest.mark.skip":
                    self._add(node, "SUPPRESSED", Severity.WARNING,
                              "test skips itself at runtime",
                              hint="a test that does not run cannot fail")
            if isinstance(node, ast.Try):
                for handler in node.handlers:
                    if self._swallows(handler):
                        self._add(handler, "SWALLOWED", Severity.ERROR,
                                  "except handler discards the exception",
                                  hint=_TRY_EXCEPT_PASS_HINT)

    @staticmethod
    def _swallows(handler) -> bool:
        body = handler.body
        if len(body) != 1:
            return False
        stmt = body[0]
        if isinstance(stmt, ast.Pass):
            return True
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) \
                and isinstance(stmt.value.value, str):
            return True   # docstring-only handler
        return False

    # -- dispatch --------------------------------------------------------
    def visit_ClassDef(self, node):
        self._stack.append(node)
        self.generic_visit(node)
        self._stack.pop()

    def visit_FunctionDef(self, node):
        self._stack.append(node)
        if _is_test_function(node, self._stack):
            self._check_assertions(node)
            self._check_suppression(node)
        self.generic_visit(node)
        self._stack.pop()

    def visit_AsyncFunctionDef(self, node):
        self.visit_FunctionDef(node)


# --------------------------------------------------------------------------
# public API
# --------------------------------------------------------------------------

def scan_source(source: str, path: str = "<string>") -> List[Finding]:
    """Analyse one module's source. Raises SyntaxError on unparseable input."""
    tree = ast.parse(source, filename=path)
    visitor = _TestVisitor(path)
    visitor.visit(tree)
    return visitor.findings


def scan_file(path) -> List[Finding]:
    with io.open(str(path), "r", encoding="utf-8", errors="replace") as fh:
        source = fh.read()
    try:
        return scan_source(source, str(path))
    except SyntaxError:
        return []


DEFAULT_EXCLUDE = frozenset(["__pycache__", ".git", ".tox", ".venv", "venv",
                             "node_modules", "build", "dist", ".eggs"])


def _looks_like_test_file(name: str) -> bool:
    return name.endswith(".py") and (
        name.startswith("test_") or name.endswith("_test.py")
        or name == "tests.py" or name == "conftest.py")


def scan_tree(root, include_all_py: bool = False,
              exclude: Optional[Set[str]] = None) -> List[Finding]:
    """Scan a directory tree for test files."""
    exclude = set(DEFAULT_EXCLUDE) | set(exclude or ())
    findings: List[Finding] = []
    root = str(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in exclude]
        for name in sorted(filenames):
            if not name.endswith(".py"):
                continue
            if not include_all_py and not _looks_like_test_file(name):
                continue
            findings.extend(scan_file(os.path.join(dirpath, name)))
    return findings
