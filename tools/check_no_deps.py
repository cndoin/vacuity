"""
Refuse any non-stdlib import.

`vacuity scan` promises to work with no dependencies, including on a machine with
no network and an empty site-packages. That is the whole reason it can be run in an
editor on every save. A single `import requests` added for convenience would break
that promise and nothing else in CI would notice.

`vacuity verify` DOES need pytest, but it is imported lazily inside the function
that uses it and guarded by availability detection, so this check allows the name
without allowing it to be a hard requirement at import time.
"""

from __future__ import annotations

import ast
import os
import sys

ALLOWED = frozenset([
    # stdlib modules this package actually uses
    "__future__", "argparse", "ast", "base64", "binascii", "bisect", "codecs", "enum", "fcntl", "hashlib", "io", "json", "msvcrt", "os",
    "re", "shutil", "stat", "subprocess", "sys", "tempfile", "time", "tokenize", "typing",
    "pathlib", "collections", "copy", "dataclasses", "inspect", "textwrap", "traceback",
])

# pytest is allowed as a *name* only inside a function body or behind an
# availability check; it must never be importable-at-module-scope from the
# package.
OPTIONAL = frozenset(["pytest"])

PACKAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "vacuity")


def check_file(path):
    problems = []
    with open(path, "r", encoding="utf-8") as fh:
        source = fh.read()
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        return ["%s: syntax error: %s" % (path, exc)]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in ALLOWED:
                    continue
                if root in OPTIONAL and not _inside_function(tree, node):
                    problems.append(
                        "%s:%d top-level import of optional dependency %r"
                        % (path, node.lineno, root))
                    continue
                if root not in OPTIONAL:
                    problems.append("%s:%d imports %r"
                                    % (path, node.lineno, root))
        elif isinstance(node, ast.ImportFrom):
            if node.level:              # relative import, ours
                continue
            root = (node.module or "").split(".")[0]
            if root in ALLOWED:
                continue
            if root in OPTIONAL and not _inside_function(tree, node):
                problems.append(
                    "%s:%d top-level import of optional dependency %r"
                    % (path, node.lineno, root))
                continue
            if root not in OPTIONAL:
                problems.append("%s:%d imports from %r"
                                % (path, node.lineno, root))
    return problems


def _inside_function(tree, target):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for child in ast.walk(node):
                if child is target:
                    return True
    return False


def main():
    if not os.path.isdir(PACKAGE):
        print("package directory not found: " + PACKAGE)
        return 1
    problems = []
    count = 0
    for name in sorted(os.listdir(PACKAGE)):
        if not name.endswith(".py"):
            continue
        count += 1
        problems.extend(check_file(os.path.join(PACKAGE, name)))

    if problems:
        print("non-stdlib imports found:")
        for p in problems:
            print("  " + p)
        return 1

    print("stdlib only: checked %d module(s)" % count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
