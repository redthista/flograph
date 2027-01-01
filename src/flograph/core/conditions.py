"""The `column operator value` condition language, joined with `and` / `or`.

Shared by Conditional Column (`condition => result` rules) and Filter Rows
(its Advanced *Conditions* box), so the two read a condition the same way.
`mask` then says which cells pass, for these two, the Data Quality Gate and the
rules of a Show Table: a condition means the same wherever it is typed.

    region = North and units >= 100
    status = open or pending            # the column and operator repeat
    score > 50 and < 80                 # the column repeats
    `unit price` >= 5                   # a name with a space, backticked
    name = "Tom and Jerry"              # quoted: and / or are just text

`and` binds tighter than `or`, so `a and b or c` is *(a and b) or c*.
No Qt, and pandas only inside the functions that are handed a column.
"""
from __future__ import annotations

import re
from contextlib import suppress

from . import clock
from .losses import mark, showing

# Canonical operator names, as `parse_condition` returns them.
SUFFIX_OPS = ["is not empty", "is empty"]
WORD_OPS = [("does not contain", "not contains"),
            ("not contains", "not contains"),
            ("contains", "contains"), ("starts with", "starts"),
            ("ends with", "ends"), ("starts", "starts"),
            ("ends", "ends"), ("matches", "matches")]
SYM_OPS = [("!=", "!="), ("<>", "!="), ("<=", "<="), (">=", ">="),
           ("==", "="), ("=", "="), ("<", "<"), (">", ">")]
# stands in for a backticked column while the operator is looked for, so a
# name with an operator word or symbol in it can't be mistaken for one
_HELD = "\x00"


def find_operator(cond: str):
    """(column, operator, value) for the left-most operator, or None."""
    low = cond.lower()
    for op in SUFFIX_OPS:
        if low == op or low.endswith(f" {op}"):
            return cond[:len(cond) - len(op)].strip(), op, None
    found = []
    for token, canon in WORD_OPS:
        idx = low.find(f" {token} ")
        if idx != -1:
            found.append((idx, -len(token), idx + len(token) + 2, canon))
        elif low.startswith(f"{token} "):
            # `and starts with x`: the column is carried from the last one
            found.append((0, -len(token), len(token) + 1, canon))
    for token, canon in SYM_OPS:
        idx = cond.find(token)
        if idx != -1:
            found.append((idx, -len(token), idx + len(token), canon))
    if not found:
        return None
    # left-most wins, so `note = it contains x` compares note; at one place
    # the longer token, so `<=` is never read as `<`
    idx, _, value_at, canon = min(found)
    return cond[:idx].strip(), canon, cond[value_at:].strip()


def parse_clause(where: str, clause: str, previous):
    """(column, operator, value, quoted) for one clause; `previous` is the
    clause before it, whose column (and operator) a short clause repeats."""
    from flograph.core.column_refs import is_quoted, unquote

    text = clause.strip()
    if not text:
        raise ValueError(f"{where}: nothing between 'and' / 'or'")
    held = None
    probe = text
    if text.startswith("`"):
        end = text.find("`", 1)
        if end == -1:
            raise ValueError(f"{where}: no closing ` in {text!r}")
        held = text[1:end]
        probe = f"{_HELD} {text[end + 1:].strip()}"
    found = find_operator(probe)
    if found is not None and held is not None and found[0] != _HELD:
        raise ValueError(f"{where}: expected an operator straight "
                         f"after `{held}` in {text!r}")
    if found is not None:
        column, op, value = found
        if column == _HELD:
            column = held
        elif not column:
            if previous is None:
                raise ValueError(f"{where}: no column before {op!r} "
                                 f"in {text!r}")
            column = previous[0]
        else:
            column = unquote(column)
    elif previous is not None and previous[2] is not None:
        # a bare value: the column and operator before it, again
        column, op, value = previous[0], previous[1], text
    else:
        raise ValueError(f"{where}: no operator found in condition "
                         f"{text!r}")
    quoted = value is not None and is_quoted(value)
    if value is not None:
        value = unquote(value)
    return (column, op, value, quoted)


def parse_condition(where: str, cond: str, columns=()):
    """A condition as groups to OR, each a list of clauses to AND."""
    from flograph.core.column_refs import quote_bare_columns, split_keyword

    cond = quote_bare_columns(cond, columns)
    groups, previous = [], None
    for alternative in split_keyword(cond, "or"):
        group = []
        for clause in split_keyword(alternative, "and"):
            previous = parse_clause(where, clause, previous)
            group.append(previous)
        groups.append(group)
    return groups


def rule_lines(text, columns=(), ctx=None):
    """`(line number, line)` for each rule in a box, blank lines and # notes
    left out. A note that starts like a column's heading may have been meant
    as a rule about it, so that is logged."""
    marked = [str(c) for c in columns if str(c).lstrip().startswith("#")]
    for number, line in enumerate(str(text or "").splitlines(), 1):
        line = line.strip()
        if not line.startswith("#"):
            if line:
                yield number, line
            continue
        for name in marked:
            if ctx is not None and line.startswith(name.strip()):
                ctx.log(f"Line {number} starts with # and was skipped as a "
                        f"note. For the column {name!r}, write `{name}`.")
                break


# ------------------------------------------------------- what a cell holds

_OPPOSITE = {"!=": "=", "not in": "in", "not contains": "contains",
             "is not empty": "is empty"}
_ORDER = {"<": "lt", "<=": "le", ">": "gt", ">=": "ge"}
_TRUTH = {"true": True, "yes": True, "1": True,
          "false": False, "no": False, "0": False}
_MISSING = {"nan", "None", "NaT", "<NA>"}
#: Past this a decimal number no longer tells one whole number from the next.
_EXACT = 2 ** 53
_WHOLE = re.compile(r"[+-]?\d+")
_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_SPACED = re.compile("[+-]?\\d{1,3}(?:[ \u00a0\u202f]\\d{3})+(?:\\.\\d+)?")
#: 007 is a code, not seven.
_CODE = re.compile(r"\s*[+-]?0\d")
#: How a plain number is written, which 1.10, 1E5 and +44 are not. A program
#: may write 7.0.
_AS_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d*[1-9]|\.0)?")
#: A cell that is only a year, a month or a quarter.
_PERIODS = re.compile(
    r"\s*(?:[12]\d{3}|\d{1,2}[/.\-]\d{4}|q[1-4][\s\-/]*\d{4}|"
    r"\d{4}[\s\-/]*q[1-4]|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
    r"[a-z]*[\s\-/.,]*(?:\d{4}|\d\d))\s*", re.IGNORECASE)
#: Digits that may be meant as a date: 2026 or 20260403.
_DATE_DIGITS = re.compile(r"\s*[12]\d{3}(\d{4})?\s*")
#: What may be an amount with marks in it: £1,500 or (45).
_MARKED = re.compile(r"[^A-Za-z]*\d[^A-Za-z]*")


def shown(value) -> str:
    """One cell as the text a table shows: 2026 for 2026.0, and a date
    without its midnight."""
    whole = getattr(value, "is_integer", None)
    if whole is not None and not isinstance(value, bool) and whole():
        return str(int(value))
    text = str(value)
    if text.endswith(" 00:00:00") and hasattr(value, "isoformat"):
        return text[:-9]
    return text


def shown_text(cells):
    """A column as the text a card lists. What is missing stays missing."""
    import numpy as np
    import pandas as pd

    codes, kinds = distinct(cells)
    texts = np.array([*map(shown, kinds), None], dtype=object)
    return pd.Series(texts[codes], index=cells.index, name=cells.name,
                     dtype=object)


def blank(cells):
    """Which cells have nothing in them, or only spaces."""
    out = cells.isna()
    if cells.dtype.kind not in "iufcbmM":
        text = cells.astype("string").str.strip() == ""
        out = out | text.fillna(False).astype(bool)
    return out.astype(bool)


def distinct(cells) -> tuple:
    """(which of the different values each row has, those values). A text is
    then looked at once, however many rows hold it. True and 1 are two."""
    import numpy as np
    import pandas as pd

    dtype = cells.dtype
    try:
        codes, kinds = pd.factorize(cells)
    except TypeError:                   # a list in a cell
        codes, kinds = pd.factorize(cells.map(str, na_action="ignore"))
    if dtype.kind == "f" and dtype.itemsize < 8:    # 0.1, not 0.10000000149
        short = np.asarray(kinds, dtype=f"f{dtype.itemsize}")
        return codes, short.astype(str).astype(float).tolist()
    kinds = kinds.tolist()
    if dtype != object or not pd.api.types.infer_dtype(
            cells, skipna=True).startswith("mixed"):
        return codes, kinds
    for at in [at for at, kind in enumerate(kinds) if kind in (0, 1)]:
        rows = np.flatnonzero(codes == at)
        real = np.array([_is_true_or_false(v) for v in cells.iloc[rows]])
        if real.any() and not real.all():
            kinds.append(cells.iloc[rows[real.argmax()]])
            kinds[at] = cells.iloc[rows[real.argmin()]]
            codes[rows[real]] = len(kinds) - 1
    return codes, kinds


def _is_true_or_false(value) -> bool:
    import numpy as np

    return isinstance(value, (bool, np.bool_))


def _spread(cells, codes, hits):
    """An answer for each different value, as one for each row."""
    import numpy as np
    import pandas as pd

    # A missing cell has code -1, and so takes the last one.
    hits = np.append(np.asarray(hits, dtype=bool), False)
    return pd.Series(hits[codes], index=cells.index)


def _sort_of(cells) -> tuple:
    """(what the column holds, the cells to compare): "numbers", "dates",
    "lengths" of time, "truth" or "text", which is also what a mixture goes
    by. One with nothing in it may have been anything."""
    import numpy as np
    import pandas as pd
    from pandas.api import types

    from .amounts import is_number

    if isinstance(cells.dtype, pd.CategoricalDtype):
        if isinstance(cells.dtype.categories.dtype, pd.StringDtype):
            return "text", cells
        cells = cells.astype(object).infer_objects()
    dtype = cells.dtype
    if isinstance(dtype, pd.StringDtype) or not cells.notna().any():
        return "text", cells
    if types.is_datetime64_any_dtype(dtype):
        if isinstance(dtype, pd.ArrowDtype):
            cells = pd.to_datetime(cells.astype(object))
        return "dates", cells
    if types.is_bool_dtype(dtype):
        return "truth", cells
    if dtype.kind == "O":
        inside = types.infer_dtype(cells, skipna=True)
        if inside == "boolean":
            return "truth", cells
        if inside in ("date", "datetime", "datetime64"):
            return "dates", pd.to_datetime(cells.astype(object),
                                           errors="coerce")
        if inside == "string":
            return "text", cells
        if inside.startswith("mixed"):
            truth = [_is_true_or_false(kind) for kind in distinct(cells)[1]
                     if str(kind).strip()]
            if all(truth):              # TRUE, FALSE and ""
                return "truth", cells.where(~blank(cells))
            if any(truth):              # TRUE among numbers is not a 1
                return "text", cells
        if inside.startswith("timedelta"):
            return "lengths", pd.to_timedelta(cells.astype(object),
                                              errors="coerce")
    if dtype.kind == "m":
        return "lengths", pd.to_timedelta(cells.astype(object)) \
            if isinstance(dtype, pd.ArrowDtype) else cells
    if not is_number(cells):
        return "text", cells
    if dtype.kind == "f" and dtype.itemsize < 8 \
            and not isinstance(dtype, np.dtype):        # Arrow's 0.1 is above 0.1
        cells = pd.Series(cells.to_numpy(f"f{dtype.itemsize}", na_value=np.nan),
                          index=cells.index)
    return "numbers", cells


# --------------------------------------------------------- what was typed

def typed_number(text):
    """A typed value as a number, whole ones kept whole: 1000, 1,000, £1,000,
    1 000, (300) for minus 300. None if it isn't one, or is a percentage: 50%
    is 0.5 in one column and 50 in the next."""
    text = str(text).strip()
    if _WHOLE.fullmatch(text):
        return int(text)
    if _NUMBER.fullmatch(text):
        return float(text)
    if _SPACED.fullmatch(text):
        return typed_number(re.sub(r"\s", "", text))
    from .amounts import cell

    number = None if "%" in text else cell(text)
    if number is not None and number == int(number) and abs(number) < _EXACT:
        return int(number)
    return number


def _share(text):
    """50% as 0.5, or None if it is no percentage."""
    from .amounts import cell

    return cell(text) if "%" in text else None


def _is_code(text) -> bool:
    """Is it digits that no plain number is written in? 007, 1.10, 1E5, +44
    and (12) are each only themselves. 1,000 and £1.10 are amounts."""
    text = text.strip()
    digits = text[1:-1] if text[:1] + text[-1:] == "()" else text
    return bool(_CODE.match(text) or _NUMBER.fullmatch(digits)
                and not _AS_NUMBER.fullmatch(text))


#: Lengths of time in seconds. Months and years have no length in days.
_SECONDS = {name: size for size, names in (
    (.001, "ms"), (1, "s sec secs second seconds"),
    (60, "min mins minute minutes"), (3600, "h hr hrs hour hours"),
    (86400, "d day days"), (604800, "w wk wks week weeks"))
    for name in names.split()}
_MONTHS = {"mth": 1, "mths": 1, "month": 1, "months": 1,
           "y": 12, "yr": 12, "yrs": 12, "year": 12, "years": 12}
_SCALES = {"": 1, "k": 1e3, "m": 1e6, "bn": 1e9}
_MEASURED = {"time": "times or lengths of time",
             "months": "lengths in months or years"}
_CLOCK = re.compile(r"([+-]?)\s*(\d{1,6})(?::([0-5]\d)(?::([0-5]\d(?:[.,]\d+)?))?)"
                    r"?\s*(?:([ap])\.?m\.?)?")
_SIZE = re.compile("([+-]?)\\s*([$\u20ac\u00a3\u00a5\u20b9]?)([\\d.,]*\\d)\\s*"
                   "([^\\W\\d_]*)\\.?(?:,|\\s+and\\b)?\\s*")


def _measure(text):
    """What a text measures, as (of what, how much): 9:30, 1:00 pm, 2 days or
    1 day 06:30 in seconds of "time", 1 year in "months", and 12 kg in "kg".
    None for anything else, a plain number too."""
    from .amounts import cell

    low, at = text.strip().lower(), 0
    what, total, sign = None, 0.0, 1
    while at < len(low):
        found = _CLOCK.fullmatch(low, at)
        if found and (found[3] or found[5]):
            mark, hours, minutes, seconds, half = found.groups()
            hours = int(hours)
            if half:
                if hours > 12:
                    return None
                hours = hours % 12 + (12 if half == "p" else 0)
            of, size = "time", (hours * 3600 + int(minutes or 0) * 60
                                + float((seconds or "0").replace(",", ".")))
        elif found := _SIZE.match(low, at):
            mark, money, digits, unit = found.groups()
            size = float(digits) if digits.isdecimal() else cell(digits)
            if size is None:
                return None
            if money and unit in _SCALES:       # £900k is less than £1.2m
                of, size = money, size * _SCALES[unit]
            elif unit == "m" and (what or found.end() < len(low)):
                of, size = "time", size * 60    # 1h 30m. But 5 m may be long
            elif unit in _SECONDS:
                of, size = "time", size * _SECONDS[unit]
            elif unit in _MONTHS:
                of, size = "months", size * _MONTHS[unit]
            elif unit and not money:
                of = "th" if unit in ("st", "nd", "rd") else unit
            else:
                return None
        else:
            return None
        if what and (of != what or of not in ("time", "months")):
            return None
        what, at = of, found.end()
        sign = {"-": -1, "+": 1}.get(mark, sign)
        total += sign * size
    return what and (what, round(total, 6))


def _sizes(measures, what):
    """How much of `what` each of these is, nan where it is no such thing."""
    import numpy as np

    return np.array([found[1] if found and found[0] == what else np.nan
                     for found in measures], dtype=float)


_MOVING = ("today", "yesterday", "tomorrow", "now", "this ", "last ", "next ")
_FROM_TODAY = re.compile(r"(today|yesterday|tomorrow|now)"
                         r"(?: ?([+-]) ?(\d+) ?([a-z]*))?")
_PERIOD = re.compile(r"(this|last|next) (week|month|quarter|year)")
_RUN_OF = re.compile(r"(last|next) (\d+) ([a-z]+)")
_UNITS = {"": "days", "d": "days", "day": "days", "days": "days",
          "w": "weeks", "wk": "weeks", "week": "weeks", "weeks": "weeks",
          "m": "months", "mo": "months", "month": "months",
          "months": "months", "y": "years", "yr": "years", "year": "years",
          "years": "years", "q": "quarters", "quarter": "quarters",
          "quarters": "quarters"}


def _length(n: int, unit: str):
    import pandas as pd

    unit = _UNITS.get(unit)
    if unit is None:
        return None
    if unit == "quarters":
        return pd.DateOffset(months=3 * n)
    return pd.DateOffset(**{unit: n})


def _moving(text: str):
    """`today - 7`, `this month` or `last 30 days` as (start, end, what of
    the clock it goes by), the end left out of it. None for anything else."""
    import pandas as pd

    low = " ".join(text.lower().split())
    if not low.startswith(_MOVING):
        return None
    now = pd.Timestamp.now()
    today, day = now.normalize(), pd.DateOffset(days=1)
    if found := _FROM_TODAY.fullmatch(low):
        word, sign, n, unit = found.groups()
        start = {"today": today, "yesterday": today - day,
                 "tomorrow": today + day, "now": now}[word]
        if n:
            shift = _length(int(n), unit)
            if shift is None:
                return None
            start = start + shift if sign == "+" else start - shift
        if word == "now":
            return start, None, clock.MINUTE
        return start, start + day, clock.DAY
    if found := _PERIOD.fullmatch(low):
        which, unit = found.groups()
        start, part = {
            "week": (today - pd.DateOffset(days=today.weekday()), clock.WEEK),
            "month": (today.replace(day=1), clock.MONTH),
            "quarter": (today.replace(month=3 * ((today.month - 1) // 3) + 1,
                                      day=1), clock.MONTH),
            "year": (today.replace(month=1, day=1), clock.YEAR)}[unit]
        length = _length(1, unit)
        if which != "this":
            start = start + length if which == "next" else start - length
        return start, start + length, part
    if found := _RUN_OF.fullmatch(low):
        length = _length(int(found[2]), found[3])
        if length is None:
            return None
        if found[1] == "last":          # up to and including today
            return today + day - length, today + day, clock.DAY
        return today, today + length, clock.DAY
    return None


def _period(text: str):
    """What a day, month, quarter or year covers as (start, end), or None."""
    from . import dates

    return dates.span(text)


def _span(text: str):
    """What a typed date covers, as `_moving` gives it: a day, a month or a
    year is all of it, and an instant has no end. None if it is no date."""
    from . import dates

    if moving := _moving(text):
        return moving
    if not any(ch.isdigit() for ch in text):
        return None
    if found := _period(text):
        return *found, None
    if re.search(r"\d{4}", text):
        asked = dates.order()
        turned = dates.one(text, dates.MONTH if asked == dates.DAY
                           else dates.DAY)
        if turned is not None:
            raise ValueError(
                f"{text!r} can't be {asked} first, the order this flow reads "
                f"dates in. Write it as {turned:%Y-%m-%d}")
    return None


# -------------------------------------------------------------- the answer

def mask(cells, op, value=None, *, quoted=False, case=False, column="",
         ctx=None, rules=False, wild=False):
    """Which cells of a column pass `op value`: True or False for each row,
    never missing.

    The column decides how the value is read: as a number, a date (in the
    flow's order; `today` and its like too), a length of time, true or false,
    or text. In a column of text a cell written as a number, a date, a time
    or an amount of something counts as one when the value is one. A blank
    passes only `is empty` and the tests that say not. What can't be compared
    stops with a message.

    `value` is a list for `in` and `not in`. `quoted`: it stood in quotes, so
    in a column of text it is just that text. `case`: capitals matter.
    `wild`: * and ? are wildcards. `ctx` is told of cells that are no number
    or date, and where the alphabet has the column in the wrong order.
    `rules`, for the colours of a table: amounts with marks in them are read
    where there is one way to, rather than stop.
    """
    if op in _OPPOSITE:
        return ~mask(cells, _OPPOSITE[op], value, quoted=quoted, case=case,
                     column=column, ctx=ctx, rules=rules, wild=wild)
    if op == "is empty":
        return blank(cells)
    if op == "in":
        items, op = [t for t in map(shown, value) if t.strip()], "="
    else:
        items = ["" if value is None else shown(value)]
        if op == "=" and not items[0].strip():
            return blank(cells)         # x = "" asks for the empty ones

    sort, cells = _sort_of(cells)
    wild = wild and any("*" in text or "?" in text for text in items)
    if sort != "text" and (op in _ORDER or op == "=" and not wild):
        against = {"numbers": _against_numbers, "dates": _against_dates,
                   "lengths": _against_lengths, "truth": _against_truth}[sort]
        return against(cells, op, items, column) if items \
            else _spread(cells, [-1] * len(cells), [])

    codes, kinds = distinct(cells)
    texts = [shown(kind) for kind in kinds]
    if op == "=":
        hits = _same_text(texts, items, case, wild)
        if not quoted:
            hits |= _same_amount(cells, texts, items, hits, column, ctx, rules)
    elif op in _ORDER:
        found = None if quoted else _by_value(cells, texts, op, items[0],
                                              column, rules)
        if found is None:
            hits = _by_letter(texts, op, items[0], case)
            if ctx is not None:
                _say(ctx, (column, "letters"), by_alphabet(
                    texts, op, items[0], column, case))
        else:
            hits, unread, kind = found
            if not rules:
                _say_unread(ctx, column, codes, texts, unread, kind)
    else:
        hits = _in_text(texts, op, items[0], case, wild)
    return _spread(cells, codes, hits & _filled(texts))


def by_itself(op, value) -> bool:
    """Can a cell of text be tested by itself? Not against a number, a date
    or a time: how it is read then depends on the rest of its column."""
    if op == "between":
        return all(by_itself(">=", end) for end in value)
    if op not in _ORDER and op not in ("=", "!="):
        return True
    from .dates import _bare

    text = shown(value)
    try:
        return typed_number(text) is None and _share(text) is None \
            and _measure(text) is None and _span(text) is None \
            and (op not in _ORDER or _bare(text) is None)
    except ValueError:                  # a date the other way round
        return False


def condition_mask(table, groups, ctx=None, **how):
    """The rows that pass a condition, as `parse_condition` gives it."""
    from .headings import find

    passed = None
    for group in groups:
        every = None
        for column, op, value, quoted in group:
            one = mask(table[find(table, column)], op, value, quoted=quoted,
                       column=column, ctx=ctx, **how)
            every = one if every is None else every & one
        passed = every if passed is None else passed | every
    return passed


# ---------------------------------- a column of numbers, dates, or true/false

def _against_numbers(cells, op, items, column):
    import pandas as pd

    from .dates import to_dates

    numbers = [typed_number(text) for text in items]
    if None in numbers:
        spans = [_span(text) for text in items]
        if None not in spans:       # 20260403 spells a day
            return _in_spans(to_dates(cells, column), op, spans)
        raise _no_number(items[numbers.index(None)], column, pd.to_numeric(
            cells.astype(object), errors="coerce").to_numpy(dtype=float))
    if op == "=" and len(numbers) > 1:
        return _is_one_of(cells, numbers)
    if cells.dtype.kind == "O" and (op != "=" or abs(numbers[0]) < _EXACT):
        cells = pd.to_numeric(cells.astype(object), errors="coerce")
    hits = getattr(cells, _ORDER.get(op, "eq"))(numbers[0])
    return hits.fillna(False).astype(bool)


def _no_number(text, column, held) -> ValueError:
    """The stop for a typed word. 50% is 0.5 where the column has 0.12 for
    12%, and 50 where it has 12: one of its numbers says which it is."""
    import numpy as np

    said = f"{text!r} isn't a number, and {column!r} holds numbers"
    share, held = _share(text), held[np.isfinite(held) & (held != 0)]
    if share is None or not len(held):
        return ValueError(said)
    small = np.abs(held) <= 1
    parts = 2 * small.sum() >= len(held)
    one, times = held[small == parts][0], 100 if parts else 1
    return showing(f"{said}, such as {mark(f'{one:.6g}')}. If that means "
                   f"{mark(f'{one * times:.6g}%')}, write "
                   f"{share * 100 / times:.15g}")


def _held_as_text(column, seen, text):
    """The stop for numbers held as text. Once 12% is the number 0.12, 50 and
    50% have to be typed as 0.5, so that is said with it."""
    from .amounts import _refused

    why, number = _refused(column, seen, "max"), _share(text)
    if number is None and (typed_number(text) or 0) > 1:
        number = typed_number(text) / 100
    if number is None or not seen.marks.percent:
        return why
    return why.reword(
        lambda said: f"{said} Then write {number:.15g} for {text}.")


def _is_one_of(cells, numbers):
    """Which cells of a column of numbers are one of these."""
    import numpy as np
    import pandas as pd

    if isinstance(cells.dtype, np.dtype) and cells.dtype.kind in "iuf":
        if cells.dtype.kind != "f":
            numbers = [int(n) for n in numbers if n == n // 1]
        else:       # 0.1 in a short decimal column isn't quite 0.1
            numbers = np.array(numbers, dtype=float).astype(cells.dtype)
        return cells.isin(numbers)
    if all(abs(n) < _EXACT for n in numbers):
        return pd.to_numeric(cells.astype(object), errors="coerce").isin(
            numbers)
    codes, kinds = distinct(cells)
    wanted = set(numbers)
    return _spread(cells, codes, [kind in wanted for kind in kinds])


def _against_dates(cells, op, items, column):
    from . import dates

    spans = [_span(text) for text in items]
    if None in spans:
        text = items[spans.index(None)]
        third = "03/04/2026" if dates.order() == dates.DAY else "04/03/2026"
        raise ValueError(
            f"{text!r} isn't a date, and {column!r} holds dates. Try "
            f"2026-04-03, {third} (3 April), today - 7 or this month")
    return _in_spans(cells, op, spans)


def _in_spans(cells, op, spans, last=None):
    """Which dates are in, before or after these stretches of time. `last` is
    where a cell that is one itself ends, as Q1 2026 does: it is only in one
    that holds all of it."""
    import numpy as np
    import pandas as pd

    starts, ends = [], []
    zone = cells.dt.tz
    for start, end, part in spans:
        if part is not None:
            clock.note(part)
        if part == clock.MINUTE and op == "=":      # now is this minute
            start = start.floor("min")
            end = start + pd.Timedelta(minutes=1)
        elif end is None:
            end = start + pd.Timedelta(microseconds=1)
        for edge, edges in ((start, starts), (end, ends)):
            if zone is not None and edge.tzinfo is None:
                # An hour the clocks leave out starts at the next, and one
                # that comes twice is the first.
                edge = edge.tz_localize(zone, ambiguous=True,
                                        nonexistent="shift_forward")
            elif zone is None and edge.tzinfo is not None:
                edge = edge.tz_localize(None)
            edges.append(edge.as_unit("us").asm8.astype("int64"))
    when = pd.DatetimeIndex(cells).as_unit("us").asi8
    if op == "=":
        order = np.argsort(starts)
        starts = np.asarray(starts)[order]
        ends = np.maximum.accumulate(np.asarray(ends)[order])
        at = np.searchsorted(starts, when, side="right") - 1
        if last is not None:
            when = pd.DatetimeIndex(last).as_unit("us").asi8
        hits = (at >= 0) & (when < ends[at])
    else:
        hits = {"<": when < starts[0], "<=": when < ends[0],
                ">": when >= ends[0], ">=": when >= starts[0]}[op]
    return pd.Series(hits & cells.notna().to_numpy(), index=cells.index)


def _against_lengths(cells, op, items, column):
    import pandas as pd

    sizes = [("time", 0) if typed_number(text) == 0 else _measure(text)
             for text in items]
    for text, size in zip(items, sizes):
        if size is None or size[0] != "time":
            raise ValueError(
                f"{text!r} isn't a length of time, and {column!r} holds "
                f"lengths of time. Try 2 days, 36 hours or 1 day 06:30")
    sizes = [pd.Timedelta(seconds=size) for _, size in sizes]
    return cells.isin(sizes) if op == "=" \
        else getattr(cells, _ORDER[op])(sizes[0])


def _against_truth(cells, op, items, column):
    cells = cells.astype("boolean")
    if op != "=" and (number := typed_number(items[0])) is not None:
        hits = getattr(cells.astype("Int64"), _ORDER[op])(number)
        return hits.fillna(False).astype(bool)
    wanted = [_TRUTH.get(text.strip().lower()) for text in items]
    if op != "=" or None in wanted:
        text = items[wanted.index(None)] if None in wanted else items[0]
        raise ValueError(f"{column!r} holds true and false, so it can be "
                         f"= true or = false, and not compared with {text!r}")
    return cells.isin(wanted).fillna(False).astype(bool)


# --------------------------------------------------------- a column of text

def _filled(texts):
    import numpy as np

    return np.array([bool(text.strip()) for text in texts], dtype=bool)


def _wildcards(text: str, case: bool, before="", after=""):
    """Text with * for any run of characters and ? for one, as a pattern."""
    body = "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch)
                   for ch in text)
    # DOTALL: a cell with a line break in it is still one value to match.
    return re.compile(before + body + after,
                      re.DOTALL | (0 if case else re.IGNORECASE))


def _same_text(texts, items, case, wild):
    import numpy as np

    fold = str if case else str.casefold
    wanted = {fold(text) for text in items}
    hits = np.array([fold(t) in wanted for t in texts], dtype=bool)
    for text in items if wild else ():
        if "*" in text or "?" in text:
            fits = _wildcards(text, case).fullmatch
            hits |= np.array([bool(fits(t)) for t in texts], dtype=bool)
    return hits


def _in_text(texts, op, text, case, wild):
    import numpy as np

    if op == "matches":
        try:
            found = re.compile(text, 0 if case else re.IGNORECASE).search
        except re.error as exc:
            raise ValueError(f"{text!r} isn't a valid pattern ({exc}). To "
                             f"find the text as typed, use 'contains'."
                             ) from None
    elif wild:
        found = _wildcards(text, case, r"\A" if op == "starts" else "",
                           r"\Z" if op == "ends" else "").search
    else:
        fold = str if case else str.casefold
        key = fold(text)
        test = {"contains": str.__contains__, "starts": str.startswith,
                "ends": str.endswith}[op]
        return np.array([test(fold(t), key) for t in texts], dtype=bool)
    return np.array([bool(found(t)) for t in texts], dtype=bool)


def _by_letter(texts, op, text, case):
    import operator

    import numpy as np

    fold = str if case else str.casefold
    test, key = getattr(operator, _ORDER[op]), fold(text)
    return np.array([test(fold(t), key) for t in texts], dtype=bool)


def _numbers(texts, cells):
    """(the texts in plain digits as numbers, nan for the rest; what `look`
    says of the column, if there are amounts with marks in it)."""
    import numpy as np
    import pandas as pd

    from .amounts import Marks, look

    plain = pd.to_numeric(pd.Series(texts, dtype=object), errors="coerce"
                          ).to_numpy(dtype=float, copy=True)
    plain[np.isinf(plain)] = np.nan             # the word "inf"
    if any(_MARKED.fullmatch(texts[i]) for i in np.flatnonzero(
            np.isnan(plain))):
        seen = look(cells)
        if seen.marks not in (None, Marks()):
            return plain, seen
    return plain, None


def _marked(texts, seen):
    import pandas as pd

    from .amounts import read

    return read(pd.Series(texts, dtype=object), seen.marks).to_numpy(
        dtype=float)


def _as_dates(texts, plain, column, digits_typed=False):
    """(When each text is that is written as a date, the last of what it
    covers): a month, a quarter or a year is a label, from its first day to
    its last. None if there are none. Where the date asked for is only digits,
    2026, it is more likely an amount unless the column has more dates than
    plain digits."""
    import numpy as np
    import pandas as pd

    from .dates import _YEAR, periods, to_dates

    digits = ~np.isnan(plain)
    if digits_typed and digits.all():
        return None
    labels = periods(texts)
    years = {text for text in texts if _YEAR.fullmatch(text.strip())}
    # 2024 is a year beside 20260403, and an amount beside 40.
    if years and all(text in years or re.fullmatch(r"\d{8}", text.strip())
                     for text, number in zip(texts, digits) if number):
        labels.update(dict.fromkeys(years))
    amounts = [number and text not in labels
               for text, number in zip(texts, digits)]
    if digits_typed and 2 * sum(amounts) >= len(texts):
        return None
    covers = {text: _period(text) for text in labels}
    first = to_dates(pd.Series([covers[text][0] if text in covers else text
                                for text in texts], dtype=object), column)
    if first.notna().sum() <= (sum(amounts) if digits_typed else 0):
        return None
    at = [i for i, text in enumerate(texts) if text in covers]
    last = first.copy()
    last.iloc[at] = [covers[texts[i]][1] - pd.Timedelta(microseconds=1)
                     for i in at]
    return first, last


def _same_amount(cells, texts, items, hits, column, ctx, rules):
    """The texts that are the same number, time or date as one of `items`,
    however it is written. `hits` are the ones that are the same text.

    A month, a quarter or a year is a label first: where that very text is in
    the column, only it is meant, and not the months of Q1 2026 beside it.
    Where it isn't, whatever lies inside it is."""
    import numpy as np
    import pandas as pd

    from .dates import _CODE as _DAY_CODE, DateOrderError

    def label(span) -> bool:
        return span[1] is not None and span[1] - span[0] > pd.Timedelta(days=1)

    found = np.zeros(len(texts), dtype=bool)
    have = {texts[i].casefold() for i in np.flatnonzero(hits)}
    # The numbers whose very text is in the column, and the others.
    numbers, absent, shares, codes = set(), set(), set(), {}
    days, digits, sizes = [], [], {}
    for text in items:
        number, there = typed_number(text), text.casefold() in have
        if number is not None:
            if _is_code(text):
                codes[number] = text
            elif abs(number) < _EXACT and not (
                    there and text.strip().endswith(".0")):
                (numbers if there else absent).add(number)
            if _DATE_DIGITS.fullmatch(text) and (span := _span(text)) \
                    and not (there and label(span)):
                digits.append(span)
            continue
        if (share := _share(text)) is not None:
            shares.add(share)
            continue
        try:
            span = _span(text)
        except ValueError as why:       # so it is just that text
            _say(ctx, (column, text), f"{why}. As it stands, only that very "
                                      f"text is found in {column!r}")
            continue
        if span and label(span):
            alike = [one.casefold() == text.casefold() for one in texts]
            found |= alike              # q1 2026 too, where capitals matter
            if not any(alike):
                days.append(span)
        elif span:                      # 12-05-26 may be a sort code
            if not (there and _DAY_CODE.fullmatch(text.strip())):
                days.append(span)
        elif (size := _measure(text)) and (
                size[0] == "time" and _CLOCK.fullmatch(text.strip().lower())
                or size[0] in ("time", "months") and not there):
            sizes.setdefault(size[0], set()).add(size[1])

    plain = None
    if numbers or absent or shares or codes and not hits.any():
        plain, seen = _numbers(texts, cells)
        for i in np.flatnonzero(np.isin(plain, [*codes]))[:1]:
            _say(ctx, (column, "code"), (
                f"{codes[plain[i]]!r} is looked for as it is written, and "
                f"{column!r} has {texts[i]!r}. Write it that way to find it"))
        # 1.10 beside 1.1 is another code, and alone it is that number.
        for i in np.flatnonzero(np.isin(plain, [*numbers, *absent])):
            text = texts[i].strip()
            found[i] = not _CODE.match(text) and (
                plain[i] in absent or bool(_AS_NUMBER.fullmatch(text)))
        if seen and not (rules and seen.other):
            wanted = numbers | absent
            if seen.marks.percent and not rules:        # 60, for 60%?
                wanted |= {number / 100 for number in wanted}
            wanted |= shares
            more = np.isin(_marked(texts, seen), [*wanted]) & ~hits \
                & np.isnan(plain)
            # Only a trouble where it is the number that was asked for.
            if more.any() and not rules:
                raise _held_as_text(column, seen, items[0])
            found |= more
    if sizes:
        measures = [_measure(text) for text in texts]
        for of, wanted in sizes.items():
            found |= np.isin(_sizes(measures, of), [*wanted])
    try:
        for spans in filter(None, (days, digits)):
            if plain is None:
                plain, _seen = _numbers(texts, cells)
            dates = _as_dates(texts, plain, column, spans is digits)
            if dates is not None:
                found |= _in_spans(dates[0], "=", spans, dates[1]).to_numpy()
    except ValueError as why:
        if not rules and (isinstance(why, DateOrderError)
                          or not (hits | found).any()):
            raise
    return found


def _by_value(cells, texts, op, text, column, rules):
    """(which texts pass, which couldn't be read, as what), for a number, a
    date, a time or an amount of something. None if `text` is none of them,
    and goes by alphabet."""
    import operator

    import numpy as np
    import pandas as pd

    from .dates import _bare, without_year

    test = getattr(operator, _ORDER[op])
    if asked := _bare(text):                # Jan 31, 25-Apr, Jan
        days = without_year(pd.Series(texts, dtype=object))
        if days and "time" not in (days[0], asked[0]):
            start = pd.Timestamp(asked[1])
            end = {"day": start + pd.Timedelta(days=1), "month":
                   start + pd.offsets.MonthBegin(1)}.get(asked[0])
            return (_in_spans(days[1], op, [(start, end, None)]).to_numpy(),
                    days[1].isna().to_numpy(), "days of a year")
    number, share = typed_number(text), _share(text)
    known = number is not None or share is not None
    span = _span(text) if not known or _DATE_DIGITS.fullmatch(text) else None
    if not known and span is None:
        if (size := _measure(text)) is None:
            return None
        of, much = size
        measures = [_measure(text) for text in texts]
        if of not in _MEASURED and any(m and m[0] != of for m in measures):
            return None                 # 10A and 12B are codes
        sizes = _sizes(measures, of)
        return test(sizes, much), np.isnan(sizes), _MEASURED.get(
            of, f"amounts like {text}")
    plain, seen = _numbers(texts, cells)
    if span is not None:
        dates = _as_dates(texts, plain, column, known)
        if dates is not None:
            return (_in_spans(dates[0], op, [span]).to_numpy(),
                    dates[0].isna().to_numpy(), "dates")
        if not known:
            nothing = np.zeros(len(texts), dtype=bool)
            return nothing, ~nothing, "dates"
    if seen and not rules:
        raise _held_as_text(column, seen, text)
    percent = seen is not None and seen.marks.percent
    if share is not None and not percent and not np.isnan(plain).all():
        raise _no_number(text, column, plain)
    if seen and seen.other is None:
        if percent and number and abs(number) > 1:
            raise showing(f"{column!r} holds percentages, such as "
                          f"{mark(repr(seen.example))}. Write {text}% or "
                          f"{number * 100:.15g}%")
        plain = _marked(texts, seen)
    return (test(plain, float(number if share is None else share)),
            np.isnan(plain), "numbers")


def by_alphabet(texts, op, text, column, case=False) -> str:
    """What to say where `op text` goes by the alphabet over numbers, dates,
    times or lengths, which has them in the wrong order; "" where it is right:
    words, codes of one width, the year first."""
    try:
        first, then, _kind = _misplaced(texts, op, text, column, case) \
            or ("",) * 3
    except ValueError:                  # some dates are the other way round
        first = ""
    return first and (f"{column!r} is compared with {text!r} as text, by "
                      f"alphabet, where {first!r} comes before {then!r}")


def _misplaced(texts, op, text, column, case=True):
    """(a text, the one it should come after, "dates" or another kind) where
    the alphabet gives another answer to `op text` than what the texts stand
    for, or None. By the first few thousand of them."""
    import operator

    import numpy as np
    import pandas as pd

    from .dates import DateOrderError

    fold = str if case else str.casefold
    test = getattr(operator, _ORDER[op])
    texts = sorted({*map(str.strip, texts[:5000])} - {"", text}, key=fold)
    texts.append(text)
    plain, seen = _numbers(texts, pd.Series(texts, dtype=object))
    try:
        dates = _as_dates(texts, plain, column)
    except ValueError as why:
        if isinstance(why, DateOrderError) and _period(text):
            raise
        dates = None                    # no word can be put among them
    measures = [_measure(one) for one in texts]
    ways = [("dates", None if dates is None else np.where(
        dates[0].isna(), np.nan,
        pd.DatetimeIndex(dates[0]).asi8.astype(float)))]
    ways += [("numbers", plain if seen is None else _marked(texts, seen))]
    ways += [("sizes", _sizes(measures, of))
             for of in dict.fromkeys(found[0] for found in measures if found)]
    for kind, size in ways:
        if size is None:
            continue
        known = np.flatnonzero(~np.isnan(size[:-1]))
        most, typed = 2 * len(known) >= len(texts) - 1, not np.isnan(size[-1])
        for i in known if typed else ():
            if test(size[i], size[-1]) != test(fold(texts[i]), fold(text)):
                return *sorted((texts[i], text), key=fold), kind
        if most and (kind == "dates" or not typed):
            for i, j in zip(known, known[1:]):
                if size[i] > size[j]:
                    return texts[i], texts[j], kind
        if most and typed and len(known):
            return None                 # 20260403 is a day, and no amount
    return None


def _say_unread(ctx, column, codes, texts, unread, kind):
    """Say once how many cells couldn't be compared, being "n/a" or so."""
    import numpy as np
    import pandas as pd

    from .losses import examples

    filled = _filled(texts)
    odd = np.flatnonzero(unread & filled)
    if ctx is None or not len(odd):
        return
    count, every = (int(np.isin(codes, which).sum())
                    for which in (odd, np.flatnonzero(filled)))
    _say(ctx, (column, kind), (
        f"{count:,} of {every:,} values in {column!r} aren't {kind}, "
        f"such as {examples(pd.Series([texts[i] for i in odd[:3]]))}, "
        f"so they don't pass"))


def _say(ctx, about, words, how="log") -> None:
    said = set() if ctx is None else vars(ctx).setdefault("_said_unread",
                                                          set())
    if ctx is not None and words and about not in said:
        said.add(about)
        getattr(ctx, how)(words)


# ---------------------------------------------------------- ticks and clicks

def same_value(cells, picked):
    """Which cells are one of the ticked or clicked values. By value where the
    column holds numbers or dates, so that 2026 and 2026.0 are one tick,
    whichever was saved; by its exact text anywhere else."""
    return picker(cells)(picked)


def picker(cells, missing: bool = False):
    """`same_value` for asking the same column again and again. With
    `missing`, a pick reading "nan" or "None" is a click on such a cell."""
    import pandas as pd

    given = cells
    sort, cells = _sort_of(given)
    codes = kinds = None

    def by_text(texts):
        nonlocal codes, kinds
        if kinds is None:
            codes, kinds = distinct(cells)
            kinds = [(str(kind), shown(kind)) for kind in kinds]
        return _spread(cells, codes, [a in texts or b in texts
                                      for a, b in kinds])

    def by_value(picked):
        texts = {shown(p) for p in picked}
        if sort == "numbers":
            return _is_one_of(cells, [
                n for text in texts if (n := float(text) if text in (
                    "inf", "-inf") else typed_number(text)) is not None])
        if sort == "truth":
            wanted = [_TRUTH[t] for t in map(str.lower, texts) if t in _TRUTH]
            return cells.astype("boolean").isin(wanted).fillna(False) \
                .astype(bool)
        if sort == "dates":
            when = [t for t in map(_picked_moment, texts) if t is not None
                    and (t.tzinfo is None) == (cells.dt.tz is None)]
            return cells.isin(when)
        return by_text(texts | set(map(str, picked)))

    def hits(picked):
        hit = by_value(picked)
        if missing and _MISSING & set(picked):
            gone = given.isna().to_numpy()
            hit = hit.to_numpy(copy=True)
            hit[gone] = given[gone].map(str).isin(picked)
            hit = pd.Series(hit, index=given.index)
        return hit
    return hits


def listing(cells):
    """How a card lists a saved tick of this column: an old 2026.0 as 2026.
    Text is listed as it is."""
    from pandas.api.types import infer_dtype

    held = getattr(cells.dtype, "categories", cells)
    if held.dtype == object and infer_dtype(held, skipna=True) not in (
            "string", "date", "datetime"):      # each as it was written
        as_listed = {str(kind): shown(kind) for kind in distinct(cells)[1]}
        return lambda text: as_listed.get(text, text)
    read = {"numbers": typed_number, "dates": _picked_moment}.get(
        _sort_of(cells)[0]) if held.dtype.kind in "iufM" \
        or held.dtype == object else None

    def listed(text):
        value = read(text) if read else None
        return text if value is None else shown(value)
    return listed


def _picked_moment(text):
    """A ticked date, as a card or a chart wrote it, or None."""
    import pandas as pd

    from .dates import one

    try:                                # to the last of its decimals
        return pd.Timestamp(text) if re.match(r"\d{4}-\d\d-\d\d", text) \
            else one(text)
    except ValueError:
        return None


# ----------------------------------------------------------- pandas formulas

def evaluate(table, formula: str, ctx=None):
    """A formula worked out on a table: Expression, and Filter Rows' query. It
    is pandas' own language, with the functions and spellings of `formulas`.

    Its columns are found by how their headings read. A quoted date beside a
    column of dates is read as a condition reads it (`mask`), and two columns
    of dates or times are compared by time, held as text or not. It stops
    where pandas would go on with another answer than the one that was meant:
    a heading that two columns have, dates held as text beside `today`, and
    numbers held as text that are multiplied, added up, ranked or compared.
    """
    from decimal import InvalidOperation

    import pandas as pd
    from pandas.api.types import infer_dtype

    from . import formulas
    from .amounts import NotNumbers
    from .column_refs import quote_bare_columns, segments
    from .dates import DateOrderError, NotDates
    from .headings import _Labels, find, reads

    columns, text, labels = {}, "", _Labels(table)
    for chunk, quoted in segments(quote_bare_columns(
            formulas.one_quote(formula), table.columns)):
        if quoted and chunk.startswith("`"):
            label = find(table, chunk.strip("`"))
            chunk = f"_column_{len(columns)}"   # pandas can't take them all
            columns[chunk] = label
        elif not quoted:
            # What stands before a ( is a function, also beside a column
            # called left. A name that is no column may be `and`.
            for name in re.findall(r"(?<![\w.@])[^\W\d]\w*(?!\w|\s*\()",
                                   chunk):
                if labels.match(name):
                    columns[name] = labels.picked(name, False)[0]
            numbers = set(re.findall(r"(?<![\w.])\d+(?![\w.])", chunk))
            for name in numbers & set(map(reads, table.columns)):
                if ctx is not None:
                    ctx.log(f"{name} is read as the number. For the column "
                            f"with that heading, write `{name}`.")
        text += chunk
    used = pd.DataFrame({name: table[label] for name, label
                         in columns.items()}, index=table.index, copy=False)
    if re.search(r"\.(array|_)", text):
        used = used.copy()          # price.array can be written into

    plan = None

    def by_pandas(text, ctx):
        text, made = _checked(used, columns, text, ctx,
                              plan is not None and plan.fresh)
        try:
            return _worked_out(used, text, made)
        except TypeError as why:    # the largest of texts held as objects,
            texts = {name: cells.astype("str") for name, cells in used.items()
                     if cells.dtype == object   # one of them missing
                     and infer_dtype(cells, skipna=True) == "string"}
            if not texts:
                raise _mixed(why) from None
            try:
                return _worked_out(used.assign(**texts), text, made)
            except TypeError as why:
                raise _mixed(why) from None
        except (AttributeError, InvalidOperation) as why:
            raise _mixed(why) from None

    try:
        plan = formulas.read(text, columns)
        answer = by_pandas(text, ctx) if plan is None else \
            formulas.work_out(plan, used, columns, ctx, by_pandas)
    except (NotNumbers, NotDates, DateOrderError) as why:
        if not isinstance(why.column, _Made):
            raise
        raise _about_the_chain(why) from None
    except Exception as why:
        said = formulas.reason(why, text, columns, lambda name: str(
            labels.missing([name])))
        if not said:
            raise
        raise formulas.FormulaError(said) from None
    if isinstance(answer, (list, tuple)) and len(answer) != len(table) \
            and text.lstrip()[:1] != "[":
        raise formulas.FormulaError(
            "This makes several values where a row takes one. A number is "
            "written without a comma, as in 1000.5")
    return answer


def _worked_out(used, text, made):
    """What pandas makes of a piece of a formula. It hands out the cells of the
    table itself, and `inplace=True` in a formula would write into those. The
    columns that are named here copy themselves before anything does."""
    text, texts = _apart(text)
    return used.eval(text, resolvers=[made | texts, dict(used.items())])


def _apart(text: str) -> tuple:
    """(the formula, {name: text}) with a name in place of each text that has
    a backtick in it. The headings have names of their own by now, and pandas
    would take what lies between two of these backticks for one more."""
    import ast

    texts: dict = {}
    if "`" not in text:
        return text, texts
    tree = ast.parse(_in_words(text), mode="eval")

    def named(value):
        name = f"_text_{len(texts)}"
        texts[name] = value
        return ast.Name(name)

    class Name(ast.NodeTransformer):
        def visit_Constant(self, part):
            if not isinstance(part.value, str) or "`" not in part.value:
                return part
            return named(part.value)

        def visit_List(self, part):
            """One name for all of it: pandas 3.1 stops at a list with
            nothing but one name in it."""
            if "`" in ast.unparse(part):
                with suppress(ValueError):      # not texts and numbers alone
                    return named(list(ast.literal_eval(part)))
            return self.generic_visit(part)

        visit_Tuple = visit_List

    return ast.unparse(Name().visit(tree)), texts


def _in_words(text: str) -> str:
    """The formula with `and` for & and `or` for |, as pandas reads them."""
    from .column_refs import segments

    return "".join(chunk if quoted else chunk.replace("&", " and ").replace(
        "|", " or ") for chunk, quoted in segments(text)).strip()


def _mixed(why):
    """pandas' error for numbers that it can't work out together, such as an
    Int64 with one of Arrow's, or objects with a gap among them, in plain
    words. It can trip over its own message for that. Any other error stays."""
    from decimal import InvalidOperation

    if isinstance(why, InvalidOperation) or re.match(
            r"unsupported operand type|operation '.*' not supported"
            r"|'..?' not supported between|Invalid comparison between"
            r"|'\w+' object has no attribute 'type'"
            r"|boolean value of NA is ambiguous", str(why)):
        return TypeError("These columns can't be worked out together. Either "
                         "one holds no numbers, or they hold them in "
                         "different ways. Convert Types can make them all "
                         "float")
    return why


class _Made(str):
    """The heading of a column, for the cells that a chain of calls or a
    function makes of it. `words` is that as it was typed, and `cells` what it
    makes. With `dates` the column itself holds them. `source` is the column
    that one text is taken out of, as in paid.iloc[0]: its cells and
    heading."""

    def __new__(cls, label, words, cells, dates, source=None):
        made = super().__new__(cls, label)
        made.label, made.words, made.cells = label, words, cells
        made.dates, made.source = dates, source
        return made


def _about_the_chain(why):
    """The stop at a column as one at what a chain of calls makes of it, with
    what to do in the formula. There is no button: Convert Types works on the
    column, which can hold dates already, or be no number before the chain has
    been at it."""
    from .amounts import NotNumbers, _refused, look

    made = why.column
    if made.source:
        cells, made = made.source
        if isinstance(why, NotNumbers):     # 100 can stand beside 95.50
            why = _refused(made, look(cells), "max")
        if not isinstance(made, _Made):
            why.column = made
            why.fix = why.fix if isinstance(why, NotNumbers) else None
            return why
    why.column, why.fix = made.label, None
    apart = (f"make {made.words} a column of its own in an Expression step "
             f"before this one")
    advice = {
        "put a Convert Types step in front of this one":
            f"{apart}, and put a Convert Types step between them",
        "turn it into dates with Convert Types first":
            f"{apart}, and turn that into dates with Convert Types",
        "convert this column with Convert Types":
            f"{apart} and convert that with Convert Types",
        "(?=the conditions of|card and group by|sort and window function)":
            f"{apart}. "}
    try:
        made.cells.astype("float")
        advice = {"put a Convert Types step in front of this one.*":
                  f"add .astype('float') after {made.words}.", **advice}
    except (TypeError, ValueError):
        pass
    if made.dates:
        advice = {"(turn it into dates|the conditions of|change the flow).*":
                  f"use {str(made)!r} itself, which holds dates.", **advice}

    def change(said: str) -> str:
        if said.startswith((f"'{made}'", repr(str(made)))):
            said = f"What the formula makes of {said}"
        for old, new in advice.items():
            said = re.sub(old, lambda at: new if said[at.start()].islower()
                          else new[0].upper() + new[1:], said,
                          flags=re.IGNORECASE | re.DOTALL)
        return said
    return why.reword(change)


def _checked(used, columns, text, ctx, fresh=False):
    """(The formula for pandas to work out, the columns made here for it):
    `_made_0 == True` stands in it for `due == '2026-04-03'`. `fresh`: it has
    something in it that pandas hasn't got, so no old flow relies on it."""
    import ast
    import operator
    from decimal import Decimal
    from functools import reduce

    import pandas as pd

    from . import formulas
    from .amounts import amounts, look

    plain = _in_words(text)
    try:
        tree = ast.parse(plain, mode="eval")
    except SyntaxError:             # pandas will say
        return text, {}
    made, chains = {}, {}

    def quoted(part) -> list:
        return [one.value for one in getattr(part, "elts", [part])
                if isinstance(one, ast.Constant) and isinstance(one.value, str)]

    def base(part):
        """The name of the column a chain of calls begins with, or None."""
        while isinstance(part, (ast.Attribute, ast.Subscript, ast.Call)):
            part = part.func if isinstance(part, ast.Call) else part.value
        name = getattr(part, "id", None)
        return name if name in columns else None

    def typed(part) -> str:
        """A piece of the formula as it was typed."""
        words = ast.get_source_segment(plain, part) or ast.unparse(part)
        words = words.replace("  and  ", " & ").replace("  or  ", " | ")
        return re.sub(r"\b_column_\d+\b", lambda at: (
            getattr(columns[at[0]], "words", None) or f"`{columns[at[0]]}`"
            if at[0] in columns else at[0]), words)

    def column(part, beside_text=False):
        """(the cells, the heading) of a column, or of what a chain of calls
        such as paid.shift(1) makes of one held as text or dates. `beside_text`
        takes n * 2 as well. None for any other piece of a formula."""
        name = base(part)
        if isinstance(part, ast.Name):
            return name and (used[name], columns[name])
        if isinstance(part, ast.Constant) or not beside_text and (
                name is None or _sort_of(used[name])[0] == "numbers"):
            return None
        words = ast.unparse(part)
        if words not in chains:
            try:
                cells = _worked_out(used, words, made)
            except Exception:                   # pandas will say
                cells = None
            source, inner = None, part
            if isinstance(cells, str):          # paid.iloc[0]
                while name and not source:
                    inner = inner.func if isinstance(inner, ast.Call) \
                        else inner.value
                    source = column(inner)
                kind = source and source[0].dtype
                cells = pd.Series(cells, index=used.index, dtype=(
                    kind if cells in _own_order(kind) else object))
            chains[words] = (cells, name and _Made(
                columns[name], typed(part), cells,
                _sort_of(used[name])[0] == "dates", source)) \
                if isinstance(cells, pd.Series) else None
        return chains[words]

    def answer(left, op, right):
        """The rows that pass, where pandas would have others, or None."""
        for part, sign, value in ((left, op, right),
                                  (right, _TURNED.get(op, op), left)):
            texts, numbers = quoted(value), _numbers_in(value)
            truth = [one.value for one in getattr(value, "elts", [value])
                     if isinstance(one, ast.Constant)
                     and isinstance(one.value, bool)]
            if truth and (found := column(part)):
                _check_truth(*found, sign, truth[0], fresh, ctx)
            if (texts or numbers) and quoted(part) \
                    and isinstance(part, ast.Constant):
                return _two_constants(part.value, sign, texts or numbers,
                                      part is left, used.index, ctx)
            found = column(part) if texts or numbers else None
            if found and texts:
                hits = _against_quoted(*found, sign, texts, ctx)
                return _one_text(found[0], sign, texts) \
                    if hits is None and _is_picked(found[1]) else hits
            if found:
                _check_number(*found, sign, numbers)
        one, two = column(left), column(right)
        if one and two and _is_picked(one[1]) and _is_picked(two[1]):
            hits = _against_column(one, two, op, ctx)
            return _one_text(one[0], op, [two[0].iloc[0]]) if hits is None \
                else hits
        if one and not two and _sort_of(one[0])[0] == "text":
            two = column(right, beside_text=True)
        elif two and not one and _sort_of(two[0])[0] == "text":
            one = column(left, beside_text=True)
        return _against_column(one, two, op, ctx) if one and two else None

    def settle(pairs, apart=False):
        """A column that says which rows pass all of these comparisons. None
        where pandas has the same, unless they have to be worked out `apart`."""
        hits = [answer(*pair) for pair in pairs]
        if all(one is None for one in hits) and not apart:
            return None
        for at, (left, op, right) in enumerate(pairs):
            if hits[at] is None:
                hits[at] = _worked_out(
                    used, f"({ast.unparse(left)}) {op} ({ast.unparse(right)})",
                    made)
        name = f"_made_{len(made)}"
        made[name] = reduce(operator.and_, hits)
        return ast.Name(name)

    def kinds(side) -> tuple:
        """Whether a column has Decimals in it, and whether it, or what was
        typed, has floats."""
        cells = used.get(getattr(side, "id", None))
        if cells is None:
            held = _numbers_in(side)
        elif cells.dtype.kind == "O" and _sort_of(cells)[0] == "numbers":
            held = cells.dropna()
        else:
            return False, cells.dtype.kind == "f"
        types = set(map(type, held))
        return Decimal in types, any(issubclass(one, float) for one in types)

    def as_floats(sides) -> None:
        """Puts floats in place of a column of Decimals, as a database gives
        them, that is compared with some. 9.99 is held as a little more than
        that, so to Python no Decimal is equal to it, or reaches it."""
        exact, close = zip(*map(kinds, sides))
        if not (exact[0] and close[1] or exact[1] and close[0]):
            return
        both = [used.get(getattr(side, "id", None)) for side in sides]
        # Beside one of Arrow's, an old p != q lets a blank among both kinds
        # pass, as it always did, but none among floats.
        if not fresh and any(map(operator.and_, exact, close)) and any(
                isinstance(getattr(cells, "dtype", None), pd.ArrowDtype)
                for cells in both):
            return
        loose = all(cells is not None and (cells.dtype == object or fresh
                                           and cells.dtype.kind == "O")
                    for cells in both)
        for at, cells in enumerate(both):
            if loose:
                # Both can hold ids of 17 digits as well, as after coalesce(),
                # and those are no floats. So 1.4 becomes a Decimal.
                cells = pd.Series([
                    Decimal(str(one)) if isinstance(one, float) and one == one
                    else one for one in cells], cells.index, dtype=object)
            elif exact[at]:
                # By way of objects: to Arrow itself 1.40 is above 1.4. Its
                # blanks stay blank in the answer.
                arrow = isinstance(cells.dtype, pd.ArrowDtype)
                cells = pd.to_numeric(cells.astype(object)).astype(
                    "float64").astype("double[pyarrow]" if arrow else "float64")
            else:
                continue
            name = f"_made_{len(made)}"
            made[name] = cells
            sides[at] = ast.Name(name)

    def check(step, how, args):
        """Looks at paid.max(), of a chain and per group too."""
        call = step.func.value
        by = getattr(getattr(call, "func", None), "attr", None)
        if how not in _WORKED_OUT or by in ("rolling", "expanding", "ewm"):
            return                      # those read the text as numbers
        holder = call.func if by == "groupby" else step.func
        part = holder.value
        found, name = column(part), base(part)
        if found:
            holder.value = ast.Name("_cells")
            words = ast.unparse(ast.Call(step.func, args, step.keywords))
            holder.value = part
            _check_worked_out(*found, how, lambda cells: pd.Series(_worked_out(
                used, words, made | {"_cells": cells})), ctx)
            return
        while name and not found:       # paid.to_frame() is no column
            part = part.func if isinstance(part, ast.Call) else part.value
            found = column(part)
        if found and ctx is not None and look(
                found[0].dropna().iloc[:1000]).kind in _HOLDS:
            ctx.lost(f"{found[1]!r} holds numbers as text, so {how}() may go "
                     f"by the alphabet here. Convert Types turns them into "
                     f"numbers.")

    # What is inside comes first: the largest before what is compared with it.
    for step in reversed(list(ast.walk(tree))):
        if isinstance(step, ast.Compare):
            pairs, given = [], [step.left, *step.comparators]
            for left, op, right in zip(given, step.ops, given[1:]):
                sides = [left, right]
                as_floats(sides)
                pairs.append((sides[0], _SIGNS.get(type(op).__name__, "=="),
                              sides[1]))
            step.left = pairs[0][0]
            step.comparators = [right for _left, _op, right in pairs]
            # Decimals are floats in `cost <= 2.5`, and not in `id < cost`.
            name = settle(pairs, any(one[2] is not two[0] for one, two
                                     in zip(pairs, pairs[1:])))
            if name:
                step.left, step.ops = name, [ast.Eq()]
                step.comparators = [ast.Constant(True)]
        elif isinstance(step, ast.Call) and isinstance(step.func, ast.Name):
            if wrong := formulas.wrong_count(step.func.id, step.args, typed):
                raise formulas.FormulaError(wrong)
        elif isinstance(step, ast.Call) and isinstance(step.func,
                                                       ast.Attribute):
            cells, asked, pairs = step.func.value, step.func.attr, []
            if asked == "between" and len(step.args) == 2:
                ends = "".join(text for word in step.keywords
                               for text in quoted(word.value))
                pairs = [(cells, op, end) for op, end in zip(
                    _ENDS.get(ends, (">=", "<=")), step.args)]
            elif asked in _METHODS and len(step.args) == 1:
                pairs = [(cells, _METHODS[asked], step.args[0])]
            if name := pairs and settle(pairs):
                step.func = ast.Attribute(name, "eq")
                step.args, step.keywords = [ast.Constant(True)], []
            elif asked in ("agg", "aggregate", "transform") and step.args:
                for how in quoted(step.args[0]):
                    check(step, how, [ast.Constant(how), *step.args[1:]])
            else:
                check(step, asked, step.args)
        elif isinstance(step, ast.BinOp):
            for day, other in ((step.left, step.right),
                               (step.right, step.left)):
                if isinstance(day, ast.Name) and base(day) and (
                        quoted(other) or _numbers_in(other)
                        or isinstance(other, ast.Name) and base(other)
                        and _sort_of(used[other.id])[0] == "numbers") \
                        and _sort_of(used[day.id])[0] == "dates":
                    raise formulas.FormulaError(formulas.no_dates_sum(
                        typed(step), typed(day)))
            held = [found for found in map(column, (step.left, step.right))
                    if found and look(found[0].dropna().iloc[:1000]).kind
                    in _HOLDS]
            if not isinstance(step.op, ast.Add):
                for cells, name in held:
                    amounts(cells, name, "worked out")
            elif held and ctx is not None:
                _say_joined(held, ctx)
    return ast.unparse(tree) if made else text, made


_HOLDS = ("plain", "marked", "mixed")       # kinds of text with numbers in it
_TOTALLED = ("sum", "mean", "median", "std", "var", "cumsum")
_PICKED = ("max", "min", "cummax", "cummin")
_WORKED_OUT = (*_TOTALLED, *_PICKED, "rank", "idxmax", "idxmin")
_SIGNS = {"Lt": "<", "LtE": "<=", "Gt": ">", "GtE": ">=", "NotEq": "!=",
          "In": "in", "NotIn": "not in"}
_TURNED = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}
_METHODS = {**{word: sign for sign, word in _ORDER.items()}, "eq": "==",
            "isin": "in", "ne": "!="}
#: What `inclusive` makes of the two ends of a between.
_ENDS = {"neither": (">", "<"), "left": (">=", "<"), "right": (">", "<=")}


def _say_joined(held, ctx) -> None:
    """What + does with one or two columns of numbers held as text. A warning
    where both look like amounts; codes (01 and 1234) are joined to make a
    key, and are no numbers to add."""
    from .amounts import Marks, look

    marked, codes, first = False, [], []
    for cells, _name in held:
        cells = cells.dropna().iloc[:1000]
        first.append(shown(cells.iloc[0]))
        texts = [text for text in cells.map(shown).str.strip().unique()
                 if _NUMBER.fullmatch(text)]
        marked = marked or look(cells).marks != Marks() \
            or any(re.search(r"[.\-]", text) for text in texts)
        codes.append(len({*map(len, texts)}) < 2
                     or any(map(_CODE.match, texts)))
    names, amounts = [repr(name) for _, name in held], marked or not any(codes)
    if len(held) == 1:
        ctx.log(f"{names[0]} holds text, so + joins it and adds nothing up."
                + " Convert Types turns it into numbers." * amounts)
    elif amounts:                       # 10 and 5 make 105
        ctx.lost(f"{' and '.join(names)} hold text, so + joins them and adds "
                 f"nothing up. Convert Types turns them into numbers.")
    else:
        ctx.log(f"{' and '.join(names)} hold text, so + joins them: "
                f"{first[0]!r} and {first[1]!r} make {first[0] + first[1]!r}.")


def _when(cells, column, ctx=None):
    """(what they are, when) of a column of dates, or of times of day and
    lengths of time, held as text or not: a number for each row, nan where
    there is none. None for any other column. `ctx` is told of days without
    a year, which have no place in time."""
    import numpy as np
    import pandas as pd

    from . import dates
    from .amounts import BLANK_WORDS

    sort, held = _sort_of(cells)
    if sort == "lengths":
        return "times", held.dt.total_seconds()
    if sort not in ("dates", "text"):
        return None
    if sort == "text":
        filled = held[~blank(held)]
        first = filled.iloc[:1000]
        if any((_measure(shown(kind)) or "?")[0] == "time"
               for kind in distinct(first)[1]):
            codes, kinds = distinct(held)
            texts = [shown(kind) for kind in kinds]
            sizes = _sizes(map(_measure, texts), "time")
            others = [text for text, size in zip(texts, sizes) if np.isnan(
                size) and text.strip().lower() not in ("", *BLANK_WORDS)]
            if np.isfinite(sizes).sum() >= len(others):
                return "times", pd.Series(np.append(sizes, np.nan)[codes],
                                          held.index)
        times = dates.as_time(held, column)
        if times is None and ctx is not None:
            dates.as_time(first, column, ctx)
        if times is None and len(first) and all(
                isinstance(text, str) and dates._SORTS.match(text.strip())
                for text in first):
            # 2026-04-03 is in order as it stands. But is 20269999 a date?
            for part in (first, held):
                try:
                    times = dates.to_dates(part, column)
                except ValueError:
                    return None
                if times.notna().sum() < min(len(part), len(filled)):
                    return None
        if times is None:
            return None
        held = times
    when = pd.DatetimeIndex(held).as_unit("us").asi8
    return "dates" if held.dt.tz is None else "moments", pd.Series(
        when, held.index, dtype=float).where(held.notna())


def _check_worked_out(cells, column, how, work, ctx=None) -> None:
    """Stops at `cost.max()` where the alphabet has another largest than the
    numbers, the dates or the times in the text, and at `cost.sum()` of text.
    `work` does it, to any column."""
    import numpy as np
    import pandas as pd

    from .amounts import (BLANK_WORDS, ByAlphabet, _out_of_order, _refused,
                          amounts, look)
    from .dates import NotDates, as_time

    if how in _TOTALLED:
        amounts(cells, column, how)
        return
    if _sort_of(cells)[0] != "text" or getattr(cells.dtype, "ordered", False):
        return
    if found := _when(cells, column, ctx):
        kind, size = found
    else:
        kind, seen = "numbers", look(cells)
        if seen.kind not in _HOLDS:
            return
        size = ByAlphabet(cells, seen).size
    known = size.notna().to_numpy()
    # Where each text comes by the alphabet, and what is made of that.
    codes, each = pd.factorize(cells.astype(object), sort=True)
    place = pd.Series(codes, cells.index, dtype=float).where(codes >= 0)
    want = work(size)
    if how in _PICKED:
        sizes = np.full(len(each) + 1, np.nan)
        sizes[codes[known]] = size[known]
        got = work(place)
        got = pd.Series(sizes[got.fillna(-1).to_numpy(dtype=int)], got.index)
    else:                       # TBC comes last, but an empty text comes first
        gone = cells.astype("string").str.strip().str.lower().isin(
            ["", *BLANK_WORDS]).to_numpy(dtype=bool)
        got = work(place.where(known | gone))
        if kind == "numbers" and seen.codes and _out_of_order(
                cells.astype(object), column, seen) is None:
            want = work(place.where(known))     # 1002A comes after 1002
    if (got == want).to_numpy()[want.notna().to_numpy()].all():
        return                                      # as with 2024 and 2025
    if kind == "numbers":
        raise _refused(column, seen, how,
                       _out_of_order(cells, column, seen) or "")
    lead = (f"{column!r} holds {'times' if kind == 'times' else 'dates'} as "
            f"text, so {'' if isinstance(column, _Made) else f'{column}.'}"
            f"{how}() would go by the alphabet. ")
    if kind != "times":
        raise _no_dates(column, lead, [*map(shown, distinct(cells)[1])])
    raise NotDates(lead + (
        "Write them as numbers of one unit, such as 2.5 for 2:30"
        if as_time(cells, column) is None else
        "Card and Group By find the right one" if how in ("max", "min") else
        "Sort and Window Function go by the time"), column)


def _numbers_in(part) -> list:
    """The numbers a piece of a formula is: 5, -5 or [1, 2]."""
    import ast

    try:
        value = ast.literal_eval(part)
    except (ValueError, TypeError, SyntaxError):
        return []
    each = value if isinstance(value, (list, tuple)) else [value]
    return list(each) if all(type(one) in (int, float) for one in each) else []


def _check_number(cells, column, op, numbers) -> None:
    """Stops where a column held as text is compared with a number: pandas
    finds no 100 among '100', '95', and says 'dtype=str' to `cost > 90`."""
    from .amounts import amounts, is_number, look, read

    if is_number(cells) or cells.dtype.kind in "bmMO" and not any(
            isinstance(cell, str) for cell in cells):
        return
    k = look(cells)
    if k.kind in _HOLDS:
        if op in _ORDER or (cells.isin(numbers) != read(
                cells, k.marks).isin(numbers)).any():
            amounts(cells, column, "worked out")
    elif op in _ORDER and not blank(cells).all():
        what = "What the formula makes of " * isinstance(column, _Made)
        raise ValueError(f"{what}{column!r} holds text, so it can't be "
                         f"compared with {numbers[0]}")


def _check_truth(cells, column, op, value, fresh, ctx) -> None:
    """Stops where a column of text is compared with TRUE or FALSE: to pandas
    no text is equal to one. An old formula goes on, and says so."""
    from .formulas import FormulaError, typed

    kinds = [kind for kind in distinct(cells)[1] if str(kind).strip()]
    if not kinds or not all(isinstance(kind, str) for kind in kinds):
        return
    name, word = typed(column), str(value).upper()
    like = [kind for kind in kinds if kind.strip().upper() == word]
    why = (f"{name} holds text, so none of it is equal to {word}. Write "
           f"{name} {'<>' if op == '!=' else '='} "
           + (f'"{like[0]}"' if like else '"Yes", or another text it holds'))
    if fresh:
        raise FormulaError(why)
    _say(ctx, (column, "truth"), why, "lost")


def _against_column(one, two, op, ctx):
    """The rows where one column passes against another, each as (its cells,
    its heading): by time where both hold dates or times. None where pandas
    can be asked. It has text by the alphabet, so this stops where the numbers
    in it give another answer (£9 > £20), and where a number stands beside the
    same one held as text."""
    from .dates import DateOrderError

    cells, names = zip(one, two)
    sorts = [_sort_of(each)[0] for each in cells]
    if op in _ORDER and cells[0].dtype == cells[1].dtype \
            and len(_own_order(cells[0].dtype)):
        return None                 # Jan, Feb, Mar, as the user put them
    cells = [each.astype(object) if len(_own_order(each.dtype)) else each
             for each in cells]     # beside anything else they are words
    if "text" not in sorts or op not in ("in", "not in") \
            and not cells[0].index.equals(cells[1].index) \
            or sorts == ["text"] * 2 and _in_step(cells):
        return None
    note = ctx if op in _ORDER else None
    try:
        left = _when(cells[0], names[0], note)
        right = left and _when(cells[1], names[1], note)
    except DateOrderError:          # 03/04/2026 is still that very text
        if op in _ORDER or sorts != ["text"] * 2:
            raise
        return None
    if right:
        return _by_time(cells, names, op, left, right, note)
    return _by_number(cells, names, op, ctx)


def _own_order(dtype):
    """The words of an ordered category, which pandas compares by the order
    that the user gave them. None of any other column."""
    return dtype.categories if getattr(dtype, "ordered", False) else ()


def _in_step(cells) -> bool:
    """Whether both columns are written as 2026-04-03, or 2026-04-03 10:30,
    from top to bottom: the alphabet has those right, and at once."""
    import pandas as pd

    texts = pd.concat([each.dropna().astype("str") for each in cells])
    return texts.str.len().nunique() == 1 and any(texts.str.fullmatch(
        rf"\d{{4}}-\d\d-\d\d(?:{mark}[\d:.]+)?").all() for mark in " T")


def _passes(op, left, right):
    """Which rows pass, as pandas has it, by one half of an op: == for !=."""
    import operator

    if op in ("in", "not in"):
        return left.isin(right.dropna()).to_numpy(dtype=bool)
    return getattr(operator, _ORDER.get(op, "eq"))(left, right).to_numpy(
        dtype=bool)


def _by_letters(op, cells):
    """`_passes` for two columns of text, and the rows that have both."""
    import numpy as np

    left, right = (each.astype(object) for each in cells)
    if op in ("in", "not in"):
        return _passes(op, left, right), left.notna().to_numpy()
    there = (left.notna() & right.notna()).to_numpy()
    hits = np.zeros(len(there), dtype=bool)
    hits[there] = _passes(op, left[there].map(str), right[there].map(str))
    return hits, there


def _by_time(cells, names, op, left, right, ctx):
    import numpy as np
    import pandas as pd

    (kind, left), (other, right) = left, right
    if {kind, other} == {"dates", "moments"}:
        raise ValueError(f"Only one of {names[0]!r} and {names[1]!r} has times "
                         f"with a time zone, so they can't be compared")
    if kind != other:
        return None
    hits = _passes(op, left, right)
    text = [_sort_of(each)[0] == "text" for each in cells]
    if op not in _ORDER and any(text):
        covered = [_days_covered(each) for each in cells]
        if any(days.any() for days in covered):     # Q1 2026 and Jan 2026
            if op in ("in", "not in"):              # begin on one day
                return None
            hits = hits & (covered[0] == covered[1])
    if all(text):
        same, there = _by_letters(op, cells)
        if op not in _ORDER:
            hits = hits | same                      # TBC in both
        if (hits == same).all():
            return None
    for each, name, size in zip(cells, names, (left, right)) if ctx else ():
        codes, kinds = distinct(each)
        unread = np.ones(len(kinds), dtype=bool)
        unread[codes[size.notna()]] = False
        _say_unread(ctx, name, codes, [*map(shown, kinds)], unread,
                    "times" if kind == "times" else "dates")
    return pd.Series(~hits if op in ("!=", "not in") else hits,
                     index=cells[0].index)


def _days_covered(cells):
    """The days in the month, quarter or year that a cell of text is, else 0."""
    import numpy as np

    from .dates import periods

    if _sort_of(cells)[0] != "text":
        return np.zeros(len(cells), dtype=int)
    texts = [text for text in cells.astype(object).dropna().unique()
             if isinstance(text, str)]
    spans = {text: _period(text) for text in periods(texts)}
    return cells.astype(object).map({
        text: (end - start).days for text, (start, end) in spans.items()
    }).fillna(0).to_numpy(dtype=int)


def _by_number(cells, names, op, ctx) -> None:
    import numpy as np

    from .amounts import _refused, is_number, look, read

    looks = [None if is_number(each) else look(each.dropna().iloc[:1000])
             for each in cells]
    if not any(looks) or any(k and k.kind not in _HOLDS for k in looks):
        return
    if op in _ORDER:
        looks = [k and look(each) for each, k in zip(cells, looks)]
        if None not in looks:
            same, there = _by_letters(op, cells)
            sizes = [read(each, k.marks) for each, k in zip(cells, looks)]
            for size in sizes:
                there = there & size.notna().to_numpy()
            if (_passes(op, *sizes) == same)[there].all():
                return
        name, seen = min(((name, k) for name, k in zip(names, looks) if k),
                         key=lambda one: isinstance(one[0], _Made))
        raise _refused(name, seen, "max")
    if None in looks:
        at = 1 - looks.index(None)
        seen = look(cells[at])
        # Real numbers beside a TBC are equal as they stand.
        same = _passes(op, *(each.astype(object) for each in cells))
        for marks in filter(None, (seen.marks, seen.other)):
            if (_passes(op, *(read(each, marks) for each in cells))
                    & ~same).any():
                raise _refused(names[at], seen, "max")
    elif op in ("==", "!="):        # text beside text may be codes: only said
        same, there = _by_letters(op, cells)
        odd = np.flatnonzero(there & ~same)[:5000]
        alike = np.flatnonzero(_passes(op, *(
            read(each.iloc[odd], k.marks) for each, k in zip(cells, looks))))
        if len(alike):
            one, two = (shown(each.iloc[odd[alike[0]]]) for each in cells)
            code = _CODE.match(one) or _CODE.match(two)
            _say(ctx, (names, "text"), (
                f"{names[0]!r} and {names[1]!r} are compared as text, so "
                f"{one!r} isn't equal to {two!r}."
                + " Convert Types turns them into numbers." * (not code)))


def _against_quoted(cells, column, op, texts, ctx):
    """The rows that pass against a quoted value where the column holds dates,
    as a condition reads them, or lengths of time that are equal to it. None
    where pandas can be asked."""
    import pandas as pd

    if op not in _ORDER:
        hits = _found(cells, column, texts, ctx)
        return ~hits if hits is not None and op in ("!=", "not in") else hits
    if _sort_of(cells)[0] != "dates":
        _check_quoted(cells, column, texts[0], op, ctx)
        return None
    if texts[0].strip() in ("", *_MISSING):
        return None                 # no date is before or after none
    hits = mask(cells, op, texts[0], column=column)
    if isinstance(cells.dtype, pd.ArrowDtype):      # its blanks stay blank
        hits = hits.astype("bool[pyarrow]").mask(cells.isna())
    return hits


def _is_picked(column) -> bool:
    """Whether this is one text out of a column, as in paid.iloc[0]."""
    return bool(getattr(column, "source", None))


def _one_text(cells, op, texts):
    """The rows that pass where one text fills them all, by the letters.
    pandas finds no text equal to another unless one of them is a column."""
    import operator

    if op in _ORDER:
        return getattr(operator, _ORDER[op])(cells.astype(object), texts[0])
    return cells.isin(texts) ^ (op in ("!=", "not in"))


def _two_constants(text, op, others, first, index, ctx):
    """The rows that pass, all or none, where a text in quotes is compared
    with constants: 'All' == '${region}'. As a column that holds it would be,
    but there is none to convert, so what stops says how to write it."""
    import pandas as pd

    from .formulas import FormulaError

    cells, words = pd.Series(text, index, dtype=object), repr(text)
    if not isinstance(others[0], str):
        why = (f"{words} is text, as it stands in quotes, and is compared "
               f"with the number {others[0]}. Leave out the quotes")
        if op in _ORDER or first and typed_number(text) is not None:
            raise FormulaError(why)
        if typed_number(text) is not None:
            _say(ctx, (words, "quoted"), why)
        return _one_text(cells, op, others)
    if any(map(_moving, (text, *others))) and all(map(_span, others)) \
            and (day := _span(text)):
        # Beside 'today' the other one is a date as well. A day lies in 'this
        # year' whichever is written first, so the longer one is what is asked.
        other = _span(others[0])
        if len(others) == 1 and (day[1] or day[0]) - day[0] \
                > (other[1] or other[0]) - other[0]:
            others, day, op = [text], other, _TURNED.get(op, op)
        cells = pd.Series(day[0], index)
        if day[2]:
            clock.note(day[2])
    try:
        hits = _against_quoted(cells, text, op, others, ctx)
    except ValueError:
        raise FormulaError(
            f"{words} and {others[0]!r} are both text, as they stand in "
            f"quotes, and the alphabet has these dates in another order. "
            f"Write both as in '2026-04-03'") from None
    return _one_text(cells, op, others) if hits is None else hits


def _found(cells, column, texts, ctx):
    """The rows of these quoted dates in a column of dates, or lengths of
    time in one of those. None where pandas can be asked."""
    sort = _sort_of(cells)[0]
    if sort in ("dates", "lengths"):
        texts = [text for text in texts if text.strip() and (
            _span(text) if sort == "dates"
            else (_measure(text) or "?")[0] == "time")]
        return mask(cells, "in", texts, column=column) if texts else None
    if sort == "numbers" and any(typed_number(text) is not None
                                 for text in texts):
        _say(ctx, (column, "quoted"), (
            f"{column!r} holds numbers, and in quotes {texts[0]!r} is text, "
            f"so none of them is equal to it. Leave out the quotes."))
    if sort == "text":
        for text in filter(_moving, texts):
            _check_quoted(cells, column, text, "=", ctx)
    return None


def _check_quoted(cells, column, text, op, ctx) -> None:
    """Stops where a column of text is compared with a quoted date as a word,
    and the alphabet has the column's dates in the wrong order, or a part of
    that day or month on its wrong side. Says so where that goes for numbers.
    An ordered category has an order of its own."""
    moving, own = _moving(text), _own_order(cells.dtype)
    if _sort_of(cells)[0] != "text" or not moving and text in own:
        return
    texts = [shown(kind) for kind in distinct(cells)[1]]
    wrong = None if moving else _misplaced(texts, op, text, column)
    if moving or wrong and wrong[2] == "dates" and _period(text) \
            or _parted(texts, op, text, column):
        held = _as_dates(texts, _numbers(texts, cells)[0], column)
        if held is not None:
            raise _no_dates(
                column, f"{column!r} holds text, so {text!r} is compared as a "
                        f"word. ", texts, held[0])
    elif wrong and not len(own):
        _say(ctx, (column, "letters"),
             by_alphabet(texts, op, text, column, True))


def _parted(texts, op, text, column) -> bool:
    """Whether the alphabet has some of these dates on the other side of a
    typed day, month, quarter or year than the conditions have: all of it
    counts, and 2026-01-31 10:30 comes after 2026-01-31 as a word. By a few
    thousand of them, from first to last, and what begins with that text."""
    import pandas as pd

    from .dates import DateOrderError

    known = typed_number(text) is not None
    span = _period(text) if not known or _DATE_DIGITS.fullmatch(text) else None
    if span is None or getattr(column, "source", None):
        return False                # pandas has stamp.max() by the moment
    texts = [*dict.fromkeys(
        texts[::len(texts) // 5000 + 1]
        + [one for one in texts if one.startswith(text)][:5000])]
    plain, _seen = _numbers(texts, pd.Series(texts, dtype=object))
    try:
        dates = _as_dates(texts, plain, column, known)
    except DateOrderError:
        raise
    except ValueError:              # some with a time zone and some without
        return False
    if dates is None:
        return False
    hits = _in_spans(dates[0], op, [(*span, None)]).to_numpy()
    return bool((hits != _by_letter(texts, op, text, True))[
        dates[0].notna().to_numpy()].any())


def _no_dates(column, lead, texts, held=None):
    """The stop where dates held as text would go by the alphabet, and the
    step that puts it right. None is offered that loses one of `held`, which
    the conditions read."""
    import pandas as pd

    from .dates import NotDates, to_dates
    from .headings import join
    from .losses import examples

    cells = pd.Series(texts, dtype=object)
    lost = to_dates(cells, column).isna()
    if held is not None and (lost & held.notna()).any():
        return NotDates(f"{lead}The conditions of Filter Rows and Conditional "
                        f"Column read it as dates", column)
    params, gone = {"columns": join([column]), "to": "datetime"}, ""
    if (lost & _filled(texts)).any():
        params["on_error"] = "set missing"
        gone = (f', with On bad values "set missing", which leaves '
                f"{mark(examples(cells[lost & _filled(texts)]))} blank")
    return NotDates(
        f"{lead}Turn it into dates with Convert Types first{gone}", column,
        {"port": None, "type_id": "flograph.transform.convert_types",
         "params": params, "label": "Put Convert Types in front"})
