"""Editable Qt model over a core Sheet, shared by the canvas card and the
pop-out editor.

The model owns a Sheet plus its cached evaluation; every user mutation
re-evaluates the whole sheet (milliseconds at this node's scale) and emits
one ``sheet_edited(dict)`` with the new persisted form — the host decides
what committing means (the card pushes an undo command per edit, the
dialog records local undo steps).
"""
from __future__ import annotations

import html
from datetime import datetime
from functools import lru_cache, partial
from itertools import chain
from typing import Callable, Optional

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QBrush, QColor

from flograph.core import dates
from flograph.core.sheet.numfmt import format_value_as, parse_typed
from flograph.core.sheet.engine import exact_whole
from flograph.core.sheet.schema import (date_cell, day_cell, normalize_date,
                                        truth, typed_date, typed_number)
from flograph.core.sheet import validation as _validation
from flograph.core.sheet.values import read_number

from ..table_delegate import BAR_ROLE, DECOR_ROLE, ICON_ROLE, NOTE_ROLE
from flograph.core.sheet import (COLUMN_TYPES, FormulaError, Sheet,
                                 SheetEvaluator, format_value, is_formula,
                                 parse_sheet,
                                 rename_column_in_formulas, sheet_to_dict,
                                 translate, validate_cell)

#: What a locked page says to somebody who tries more than that there
LOCKED = "This page is locked, so only figures can be typed in."

_ERROR_TEXT = QColor("#f87171")
_INVALID_BG = QColor(239, 68, 68, 45)

# Resolving an enum attribute like `Qt.DisplayRole` goes through PySide6's
# metaclass and costs ~1.9us on this build. That is nothing once, and a great
# deal here: Qt asks `data()` for seven roles per visible cell per repaint, so
# the role cascade below ran ~2,300 times for one scroll of a 300-row sheet.
# Measured, the cascade alone was 11.0us of the 11.8us a `data()` call took —
# the sheet logic it guards was noise beside it. Bound to plain ints at import,
# the same cascade costs 0.07us, and a card scrolls at Qt's floor instead of
# three times over it. The same reasoning applies to the flag and brush
# constants: build them once, not per cell.
_DISPLAY = int(Qt.DisplayRole)
_EDIT = int(Qt.EditRole)
_CHECK_STATE = int(Qt.CheckStateRole)
_TOOLTIP = int(Qt.ToolTipRole)
_FOREGROUND = int(Qt.ForegroundRole)
_BACKGROUND = int(Qt.BackgroundRole)
_ALIGNMENT = int(Qt.TextAlignmentRole)

_CHECKED = Qt.Checked
_UNCHECKED = Qt.Unchecked
_ALIGN_NUMBER = int(Qt.AlignRight | Qt.AlignVCenter)
_ERROR_BRUSH = QBrush(_ERROR_TEXT)
_NEGATIVE_BRUSH = QBrush(QColor("#f87171"))
_FONT = int(Qt.FontRole)


_BOLD_FONT = []   # made on first use: a QFont wants the application up


def _bold_font():
    if not _BOLD_FONT:
        from PySide6.QtGui import QFont
        font = QFont()
        font.setBold(True)
        _BOLD_FONT.append(font)
    return _BOLD_FONT[0]


_FONTS: dict = {}     # (bold, italic, underline) -> QFont, made on first use
_BRUSHES: dict = {}   # "#rrggbb" -> QBrush


def _font(bold: bool, italic: bool, underline: bool):
    """A font setting only these three, so the view's own size and family
    still apply (Qt resolves a role's font against the view's)."""
    key = (bold, italic, underline)
    if key not in _FONTS:
        from PySide6.QtGui import QFont
        font = QFont()
        if bold:
            font.setBold(True)
        if italic:
            font.setItalic(True)
        if underline:
            font.setUnderline(True)
        _FONTS[key] = font
    return _FONTS[key]


def _wrap_if_lines(sheet: Sheet, row: int, col: int, text: str) -> None:
    """A cell given a line break (Alt+Enter, a paste) wraps, as Excel turns
    Wrap Text on for it — or its second line would be cut off."""
    if "\n" in text and not is_formula(text):
        fmt = sheet.styles.get((row, col)) or {}
        if not fmt.get("wrap"):
            sheet.set_cell_format(row, col, {**fmt, "wrap": True})


def _typed(text: str, spec, copied: bool = False,
           among: "Callable[[], bool]" = lambda: False) -> str:
    """What to store when `text` is typed or pasted into this column: £1,200
    as its number format has it, a date in one of this PC's own formats as
    ISO, and 45,000 without its comma. `copied` is text out of a grid, and not
    a person's typing. `among` says of an Auto column whether it has numbers
    only, and is asked if that makes a difference."""
    if spec.type == "date" and not is_formula(text):
        text = typed_date(text, copied)
    if not copied and spec.type in ("number", "integer", "auto"):
        number = typed_number(text)
        if number != text and (spec.type != "auto" or among()):
            text = number
    return parse_typed(text, spec.format)


def _numbers_only(texts) -> bool:
    """Whether there is nothing but numbers in these cells, as they are or as
    this PC writes them. Blank cells and formulas don't count."""
    return all(read_number(typed_number(text).strip()) is not None
               for text in texts if text.strip() and not is_formula(text))


def _brush(hex_color: str) -> QBrush:
    if hex_color not in _BRUSHES:
        _BRUSHES[hex_color] = QBrush(QColor(hex_color))
    return _BRUSHES[hex_color]


_ALIGN = {"left": int(Qt.AlignLeft | Qt.AlignVCenter),
          "center": int(Qt.AlignHCenter | Qt.AlignVCenter),
          "right": int(Qt.AlignRight | Qt.AlignVCenter)}
_INVALID_BRUSH = QBrush(_INVALID_BG)

_TRUE_WORDS = {"true", "yes", "y", "1", "t", "x", "✓", "on"}
_FALSE_WORDS = {"false", "no", "n", "0", "f", "off"}

_VIEW_FLAGS = Qt.ItemIsEnabled | Qt.ItemIsSelectable
_EDIT_FLAGS = _VIEW_FLAGS | Qt.ItemIsEditable
_CHECKABLE = Qt.ItemIsUserCheckable


def _frame_of(rows: list, columns: list):
    """These rows of computed values as a DataFrame, numbers as numbers, for
    `columns` as (name, type)."""
    import pandas as pd
    found = {}
    for c, (_, col_type) in enumerate(columns):
        values = [None if (v is None or v == ""
                           or isinstance(v, FormulaError)) else v
                  for v in (row[c] for row in rows)]
        series = pd.Series(values, dtype=object)
        if col_type not in ("text", "date", "bool"):
            exact = (None if any(isinstance(v, str) for v in values)
                     else exact_whole(values))
            numeric = (pd.to_numeric(series, errors="coerce")
                       if exact is None else pd.Series(exact))
            if int(numeric.notna().sum()) == int(series.notna().sum()):
                series = numeric
        found[c] = series
    frame = pd.DataFrame(found)
    frame.columns = [name for name, _ in columns]
    return frame


def _outside(value, col_type: str = "auto"):
    """A computed value as an Excel file has it: a date is text in here."""
    if isinstance(value, FormulaError):
        return value.code
    if value is None or isinstance(value, str) and not value.strip():
        return False if col_type == "bool" else None    # a box not ticked
    if col_type == "bool" and (said := truth(value)) is not None:
        return said
    if col_type == "date" and (day := date_cell(value)):
        return datetime.fromisoformat(day)
    return value


class SheetModel(QAbstractTableModel):
    """Display shows computed values; Edit round-trips raw cell sources."""

    sheet_edited = Signal(dict)   # the new sheet dict, after a user mutation
    freeze_changed = Signal()     # freeze panes moved (by the user or a sync)
    totals_changed = Signal()     # the Total Row was turned on/off or changed
    # a typed value that was turned away, by a column's Stop rule or a locked
    # page: row, col, text, why
    edit_refused = Signal(int, int, str, str)
    # the page the grid is on was locked, or unlocked
    lock_changed = Signal()
    # a group was folded or unfolded: view state, not an edit
    outline_changed = Signal()
    # rows were made taller or shorter by hand
    row_heights_changed = Signal()

    def __init__(self, sheet=None, parent=None) -> None:
        super().__init__(parent)
        self._sheet = parse_sheet(sheet) if sheet is not None else parse_sheet(None)
        self._date_order = dates.DAY
        # conditional formatting: the rules (Show Table's language, from the
        # node's `rules` param) and what they make of the current values
        self._rules_text = ""
        self._rules: list = []
        self._cf_clear()
        self._recalc()
        self._syncing = False
        self._read_only = False
        self._values_only = False

    # -------------------------------------------------------- date order

    def in_order(self):
        """`with model.in_order():` — dates read as this flow reads them."""
        return dates.using(self._date_order)

    def set_date_order(self, order: str) -> None:
        """Read 03/04/2026 as the flow does ("month", or else day first).
        The view says so, which knows whose table this is."""
        order = dates.MONTH if order == dates.MONTH else dates.DAY
        if order == self._date_order:
            return
        self._date_order = order
        self._recalc()
        if self._sheet.n_rows and self._sheet.n_cols:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(self._sheet.n_rows - 1, self._sheet.n_cols - 1))

    # ------------------------------------------------ conditional formatting

    def _recalc(self, changed=None) -> None:
        """Bring the values up to date. With `changed` — the (row, col)
        cells that are all that changed — only what reads them is
        re-evaluated (core/sheet/engine.SheetEvaluator); the evaluator
        itself falls back to a full pass when the change is structural."""
        evaluator = getattr(self, "_evaluator", None)
        with self.in_order():
            if changed is not None and evaluator is not None:
                self._result = evaluator.update(self._sheet, changed)
            else:
                self._evaluator = SheetEvaluator(self._sheet)
                self._result = self._evaluator.result
        self._cf_clear()

    def _cf_clear(self) -> None:
        self._cf_frame = None
        self._cf_columns: dict = {}
        self._cf_rows = None
        self._cf_cells: dict = {}
        self._cf_memo: dict = {}

    @property
    def rules_text(self) -> str:
        return self._rules_text

    def set_rules(self, text) -> None:
        """Conditional formatting, in the rules language Show Table uses
        (core/table_format.py): `Units scale green`, `Total bar blue`,
        `Status = Open => bg amber`. Rules only paint — they never change a
        value — so this repaints and nothing else."""
        text = str(text or "")
        if text == self._rules_text:
            return
        from flograph.core.table_format import (LAYOUT_MODES, TOTAL_MODES,
                                                parse_rules_lenient)
        rules, _errors = parse_rules_lenient(text)
        # layout and totals rules shape a Show Table; a grid has its own
        # widths, sorting and no totals, so those lines are left to it
        self._rules = [r for r in rules if r.mode not in LAYOUT_MODES
                       and r.mode not in TOTAL_MODES]
        self._rules_text = text
        self._cf_clear()
        if self._sheet.n_rows and self._sheet.n_cols:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(self._sheet.n_rows - 1, self._sheet.n_cols - 1))

    def _frame(self):
        """The computed values as a DataFrame, numbers as numbers — what the
        rule engine evaluates. Built on first need after a change."""
        if self._cf_frame is None:
            self._cf_frame = _frame_of(
                self._result.values,
                [(spec.name, spec.type) for spec in self._sheet.columns])
        return self._cf_frame

    @staticmethod
    def _row_rule(rule) -> bool:
        return rule.mode == "highlight" and rule.scope == "row"

    def _column_styles(self, col: int) -> list:
        found = self._cf_columns.get(col)
        if found is not None:
            return found
        from flograph.core.table_format import (column_matches, column_stats,
                                                evaluate_column)
        frame = self._frame()
        name = self._sheet.columns[col].name
        series = frame.iloc[:, col]
        stats = None
        found = []
        for i, rule in enumerate(self._rules):
            if self._row_rule(rule):
                continue
            if rule.columns and not column_matches(rule.columns, name):
                continue
            if stats is None:
                stats = column_stats(series)
            try:
                with self.in_order():
                    styles = evaluate_column(series, [rule], stats,
                                             frame=frame, memo=self._cf_memo)
            except Exception:
                # this runs inside data(), mid-paint: an exception escaping
                # here takes the process down. One rule that cannot be drawn
                # is skipped and the rest still are (as in PandasModel).
                continue
            found.append((i, styles))
        self._cf_columns[col] = found
        return found

    def _row_styles(self) -> list:
        if self._cf_rows is not None:
            return self._cf_rows
        from flograph.core.table_format import evaluate_rows
        found = []
        frame = self._frame()
        for i, rule in enumerate(self._rules):
            if not self._row_rule(rule):
                continue
            try:
                with self.in_order():
                    found.append((i, evaluate_rows(frame, [rule])))
            except Exception:
                continue
        self._cf_rows = found
        return found

    def cell_style(self, row: int, col: int):
        """The CellStyle the rules give a cell, or None. Every rule that
        touches it, top to bottom — a later line wins, as in Show Table."""
        if not self._rules:
            return None
        key = (row, col)
        if key in self._cf_cells:
            return self._cf_cells[key]
        parts = []
        for i, styles in self._column_styles(col):
            if row < len(styles) and styles[row] is not None:
                parts.append((i, styles[row]))
        for i, styles in self._row_styles():
            if row < len(styles) and styles[row] is not None:
                parts.append((i, styles[row]))
        style = None
        for _i, part in sorted(parts, key=lambda t: t[0]):
            style = part.over(style)
        self._cf_cells[key] = style
        return style

    @property
    def read_only(self) -> bool:
        return self._read_only

    def set_read_only(self, flag: bool) -> None:
        """Linked mode: the grid displays upstream data and refuses edits."""
        if self._read_only != bool(flag):
            self._read_only = bool(flag)
            if self._sheet.n_rows and self._sheet.n_cols:
                self.dataChanged.emit(
                    self.index(0, 0),
                    self.index(self._sheet.n_rows - 1, self._sheet.n_cols - 1))

    @property
    def values_only(self) -> bool:
        return self._values_only

    def set_values_only(self, flag: bool) -> None:
        """On a locked page: read only, but for figures in cells that are
        there and hold no formula. So whatever else is ever added to the grid
        is off there, until it asks `_turned_away` too."""
        if self._values_only != bool(flag):
            self._values_only = bool(flag)
            self.set_read_only(flag)
            self.lock_changed.emit()

    def why_not(self, cells) -> str:
        """Why these (row, column, text) can't go in on a locked page, or ""
        where they can."""
        if not self._values_only:
            return ""
        sheet = self._sheet
        for row, col, text in cells:
            if not (0 <= row < sheet.n_rows and 0 <= col < sheet.n_cols):
                why = "That needs more rows or columns than the table has."
            elif is_formula(sheet.cell(row, col)):
                why = (f"Row {row + 1} of “{sheet.columns[col].name}” holds "
                       f"a formula.")
            elif text.lstrip().startswith("="):
                why = "A figure can't begin with “=”."
            else:
                continue
            return f"{LOCKED} {why}"
        return ""

    def _turned_away(self, cells, at=None, text: str = "") -> bool:
        """Whether nothing of this is written, as `cells` for why_not. What
        was typed `at` a cell goes back there to be put right."""
        if not self._read_only:
            return False
        if not self._values_only:
            return True
        why = self.why_not(cells)
        if why and at is not None:
            self.edit_refused.emit(*at, text,
                                   html.escape(why, quote=False))
        return bool(why)

    # ------------------------------------------------------------- access

    @property
    def sheet(self) -> Sheet:
        return self._sheet

    @property
    def evaluator(self):
        """The formula evaluator: what each formula reads and what reads
        each cell — formula auditing asks it."""
        return getattr(self, "_evaluator", None)

    def sheet_dict(self) -> dict:
        return sheet_to_dict(self._sheet)

    def column_type(self, col: int) -> str:
        if 0 <= col < self._sheet.n_cols:
            return self._sheet.columns[col].type
        return "auto"

    def column_choices(self, col: int) -> tuple[list[str], bool]:
        """A column's dropdown list and whether it is strict."""
        if 0 <= col < self._sheet.n_cols:
            spec = self._sheet.columns[col]
            return list(spec.choices), spec.strict
        return [], False

    def _invalid(self, row: int, col: int, source: str) -> Optional[str]:
        spec = self._sheet.columns[col]
        if spec.type != "date" and not spec.validation:     # most cells
            return validate_cell(source, spec.type, spec.choices, spec.strict)
        with self.in_order():
            problem = validate_cell(source, spec.type, spec.choices,
                                    spec.strict)
            if problem or not spec.validation:
                return problem
            return _validation.check(day_cell(source, spec.type),
                                     spec.validation,
                                     self._row_has_data(row))

    def _formatted(self, value, fmt):
        """`value` as its column's number or date format shows it."""
        if not isinstance(value, str):      # a date is text here
            return format_value_as(value, fmt)
        with self.in_order():
            return format_value_as(value, fmt)

    def _row_has_data(self, row: int) -> bool:
        return any(text.strip() for text in self._sheet.rows[row])

    def cell_problem(self, row: int, col: int) -> Optional[str]:
        """What is wrong with a cell — a formula error, a value that doesn't
        fit its column's type or list, or a broken validation rule."""
        if not (0 <= row < self._sheet.n_rows
                and 0 <= col < self._sheet.n_cols):
            return None
        return (self._result.errors.get((row, col))
                or self._invalid(row, col, self._sheet.cell(row, col)))

    def problem_cells(self) -> list[tuple[int, int]]:
        """Every cell with a problem, row by row."""
        return [(r, c) for r in range(self._sheet.n_rows)
                for c in range(self._sheet.n_cols)
                if self.cell_problem(r, c)]

    def column_validation(self, col: int) -> Optional[dict]:
        if 0 <= col < self._sheet.n_cols:
            rule = self._sheet.columns[col].validation
            return dict(rule) if rule else None
        return None

    def set_column_validation(self, cols, rule) -> None:
        """Give columns a validation rule (None to remove it), one undo
        step. Values are untouched; only what is flagged changes."""
        if self._read_only:
            return
        rule = _validation.clean(rule)
        cols = [c for c in cols if 0 <= c < self._sheet.n_cols]
        if not cols:
            return

        def mutate(sheet: Sheet) -> None:
            for col in cols:
                sheet.columns[col].validation = dict(rule) if rule else None

        self._structural(mutate)

    def cell_source(self, row: int, col: int) -> str:
        if 0 <= row < self._sheet.n_rows and 0 <= col < self._sheet.n_cols:
            return self._sheet.cell(row, col)
        return ""

    def fill_source(self, row: int, col: int) -> str:
        """A cell as a fill goes on from it: after 12-05-26 comes the next
        day in a Date column, and elsewhere the next code."""
        with self.in_order():
            return day_cell(self.cell_source(row, col), self.column_type(col))

    def cell_error(self, row: int, col: int) -> Optional[str]:
        return self._result.errors.get((row, col))

    def computed_value(self, row: int, col: int):
        """The cell's computed value (number, text, bool, None or a
        FormulaError) — before any number format."""
        if 0 <= row < self._sheet.n_rows and 0 <= col < self._sheet.n_cols:
            return self._result.values[row][col]
        return None

    def value_text(self, row: int, col: int) -> str:
        """Computed display text, unformatted (what a copy, a filter and
        Paste Values carry — a number format is how it reads, not what it
        is)."""
        if 0 <= row < self._sheet.n_rows and 0 <= col < self._sheet.n_cols:
            return format_value(self._result.values[row][col])
        return ""

    def set_sheet(self, sheet) -> None:
        """Sync in externally-changed data (param change, undo/redo, the
        refresh at the end of a linked run).

        When the grid keeps its layout, the new values go in as a data
        change rather than a model reset. A reset drops the selection, the
        scroll position and any cell being typed into — bearable for an undo
        the user just asked for, but a linked table also gets one of these
        every time a run finishes, which on a slow flow arrives long after
        the edit that caused it and throws the user out of wherever they had
        moved on to.
        """
        parsed = parse_sheet(sheet)
        # the helper tables on offer aren't part of the sheet's saved
        # form, so a newly wired helper changes nothing the check below sees
        self._sheet.helpers = [dict(h) for h in parsed.helpers]
        before, parsed.before, self._sheet.before = parsed.before, None, None
        same = sheet_to_dict(parsed) == sheet_to_dict(self._sheet)
        parsed.before = self._sheet.before = before     # not in the grid
        if same and parsed.stops == self._sheet.stops:
            return
        # folds are view state: a group over the same rows stays folded
        # through an undo or a linked refresh
        folded = {(g.start, g.end) for g in self._sheet.groups
                  if g.collapsed}
        for group in parsed.groups:
            group.collapsed = (group.start, group.end) in folded
        froze = ((parsed.freeze_rows, parsed.freeze_cols)
                 != (self._sheet.freeze_rows, self._sheet.freeze_cols))
        in_place = self._same_layout(parsed)
        changed = self._changed_cells(parsed) if in_place else None
        self._syncing = True
        try:
            if not in_place:
                self.beginResetModel()
            self._sheet = parsed
            self._recalc(changed)
            if in_place:
                self.dataChanged.emit(
                    self.index(0, 0),
                    self.index(self._sheet.n_rows - 1,
                               self._sheet.n_cols - 1))
            else:
                self.endResetModel()
        finally:
            self._syncing = False
        if froze:
            self.freeze_changed.emit()
        self.totals_changed.emit()

    def _changed_cells(self, other: Sheet) -> Optional[list]:
        """The cells whose text differs between the grid's sheet and
        `other` (same shape), or None when the columns themselves differ —
        names, types — so only a full recalculation will do."""
        if [(c.name, c.type) for c in other.columns] != [
                (c.name, c.type) for c in self._sheet.columns]:
            return None
        changed = []
        for r, (new, old) in enumerate(zip(other.rows, self._sheet.rows)):
            if new != old:
                changed.extend((r, c) for c, (a, b) in enumerate(zip(new, old))
                               if a != b)
        return changed

    def _same_layout(self, other: Sheet) -> bool:
        """Can `other` replace the current sheet without a model reset?

        Only when the shape holds and every column keeps its name, type and
        stored width. Width is in there because the view applies stored
        widths on reset and nowhere else, so a change to one has to go the
        long way round; a linked refresh carries the widths through the
        merge unchanged, which is the case this fast path exists for.
        """
        if (other.n_rows != self._sheet.n_rows
                or other.n_cols != self._sheet.n_cols
                or not other.n_rows or not other.n_cols):
            return False
        return (other.show_totals == self._sheet.show_totals
                and other.freeze_rows == self._sheet.freeze_rows
                and other.freeze_cols == self._sheet.freeze_cols
                and all(new.name == old.name and new.type == old.type
                        and new.width == old.width
                        and new.choices == old.choices
                        and new.strict == old.strict
                        and new.format == old.format
                        and new.total == old.total
                        and new.validation == old.validation
                        for new, old in zip(other.columns,
                                            self._sheet.columns)))

    # ------------------------------------------------------ Qt model API

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else self._sheet.n_rows

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else self._sheet.n_cols

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        # the row header asks per visible row, so the same int-compare rule
        # as data() applies here
        role = int(role)
        if orientation == Qt.Horizontal:
            if role == _DISPLAY and section < self._sheet.n_cols:
                return self._sheet.columns[section].name
            if role == _TOOLTIP and section < self._sheet.n_cols:
                from flograph.core.sheet import col_letters
                col = self._sheet.columns[section]
                return (f"{col.name} — column {col_letters(section)}, "
                        f"type: {col.type} — reference as [@{col.name}]")
        elif role == _DISPLAY:
            return section + 1   # the same 1-based numbers formulas use
        return None

    def _has_formula(self, index) -> bool:
        return is_formula(self.cell_source(index.row(), index.column()))

    def flags(self, index):
        if self._read_only and (not self._values_only
                                or self._has_formula(index)):
            return _VIEW_FLAGS
        flags = _EDIT_FLAGS
        if (self.column_type(index.column()) == "bool"
                and not self._has_formula(index)):
            flags |= _CHECKABLE
        return flags

    def data(self, index, role=Qt.DisplayRole):
        # int() once, then integer compares: see the role constants above for
        # why this shape rather than `role == Qt.DisplayRole`
        role = int(role)
        row, col = index.row(), index.column()
        if not (0 <= row < self._sheet.n_rows and 0 <= col < self._sheet.n_cols):
            return None
        if role == NOTE_ROLE:
            return self._sheet.notes.get((row, col))
        source = self._sheet.cell(row, col)
        value = self._result.values[row][col]
        col_type = self.column_type(col)
        bool_check = col_type == "bool" and not is_formula(source)

        fmt = self._sheet.columns[col].format
        style = self.cell_style(row, col) if self._rules else None
        if role == _DISPLAY:
            if bool_check:
                return ""   # the checkbox is the display
            if style is not None:
                if style.hide_value:
                    return ""     # an `only` rule: the format is the cell
                if style.text is not None:
                    return style.text
            if fmt is not None:
                shown = self._formatted(value, fmt)
                if shown is not None:
                    return shown[0]
            return format_value(value)
        if role == _EDIT:
            return source
        if role == _CHECK_STATE and bool_check:
            # a blank bool cell is an unticked box, as in Excel — and goes
            # down the flow as FALSE (nodes/io/table.py), so what it shows
            # and what it sends agree
            return _CHECKED if truth(source) else _UNCHECKED
        if role == _TOOLTIP:
            note = self._sheet.notes.get((row, col))
            tip = self._cell_tip(row, col, source, style)
            if note:
                # the note first, as Excel's box shows it; what the cell
                # would say anyway under a line
                body = html.escape(note).replace("\n", "<br>")
                return (f"<b>Note</b><br>{body}"
                        + (f"<hr>{html.escape(tip)}" if tip else ""))
            return tip
        if role == _FOREGROUND:
            if isinstance(value, FormulaError):
                return _ERROR_BRUSH
            if style is not None and style.fg:
                return QBrush(QColor(style.fg))
            if fmt is not None:
                shown = self._formatted(value, fmt)
                if shown is not None and shown[1]:
                    return _NEGATIVE_BRUSH
            own = self._sheet.styles.get((row, col))
            if own and "color" in own:
                return _brush(own["color"])
            if (own and "fill" in own and not (style is not None
                                                and style.bg)
                    and not self._invalid(row, col, source)):
                # a fill without a chosen text colour: text that reads on
                # it (the theme's light text vanishes on a pale fill)
                from flograph.core.table_format import readable_fg
                return _brush(readable_fg(own["fill"]))
            return None
        if role == _BACKGROUND:
            if self._invalid(row, col, source):
                return _INVALID_BRUSH
            if style is not None and style.bg:
                return QBrush(QColor(style.bg))
            own = self._sheet.styles.get((row, col))
            if own and "fill" in own:
                return _brush(own["fill"])
            return None
        if role == _FONT:
            # the cell's own bold/italic/underline, with a conditional
            # rule's bold on top
            own = self._sheet.styles.get((row, col)) or {}
            bold = bool(own.get("b")) or bool(style is not None
                                              and style.bold)
            italic, underline = bool(own.get("i")), bool(own.get("u"))
            if bold or italic or underline:
                return _font(bold, italic, underline)
            return None
        if role == _ALIGNMENT:
            own = self._sheet.styles.get((row, col))
            if own and "align" in own:
                return _ALIGN[own["align"]]
        if style is not None:
            if role == BAR_ROLE:
                return ((style.bar, style.bar_color, style.bar_mode)
                        if style.bar is not None else None)
            if role == DECOR_ROLE:
                return ((style.decorations, style.pill, style.pill_fg)
                        if (style.decorations or style.pill) else None)
            if role == ICON_ROLE:
                if style.decorations:
                    first = style.decorations[0]
                    return (first.text, first.color)
                return None
        if role == _ALIGNMENT:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return _ALIGN_NUMBER
            return None
        return None

    def _cell_tip(self, row: int, col: int, source: str, style):
        error = self._result.errors.get((row, col))
        if error:
            return error
        invalid = self._invalid(row, col, source)
        if invalid:
            return invalid
        if style is not None and style.tooltip:
            return style.tooltip
        if is_formula(source):
            return source
        return None

    def setData(self, index, value, role=Qt.EditRole) -> bool:
        row, col = index.row(), index.column()
        text = "" if value is None else str(value)
        if self._turned_away([(row, col, text)], (row, col), text):
            return False
        if not (0 <= row < self._sheet.n_rows and 0 <= col < self._sheet.n_cols):
            return False
        if role == Qt.CheckStateRole:
            checked = Qt.CheckState(value) == Qt.Checked
            return self._set_cell_text(row, col, "TRUE" if checked else "FALSE")
        if role == Qt.EditRole:
            rule = self._sheet.columns[col].validation
            if rule and rule.get("stop"):
                # Excel's Stop alert: a typed value that breaks the rule is
                # turned away (the view puts the editor back to try again)
                typed = _typed(text, self._sheet.columns[col],
                               text == self._sheet.cell(row, col),
                               lambda: self._has_numbers(col))
                row_has_data = typed.strip() != "" or any(
                    t.strip() for i, t in enumerate(self._sheet.rows[row])
                    if i != col)
                with self.in_order():
                    why = _validation.check(
                        day_cell(typed, self._sheet.columns[col].type), rule,
                        row_has_data)
                if why:
                    self.edit_refused.emit(row, col, text, why)
                    return False
            return self._set_cell_text(row, col, text)
        return False

    def _set_cell_text(self, row: int, col: int, text: str) -> bool:
        was = self._sheet.cell(row, col)
        text = _typed(text, self._sheet.columns[col], text == was,
                      lambda: self._has_numbers(col))
        if text == was:
            again = len(self._sheet.again)
            self._sheet.type_cell(row, col, text)
            if len(self._sheet.again) > again and not self._syncing:
                self.sheet_edited.emit(self.sheet_dict())
            return True
        self._sheet.set_cell(row, col, text)
        _wrap_if_lines(self._sheet, row, col, text)
        self._after_mutation(changed=[(row, col)])
        return True

    def _has_numbers(self, col: int) -> bool:
        """Whether a number goes with what this column holds, if anything."""
        return _numbers_only(row[col] for row in self._sheet.rows)

    # -------------------------------------------------------- cell edits

    def set_cells(self, origin: tuple[int, int], block: list[list[str]],
                  cell_formats=None, copied: bool = False,
                  as_text=()) -> None:
        """Write a rectangular block of raw sources at origin, growing the
        grid as needed. A None in the block leaves that cell alone (Paste
        Special's Skip Blanks). `cell_formats`, when given, is a matching block
        of cell formats laid down in the same edit: a dict sets one, None
        clears it, False leaves it. `copied` says the texts came out of a
        grid (see _typed). The columns in `as_text` become of type Text. One
        mutation -> one undo step. On a locked page only the texts go in."""
        row0, col0 = origin
        if self._turned_away((row0 + r, col0 + c, text)
                             for r, row in enumerate(block)
                             for c, text in enumerate(row) if text is not None):
            return
        if not block or all(text is None for row in block for text in row):
            return
        if self._values_only:
            cell_formats, as_text = None, ()
        specs = self._sheet.columns

        @lru_cache(None)
        def among(dc: int) -> bool:
            return self._has_numbers(col0 + dc) and _numbers_only(
                row[dc] for row in block
                if dc < len(row) and row[dc] is not None)
        block = [[_typed(text, specs[col0 + dc], copied,
                         partial(among, dc))
                  if text is not None and col0 + dc < len(specs)
                  and col0 + dc not in as_text else text
                  for dc, text in enumerate(row)] for row in block]

        def mutate(sheet: Sheet) -> None:
            self._paste_into(sheet, row0, col0, block, cell_formats)
            for col in as_text:
                sheet.set_column_type(col, "text")
        self._structural(mutate, reset=not self._values_only)

    @staticmethod
    def _paste_into(sheet: Sheet, row0: int, col0: int,
                    block: list[list[str]], cell_formats=None) -> None:
        sheet.ensure_size(row0 + len(block),
                          col0 + max(len(r) for r in block))
        for dr, row in enumerate(block):
            for dc, text in enumerate(row):
                if text is not None:
                    sheet.type_cell(row0 + dr, col0 + dc, text)
                    if not cell_formats:
                        _wrap_if_lines(sheet, row0 + dr, col0 + dc, text)
        for dr, row in enumerate(cell_formats or ()):
            for dc, fmt in enumerate(row):
                if fmt is not False:
                    sheet.set_cell_format(row0 + dr, col0 + dc, fmt)

    def fill_cells(self, cells, text: str, anchor: tuple[int, int]) -> None:
        """Ctrl+Enter: `text`, typed at `anchor`, into every one of `cells`
        as one edit — a formula's relative references shift for each cell,
        as they would if it were copied there. Like paste, a value that
        breaks a Stop rule is flagged, not refused."""
        if self._turned_away([(r, c, text) for r, c in cells], anchor, text):
            return
        cells = [(r, c) for r, c in cells
                 if 0 <= r < self._sheet.n_rows and 0 <= c < self._sheet.n_cols]
        if not cells:
            return

        among = lru_cache(None)(self._has_numbers)

        def mutate(sheet: Sheet) -> None:
            for r, c in cells:
                value = translate(text, r - anchor[0], c - anchor[1])
                sheet.type_cell(r, c, _typed(value, sheet.columns[c],
                                             among=partial(among, c)))
                _wrap_if_lines(sheet, r, c, value)
        self._structural(mutate, reset=False)

    def split_column(self, col: int, parts: list[list[str]],
                     names: list[str], keep: bool) -> None:
        """Text to Columns as one undo step: `parts` (a row of parts per
        row) land in new columns right of `col`, named `names`. Unless
        `keep`, the first part replaces the column itself, which then
        holds plain text (auto type, no format, list or rule)."""
        if self._read_only or not parts or not names:
            return
        if not 0 <= col < self._sheet.n_cols:
            return
        width = len(names)

        def mutate(sheet: Sheet) -> None:
            first = col + 1 if keep else col
            extra = width if keep else width - 1
            for i in range(extra):
                sheet.insert_column(col + 1 + i, names[i + (0 if keep
                                                            else 1)])
            if not keep:
                spec = sheet.columns[col]
                old = spec.name
                if names[0] != old:
                    # formulas follow the column, as on a rename
                    sheet.rename_column(col, names[0])
                    for row in sheet.rows:
                        for c, text in enumerate(row):
                            if is_formula(text):
                                row[c] = rename_column_in_formulas(
                                    text, old, names[0])
                spec.type = "auto"
                spec.format = spec.validation = None
                spec.choices, spec.strict = [], False
            for r, row in enumerate(parts[:sheet.n_rows]):
                for i in range(width):
                    sheet.set_cell(r, first + i,
                                   row[i] if i < len(row) else "")
        self._structural(mutate)

    # ------------------------------------------------------ defined names

    @property
    def names(self) -> dict:
        return self._sheet.names

    def define_name(self, name: str, target: str,
                    replacing=None) -> None:
        """Add or change a name (one undo step). `replacing` is the name
        being changed, which may be renamed."""
        if self._read_only:
            return

        def mutate(sheet: Sheet) -> None:
            names = dict(sheet.names)
            if replacing:
                names.pop(replacing, None)
            names[name] = target
            sheet.names = names
            if replacing and replacing != name:
                # formulas follow a renamed name, as they follow a column
                from flograph.core.sheet.names import rename_in_formula
                for row in sheet.rows:
                    for c, text in enumerate(row):
                        if is_formula(text):
                            row[c] = rename_in_formula(text, replacing, name)
        self._structural(mutate, reset=False)

    def delete_name(self, name: str) -> None:
        if self._read_only or name not in self._sheet.names:
            return

        def mutate(sheet: Sheet) -> None:
            sheet.names = {k: v for k, v in sheet.names.items()
                           if k != name}
        self._structural(mutate, reset=False)

    def name_box(self, name: str):
        """(row0, col0, row1, col1) a name covers, or None."""
        from flograph.core.sheet.names import target_box
        target = next((t for n, t in self._sheet.names.items()
                       if n.casefold() == name.casefold()), None)
        return target_box(target) if target else None

    def name_value_text(self, name: str) -> str:
        """What a name holds now, for the Name Manager."""
        box = self.name_box(name)
        if box is None:
            return "#REF!"
        r0, c0, r1, c1 = box
        if (r0, c0) == (r1, c1):
            return self.value_text(r0, c0)
        shown = [self.value_text(r, c) for r in range(r0, min(r1 + 1,
                                                              r0 + 4))
                 for c in range(c0, min(c1 + 1, c0 + 4))]
        cells = (r1 - r0 + 1) * (c1 - c0 + 1)
        return "{" + ", ".join(shown[:4]) + (", …" if cells > 4 else "") \
            + f"}}  ({cells} cells)"

    # ------------------------------------------------- hidden rows, cols

    @property
    def hidden_rows(self) -> set:
        return self._sheet.hidden_rows

    def column_hidden(self, col: int) -> bool:
        return (0 <= col < self._sheet.n_cols
                and self._sheet.columns[col].hidden)

    def hide_rows(self, rows) -> bool:
        """Hide rows, one undo step; refuses to hide every row."""
        rows = {r for r in rows if 0 <= r < self._sheet.n_rows}
        new = self._sheet.hidden_rows | rows
        if self._read_only or not rows or new == self._sheet.hidden_rows \
                or len(new) >= self._sheet.n_rows:
            return False

        def mutate(sheet: Sheet) -> None:
            sheet.hidden_rows = set(new)
        self._structural(mutate, reset=False)
        return True

    def unhide_rows(self, rows=None) -> bool:
        """Show hidden rows again — these, or every one."""
        gone = (set(self._sheet.hidden_rows) if rows is None
                else self._sheet.hidden_rows & set(rows))
        if self._read_only or not gone:
            return False

        def mutate(sheet: Sheet) -> None:
            sheet.hidden_rows = sheet.hidden_rows - gone
        self._structural(mutate, reset=False)
        return True

    def hide_columns(self, cols) -> bool:
        cols = {c for c in cols if 0 <= c < self._sheet.n_cols
                and not self._sheet.columns[c].hidden}
        shown = sum(1 for c in self._sheet.columns if not c.hidden)
        if self._read_only or not cols or len(cols) >= shown:
            return False

        def mutate(sheet: Sheet) -> None:
            for c in cols:
                sheet.columns[c].hidden = True
        self._structural(mutate, reset=False)
        return True

    def unhide_columns(self, cols=None) -> bool:
        cols = [c for c in (range(self._sheet.n_cols) if cols is None
                            else cols)
                if 0 <= c < self._sheet.n_cols
                and self._sheet.columns[c].hidden]
        if self._read_only or not cols:
            return False

        def mutate(sheet: Sheet) -> None:
            for c in cols:
                sheet.columns[c].hidden = False
        self._structural(mutate, reset=False)
        return True

    # ---------------------------------------------------- grouped rows

    @property
    def groups(self) -> list:
        return self._sheet.groups

    def group_rows(self, start: int, end: int):
        """Data ▸ Group: rows start..end become a group, one undo step.
        Returns why not, or None."""
        from flograph.core.sheet.outline import add_group
        if self._read_only:
            return "The table is read-only."
        added = add_group(self._sheet.groups, start, end,
                          self._sheet.n_rows)
        if isinstance(added, str):
            return added

        def mutate(sheet: Sheet) -> None:
            sheet.groups = added
        self._structural(mutate, reset=False)
        self.outline_changed.emit()
        return None

    def ungroup_rows(self, start: int, end: int) -> bool:
        from flograph.core.sheet.outline import remove_group
        if self._read_only:
            return False
        kept = remove_group(self._sheet.groups, start, end)
        if len(kept) == len(self._sheet.groups):
            return False

        def mutate(sheet: Sheet) -> None:
            sheet.groups = kept
        self._structural(mutate, reset=False)
        self.outline_changed.emit()
        return True

    def clear_outline(self) -> None:
        if self._read_only or not self._sheet.groups:
            return

        def mutate(sheet: Sheet) -> None:
            sheet.groups = []
        self._structural(mutate, reset=False)
        self.outline_changed.emit()

    def set_folded(self, groups, folded: bool) -> None:
        """Fold or unfold groups. View state — not an edit: nothing goes
        out of date and nothing lands on the undo stack."""
        changed = False
        for group in groups:
            if group.collapsed != folded:
                group.collapsed = folded
                changed = True
        if changed:
            self.outline_changed.emit()

    # ----------------------------------------------------- cell formats

    def cell_format(self, row: int, col: int) -> dict:
        return dict(self._sheet.styles.get((row, col)) or {})

    def format_cells(self, cells, **changes) -> None:
        """Lay `changes` (b/i/u True or False, fill/color a hex or None,
        align a side or None) over each cell's own format — one undo
        step. Display only."""
        from flograph.core.sheet.cellfmt import merged
        if self._read_only:
            return
        cells = [(r, c) for r, c in cells
                 if 0 <= r < self._sheet.n_rows and 0 <= c < self._sheet.n_cols]
        new = {cell: merged(self._sheet.styles.get(cell), changes)
               for cell in cells}
        if all(new[cell] == self._sheet.styles.get(cell) for cell in cells):
            return

        def mutate(sheet: Sheet) -> None:
            for cell, fmt in new.items():
                sheet.set_cell_format(*cell, fmt)
        self._structural(mutate, reset=False)

    def clear_formats(self, cells) -> None:
        cells = [cell for cell in cells if cell in self._sheet.styles]
        if self._read_only or not cells:
            return

        def mutate(sheet: Sheet) -> None:
            for cell in cells:
                sheet.styles.pop(cell, None)
        self._structural(mutate, reset=False)

    def paste_formats(self, origin: tuple[int, int], block) -> None:
        """Lay a copied block of formats (None for a plain cell) at
        `origin` — Excel's paste carrying formats along. One undo step."""
        if self._read_only or not block:
            return
        row0, col0 = origin

        def mutate(sheet: Sheet) -> None:
            for dr, line in enumerate(block):
                for dc, fmt in enumerate(line):
                    if fmt is not False:          # False: leave this cell
                        sheet.set_cell_format(row0 + dr, col0 + dc, fmt)
        self._structural(mutate, reset=False)

    # ------------------------------------------------------------ notes

    def note(self, row: int, col: int) -> str:
        return self._sheet.note(row, col)

    def note_cells(self) -> list[tuple[int, int]]:
        return sorted(self._sheet.notes)

    def set_note(self, row: int, col: int, text: str) -> None:
        """Write, change or (blank text) take off a cell's note — one undo
        step. A note never changes the value or what flows on."""
        if self._read_only:
            return
        if (text or "").strip() == self._sheet.note(row, col):
            return
        self._structural(lambda sheet: sheet.set_note(row, col, text),
                         reset=False)

    def delete_notes(self, cells) -> None:
        cells = [cell for cell in cells if cell in self._sheet.notes]
        if self._read_only or not cells:
            return

        def mutate(sheet: Sheet) -> None:
            for cell in cells:
                sheet.notes.pop(cell, None)
        self._structural(mutate, reset=False)

    def clear_cells(self, cells) -> None:
        if self._turned_away((r, c, "") for r, c in cells):
            return
        cells = [(r, c) for r, c in cells
                 if 0 <= r < self._sheet.n_rows and 0 <= c < self._sheet.n_cols]
        if not any(self._sheet.cell(r, c) for r, c in cells):
            return
        for r, c in cells:
            self._sheet.set_cell(r, c, "")
        self._after_mutation()

    def fill_down(self, row0: int, row1: int, cols, rows=None) -> None:
        """Fill each selected column down from its top row, shifting
        relative formula references per row like Excel's Ctrl+D. `rows` are
        the ones to fill where it isn't all of them."""
        if self._read_only:
            return
        if row1 <= row0:
            return
        changed = False
        for col in cols:
            top = self._sheet.cell(row0, col)
            for row in range(row0 + 1, row1 + 1) if rows is None else rows:
                text = translate(top, row - row0, 0)
                if self._sheet.cell(row, col) != text:
                    self._sheet.set_cell(row, col, text)
                    changed = True
        if changed:
            self._after_mutation()

    def fill_right(self, col0: int, col1: int, rows, cols=None) -> None:
        """Ctrl+R: fill each selected row rightwards from its left cell,
        shifting relative references per column. `cols` as `rows` in
        fill_down."""
        if self._read_only or col1 <= col0:
            return
        changed = False
        for row in rows:
            left = self._sheet.cell(row, col0)
            for col in range(col0 + 1, col1 + 1) if cols is None else cols:
                text = translate(left, 0, col - col0)
                if self._sheet.cell(row, col) != text:
                    self._sheet.set_cell(row, col, text)
                    changed = True
        if changed:
            self._after_mutation()

    def fill_lines(self, source: tuple, target: tuple, series: bool = False,
                   on_show=None):
        """What the fill handle writes when it extends `source` (r0, c0, r1,
        c1) to `target`, which grows it in one direction, by Excel's AutoFill
        rules (core/sheet/fill.py): a list of ((row, column), text) for each
        column filled down, or row filled across. `on_show(rows, cols)` gives
        those the fill takes, where it isn't all of them."""
        from flograph.core.sheet.fill import fill_values
        on_show = on_show or (lambda rows, cols: (list(rows), list(cols)))
        sr0, sc0, sr1, sc1 = source
        tr0, tc0, tr1, tc1 = target
        rows, cols = on_show(range(sr0, sr1 + 1), range(sc0, sc1 + 1))
        down = tr1 > sr1 or tr0 < sr0
        first, last, start, end = ((sr0, sr1, tr0, tr1) if down
                                   else (sc0, sc1, tc0, tc1))
        back = end <= last
        new = (range(first - 1, start - 1, -1) if back
               else range(last + 1, end + 1))
        new = on_show(new, ())[0] if down else on_show((), new)[1]
        seeds, lines = (rows, cols) if down else (cols, rows)
        along = (seeds[::-1] if back else seeds) + new
        for line in lines:
            cells = [(at, line) if down else (line, at) for at in along]
            seed = [self.fill_source(*cell) for cell in cells[:len(seeds)]]
            yield list(zip(cells[len(seeds):], fill_values(
                seed, len(new), along="row" if down else "col",
                backwards=back, series=series, places=along)))

    def fill_range(self, source: tuple, target: tuple,
                   series: bool = False, on_show=None) -> None:
        """The fill handle: write `fill_lines`. Past the last row or column
        the grid grows. One mutation, so one undo step."""
        if self._read_only:
            return

        def mutate(sheet: Sheet) -> None:
            lines = list(self.fill_lines(source, target, series, on_show))
            sheet.ensure_size(target[2] + 1, target[3] + 1)
            for line in lines:
                for (row, col), text in line:
                    sheet.set_cell(row, col, text)

        grows = (target[2] >= self._sheet.n_rows
                 or target[3] >= self._sheet.n_cols)
        self._structural(mutate, reset=grows)

    def replace_all(self, find: str, replace: str, *, match_case=False,
                    whole_cell=False, cells=None) -> int:
        """Replace text in cell sources (formulas included, as Excel does
        when looking in formulas). One undo step; returns how many cells
        changed. `cells` limits it to those (row, col) pairs."""
        if self._read_only or not find:
            return 0
        import re
        flags = 0 if match_case else re.IGNORECASE
        pattern = re.compile(
            ("^" + re.escape(find) + "$") if whole_cell else re.escape(find),
            flags)
        targets = (list(cells) if cells is not None else
                   [(r, c) for r in range(self._sheet.n_rows)
                    for c in range(self._sheet.n_cols)])
        changes = {}
        for r, c in targets:
            if not (0 <= r < self._sheet.n_rows and 0 <= c < self._sheet.n_cols):
                continue
            old = self._sheet.cell(r, c)
            new = pattern.sub(lambda _m: replace, old)
            if new != old:
                changes[(r, c)] = new
        if changes:
            def mutate(sheet: Sheet) -> None:
                for (r, c), text in changes.items():
                    sheet.set_cell(r, c, text)
            self._structural(mutate, reset=False)
        return len(changes)

    # ---------------------------------------------------- structural ops

    def insert_rows_at(self, at: int, count: int = 1) -> None:
        if self._read_only:
            return
        self.beginInsertRows(QModelIndex(), at, at + count - 1)
        self._sheet.insert_rows(at, count)
        self.endInsertRows()
        self._after_mutation(reset=False)

    def insert_columns_at(self, at: int, count: int = 1) -> None:
        if self._read_only:
            return
        self.beginInsertColumns(QModelIndex(), at, at + count - 1)
        for _ in range(count):
            self._sheet.insert_column(at)
        self.endInsertColumns()
        self._after_mutation(reset=False)

    def remove_rows_at(self, indices) -> None:
        if self._read_only:
            return
        indices = [i for i in indices if 0 <= i < self._sheet.n_rows]
        if not indices or len(set(indices)) >= self._sheet.n_rows:
            return   # never remove the last row
        self._structural(lambda sheet: sheet.remove_rows(indices))

    def remove_columns_at(self, indices) -> None:
        if self._read_only:
            return
        indices = [i for i in indices if 0 <= i < self._sheet.n_cols]
        if not indices or len(set(indices)) >= self._sheet.n_cols:
            return   # never remove the last column
        self._structural(lambda sheet: sheet.remove_columns(indices))

    def move_rows(self, indices, to: int) -> None:
        """Move rows as a block to start at `to`, each with its formulas
        still reading their own row, as after a sort."""
        if self._read_only:
            return
        self._structural(lambda sheet: sheet.move_rows(indices, to))

    def move_columns(self, indices, to: int, first=()) -> tuple[list, str]:
        """Sheet.move_columns as one edit."""
        done = list(indices), ""
        if self._read_only:
            return done

        def mutate(sheet: Sheet) -> None:
            nonlocal done
            done = sheet.move_columns(indices, to, first)

        self._structural(mutate)
        return done

    def column_choice_source(self, col: int) -> Optional[dict]:
        """Where a column's dropdown list is read from — {"input", "column"}
        of a helper table — or None for a typed list."""
        if 0 <= col < self._sheet.n_cols:
            source = self._sheet.columns[col].choices_from
            return dict(source) if source else None
        return None

    def helper_tables(self) -> list[dict]:
        """The helper tables wired into the node: [{"input", "label",
        "columns"}], in port order. Empty for a grid with none."""
        return [dict(h) for h in self._sheet.helpers]

    def set_column_choices(self, col: int, choices, strict: bool,
                           source: Optional[dict] = None) -> None:
        """Give a column a dropdown list (empty to remove it). With
        `source`, the list is read from that helper table's column, and
        `choices` are the values it holds now."""
        if self._read_only or not 0 <= col < self._sheet.n_cols:
            return
        from flograph.core.sheet.choice_sources import clean_source
        choices = [str(c).strip() for c in choices if str(c).strip()]
        source = clean_source(source)
        strict = bool(strict) and bool(choices or source)

        def mutate(sheet: Sheet) -> None:
            sheet.columns[col].choices = choices
            sheet.columns[col].strict = strict
            sheet.columns[col].choices_from = source

        self._structural(mutate)

    def column_format(self, col: int) -> Optional[dict]:
        if 0 <= col < self._sheet.n_cols:
            fmt = self._sheet.columns[col].format
            return dict(fmt) if fmt else None
        return None

    def set_column_format(self, cols, fmt) -> None:
        """Give columns a number format (None for General). How values read,
        never what they are — one undo step for all the columns."""
        if self._read_only:
            return
        from flograph.core.sheet.numfmt import clean
        fmt = clean(fmt)
        cols = [c for c in cols if 0 <= c < self._sheet.n_cols]
        if not cols:
            return

        def mutate(sheet: Sheet) -> None:
            for col in cols:
                sheet.columns[col].format = dict(fmt) if fmt else None

        self._structural(mutate, reset=False)

    # ------------------------------------------------------------ Total Row

    @property
    def show_totals(self) -> bool:
        return self._sheet.show_totals

    def column_total(self, col: int) -> Optional[str]:
        if 0 <= col < self._sheet.n_cols:
            return self._sheet.columns[col].total
        return None

    def set_show_totals(self, flag: bool) -> None:
        """Excel's Total Row, on or off. Turned on for the first time, the
        last number column gets a Sum, as Excel gives it — a row of blanks
        would look like it did nothing."""
        flag = bool(flag)
        if self._read_only or flag == self._sheet.show_totals:
            return
        start = None
        if flag and not any(c.total for c in self._sheet.columns):
            frame = self._frame()
            for col in range(self._sheet.n_cols - 1, -1, -1):
                from pandas.api.types import is_numeric_dtype
                if is_numeric_dtype(frame.iloc[:, col].dtype) and \
                        frame.iloc[:, col].notna().any():
                    start = col
                    break

        def mutate(sheet: Sheet) -> None:
            sheet.show_totals = flag
            if start is not None:
                sheet.columns[start].total = "sum"

        self._structural(mutate, reset=False)
        self.totals_changed.emit()

    def set_column_total(self, cols, how: Optional[str]) -> None:
        """What the Total Row shows under these columns (None: nothing).
        Showing a total turns the row on."""
        if self._read_only:
            return
        from flograph.core.table_totals import canonical_agg
        how = canonical_agg(how) if how else None
        cols = [c for c in cols if 0 <= c < self._sheet.n_cols]
        if not cols:
            return

        def mutate(sheet: Sheet) -> None:
            for col in cols:
                sheet.columns[col].total = how
            if how:
                sheet.show_totals = True

        self._structural(mutate, reset=False)
        self.totals_changed.emit()

    def total_value(self, col: int, rows=None):
        """The total under a column, over `rows` (the ones a filter left
        showing; all of them when None), or None."""
        how = self.column_total(col)
        if not how:
            return None
        from flograph.core.table_totals import aggregate
        series = self._frame().iloc[:, col]
        if rows is not None:
            series = series.iloc[list(rows)]
        with self.in_order():
            if how in ("min", "max") and self.column_type(col) == "date":
                return self._furthest_date(series, how)
            return aggregate(series, how)

    # ------------------------------------------------------- an Excel file

    def on_show(self, title: str, filtered=()):
        """The grid as its reader sees it, for an Excel file (table_book): the
        values and not the formulas, without the rows and columns that are
        hidden or `filtered` out. Rows folded away are in it, folded."""
        from functools import partial

        from flograph.core.excel_cells import grid_format
        from flograph.core.sheet.numfmt import clean
        from flograph.core.table_book import Column, OnShow
        from flograph.core.table_totals import UNIT_AGGS
        sheet, gone = self._sheet, self.hidden_rows | set(filtered)
        rows = [r for r in range(sheet.n_rows) if r not in gone]
        cells = [list(row) for row in self._result.values]
        columns = []
        for at, spec in enumerate(sheet.columns):
            if spec.hidden:
                continue
            form = grid_format(clean(spec.format))
            read = partial(_outside, col_type=spec.type)
            column = Column(spec.name, spec.name, at, read=read,
                            number_format=form)
            if sheet.show_totals and spec.total:
                with self.in_order():
                    total = self.total_value(at, rows)
                    column.total = read(total) if isinstance(total, str) \
                        else total
                column.total_format = form if spec.total in UNIT_AGGS else None
            columns.append(column)
        kinds = [(spec.name, spec.type) for spec in sheet.columns]
        return OnShow(
            title, None, columns, list(self._rules),
            arrange=lambda _: _frame_of(cells, kinds), cells=cells, rows=rows,
            folds={r: (sum(g.covers(r) for g in sheet.groups),
                       any(g.collapsed and g.covers(r) for g in sheet.groups))
                   for g in sheet.groups for r in range(g.start, g.end + 1)},
            looks=dict(sheet.styles), has_totals=sheet.show_totals,
            freeze=(sum(r < sheet.freeze_rows for r in rows),
                    sum(c.at < sheet.freeze_cols for c in columns)),
            date_order=self._date_order,
            about=[("Formulas", "The cells have what they come to.")]
            if any(map(is_formula, chain.from_iterable(sheet.rows))) else [])

    @staticmethod
    def _furthest_date(cells, how: str):
        """The earliest or latest of a Date column, as its cell has it. None
        where one is the other way round, which the grid shows in red."""
        try:
            times = dates.to_dates(cells.map(
                lambda v: format_value(v) if v is not None else v), "").dropna()
        except ValueError:
            return None
        if not len(times):
            return None
        return cells[times.idxmin() if how == "min" else times.idxmax()]

    def total_text(self, col: int, rows=None) -> str:
        """The total as the Total Row shows it: in the column's number
        format when the total is in the column's units (a sum of money is
        money; a count of it is not)."""
        from flograph.core.table_totals import UNIT_AGGS
        value = self.total_value(col, rows)
        if value is None:
            return ""
        fmt = self._sheet.columns[col].format
        if fmt is not None and self.column_total(col) in UNIT_AGGS:
            shown = self._formatted(value, fmt)
            if shown is not None:
                return shown[0]
        if isinstance(value, float):
            return format_value(round(value, 10))
        return format_value(value)

    def set_freeze(self, rows: int, cols: int) -> None:
        """Freeze panes: this many data rows and columns stay in view."""
        if self._read_only:
            return
        rows = max(0, min(int(rows), self._sheet.n_rows - 1))
        cols = max(0, min(int(cols), self._sheet.n_cols - 1))
        if (rows, cols) == (self._sheet.freeze_rows, self._sheet.freeze_cols):
            return

        def mutate(sheet: Sheet) -> None:
            sheet.freeze_rows, sheet.freeze_cols = rows, cols

        self._structural(mutate, reset=False)
        self.freeze_changed.emit()

    @property
    def freeze(self) -> tuple[int, int]:
        return self._sheet.freeze_rows, self._sheet.freeze_cols

    def rename_column(self, col: int, name: str) -> None:
        if self._read_only:
            return
        name = str(name).strip()
        old = self._sheet.columns[col].name if 0 <= col < self._sheet.n_cols else ""
        if not name or not 0 <= col < self._sheet.n_cols or old == name:
            return
        self._sheet.rename_column(col, name)
        # formulas follow the column: [@old] / [old] refs rewrite to the
        # new name everywhere in the sheet
        for row in self._sheet.rows:
            for c in range(len(row)):
                if is_formula(row[c]):
                    row[c] = rename_column_in_formulas(row[c], old, name)
        self.headerDataChanged.emit(Qt.Horizontal, col, col)
        self._after_mutation(reset=False)

    def set_column_type(self, col: int, col_type: str) -> None:
        if self._read_only:
            return
        if (col_type not in COLUMN_TYPES
                or not 0 <= col < self._sheet.n_cols
                or self._sheet.columns[col].type == col_type):
            return

        def mutate(sheet: Sheet) -> None:
            sheet.set_column_type(col, col_type)
            if col_type == "date":
                # convert what we can read ("23/07/2026", "Jul 5, 2026", …)
                # to ISO; anything unreadable stays put and flags red, and
                # a month alone (2026-04) stays the label it is. With
                # one that is the other way round (04/25/2026) none is: the
                # flow's order is wrong for the rest as well, and once they
                # are ISO nobody can tell
                cells = {row[col] for row in sheet.rows
                         if row[col] and not is_formula(row[col])}
                typed = {text: typed_date(text) for text in cells}
                if not any(dates.other_way(t) for t in typed.values()):
                    typed = {text: normalize_date(day_cell(day, "date"))
                             or day for text, day in typed.items()}
                for r, row in enumerate(sheet.rows):
                    sheet.set_cell(r, col, typed.get(row[col], row[col]))
            elif col_type == "bool":
                # yes/no, 1/0, y/n, true/false become TRUE/FALSE so they show
                # as tick boxes; anything else stays put and flags red
                for r, row in enumerate(sheet.rows):
                    text = row[col].strip()
                    if not text or is_formula(text):
                        continue
                    low = text.casefold()
                    if low in _TRUE_WORDS:
                        sheet.set_cell(r, col, "TRUE")
                    elif low in _FALSE_WORDS:
                        sheet.set_cell(r, col, "FALSE")

        self._structural(mutate)

    def set_known(self, names: list) -> None:
        """The columns that name the input's rows, once flograph has chosen
        them for what an editor of its own handed in (binding.commit_edit)."""
        self._sheet.known = [*names]

    def set_column_widths(self, widths: dict) -> None:
        """Persist editor column widths (px) into the sheet. Width changes
        don't affect cell values, so no recalculation happens."""
        if self._read_only:
            return
        changed = False
        for col, width in widths.items():
            width = int(width)
            if (0 <= col < self._sheet.n_cols and width > 0
                    and self._sheet.columns[col].width != width):
                self._sheet.columns[col].width = width
                changed = True
        if changed and not self._syncing:
            self.sheet_edited.emit(self.sheet_dict())

    def wraps(self, row: int, col: int) -> bool:
        fmt = self._sheet.styles.get((row, col))
        return bool(fmt and fmt.get("wrap"))

    def wrapped_rows(self) -> set:
        return {r for (r, _c), fmt in self._sheet.styles.items()
                if fmt.get("wrap")}

    @property
    def row_heights(self) -> dict:
        return self._sheet.row_heights

    def set_row_heights(self, heights: dict) -> None:
        """Rows made taller or shorter by hand (px), or None to let a row
        go back to its usual (or fitted) height. Like a column width: how
        it looks, so nothing is recalculated."""
        from flograph.core.sheet.schema import ROW_HEIGHT_RANGE
        if self._read_only:
            return
        lo, hi = ROW_HEIGHT_RANGE
        changed = False
        for row, height in heights.items():
            if not 0 <= row < self._sheet.n_rows:
                continue
            if height is None:
                if self._sheet.row_heights.pop(row, None) is not None:
                    changed = True
                continue
            height = max(lo, min(hi, int(height)))
            if self._sheet.row_heights.get(row) != height:
                self._sheet.row_heights[row] = height
                changed = True
        if changed and not self._syncing:
            self.sheet_edited.emit(self.sheet_dict())
            self.row_heights_changed.emit()

    def sort_by(self, col: int, ascending: bool = True) -> None:
        self.sort_levels([(col, ascending, False)])

    def sort_levels(self, levels) -> None:
        """Several sort levels as one undo step (the Sort dialog)."""
        if self._read_only:
            return
        self._structural(
            lambda sheet: sheet.sort_levels(levels, self._result.values))

    def sort(self, column: int, order=Qt.AscendingOrder) -> None:
        """Header-click entry point (Qt calls it 'sort'). Routes through
        the same undoable structural path as the context menu."""
        self.sort_by(column, order == Qt.AscendingOrder)

    def restore_order(self, rows: list[list[str]]) -> None:
        """Put a stored row order back — the 'clear sort' step."""
        if self._read_only or not rows:
            return
        self._structural(lambda sheet: sheet.set_rows(rows))

    def promote_row_to_header(self, row: int) -> None:
        """Use a row's values as the column names and remove the row —
        for pasted data that arrived with its headers in row 1. Blank
        cells keep the current column name; the last remaining row is
        cleared instead of removed."""
        if self._read_only:
            return
        if not 0 <= row < self._sheet.n_rows:
            return
        names = [format_value(value).strip()
                 for value in self._result.values[row]]

        def mutate(sheet: Sheet) -> None:
            for col, name in enumerate(names):
                if name:
                    sheet.rename_column(col, name)
            if sheet.n_rows > 1:
                sheet.remove_rows([row])
            else:
                for col in range(sheet.n_cols):
                    sheet.set_cell(row, col, "")

        self._structural(mutate)

    # ----------------------------------------------------------- plumbing

    def _structural(self, mutate, reset: bool = True) -> None:
        """Apply `mutate` as one edit. `reset=False` for a change that keeps
        the grid's shape (replace, freeze), so the view keeps its place."""
        before = sheet_to_dict(self._sheet)
        if reset:
            self.beginResetModel()
        with self.in_order():
            mutate(self._sheet)
        self._recalc()
        if reset:
            self.endResetModel()
        elif self._sheet.n_rows and self._sheet.n_cols:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(self._sheet.n_rows - 1, self._sheet.n_cols - 1))
        if sheet_to_dict(self._sheet) != before and not self._syncing:
            self.sheet_edited.emit(self.sheet_dict())

    def _after_mutation(self, reset: bool = False, changed=None) -> None:
        self._recalc(None if reset else changed)
        if reset:
            self.beginResetModel()
            self.endResetModel()
        elif self._sheet.n_rows and self._sheet.n_cols:
            # a single edit can ripple through formulas anywhere
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(self._sheet.n_rows - 1, self._sheet.n_cols - 1))
        if not self._syncing:
            self.sheet_edited.emit(self.sheet_dict())
