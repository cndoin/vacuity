"""
Ground truth: change the code, see whether the test notices.

A static scan can only ever find the shapes it knows. `vacuity --verify` settles
the question empirically: for each test, plant a defect in the code under test and
run that test. If it still passes, the test is vacuous, whatever its source looks
like.

This is mutation testing, scoped to one test at a time so the output answers the
question people actually ask ("which of my tests are useless") rather than the one
mutation-testing tools usually answer ("what is my mutation score").

Safety, because this rewrites source files:

  * every mutation is journalled to disk before it is applied, and the journal is
    replayed on the next run, so a killed process does not leave corrupted source
  * the original bytes are verified against a hash before restoring
  * a timeout, a crash, or a keyboard interrupt restores before propagating
  * `--dry-run` lists what would be mutated without touching anything
"""

from __future__ import annotations

import ast
import base64
import binascii
import codecs
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tokenize
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

JOURNAL_NAME = ".vacuity-journal.json"

# mutations that are almost always meaningful: change a constant, flip a
# comparison, drop a boolean term. Deliberately NOT exhaustive -- an exhaustive
# operator set makes the tool slow enough that nobody runs it.
_MUTATIONS_DESC = """
Mutation operators (first that parses and differs wins):

  constant   change a numeric literal          x + 1   -> x + 2
  compare    flip a comparison operator        a < b   -> a <= b
  boolean    negate a boolop term              a and b -> a or b
  return     drop a return value               return x -> return None
  branch     invert a branch test              if c:   -> if not c:
"""


class Mutation(object):
    __slots__ = ("lineno", "col", "kind", "before", "after")

    def __init__(self, lineno, col, kind, before, after):
        self.lineno = lineno
        self.col = col
        self.kind = kind
        self.before = before
        self.after = after

    def as_dict(self):
        return {"line": self.lineno, "column": self.col, "kind": self.kind,
                "before": self.before, "after": self.after}

    def __repr__(self):
        return "<Mutation %s L%d %r->%r>" % (self.kind, self.lineno,
                                             self.before, self.after)


# --------------------------------------------------------------------------
# mutation generation
# --------------------------------------------------------------------------

_COMPARE_FLIP = {
    ast.Lt: ast.LtE, ast.LtE: ast.Lt,
    ast.Gt: ast.GtE, ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
    ast.In: ast.NotIn, ast.NotIn: ast.In,
    ast.Is: ast.IsNot, ast.IsNot: ast.Is,
}


class _Mutator(ast.NodeVisitor):
    """Collect candidate mutations with their source coordinates.

    Only mutations inside a function body are collected. Mutating a module-level
    constant like `M_DEFAULT = 1.0` or `WIDTH = 900` changes a default that
    callers override anyway; reporting the survivor as "your tests did not notice"
    is technically true and practically worthless, and it buries the mutations
    inside function bodies, which are the ones that indicate an untested branch.

    The first version of this tool mutated module constants too and produced a
    40%-caught score that was mostly two such lines repeated across modules. The
    number looked alarming and meant almost nothing.
    """

    def __init__(self):
        self.found: List[Tuple[str, int, int, str, str]] = []
        self._fn_depth = 0

    def visit_FunctionDef(self, node):
        # Default argument values are excluded, for the same reason module
        # constants are: a default is overridden by most callers, so its survival
        # says nothing about whether the body is tested. The first version
        # mutated `width=900` and `points=20000` and buried the two real findings
        # (a `<` in kerr.py and an `or` in kerr.py) under a wall of default-arg
        # survivors.
        self._fn_depth += 1
        saved = self.found
        self.found = []
        for default in node.args.defaults + [d for d in node.args.kw_defaults
                                             if d is not None]:
            self.visit(default)
        discarded = self.found
        self.found = saved
        self._defaults_discarded = getattr(self, "_defaults_discarded", 0) + \
            len(discarded)

        for child in node.body:
            self.visit(child)
        self._fn_depth -= 1

    def visit_AsyncFunctionDef(self, node):
        self.visit_FunctionDef(node)

    def _record(self, kind, node, before, after):
        if self._fn_depth > 0:
            self.found.append((kind, node.lineno, node.col_offset,
                               before, after))

    def visit_Constant(self, node):
        if isinstance(node.value, bool):
            return
        if isinstance(node.value, (int, float)):
            if node.value in (0, 1, -1):
                new = node.value + 2
            else:
                new = node.value + 1
            self._record("constant", node, repr(node.value), repr(new))
        self.generic_visit(node)

    def visit_Compare(self, node):
        for i, op in enumerate(node.ops):
            flip = _COMPARE_FLIP.get(type(op))
            if flip is not None and i < len(node.comparators):
                self._record("compare", node, _op_symbol(op),
                             _op_symbol(flip()))
                break
        self.generic_visit(node)

    def visit_BoolOp(self, node):
        self._record("boolean", node,
                     "and" if isinstance(node.op, ast.And) else "or",
                     "or" if isinstance(node.op, ast.And) else "and")
        self.generic_visit(node)


def _op_symbol(op) -> str:
    for cls, sym in ((ast.Lt, "<"), (ast.LtE, "<="), (ast.Gt, ">"),
                     (ast.GtE, ">="), (ast.Eq, "=="), (ast.NotEq, "!="),
                     (ast.In, "in"), (ast.NotIn, "not in"),
                     (ast.Is, "is"), (ast.IsNot, "is not")):
        if isinstance(op, cls):
            return sym
    return "?"


def read_source(path: str) -> Tuple[bytes, str, str]:
    """Decode a safe subset of Python source encodings without translating newlines."""
    with io.open(path, "rb") as fh:
        raw = fh.read()
    # Normalize only the header reader, not the source to be mutated, so
    # detect_encoding also recognizes coding cookies in bare-CR files.
    header = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    encoding, _ = tokenize.detect_encoding(io.BytesIO(header).readline)
    if codecs.lookup(encoding).name not in ("utf-8", "utf-8-sig", "ascii", "iso8859-1"):
        raise ValueError("unsupported source encoding: " + encoding)
    source = raw.decode(encoding)
    if source.encode(encoding) != raw:
        raise ValueError("source encoding cannot round-trip original bytes")
    return raw, source, encoding


def _source_lines(source: str) -> List[str]:
    # Python line numbers count CR, LF, and CRLF, not Unicode line separators
    # inside a literal. Preserve every line ending in the rewritten source.
    return re.findall(r"[^\r\n]*(?:\r\n|\r|\n|$)", source)


def mutations_for_source(source: str) -> List[Mutation]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    mutator = _Mutator()
    mutator.visit(tree)

    out = []
    lines = _source_lines(source)
    for kind, lineno, col, before, after in mutator.found:
        if not (1 <= lineno <= len(lines)):
            continue
        line = lines[lineno - 1]
        # AST columns are UTF-8 byte offsets, even when the original file is
        # Latin-1. Convert them to indices into the decoded source string.
        col = len(line.encode("utf-8")[:col].decode("utf-8"))
        # only mutate if the token is actually at/near that column, so a stale
        # coordinate cannot rewrite an unrelated part of the line
        window = line[col:col + 40] if col < len(line) else ""
        if kind == "constant" and before not in window:
            continue
        if kind == "compare" and before not in window:
            continue
        if kind == "boolean" and before not in window:
            continue
        out.append(Mutation(lineno, col, kind, before, after))
    return out


def apply_mutation(source: str, mutation: Mutation) -> str:
    lines = _source_lines(source)
    idx = mutation.lineno - 1
    line = lines[idx]
    head, tail = line[:mutation.col], line[mutation.col:]
    # replace the first occurrence at or after the recorded column, which keeps
    # the mutation on the intended operator rather than an earlier one
    pos = tail.find(mutation.before)
    if pos < 0:
        return source
    lines[idx] = head + tail[:pos] + mutation.after + tail[pos + len(mutation.before):]
    return "".join(lines)


# --------------------------------------------------------------------------
# the journal, so a killed run cannot corrupt the tree
# --------------------------------------------------------------------------

class Journal(object):
    """Records the original bytes of any file a run is about to modify.

    Written and fsynced BEFORE the modification. A run that is killed leaves the
    journal behind, and the next run restores from it before doing anything else.
    """

    def __init__(self, root):
        self.path = os.path.join(str(root), JOURNAL_NAME)

    def load(self) -> dict:
        try:
            with io.open(self.path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except FileNotFoundError:
            return {}

    def save(self, data: dict) -> None:
        tmp = self.path + ".tmp"
        with io.open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    def record(self, path: str, original) -> None:
        data = self.load()
        if path not in data:
            # Retain the old text-call API; new verification always passes
            # the original bytes read from disk, never re-encoded text.
            if isinstance(original, str):
                original = original.encode("utf-8")
            data[path] = {
                "bytes_b64": base64.b64encode(original).decode("ascii"),
                "sha256": hashlib.sha256(original).hexdigest(),
            }
            self.save(data)

    def add_result(self, path: str, mutation: Mutation,
                   caught: Optional[bool], returncode: Optional[int] = None) -> None:
        """Record a proven result, or caught=None for an inconclusive run."""
        data = self.load()
        entry = data.setdefault(path, {})
        result = {"line": mutation.lineno, "kind": mutation.kind,
                  "before": mutation.before, "after": mutation.after,
                  "caught": caught}
        if returncode is not None:
            result["returncode"] = returncode
        entry.setdefault("results", []).append(result)
        self.save(data)

    def clear(self) -> None:
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass

    def restore_pending(self) -> List[str]:
        """Put back any file a previous run failed to restore."""
        data = self.load()
        if not isinstance(data, dict):
            raise ValueError("invalid recovery journal")
        validated = []
        # Validate all original bytes before changing even one file. A corrupt
        # or incomplete journal must remain on disk for manual recovery.
        for path, entry in data.items():
            if not isinstance(entry, dict):
                raise ValueError("invalid journal entry: " + path)
            try:
                if "bytes_b64" in entry:
                    original = base64.b64decode(entry["bytes_b64"], validate=True)
                elif isinstance(entry.get("text"), str):
                    # Legacy journals held UTF-8 text, which may already have
                    # lost original line endings before it was recorded.
                    original = entry["text"].encode("utf-8")
                else:
                    raise ValueError("missing original bytes")
            except (ValueError, TypeError, binascii.Error) as exc:
                raise ValueError("invalid journal original: " + path) from exc
            if hashlib.sha256(original).hexdigest() != entry.get("sha256"):
                raise ValueError("journal checksum mismatch: " + path)
            validated.append((path, original, "bytes_b64" not in entry))

        restored = []
        for path, original, legacy in validated:
            try:
                with io.open(path, "rb") as fh:
                    current = fh.read()
            except FileNotFoundError:
                current = None
            if legacy and current is not None:
                # Old journals normalized newlines while reading. If the
                # original text is already present, keep the actual bytes;
                # the legacy checksum cannot establish the prior line endings.
                if current.replace(b"\r\n", b"\n").replace(b"\r", b"\n") == original:
                    continue
            if current != original:
                with io.open(path, "wb") as fh:
                    fh.write(original)
                    fh.flush()
                    os.fsync(fh.fileno())
                with io.open(path, "rb") as fh:
                    if fh.read() != original:
                        raise OSError("journal restore verification failed: " + path)
                restored.append(path)
        if data:
            self.clear()
        return restored


# --------------------------------------------------------------------------
# running tests
# --------------------------------------------------------------------------

class TestResult(object):
    __slots__ = ("returncode", "duration", "output")

    def __init__(self, returncode, duration, output):
        self.returncode = returncode
        self.duration = duration
        self.output = output

    @property
    def passed(self):
        return self.returncode == 0

    @property
    def outcome(self) -> str:
        """Treat only pytest's two conclusive test exit codes as evidence.

        Other codes include interruptions, infrastructure failures, collection
        problems, the timeout sentinel (124), and subprocess signal exits.
        See https://docs.pytest.org/en/stable/reference/exit-codes.html.
        """
        if self.returncode == 0:
            return "survived"
        if self.returncode == 1:
            return "caught"
        return "inconclusive"


def run_test_target(target: str, cwd: str, timeout: float = 120.0,
                    python: Optional[str] = None) -> TestResult:
    """Run one test target, in a subprocess, capturing output to a temp file.

    Output goes to a file rather than a pipe: on Windows, `capture_output=True`
    can deadlock when the child writes enough to fill the pipe while the parent is
    blocked in wait(). That failure is silent and looks like a hang.

    Writing bytecode is disabled, and every invocation uses a separate empty
    cache prefix. Disabling writes alone does not prevent importing stale
    existing .pyc files when a mutation preserves source size and mtime seconds.
    Python's pycache prefix (3.8+) redirects reads as well as writes:
    https://docs.python.org/3/library/sys.html#sys.pycache_prefix.
    """
    python = python or sys.executable
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    cmd = [python, "-m", "pytest", target, "-x", "-q", "--no-header",
           "-p", "no:cacheprovider"]
    started = time.time()
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".log")
    tmp.close()
    try:
        # Never borrow a project cache or an inherited PYTHONPYCACHEPREFIX.
        # Keep the new prefix alive until the child exits and let tempfile
        # remove only our own directory; do not delete anything in the project.
        with tempfile.TemporaryDirectory(prefix="vacuity-pycache-") as cache:
            env["PYTHONPYCACHEPREFIX"] = cache
            with io.open(tmp.name, "wb") as out:
                proc = subprocess.Popen(cmd, cwd=cwd, stdout=out,
                                        stderr=subprocess.STDOUT, env=env)
                try:
                    code = proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    code = 124
        with io.open(tmp.name, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
    return TestResult(code, time.time() - started, text)


def tests_import_module(root: str, module_path: str,
                        test_dirs=("tests", "test")) -> Optional[bool]:
    """Does any test file import the given module?

    This exists because the first version of `verify` mutating every python file
    and calling every survivor "your tests did not notice" was crying wolf. A
    script in tools/ that no test imports has no tests, and reporting that as a
    weakness in the suite is both wrong and useless -- it buries the real finding.

    Returns True if imported, False if clearly not, None if undecidable.
    """
    try:
        rel = os.path.relpath(module_path, root)
    except ValueError:
        return None
    if rel.startswith(".."):
        return None

    stem = os.path.splitext(os.path.basename(rel))[0]
    if stem in ("__init__", "__main__", "conftest", "setup", "noxfile"):
        return None
    if stem.startswith("test_") or stem.endswith("_test"):
        return None

    # the importable names: `pkg.mod` and `mod`
    parts = os.path.splitext(rel)[0].replace(os.sep, ".").split(".")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    dotted = ".".join(parts) if parts else stem
    candidates = {stem, dotted}
    if len(parts) > 1:
        candidates.add(".".join(parts[-2:]))

    for d in test_dirs:
        base = os.path.join(root, d)
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [x for x in dirnames if x not in ("__pycache__",)]
            for name in filenames:
                if not name.endswith(".py"):
                    continue
                try:
                    with io.open(os.path.join(dirpath, name), "r",
                                 encoding="utf-8", errors="replace") as fh:
                        text = fh.read()
                except (IOError, OSError):
                    continue
                for cand in candidates:
                    if ("import " + cand) in text or ("from " + cand) in text:
                        return True
                    # `from pkg import mod`
                    if "." in cand:
                        prefix, _, leaf = cand.rpartition(".")
                        if ("from " + prefix) in text and \
                                re.search(r"\b" + re.escape(leaf) + r"\b", text):
                            return True
    return False


def pytest_available(python: Optional[str] = None) -> bool:
    python = python or sys.executable
    try:
        p = subprocess.run([python, "-c", "import pytest"],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
        return p.returncode == 0
    except Exception:
        return False
