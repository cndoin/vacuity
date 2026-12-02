"""Compatibility helper for writing files on Python 3.8+.

`pathlib.Path.write_text(newline=...)` only exists on 3.10+, and using it on 3.8
raises TypeError at runtime rather than at import, so it survives CI on a newer
Python and only breaks on the oldest supported one. This module exists so that
mistake cannot be made twice.
"""

from __future__ import annotations

import io
import os
from typing import Union

PathLike = Union[str, "os.PathLike[str]"]


def write_text(path: PathLike, text: str, newline: str = "\n") -> int:
    """Write text with an explicit newline policy, on any supported Python."""
    with io.open(str(path), "w", encoding="utf-8", newline="") as fh:
        if newline is not None and newline != "":
            text = text.replace("\r\n", "\n").replace("\r", "\n")
            if newline != "\n":
                text = text.replace("\n", newline)
        return fh.write(text)


def read_text(path: PathLike) -> str:
    with io.open(str(path), "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()
