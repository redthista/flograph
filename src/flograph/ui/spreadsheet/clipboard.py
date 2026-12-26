"""Clipboard payloads for spreadsheet cells.

Copy puts three formats on the clipboard at once: plain-text TSV of the
computed values (what Excel/Sheets/editors paste), a minimal HTML table
(what Excel prefers for rich paste), and an internal JSON format carrying
the raw cell sources so formulas survive an in-app copy/paste.
"""
from __future__ import annotations

import csv
import html
import io
import json
import re
from typing import Iterable, Optional, Sequence

MIME_CELLS = "application/x-flograph-cells"


def block_to_tsv(rows: list[list[str]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, delimiter="\t", lineterminator="\n")
    writer.writerows(rows)
    text = out.getvalue()
    return text[:-1] if text.endswith("\n") else text


#: A line break Excel keeps inside the cell. A plain <br> starts a new row.
_BREAK = '<br style="mso-data-placement:same-cell;">'


def cell_html(text: str, as_text: bool = False) -> str:
    """One cell for Excel. `as_text` tells it to leave the text alone: it
    makes 7 of 007 and a date of 1-2."""
    shown = html.escape(text)
    if "\n" in shown:
        shown = shown.replace("\r\n", "\n").replace("\n", _BREAK)
    return ("<td style=\"mso-number-format:'\\@'\">" if as_text else "<td>"
            ) + shown + "</td>"


#: A number a spreadsheet takes from text unchanged, if it has no more digits
#: than it keeps: not 007, 1-2 or 1e5.
_PLAIN = re.compile(r"-?(0|[1-9]\d*|[1-9]\d{0,2}(,\d{3})+)(\.\d+)?", re.ASCII)
_DIGITS = 15
#: What a spreadsheet may make something else of: words alone it leaves.
_AT_RISK = re.compile(r"[=+@]|-.|.*\d", re.DOTALL)


def is_plain(text: str) -> bool:
    return (_PLAIN.fullmatch(text) is not None
            and (len(text) <= _DIGITS
                 or sum(c.isdigit() for c in text) <= _DIGITS))


def is_whole(text: str) -> bool:
    return text.lstrip("-").isdigit()


def is_long(text: str) -> bool:
    """A whole number with more digits than a spreadsheet keeps."""
    return len(text) > _DIGITS and is_whole(text) \
        and len(text.lstrip("-")) > _DIGITS


def as_codes(texts: Iterable[str]) -> tuple[bool, bool]:
    """Whether a column's text has to be marked as text for Excel, which makes
    7 of 007, a date of 1-2 and a sum of =1+1, and whether there are plain
    numbers in it, which then go as text too. It is asked of a column at a
    time, or a column of codes would come out half text and half numbers."""
    marked = numbers = False
    for text in texts:
        if not text:
            continue
        if is_plain(text[:-1].rstrip() if text[-1] == "%" else text):
            numbers = True
        elif _AT_RISK.match(text):
            marked = True
    return marked, numbers


def mark_codes(rows: list[list[str]], held: list[list[bool]]
               ) -> tuple[list[list[bool]], list[int]]:
    """Which cells of a block to mark as text, and the columns where that is
    done to plain numbers beside codes. `held` says which cells are text in
    the table, and not a number, a date or a tick. The whole numbers of a
    column are marked where Excel would round one of them."""
    marks = [[False] * len(row) for row in rows]
    numbered = []
    for col in range(len(rows[0]) if rows else 0):
        words = [i for i, row in enumerate(held) if row[col] and rows[i][col]]
        codes, numbers = as_codes(rows[i][col] for i in words)
        if codes:
            for i in words:
                marks[i][col] = True
            if numbers:
                numbered.append(col)
        figures = [i for i, row in enumerate(held) if not row[col]]
        if any(is_long(rows[i][col]) for i in figures):
            for i in figures:
                marks[i][col] = is_whole(rows[i][col])
    return marks, numbered


def block_to_html(rows: list[list[str]], marks=None) -> str:
    """A block of cells for Excel; `marks` as `mark_codes` gives them."""
    marks = marks or [[False] * len(row) for row in rows]
    body = "".join("<tr>" + "".join(map(cell_html, *pair)) + "</tr>"
                   for pair in zip(rows, marks))
    return f"<table>{body}</table>"


#: What `cell_html` writes, and Excel in a class of its own for the cells of
#: a column that is formatted as Text.
_AS_TEXT = r"mso-number-format:\s*(?:[\"']|&quot;)?\\@"
_MARKED = re.compile(_AS_TEXT)
_MARKED_CLASS = re.compile(r"\.([\w-]+)[^{}]*\{[^{}]*" + _AS_TEXT)
_CLASS = re.compile(r"class\s*=\s*[\"']?([\w\s-]+)", re.IGNORECASE)
_TAG = re.compile(r"<(?:(tr)|t[dh])\b([^>]*)>", re.IGNORECASE)


def text_columns(markup: str, block: list[list[str]]) -> list[int]:
    """The columns of a copied block with cells the clipboard marks as text."""
    if "\\@" not in markup:
        return []
    classes = set(_MARKED_CLASS.findall(markup.partition("<table")[0]))
    known: dict[str, bool] = {}         # by the tag: most cells share one
    marks: list[list[bool]] = []
    for row, given in _TAG.findall(markup):
        if row:
            marks.append([])
        elif marks:
            if given not in known:
                own = _CLASS.search(given)
                known[given] = _MARKED.search(given) is not None or bool(
                    own and classes.intersection(own[1].split()))
            marks[-1].append(known[given])
    if [len(row) for row in marks] != [len(row) for row in block]:
        return []
    # a heading is marked whatever is under it, so it only counts as a cell
    # where it can be one: a code, with nothing under it
    return [col for col in range(len(block[0]))
            if any(row[col] for row in marks[1:])
            or marks[0][col] and as_codes([block[0][col]])[0]
            and not any(row[col] for row in block[1:])]


def parse_paste_text(text: str) -> list[list[str]]:
    """TSV from the clipboard into a rectangular block of strings.

    Handles Excel's quirks: CRLF line endings, exactly one trailing
    newline after the block, and quoted cells holding tabs/newlines.
    """
    if not text:
        return []
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.endswith("\n"):
        text = text[:-1]
    rows = [row for row in csv.reader(io.StringIO(text), delimiter="\t")]
    if not rows:
        return []
    width = max(len(row) for row in rows)
    return [row + [""] * (width - len(row)) for row in rows]


def encode_cells(origin: tuple[int, int], rows: list[list[str]],
                 styles=None, places=None, text=()) -> bytes:
    """Internal clipboard format: raw cell sources (formulas intact) plus
    the copy origin, so paste can shift relative references by the move,
    and the cells' own formats when any has one. `places` are the rows and
    the columns the cells were in, for a copy that left out some in between,
    and `text` the columns of the block that are of type Text."""
    data = {"origin": list(origin), "cells": [list(row) for row in rows]}
    if styles and any(fmt for row in styles for fmt in row):
        data["styles"] = [list(row) for row in styles]
    if places is not None:
        data["places"] = [list(each) for each in places]
    if text:
        data["text"] = list(text)
    return json.dumps(data).encode("utf-8")


def decode_places(payload: bytes, cells: Sequence[Sequence],
                  origin: tuple[int, int]) -> tuple[list[int], list[int]]:
    """The rows and the columns that copied `cells` were in."""
    height, width = len(cells), max(map(len, cells))
    try:
        rows, cols = json.loads(bytes(payload).decode("utf-8"))["places"]
        rows, cols = list(map(int, rows)), list(map(int, cols))
        if (len(rows), len(cols)) == (height, width):
            return rows, cols
    except Exception:
        pass
    return (list(range(origin[0], origin[0] + height)),
            list(range(origin[1], origin[1] + width)))


def decode_text_columns(payload: bytes) -> list[int]:
    """The columns of a copied block that are of type Text."""
    try:
        return [int(col) for col in json.loads(
            bytes(payload).decode("utf-8")).get("text", ())]
    except Exception:
        return []


def decode_styles(payload: bytes) -> Optional[list[list[Optional[dict]]]]:
    """The copied cells' formats (None for a plain cell), or None when
    the copy carried none."""
    from flograph.core.sheet.cellfmt import clean
    try:
        data = json.loads(bytes(payload).decode("utf-8"))
        styles = data.get("styles")
        if not isinstance(styles, list):
            return None
        return [[clean(fmt) for fmt in row] for row in styles
                if isinstance(row, list)]
    except Exception:
        return None


def decode_cells(payload: bytes) -> Optional[tuple[tuple[int, int],
                                                   list[list[str]]]]:
    try:
        data = json.loads(bytes(payload).decode("utf-8"))
        row, col = data["origin"]
        cells = data["cells"]
        assert isinstance(cells, list) and cells
        return (int(row), int(col)), [[str(v) for v in row_] for row_ in cells]
    except Exception:
        return None
