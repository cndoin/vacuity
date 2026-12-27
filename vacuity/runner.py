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

  * every mutation is journalled before it is applied; an exact recorded mutant
    can be restored on the next run, while conflicting bytes are left for review
  * original and intended mutant fingerprints are checked before recovery
  * a timeout, crash, or keyboard interrupt restores when the expected mutant
    bytes are still present
  * `--dry-run` lists mutations without applying them (pending recovery runs first)
"""

from __future__ import annotations

import ast
import base64
import binascii
import bisect
import codecs
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tokenize
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

JOURNAL_NAME = ".vacuity-journal.json"
LOCK_NAME = ".vacuity.lock"

# mutations that are almost always meaningful: change a constant, flip a
# comparison, drop a boolean term. Deliberately NOT exhaustive -- an exhaustive
# operator set makes the tool slow enough that nobody runs it.
_MUTATIONS_DESC = """
Supported mutation operators (function bodies, exact tokens only):

  constant   change a numeric literal          x + 2   -> x + 3
  compare    flip a comparison operator        a < b   -> a <= b
  boolean    swap a boolean operator           a and b -> a or b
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
        self.found: List[Tuple[str, ast.AST, str, str, Optional[ast.AST], Optional[ast.AST]]] = []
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

    def _record(self, kind, node, before, after, left=None, right=None):
        if self._fn_depth > 0:
            self.found.append((kind, node, before, after, left, right))

    def visit_Constant(self, node):
        if isinstance(node.value, bool):
            return
        if isinstance(node.value, (int, float)):
            if node.value in (0, 1, -1):
                new = node.value + 2
            else:
                new = node.value + 1
            # Very large floats may not change when incremented, and some
            # huge hexadecimal integers cannot be converted to decimal text.
            if new != node.value:
                try:
                    self._record("constant", node, "", repr(new))
                except ValueError:
                    pass
        self.generic_visit(node)

    def visit_Compare(self, node):
        for i, op in enumerate(node.ops):
            flip = _COMPARE_FLIP.get(type(op))
            if flip is not None and i < len(node.comparators):
                left = node.left if i == 0 else node.comparators[i - 1]
                self._record("compare", node, _op_symbol(op),
                             _op_symbol(flip()), left, node.comparators[i])
                break
        self.generic_visit(node)

    def visit_BoolOp(self, node):
        self._record("boolean", node,
                     "and" if isinstance(node.op, ast.And) else "or",
                     "or" if isinstance(node.op, ast.And) else "and",
                     node.values[0], node.values[1])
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


def _node_position(node: ast.AST, lines: List[str], end=False):
    """Convert AST's UTF-8 byte columns to tokenize's character columns."""
    row = getattr(node, "end_lineno" if end else "lineno", None)
    col = getattr(node, "end_col_offset" if end else "col_offset", None)
    if row is None or col is None or not (1 <= row <= len(lines)):
        return None
    encoded = lines[row - 1].encode("utf-8")
    if not (0 <= col <= len(encoded)):
        return None
    try:
        return row, len(encoded[:col].decode("utf-8"))
    except UnicodeDecodeError:
        return None


def mutations_for_source(source: str) -> List[Mutation]:
    try:
        tree = ast.parse(source)
        # Normalize newline characters only for tokenize. Preserve original
        # source lines and byte-exact recovery when applying the mutation.
        lexical_source = source.replace("\r\n", "\n").replace("\r", "\n")
        insignificant = {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
                         tokenize.DEDENT, tokenize.COMMENT, tokenize.ENDMARKER}
        tokens = [t for t in tokenize.generate_tokens(io.StringIO(lexical_source).readline)
                  if t.type not in insignificant]
    except (SyntaxError, tokenize.TokenError, UnicodeError, ValueError):
        return []

    mutator = _Mutator()
    mutator.visit(tree)
    lines = _source_lines(source)
    starts = [t.start for t in tokens]
    number_at = {t.start: t for t in tokens if t.type == tokenize.NUMBER}
    out = []

    for kind, node, before, after, left, right in mutator.found:
        if kind == "constant":
            # Match the entire NUMBER token to the exact AST Constant span.
            # repr(value) is not the source spelling for 0x10, 1_000, 1e2, etc.
            start = _node_position(node, lines)
            end = _node_position(node, lines, end=True)
            tok = number_at.get(start)
            if tok is None or tok.end != end:
                continue
            before = tok.string
        else:
            # The AST Compare or BoolOp begins at the left operand, not its
            # operator. Inspect only the gap between the adjacent operands,
            # never any token inside an operand or a string literal.
            gap_start = _node_position(left, lines, end=True)
            gap_end = _node_position(right, lines)
            if gap_start is None or gap_end is None or gap_start >= gap_end:
                continue
            low = bisect.bisect_left(starts, gap_start)
            high = bisect.bisect_left(starts, gap_end)
            operators = [t for t in tokens[low:high]
                         if not (t.type == tokenize.OP and t.string in ("(", ")"))]
            expected = before.split()
            if ([t.string for t in operators] != expected or
                    any(t.type not in (tokenize.NAME, tokenize.OP) for t in operators) or
                    any(t.end > gap_end for t in operators)):
                continue
            start, end = operators[0].start, operators[-1].end
            # Multiword operators must occupy one physical line. If the range
            # cannot be proven exactly, do not generate a mutation.
            if start[0] != end[0]:
                continue
            before = lines[start[0] - 1][start[1]:end[1]]
        if start is None or end is None or start[0] != end[0]:
            continue
        lineno, col = start
        if lines[lineno - 1][col:end[1]] != before:
            continue
        mutation = Mutation(lineno, col, kind, before, after)
        changed = apply_mutation(source, mutation)
        if changed == source:
            continue
        try:
            # Never report an invalid edit as a test catching a real defect.
            ast.parse(changed)
        except (SyntaxError, ValueError):
            continue
        out.append(mutation)
    return out


def apply_mutation(source: str, mutation: Mutation) -> str:
    lines = _source_lines(source)
    idx = mutation.lineno - 1
    col = mutation.col
    if not (0 <= idx < len(lines) and 0 <= col <= len(lines[idx])):
        return source
    line = lines[idx]
    end = col + len(mutation.before)
    # The generated coordinates point at the exact token. If stale, fail
    # closed rather than searching elsewhere on the line for a matching text.
    if not mutation.before or line[col:end] != mutation.before:
        return source
    lines[idx] = line[:col] + mutation.after + line[end:]
    return "".join(lines)


# --------------------------------------------------------------------------
# the journal, so a killed run cannot corrupt the tree
# --------------------------------------------------------------------------

class Journal(object):
    """Records the original bytes of any file a run is about to modify.

    Written and fsynced BEFORE the modification. A killed run leaves the
    journal behind, and the next run attempts recovery before applying mutations.
    Conflicting bytes are preserved with the journal for manual reconciliation.
    """

    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.real_root = os.path.realpath(self.root)
        self.path = os.path.join(self.root, JOURNAL_NAME)

    @staticmethod
    def _within(root: str, path: str) -> bool:
        try:
            return os.path.normcase(os.path.commonpath([root, path])) == os.path.normcase(root)
        except ValueError:
            # Paths on different Windows drives cannot share a project root.
            return False

    def _validate_path(self, path: str) -> str:
        """Fail closed on paths outside this run's selected project tree."""
        if not isinstance(path, str) or not os.path.isabs(path):
            raise ValueError("journal/source path must be absolute")
        # Old and new CLI journals use normalized absolute source paths. Do
        # not interpret untrusted relative traversal or ambiguous aliases.
        root_drive = os.path.splitdrive(self.root)[0]
        path_drive = os.path.splitdrive(path)[0]
        if os.path.normcase(root_drive) != os.path.normcase(path_drive):
            raise ValueError("journal/source path has a different or missing drive: " + path)
        parts = path.replace(os.altsep, os.sep).split(os.sep) if os.altsep else path.split(os.sep)
        if ".." in parts:
            raise ValueError("journal/source path contains parent traversal: " + path)
        normalized = os.path.abspath(path)
        if (os.path.normcase(normalized) == os.path.normcase(self.root) or
                not self._within(self.root, normalized) or
                os.path.normcase(os.path.realpath(self.root)) != os.path.normcase(self.real_root) or
                not self._within(self.real_root, os.path.realpath(normalized))):
            raise ValueError("journal/source path outside project root: " + path)

        # A symlink (even an internal one) can change its target between
        # verification and restoration. Refuse linked descendants, but allow
        # the user to select the project root itself through a symlink.
        current = normalized
        while os.path.normcase(current) != os.path.normcase(self.root):
            if os.path.islink(current):
                raise ValueError("journal/source path is a symbolic link: " + path)
            current = os.path.dirname(current)
        if os.path.lexists(normalized):
            info = os.stat(normalized)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise ValueError("journal/source path is not an independent regular file: " + path)
        return normalized

    def validate_source_path(self, path: str) -> str:
        path = self._validate_path(path)
        if not path.endswith(".py"):
            raise ValueError("journal/source path is not a Python source file: " + path)
        return path

    def load(self) -> dict:
        self._validate_path(self.path)
        try:
            with io.open(self.path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except FileNotFoundError:
            return {}

    def save(self, data: dict) -> None:
        self._validate_path(self.path)
        # A unique, exclusively created temporary file avoids following a
        # pre-existing .vacuity-journal.json.tmp symlink when staging the journal.
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                             dir=self.root, prefix=JOURNAL_NAME + ".",
                                             suffix=".tmp", delete=False) as fh:
                tmp = fh.name
                json.dump(data, fh, indent=1, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            self._validate_path(self.path)
            os.replace(tmp, self.path)
        finally:
            if tmp is not None and os.path.exists(tmp):
                os.remove(tmp)

    def read_current(self, path: str) -> Optional[bytes]:
        path = self.validate_source_path(path)
        try:
            with io.open(path, "rb") as fh:
                return fh.read()
        except FileNotFoundError:
            return None

    @staticmethod
    def _conflict(path: str) -> ValueError:
        return ValueError("source changed outside this mutation or is missing; "
                          "current file and recovery journal retained: " + path)

    def require_current(self, path: str, expected: bytes) -> None:
        if self.read_current(path) != expected:
            raise self._conflict(path)

    def _write_original(self, path: str, original: bytes) -> None:
        self.validate_source_path(path)
        with io.open(path, "wb") as fh:
            fh.write(original)
            fh.flush()
            os.fsync(fh.fileno())
        if self.read_current(path) != original:
            raise OSError("source restore verification failed: " + path)

    def restore_after_mutation(self, path: str, original: bytes, mutant: bytes) -> None:
        # Even a file changed back to original while tests ran is not evidence
        # that the test process actually evaluated the mutant.
        self.require_current(path, mutant)
        self._write_original(path, original)

    def record(self, path: str, original, expected: Optional[bytes] = None) -> None:
        path = self.validate_source_path(path)
        if isinstance(original, str):
            original = original.encode("utf-8")
        original_hash = hashlib.sha256(original).hexdigest()
        if expected is not None:
            self.require_current(path, original)
        data = self.load()
        if path not in data:
            # Retain the old text-call API; new CLI verification always passes
            # actual original and intended mutant bytes.
            data[path] = {
                "bytes_b64": base64.b64encode(original).decode("ascii"),
                "sha256": original_hash,
            }
        elif data[path].get("sha256") != original_hash:
            raise self._conflict(path)
        elif expected is None:
            return
        elif data[path].get("expected_sha256") is not None:
            raise ValueError("previous mutation is still pending: " + path)
        if expected is not None:
            data[path]["expected_sha256"] = hashlib.sha256(expected).hexdigest()
        self.save(data)

    def add_result(self, path: str, mutation: Mutation,
                   caught: Optional[bool], returncode: Optional[int] = None) -> None:
        """Record a proven result, or caught=None for an inconclusive run."""
        path = self.validate_source_path(path)
        data = self.load()
        if path not in data:
            raise ValueError("recovery journal entry disappeared: " + path)
        entry = data[path]
        if "expected_sha256" in entry:
            current = self.read_current(path)
            if current is None or hashlib.sha256(current).hexdigest() != entry["sha256"]:
                raise self._conflict(path)
            # A completed mutation can no longer authorize replay of its old
            # mutant fingerprint if another editor later changes the source.
            entry["expected_sha256"] = None
        result = {"line": mutation.lineno, "kind": mutation.kind,
                  "before": mutation.before, "after": mutation.after,
                  "caught": caught}
        if returncode is not None:
            result["returncode"] = returncode
        entry.setdefault("results", []).append(result)
        self.save(data)

    def clear(self) -> None:
        self._validate_path(self.path)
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
        seen = set()
        for path, entry in data.items():
            path = self.validate_source_path(path)
            canonical = os.path.normcase(path)
            if canonical in seen:
                raise ValueError("duplicate journal/source path: " + path)
            seen.add(canonical)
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
            guarded = "expected_sha256" in entry
            expected = entry.get("expected_sha256")
            if (guarded and expected is not None and
                    (not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected))):
                raise ValueError("invalid journal mutant checksum: " + path)
            validated.append((path, original, "bytes_b64" not in entry,
                              guarded, expected))

        # Check all current files for conflicts before restoring any of them.
        # Old entries do not carry the mutant's hash and retain their legacy
        # recovery behavior; they cannot distinguish an external edit.
        pending = []
        for path, original, legacy, guarded, expected in validated:
            current = self.read_current(path)
            if guarded and current != original:
                if (current is None or expected is None or
                        hashlib.sha256(current).hexdigest() != expected):
                    raise self._conflict(path)
            if legacy and current is not None:
                if current.replace(b"\r\n", b"\n").replace(b"\r", b"\n") == original:
                    continue
            if current != original:
                pending.append((path, original, current))

        restored = []
        for path, original, prior in pending:
            if self.read_current(path) != prior:
                raise self._conflict(path)
            self._write_original(path, original)
            restored.append(path)
        if data:
            self.clear()
        return restored


class ProjectLockError(ValueError):
    """The selected project cannot be exclusively verified."""


class ProjectLock:
    """Non-blocking OS lock for one selected project root.

    The lock file is stable and deliberately never unlinked. Removing a
    pathname while another process holds its inode could let a third verifier
    acquire a different lock. The OS releases the lock when its descriptor is
    closed, including on process exit, so a stale empty file is harmless.
    """

    def __init__(self, journal: Journal):
        self.journal = journal
        self.path = os.path.join(journal.root, LOCK_NAME)
        self.fd = None

    def _check_identity(self, fd: int) -> None:
        self.journal._validate_path(self.path)
        opened = os.fstat(fd)
        current = os.stat(self.path, follow_symlinks=False)
        if (not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(current.st_mode) or
                opened.st_nlink != 1 or current.st_nlink != 1 or not opened.st_ino or
                not os.path.samestat(opened, current)):
            raise ValueError("lock file is not a stable independent regular file")

    @staticmethod
    def _acquire(fd: int) -> None:
        if os.name == "posix":
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        elif os.name == "nt":
            import msvcrt
            # CRT byte-range locks begin at the current offset and can extend
            # beyond EOF, so an empty persistent lock file need not be written.
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            raise ValueError("OS file locking is unsupported on " + os.name)

    def __enter__(self):
        if self.fd is not None:
            raise ProjectLockError("project lock is already held by this context")
        fd = None
        try:
            self.journal._validate_path(self.path)
            flags = os.O_RDWR | os.O_CREAT
            flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            flags |= getattr(os, "O_BINARY", 0)
            fd = os.open(self.path, flags, 0o600)
            os.set_inheritable(fd, False)
            self._check_identity(fd)
            self._acquire(fd)
            self._check_identity(fd)
        except BaseException as exc:
            if fd is not None:
                os.close(fd)
            if isinstance(exc, (OSError, ValueError, ImportError, AttributeError)):
                raise ProjectLockError(
                    "cannot acquire project lock (another verify may be running, "
                    "or locking is unavailable): %s: %s" % (self.path, exc)
                ) from exc
            raise
        self.fd = fd
        return self

    def __exit__(self, exc_type, exc, tb):
        fd, self.fd = self.fd, None
        if fd is not None:
            # Closing the non-inherited descriptor releases the OS lock.
            # Never unlink the lock file, even on an exception.
            os.close(fd)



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


def _terminate_and_wait(proc: subprocess.Popen) -> None:
    """Stop and reap only the direct child we launched, before source recovery.

    A second Ctrl-C during cleanup must not let that child continue running
    against restored sources. Even if signalling fails, wait for the direct
    child to finish before returning to the mutation's restoration path.
    This does not terminate arbitrary descendant processes.
    """
    try:
        while True:
            try:
                if proc.poll() is None:
                    proc.kill()
                break
            except ProcessLookupError:
                # The child exited between polling and signalling.
                break
            except KeyboardInterrupt:
                continue
    finally:
        while True:
            try:
                proc.wait()
                break
            except KeyboardInterrupt:
                continue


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
                    _terminate_and_wait(proc)
                    code = 124
                except BaseException:
                    # On Ctrl-C or another wait failure, do not remove the
                    # cache, restore source, or release the project lock while
                    # our own pytest process is still executing.
                    _terminate_and_wait(proc)
                    raise
        with io.open(tmp.name, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
    return TestResult(code, time.time() - started, text)


def target_path(root: str, target: str) -> str:
    """The filesystem component of a pytest path or node ID."""
    return os.path.abspath(os.path.join(root, target.split("::", 1)[0]))


def _selected_tests(root: str, target: str, paths: Sequence[str]) -> Optional[Set[str]]:
    from .astscan import _looks_like_test_file
    selected = target_path(root, target)
    if not Journal._within(root, selected):
        return None
    known = {os.path.normcase(p): p for p in paths}
    if os.path.isfile(selected):
        selected_file = known.get(os.path.normcase(selected))
        if selected_file is None:
            return None
        seeds = {selected_file}
        directory = os.path.dirname(selected)
    elif os.path.isdir(selected):
        seeds = {p for p in paths if Journal._within(selected, p) and
                 _looks_like_test_file(os.path.basename(p))}
        # A custom pytest collector may collect names we do not recognize.
        if not any(os.path.basename(p) != "conftest.py" for p in seeds):
            return None
        directory = selected
    else:
        return None
    # Pytest loads conftest.py in ancestors of the selected test path, not
    # arbitrary test files in sibling directories.
    while Journal._within(root, directory):
        conftest = known.get(os.path.normcase(os.path.join(directory, "conftest.py")))
        if conftest is not None:
            seeds.add(conftest)
        if os.path.normcase(directory) == os.path.normcase(root):
            break
        directory = os.path.dirname(directory)
    return seeds


def reachable_test_sources(root: str, target: str, paths: Sequence[str],
                           validate_path) -> Optional[Set[str]]:
    """Conservative static local-import closure from the chosen pytest target.

    This is not a runtime coverage map. Follow absolute and relative AST imports,
    package initializers, re-exports and literal dynamic imports. Unknown target
    paths, unreadable modules or recognizable unresolved dynamic loading return
    None; the CLI then does not prune candidate sources. No pytest plugin or
    modification of the test invocation is required.
    """
    seeds = _selected_tests(root, target, paths)
    if not seeds:
        return None

    aliases: Dict[str, Set[str]] = {}
    packages: Dict[str, List[str]] = {}
    root_name = os.path.basename(root)
    # When the selected root is itself an importable package, preserve that
    # context as well as conventional repository/src-layout suffix aliases.
    root_package = (root_name.isidentifier() and any(
        os.path.normcase(p) == os.path.normcase(os.path.join(root, "__init__.py"))
        for p in paths))
    for path in paths:
        parts = os.path.relpath(path, root).split(os.sep)
        parts[-1] = os.path.splitext(parts[-1])[0]
        package = parts[:-1]
        module = package if parts[-1] == "__init__" else parts
        packages[path] = ([root_name] + package) if root_package else package
        if root_package:
            module = [root_name] + module
        # Suffix aliases cover src/package/module.py and pytest's common
        # test-directory import paths. Ambiguous local names are all retained.
        for i in range(len(module)):
            aliases.setdefault(".".join(module[i:]), set()).add(path)

    pending = list(seeds)
    seen: Set[str] = set()

    def add_import(name):
        if not name:
            return
        parts = name.split(".")
        # Importing pkg.mod also executes pkg/__init__.py when present.
        for i in range(1, len(parts) + 1):
            pending.extend(aliases.get(".".join(parts[:i]), ()))

    def literal_string(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return None

    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        try:
            validate_path(path)
            _, source, _ = read_source(path)
            tree = ast.parse(source)
        except (OSError, SyntaxError, LookupError, ValueError):
            return None
        dynamic_names = {"__import__": "builtin", "import_module": "importlib"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "importlib":
                dynamic_names.update({a.asname or a.name: "importlib" for a in node.names
                                      if a.name == "import_module"})
            if isinstance(node, ast.ImportFrom) and node.module == "builtins":
                dynamic_names.update({a.asname or a.name: "builtin" for a in node.names
                                      if a.name == "__import__"})

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    add_import(alias.name)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    package = packages[path]
                    if node.level > len(package):
                        return None
                    prefix = package[:len(package) - node.level + 1]
                    base = ".".join(prefix + ([base] if base else []))
                add_import(base)
                for alias in node.names:
                    if alias.name != "*":
                        add_import(base + "." + alias.name if base else alias.name)
            elif isinstance(node, ast.Call):
                func = node.func
                name = (func.id if isinstance(func, ast.Name) else
                        func.attr if isinstance(func, ast.Attribute) else "")
                if name in dynamic_names:
                    if (dynamic_names[name] == "builtin" and
                            (len(node.args) > 1 or any(kw.arg != "name" for kw in node.keywords))):
                        # __import__ can load additional fromlist modules or use
                        # a relative level/globals; these are not assumed static.
                        return None
                    arg = node.args[0] if node.args else next(
                        (kw.value for kw in node.keywords if kw.arg == "name"), None)
                    module = literal_string(arg)
                    if not module:
                        return None
                    if module.startswith("."):
                        # For import_module('.mod', 'pkg'), both operands must
                        # be literal. Other computed package contexts are unknown.
                        package_arg = node.args[1] if len(node.args) > 1 else next(
                            (kw.value for kw in node.keywords if kw.arg == "package"), None)
                        package = literal_string(package_arg)
                        level = len(module) - len(module.lstrip("."))
                        if not package or level > len(package.split(".")):
                            return None
                        prefix = package.split(".")[:len(package.split(".")) - level + 1]
                        module = ".".join(prefix + ([module[level:]] if module[level:] else []))
                    add_import(module)
                elif name in ("exec", "eval", "run_module", "run_path",
                              "spec_from_file_location"):
                    return None
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(t, ast.Name) and t.id == "pytest_plugins" for t in targets):
                    try:
                        plugins = ast.literal_eval(node.value)
                    except (SyntaxError, ValueError, TypeError):
                        return None
                    if isinstance(plugins, str):
                        plugins = [plugins]
                    if not isinstance(plugins, (list, tuple)) or not all(
                            isinstance(plugin, str) for plugin in plugins):
                        return None
                    for plugin in plugins:
                        add_import(plugin)
    return seen


def tests_import_module(root: str, module_path: str,
                        test_dirs=("tests", "test")) -> Optional[bool]:
    """Compatibility helper for conventional test directories.

    The CLI computes the graph once for the actual selected target instead.
    """
    from .astscan import DEFAULT_EXCLUDE
    root = os.path.abspath(root)
    module_path = os.path.abspath(module_path)
    stem = os.path.splitext(os.path.basename(module_path))[0]
    if (not Journal._within(root, module_path) or
            stem in ("__init__", "__main__", "conftest", "setup", "noxfile") or
            stem.startswith("test_") or stem.endswith("_test")):
        return None
    paths = []
    for directory, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in DEFAULT_EXCLUDE]
        paths.extend(os.path.join(directory, name) for name in files if name.endswith(".py"))
    reachable: Set[str] = set()
    found = False
    for target in test_dirs:
        if not os.path.exists(target_path(root, target)):
            continue
        found = True
        result = reachable_test_sources(root, target, paths, Journal(root).validate_source_path)
        if result is None:
            return None
        reachable.update(result)
    return module_path in reachable if found else None


def pytest_available(python: Optional[str] = None) -> bool:
    python = python or sys.executable
    try:
        p = subprocess.run([python, "-c", "import pytest"],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
        return p.returncode == 0
    except Exception:
        return False
