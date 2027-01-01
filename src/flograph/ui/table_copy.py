"""Copying cells out of a table: which cells, as what, and onto the clipboard.

A copy goes on the clipboard twice, as tab-separated text for an editor and
as a table for Excel. The values are the real ones and not what the cells
show: a table rounds for reading, and those figures in a spreadsheet would be
other figures.

`Cells` is what is to be copied, worked out in a moment on the window's thread.
It holds on to the frame, not to the table or its model, so `build` can read it
on a thread of its own, and a copy is what was selected when it was asked for
whatever happens to the table meanwhile. A big one is made there, with a note
over the table (`CopyJob`).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import QAbstractItemView, QMessageBox, QTableView
from shiboken6 import isValid

from .spreadsheet.clipboard import (
    as_codes, block_to_tsv, cell_html, is_long, is_plain, is_whole)

#: A copy of more cells than this is made on a thread of its own.
AT_ONCE = 100_000
#: More than this is asked about first: it takes seconds and hundreds of
#: megabytes, and nobody means to do it by mistake.
ASK_ABOVE = 1_000_000
#: How many cells are made at a time.
SLICE = 10_000
#: A thread at work and the window take turns at running Python, and a table
#: being drawn needs a thousand of them. So after so many seconds of work the
#: thread leaves the window to itself for a moment.
WORK_S, REST_S = 0.015, 0.010
#: A copy of up to so many cells, without headings, needs no words.
A_FEW = 100
#: How long the status line says what was copied.
SAID_MS = 6000
#: On Copy Table, in the menus of a card and of a tile.
COPY_TABLE_TIP = ("Put the whole table on the clipboard with its column "
                  "names, to paste into Excel or another app")


# ------------------------------------------------------------ what is copied

@dataclass
class Column:
    heading: str
    #: its cells: a pandas Series, or a list of texts; None for a column that
    #: has something to say only in the rows the table adds
    values: Any
    #: what a row the table adds (table_totals.Special) says here
    added: Callable = lambda special: None
    #: which of the rows are copied, as a bool array; None for all of them
    picked: Any = None


@dataclass
class Cells:
    """A rectangle of cells to copy, whose blanks are what was not picked."""
    columns: list[Column]
    height: int
    #: where each row is in the columns' values, or -(i + 1) for the i-th of
    #: `specials`; None for every row there is, as it comes
    rows: Any = None
    specials: list = field(default_factory=list)
    #: the first so many columns are row labels
    labels: int = 0
    with_headings: bool = True
    #: a click to filter selects what it matches in the rows the table has
    #: loaded, and there are more
    loaded_only: bool = False
    #: the headings of columns whose numbers had to go as text, once `build`
    #: has been over them
    numbers_as_text: list = field(default_factory=list)
    #: the objects these were read from, and which of their cells they are
    source: tuple = ()
    asked: tuple = ()

    def __len__(self) -> int:
        return self.height * len(self.columns)

    def same_as(self, other: "Cells") -> bool:
        return (bool(self.source) and self.asked == other.asked
                and self.with_headings == other.with_headings
                and len(self.source) == len(other.source)
                and all(a is b for a, b in zip(self.source, other.source)))

    def read(self, column: Column, start: int, stop: int) -> tuple:
        """(texts, the ones that are text in the table) of some rows. The
        second is a list only where a column has both."""
        values = column.values
        if isinstance(values, list):
            texts, held = values[start:stop], True
        elif self.rows is None:
            texts, held = _read(values.iloc[start:stop])
        else:
            rows = self.rows[start:stop]
            own = rows >= 0
            texts, held = (([""] * own.sum(), False) if values is None
                           else _read(values.iloc[rows[own]]))
            if not own.all():
                texts = iter(texts)
                held = iter(held if isinstance(held, list)
                            else [held] * own.sum())
                every = [(next(texts), next(held)) if row >= 0
                         else _added(column, self.specials[-row - 1])
                         for row in rows.tolist()]
                texts, held = map(list, zip(*every))
        if column.picked is not None:
            picked = column.picked[start:stop].tolist()
            texts = [t if p else "" for t, p in zip(texts, picked)]
        return texts, held


def as_text(value) -> str:
    """One value as a copy holds it, in full."""
    if value is None or isinstance(value, float) and value != value:
        return ""
    # float() first: numpy's own are floats whose repr is "np.float64(1.5)"
    return repr(float(value)) if isinstance(value, float) else str(value)


def _added(column: Column, special) -> tuple:
    value = column.added(special)
    return as_text(value), isinstance(value, str)


def _numpy_kind(values) -> str:
    """The letter of a column's numpy type, "" for any other column."""
    import numpy as np
    dtype = getattr(values, "dtype", None)
    return dtype.kind if isinstance(dtype, np.dtype) else ""


def _read(series) -> tuple:
    """`Cells.read` of part of a column."""
    kind = _numpy_kind(series) or "O"
    if kind in "iub":
        return [str(v) for v in series.tolist()], False
    if series.dtype == "float64":
        return ["" if v != v else repr(v) for v in series.tolist()], False
    # numpy's own scalars where there are any: a 32-bit 0.1 is 0.1 and not
    # the 0.10000000149011612 that Python makes of it
    values = list(series.to_numpy() if kind == "f" else series.array)
    blank = series.isna().tolist()
    texts = ["" if b else v if isinstance(v, str) else as_text(v)
             for v, b in zip(values, blank)]
    held = [b or isinstance(v, str) for v, b in zip(values, blank)]
    return texts, True if all(held) else held


def _apart(texts: list, held) -> tuple:
    """(the text, the numbers), each only once."""
    if isinstance(held, list):
        return ({t for t, h in zip(texts, held) if h},
                {t for t, h in zip(texts, held) if not h})
    return (set(texts), ()) if held else ((), texts)


def _kept_as_text(cells: Cells, column: Column, rows: list,
                  stopped: Callable[[], bool]) -> tuple:
    """(its text, its whole numbers): what of a column a spreadsheet has to be
    told to leave as it is. It rounds a number of 17 digits; for text see
    `as_codes`."""
    text = long = plain = False
    if not cells.specials and (_numpy_kind(column.values) or "O") in "fbmM":
        return text, long
    for start, stop in rows:
        words, numbers = _apart(*cells.read(column, start, stop))
        codes, figures = as_codes(words)
        text, plain = text or codes, plain or figures
        long = long or any(map(is_long, numbers))
        if text and long and plain or stopped():
            break
    if text and plain:
        cells.numbers_as_text.append(column.heading)
    return text, long


def _drawn(texts: list, held, text: bool, long: bool) -> list:
    """The cells of part of a column for Excel. A text that is there many
    times is put together once."""
    if held is False:
        return [cell_html(t, long and is_whole(t)) for t in texts] if long \
            else [f"<td>{t}</td>" for t in texts]
    words, numbers = _apart(texts, held)
    words = {t: cell_html(t, text and bool(t)) for t in words}
    if held is True:
        return [words[t] for t in texts]
    numbers = {t: cell_html(t, long and is_whole(t)) for t in numbers}
    return [(words if h else numbers)[t] for t, h in zip(texts, held)]


def build(cells: Cells, stopped: Callable[[], bool] = lambda: False
          ) -> Optional[tuple[str, str]]:
    """The copy as text and as a table, or None if it was stopped. Made of a
    few rows at a time, with `stopped` asked in between."""
    cells.numbers_as_text.clear()
    step = max(1, SLICE // len(cells.columns))
    rows = [(start, min(start + step, cells.height))
            for start in range(0, cells.height, step)]
    kept = [_kept_as_text(cells, column, rows, stopped)
            for column in cells.columns]
    plain, rich = [], []
    if cells.with_headings:
        headings = [column.heading for column in cells.columns]
        plain.append(block_to_tsv([headings]))
        rich.append("<tr>" + "".join(
            cell_html(h, bool(h) and not is_plain(h)) for h in headings)
            + "</tr>")
    for start, stop in rows:
        if stopped():
            return None
        across = [cells.read(column, start, stop) for column in cells.columns]
        plain.append(block_to_tsv(list(zip(*(texts for texts, _ in across)))))
        drawn = [_drawn(*read, *how) for read, how in zip(across, kept)]
        rich.append("".join([f"<tr>{''.join(row)}</tr>"
                             for row in zip(*drawn)]))
    return "\n".join(plain), f"<table>{''.join(rich)}</table>"


# ------------------------------------------------------------ which cells

def cell_text(index) -> str:
    """One cell of a model that has no frame to read it from."""
    value = index.data(Qt.EditRole)
    if value is None:
        value = index.data(Qt.DisplayRole)
    return "" if value is None else str(value)


def joined(spans: Iterable[tuple]) -> tuple:
    """The same rows in as few spans as they can be said in."""
    found: list = []
    for top, bottom in sorted(spans):
        if found and top <= found[-1][1] + 1:
            found[-1] = (found[-1][0], max(bottom, found[-1][1]))
        else:
            found.append((top, bottom))
    return tuple(found)


def selected_spans(view) -> dict[int, tuple]:
    """{column: ((first row, last row), …)} of the selected cells. From the
    ranges the selection is made of: asking for each cell of it is what made
    a big copy take ten seconds."""
    selection = view.selectionModel()
    if selection is None:
        return {}
    spans: dict[int, list] = {}
    for part in selection.selection():
        for col in range(part.left(), part.right() + 1):
            spans.setdefault(col, []).append((part.top(), part.bottom()))
    return {col: joined(spans[col]) for col in sorted(spans)}


def _labels_shown(view) -> bool:
    return not view.verticalHeader().isHidden()


def selected_cells(view, with_headings: bool = False) -> Optional[Cells]:
    """The selected cells of a table, or None if there are none.

    A gappy selection is closed up to the rows and columns that were picked,
    as in a spreadsheet: rows 1 and 4 come out next to each other, and cells
    of theirs that were not picked are blank.

    A column selected from top to bottom is a whole column. It goes with its
    heading, and with the rows the table has not loaded yet, as nobody can
    see that they are missing."""
    import numpy as np
    model, spans = view.model(), selected_spans(view)
    if not spans:
        return None
    count = model.rowCount()
    whole = [col for col, rows in spans.items() if rows == ((0, count - 1),)]
    if count == 1 and (len(whole) < model.columnCount() or len(whole) == 1):
        whole = []          # in a table of one row a cell is only a cell
    everything = len(whole) == model.columnCount()
    loaded_only = not everything and _found_by_a_click(view)
    every = ((0, count - 1),) if whole else joined(
        [span for rows in spans.values() for span in rows])
    rows = None if whole and not loaded_only else np.concatenate(
        [np.arange(first, last + 1) for first, last in every])
    if hasattr(model, "cells_to_copy"):
        cells = model.cells_to_copy(
            list(spans), rows, labels=everything and _labels_shown(view))
    else:
        cells = _read_through(
            model, list(spans), range(count) if rows is None else rows)
    masks: dict = {every: None}
    for column, picked in zip(cells.columns[cells.labels:], spans.values()):
        if picked not in masks:
            mask = masks[picked] = np.zeros(cells.height, dtype=bool)
            for first, last in picked:
                if rows is not None:
                    first, last = np.searchsorted(rows, (first, last))
                mask[first:last + 1] = True
        column.picked = masks[picked]
    cells.with_headings = with_headings or bool(whole)
    cells.loaded_only = loaded_only
    cells.asked = tuple(spans.items()), cells.labels
    return cells


def _found_by_a_click(view) -> bool:
    """Is what is selected the cells that match a click to filter, with more
    rows to load that may match it too?"""
    if not getattr(view, "shows_picks", bool)():
        return False
    from flograph.core.table_picks import parse_picks
    return view.model().canFetchMore() \
        and not parse_picks(view.picks_text()).columns


def whole_table(view) -> Optional[Cells]:
    """All of a table, with its headings, or None if there is none."""
    model = view.model()
    if model is None or not model.columnCount():
        return None
    if hasattr(model, "table_to_copy"):
        return model.table_to_copy(labels=_labels_shown(view))
    return _read_through(model, range(model.columnCount()),
                         range(model.rowCount()))


def _read_through(model, columns, rows) -> Cells:
    """Cells of a model that has no frame to read them from."""
    return Cells(
        [Column(str(model.headerData(col, Qt.Horizontal) or ""),
                [cell_text(model.index(int(row), col)) for row in rows])
         for col in columns], len(rows))


# -------------------------------------------------------------- saying so

def main_window(widget):
    """The one a table is in, wherever that is: on a card, whose window is not
    a real one, or in a window of its own. None if it is in none."""
    from .spreadsheet.menus import real_window
    window = real_window(widget)
    while window is not None and not hasattr(window, "show_status"):
        window = window.parentWidget()
    return window


def say(widget, text: str) -> None:
    """On the main window's status line."""
    window = main_window(widget) if isValid(widget) else None
    if window is not None:
        window.show_status(text, SAID_MS)


def as_text_note(headings: list) -> str:
    """That the numbers in these columns went as text, which adds up to
    nothing in a spreadsheet; "" for no columns."""
    if not headings:
        return ""
    names = [f'"{name}"' if name else "a column without a name"
             for name in headings]
    rest = len(names) - 3
    if rest > 1:
        names[3:] = [f"{rest} other columns"]
    listed = " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
    return (f" The numbers in {listed} went as text, because of codes or "
            "other text among them.")


def _many(count: int, what: str) -> str:
    return f"{count:,} {what}{'' if count == 1 else 's'}"


def _size(cells: Cells) -> str:
    return (f"{_many(cells.height, 'row')} and "
            f"{_many(len(cells.columns) - cells.labels, 'column')}")


def _copied(cells: Cells) -> str:
    if not cells.height:
        return "Copied the headings: the table has no rows."
    along = (["headings"] if cells.with_headings else []) \
        + (["row labels"] if cells.labels else [])
    return f"Copied {_size(cells)}" + (
        f", with their {' and '.join(along)}." if along else ".") + (
        " The table has more rows to load, further down."
        if cells.loaded_only else "") + as_text_note(cells.numbers_as_text)


# ---------------------------------------------------------- the clipboard

def put_on_clipboard(plain: str, rich: str) -> bool:
    """Both at once. False when there is no clipboard."""
    clipboard = QGuiApplication.clipboard()
    if clipboard is None:
        return False
    data = QMimeData()
    data.setText(plain)
    data.setHtml(rich)
    clipboard.setMimeData(data)
    return True


def holds_cells(data: Optional[QMimeData]) -> bool:
    """Is it cells that were copied, here or in a spreadsheet?"""
    return data is not None and data.hasText() and (
        "\t" in data.text() or "<table" in data.html().lower())


def resting(stopped: Callable[[], bool]) -> Callable[[], bool]:
    """`stopped`, for a thread that asks it over and over: it rests a moment
    then, when it has worked long enough."""
    rested = 0.0

    def asked() -> bool:
        nonlocal rested
        if time.perf_counter() - rested > WORK_S:
            time.sleep(REST_S)
            rested = time.perf_counter()
        return stopped()
    return asked


class CopyJob:
    """A copy too big to wait for, made on a thread of its own.

    It is put on the clipboard only if nothing has been copied since, here or
    in another program: the last copy asked for is the one that counts."""

    #: the last one asked for, until it or anything after it is copied
    latest: "Optional[CopyJob]" = None

    def __init__(self, view, cells: Cells, after: str) -> None:
        from .report.layout_job import LayoutJob
        self.view, self.cells, self.after = view, cells, after
        #: where to say how it went: the table may be gone by then
        self.window = main_window(view) or view
        self.note = f"Copying {len(cells):,} cells…"
        self.overtaken = False
        CopyJob.latest = self

        # Only the latest: a later big copy has its own note and its own last
        # word, and the one it took over from says nothing. A function of this
        # copy's own and not a method: PySide watches the object a method
        # belongs to, and this one may be freed on the copy's thread
        # (flograph issue #225).
        def overtake() -> None:
            if CopyJob.latest is not None:
                CopyJob.latest.overtaken = True
        self._overtake = overtake
        QGuiApplication.clipboard().dataChanged.connect(overtake)
        LayoutJob(0, cells, self._work, self._done).start()

    def is_over(self) -> bool:
        return self.overtaken or CopyJob.latest is not self

    def _work(self, cells: Cells):
        return build(cells, resting(self.is_over))

    def _done(self, job) -> None:
        made, error = job.result, job.error
        job.release()
        QGuiApplication.clipboard().dataChanged.disconnect(self._overtake)
        over = self.is_over()
        if CopyJob.latest is self:
            CopyJob.latest = None
        if isValid(self.view):
            _show_note(self.view)
        if self.overtaken:
            say(self.window, f"The copy of {_size(self.cells)} was dropped: "
                             "something else was copied before it was ready.")
        elif over:
            pass                # a later big copy speaks for itself
        elif error is not None:
            say(self.window, "Nothing copied: " + (
                "there is not enough memory for so many cells. Select fewer "
                "columns or rows, or write the table to a file."
                if isinstance(error, MemoryError) else str(error)))
        elif put_on_clipboard(*made):
            say(self.window, _copied(self.cells) + self.after)


def being_copied(view) -> Optional[CopyJob]:
    """The big copy from this table that is still being made."""
    job = CopyJob.latest
    return job if job is not None and job.view is view \
        and not job.overtaken else None


def _show_note(view) -> None:
    if hasattr(view, "say_what_goes_on"):
        view.say_what_goes_on()


def copy_cells(view, cells: Optional[Cells], after: str = "") -> bool:
    """Copy them, saying so for more than a few. `after` is added to that.
    False when there was nothing to copy, or it was not wanted after all."""
    if cells is None or not cells.columns:
        say(view, "Nothing copied: there is no table here yet.")
        return False
    if len(cells) > AT_ONCE:
        job = being_copied(view)
        if job is not None and job.cells.same_as(cells):
            return True                         # the key is held down
        if len(cells) > ASK_ABOVE and not go_ahead(view, cells):
            return False
        CopyJob(view, cells, after)
        _show_note(view)
        return True
    if not put_on_clipboard(*build(cells)):
        return False
    if CopyJob.latest is not None:      # some systems say so only later
        CopyJob.latest.overtaken = True
    if cells.with_headings or cells.loaded_only or cells.numbers_as_text \
            or len(cells) > A_FEW:
        say(view, _copied(cells) + after)
    return True


def go_ahead(view, cells: Cells) -> bool:
    from .spreadsheet.menus import real_window
    return QMessageBox.question(
        real_window(view), "Copy Cells",
        f"That is {len(cells):,} cells: {_size(cells)}. Copying them may "
        "take a moment and use a lot of memory.\n\nCopy anyway?",
        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes


# --------------------------------------------- the tables that Qt made whole

def copy_on_ctrl_c(view: QAbstractItemView) -> None:
    """Ctrl+C in one of Qt's own tables copies all that is selected, and in a
    tree the row that is. Left to itself Qt copies one cell of it."""
    shortcut = QShortcut(QKeySequence(QKeySequence.Copy), view,
                         context=Qt.WidgetShortcut)
    shortcut.activated.connect(lambda: _copy_listed(view))


def _copy_listed(view: QAbstractItemView) -> None:
    if not view.selectionModel().hasSelection():
        return
    copy_cells(view, selected_cells(view) if isinstance(view, QTableView)
               else Cells([Column("", [cell_text(index)])
                           for index in view.selectedIndexes()], 1,
                          with_headings=False))
