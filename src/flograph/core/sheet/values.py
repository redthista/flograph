"""Value model shared by the formula engine and its function library.

Formula values are ``float | str | bool | None`` (``None`` is a blank cell),
and ``int`` for a whole number too long for a float to hold every digit of.
Errors travel as :class:`FormulaError` instances so they can flow through
operators and functions the way Excel error codes do.
"""
from __future__ import annotations

import math
import re
from typing import Optional

from .. import dates

ERR_VALUE = "#VALUE!"
ERR_DIV0 = "#DIV/0!"
ERR_NAME = "#NAME?"
ERR_REF = "#REF!"
ERR_CYCLE = "#CYCLE!"
ERR_NUM = "#NUM!"
ERR_SYNTAX = "#ERROR!"

ERROR_CODES = (ERR_VALUE, ERR_DIV0, ERR_NAME, ERR_REF, ERR_CYCLE,
               ERR_NUM, ERR_SYNTAX)


class FormulaError:
    """An Excel-style error code travelling through evaluation as a value."""

    __slots__ = ("code", "detail")

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail

    def __repr__(self) -> str:
        return f"FormulaError({self.code!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, FormulaError) and other.code == self.code

    def __hash__(self) -> int:
        return hash(self.code)


def is_error(value: object) -> bool:
    return isinstance(value, FormulaError)


class WrongOrder(ValueError):
    """A formula went by `cell` as a date, and it can't be one in the order
    this thread reads dates in. Raised, not handed on as a FormulaError: no
    IFERROR may turn it into an answer. The evaluator makes it the error of
    the cell (engine.py)."""

    def __init__(self, cell: str) -> None:
        super().__init__(wrong_order(cell))
        self.cell = cell


def wrong_order(cell: str) -> str:
    return (f"{cell!r} can't be {dates.order()} first, the order this flow "
            f"reads dates in")


LONG = 2 ** 53      # a float can't tell every whole number past this apart
_WHOLE = re.compile(r"[+-]?\d+")


def read_number(text: str):
    """The number a text is, or None: a float, or an int where it is too long
    a whole number for one, such as an order number of 17 digits."""
    try:
        number = float(text)
    except ValueError:
        return None
    if LONG <= abs(number) < math.inf and _WHOLE.fullmatch(text.strip()):
        return int(text)
    return number


def comparable(value):
    """`to_number`, with all its digits: for what compares, not calculates."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and type(number := read_number(value)) is int:
        return number
    return to_number(value)


def to_number(value):
    """Coerce to float: blank is 0, bools are 1/0, numeric text counts,
    other text is #VALUE!."""
    if isinstance(value, FormulaError):
        return value
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return FormulaError(ERR_VALUE, f"{value!r} is not a number")
    return FormulaError(ERR_VALUE)


def to_text(value) -> str | FormulaError:
    """Coerce to display/concat text: blank is "", TRUE/FALSE for bools,
    numbers without float noise."""
    if isinstance(value, FormulaError):
        return value
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        return format_number(float(value))
    return str(value)


def to_bool(value):
    """Coerce to bool: blank is FALSE, numbers by non-zero, TRUE/FALSE text."""
    if isinstance(value, FormulaError):
        return value
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        word = value.strip().upper()
        if word == "TRUE":
            return True
        if word == "FALSE":
            return False
        return FormulaError(ERR_VALUE, f"{value!r} is not TRUE/FALSE")
    return FormulaError(ERR_VALUE)


def format_number(value: float) -> str:
    """Shortest clean text for a float: 5.0 -> "5", 0.1 + 0.2 -> "0.3"."""
    if value != value:
        return "NaN"
    if value in (float("inf"), float("-inf")):
        return "inf" if value > 0 else "-inf"
    rounded = round(value, 10)  # hide binary-float noise like 31.500000000000004
    if rounded == int(rounded) and abs(rounded) < 1e16:
        return str(int(rounded))
    return repr(float(rounded))     # a numpy one's repr names its type too


def format_value(value) -> str:
    """Display text for any computed cell value (errors show their code)."""
    if isinstance(value, FormulaError):
        return value.code
    text = to_text(value)
    return text if isinstance(text, str) else str(text)


class RangeValue(list):
    """A range argument: its cells row by row, and how many columns wide it
    is — so a function like VLOOKUP or INDEX can read rows and columns.
    Everything else sees the flat list it always did."""

    # `memo` is a dict while one evaluation shares this range between many
    # formulas (core/sheet/engine.py): SUMIF, COUNTIF and the lookups keep
    # their indexes of it there. None for a range made for one call.
    __slots__ = ("cols", "memo")

    def __init__(self, values=(), cols: int = 1) -> None:
        super().__init__(values)
        self.cols = max(int(cols), 1)
        self.memo = None

    @property
    def rows(self) -> int:
        return len(self) // self.cols if self.cols else 0

    def at(self, row: int, col: int):
        return self[row * self.cols + col]

    def row(self, row: int) -> list:
        return self[row * self.cols:(row + 1) * self.cols]

    def column(self, col: int) -> list:
        return self[col::self.cols]


#: What may be a sort code, a shelf or a version: 12-05-26, 1.10.12 and
#: 2026.4.3. A Date column reads a day in it; to any other it is a label.
_CODE = re.compile(rf"\s*(?:{dates._CODE.pattern}"
                   r"|\d{4}(?P<dot>[. ])\d{1,2}(?P=dot)\d{1,2})\s*")
_MONTH = re.compile(r"\s*\d{4}-\d\d\s*")


def is_code(text: str) -> bool:
    return _CODE.fullmatch(text) is not None


def is_label(text: str) -> bool:
    """A code, or a month like 2026-04."""
    return is_code(text) or _MONTH.fullmatch(text) is not None


def as_date(value):
    """A text value that reads as a date, as a datetime; else None. Read as
    the node reads a Date column (core/dates.py), by the clock where a time
    zone stands with it, but for a label (`is_label`). Numbers are never
    dates here, 20260403 included — the grid keeps dates as text
    (2026-10-07), and a number that happened to look like one would be a
    surprise."""
    if (not isinstance(value, str) or value.strip().isdigit()
            or is_label(value)):
        return None
    moment = dates.moment(value)
    return None if moment is None else moment.replace(tzinfo=None,
                                                      microsecond=0)


def asked_date(value):
    """`as_date` for what is looked for, or held against a date: there
    12-05-26 is one."""
    if isinstance(value, str) and is_code(value):
        return dates.moment(value)
    return as_date(value)


def needed_date(value):
    """`asked_date` where nothing but a date will do, as in YEAR."""
    if dates.other_way(value):
        raise WrongOrder(value)
    return asked_date(value)


def other_way(text) -> bool:
    """Is this a date, no label, that can't be in the order asked for?"""
    return dates.other_way(text) and not is_label(text)


def check_order(cells, asked, memo=None, part=None) -> None:
    """Raise WrongOrder where the date `asked` is held against `cells`, and
    it or a date among them can't be in the order: that would give an answer,
    and a wrong one. `memo` belongs to a range many formulas share, and
    `part` is which of its cells these are."""
    wrong = other_way(asked)
    if not wrong and as_date(asked) is None:
        return
    key = ("order", part, wrong)
    if memo is None or key not in memo:
        found = next((cell for cell in dict.fromkeys(cells)
                      if isinstance(cell, str) and (
                          other_way(cell)
                          or wrong and as_date(cell) is not None)), None)
        if memo is not None:
            memo[key] = found
    else:
        found = memo[key]
    if found is not None:
        raise WrongOrder(found if other_way(found) else asked)


def date_text(moment, keep_time: bool = False) -> str:
    """A datetime as the grid writes dates: 2026-10-07, with the time only
    when there is one to keep."""
    if keep_time and (moment.hour or moment.minute or moment.second):
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    return moment.strftime("%Y-%m-%d")
