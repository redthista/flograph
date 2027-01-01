"""One value as a cell of an Excel file.

What a table saves (core/table_book.py) and what Write Excel writes keep to the
same rules: a number is a number, a date is a date, and text is text whatever
it begins with. Excel can't hold every value there is: it keeps 15 digits of a
number, 32,767 characters of a text and no time zone. Nothing is changed for
that in silence: `Notes` remembers in which columns it was done, and says so.

Qt-free, and pandas and openpyxl are imported by the functions that need them.
"""
from __future__ import annotations

import datetime as dt
import decimal
import math
import operator
import re
from typing import Any, Optional

#: What a sheet and a cell of it can hold
MAX_ROWS, MAX_COLUMNS, MAX_TEXT = 1_048_576, 16_384, 32_767
_DIGITS = 15

DATE, MOMENT = "yyyy-mm-dd", "yyyy-mm-dd hh:mm:ss"
#: Excel takes 1900 for a leap year, so a day before this is another day there
_FIRST_DAY = dt.datetime(1900, 3, 1)

#: What the file format has no place for: control characters, half of a
#: character, and two that are none
_NOT_IN_A_FILE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
#: Text that Excel makes something else of as soon as somebody edits the cell
_TURNS = "=+-@#"

#: Nor may the name of a sheet have these
_NOT_IN_A_NAME = re.compile(r"[\[\]:*?/\\\x00-\x1f\ud800-\udfff\ufffe\uffff]")
LONGEST_NAME = 31

#: A rule's number format: Python's, with a currency sign in front of it
_SPEC = re.compile(r"([$€£¥])?([+\- ])?(,)?(?:\.(\d+))?([f%eE]?)")
#: A number as text, without a zero in front that a code would have
_PLAIN = re.compile(r"-?(0|[1-9]\d*|[1-9]\d{0,2}(,\d{3})+)(\.\d+)?", re.ASCII)


class Notes:
    """The columns whose values went into the file another way than the table
    has them, by what was done to them."""

    _SAID = {
        "long": "Long numbers in {} went as text: Excel keeps only 15 digits.",
        "worn": "Long numbers in {} may have lost their last digits already "
                "in the table: a column of decimals keeps no more than 15. "
                "To keep them all, have it read as text.",
        "rounded": "Large numbers in {} are rounded: Excel keeps only 15 "
                   "digits.",
        "cut": f"Text in {{}} was cut to {MAX_TEXT:,} characters, the most a "
               "cell of Excel holds.",
        "odd": "Characters that Excel can't hold were left out of {}.",
        "zone": "Times in {} went without their time zone, which Excel has "
                "no place for.",
        "early": "Dates before March 1900 in {} went as text, which is all "
                 "Excel can do with them."}

    def __init__(self) -> None:
        self._columns: dict[str, dict] = {kind: {} for kind in self._SAID}

    def add(self, kind: str, column: str) -> None:
        self._columns[kind][str(column)] = True

    def lines(self, *kinds: str) -> list[str]:
        """A sentence for each kind of change there was, or for these."""
        return [self._SAID[kind].format(named(self._columns[kind]))
                for kind in kinds or self._SAID if self._columns[kind]]


def named(columns) -> str:
    """Columns by name in a sentence, only so many of them."""
    names = [f'"{name}"' if name else "a column without a name"
             for name in columns]
    if len(names) > 4:
        names[3:] = [f"{len(names) - 3} other columns"]
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))


# ------------------------------------------------------------------ a value

def missing(value: Any) -> bool:
    """Whether there is nothing in a cell. Only a number or a date is asked
    whether it is like itself: pd.NA has no answer, and an array has many."""
    import numpy as np
    import pandas as pd

    return value is None or value is pd.NA or value is pd.NaT or isinstance(
        value, (float, np.floating, np.datetime64, np.timedelta64)
        ) and bool(value != value)


def _is_long(number) -> bool:
    """Whether a whole number has more digits than Excel keeps. A float beyond
    2 ** 64 was never one of a column of whole numbers: it is a measurement."""
    most = 10 ** _DIGITS
    if -most < number < most or isinstance(number, float) \
            and abs(number) >= 2 ** 64:
        return False
    return len(decimal.Decimal(str(number)).normalize().as_tuple().digits) \
        > _DIGITS


def cell(value: Any, notes: Notes, column: str = "",
         whole_as_text: bool = False) -> tuple[Any, Optional[str], bool]:
    """(what to write, Excel's format for it, whether it is text). With
    `whole_as_text` for a column of which one number has too many digits."""
    if isinstance(value, str):
        return _text(value, notes, column), None, True
    import numpy as np
    import pandas as pd

    if missing(value):
        return None, None, False
    if isinstance(value, (bool, np.bool_)):
        return bool(value), None, False
    if isinstance(value, np.timedelta64):       # numpy counts it as a number
        value = pd.Timedelta(value)
    elif isinstance(value, np.datetime64):
        value = pd.Timestamp(value)
    if isinstance(value, (int, np.integer)):
        value = int(value)
        if whole_as_text or _is_long(value):
            notes.add("long", column)
            return str(value), "@", True
        return value, None, False
    if isinstance(value, (float, np.floating)):
        if not isinstance(value, float):        # 1.1, and not 1.10000002384
            value = str(value)
        value = float(value)
        if not math.isfinite(value):
            return str(value), None, True
        if whole_as_text and value.is_integer():
            if abs(value) > 2 ** 53:
                notes.add("worn", column)
            return cell(int(value), notes, column, True)
        return value, None, False
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            return cell(float(value), notes, column)
        if value == value.to_integral_value() and (
                whole_as_text or _is_long(int(value))):
            return cell(int(value), notes, column, True)
        if _loses_cents(value):
            notes.add("rounded", column)
        return cell(float(value), notes, column)
    if isinstance(value, dt.time):
        return _not_the_next_day(value), "hh:mm:ss", False
    if isinstance(value, dt.timedelta) and value >= dt.timedelta(0):
        return pd.Timedelta(value).to_pytimedelta(), "[h]:mm:ss", False
    if isinstance(value, dt.date):
        return _day(value, notes, column)
    return _text(str(value), notes, column), None, True


def _loses_cents(value: decimal.Decimal) -> bool:
    return abs(value) >= 10 ** (_DIGITS - 2) \
        and len(value.normalize().as_tuple().digits) > _DIGITS


def _day(value, notes: Notes, column: str) -> tuple[Any, Optional[str], bool]:
    """`cell` of a date, with a time of day or without."""
    import pandas as pd

    if getattr(value, "tzinfo", None) is not None:
        notes.add("zone", column)
        value = value.replace(tzinfo=None)
    moment = isinstance(value, dt.datetime)
    has_time = moment and value.time() != dt.time()
    if value < (_FIRST_DAY if moment else _FIRST_DAY.date()):
        notes.add("early", column)
        return str(value) if has_time else str(value)[:10], None, True
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime(warn=False)
    if has_time:
        return _not_the_next_day(value), MOMENT, False
    return value, DATE, False


def _not_the_next_day(value):
    """Excel counts in parts of a day, and the last moment of one, as a
    database has it for the end of a month, would be midnight of the next."""
    time = value.time() if isinstance(value, dt.datetime) else value
    return value.replace(microsecond=0) if time.replace(tzinfo=None) \
        > dt.time(23, 59, 59) else value


def _text(value: str, notes: Notes, column: str) -> str:
    if _NOT_IN_A_FILE.search(value):
        notes.add("odd", column)
        value = _NOT_IN_A_FILE.sub("", value)
    if 2 * len(value) > MAX_TEXT and (short := _cut(value, MAX_TEXT)) != value:
        notes.add("cut", column)
        value = short
    return value


def _cut(text: str, room: int) -> str:
    """As much of a text as there is room for. Excel counts an emoji as two."""
    return text.encode("utf-16-le")[:2 * room].decode("utf-16-le", "ignore")


def put(target, value: Any, notes: Notes, column: str = "",
        number_format: Optional[str] = None,
        whole_as_text: bool = False) -> None:
    """`value` in an openpyxl cell. A `number_format` for numbers is not for
    the dates in a column, nor the other way round."""
    written, own, text = cell(value, notes, column, whole_as_text)
    target.value = written
    if text:
        keep_as_text(target)
    elif number_format and not isinstance(written, bool) and isinstance(
            written, dt.date if _is_for_dates(number_format) else (int, float)):
        own = number_format
    if own:
        target.number_format = own


def _is_for_dates(number_format: str) -> bool:
    return bool(re.search("[ymdh]", re.sub(
        r'"[^"]*"|\\.|\[\w+\]', "", number_format)))


def keep_as_text(target) -> None:
    """openpyxl takes a text that begins with = for a formula, and "#N/A" for
    an error. The mark is Excel's own, for a cell that is edited later."""
    target.data_type = "s"
    if target.value[:1] in _TURNS and target.value:
        target.quotePrefix = True


def sheet_name(title: str, taken: set, otherwise: str = "Table") -> str:
    """A name Excel takes for a sheet: 31 characters, some of them never, and
    one that is not in `taken`, where it is added."""
    text = _NOT_IN_A_NAME.sub("", str(title)).strip(" '")
    text = _cut(text, LONGEST_NAME).strip(" '") or otherwise
    base, n = text, 2
    while text.lower() in taken:
        after = f" ({n})"
        text = _cut(base, LONGEST_NAME - len(after)) + after
        n += 1
    taken.add(text.lower())
    return text


# ----------------------------------------------------------------- a column

def has_long_numbers(values) -> bool:
    """Whether the numbers in this column are whole, and one of them has more
    digits than Excel keeps. All of them then go as text, or a lookup would
    find half of them. What holds them says nothing: a gap makes decimals of
    account numbers, and a database hands them over as Decimal."""
    import numpy as np
    import pandas as pd

    dtype = values.dtype
    kind = getattr(dtype, "kind", "O")
    if isinstance(dtype, pd.CategoricalDtype):
        return has_long_numbers(dtype.categories.to_series())
    if kind in "iuf":
        numbers = values.dropna().to_numpy(getattr(dtype, "numpy_dtype", None))
        numbers = numbers[numbers == numbers]       # pyarrow has gaps and NaN
        large = numbers[np.abs(numbers.astype(float)) >= 10 ** _DIGITS]
        return any(map(_is_long, large)) and (
            kind != "f" or all(map(_is_whole, numbers.tolist())))
    if dtype != object and "decimal" not in str(dtype):
        return False
    long = False
    for value in values:
        if not isinstance(value, (int, np.integer, float, np.floating,
                                  decimal.Decimal)) \
                or isinstance(value, np.timedelta64) or value != value:
            continue
        if not _is_whole(value):
            return False
        long = long or _is_long(value)
    return long


def _is_whole(number) -> bool:
    import numpy as np

    return isinstance(number, (int, np.integer)) or bool(
        math.isfinite(number) and number == int(number))


def plain_numbers(values) -> bool:
    """Whether this column is text and nothing in it but numbers, which Excel
    does not add up."""
    from pandas.api.types import is_object_dtype, is_string_dtype

    if not (is_object_dtype(values.dtype) or is_string_dtype(values.dtype)):
        return False
    found = False
    for value in values.dropna():
        if not isinstance(value, str) or not _PLAIN.fullmatch(value.strip()):
            return False
        found = True
    return found


def excel_format(spec: Optional[str], whole: bool = False) -> Optional[str]:
    """A rule's number format in Excel's words, or None where Excel has none
    for it. `whole` for a column of whole numbers."""
    found = _SPEC.fullmatch(str(spec or "").strip())
    if found is None:
        return None
    sign, plus, commas, places, kind = found.groups()
    if not kind:
        return "#,##0" if whole and commas and not (places or sign) else None
    body = "#,##0" if commas and kind == "f" else "0"
    places = 6 if places is None else int(places)
    body += "." + "0" * places if places else ""
    body += {"f": "", "%": "%"}.get(kind, "E+00")
    if sign:
        body = f'"{sign}"{body}'
    return f"+{body};-{body};+{body}" if plus == "+" else body


#: The parts of a date in a Table step's format, and Excel's for them
_DATE_PARTS = {"Y": "yyyy", "y": "yy", "m": "mm", "-m": "m", "b": "mmm",
               "B": "mmmm", "d": "dd", "-d": "d", "a": "ddd", "A": "dddd",
               "H": "hh", "M": "mm", "S": "ss"}


def grid_format(fmt: Optional[dict]) -> Optional[str]:
    """A column's format in a Table step (sheet/numfmt.py) in Excel's words,
    or None for none or one that Excel lacks."""
    if not fmt:
        return None
    kind = fmt["kind"]
    if kind == "date":
        pattern = fmt["pattern"]
        if not set(re.findall(r"%(-?.)", pattern)) <= set(_DATE_PARTS):
            return None
        return "".join(
            _DATE_PARTS[part] if part else f"\\{other}" for part, other in
            re.findall(r"%(-?.)|(.)", pattern))
    places = "." + "0" * fmt["decimals"] if fmt["decimals"] else ""
    if kind in ("percent", "scientific"):
        return "0" + places + ("%" if kind == "percent" else "E+00")
    body = ("#,##0" if fmt["thousands"] else "0") + places
    if kind == "currency":
        body = '"{}"{}'.format(fmt["symbol"].replace('"', ""), body)
    negative = fmt["negative"]
    if negative == "minus":
        return body
    return (f"{body};{'[Red]' if 'red' in negative else ''}"
            + (f"({body})" if "parens" in negative else f"-{body}"))


# --------------------------------------------- a table that pandas writes out

def write(ctx, writer, table, sheet: str, index: bool = False,
          header: bool = True, startrow: int = 0, startcol: int = 0,
          formulas: bool = False, **how) -> None:
    """`table.to_excel`, for a step: with the values as Excel can hold them,
    and what had to go in another way said. Text that begins with = goes as
    text, or as a formula with `formulas`."""
    notes = Notes()
    if writer.engine == "xlsxwriter":
        writer.book.strings_to_formulas = formulas
    keep = writer.engine == "openpyxl" and not formulas
    before = writer.book.worksheets if keep else []
    table = ready(table, notes, index, header)
    table.to_excel(
        writer, sheet_name=sheet, index=index, header=header,
        startrow=startrow, startcol=startcol, **how)
    if keep:
        # beside one of that name it was given another
        new = [each for each in writer.book.worksheets if each not in before]
        kept = _keep_texts(new[0] if new else writer.sheets[sheet], table,
                           index, header, startrow, startcol)
        if kept:
            ctx.log(f"Text that begins with = in {named(kept)} went as text. "
                    "For formulas, turn on “Text that begins with = is a "
                    "formula”.")
    for line in notes.lines("long"):
        ctx.log(line)
    for line in notes.lines("worn", "rounded", "cut", "odd", "zone", "early"):
        ctx.lost(line)


def _keep_texts(sheet, table, index: bool, header: bool, startrow: int,
                startcol: int) -> list[str]:
    """Have the text of a table that was just written stay text, and nothing
    else: what is in the sheet already, beside it or in the corner that a
    table leaves free, may well be a formula. The columns in which there was
    some that begins with =."""
    deep = table.columns.nlevels
    above = deep * header + (deep > 1)      # as pandas has it
    beside = table.index.nlevels if index else 0
    texts = _taken_for_others(table, index)
    found: dict[str, None] = {}
    if not texts or not above + len(table):
        return []
    for row in sheet.iter_rows(
            startrow + 1, startrow + above + len(table), startcol + 1,
            startcol + beside + len(table.columns)):
        for at, target in enumerate(row, -beside):
            if target.data_type not in ("f", "e") \
                    or target.value not in texts:
                continue
            if target.data_type == "f":
                found[str(table.columns[at] if at >= 0 else
                          table.index.names[at] or "")] = None
            keep_as_text(target)
    return list(found)


def _taken_for_others(table, index: bool) -> set[str]:
    """The texts in a table that openpyxl may take for a formula or an
    error."""
    axes = [table.columns, *[table.index] * index]
    columns = [table.iloc[:, at] for at in range(len(table.columns))]
    written = [axis.names for axis in axes] + [
        axis.get_level_values(level)
        for axis in axes for level in range(axis.nlevels)] + [
        column for column in columns
        if getattr(column.dtype, "kind", "O") == "O"]
    return {value for values in written for value in values
            if isinstance(value, str) and value[:1] in ("=", "#")}


def ready(frame, notes: Notes, index: bool = False, header: bool = False):
    """`frame` with the values in it that Excel can't hold as `cell` would
    write them, for a writer of pandas'. The same object if there are none.
    With `index` and `header` the row labels and the headings too."""
    out = frame
    for at, name in enumerate(frame.columns):
        values = _ready(frame.iloc[:, at], notes, str(name))
        if values is not None:
            if out is frame:
                out = frame.copy(deep=False)
            out.isetitem(at, values)
    for wanted, axis, unnamed in ((index, "index", ""),
                                  (header, "columns", "headings")):
        labels = _ready_labels(getattr(frame, axis), notes, unnamed) \
            if wanted else None
        if labels is not None:
            if out is frame:
                out = frame.copy(deep=False)
            setattr(out, axis, labels)
    return out


def _ready_labels(axis, notes: Notes, unnamed: str):
    """`_ready` for row labels or headings, of one level or several."""
    import pandas as pd

    levels = [axis.get_level_values(i).to_series(index=range(len(axis)))
              for i in range(axis.nlevels)]
    changed = [_ready(level, notes, unnamed if name is None else str(name))
               for level, name in zip(levels, axis.names)]
    if all(values is None for values in changed):
        return None
    arrays = [level if values is None else values
              for level, values in zip(levels, changed)]
    return pd.MultiIndex.from_arrays(arrays, names=axis.names) \
        if len(arrays) > 1 else pd.Index(arrays[0], name=axis.name)


def _ready(values, notes: Notes, name: str):
    """One column of `ready`, or None if it can go as it is. What pandas
    writes well is left to it: gaps, other numbers, and all that is neither a
    number nor a date, of which it makes the same text."""
    import numpy as np
    import pandas as pd

    long = has_long_numbers(values)
    if not long and getattr(values.dtype, "kind", "O") in "iufbm":
        return None

    counted = (int, float, np.number, decimal.Decimal, dt.date)

    def written(value):
        new, _, text = cell(value, notes, name, long)
        if isinstance(new, dt.date):
            same = isinstance(value, dt.date) and new == value
        else:
            same = not text or new == str(value) \
                and not isinstance(value, counted)
        return value if same else new
    old = list(values)
    changed = [written(value) for value in old]
    if all(map(operator.is_, changed, old)):
        return None
    return pd.Series(changed, index=values.index, dtype=object)
