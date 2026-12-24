"""Steps that write to one file take turns.

Branches of a flow run at the same time, and several may end in a step that
adds to the same file. Each looks at what is there and writes the rest, so
two at once write over each other's rows, or save a workbook without the
other's sheet, and both say that all went well.
"""
from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from typing import Iterator

_files: dict[str, threading.Lock] = {}


@contextmanager
def alone_with(path: "str | os.PathLike", ctx) -> Iterator[None]:
    """No other step has its turn with this file meanwhile. Whoever waits for
    one can still be stopped."""
    name = os.path.normcase(os.path.realpath(path))
    # Windows leaves this on where another step makes the file just now
    name = name.replace("\\\\?\\unc\\", "\\\\").removeprefix("\\\\?\\")
    turn = _files.setdefault(name, threading.Lock())
    while not turn.acquire(timeout=0.1):
        ctx.check_cancelled()
    try:
        yield
    finally:
        turn.release()
