"""Tables as their reader sees them, as an Excel workbook.

The rows and columns on show, in that order, with their headings, groups,
totals, number formats and colours, and in the cells the real values and not
what is left of them after rounding. What is hidden on the page is nowhere in
the file. What is only folded away is there, and folded.

`OnShow` is one table, taken down in a moment on the window's thread: it holds
on to the frame, not to the view. `book` makes the file out of it, on a thread
of its own, a few rows at a time.

Which rows and colours there are is asked of the modules that the page and the
printed table ask, so the file can't come to disagree with them. What a cell of
Excel can hold is excel_cells' business.

Qt-free, and pandas and openpyxl are imported by the functions that need them.
"""
from __future__ import annotations

import contextlib
import io
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional

from . import dates
from .excel_cells import (
    DATE, MAX_COLUMNS, MAX_ROWS, MOMENT, Notes, cell, excel_format,
    has_long_numbers, missing, named, plain_numbers, put, sheet_name)

#: How many rows are written before Stop is looked at.
SLICE = 200
#: A card of more rows than this doesn't draw its colours either.
MAX_COLOURED = 200_000
#: A column is as wide as the widest of its first so many rows, up to a limit.
MEASURED, NARROWEST, WIDEST = 200, 9, 60
#: The width of a character, for a column whose width is given in pixels
_CHARACTER = 7
#: Excel folds no deeper
_DEEPEST = 7

ABOUT = "About"

_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")
#: What a rule draws that a cell of Excel has no place for
_DRAWN = {"data_bar": "bars", "icons": "icons", "icon_map": "icons",
          "sparkline": "small charts", "image": "pictures",
          "tooltip": "notes"}
_COLOURS = ("color_scale", "color_map", "auto_color", "highlight")


class TooBig(ValueError):
    """More than a sheet of Excel holds. Nothing is cut to make it fit."""


class NotWritten(ValueError):
    """Something nobody thought of, with the table and the column it is in."""


@dataclass
class Column:
    """One column of a table on show."""
    name: str                       # what the rules call it
    heading: str
    at: int                         # where it is in the frame
    #: the headings above it, outermost first, and whether one is folded
    over: tuple = ()
    folded: bool = False
    #: a chart in the cell, of which the file has the latest number
    is_chart: bool = False
    #: for a Table step: what its value is outside the grid, Excel's format
    #: for it, and the total below
    read: Optional[Callable] = None
    number_format: Optional[str] = None
    total: Any = None
    total_format: Optional[str] = None


@dataclass
class OnShow:
    """One table as it is on show."""
    title: str
    frame: Any
    columns: list[Column]
    rules: list = field(default_factory=list)
    #: puts the frame in the order asked for, while the table is still at it
    arrange: Optional[Callable] = None
    #: the groups the reader folded or opened, and a matrix's own totals
    toggled: frozenset = frozenset()
    grand: Optional[dict] = None
    #: how 03/04/2026 is read
    date_order: str = dates.DAY
    #: the headings of the row labels, where they are shown
    labels: list = field(default_factory=list)
    #: for a Table step: its cells row by row, which `arrange` makes the frame
    #: of for the rules, which rows are on show, {row: (depth, folded away)},
    #: the look of single cells by (row, column), and what stays put on
    #: scrolling
    cells: Optional[list] = None
    rows: Optional[list] = None
    folds: dict = field(default_factory=dict)
    looks: dict = field(default_factory=dict)
    has_totals: bool = False
    freeze: tuple = (0, 0)
    #: lines for the sheet About, as (label, value)
    about: list = field(default_factory=list)


@dataclass
class Book:
    content: bytes
    #: of all its tables together
    rows: int
    columns: int
    #: what went into it another way than the tables have it
    said: list[str]


def book(tables: list[OnShow], about: list = (),
         stopped: Callable[[], bool] = lambda: False) -> Optional[Book]:
    """These tables as a workbook, a sheet for each and one about them, or
    None if it was stopped. `about` is what there is to say of all of them.
    Raises TooBig before anything of a table too large is written, and
    NotWritten for what can't be."""
    from openpyxl import Workbook

    work = Workbook(write_only=True)
    taken = {ABOUT.lower()}
    sheets: list[_Sheet] = []
    try:
        for table in tables:
            sheets.append(_Sheet(
                work.create_sheet(sheet_name(table.title, taken)), table))
            if not sheets[-1].fill(stopped):
                return None
        _write_about(work.create_sheet(ABOUT), list(about), sheets)
        file = io.BytesIO()
        if stopped():
            return None
        work.save(file)
    finally:
        _take_parts_away(work)
    return Book(file.getvalue(), sum(s.height for s in sheets),
                sum(len(s.columns) for s in sheets),
                list(dict.fromkeys(line for s in sheets for line in s.said())))


def _take_parts_away(work) -> None:
    """openpyxl writes each sheet into a file of its own in the temporary
    folder, and leaves it there unless the workbook is saved."""
    for sheet in work.worksheets:
        part = getattr(getattr(sheet, "_writer", None), "out", None)
        if not part or not os.path.exists(part):
            continue
        with contextlib.suppress(Exception):
            if not sheet.closed:
                sheet.close()
        with contextlib.suppress(OSError):
            os.unlink(part)


# ----------------------------------------------------------------- one sheet

class _Sheet:
    def __init__(self, sheet, on: OnShow) -> None:
        self.sheet, self.on, self.notes = sheet, on, Notes()
        self.columns = on.columns
        self.height = 0
        self._written = 0               # rows of the sheet so far
        self._fonts: dict = {}
        self._fills: dict = {}
        self._aligned: dict = {}
        self._at = ""                   # the heading of the column it is at
        self._as_text: list = []        # columns of numbers held as text
        self._no_format: list = []      # …whose number format Excel lacks

    def fill(self, stopped: Callable[[], bool]) -> bool:
        """Write the table. False if it was stopped."""
        try:
            return self._table(stopped)
        except (TooBig, OSError, MemoryError):
            raise
        except Exception as why:
            where = f'the column "{self._at}" of ' if self._at else ""
            raise NotWritten(
                f'Something in {where}"{self.on.title}" can\'t go into an '
                "Excel file. Hide it or change its type, and save again. "
                f"What went wrong: {why or type(why).__name__}") from why

    def _table(self, stopped: Callable[[], bool]) -> bool:
        from . import table_totals as tt

        on = self.on
        with dates.using(on.date_order):
            frame = on.frame if on.arrange is None else on.arrange(on.frame)
            self.plan = tt.plan_from_rules(on.rules, frame)
            layout = tt.build_layout(
                frame, self.plan, grand=on.grand, expand_all=True) \
                if self.plan.active else None
            entries = layout.entries.tolist() if layout is not None \
                else on.rows if on.rows is not None else range(len(frame))
            self.height = len(entries)
            self._start(frame)
            return self._rows(frame, layout, entries, stopped)

    # ------------------------------------------------- what is said about it

    def said(self) -> list[str]:
        """What is not as it is in the table, for whoever saved it."""
        lines = self.notes.lines()
        if self._as_text:
            lines.append(f"Numbers in {named(self._as_text)} are text in the "
                         "table and stay text, which Excel doesn't add up.")
        return lines

    def remarks(self) -> list[tuple]:
        """…and what is left out, for the sheet About."""
        lines = self.said()
        charts = [c.name for c in self.columns if c.is_chart]
        if charts:
            lines.append(f"The charts in {named(charts)} are left out: the "
                         "column has the latest number of each row.")
        drawn = dict.fromkeys(
            _DRAWN[rule.mode] for rule in self.on.rules
            if rule.mode in _DRAWN and not (
                rule.mode == "sparkline" and charts))
        if drawn:
            words = " and ".join(filter(None, (
                ", ".join(list(drawn)[:-1]), list(drawn)[-1])))
            lines.append(f"{words.capitalize()} in the cells are left out.")
        if self._no_format:
            lines.append("Excel has no number format like the one of "
                         f"{named(self._no_format)}, so the numbers are "
                         "shown plain.")
        return [("Changed" if not i else "", line)
                for i, line in enumerate(lines)]

    # ------------------------------------------------------- before the rows

    def _start(self, frame) -> None:
        """Sizes, widths and headings: a sheet that is written row by row
        takes them only before the first one."""
        from openpyxl.utils import get_column_letter as letter

        on, sheet = self.on, self.sheet
        self.lead = len(on.labels) + (1 if self.plan.grouped else 0)
        depth = max((len(c.over) for c in self.columns), default=0)
        across, down = (self.lead + len(self.columns),
                        self.height + on.has_totals)
        below = MAX_ROWS - depth - 1
        if down > below:
            raise TooBig(f'"{on.title}" has {down:,} rows, and a sheet of '
                         f"Excel holds {below:,} below the headings.")
        if across > MAX_COLUMNS:
            raise TooBig(f'"{on.title}" has {across:,} columns, and a sheet '
                         f"of Excel holds {MAX_COLUMNS:,}.")
        self._formats(frame)
        # the button of a group is beside its first row
        sheet.sheet_properties.outlinePr.summaryBelow = not self.plan.grouped
        sheet.sheet_properties.outlinePr.summaryRight = False
        sheet.freeze_panes = (
            f"{letter(self.lead + 1 + on.freeze[1])}"
            f"{depth + 2 + on.freeze[0]}")
        for i in range(self.lead):
            sheet.column_dimensions[letter(i + 1)].width = 24
        for i, column in enumerate(self.columns):
            size = sheet.column_dimensions[letter(self.lead + i + 1)]
            size.width = self._width(frame, i)
            if column.folded:
                size.hidden, size.outlineLevel = True, 1
        for level in range(depth):
            self._headings(level)
        group = [" › ".join(self.plan.group_by)] if self.plan.grouped else []
        self._append([self._cell(text, bold=True)
                      for text in on.labels + group]
                     + [self._cell(c.heading, bold=True, align=self._align[i])
                        for i, c in enumerate(self.columns)])

    def _formats(self, frame) -> None:
        """What is the same all down a column."""
        from .table_format import column_layout, wraps_text
        from .table_totals import _number_format

        shape = column_layout(self.on.rules, [c.name for c in self.columns])
        self._wraps = wraps_text(self.on.rules)
        self._shape = [shape.get(c.name) for c in self.columns]
        self._align = [s.align if s else None for s in self._shape]
        self._format, self._whole, self._moments = [], [], []
        for column in self.columns:
            self._at = column.heading
            values = frame.iloc[:, column.at]
            kind = getattr(values.dtype, "kind", "O")
            asked = _number_format(self.on.rules, column.name)
            form = column.number_format or excel_format(
                asked, whole=kind in "iu")
            if asked and form is None:
                self._no_format.append(column.heading)
            self._format.append(form)
            self._whole.append(has_long_numbers(values))
            self._moments.append(kind == "M" and _has_times(values))
            if plain_numbers(values):
                self._as_text.append(column.heading)

    def _width(self, frame, i: int) -> float:
        column, shape = self.columns[i], self._shape[i]
        self._at = column.heading
        if shape is not None and shape.width:
            return max(1, shape.width / _CHARACTER)
        found = [len(str(column.heading))]
        for value in self._values(frame, column, range(min(
                MEASURED, len(frame)))):
            if not missing(value):
                found.append(len(f"{value:,.2f}" if isinstance(value, float)
                                 else str(value).split("\n")[0]))
        return min(WIDEST, max(NARROWEST, max(found) + 2))

    def _headings(self, level: int) -> None:
        """A row of headings, each across the columns it is over."""
        from openpyxl.utils import get_column_letter as letter

        row = [None] * (self.lead + len(self.columns))
        start = 0
        while start < len(self.columns):
            path = self.columns[start].over[:level + 1]
            end = start + 1
            while end < len(self.columns) \
                    and self.columns[end].over[:level + 1] == path:
                end += 1
            if len(path) > level:
                first = self.lead + start
                row[first] = self._cell(path[level], bold=True,
                                        align="center")
                if end - start > 1:
                    at = self._written + 1
                    self.sheet.merged_cells.ranges.add(
                        f"{letter(first + 1)}{at}:"
                        f"{letter(self.lead + end)}{at}")
            start = end
        if all(c.folded for c in self.columns if len(c.over) > level):
            self._fold(1, True)         # it would be an empty row
        self._append(row)

    # -------------------------------------------------------------- the rows

    def _rows(self, frame, layout, entries, stopped) -> bool:
        from .table_html import _special_rows

        names = [c.name for c in self.columns]
        looks = _Looks(frame, self.on.rules, self.columns)
        special_looks = {} if layout is None else _special_rows(
            layout, self.plan, names, self.on.rules, True)
        self._folded_at = None          # the depth of the folded group we're in
        for start in range(0, len(entries), SLICE):
            if stopped():
                return False
            part = entries[start:start + SLICE]
            own = [row for row in part if row >= 0]
            colours = looks.of(own)
            values = [self._values(frame, c, own) for c in self.columns]
            labels = [list(frame.index[own].get_level_values(i))
                      for i in range(len(self.on.labels))]
            k = 0
            for row in part:
                if row < 0:
                    special = layout.specials[-row - 1]
                    self._special(special, special_looks.get(id(special), {}))
                    continue
                self._own(row, [v[k] for v in labels],
                          [v[k] for v in values],
                          [colours.get((k, i)) for i in range(len(names))])
                k += 1
        if self.on.has_totals:
            self._total_row()
        return True

    def _values(self, frame, column: Column, rows) -> list:
        if self.on.cells is None:
            return list(frame.iloc[list(rows), column.at].array)
        return [column.read(self.on.cells[row][column.at]) for row in rows]

    def _own(self, row: int, labels: list, values: list,
             styles: list) -> None:
        """A row of the table's own."""
        if self.plan.grouped:
            self._fold(len(self.plan.group_by), self._folded_at is not None)
        elif row in self.on.folds:
            self._fold(*self.on.folds[row])
        cells = [self._cell(value) for value in labels]
        if self.plan.grouped:
            cells.append(None)
        for i, (value, style) in enumerate(zip(values, styles)):
            cells.append(self._cell(
                value, i, style, self._format[i],
                look=self.on.looks.get((row, self.columns[i].at))))
        self._append(cells)

    def _special(self, special, styles: dict) -> None:
        """A total, the heading of a group, or a group's own total."""
        from . import table_totals as tt

        # a row further out than the folded group is behind the end of it
        if self._folded_at is not None and (
                special.level < self._folded_at
                or special.kind == "group"
                and special.level == self._folded_at):
            self._folded_at = None
        inside = self._folded_at is not None
        if special.kind == "group":
            shut = not inside and tt.is_collapsed(
                self.plan, special.level, special.key, self.on.toggled)
            if shut:
                self._folded_at = special.level
            self._fold(special.level, inside, shut)
        elif special.kind == "subtotal":
            self._fold(special.level + 1, inside)
        names = [c.name for c in self.columns]
        is_total = special.kind == "total"
        cells = [self._cell(special.label if is_total and not i else None,
                            bold=True) for i in range(len(self.on.labels))]
        where = None
        if self.plan.grouped:
            cells.append(self._cell(
                "    " * max(0, special.level) + special.label,
                style=styles.get(names[0]) if names else None, bold=True))
        elif is_total:
            where = tt.label_column(self.plan, names)
        for i, name in enumerate(names):
            value, how = special.values.get(name), self.plan.how(name)
            if value is None and name == where:
                value = special.label
            in_units = how and how[0] == "agg" and how[1] in tt.UNIT_AGGS
            cells.append(self._cell(
                value, i, styles.get(name),
                self._format[i] if in_units else None, bold=True))
        self._append(cells)

    def _total_row(self) -> None:
        """The Total Row of a Table step."""
        where = next((i for i, c in enumerate(self.columns)
                      if c.total is None), None)
        self._append([self._cell(
            "Total" if i == where else c.total, i,
            number_format=c.total_format, bold=True)
            for i, c in enumerate(self.columns)])
        self.height += 1

    def _fold(self, depth: int, hidden: bool, shut: bool = False) -> None:
        row = self.sheet.row_dimensions[self._written + 1]
        if depth:
            row.outlineLevel = min(_DEEPEST, depth)
        row.hidden, row.collapsed = hidden, shut

    # -------------------------------------------------------------- one cell

    def _append(self, cells: list) -> None:
        self.sheet.append(cells)
        self._written += 1
        self._at = ""

    def _cell(self, value, i: Optional[int] = None, style=None,
              number_format: Optional[str] = None, bold: bool = False,
              align: Optional[str] = None, look: Optional[dict] = None):
        """A cell of the `i`-th column, or one beside or above them."""
        from openpyxl.cell import WriteOnlyCell
        from .table_format import on_white, readable_fg

        self._at = "" if i is None else self.columns[i].heading
        look = look or {}
        fill = style.bg if style is not None else None
        ink = style.fg if style is not None else None
        bold = bold or bool(look.get("b")) \
            or style is not None and bool(style.bold)
        if fill is None and "fill" in look:
            fill, ink = look["fill"], ink or look.get("color") \
                or readable_fg(look["fill"])
        elif ink is None and "color" in look:
            ink = on_white(look["color"])
        target = WriteOnlyCell(self.sheet)
        put(target, value, self.notes,
            self._at, number_format, i is not None and self._whole[i])
        if target.value is None and not fill:
            return None
        if i is not None:
            if self._moments[i] and target.number_format == DATE:
                target.number_format = MOMENT
            align = align or look.get("align") or self._align[i]
        wrap = target.data_type == "s" and (
            self._wraps or bool(look.get("wrap")) or "\n" in target.value)
        if fill and _COLOUR.fullmatch(fill):
            target.fill = self._fill(fill)
        if bold or ink or look.get("i") or look.get("u"):
            target.font = self._font(bold, ink, bool(look.get("i")),
                                     bool(look.get("u")))
        if align or wrap:
            target.alignment = self._alignment(align, wrap)
        return target

    def _fill(self, colour: str):
        from openpyxl.styles import PatternFill
        if colour not in self._fills:
            self._fills[colour] = PatternFill(
                "solid", start_color="FF" + colour[1:].upper())
        return self._fills[colour]

    def _font(self, bold, colour, italic, underlined):
        from openpyxl.styles import Font
        key = bold, colour, italic, underlined
        if key not in self._fonts:
            self._fonts[key] = Font(
                bold=bold, italic=italic, u="single" if underlined else None,
                color="FF" + colour[1:].upper()
                if colour and _COLOUR.fullmatch(colour) else None)
        return self._fonts[key]

    def _alignment(self, across, wrap):
        from openpyxl.styles import Alignment
        key = across, wrap
        if key not in self._aligned:
            self._aligned[key] = Alignment(
                horizontal=across, wrap_text=wrap or None,
                vertical="top" if wrap else None)
        return self._aligned[key]


def _has_times(values) -> bool:
    """Whether a column of dates has a time of day anywhere. All of it is then
    shown with one."""
    moments = values.dropna()
    return bool((moments != moments.dt.normalize()).any())


class _Looks:
    """The colours the rules give the cells, for a white page, a few rows at a
    time. What a rule asks of the whole column is worked out once. By place and
    not by name, as two columns may have the same one."""

    def __init__(self, frame, rules, columns) -> None:
        from .table_format import split_rules
        self.frame, self.columns = frame, columns
        cell_rules, row_rules = split_rules(rules) \
            if len(frame) <= MAX_COLOURED else ([], [])
        self.order = {id(rule): i for i, rule in enumerate(rules)}
        self.cell_rules = [r for r in cell_rules if r.mode in _COLOURS]
        self.row_rules = row_rules
        self._stats: dict = {}
        self._memo: dict = {}

    def of(self, rows: list[int]) -> dict:
        """{(which of the rows, which of the columns): its CellStyle}."""
        from .table_format import for_paper

        if not rows or not (self.cell_rules or self.row_rules):
            return {}
        parts: dict = {}
        shown = self.frame.iloc[rows]
        for i, column in enumerate(self.columns):
            for rule, styles in self._down(shown, column):
                for k, style in enumerate(styles):
                    if style is not None:
                        parts.setdefault((k, i), []).append(
                            (self.order[id(rule)], style))
        for rule, styles in self._across(shown):
            for k, style in enumerate(styles):
                if style is not None:
                    for i in range(len(self.columns)):
                        parts.setdefault((k, i), []).append(
                            (self.order[id(rule)], style))
        found = {}
        for key, styles in parts.items():
            whole = None
            for _, style in sorted(styles, key=lambda pair: pair[0]):
                whole = style.over(whole)
            found[key] = for_paper(whole)
        return found

    def _down(self, shown, column: Column):
        from .table_format import (
            column_matches, column_stats, evaluate_column)
        for rule in self.cell_rules:
            if rule.columns and not column_matches(rule.columns, column.name):
                continue
            if column.at not in self._stats:
                self._stats[column.at] = column_stats(
                    self.frame.iloc[:, column.at])
            # a rule that can't be drawn is left out, as on the card
            with contextlib.suppress(Exception):
                yield rule, evaluate_column(
                    shown.iloc[:, column.at], [rule], self._stats[column.at],
                    frame=shown, pool_frame=self.frame, memo=self._memo)

    def _across(self, shown):
        from .table_format import evaluate_rows
        for rule in self.row_rules:
            with contextlib.suppress(Exception):
                yield rule, evaluate_rows(shown, [rule],
                                          pool_frame=self.frame,
                                          memo=self._memo)


# ----------------------------------------------------------------- the About

def _write_about(sheet, about: list, sheets: list) -> None:
    """Where the tables are from, and what is not as it is on the page."""
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Alignment, Font

    sheet.column_dimensions["A"].width = 16
    sheet.column_dimensions["B"].width = 90
    lines = list(about) + [("Saved", datetime.now().replace(
        second=0, microsecond=0))]
    for each in sheets:
        lines += [("", None), ("Table", each.on.title)] \
            + ([("Sheet", each.sheet.title)]
               if each.sheet.title != each.on.title else []) \
            + each.on.about + each.remarks()
    notes = Notes()
    for label, value in lines:
        cells = [WriteOnlyCell(sheet), WriteOnlyCell(sheet)]
        put(cells[0], label or None, notes)
        put(cells[1], value, notes)
        cells[0].font = Font(bold=True)
        for target in cells:
            target.alignment = Alignment(
                horizontal="left", vertical="top", wrap_text=True)
        sheet.append(cells)
