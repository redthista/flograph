"""Numbers held as text: what a column holds, and how to read it.

pandas joins text it is asked to add up ("320" and "280" make "320280") and
puts "95" above "320". So a step that adds up, averages, ranks or takes the
largest asks here first. A column of numbers goes through as it is. Text stops
the step with `NotNumbers`, which says what the column holds and carries the
Convert Types settings that put it right. Convert Types reads with the same
rules, so what is offered is what comes out.

A comma is a thousands mark only where groups of three digits follow it:
1,250 is 1250 and 9,50 is 9.5, never 950.

Qt-free, and pandas is imported inside the functions.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any, Callable, Iterable, Optional

from .headings import join
from .losses import ShowsCells, mark, unmarked, unread

#: How people write that there is nothing there.
BLANK_WORDS = frozenset({"n/a", "na", "#n/a", "nan", "null", "none", "nil",
                         "-", "--", "\u2013", "\u2014"})
#: These take text as it is.
COUNTING = frozenset({"count", "distinct count", "distinct", "nunique",
                      "rows", "size", "first", "last", "mode", "lag", "lead"})
#: These work on words too, by alphabet.
ORDERING = frozenset({"min", "max", "rank", "sort"})

_DOING = {"sum": "added up", "running": "added up", "share": "added up",
          "mean": "averaged", "average": "averaged", "avg": "averaged",
          "median": "averaged", "std": "averaged", "var": "averaged",
          "variance": "averaged", "range": "subtracted", "min": "compared",
          "max": "compared", "rank": "ranked", "sort": "put in order",
          "bins": "put in bins", "chart": "drawn"}
#: What pandas works out on Decimals, and numbers in an object column.
_ON_OBJECTS = frozenset({"sum", "mean", "average", "avg", "median", *ORDERING})
#: and on Arrow's decimals. It refuses the rest, or rounds a mean to the
#: column's own decimals: 1 and 2 make 2.
_ON_ARROW = frozenset({"sum", "min", "max", "sort"})

_SYMBOLS = "$\u20ac\u00a3\u00a5\u20b9"
#: Money in these has a point before the pennies, so a comma in it marks
#: thousands. (Not the euro: 1,459 a litre.)
_POINT_MONEY = f"[{_SYMBOLS.replace(chr(0x20ac), '')}]"
_SPACES = "\u00a0\u202f\u2009"
_MINUS, _TICK = "\u2212", "\u2019"
_MARK = {",": ",", ".": r"\.", " ": f"[ {_SPACES}]", "'": f"['{_TICK}]"}
_POINT = ((".", ","), (".", " "), (".", "'"))
_COMMA = ((",", "."), (",", " "), (",", "'"), (",", ""))
# What an amount can be made of, with a digit in it. 5£5 isn't one.
_CHARS = rf"[0-9.,'{_TICK}%()+\-{_MINUS}eE\s{_SYMBOLS}{_SPACES}]*"
_MAYBE = f"{_CHARS}[0-9]{_CHARS}"
_BETWEEN = rf"[0-9]\s*[{_SYMBOLS}]\s*[0-9]"
_BELOW_ZERO = rf"^[^0-9]*[\-{_MINUS}(]"
_ROUND_IT = "^[^0-9.,]+|[^0-9.,]+$"
_MONEY = f"[{_SYMBOLS}%]"
_MARKED = f"[{_SYMBOLS}%,()]"
_ALIKE = bytes.maketrans(b"12345678", b"99999999")
#: 0012 and 1E5 are codes, and a number would drop their looks.
_CODE = "[^0-9.,]*0[0-9]+[^0-9.,%]*|[0-9]+[eE][0-9]+"
#: 1002A and 10-20 are codes among numbers. 12 kg isn't one, nor is <5, 300-
#: or 1.2m, which are amounts.
_LETTERED = (rf"(?:[0-9A-Za-z][^\s{_SPACES}{_SYMBOLS}%,]*)?[0-9A-Za-z]")
_SCALED = r"[0-9]+(?:\.[0-9]+)?(?:[kKmM]|[bB][nN])"


@dataclass(frozen=True)
class Marks:
    """How the numbers in a column are written."""
    decimal: str = "."
    thousands: str = ""         # "", ",", ".", " " or "'"
    symbols: Any = ""           # each one is taken off, wherever it stands
    percent: bool = False       # 12% occurs, and is 0.12
    accounting: bool = False    # (45) occurs, and is -45


@dataclass(frozen=True)
class Look:
    """What a column holds."""
    kind: str                   # numbers|plain|marked|mixed|words|empty
    filled: int = 0             # cells with something in them
    read: int = 0               # of those, the ones that read as a number
    #: a cell to show. Of real numbers with words among them, a word.
    example: str = ""
    marks: Optional[Marks] = None    # how the readable ones are written
    other: Optional[Marks] = None    # a second way to read the same cells
    #: ((text, how often), ...), up to three that don't read. First those
    #: that may be amounts (£1.2m, then 12 kg), then the commonest.
    left: tuple = ()
    to: str = "float"           # the Target type that keeps its numbers
    harmed: str = ""            # a cell that would change even so: 0012 to 12
    codes: bool = False         # what doesn't read are codes, such as 1002A


class NotNumbers(ShowsCells):
    """Numbers were needed and the column holds text. `fix` is the step that
    puts it right, or None where only a person can tell. Where the text can be
    read two ways, `fix["or"]` is the same for the other one, and the message
    speaks of the two buttons. `by_hand` is what it says without them: take
    the fix off (`fix = None`) to put the message in a log. `marked` has the
    words without buttons, for who has none to show."""
    plain = True        # its message is for the user as it stands

    def __init__(self, words: str, column: Any = "",
                 look: Optional[Look] = None, fix: Optional[dict] = None,
                 by_hand: str = ""):
        super().__init__(words)
        self.marked = by_hand or words
        self.column, self.look, self.fix = column, look, fix
        self.by_hand = unmarked(by_hand)
        #: see `engine.errors.NodeError.about`
        self.about = {"kind": "numbers", "name": str(column)}
        #: a `ByAlphabet`, for who can show some of the answers and not others
        self.compared: Any = None

    def __str__(self) -> str:
        return (not self.fix and self.by_hand) or super().__str__()


# --------------------------------------------------------------- one cell

@lru_cache(maxsize=None)
def _pattern(decimal: str, thousands: str, percent: bool = True,
             accounting: bool = True) -> str:
    """A whole cell with its symbols taken off. Only what RE2 knows as well:
    pandas may hand the pattern to Arrow."""
    d, gap = re.escape(decimal), rf"[\s{_SPACES}]*"
    exp = "(?:[eE][+-]?[0-9]+)?"
    ways = [f"[0-9]+(?:{d}[0-9]*)?{exp}", f"{d}[0-9]+{exp}"]
    if thousands:
        ways.append(f"[1-9][0-9]{{0,2}}(?:{_MARK[thousands]}[0-9]{{3}})+"
                    f"(?:{d}[0-9]*)?")
        if thousands == ",":    # 12,34,567, as India writes it
            ways.append(f"[1-9][0-9]?(?:,[0-9]{{2}})+,[0-9]{{3}}"
                        f"(?:{d}[0-9]*)?")
    elif decimal == ",":        # 3.5 among 9,50. But 1.234 could be 1234.
        ways.append(r"[0-9]+\.(?:[0-9]{1,2}|[0-9]{4,})")
    body = f"(?:{'|'.join(ways)}){gap}" + (f"%?{gap}" if percent else "")
    signed = rf"[+\-{_MINUS}]?{gap}{body}"
    return (rf"{gap}(?:{signed}|\({gap}{body}\){gap})" if accounting
            else f"{gap}(?:{signed})")


def _fits(text: str, ways: Iterable[tuple]) -> Optional[tuple]:
    """The first of `ways` to read a cell without its symbols, or None."""
    return next((way for way in ways if re.fullmatch(_pattern(*way), text)),
                None)


def _bare(text: str) -> str:
    return text.translate({ord(symbol): None for symbol in _SYMBOLS})


class CommaText(str):
    """A cell of a column with decimal commas (see `decimal_commas`), for
    code that is handed one cell at a time."""


def cell(text: Any, comma: bool = False) -> Optional[float]:
    """One cell as a number, or None if it isn't one. £1,234.50 is 1234.5,
    (45) is -45 and 12% is 0.12. In a column with decimal commas 1.250 is
    1250: say so with `comma`, or hand in a `CommaText`."""
    if text is None or isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return float(text) if text == text else None
    comma = comma or isinstance(text, CommaText)
    text = str(text).strip()
    if not re.search("[0-9]", text) or re.search(_BETWEEN, text):
        return None
    text = _bare(text)
    way = _fits(text, _COMMA + _POINT if comma else _POINT + _COMMA)
    if way is None:
        return None
    digits = re.sub(_ROUND_IT, "", text)
    if way[1]:
        digits = re.sub(_MARK[way[1]], "", digits)
    number = float(digits.replace(",", "."))
    if number == float("inf"):          # 1e999
        return None
    if re.search(_BELOW_ZERO, text):
        number = -number
    return number / 100 if "%" in text else number


def decimal_commas(cells: Iterable[Any]) -> bool:
    """Whether the cells of a column are written with a decimal comma: one
    can only be read so (280,00), and none only the other way (1,234.50)."""
    found = False
    for value in cells:
        if isinstance(value, str) and "," in value:
            text = _bare(value)
            if _fits(text, _COMMA) is None:
                if _fits(text, _POINT):
                    return False
            elif _fits(text, _POINT) is None:
                found = True
    return found


# ---------------------------------------------------------- a whole column

def _texts(series):
    """`(the cells as objects, which are text)`, or None for a column with no
    text in it: numbers, dates, durations."""
    import datetime
    import numbers

    import numpy as np
    import pandas as pd
    from pandas.api.types import is_string_dtype

    if isinstance(series.dtype, pd.CategoricalDtype):
        series = series.astype(object)
    if not is_string_dtype(series.dtype):       # true of an object column too
        return None
    cells, text = series.to_numpy(dtype=object), series.notna().to_numpy()
    if series.dtype == object and text.any():
        kinds = set(map(type, cells[text]))
        real = tuple(kind for kind in kinds if issubclass(
            kind, (numbers.Number, np.number, np.bool_)))
        if len(real) == len(kinds) or all(issubclass(
                kind, (datetime.date, datetime.time, datetime.timedelta,
                       np.datetime64, np.timedelta64, pd.Period))
                for kind in kinds):
            return None
        if real:
            text = text & np.fromiter(
                (not isinstance(value, real) for value in cells), bool,
                len(cells))
    return cells, text


def _strings(cells):
    import pandas as pd
    return pd.Series(cells, dtype=object).astype("string").str.strip()


def _digits(cells):
    """Plain digits as numbers, NaN for anything else."""
    import numpy as np
    import pandas as pd
    return np.asarray(pd.to_numeric(cells, errors="coerce"), dtype=float)


def _plain(texts):
    """`_digits` of texts, less the ones with a mark: pandas can't read those,
    and takes its time to find out."""
    import numpy as np
    out = np.full(len(texts), np.nan)
    may = ~texts.str.contains(_MARKED).to_numpy(dtype=bool)
    out[may] = _digits(texts[may].to_numpy(dtype=object))
    return out


def _holds_dates(series) -> bool:
    """Whether a column without text holds dates or times of day."""
    import datetime

    import pandas as pd
    if series.dtype != object:
        return pd.api.types.is_datetime64_any_dtype(series.dtype) \
            or isinstance(series.dtype, pd.PeriodDtype)
    return isinstance(next(iter(series.dropna()), None),
                      (datetime.date, datetime.time, pd.Period))


def is_number(series) -> bool:
    """Whether a column holds numbers: Decimals, and true and false, too, and
    an object column with nothing but numbers in it."""
    import datetime

    from pandas.api.types import is_bool_dtype, is_numeric_dtype

    if series.dtype != object:
        return is_numeric_dtype(series.dtype) or is_bool_dtype(series.dtype)
    parts = _texts(series)
    if parts is None:
        return not _holds_dates(series) and not isinstance(
            next(iter(series.dropna())), datetime.timedelta)
    cells, text = parts
    return bool((~text & series.notna().to_numpy()).any()) \
        and not any(str(value).strip() for value in cells[text])


def is_truth(series) -> bool:
    """Whether a column holds true and false and nothing else."""
    from pandas.api.types import infer_dtype, is_bool_dtype

    return is_bool_dtype(series.dtype) or (
        series.dtype == object
        and infer_dtype(series, skipna=True) == "boolean")


def look(series) -> Look:
    """What a column holds. "numbers" is also said of dates and durations:
    there is no text in them to read."""
    import numpy as np
    import pandas as pd

    held, parts = int(series.notna().sum()), _texts(series)
    if parts is None:
        return Look("numbers", held, held)
    cells, text = parts
    texts = _strings(cells[text])
    real = held - len(texts)            # numbers among the text
    texts = texts[(texts != "").to_numpy()]
    filled = real + len(texts)
    if not len(texts):
        return Look("numbers", real, real) if real else Look("empty")

    # Each different text once, as they come.
    codes, each = pd.factorize(texts)
    each, times = pd.Series(each, dtype="string"), np.bincount(codes)
    plain = np.isfinite(_plain(each))
    good, marks, other = plain.copy(), Marks(), None
    if not plain.all():
        maybe = plain | (each.str.fullmatch(_MAYBE) & ~each.str.contains(
            _BETWEEN)).to_numpy(dtype=bool)
        if (maybe & ~plain).any():
            marks, other, good[maybe] = _best_way(each[maybe])

    def first(which) -> str:
        return str(each[int(which.argmax())]) if which.any() else ""

    read_ = real + int(times[good].sum())
    to, harmed = _kept(each[good], marks,
                       cells[~text & series.notna().to_numpy()])
    shown = good & ~plain
    if other or marks.percent:
        shown &= each.str.contains("," if other else "%", regex=False
                                   ).to_numpy(dtype=bool)
    example = first(shown) or first(good)
    if read_ == filled:
        return Look("plain" if marks == Marks() else "marked", filled, read_,
                    example, marks, other, (), to, harmed)
    gaps = each.str.lower().isin(BLANK_WORDS).to_numpy(dtype=bool)
    odd = np.flatnonzero(~good)
    digit = each[odd].str.contains("[0-9]").to_numpy(dtype=bool)
    money = each[odd].str.contains(_MONEY).to_numpy(dtype=bool)
    odd = odd[np.lexsort((-times[odd], ~(digit & money), ~digit))]
    left = tuple((str(each[i]), int(times[i])) for i in odd[:3])
    # Counted by different texts: TBC a hundred times is one word.
    amounts_ = read_ and (real + int(good.sum())
                          >= int((~good & ~gaps).sum()))
    words = each[~good & ~gaps]
    codes = bool(
        amounts_ and len(words) and marks == Marks()
        and (words.str.fullmatch(_LETTERED) & words.str.contains("[0-9]")
             ).all() and not words.str.fullmatch(_SCALED).all())
    return Look("mixed" if amounts_ else "words", filled, read_,
                example or left[0][0] if amounts_
                else first(~good & ~gaps) or first(~good),
                marks if read_ else None, other, left, to, harmed, codes)


def _kept(texts, marks: Marks, real) -> tuple:
    """`(to, harmed)` of a Look, from the texts that read as numbers and the
    `real` numbers among them. Written with a decimal, or as 5%, they are for
    float, though the last ones may be whole: pennies may follow."""
    from decimal import Decimal

    import numpy as np

    number = _digits(real)
    real, number = real[np.isfinite(number)], number[np.isfinite(number)]
    part = re.escape(marks.decimal) if marks.decimal == "." \
        or marks.thousands == "." else "[.,]"
    power = texts.str.contains("[eE]").to_numpy(dtype=bool)
    whole = not (marks.percent or power.any() or (number % 1 != 0).any()
                 or texts.str.contains(part).any())
    code = texts.str.fullmatch(_CODE).to_numpy(dtype=bool)
    if code.any():
        return "int" if whole else "float", str(texts.iloc[code.argmax()])
    long = texts[(texts.str.len() > 15).to_numpy(dtype=bool) & ~power]
    each = [(text, Decimal(digits)) for text, digits
            in zip(long, _cleaned(long, marks)[0]) if digits] if len(long) \
        else []
    each += [(str(n), Decimal(str(n)))
             for n in real[np.abs(number) >= 2 ** 53]]
    if whole and all(abs(n) < 2 ** 63 for _, n in each):
        return "int", ""
    return "float", next((text for text, n in each
                          if int(n) != int(float(n))), "")


def _best_way(texts):
    """The marks that read the most of these texts, a second way that reads
    the same ones or None, and which they are."""
    import numpy as np
    import pandas as pd

    # 1,250 and 3,480 are written alike, so only one of them is looked at.
    alike = "\0".join(texts.to_numpy(dtype=object)).encode().translate(
        _ALIKE).decode().split("\0")
    codes, texts = pd.factorize(pd.Series(alike, dtype="string"))
    texts, times = pd.Series(texts), np.bincount(codes)

    def has(mark: str, among=texts) -> bool:
        return bool(among.str.contains(mark).any())

    bare = texts
    for symbol in _SYMBOLS:
        bare = bare.str.replace(symbol, "", regex=False)
    comma, hits = has(","), []
    for way in _POINT + _COMMA:
        # A point is a decimal point unless something in the column says no.
        if (way[1] in " '" and way[1] and not has(_MARK[way[1]])) or (
                way[0] == "," and not comma and way[1] != "."):
            continue
        hits.append((way, bare.str.fullmatch(_pattern(*way))
                     .to_numpy(dtype=bool)))
    way, hit = max(hits, key=lambda one: int(times[one[1]].sum()))  # the first
    read_ = texts[hit]
    more = ("".join(s for s in _SYMBOLS if has(re.escape(s), read_)),
            has("%", read_), has(r"\(", read_))

    def used(way: tuple) -> Marks:
        decimal, thousands = way
        apart = rf"[0-9]{_MARK[thousands]}[0-9]" if thousands else ""
        if thousands and not has(apart, read_):
            thousands = ""
        if decimal == "," and not thousands == "." and not has(",", read_):
            decimal = "."
        return Marks(decimal, thousands, *more)

    marks, other = used(way), None
    if has(",", read_) and not has(_POINT_MONEY, read_):
        other = next((used(two) for two, same in hits
                      if two[1] and np.array_equal(same, hit)
                      and used(two) != marks), None)
    return marks, other, hit[codes]


def read(series, marks: Marks = Marks(), whole: bool = False):
    """A column as floats, by `marks`. A cell that isn't a number that way is
    missing. With `whole`, as Int64 if every number in it is a whole one."""
    import numpy as np
    import pandas as pd
    from pandas.api.types import is_integer_dtype

    if whole and is_integer_dtype(series.dtype):
        return series.astype("Int64")
    if isinstance(series.dtype, pd.CategoricalDtype):
        series = series.astype(object)
    parts, filled = _texts(series), series.notna().to_numpy()
    if parts is None:
        number = pd.to_numeric(series, errors="coerce")
        cells = (series if series.dtype == object else number).to_numpy(
            dtype=object)
        number = np.where(filled, number.to_numpy(
            dtype=float, na_value=np.nan), np.nan)
    else:
        cells, text = parts
        number = np.full(len(cells), np.nan)
        # Without marks pandas reads them. With marks, each different text is
        # read once.
        now = filled if marks == Marks() else filled & ~text
        number[now] = _digits(cells[now])
        rest = np.flatnonzero(text & np.isnan(number))
        codes, each = pd.factorize(_strings(cells[rest]))
        each = pd.Series(each, dtype="string")
        read_ = _plain(each)
        if marks.decimal == ",":        # 1.234 is not for pandas to read
            read_[each.str.contains(".", regex=False)
                  .to_numpy(dtype=bool)] = np.nan
        at = np.flatnonzero(np.isnan(read_))
        if len(at):
            clean, percent = _cleaned(each.iloc[at], marks)
            read_[at] = _digits(clean) / np.where(percent, 100, 1)
            if whole:
                each = each.to_numpy(dtype=object, copy=True)
                each[at[~percent]] = clean[~percent]
                cells = cells.copy()
                cells[rest] = each[codes]
        number[rest] = read_[codes]
    if whole:
        exact = _exact(number, cells)
        if exact is not None:
            return pd.Series(exact, index=series.index, name=series.name)
    return pd.Series(number, index=series.index, name=series.name)


def _cleaned(texts, marks: Marks):
    """The texts that fit `marks` written as plain digits, None for the
    others; and which of them are per cent."""
    bare = texts
    for symbol in marks.symbols:
        bare = bare.str.replace(symbol, "", regex=False)
    thousands = marks.thousands if marks.thousands != marks.decimal else ""
    fits = bare.str.fullmatch(_pattern(marks.decimal, thousands, marks.percent,
                                       marks.accounting))
    if set(marks.symbols) & set(_SYMBOLS):
        fits &= ~texts.str.contains(_BETWEEN)
    bare = bare.where(fits)
    minus = bare.str.contains(_BELOW_ZERO).fillna(False).to_numpy(dtype=bool)
    percent = bare.str.contains("%", regex=False).fillna(False)
    clean = bare.str.replace(_ROUND_IT, "", regex=True)
    if thousands:
        clean = clean.str.replace(_MARK[thousands], "", regex=True)
    if marks.decimal == ",":
        clean = clean.str.replace(",", ".", regex=False)
    if minus.any():
        clean = clean.where(~minus, "-" + clean)
    return (clean.to_numpy(dtype=object, na_value=None),
            percent.to_numpy(dtype=bool))


def _exact(number, cells):
    """The numbers as Int64, digit for digit from the cells where a float has
    too few; None if one isn't whole, or is too long for it."""
    from decimal import Decimal

    import numpy as np
    import pandas as pd

    blank = np.isnan(number)
    known = number[~blank]
    if not (np.isfinite(known) & (known == np.round(known))).all():
        return None
    long = np.abs(np.where(blank, 0, number)) >= 2 ** 53
    whole = np.where(blank | long, 0, number).astype("int64")
    for i in np.flatnonzero(long):
        value = int(Decimal(str(cells[i]).strip()))
        if abs(value) >= 2 ** 63:
            return None
        whole[i] = value
    return pd.arrays.IntegerArray(whole, blank)


def whole_text(series):
    """A column as text, a whole number without the .0 that a blank beside it
    gave it: 1001, not 1001.0. What is missing stays missing."""
    import numpy as np
    import pandas as pd
    from pandas.api.types import is_float_dtype

    if isinstance(series.dtype, pd.CategoricalDtype):
        series = series.astype(series.cat.categories.dtype
                               if not series.isna().any() else object)
    text = series.astype("string")
    if is_float_dtype(series.dtype):
        at = np.arange(len(series))
    elif series.dtype == object:
        at = np.flatnonzero(np.fromiter(
            (isinstance(value, (float, np.floating)) for value in series),
            bool, len(series)))
    else:
        return text
    number = series.iloc[at].to_numpy(dtype=float, na_value=np.nan)
    whole = np.isfinite(number) & (number == np.round(number)) \
        & (np.abs(number) < 2 ** 53)
    if whole.any():
        text = text.copy()
        text.iloc[at[whole]] = pd.array(
            number[whole].astype("int64")).astype("string")
    return text


# ------------------------------------------------------- what a step asks

def amounts(series, column: Any, how: str, ctx: Any = None,
            plain: bool = False, work: "Optional[Callable]" = None):
    """`series` fit for `how`, or NotNumbers. Numbers come back as the very
    same object, and so does text that `how` can work with.

    The smallest and the largest need no numbers where the alphabet has them
    in the right order (`in_order`), as it has years and codes of one width,
    also with a 1002A among them. The text goes through as it is, less any
    n/a, and dates held as text go through for `dates.as_time`. `work` is what
    the step makes of a column, such as the largest per region: with it, text
    in another order goes through as well where that comes out right all the
    same.

    `plain` is for the steps that always read plain digits: they are read,
    and words among them are left out and said."""
    import pandas as pd

    how = str(how).lower()
    if how in COUNTING or (how in ORDERING and getattr(
            series.dtype, "ordered", False)):
        return series
    if _texts(series) is None:
        return _numbers(series, column, how)
    k = look(series)
    if k.kind in ("numbers", "empty"):
        return read(series)
    how = {"cummax": "max", "cummin": "min"}.get(how, how)  # the largest so far
    if how in ORDERING and not plain:
        from .dates import as_time

        if k.kind == "words" or as_time(series, column) is not None:
            return series
        return _compared(series, column, k, how, work)
    if plain and k.read and k.marks == Marks() and not (
            _may_be_amount(k) and re.search(_MONEY, k.left[0][0])):
        if isinstance(series.dtype, pd.CategoricalDtype):
            series = series.astype(object)
        out = pd.to_numeric(series, errors="coerce")
        if int(out.notna().sum()) != k.read:
            out = read(series)
            out = out.where(out.abs() != float("inf"))
        unread(ctx, column, series, out, "numbers",
               "Put a number there, or leave the cell empty.")
        return out
    raise _refused(column, k, how)


def _compared(series, column: Any, k: Look, how: str, work):
    """Numbers held as text, for `amounts` to compare as the text they are."""
    if series.dtype == "category":
        series = series.astype(object)      # what has no order has the alphabet
    lead = _out_of_order(series, column, k)
    series = filled(series)
    if lead is None and (k.codes or series.count() == k.read):  # no TBC in it
        return series
    compared = None if lead == "" else ByAlphabet(series, k)
    if compared and work and compared.answers(work)[1].all():
        return series
    why = _refused(column, k, how, lead or "")
    why.compared = compared
    raise why


def filled(series):
    """A column without the n/a and the empty text in it."""
    if _texts(series) is None:
        return series
    texts = series.astype("string").str.strip().str.lower()
    gone = texts.isin([*BLANK_WORDS, ""]).to_numpy(dtype=bool) \
        & series.notna().to_numpy()
    return series.mask(gone) if gone.any() else series


class ByAlphabet:
    """Numbers held as text that the alphabet puts in another order than the
    numbers. The largest of some of them can be right all the same: 978 of
    95, 320 and 978. `answers` tells."""

    def __init__(self, series, k: Look) -> None:
        import numpy as np
        import pandas as pd

        codes, each = pd.factorize(filled(series).astype(object), sort=True)
        # a blank is -1, and so the last of these
        self.cells = np.append(np.asarray(each, dtype=object), None)
        self.numbers = np.append(
            _sizes(pd.Series(each, dtype=object), k), np.nan)
        self.place = pd.Series(codes, series.index, dtype=float).where(
            codes >= 0)
        self.size = pd.Series(self.numbers[codes], series.index)

    def answers(self, work) -> tuple:
        """(the cells that `work` picks as the smallest or largest, whether
        each is the right one)"""
        import pandas as pd

        got, want = pd.Series(work(self.place)), pd.Series(work(self.size))
        at = got.fillna(-1).to_numpy(dtype=int)
        return pd.Series(self.cells[at], got.index, dtype=object), \
            (self.numbers[at] == want.to_numpy()) | (at < 0)


def _numbers(series, column: Any, how: str):
    """A column without text, made fit for `how` where pandas needs it."""
    from decimal import Decimal

    import pandas as pd

    if _holds_dates(series) and _DOING.get(how) == "added up":
        raise NotNumbers(f"'{column}' holds dates, so it can't be "
                         f"{_DOING[how]}. Choose count, first or last, or "
                         f"take the column out.", column, look(series))
    if isinstance(series.dtype, pd.CategoricalDtype):
        return pd.to_numeric(series.astype(object))
    if series.dtype == object and is_number(series):
        kinds = set(map(type, series.dropna()))
        if how not in _ON_OBJECTS or (Decimal in kinds and len(kinds) > 1):
            return pd.to_numeric(series)
    if isinstance(series.dtype, pd.ArrowDtype) and series.dtype.kind == "O" \
            and how not in _ON_ARROW and is_number(series):
        return series.astype("float64")
    return series


def plain_only(text: str, column: Any = None) -> None:
    """Stops at one value written with marks, for a card that reads plain
    digits. Words go through: the card says itself what it makes of them.
    `column` is the one it stands in, or None if it came by itself."""
    import pandas as pd

    k = look(pd.Series([text], dtype=object))
    if k.kind == "marked" or (_may_be_amount(k)
                              and re.search(_MONEY, k.left[0][0])):
        raise _refused(column, k, "chart")


def ready(table, columns, how: str, keys=(), ctx: Any = None,
          plain: bool = False, totals: bool = False):
    """`table` with `columns` fit for `how`. Where every row has `keys` of its
    own and there are no totals, text is handed on as it is: nothing is added
    up, and it is how a table of words is turned round."""
    how = str(how).lower()
    if how in COUNTING:
        return table
    columns, alone, new, work = set(columns), None, {}, None
    if keys and not totals and how in ("min", "max"):
        def work(cells):
            return cells.groupby([table[key] for key in keys], dropna=False,
                                 observed=True).agg(how)
    for at, label in enumerate(table.columns):
        if label not in columns:
            continue
        series = table.iloc[:, at]
        if keys and not totals and how in ("sum", "min", "max") \
                and _texts(series) is not None:
            if alone is None:
                alone = not table.duplicated(list(keys)).any()
            if alone:
                continue
        got = amounts(series, label, how, ctx, plain, work)
        if got is not series:
            new[at] = got
    if new:
        table = table.copy(deep=False)
        for at, got in new.items():
            table.isetitem(at, got)
    return table


def in_order(series, column: Any) -> None:
    """Stops where numbers held as text would come in another order than the
    numbers do, also with a few words (TBC) among them. Words, dates and codes
    of one width are left alone."""
    if _texts(series) is None or getattr(series.dtype, "ordered", False):
        return
    # A table of names is known by its first ones.
    if look(series.dropna().iloc[:1000]).kind == "words":
        return
    k = look(series)
    lead = _out_of_order(series, column, k) \
        if k.kind in ("plain", "marked", "mixed") else None
    if lead is not None:
        raise _refused(column, k, "sort", lead)


def _sizes(texts, k: Look):
    """What these texts are in numbers. Of a code (`Look.codes`) it is the one
    it begins with: 1002A comes after 1002, and 99A before it."""
    import pandas as pd

    numbers = read(texts, k.marks)
    if k.codes:
        numbers = numbers.fillna(pd.to_numeric(texts.str.extract(
            r"^([0-9]+(?:\.[0-9]+)?)", expand=False)).astype(float))
    return numbers


def _out_of_order(series, column: Any, k: Look) -> Optional[str]:
    """Where text order isn't the order of the numbers, as the start of a
    message: "" if there are real numbers or dates among the text, and so no
    order at all. None where it is. A category has an order of its own."""
    import numpy as np
    import pandas as pd

    cells, text = _texts(series)
    if text.sum() < series.notna().sum():
        return ""
    there = set(cells[text])
    try:
        each = pd.Series([v for v in series.cat.categories if v in there]
                         if series.dtype == "category" else sorted(there),
                         dtype=object)
    except TypeError:               # a date among the text
        return ""
    n = _sizes(each, k)
    each, n = each[n.notna()].tolist(), n.dropna().to_numpy()
    at = np.flatnonzero(n[:-1] > n[1:])
    if not len(at):
        return None
    return (f"'{column}' is text, not numbers, so {_cell(each[at[0]])} "
            f"would come before {_cell(each[at[0] + 1])}")


def rows_in_order(table, by, descending: bool = False, ctx: Any = None,
                  as_text: Optional[bool] = None, within=None):
    """What the rows go by, in order: the columns `by`, called 0, 1, ..., with
    dates held as text as their time. The index says where each row was.
    Blank cells come last either way, and among dates so does what is none.

    Stops as `in_order` does, unless the numbers come out in order all the
    same, as where the column before leaves nothing to settle. Codes among
    them, such as 1002A, have no other order than the alphabet's, so there
    `ctx.lost` says that it is the one. `within` is a number per row for the
    group it is put in order in. `as_text` is a step's own setting for codes,
    None if it has none."""
    import pandas as pd
    from pandas.api.types import infer_dtype

    from .dates import as_time

    keys, numbers, second, stop, said = {}, {}, {}, None, []
    for at, column in enumerate(by):
        cells = table[column].reset_index(drop=True)
        times = as_time(cells, column, ctx)
        if times is not None:
            keys[at], keys[f"no {at}"] = times, cells.isna()
            continue
        if as_text:
            if cells.dtype == object and look(cells).kind != "numbers":
                cells = whole_text(cells)       # 320 beside "95"
        else:
            try:
                in_order(cells, column)
            except NotNumbers as why:
                numbers[at] = read(cells, why.look.marks)
                if why.look.other:
                    second[at] = read(cells, why.look.other)
                if why.look.codes:
                    said.append(
                        f"'{column}' holds codes among its numbers, such as "
                        f"{_quoted(why.look.left[0][0])}, so it goes by the "
                        f"alphabet, with 10 before 9." + (
                            "" if as_text is None else ' Choose "sort as '
                            'text" if that is right.'))
                else:
                    if as_text is False and why.look.left:  # Hall is no blank
                        why.reword(lambda said:
                                   said + ' Or choose "sort as text".')
                    stop = stop or why
        keys[at] = cells

    def ordered(keys):
        rows = pd.DataFrame(keys).sort_values(
            list(keys), kind="stable",
            ascending=[isinstance(key, str) or not descending
                       for key in keys])
        return rows, rows.index if within is None else within.loc[
            rows.index].sort_values(kind="stable").index

    try:
        rows, places = ordered(keys)
    except TypeError:
        if stop is None:
            mixed = [str(column) for at, column in enumerate(by)
                     if infer_dtype(keys[at]).startswith("mixed")]
            stop = ValueError(
                f"{' and '.join(mixed or map(str, by))}: numbers and words "
                f"side by side have no order together. " + (
                    "Convert the column first with Convert Types."
                    if as_text is None else "Set Numbers held as text to "
                    "'sort as text', or convert the column first with "
                    "Convert Types."))
        raise stop from None
    for sizes in filter(None, (numbers, second and {**numbers, **second})):
        # A word stands elsewhere than the blank it would be.
        sure = pd.DataFrame(sizes).notna().all(axis=1)
        new = ordered({**keys, **sizes})[1]
        if not places[sure[places]].equals(new[sure[new]]):
            if stop:
                raise stop
            for line in said if ctx is not None else ():
                ctx.lost(line)
            break
    return rows[list(range(len(by)))]


def value_columns(table, skip=(), ctx: Any = None,
                  flags: bool = False) -> list:
    """The columns of numbers, for a "Value columns" left empty. Those that
    hold amounts as text are named in the log.

    True and false are taken only with `flags`, for a step that always did.
    Held as objects or categories no step took them, and none does now."""
    from pandas.api.types import is_timedelta64_dtype

    skip, found, left = set(skip), [], []
    for at, label in enumerate(table.columns):
        if label in skip:
            continue
        series = table.iloc[:, at]
        if is_truth(series):
            if flags and series.dtype.kind == "b":
                found.append(label)
        elif is_number(series) or is_timedelta64_dtype(series.dtype):
            found.append(label)
        elif ctx is not None and _texts(series) is not None:
            k = look(series.dropna().iloc[:1000])
            if k.kind in ("plain", "marked", "mixed"):
                left.append(f"'{label}' (such as {_quoted(k.example)})")
    if left:
        ctx.log(f"Left out, as text and not numbers: {', '.join(left)}. "
                f"Convert Types turns them into numbers.")
    return found


# ------------------------------------------------------------- the message

def _quoted(text: Any) -> str:
    text = " ".join(str(text).split())
    return f"'{text if len(text) <= 40 else text[:39] + chr(0x2026)}'"


def _cell(text: Any) -> str:
    """The same for an error, which can then be told without it."""
    return mark(_quoted(text))


def settings(k: Look) -> dict:
    """The Convert Types settings that read a column looked at."""
    marks = k.marks or Marks()
    # The second way to read 1,250 makes it 1.25.
    out = {"to": "float" if k.other and marks.decimal == "," else k.to,
           "decimal": marks.decimal,
           "thousands": {"": "none", " ": "space"}.get(marks.thousands,
                                                       marks.thousands),
           "accounting": marks.accounting,
           "on_error": "set missing" if k.left else "fail"}
    if set(marks.symbols) - set("$\u20ac\u00a3"):
        out["strip_symbols"] = ", ".join(_SYMBOLS)
    return out


def choose(k: Look, now: Optional[dict] = None) -> list[str]:
    """What to set in Convert Types to read a column looked at, in words,
    where it isn't set so `now`."""
    now = now or {}
    marks = k.marks or Marks()
    want = settings(k)
    said = [f'{label} "{want[name]}"' for name, label, usual in (
        ("decimal", "Decimal mark", "."),
        ("thousands", "Thousands mark", "none"))
        if want[name] not in ("none", now.get(name, usual))]
    listed = str(now.get("strip_symbols", "$, \u20ac, \u00a3"))
    more = [symbol for symbol in marks.symbols if symbol not in listed]
    if more:
        said.append(f'Strip symbols "{", ".join(more)}"')
    if marks.accounting and not now.get("accounting", False):
        said.append('"(123) means -123" ticked')
    if marks.percent and not now.get("percent", True):
        said.append('"45% means 0.45" ticked')
    if not said and marks.thousands != _setting(now.get("thousands", "none")):
        said.append('Thousands mark "none"')
    return said


def _setting(thousands: str) -> str:
    """Convert Types' own words for a thousands mark, as the mark."""
    return {"none": "", "space": " "}.get(thousands, thousands)


def two_ways(k: Look, now: Optional[dict] = None) -> str:
    """The two readings of a column that has two, and what to set for each.
    For an error: what is of the data in it is a `mark`."""
    ways = [(" and ".join(choose(way, now)) or "the settings it has",
             cell(k.example, comma=way is not k))
            for way in (k, replace(k, marks=k.other))]
    return f"{_cell(k.example)} can be read two ways: " + ", ".join(
        f"with {said} it is {mark(f'{number:.15g}')}" for said, number in ways)


def convert_types(series, params: dict, whole: bool = False) -> tuple:
    """What Convert Types makes of a column with its own `params`, and what
    to set there to read more of it, as a sentence for an error or ""."""
    percent = bool(params.get("percent", True))
    marks = Marks(
        params.get("decimal", "."), _setting(params.get("thousands", "none")),
        tuple(s for s in map(str.strip, str(
            params.get("strip_symbols", "")).split(","))
            if s and not (percent and s == "%")),
        percent, bool(params.get("accounting", False)))
    out = read(series, marks, whole)
    k = look(series) if out.isna().sum() > series.isna().sum() else Look("")
    if k.marks is None:
        return out, ""
    best = read(series, k.marks)
    if marks.decimal == "," and k.marks.decimal == ".":
        # The comma was the user's choice, and 1.234 may be 1234 by it.
        own = replace(k.marks, decimal=",", thousands=k.marks.thousands or ".")
        way = read(series, own)
        if way.equals(best):
            k = replace(k, marks=replace(k.marks, decimal=","))
        elif way.notna().sum() >= best.notna().sum():
            differs = (way != best) & best.notna()
            k = replace(k, other=own, example=str(
                series[differs.to_numpy(dtype=bool)].iloc[0]))
    if best.notna().sum() <= out.notna().sum():
        return out, ""
    if k.other:
        return out, f"{two_ways(k, params)}."
    want = choose(k, params)
    pick = [one for one in want if not one.endswith(" ticked")]
    tick = [f"tick {one.removesuffix(' ticked')}" for one in want
            if one.endswith(" ticked")]
    said = " and ".join(([f"choose {' and '.join(pick)}"] if pick else [])
                        + tick)
    return out, f"{said[:1].upper()}{said[1:]}."


def _may_be_amount(k: Look) -> bool:
    """Whether a cell that doesn't read has a digit in it, as 12 kg has."""
    return bool(k.left and re.search("[0-9]", k.left[0][0]))


def _refused(column: Any, k: Look, how: str, lead: str = "") -> NotNumbers:
    front = "Put a Convert Types step in front of this one"
    if column is None:      # one value by itself, which no step can convert
        lead = f"{_cell(k.example)} is text, not a number"
        front = "Convert the column it comes from with Convert Types"
        if k.kind == "words":
            return NotNumbers(f"{lead}. Put it right where it comes from.",
                              look=k)
    if k.kind == "words":
        doing = _DOING.get(how, "worked out")
        return NotNumbers(
            f"'{column}' is text, not numbers ({_cell(k.example)}), so it "
            f"can't be {doing}. " + (
                "Choose count, distinct count, first or last, or take the "
                "column out." if doing in ("added up", "averaged",
                                           "subtracted")
                else "Choose a column of numbers."), column, k)
    if k.other:
        lead = lead or f"'{column}' is text, not numbers"
    elif k.kind == "mixed" and k.example == k.left[0][0]:
        lead = f"'{column}' holds text among its numbers"
    lead = lead or (f"'{column}' is text, not numbers, such as "
                    f"{_cell(k.example)}")
    want, n = [] if k.other else choose(k), k.filled - k.read
    shown, made = " ".join(k.example.split()), ""
    if k.marks.percent and not k.other:
        made = f"{cell(k.example, k.marks.decimal == ','):.15g}"

    def convert(way: Look, label: str) -> dict:
        return {"type_id": "flograph.transform.convert_types",
                "params": {"columns": join([column]), **settings(way)},
                "label": label}

    fix = None if column is None else {
        "port": None, **convert(k, f"Read {shown} as {made}" if made
                                else "Put Convert Types in front")}
    if k.left:
        lead += (f". {n:,} of {k.filled:,} cells can't be read as "
                 f"{'a number' if n == 1 else 'numbers'} ("
                 + ", ".join(_cell(text) for text, _ in k.left) + ")")
        them = "it" if n == 1 else "them"
        if _may_be_amount(k):       # not for a click to throw away
            fix = None
            front = (f"Put {them} right first, then put a Convert Types step "
                     f"in front of this one")
        else:
            want.append(f'On bad values "set missing", which leaves {them} '
                        f"blank")
    if fix and fix["params"]["to"] == "int" and not k.other:
        want.insert(0, 'Target type "int"')
    if fix and k.harmed:            # nor is a digit
        fix, made_ = None, cell(k.harmed, k.marks.decimal == ",")
        lead += (f". As a number, {_cell(k.harmed)} would become "
                 f"{'infinity' if made_ is None else mark(int(made_))}")
        front = f"If that is right, {front[:1].lower()}{front[1:]}"
    if k.other is None:
        return NotNumbers(f"{lead}. {front}" + (
            f", with {' and '.join(want)}" if want else "") + "." + (
            f" {_cell(shown)} becomes {mark(made)} there." if made else ""),
            column, k, fix)
    also = f", and {' and '.join(want)}" if want else ""
    by_hand = (f"{lead}. {two_ways(k)}. {front}, set the way that is right"
               f"{also}.")
    if not fix:
        return NotNumbers(by_hand, column, k)
    one, two = (f"{cell(k.example, comma=comma):.15g}"
                for comma in (False, True))
    fix["label"] = f"Read {shown} as {one}"
    fix["or"] = convert(replace(k, marks=k.other), f"Read {shown} as {two}")
    return NotNumbers(
        f"{lead}. {_cell(shown)} can be read two ways: as {one}, or as "
        f"{two}. There is a button for each, which puts a Convert Types step "
        f"in front of this one"
        + (" and leaves blank what can't be read" if n else "") + ".",
        column, k, fix, by_hand)
