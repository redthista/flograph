"""The workbook that Write Excel and Write Excel (Sheets) make.

It is made in memory and takes its place once it is whole. A step that fails or
is stopped leaves the file that was there as it was.
"""
from __future__ import annotations

import io
import os
import re
from contextlib import contextmanager
from typing import Any, Iterator

#: What writes each of them where nobody chose. pandas goes by the name of the
#: file, which it isn't given here, and takes any for an .xlsx.
_ENGINES = {".xlsx": None, ".xlsm": "openpyxl", ".ods": "odf"}

#: Two letters or more: `C://sales` is a folder.
_ADDRESS = re.compile(r"[A-Za-z][A-Za-z0-9+.-]+://")


@contextmanager
def workbook(path: str, ctx, engine: "str | None" = None,
             **how) -> Iterator[Any]:
    """`pd.ExcelWriter` for a step whose turn it is with this file, and with
    pandas' own words for how."""
    import pandas as pd

    from flograph.engine.report_export import put_in_place

    if _ADDRESS.match(path):            # pandas knows how to get there
        with pd.ExcelWriter(path, engine=engine, **how) as writer:
            yield writer
        return
    ending = os.path.splitext(path)[1].lower()
    if ending not in _ENGINES:
        raise ValueError("'Output file' must end in .xlsx, .xlsm or .ods")
    made = io.BytesIO(_until_now(path, how.get("mode") == "a"))
    writer = pd.ExcelWriter(made, engine=engine or _ENGINES[ending], **how)
    writer.check_extension(ending)
    yield writer
    writer.close()
    if said := put_in_place(path, made.getvalue(),
                            stopped=ctx.check_cancelled):
        ctx.log(said)


def _until_now(path: str, wanted: bool) -> bytes:
    """What is in the file, if that is `wanted`. Stops the step before it has
    done all the work, where there is no folder or another program has it."""
    from pandas.io.common import check_parent_directory

    check_parent_directory(path)        # what it says engine.errors knows
    if not os.path.exists(path):
        return b""
    with open(path, "r+b") as file:
        return file.read() if wanted else b""
