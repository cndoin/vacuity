"""Reporting: text, JSON, and a GitHub Actions annotation format."""

from __future__ import annotations

import json
from typing import Iterable, List, Sequence

from .astscan import Finding, Severity

_COLOUR = {
    Severity.ERROR: "\x1b[31m",
    Severity.WARNING: "\x1b[33m",
    Severity.INFO: "\x1b[36m",
}
_RESET = "\x1b[0m"
_DIM = "\x1b[2m"


def _use_colour(stream) -> bool:
    try:
        return bool(getattr(stream, "isatty", lambda: False)())
    except Exception:
        return False


def counts(findings: Sequence[Finding]) -> dict:
    out = {"ERROR": 0, "WARNING": 0, "INFO": 0}
    for f in findings:
        out[f.severity.name] += 1
    return out


def format_text(findings: Sequence[Finding], stream=None) -> str:
    colour = _use_colour(stream) if stream is not None else False
    lines: List[str] = []
    by_file = {}
    for f in findings:
        by_file.setdefault(f.path, []).append(f)

    for path in sorted(by_file):
        items = sorted(by_file[path], key=lambda f: (f.line, f.col))
        lines.append(path)
        for f in items:
            tag = f.severity.name
            if colour:
                tag = _COLOUR[f.severity] + tag + _RESET
            lines.append("  %s:%d  %-8s %s" % (f.line, f.col, tag, f.message))
            if f.function:
                where = "in %s()" % f.function
                lines.append(("      " + (where if not colour
                                          else _DIM + where + _RESET)))
            if f.hint:
                lines.append("      hint: " + f.hint)
        lines.append("")

    c = counts(findings)
    lines.append("%d finding(s): %d error, %d warning, %d info"
                 % (len(findings), c["ERROR"], c["WARNING"], c["INFO"]))
    return "\n".join(lines)


def format_json(findings: Sequence[Finding]) -> str:
    return json.dumps({
        "version": 1,
        "counts": counts(findings),
        "findings": [f.as_dict() for f in findings],
    }, indent=2, sort_keys=True)


def format_github(findings: Sequence[Finding]) -> str:
    """GitHub Actions workflow-command annotations."""
    out = []
    for f in findings:
        level = {Severity.ERROR: "error", Severity.WARNING: "warning",
                 Severity.INFO: "notice"}[f.severity]
        msg = f.message.replace("%", "%25").replace("\n", "%0A")
        out.append("::%s file=%s,line=%d,col=%d,title=vacuity %s::%s"
                   % (level, f.path, f.line, f.col + 1, f.kind, msg))
    return "\n".join(out)


def worst(findings: Sequence[Finding]):
    if not findings:
        return None
    return max(f.severity for f in findings)
