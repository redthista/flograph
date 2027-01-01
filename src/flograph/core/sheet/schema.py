"""Grid schema for the Table node: typed columns plus string cells.

The persisted form (the node's ``data`` param) is JSON:

    {"version": 2,
     "columns": [{"name": "Price", "type": "number"}, ...],
     "rows": [["1.5", "=A1*2"], ...]}

Cells are always strings — literal entry text or a formula source starting
with ``=``. Computed values are never persisted; they are re-derived from
the sources on every evaluation. :func:`parse_sheet` also accepts the older
v1 shape (``{"columns": ["A"], "rows": [...]}``, plain string column names)
and arbitrary junk, falling back to a minimal empty grid.
"""
from __future__ import annotations

import json
import math
import re
import string
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from .. import dates
from .values import (format_value, is_code, is_label, read_number,
                     wrong_order)

COLUMN_TYPES = ("auto", "text", "number", "integer", "date", "bool")

# This PC's own ways of writing a date (Settings > Table Node), as strptime
# patterns: for what is typed or pasted here, and stored as ISO there and
# then. Never for reading what is stored, or the same flow would work out
# differently on the next PC.
_extra_date_formats: tuple[str, ...] = ()

def set_extra_date_formats(formats) -> None:
    global _extra_date_formats
    _extra_date_formats = tuple(
        str(f).strip() for f in formats if str(f).strip())


def extra_date_formats() -> tuple[str, ...]:
    return _extra_date_formats


# This PC's marks in a number: between the thousands and before the decimals.
# For what is typed or pasted here as well, and for nothing that is stored.
_number_marks: tuple[str, str] = ("", "")


def set_number_marks(thousands: str, decimals: str) -> None:
    global _number_marks
    _number_marks = (thousands, decimals)


def _iso(moment: "Optional[datetime]") -> Optional[str]:
    """YYYY-MM-DD, with the time behind it where there is one."""
    if moment is None:
        return None
    if moment.hour or moment.minute or moment.second:
        return moment.replace(tzinfo=None).isoformat(" ", "seconds")
    return moment.date().isoformat()


def date_cell(text) -> Optional[str]:
    """What a cell of a Date column holds, in ISO, or None when it isn't a
    date: read as the node reads the column (core/dates.py), in the order
    this thread reads dates in."""
    return _iso(dates.moment(text))


def normalize_date(text) -> Optional[str]:
    """`date_cell`, for text in any column. A label (values.is_label) is none
    there: after 2026-04 comes the next month, after 1.10.12 comes 1.10.13."""
    if isinstance(text, str) and is_label(text):
        return None
    return date_cell(text)


def day_cell(text: str, col_type: str) -> str:
    """A cell's text, or the day it is if only a Date column reads one in it:
    12-05-26 and 20260403 are a code and a number anywhere else."""
    if col_type == "date" and (is_code(word := text.strip())
                               or word.isdigit()):
        return date_cell(word) or text
    return text


def typed_date(text: str, copied: bool = False) -> str:
    """What to store when `text` is typed or pasted into a Date column. One
    of this PC's own formats becomes ISO at once, unless it is a cell
    `copied` within flograph, which already means what the grid reads in it.
    So does 20260403, which a formula would take for a number. Anything else
    stays as typed, and is read in the flow's order."""
    word = text.strip()
    for pattern in () if copied else _extra_date_formats:
        try:
            return _iso(datetime.strptime(word, pattern))
        except ValueError:
            continue
    return (date_cell(word) or text) if word.isdigit() else text


def typed_number(text: str) -> str:
    """What to store when `text` is typed or pasted among numbers: 45,000 as
    this PC writes it becomes 45000. What reads as a number already stays, and
    so does what isn't one here, such as 45,00 where a comma goes between the
    thousands."""
    thousands, decimals = _number_marks
    word = text.strip()
    if not decimals or is_formula(text) or read_number(word) is not None:
        return text
    if thousands.isspace():             # a thin one that no key types
        word, thousands = re.sub(r"(?<=\d)\s(?=\d)", " ", word), " "
    groups = (rf"\d{{1,3}}(?:{re.escape(thousands)}\d{{3}})+|"
              if thousands else "")
    if not re.fullmatch(rf"[+-]?(?:{groups}\d+)(?:{re.escape(decimals)}\d+)?",
                        word):
        return text
    if thousands:
        word = word.replace(thousands, "")
    return word.replace(decimals, ".")


_TRUEISH = {"true", "1", "yes", "y", "t"}
_FALSEISH = {"false", "0", "no", "n", "f", ""}


def _finite_float(text: str) -> float:
    """``float(text)`` but ``nan`` / ``inf`` / ``1e999`` count as unparseable.

    A non-finite sort key breaks ``list.sort``'s total ordering and scrambles
    the whole column, so those cells are treated like any other non-number.
    """
    value = read_number(text)
    if value is None or not math.isfinite(value):
        raise ValueError(text)
    return value


def _sort_key(text: str, col_type: str) -> tuple[bool, int, float, str]:
    """Sort key for one cell: ``(present, rank, number, text)``.

    ``present`` is False for blank/unparseable cells (they sort last).
    ``rank`` only matters for ``auto`` columns, where it keeps numbers
    before dates before text.
    """
    if text == "":
        return (False, 0, 0.0, "")

    if col_type in ("number", "integer"):
        try:
            return (True, 0, _finite_float(text), "")
        except ValueError:
            return (False, 0, 0.0, "")
    if col_type == "bool":
        low = text.casefold()
        if low in _TRUEISH:
            return (True, 0, 1.0, "")
        if low in _FALSEISH:
            return (True, 0, 0.0, "")
        return (False, 0, 0.0, "")
    if col_type == "date":
        iso = date_cell(text)
        return (True, 0, 0.0, iso) if iso else (False, 0, 0.0, "")
    if col_type == "text":
        return (True, 0, 0.0, text.casefold())

    # auto: sort each value as whatever it looks like
    try:
        return (True, 0, _finite_float(text), "")
    except ValueError:
        pass
    iso = normalize_date(text)
    if iso:
        return (True, 1, 0.0, iso)
    return (True, 2, 0.0, text.casefold())


def _any_formula(texts: list) -> bool:
    """Has a column of cells a formula? Asked of whole columns at a sort, so
    not cell by cell."""
    return "\0=" in "\0" + "\0".join(texts)


def is_formula(text) -> bool:
    """A cell holds a formula when it starts with "=" (a lone "=" is text)."""
    return isinstance(text, str) and text.startswith("=") and text != "="


def next_column_name(existing: list[str]) -> str:
    """First free single letter, then C1, C2, ... (matches the historic
    behaviour of the canvas card)."""
    for letter in string.ascii_uppercase:
        if letter not in existing:
            return letter
    i = 1
    while f"C{i}" in existing:
        i += 1
    return f"C{i}"


@dataclass
class ColumnSpec:
    name: str
    type: str = "auto"
    width: Optional[int] = None   # editor column width in px; None = default
    # A dropdown list: the cell editor offers these values. ``strict``
    # flags anything else red, like Excel's data validation "Stop"; off, the
    # list is a suggestion and other values are welcome.
    choices: list[str] = field(default_factory=list)
    strict: bool = False
    # How the column's values read (core/sheet/numfmt.py) — display only;
    # None is General. Never changes a value or what flows on.
    format: Optional[dict] = None
    # What the Total Row shows under this column (core/table_totals
    # AGGREGATIONS: "sum", "average", "count", …), or None for nothing.
    total: Optional[str] = None
    # Data validation (core/sheet/validation.py): limits a typed value must
    # keep, whether it may be blank, a hint and an error text. Flags or
    # turns away; never changes a value or what flows on.
    validation: Optional[dict] = None
    # Hidden by the user (right-click ▸ Hide): still there, still sent on,
    # just out of sight in the grid.
    hidden: bool = False
    # Where the dropdown list comes from when it is not typed in:
    # {"input": "in2", "column": "Region"} — a column of a helper table
    # wired into the Table node (core/sheet/choice_sources.py). `choices`
    # then holds the values last read from it, so the list still opens
    # before the helper has run.
    choices_from: Optional[dict] = None


@dataclass
class Sheet:
    columns: list[ColumnSpec] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    # Freeze panes: this many data rows / columns stay put while the rest
    # scrolls. View state, but it belongs to the table, so it is saved.
    freeze_rows: int = 0
    freeze_cols: int = 0
    # Excel's Total Row: a row of totals under the grid. Display only — it
    # is never part of the table the node sends on.
    show_totals: bool = False
    # Notes — Excel's red corner and hover box: (row, col) -> text. Each
    # follows its cell through sorts, moves, inserts and deletes; none is
    # part of what the node sends on.
    notes: dict = field(default_factory=dict)
    # Each cell's own look (core/sheet/cellfmt.py): (row, col) -> {"b":
    # True, "fill": "#fde68a", …}. Follows its cell like a note; display
    # only.
    styles: dict = field(default_factory=dict)
    # Grouped rows (core/sheet/outline.py): Excel's outline. The groups
    # are saved; whether each is folded is view state and is not.
    groups: list = field(default_factory=list)
    # Rows hidden by the user (right-click ▸ Hide). Like a hidden column,
    # only out of sight: the rows still go down the flow.
    hidden_rows: set = field(default_factory=set)
    # Rows the user made taller or shorter (drag the row border, Row
    # Height…): row -> pixels. Others are the usual height, or tall enough
    # for their wrapped text.
    row_heights: dict = field(default_factory=dict)
    # Defined names (core/sheet/names.py): name -> absolute reference, so
    # a formula can say =SUM(Sales). Unlike the look of the sheet, a name
    # changes what formulas work out.
    names: dict = field(default_factory=dict)
    # The columns that came in from the node's input when this sheet was
    # last edited, which tells them from the user's own ones: the input may
    # have others by now (engine.merge_linked_sheet). Empty for one that was
    # edited without an input, and None where it isn't known.
    wired: Optional[list] = None
    # Whether it was edited after the wire was cut: all of it is the user's.
    unplugged: bool = False
    # The sheet as the user left it, if the wire was cut with nothing typed
    # since the input got other columns or rows (engine.cut_off).
    before: Optional["Sheet"] = None
    # What the input had in its cells that the user typed over: {(row, its
    # column): text}. It goes back there when the edit is stored, as the next
    # run would do: by those cells the input's rows are known.
    over: dict = field(default_factory=dict)
    # The input's columns that name its rows, as flograph chose them when the
    # first thing was typed beside one (naming.choose): what is typed there
    # goes with that name (rows.py). Empty as long as nothing is chosen.
    known: list = field(default_factory=list)
    # The rows that have been out of the grid since something was typed beside
    # them, the first one to go first: if two rows turn out to be one, the
    # value typed last counts (same_rows.Found.twins).
    away: list = field(default_factory=list)
    # The user's cells in which the same was typed again, {(row, column)}: he
    # says by it that the row is the right one. Not stored with the edit.
    again: set = field(default_factory=set)
    # Found by the merge with the input, never saved. {a column that the input
    # has no more: the user's one whose formulas read it}: such a column stays,
    # with #REF! in its cells, and the node stops. And {a column that formulas
    # read: the one of another name that the input now has in its place}. And
    # columns of an earlier input that stayed as the user's own.
    gone: dict = field(default_factory=dict)
    instead: dict = field(default_factory=dict)
    kept: list = field(default_factory=list)
    # A formula before and after the input's columns moved, what there is to
    # say of the user's rows (rows.Moved), and why the step stops for them: the
    # grid says so at each #REF!. Never saved either.
    reworded: tuple = ()
    moved: Optional[object] = None
    stops: str = ""
    # The helper tables wired into the node, for the Dropdown List dialog:
    # [{"input": "in2", "label": "Regions", "columns": [...]}]. Runtime
    # only — filled in when a grid is shown, never saved.
    helpers: list = field(default_factory=list)

    @property
    def n_rows(self) -> int:
        return len(self.rows)

    @property
    def n_cols(self) -> int:
        return len(self.columns)

    def column_names(self) -> list[str]:
        return [col.name for col in self.columns]

    def cell(self, row: int, col: int) -> str:
        return self.rows[row][col]

    def set_cell(self, row: int, col: int, text) -> None:
        text, name = "" if text is None else str(text), self.columns[col].name
        if name in (self.wired or ()) and text != self.rows[row][col] \
                and not self.unplugged:
            self.over.setdefault((row, name), self.rows[row][col])
        self.rows[row][col] = text

    def type_cell(self, row: int, col: int, text: str) -> None:
        """`set_cell` for what somebody has typed or pasted there."""
        name = self.columns[col].name
        if text.strip() and text == self.rows[row][col] and self.wired \
                and name not in self.wired:
            self.again.add((row, name))
        self.set_cell(row, col, text)

    def give_back(self) -> None:
        """Put the input's own text back in the cells it was typed over in."""
        at = {name: i for i, name in enumerate(self.column_names())}
        for (row, name), text in self.over.items():
            if row < self.n_rows and name in at:
                self.rows[row][at[name]] = text
        self.over = {}

    # --------------------------------------------------------------- notes

    def note(self, row: int, col: int) -> str:
        return self.notes.get((row, col), "")

    def set_note(self, row: int, col: int, text) -> None:
        """Write a cell's note; blank text takes it off."""
        text = "" if text is None else str(text).strip()
        if text and 0 <= row < self.n_rows and 0 <= col < self.n_cols:
            self.notes[(row, col)] = text
        else:
            self.notes.pop((row, col), None)

    def _remap_notes(self, where, rows_move: bool = True) -> None:
        """Move every note and cell format to `where(row, col)`; None
        drops it. A change that moves rows (`rows_move`) carries the hidden
        rows along too."""
        if rows_move and self.hidden_rows:
            moved_rows = set()
            for r in self.hidden_rows:
                spot = where(r, -1)
                if spot is not None:
                    moved_rows.add(spot[0])
            self.hidden_rows = moved_rows
        if rows_move and self.row_heights:
            heights = {}
            for r, h in self.row_heights.items():
                spot = where(r, -1)
                if spot is not None:
                    heights[spot[0]] = h
            self.row_heights = heights
        for attr in ("notes", "styles"):
            extras = getattr(self, attr)
            if not extras:
                continue
            moved = {}
            for (r, c), value in extras.items():
                spot = where(r, c)
                if spot is not None:
                    moved[spot] = value
            setattr(self, attr, moved)

    def cell_format(self, row: int, col: int) -> Optional[dict]:
        return self.styles.get((row, col))

    def set_cell_format(self, row: int, col: int, fmt) -> None:
        from .cellfmt import clean
        fmt = clean(fmt)
        if fmt and 0 <= row < self.n_rows and 0 <= col < self.n_cols:
            self.styles[(row, col)] = fmt
        else:
            self.styles.pop((row, col), None)

    def _rows_moved(self, before: list) -> None:
        """After the row lists were reordered (a sort, a move): formulas go
        on reading what they read (formula.follow_rows), and the notes go
        along — rows are the same list objects."""
        from .formula import follow_rows
        came = None
        for c in range(self.n_cols):
            texts = [row[c] for row in before]
            if not _any_formula(texts):
                continue
            if came is None:
                was = {id(row): i for i, row in enumerate(before)}
                came = [was[id(row)] for row in self.rows]
            for row, text in zip(self.rows, follow_rows(texts, came)):
                row[c] = text
        self._notes_follow_rows(before)

    def _notes_follow_rows(self, before: list) -> None:
        """Send each note to wherever its row went."""
        if not (self.notes or self.styles or self.hidden_rows
                or self.row_heights):
            return
        place = {id(row): i for i, row in enumerate(self.rows)}

        def where(r, c):
            if r >= len(before):
                return None
            new = place.get(id(before[r]))
            return None if new is None else (new, c)
        self._remap_notes(where)

    # ------------------------------------------------------ structural ops

    def _shift_formulas(self, axis: str, at: int, count: int) -> None:
        """Keep A1 references on the same cells after rows/columns moved
        (see formula.shift_for_structure)."""
        from .formula import shift_for_structure
        for row in self.rows:
            for c, text in enumerate(row):
                if is_formula(text):
                    row[c] = shift_for_structure(text, axis, at, count)
        if self.names:
            from .names import shift_names
            self.names = shift_names(self.names, axis, at, count)

    def insert_rows(self, at: int, count: int = 1) -> None:
        at = max(0, min(at, self.n_rows))
        inside = at < self.n_rows   # an append moves no existing cell
        for _ in range(count):
            self.rows.insert(at, ["" for _ in self.columns])
        if inside:
            self._shift_formulas("row", at, count)
            self._remap_notes(lambda r, c: (r + count if r >= at else r, c))
            if self.groups:
                from .outline import after_insert
                self.groups = after_insert(self.groups, at, count)

    def insert_column(self, at: int, name: Optional[str] = None,
                      col_type: str = "auto") -> str:
        at = max(0, min(at, self.n_cols))
        inside = at < self.n_cols
        if not name:
            name = next_column_name(self.column_names())
        self.columns.insert(at, ColumnSpec(str(name), col_type))
        for row in self.rows:
            row.insert(at, "")
        if inside:
            self._shift_formulas("col", at, 1)
            self._remap_notes(lambda r, c: (r, c + 1 if c >= at else c),
                              rows_move=False)
        return name

    def remove_rows(self, indices) -> None:
        # highest first, one at a time, so each shift is against the sheet
        # as it stands after the deletions below it
        for i in sorted(set(indices), reverse=True):
            if 0 <= i < len(self.rows):
                del self.rows[i]
                self._shift_formulas("row", i, -1)
                self._remap_notes(lambda r, c, i=i: None if r == i else (
                    r - 1 if r > i else r, c))
                if self.groups:
                    from .outline import after_remove
                    self.groups = after_remove(self.groups, i)
        self.freeze_rows = min(self.freeze_rows, max(self.n_rows - 1, 0))
        if self.groups:
            from .outline import clamp
            self.groups = clamp(self.groups, self.n_rows)

    def remove_columns(self, indices) -> None:
        for i in sorted(set(indices), reverse=True):
            if 0 <= i < len(self.columns):
                del self.columns[i]
                for row in self.rows:
                    del row[i]
                self._shift_formulas("col", i, -1)
                self._remap_notes(lambda r, c, i=i: None if c == i else (
                    r, c - 1 if c > i else c), rows_move=False)
        self.freeze_cols = min(self.freeze_cols, max(self.n_cols - 1, 0))

    def move_rows(self, indices, to: int) -> None:
        """Move rows as a block (in their order) so they start at ``to`` in
        the sheet that results. A formula's references to its own row go
        along, as in a sort; others keep their addresses: moving data is not
        inserting and deleting it."""
        picked = sorted({i for i in indices if 0 <= i < self.n_rows})
        if not picked:
            return
        chosen = set(picked)
        block = [self.rows[i] for i in picked]
        rest = [row for i, row in enumerate(self.rows) if i not in chosen]
        to = max(0, min(to, len(rest)))
        before = self.rows
        self.rows = rest[:to] + block + rest[to:]
        self._rows_moved(before)

    def move_columns(self, indices, to: int, first=()) -> tuple[list, str]:
        """Move columns as a block to start at ``to`` — header, type, width
        and cells together, and the references to them in the formulas and
        the names (formula.follow_columns). The columns named in `first`
        come from the table's input: they stay in front in that order, where
        the next run puts them back (engine.merge_linked_sheet).

        Gives where the columns are now, and which formula or name has
        something else to read ("E2", "Sales"), or ""."""
        picked = sorted({i for i in indices if 0 <= i < self.n_cols})
        names = self.column_names()
        ahead = [names.index(name) for name in dict.fromkeys(first)
                 if name in names]
        chosen = set(picked)
        keep = [i for i in range(self.n_cols) if i not in chosen]
        to = max(0, min(to, len(keep)))
        order = ahead + [i for i in keep[:to] + picked + keep[to:]
                         if i not in ahead]
        now = {old: new for new, old in enumerate(order)}
        landed = sorted(now[i] for i in picked)
        if not picked or order == sorted(order):
            return landed, ""
        self.columns = [self.columns[i] for i in order]
        self.rows = [[row[i] for i in order] for row in self.rows]
        self._remap_notes(lambda r, c: (r, now[c]) if c in now
                          else None, rows_move=False)
        from .formula import cell_name, follow_columns
        from .names import columns_of
        check, cells = "", columns_of(self.names)
        for r, row in enumerate(self.rows):
            for c, text in enumerate(row):
                if is_formula(text):
                    row[c], other = follow_columns(text, now, chosen, cells)
                    check = check or (cell_name(r, c) if other else "")
        for name, target in self.names.items():
            moved, other = follow_columns("=" + target, now, chosen)
            self.names[name] = moved[1:]
            check = check or (name if other else "")
        return landed, check

    def rename_column(self, index: int, name: str) -> None:
        self.columns[index].name = str(name)

    def set_column_type(self, index: int, col_type: str) -> None:
        if col_type not in COLUMN_TYPES:
            valid = ", ".join(COLUMN_TYPES)
            raise ValueError(f"unknown column type {col_type!r} (valid: {valid})")
        self.columns[index].type = col_type

    def ensure_size(self, n_rows: int, n_cols: int) -> None:
        """Grow (never shrink) to hold at least n_rows x n_cols cells."""
        while self.n_cols < n_cols:
            self.insert_column(self.n_cols)
        if self.n_rows < n_rows:
            self.insert_rows(self.n_rows, n_rows - self.n_rows)

    def set_rows(self, rows: list[list[str]]) -> None:
        """Replace every row wholesale — used to undo a sort back to a
        stored order. Caller guarantees the shape matches. Notes follow
        their rows by content — the stored rows are copies, not the same
        lists."""
        old = self.rows
        self.rows = [list(row) for row in rows]
        if not (self.notes or self.styles or self.hidden_rows
                or self.row_heights):
            return

        def typed(row: list) -> tuple:      # =B2*C2 is =B5*C5 further down
            return tuple("=" if is_formula(text) else text for text in row)
        waiting: dict[tuple, list[int]] = {}
        for j, row in enumerate(self.rows):
            waiting.setdefault(typed(row), []).append(j)
        new_of = {}
        for i, row in enumerate(old):
            spots = waiting.get(typed(row))
            if spots:
                new_of[i] = spots.pop(0)
        self._remap_notes(lambda r, c: (new_of[r], c) if r in new_of
                          else None)

    def sort_by(self, col: int, ascending: bool = True) -> None:
        """Reorder rows by a column, aware of the column's type.

        A ``date`` column sorts chronologically, ``number``/``integer``
        numerically, ``bool`` false-before-true, ``text`` case-insensitive;
        an ``auto`` column sorts each value as whatever it parses as
        (numbers, then dates, then text). Blank and unparseable cells sort
        last in either direction.

        A row's formulas go on reading their own row; other references, and
        "$" ones, keep their addresses (formula.follow_rows).
        """
        self.sort_levels([(col, ascending, False)])

    def _sort(self, col: int, ascending: bool, shown: dict) -> None:
        col_type = self.columns[col].type

        def key(row: list[str]):
            present, rank, number, text = _sort_key(
                shown.get(id(row), row[col]).strip(), col_type)
            # `present != ascending` keeps blanks/unparseable at the bottom
            # whichever way round the list gets reversed.
            return (present != ascending, rank, number, text)

        self.rows.sort(key=key, reverse=not ascending)

    def sort_by_list(self, col: int, ascending: bool = True) -> None:
        """Reorder rows by where each value sits in the column's dropdown
        list (Excel's custom-list sort): North, South, East, West rather
        than alphabetical. Values not on the list follow the listed ones,
        then blanks — in either direction."""
        self.sort_levels([(col, ascending, True)])

    def _sort_by_list(self, col: int, ascending: bool, shown: dict) -> None:
        order: dict[str, int] = {}
        for i, choice in enumerate(self.columns[col].choices):
            order.setdefault(choice.casefold(), i)

        def key(row: list[str]):
            text = shown.get(id(row), row[col]).strip()
            if text == "":
                return (2, 0, "")
            place = order.get(text.casefold())
            if place is None:
                return (1, 0, text.casefold())
            return (0, place if ascending else -place, "")

        self.rows.sort(key=key)

    def sort_levels(self, levels, values=None) -> None:
        """Sort by several columns at once — Excel's Sort dialog.

        ``levels`` is ``[(col, ascending, by_list), ...]``, the most
        important first: rows are ordered by the first level, rows that tie
        on it by the second, and so on. Python's sort is stable, so sorting
        by the last level first and the first level last gives exactly
        that. ``by_list`` sorts by the column's dropdown order (see
        :meth:`sort_by_list`) when it has one. ``values`` are the computed
        rows: a formula sorts by its answer, as the grid shows it.
        """
        valid = [(int(col), bool(asc), bool(by_list))
                 for col, asc, by_list in levels
                 if 0 <= int(col) < self.n_cols]
        before = list(self.rows)
        for col, ascending, by_list in reversed(valid):
            shown = {}
            if values and _any_formula([row[col] for row in before]):
                shown = {id(row): format_value(line[col])
                         for row, line in zip(before, values)
                         if is_formula(row[col])}
            if by_list and self.columns[col].choices:
                self._sort_by_list(col, ascending, shown)
            else:
                self._sort(col, ascending, shown)
        self._rows_moved(before)

    def copy(self) -> "Sheet":
        return Sheet(
            columns=[ColumnSpec(c.name, c.type, c.width, list(c.choices),
                                c.strict,
                                dict(c.format) if c.format else None,
                                c.total,
                                dict(c.validation) if c.validation else None,
                                c.hidden,
                                dict(c.choices_from) if c.choices_from
                                else None)
                     for c in self.columns],
            rows=[list(row) for row in self.rows],
            freeze_rows=self.freeze_rows, freeze_cols=self.freeze_cols,
            show_totals=self.show_totals, notes=dict(self.notes),
            styles={k: dict(v) for k, v in self.styles.items()},
            groups=[type(g)(g.start, g.end, g.collapsed)
                    for g in self.groups],
            hidden_rows=set(self.hidden_rows),
            row_heights=dict(self.row_heights),
            names=dict(self.names),
            wired=None if self.wired is None else list(self.wired),
            unplugged=self.unplugged, gone=dict(self.gone),
            instead=dict(self.instead), kept=list(self.kept),
            reworded=self.reworded, moved=self.moved, stops=self.stops,
            over=dict(self.over), known=list(self.known),
            away=list(self.away), again=set(self.again),
            before=self.before.copy() if self.before else None,
            helpers=[dict(h) for h in self.helpers],
        )


def _total_word(word) -> Optional[str]:
    """A stored Total Row choice, made safe (core/table_totals's names)."""
    if not word:
        return None
    from flograph.core.table_totals import canonical_agg
    return canonical_agg(word)


def _parse_hidden_rows(raw, n_rows: int) -> set:
    rows = {r for r in raw if isinstance(r, int) and not isinstance(r, bool)
            and 0 <= r < n_rows} if isinstance(raw, list) else set()
    return rows if len(rows) < n_rows else set()    # one row stays in sight


ROW_HEIGHT_RANGE = (8, 600)


def _parse_row_heights(raw, n_rows: int) -> dict:
    lo, hi = ROW_HEIGHT_RANGE
    out = {}
    for entry in raw if isinstance(raw, list) else ():
        if (isinstance(entry, (list, tuple)) and len(entry) == 2
                and all(isinstance(v, int) and not isinstance(v, bool)
                        for v in entry) and 0 <= entry[0] < n_rows):
            out[entry[0]] = max(lo, min(hi, entry[1]))
    return out


def _parse_names(raw) -> dict:
    from .names import clean
    return clean(raw)


def _parse_groups(raw, n_rows: int) -> list:
    from .outline import parse
    return parse(raw, n_rows)


def parse_sheet(raw) -> Sheet:
    """Tolerant reader: v2 dicts, v1 string-column dicts, JSON strings of
    either, or junk (falls back to a minimal grid)."""
    if isinstance(raw, Sheet):
        return raw
    parsed = raw if isinstance(raw, dict) else None
    if parsed is None:
        try:
            parsed = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}

    columns_raw = parsed.get("columns")
    if not isinstance(columns_raw, list) or not columns_raw:
        columns_raw = ["A", "B"]
    columns: list[ColumnSpec] = []
    for entry in columns_raw:
        if isinstance(entry, dict):
            name = entry.get("name")
            name = str(name) if name not in (None, "") else next_column_name(
                [c.name for c in columns])
            col_type = entry.get("type")
            width = entry.get("width")
            width = int(width) if isinstance(width, (int, float)) and width > 0 else None
            choices = entry.get("choices")
            choices = ([str(c) for c in choices if str(c) != ""]
                       if isinstance(choices, list) else [])
            from .choice_sources import clean_source
            from .numfmt import clean
            from .validation import clean as clean_rule
            source = clean_source(entry.get("choices_from"))
            columns.append(ColumnSpec(
                name, col_type if col_type in COLUMN_TYPES else "auto", width,
                choices,
                bool(entry.get("strict")) and bool(choices or source),
                clean(entry.get("format")), _total_word(entry.get("total")),
                clean_rule(entry.get("validation")),
                entry.get("hidden") is True, source))
        else:
            columns.append(ColumnSpec(str(entry)))

    rows_raw = parsed.get("rows")
    if not isinstance(rows_raw, list) or not rows_raw:
        rows_raw = [["" for _ in columns]]
    rows: list[list[str]] = []
    for row in rows_raw:
        if not isinstance(row, (list, tuple)):
            continue
        fixed = [str(v) if v is not None else "" for v in row][:len(columns)]
        fixed += [""] * (len(columns) - len(fixed))
        rows.append(fixed)
    if not rows:
        rows = [["" for _ in columns]]
    freeze = parsed.get("freeze")
    freeze = freeze if isinstance(freeze, dict) else {}

    def _count(key: str, limit: int) -> int:
        value = freeze.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return max(0, min(int(value), limit))
        return 0

    notes = {}
    notes_raw = parsed.get("notes")
    for entry in notes_raw if isinstance(notes_raw, list) else ():
        if (isinstance(entry, (list, tuple)) and len(entry) == 3
                and all(isinstance(v, int) and not isinstance(v, bool)
                        for v in entry[:2])
                and 0 <= entry[0] < len(rows)
                and 0 <= entry[1] < len(columns)):
            text = str(entry[2] or "").strip()
            if text:
                notes[(entry[0], entry[1])] = text

    wired = parsed.get("wired")
    wired = [str(name) for name in wired] if isinstance(wired, list) else None
    over = parsed.get("over")
    over = {(entry[0], str(entry[1])): str(entry[2])
            for entry in (over if isinstance(over, list) else ())
            if isinstance(entry, list) and len(entry) == 3
            and isinstance(entry[0], int)}
    known = parsed.get("known")
    known = [str(name) for name in known] if isinstance(known, list) else []
    away = parsed.get("away")
    away = [r for r in dict.fromkeys(away if isinstance(away, list) else ())
            if type(r) is int and 0 <= r < len(rows)]
    again = parsed.get("again")
    again = {(entry[0], str(entry[1]))
             for entry in (again if isinstance(again, list) else ())
             if isinstance(entry, list) and len(entry) == 2
             and type(entry[0]) is int}
    before = parsed.get("before")
    before = parse_sheet(before) if isinstance(before, dict) else None

    from .cellfmt import clean as clean_format
    styles = {}
    styles_raw = parsed.get("styles")
    for entry in styles_raw if isinstance(styles_raw, list) else ():
        if (isinstance(entry, (list, tuple)) and len(entry) == 3
                and all(isinstance(v, int) and not isinstance(v, bool)
                        for v in entry[:2])
                and 0 <= entry[0] < len(rows)
                and 0 <= entry[1] < len(columns)):
            fmt = clean_format(entry[2])
            if fmt:
                styles[(entry[0], entry[1])] = fmt

    return Sheet(columns, rows,
                 freeze_rows=_count("rows", max(len(rows) - 1, 0)),
                 freeze_cols=_count("cols", max(len(columns) - 1, 0)),
                 show_totals=bool(parsed.get("totals")), notes=notes,
                 styles=styles,
                 groups=_parse_groups(parsed.get("groups"), len(rows)),
                 hidden_rows=_parse_hidden_rows(parsed.get("hidden_rows"),
                                                len(rows)),
                 row_heights=_parse_row_heights(parsed.get("row_heights"),
                                                len(rows)),
                 names=_parse_names(parsed.get("names")), wired=wired,
                 unplugged=parsed.get("unplugged") is True, before=before,
                 over=over, known=known, away=away, again=again,
                 stops=str(parsed.get("stops") or ""))


def sheet_to_dict(sheet: Sheet) -> dict:
    columns = []
    for col in sheet.columns:
        entry = {"name": col.name, "type": col.type}
        if col.width:
            entry["width"] = int(col.width)
        if col.choices:
            entry["choices"] = list(col.choices)
        if col.choices_from:
            entry["choices_from"] = dict(col.choices_from)
        if col.strict and (col.choices or col.choices_from):
            entry["strict"] = True
        if col.format:
            entry["format"] = dict(col.format)
        if col.total:
            entry["total"] = col.total
        if col.validation:
            entry["validation"] = dict(col.validation)
        if col.hidden:
            entry["hidden"] = True
        columns.append(entry)
    out = {
        "version": 2,
        "columns": columns,
        "rows": [list(row) for row in sheet.rows],
    }
    # written only when set, so a sheet nobody froze saves as it always did
    if sheet.freeze_rows or sheet.freeze_cols:
        out["freeze"] = {"rows": sheet.freeze_rows, "cols": sheet.freeze_cols}
    if sheet.show_totals:
        out["totals"] = True
    if sheet.notes:
        out["notes"] = [[r, c, text]
                        for (r, c), text in sorted(sheet.notes.items())]
    if sheet.styles:
        out["styles"] = [[r, c, dict(fmt)]
                         for (r, c), fmt in sorted(sheet.styles.items())]
    if sheet.hidden_rows:
        out["hidden_rows"] = sorted(sheet.hidden_rows)
    if sheet.names:
        out["names"] = dict(sorted(sheet.names.items(),
                                   key=lambda kv: kv[0].casefold()))
    if sheet.wired is not None:
        out["wired"] = list(sheet.wired)
    if sheet.known:
        out["known"] = list(sheet.known)
    if sheet.away:
        out["away"] = list(sheet.away)
    if sheet.again:
        out["again"] = [[r, name] for r, name in sorted(sheet.again)]
    if sheet.unplugged:
        out["unplugged"] = True
    if sheet.before:
        out["before"] = sheet_to_dict(sheet.before)
    if sheet.over:
        out["over"] = [[r, name, text]
                       for (r, name), text in sheet.over.items()]
    if sheet.row_heights:
        out["row_heights"] = [[r, int(h)] for r, h in
                              sorted(sheet.row_heights.items())]
    if sheet.groups:
        # the ranges only: folding is view state, like a filter
        from .outline import to_list
        out["groups"] = to_list(sheet.groups)
    return out


def sheet_to_json(sheet: Sheet) -> str:
    return json.dumps(sheet_to_dict(sheet))


_TRUTHS = {"true": True, "yes": True, "1": True, "1.0": True,
           "false": False, "no": False, "0": False, "0.0": False}


def truth(text) -> Optional[bool]:
    """What a cell of a TRUE/FALSE column says, or None: the box the grid
    ticks and the value the node sends on."""
    return _TRUTHS.get(str(text).strip().lower())


def validate_cell(text, col_type: str, choices=(),
                  strict: bool = False) -> Optional[str]:
    """Why a literal cell doesn't fit its column and won't go out as it
    stands (nodes/io/table.py), or None when it does.
    Blank cells and formulas always pass (formulas are checked at eval).
    A strict dropdown list turns away anything not on it."""
    text = ("" if text is None else str(text)).strip()
    if text and not is_formula(text) and strict and choices:
        if text.casefold() not in {str(c).strip().casefold()
                                   for c in choices}:
            return f"{text!r} is not on this column's list"
    if not text or is_formula(text) or col_type in ("auto", "text"):
        return None
    number = (read_number(text) if col_type in ("number", "integer")
              else None)
    if col_type == "number":
        if number is None or number != number:
            return f"{text!r} is not a number"
        if type(number) is int and int(float(number)) != number:
            return (f"{text!r} is too long for a Number column, which would "
                    f"change its last digits. Make the column Integer or Text")
        return None
    if col_type == "integer":
        if number is None or number % 1 != 0:       # inf % 1 is no number
            return f"{text!r} is not a whole number"
        if not -2 ** 63 <= number < 2 ** 63:
            return (f"{text!r} is too long for an Integer column. Make the "
                    f"column Text")
        return None
    if col_type == "date":
        if date_cell(text) is not None:
            return None
        if dates.other_way(text):
            return wrong_order(text)
        return f"{text!r} is not a recognised date (try YYYY-MM-DD)"
    if col_type == "bool":
        if truth(text) is not None:
            return None
        return f"{text!r} is not TRUE/FALSE"
    return None
