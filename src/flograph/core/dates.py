"""Dates written as text, read the same way by every step of a flow.

`03/04/2026` is 3 April in London and 4 March in New York, and nothing in it
says which. So a flow has one order, "day" or "month", and each step reads by
it: the whole column one way, whichever row comes first. The year first, or
the month as a word, is never in doubt and means the same in both.

A date that can't be in the flow's order stops the step (`DateOrderError`)
rather than be read the other way round, or left out: it says the order is the
wrong one for that column, and so for the cells that do fit it too. What is no
date at all is left blank, and said.

The engine hands a run its order with `listen`, as it does the clock
(`core.clock`), and is told whether the answer went by it. The window has
`using`. Qt-free, and pandas only inside the functions.
"""
from __future__ import annotations

import datetime as _dt
import re
import threading
from contextlib import contextmanager
from collections import Counter
from functools import lru_cache, partial
from numbers import Number
from typing import Optional

from .headings import join
from .losses import ShowsCells, mark, showing

DAY, MONTH = "day", "month"

_here = threading.local()

_NAMES = ("january", "february", "march", "april", "may", "june", "july",
          "august", "september", "october", "november", "december")
_FORMAT = {DAY: "day/month/year (15/03/2024)",
           MONTH: "month/day/year (03/15/2024)"}


class DateOrderError(ShowsCells):
    """A column holds a date that can't be in the order it is read in:
    `cell`. No `fix` where others fit that order alone."""
    plain = True        # its message is for the user as it stands

    def __init__(self, message: str, column=None, cell: str = "",
                 fix: Optional[dict] = None) -> None:
        super().__init__(message)
        self.column, self.cell, self.fix = column, cell, fix


class NotDates(ShowsCells):
    """A column of numbers was picked where dates were wanted."""
    plain = True

    def __init__(self, message: str, column=None,
                 fix: Optional[dict] = None) -> None:
        super().__init__(message)
        self.column, self.fix = column, fix


# ---------------------------------------------------------------- the order

def listen(order: "Optional[str]", used: "Optional[set]") -> None:
    """This thread reads dates in `order` from now on, and puts the order in
    `used` whenever an answer went by it. None, None ends it."""
    _here.order, _here.used = order, used


def carry():
    """What another thread calls first, to read dates as this one does and
    tell the same listener: `ThreadPoolExecutor(initializer=dates.carry())`."""
    return partial(listen, getattr(_here, "order", None),
                   getattr(_here, "used", None))


@contextmanager
def using(order: str):
    """Read dates in `order` inside the block, and tell nobody."""
    before = getattr(_here, "order", None), getattr(_here, "used", None)
    listen(order, None)
    try:
        yield
    finally:
        listen(*before)


def order() -> str:
    """The order this thread reads dates in: day first if nobody said."""
    return MONTH if getattr(_here, "order", None) == MONTH else DAY


def region_order(short_format: str) -> str:
    """The order of a region's short date, as Qt spells it: "dd/MM/yyyy",
    "M/d/yy". One with the year first says nothing about 03/04: day first."""
    first = re.sub(r"'[^']*'|[^dMy]", "", short_format or "")[:1]
    return MONTH if first == "M" else DAY


def _went(own: str) -> str:
    """The order an answer that hangs on it is read in, having said so."""
    if own in (DAY, MONTH):
        return own
    used = getattr(_here, "used", None)
    if used is not None:
        used.add(order())
    return order()


# ------------------------------------------------------------- one text

_CLOCK = re.compile(
    r"[\st,]+(?:at\s+)?(\d{1,2})(?::(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?"
    r"(?:\s*([ap])\.?m\.?)?"
    r"(?:\s*(z|utc|gmt)?\s*(?:([+-])(\d{2}):?(\d{2})?)?)?")
_WEEKDAY = re.compile(r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*[.,]?\s+")
_NUMBERS = re.compile(
    r"(\d{1,2})\s*([/.\-]|\s)\s*(\d{1,2})\s*\2\s*(\d{4}|\d{2})(?!\d)")
_YEAR_FIRST = re.compile(
    r"(\d{4})\s*([/.\-]|\s)\s*(\d{1,2})\s*\2\s*(\d{1,2})(?!\d)")
_COMPACT = re.compile(r"((?:19|20)\d{2}|2100)(\d{2})(\d{2})")
_RUN = re.compile(r"[\st]?(\d{2})(\d{2})(\d{2})?(?![\d:])")   # T143000
_YEAR = re.compile(r"(?:19|20)\d{2}|2100")
_YEAR_MONTH = re.compile(r"((?:19|20)\d{2}|2100)[-/](\d{1,2})")
_GAP = r"[\s\-/.,]*"
_DAY_WORD = re.compile(
    rf"(\d{{1,2}})(?:st|nd|rd|th)?(?:\s+of\s)?{_GAP}([a-z]{{3,9}}){_GAP}"
    rf"(\d{{4}}|\d{{2}})(?!\d)")
_WORD_DAY = re.compile(
    rf"([a-z]{{3,9}}){_GAP}(\d{{1,2}})(?:st|nd|rd|th)?[\s\-/.,]+"
    rf"(\d{{4}}|\d{{2}})(?!\d)")
_YEAR_WORD = re.compile(
    rf"(\d{{4}}){_GAP}([a-z]{{3,9}}){_GAP}(\d{{1,2}})(?!\d)")
_MONTH_YEAR = re.compile(r"([a-z]{3,9})[\s\-/.,'\u2019]*([12]\d{3}|\d{2})")
_YEAR_NAME = re.compile(rf"([12]\d{{3}}){_GAP}([a-z]{{3,9}})")
_NUMBER_YEAR = re.compile(r"(\d{1,2})[/.\-]((?:19|20)\d{2}|2100)")
_QUARTER = re.compile(
    rf"([12]\d{{3}}){_GAP}q([1-4])|(?:q([1-4])|([1-4])q){_GAP}"
    rf"([12]\d{{3}}|(?<=q)\d{{2}})")
# The time in front: 14:30 25/04/2026, 2pm on 25/04/2026
_TIME_FIRST = re.compile(
    r"(\d{1,2}(?=:|\s*[ap]\.?m)(?::\d{2}(?::\d{2}(?:[.,]\d+)?)?)?"
    r"(?:\s*[ap]\.?m\.?)?(?:\s*(?:z|utc|gmt))?)[\s,]+(?:on\s+)?(.*\d.*)")
_HOURS = re.compile(r"(?:^|(?<=[\st]))(\d{1,2})h(\d{2})(?!\d)")     # 14h30
# A whole day, as a time can follow it: 25/04/2026, 2026-4-25, 25 Apr 2026
_DAY = re.compile(
    r"\d{1,2}([/.\-])\d{1,2}\1\d{4}|\d{4}([/.\-])\d{1,2}\2\d{1,2}"
    r"|\d{1,2}([\s\-])[a-z]{3,9}\3\d{4}")
# Without a year: 25-Apr, 3rd of April, April 3, April, Apr
_DAY_ONLY = re.compile(
    rf"(\d{{1,2}})(?:st|nd|rd|th)?(?:\s+of\s)?{_GAP}([a-z]{{3,9}})\.?")
_ONLY_DAY = re.compile(rf"([a-z]{{3,9}}){_GAP}(\d{{1,2}})(st|nd|rd|th)?")
_PART = re.compile(r"[A-Za-z]{3}\d\d")      # MAR45, and so MAR12 beside it
# How long it took: 37:30, 112:00 or 1:02:10. Under 24 hours, a time as well.
_LENGTH = re.compile(r"(\d{1,5}):([0-5]\d)(?::([0-5]\d(?:[.,]\d+)?))?")
_LONGEST = 48       # nothing longer than this is a date
_MANY = 1000        # different texts: from here on it pays to see what repeats
# Text order is right for these, if the same mark is in all of them.
_SORTS = re.compile(r"\d{4}([/.\-]?)\d\d\1\d\d(?!\d)")
# But not with 9:05 beside 10:00, or with am and pm.
_NOT_SO = r"(?!\D+\d:|.*[ap]\.?m)"
# A date, or a bank's sort code, a shelf, a version: 12-05-26, 1.10.12
_CODE = re.compile(r"\d{1,2}([.\- ])\d{1,2}\1\d\d")


def _month(word: str) -> int:
    """The number of a month's name or its short form, or 0."""
    for number, name in enumerate(_NAMES, 1):
        if len(word) > 2 and name.startswith(word):
            return number
    return 0


def _year(text: str) -> int:
    year = int(text)
    if len(text) == 4:
        return year
    return year + (1900 if year >= 69 else 2000)


def _period(low: str) -> "Optional[tuple[int, int, int]]":
    """A month or a quarter as (year, its first month, how many months):
    2026-04, 04/2026, April 2026, Apr-26, Apr'26, 2026 Apr, Q1 2026."""
    if found := _QUARTER.fullmatch(low):
        quarter = int(found[2] or found[3] or found[4])
        return _year(found[1] or found[5]), 3 * quarter - 2, 3
    year = month = 0
    if found := _YEAR_MONTH.fullmatch(low):
        year, month = int(found[1]), int(found[2])
    elif found := _NUMBER_YEAR.fullmatch(low):
        year, month = int(found[2]), int(found[1])
    elif found := _MONTH_YEAR.fullmatch(low):
        year, month = _year(found[2]), _month(found[1])
    elif found := _YEAR_NAME.fullmatch(low):
        year, month = int(found[1]), _month(found[2])
    if low.isalnum() and not 1900 <= year <= 2100:
        return None                 # MAR1204 is a part
    return (year, month, 1) if year and 1 <= month <= 12 else None


def _clock(rest: str):
    """What stands behind a date as (hour, minute, second, microsecond,
    zone), or None where it isn't a time of day."""
    if not rest:
        return 0, 0, 0, 0, None
    found = _CLOCK.fullmatch(rest)
    if found is None:
        return None
    hour, minute, second, part, half, zone, sign, zh, zm = found.groups()
    hour = int(hour)
    if half:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if half == "p" else 0)
    where = _dt.timezone.utc if zone else None
    if sign:
        shift = _dt.timedelta(hours=int(zh), minutes=int(zm or 0))
        if shift >= _dt.timedelta(days=1):
            return None
        where = _dt.timezone(shift if sign == "+" else -shift)
    return (hour, int(minute or 0), int(second or 0),
            int((part or "")[:6].ljust(6, "0")), where)


def _moment(year: int, month: int, day: int, clock
            ) -> "Optional[_dt.datetime]":
    if clock is None:
        return None
    try:
        return _dt.datetime(year, month, day, *clock)
    except ValueError:              # 31 February, 25 o'clock
        return None


def _both(text: str) -> tuple:
    """A text's moment read day first and read month first: the same twice
    where nothing is in doubt, None where it is no date that way round. A
    month or a quarter by itself is none: see `periods`."""
    low = text.strip().lower()
    if not 6 <= len(low) <= _LONGEST:
        return None, None
    if "h" in low:
        low = _HOURS.sub(r"\1:\2", low)
    if low[0].isalpha():
        low = _WEEKDAY.sub("", low, count=1) if _WEEKDAY.match(low) else low
    elif found := _TIME_FIRST.fullmatch(low):
        low = f"{found[2]} {found[1]}"
    if found := _NUMBERS.match(low):
        a, _mark, b, year = found.groups()
        a, b, year = int(a), int(b), _year(year)
        clock = _clock(low[found.end():])
        return _moment(year, b, a, clock), _moment(year, a, b, clock)
    moment = _settled(low)
    return moment, moment


_remembered = lru_cache(50_000)(_both)      # the grid asks for the same few


def _settled(low: str) -> "Optional[_dt.datetime]":
    """The moment of a text that reads the same in both orders."""
    if found := _YEAR_FIRST.match(low) or _COMPACT.match(low):
        year, month, day = (int(n) for n in found.groups() if n.isdigit())
        rest = low[found.end():]
        if run := _RUN.match(rest):
            rest = " " + ":".join(filter(None, run.groups())) \
                + rest[run.end():]
        return _moment(year, month, day, _clock(rest))
    if _period(low):
        return None
    for form, d, m, y in ((_DAY_WORD, 1, 2, 3), (_WORD_DAY, 2, 1, 3),
                          (_YEAR_WORD, 3, 2, 1)):
        found = form.match(low)
        if found and (month := _month(found[m])):
            moment = _moment(_year(found[y]), month, int(found[d]),
                             _clock(low[found.end():]))
            if moment is not None:
                return moment
    return _rarer(low)


def _rarer(low: str) -> "Optional[_dt.datetime]":
    """Fri Apr  3 10:00:00 +0000 2026, and other ways with the month as a
    word and the whole year. Read over two stand-ins for whatever is not
    said: where the answers differ there was no day, or no month."""
    if not (re.search(r"[a-z]{3}", low) and re.search(r"(?<!\d)\d{4}(?!\d)",
                                                      low)):
        return None
    from dateutil import parser

    def zone(_name, seconds):
        return None if seconds is None else _dt.timezone(
            _dt.timedelta(seconds=seconds))
    try:
        read, again = (parser.parse(low, tzinfos=zone, default=stand_in)
                       for stand_in in (_dt.datetime(2000, 1, 1),
                                        _dt.datetime(2004, 2, 2)))
    except (ValueError, OverflowError, TypeError):
        return None
    return read if read == again else None


def moment(text, own: str = "") -> "Optional[_dt.datetime]":
    """One text as a datetime, read in `own` order or the flow's, else None.
    Only a whole day is one, with or without a time, and 2026-04 for its
    first: for April 2026 there is `span`. Quick for texts asked about over
    and over, as a grid's are."""
    if not isinstance(text, str):
        return None
    day_first, month_first = _remembered(text)
    if day_first == month_first:
        if day_first is None and re.fullmatch(r"\d{4}-\d\d", text.strip()) \
                and (month := _period(text.strip())):
            return _dt.datetime(*month[:2], 1)
        return day_first
    return day_first if _went(own) == DAY else month_first


def other_way(text) -> bool:
    """Is this a date the other way round, and not in the order asked for?"""
    if not isinstance(text, str) or None not in (both := _remembered(text)):
        return False
    return both[0 if order() == MONTH else 1] is not None


def one(text, own: str = ""):
    """One typed value as a Timestamp, or None if it isn't a whole day in that
    order. A date as such is handed back as one."""
    import pandas as pd

    if isinstance(text, (_dt.date, pd.Timestamp)):
        return None if text is pd.NaT else pd.Timestamp(text)
    found = moment(text, own)
    return None if found is None else pd.Timestamp(found)


def span(text, own: str = ""):
    """What a typed value covers, as (start, end) with the end left out: a
    day, a month (2026-04, April 2026, 2026 Apr, Apr-26, 04/2026), a quarter
    (2026-Q1, Q1 2026) or a year. With a time in it, it is that instant and
    the end is None. None where it reads as none of them. Words that move
    (today) are for core.conditions."""
    import pandas as pd

    if not isinstance(text, str):
        start = one(text, own)
        if start is None:
            return None
        whole = start == start.normalize()
        return start, (start + pd.DateOffset(days=1) if whole else None)
    low = " ".join(text.lower().split())
    if re.fullmatch(r"[12]\d{3}", low):
        start = pd.Timestamp(int(low), 1, 1)
        return start, start + pd.DateOffset(years=1)
    if months := _period(low):
        start = pd.Timestamp(months[0], months[1], 1)
        return start, start + pd.DateOffset(months=months[2])
    start = one(text, own)
    if start is None:
        return None
    if ":" in low or start != start.normalize():
        return start, None
    return start, start + pd.DateOffset(days=1)


# -------------------------------------------------------------- a column

#: The parts of a date that a text without a year still has, by what it is.
KNOWN = {"time": ("hour", "minute", "second", "time only"),
         "day": ("day", "month", "month name", "quarter", "fiscal quarter"),
         "month": ("month", "month name", "quarter", "fiscal quarter")}
KNOWN["moment"] = KNOWN["day"] + KNOWN["time"]


def _bare(text) -> "Optional[tuple[str, _dt.datetime]]":
    """A text without a year as (what it is, the same in the year 2000): a
    "time" (14:30), a "day" (25-Apr, April 3), a "month" (April) or a
    "moment", as logs write it (Dec 23 14:05:22)."""
    if isinstance(text, _dt.time):
        text = text.isoformat()
    low = " ".join(text.lower().split()) if isinstance(text, str) else ""
    if not 3 <= len(low) <= _LONGEST:
        return None
    if "h" in text:                 # 12H45 is a part
        low = _HOURS.sub(r"\1:\2", low)
    if low[0].isdigit() and (":" in low or low[-1] == "m") and (
            clock := _clock(" " + low)):
        moment = _moment(2000, 1, 1, clock)
        return moment and ("time", moment)
    if month := _month(low.rstrip(".")):
        return "month", _dt.datetime(2000, month, 1)
    low = _WEEKDAY.sub("", low, count=1) if _WEEKDAY.match(low) else low
    for form, d, m in ((_DAY_ONLY, 1, 2), (_ONLY_DAY, 2, 1)):
        found = form.match(low)
        if found and (month := _month(found[m])):
            rest = low[found.end():]
            clock = _clock(rest) if not rest or ":" in rest else None
            moment = _moment(2000, month, int(found[d]), clock)
            return moment and ("moment" if rest else "day", moment)
    return None


def _in_months(lows) -> bool:
    """Whether texts like April 25 are months, here of 2025, or days without
    their year.

    Months follow each other without a gap (Dec 25, Jan 26), or most share
    their year with another or stand next to one, and there are few years for
    so many months. Days are each the last of their month, or the years would
    be over 15 apart (Jan 02, Jan 31). Apr-26 is how Excel writes a month, so
    with a dash it takes less."""
    each = [_ONLY_DAY.fullmatch(low) for low in lows]
    found = {(_year(it[2]) * 12 + _month(it[1]) - 1, int(it[2]))
             for it in each}
    months = {at for at, _ in found}
    apart = max(months) // 12 - min(months) // 12
    if len(months) > 1 and max(months) - min(months) + 1 == len(months):
        return True
    if any(_moment(2000, at % 12 + 1, day, _clock("")) is None
           for at, day in found):       # no 31st of April. MAR45 is a shelf
        return apart <= 15 or not all(map(str.isalnum, lows))
    if apart > 15:
        return False
    last = [_dt.date(2000, at % 12 + 1, day) + _dt.timedelta(days=1)
            for at, day in found if (at % 12, day) != (1, 28)]
    if len(found) > 1 and all(day.day == 1 for day in last):
        return False
    names, years = ({at % 12 for at in months},
                    Counter(at // 12 for at in months))
    dashed = any("-" in low for low in lows)
    if dashed and (len(months) < 3 or len(months) == 3 and len(names) == 1):
        return True
    going_on = sum(years[at // 12] > 1 or bool(months & {at - 1, at + 1})
                   for at in months)
    return 2 * going_on > len(months) and (
        dashed or apart + 1 == len(years) <= max(len(names),
                                                 len(months) // 3))


def periods(values) -> dict:
    """{text: its first day}, of the months, quarters and years in a column
    of labels: Apr 2026, 04/2026, 2026-04, Q2 2026 and, beside those, 2026.
    What is written the same way and is something else is left out: days
    without a year, financial years (2009/10), codes (10-2045 and 13-2045)."""
    lows = {value: " ".join(value.lower().split()) for value in values
            if isinstance(value, str) and 4 <= len(value) <= _LONGEST
            and ":" not in value}
    found, digits, named = {}, {}, {}
    for low in lows.values():
        if low[:1].isdigit() and (_YEAR_MONTH.fullmatch(low)
                                  or _NUMBER_YEAR.fullmatch(low)):
            digits[low] = _period(low)
        elif (it := _ONLY_DAY.fullmatch(low)) and _month(it[1]):
            named[low] = _period(low)
        elif one_ := _period(low):
            found[low] = one_
    dotted = [low for low in digits if "." in low]
    if None in digits.values() or dotted and not any(
            low[0] == "0" for low in dotted):
        digits = {}         # a 13th month; 1.2050 is a number, 01.2026 isn't
    pairs = [low for low in digits if _YEAR_MONTH.fullmatch(low)]
    if pairs and len(pairs) == len(digits) and ("/" in pairs[0]
                                                or len(pairs) > 1) and all(
            (int(low[:4]) + 1) % 100 == int(low[5:]) for low in pairs):
        digits = {}
    # With April 3 or April 3rd beside it, April 25 is a day as well, and
    # with April 2024 a month.
    if named and None not in named.values() and (
            any(map(_MONTH_YEAR.fullmatch, found)) or _in_months(named)):
        found.update(named)
    found.update(digits)
    if found:
        found.update((low, (int(low), 1, 12)) for low in lows.values()
                     if _YEAR.fullmatch(low))
    return {value: _dt.datetime(*found[low][:2], 1)
            for value, low in lows.items() if low in found}


def _say_months(ctx, column, labels: dict) -> None:
    """Say that Jan 24 was taken for a month, where it may be a day."""
    log = getattr(ctx, "log", None)
    if log and labels and all((_bare(text) or "?")[0] == "day"
                              for text in labels):
        text, first = next(iter(labels.items()))
        log(f"'{column}' is read as months: '{text}' is "
            f"{_NAMES[first.month - 1].title()} {first.year}. If it is a day, "
            f"write its year as well.")


def _stamps(values: list):
    """Which of these are a day and a time, 25/04/2026 14:30 or 25 Apr 2026
    14:30:05, and when: two rows of moments, read day first and month first
    just as `_both` has them. What is blank in both is left to be read by
    itself: other forms, and times with a zone.

    A million different ones hold few different days and few different times,
    and only those are read here."""
    import numpy as np
    import pandas as pd

    found = np.full((2, len(values)), "NaT", "M8[us]")
    if len(values) < _MANY:
        return found
    lows = [v.strip().lower() if isinstance(v, str) and ":" in v else ""
            for v in values]
    left = np.array([at for at, low in enumerate(lows)
                     if 0 < len(low) <= _LONGEST], dtype="int64")
    midnight, tried = _dt.datetime(2000, 1, 1), set()
    while True:                     # 3/4/2026 is shorter than 25/04/2026
        size = next((day.end() for at in left[:100].tolist()
                     if (day := _DAY.match(lows[at]))
                     and day.end() not in tried), None)
        if size is None:
            return found
        tried.add(size)
        here = left.tolist()
        day_of, days = pd.factorize(np.array(
            [lows[at][:size] for at in here], dtype=object))
        time_of, times = pd.factorize(np.array(
            [lows[at][size:] for at in here], dtype=object))
        days = np.array([_both(day) if _DAY.fullmatch(day) else (None, None)
                         for day in days], "M8[us]")
        clocks = map(_clock, times)
        times = np.array([
            moment and moment - midnight for moment in (
                _moment(2000, 1, 1, clock if clock and not clock[4] else None)
                for clock in clocks)], "m8[us]")
        found[:, left] = days[day_of].T + times[time_of]
        left = left[np.isnat(found[:, left]).all(axis=0)]


def _loose(values: list) -> list:
    """The ones that `_stamps` leaves to be read by themselves."""
    import numpy as np

    return [values[at] for at in np.flatnonzero(
        np.isnat(_stamps(values)).all(axis=0)).tolist()]


def only_days(series) -> bool:
    """Whether a column of text holds whole days and nothing else, blanks and
    n/a left aside: what an axis can show as dates without losing a label."""
    from .amounts import BLANK_WORDS

    try:
        cells = series.dropna().unique().tolist()
    except TypeError:               # a list in a cell
        return False
    loose = _loose(cells)
    rest = [v for v in loose
            if str(v).strip().lower() not in ("", *BLANK_WORDS)]
    return (len(loose) < len(cells)
            or any(isinstance(v, str) for v in rest)) and all(
        _both(v) != (None, None) if isinstance(v, str)
        else _dated(v) is not None for v in rest)


def without_year(series, column="", ctx=None):
    """A column of 25-Apr, April, 14:30 or 25-Apr 14:30 as (what it holds,
    dates in the year 2000), for a step that needs no more than that
    (`KNOWN`), else None.

    At least as many different cells must be of that kind as are not, blanks
    and n/a left aside. The others (TBC, Closed) come back blank, which
    `ctx.lost` says."""
    import pandas as pd

    from .amounts import BLANK_WORDS, cell

    try:
        cells = series.dropna().unique()
    except TypeError:               # a list in a cell
        return None
    if not any(map(_bare, cells[:1000])):
        return None
    cells = [v for v in cells
             if str(v).strip().lower() not in ("", *BLANK_WORDS)]
    labels = periods(cells)
    read = {v: _bare(v) for v in cells if v not in labels and not (
        isinstance(v, str) and _both(v) != (None, None))}
    read = {v: found for v, found in read.items() if found}
    others = [v for v in cells if v not in read]
    if len(read) < max(len(others), 1) or any(
            v in labels or cell(v) is not None or not isinstance(v, str)
            or _both(v) != (None, None) or _PART.fullmatch(v.strip())
            for v in others):
        return None
    if len({moment.tzinfo for _, moment in read.values()}) > 1:
        return None                 # 9:30Z is not before 10:30+01:00
    kinds = {kind for kind, _ in read.values()}
    if len(kinds) > 1:              # a day among months has a month too
        if "time" in kinds:
            return None
        kinds = {"month" if "month" in kinds else "day"}
    kind = kinds.pop()
    if others and ctx is not None:
        _set_aside(ctx, column, series, others,
                   "a date" if kind == "moment" else f"a {kind}")
    return kind, pd.to_datetime(series.astype(object).map(
        {v: moment.replace(tzinfo=None) for v, (_, moment) in read.items()}))


def on_one_day(series, column, ctx=None):
    """A column of times without a date (9:30) as those times on 1 January
    2000, so that the hours between two of them are right; `ctx.log` says so.
    None for any other column. A cell that is no time (Closed) comes back
    blank, and that is for the step to say."""
    bare = without_year(series, column)
    if bare is None or bare[0] != "time":
        return None
    if ctx is not None:
        ctx.log(f"'{column}' holds times without a date, so they go on 1 "
                f"January 2000")
    return bare[1]


def _lengths(series, column, ctx=None):
    """A column of lengths of time, 24 hours or more among them (8:15, 37:30,
    112:00), as that long after 1 January 2000, for the order they have.

    Words (TBC) are set aside as in `without_year`. None for any other column:
    where all of it can be times of day, where something else stands in it
    (40:60, 9:30 am), and where 58:33 may be minutes, beside 1:02:10."""
    import pandas as pd

    from .amounts import BLANK_WORDS

    texts = {v: str(v).strip() for v in series.dropna().unique()}
    found = {v: it for v, text in texts.items()
             if (it := _LENGTH.fullmatch(text))}
    others = [v for v, text in texts.items() if v not in found
              and text.lower() not in ("", *BLANK_WORDS)]
    long = [it for it in found.values() if int(it[1]) > 23]
    if not long or len(found) < len(others) \
            or any(re.search(r"\d", texts[v]) for v in others) \
            or (any(it[3] is None for it in long)
                and any(it[3] for it in found.values())):
        return None
    if others and ctx is not None:
        _set_aside(ctx, column, series, others, "a length of time")
    start = _dt.datetime(2000, 1, 1)
    return pd.to_datetime(series.astype(object).map({
        v: start + _dt.timedelta(
            hours=int(it[1]), minutes=int(it[2]),
            seconds=float((it[3] or "0").replace(",", ".")))
        for v, it in found.items()}))


def _set_aside(ctx, column, series, others, one_: str) -> None:
    """Say which cells have no place among the dates or times."""
    from .losses import examples

    gone = series[series.isin(others).to_numpy(dtype=bool)]
    single = len(gone) == 1
    kind = one_.split(" ")[1] + "s"
    ctx.lost(f"{len(gone):,} of {len(series):,} values in '{column}' can't be "
             f"read as {one_ if single else kind}, such as {examples(gone)}, "
             f"so the {kind} are compared without {'it' if single else 'them'}"
             f". Put {one_} there, or leave the cell empty.")


def to_dates(series, column, ctx=None, own: str = ""):
    """A column as dates, on the same rows. Real dates come back untouched.

    Text is read in the flow's order, or in `own` where a step has a setting
    for it. Stops with a DateOrderError at a date the order can't be right
    for, and with NotDates at a column of numbers (whole ones like 20260403
    are read). Cells that are no date come back blank, which `ctx.lost` says;
    a step that says so itself hands in a ctx with only `log`.
    """
    import numpy as np
    import pandas as pd
    from pandas.api import types

    if types.is_datetime64_any_dtype(series):
        return series
    if isinstance(series.dtype, pd.PeriodDtype):
        return series.dt.to_timestamp()
    if types.is_numeric_dtype(series):
        return _from_numbers(series, column)
    try:
        codes, values = pd.factorize(series)
        values = values.tolist()
    except TypeError:               # a list in a cell
        codes, values = np.arange(len(series)), series.tolist()
    if values and all(isinstance(v, Number) for v in values):
        return _from_numbers(pd.to_numeric(series), column)

    # 2026 is the year, unless there are other numbers beside it.
    from .amounts import cell

    texts = [v for v in values if isinstance(v, str)]
    years = {v for v in texts
             if len(v.strip()) == 4 and _YEAR.fullmatch(v.strip())}
    numbers = {v for v in values if texts and type(v) in (int, float)
               and 1900 <= v <= 2100 and v == int(v)}
    if numbers and not _has_days(values):   # 2024 beside Total, but beside a
        years |= numbers                    # day 2000 is an amount gone astray
    if years and not any(cell(v) is not None for v in values
                         if type(v) not in (str, int, float)
                         or v not in years):
        _say_years(ctx, column, years, values)
        values = [f"{str(v).strip()[:4]}-01-01" if type(v) in
                  (str, int, float) and v in years else v for v in values]

    # Most columns are written year first, dash by dash, and pandas reads
    # those by itself; each of the other texts is read once.
    values = [v.strip() if isinstance(v, str) else v for v in values]
    plain = [i for i, v in enumerate(values) if isinstance(v, str)
             and len(v) > 9 and v[4] == v[7] == "-"]
    read = None
    if plain:
        try:
            read = pd.to_datetime(pd.Series([values[i] for i in plain]),
                                  format="ISO8601", errors="coerce")
        except ValueError:          # more than one time zone: said below
            plain = []
    rest = np.ones(len(values), dtype=bool)
    if plain:
        good = read.notna().to_numpy()
        rest[np.asarray(plain)[good]] = False
    found, moments, zones = _each(values, np.flatnonzero(rest), column, own,
                                  ctx)
    if plain and good.any():
        zones.add(read.dt.tz)
    if len(zones) > 1:
        raise showing(
            f"'{column}' has times from more than one time zone, or some with "
            f"a zone and some without, so they can't stand in one column. To "
            f"go by the time on the clock, leave the zone (+01:00, or Z) off "
            f"the end with Text Extract, First characters, 19.")
    zone = zones.pop() if zones else None

    unit = read.dt.unit if plain and not len(found) else "us"
    if unit == "s":
        unit = "us"
    dates = np.full(len(values) + 1, np.datetime64("NaT", "us"),
                    f"M8[{unit}]")
    if plain and good.any():
        whole = read.dt.tz_convert(None) if zone else read
        dates[np.asarray(plain)] = whole.to_numpy()
    dates[found] = moments
    result = pd.Series(dates[codes], index=series.index, name=series.name)
    if zone:
        result = result.dt.tz_localize("UTC").dt.tz_convert(zone)

    if hasattr(ctx, "lost"):
        from .losses import unread
        unread(ctx, column, series, result, "dates",
               "A date needs its year, as in 3 April 2026."
               if any(bare and bare[0] != "time" for bare in
                      map(_bare, texts[:1000])) else
               "Dates look like 2026-04-03, 03/04/2026 or 3 April 2026.")
    return result


def _has_days(values: list) -> bool:
    return any(_dated(v) or not _MONTH_OF.fullmatch(str(v).strip())
               and moment(v) for v in values)


#: 2026-04, which is no day.
_MONTH_OF = re.compile(r"\d{4}\D\d\d?")
#: What the Log says of a year among days.
AS_A_YEAR = "stands beside whole dates and is taken as the year"


def _say_years(ctx, column, years: set, values: list) -> None:
    """2000 as text among dates is a year to the step, and may be an amount
    that somebody typed in the wrong column."""
    log = getattr(ctx, "log", None)
    if log and years and _has_days(values):
        log(f"'{min(years, key=str)}' in '{column}' {AS_A_YEAR}, from "
            f"1 January")


def as_time(series, column, ctx=None):
    """When the dates in a column of text are, on the same rows, for a step
    that puts rows in order or takes the largest: by alphabet 25/04/2026 comes
    after 03/05/2026. The cells themselves stay as they were written.

    At least as many different cells must be dates as are not, blanks and n/a
    left aside. What is no date (TBC) has no time, which `ctx.lost` says.
    A column of times (9:30) or lengths of time (37:30) is put in order in the
    same way. None where the column goes as it is: it isn't text, or holds
    words or numbers, or is nothing but dates written year first, which the
    alphabet has right.
    Raises as `to_dates` does at a date that can't be in the order.
    """
    import pandas as pd

    from .amounts import BLANK_WORDS, cell

    dtype = series.dtype
    if getattr(dtype, "ordered", False) or not pd.api.types.is_string_dtype(
            getattr(dtype, "categories", series).dtype):
        return None

    def dated(value) -> bool:
        if not isinstance(value, str):
            return _dated(value) is not None
        return value in labels or _both(value) != (None, None)

    try:
        each = series.dropna()
        first = each.iloc[:1000].unique()
        labels = periods(first)
        if any(_LENGTH.fullmatch(str(value).strip()) for value in first):
            times = _lengths(series, column, ctx)
            if times is not None:           # 8:15 is before 37:30
                return times
        if any(map(_bare, first)) and (bare := without_year(series, column)):
            kind, times = bare
            if kind == "time":              # 9:30 is before 10:15
                if ctx is not None:         # and say what is no time
                    without_year(series, column, ctx)
                return times
            if kind != "month" and ctx is not None:
                ctx.lost(f"'{column}' holds days without a year, such as "
                         f"'{series[times.notna().to_numpy()].iloc[0]}', so "
                         f"they go by the alphabet and not by time. Put the "
                         f"year in.")
            return None
        # A column of names is known by its first ones.
        if len(first) > 99 and not any(map(dated, first)):
            return None
        each = each.unique().tolist()
    except TypeError:               # a list in a cell
        return None
    cells = [v for v in dict.fromkeys(
        v.strip() if isinstance(v, str) else v for v in each)
        if not isinstance(v, str) or v]
    if not cells:
        return None
    if isinstance(cells[0], str) and (found := _SORTS.match(cells[0])):
        mark = re.escape(found[1])
        alike = re.compile(
            rf"\d{{4}}{mark}\d\d{mark}\d\d(?!\d){_NOT_SO}", re.I).match
        if all(isinstance(v, str) and alike(v) for v in cells):
            return None
    loose = _loose(cells)
    stamps = len(cells) - len(loose)
    labels = periods(loose)
    if not any(map(dated, cells[:1000])):
        return None
    days, others = [], []
    for value in loose:
        if dated(value):
            days.append(value)
        elif str(value).lower() not in BLANK_WORDS:
            others.append(value)
    texts, known = [v for v in days if isinstance(v, str)], stamps + len(days)
    if known < len(others) or not (stamps or texts or others) \
            or 2 * sum(map(bool, map(_CODE.fullmatch, texts))) > known:
        return None
    # 20260403 is a number too, and among other numbers it is only that.
    if not stamps and any(cell(v) is not None for v in others) and all(
            cell(v) is not None for v in days):
        return None
    try:
        times = to_dates(series, column)
    except DateOrderError:
        raise
    except ValueError:
        when = {value: one(value) for value in each}
        if not all(time.tzinfo for time in when.values() if time is not None):
            raise
        # Summer and winter time: one column can't show both, but which came
        # first is known.
        times = pd.to_datetime(series.astype(object).map(when), utc=True)
    _say_months(ctx, column, labels)
    years = {v for v in loose if isinstance(v, str) and _YEAR.fullmatch(v)}
    if years:               # beside 1500.50 it is an amount, and has no time
        years &= {str(v).strip() for v in
                  series[times.notna().to_numpy()].unique()}
    _say_years(ctx, column, years, cells)
    if ctx is not None and others:
        gone = series[times.isna().to_numpy() & series.notna().to_numpy()]
        gone = {v for v in gone.unique()
                if str(v).strip().lower() not in ("", *BLANK_WORDS)}
        if gone:
            _set_aside(ctx, column, series, gone, "a date")
    return times


def _each(values: list, places, column, own: str, ctx=None) -> tuple:
    """When these values are: the places of those that are dates, their
    moments, by the clock in Greenwich if they have a time zone, and the zones
    they are in."""
    import numpy as np

    asked = own if own in (DAY, MONTH) else order()
    # The one asked for first, and then the other way round.
    ways = slice(None, None, 1 if asked == DAY else -1)
    when, turned = _stamps([values[at] for at in places.tolist()])[ways]
    fits, turns = ~np.isnat(when), ~np.isnat(turned)
    doubt = bool((when != turned)[fits | turns].any())
    wrong = np.flatnonzero(turns & ~fits)[:1].tolist()
    right = np.flatnonzero(fits & ~turns)[:1].tolist()
    zones = {None} if fits.any() else set()

    left = np.flatnonzero(~fits & ~turns).tolist()
    labels = periods([values[places[at]] for at in left])
    _say_months(ctx, column, labels)
    found = {}
    for at in left:
        value = values[places[at]]
        if not isinstance(value, str):
            moment = _dated(value)
        elif value in labels:               # its first day
            moment = labels[value]
        else:
            moment, other = _both(value)[ways]
            if moment != other:
                doubt = True
                if moment is None:
                    wrong.append(at)
                elif other is None:
                    right.append(at)
        if moment is not None:
            zones.add(moment.tzinfo)
            found[at] = moment if moment.tzinfo is None else \
                moment.astimezone(_dt.timezone.utc).replace(tzinfo=None)
    if doubt:
        _went(own)
    if wrong:
        # Those with a time have no part in what Convert Types leaves blank.
        gone = set(places[fits | turns].tolist())
        raise _wrong_way_round(
            column, values[places[min(wrong)]],
            values[places[min(right)]] if right else None, asked, own,
            [v for at, v in enumerate(values) if at not in gone])
    when[list(found)] = np.array(list(found.values()), "M8[us]")
    good = ~np.isnat(when)
    return places[good], when[good], zones


def _dated(value) -> "Optional[_dt.datetime]":
    """A cell that isn't text, in a column that has others: a date as such,
    or a number like 20260403."""
    import numpy as np

    if isinstance(value, _dt.datetime):
        return value
    if isinstance(value, _dt.date):
        return _dt.datetime(value.year, value.month, value.day)
    if isinstance(value, np.datetime64):
        return value.astype("M8[us]").item()
    if isinstance(value, Number) and value == value and value % 1 == 0:
        text = str(int(value))
        return _settled(text) if len(text) == 8 else None
    return None


def _wrong_way_round(column, wrong: str, right: "Optional[str]", asked: str,
                     own: str, values: list) -> DateOrderError:
    import pandas as pd

    from .losses import examples

    other = DAY if asked == MONTH else MONTH
    if right is not None:
        return DateOrderError(
            f"'{column}' has both '{mark(wrong)}', which can only be {other} "
            f"first, and '{mark(right)}', which can only be {asked} first. A "
            f"column is "
            f"read in one order, so correct the odd ones where they come "
            f"from.", column, wrong)
    set_here = (f"the order this step is set to. Turn that setting off"
                if own else
                "the order this flow reads dates in. Change the flow's date "
                "order")
    fix, or_convert = None, ""
    blank = _left_blank(values, other)
    if blank is not None:
        fix = _convert(column, _FORMAT[other])
        or_convert = (f", or convert this column with Convert Types, Date "
                      f"format {_FORMAT[other]}")
    if blank:
        fix["params"]["on_error"] = "set missing"
        or_convert += (f' and On bad values "set missing", which leaves '
                       f"{mark(examples(pd.Series(blank)))}"
                       f"{' and others' if len(blank) > 3 else ''} blank")
    return DateOrderError(
        f"'{column}' has '{mark(wrong)}', which can't be {asked} first, "
        f"{set_here}{or_convert}.", column, wrong, fix)


def _left_blank(values: list, way: str) -> "Optional[list]":
    """What Convert Types leaves blank of these cells, told to read them
    `way` first: the ones that are no date, as here. None if it would lose a
    date as well: one with a time zone, or 20260403 as a number."""
    gone, labels = [], periods(values)
    for value in values:
        if not isinstance(value, str):
            if _dated(value) is None:
                gone.append(value)
            elif isinstance(value, Number):
                return None
            continue
        if value in labels:
            continue
        both = _both(value)
        read = both[0 if way == DAY else 1]
        if read is None and value and both == (None, None):
            gone.append(value)
        elif read is not None and read.tzinfo is not None:
            return None
    return gone


def _convert(column, date_format: str, **more) -> dict:
    return {"port": None, "type_id": "flograph.transform.convert_types",
            "params": {"columns": join([column]), "to": "datetime",
                       "date_format": date_format, **more},
            "label": "Put Convert Types in front"}


def _from_numbers(series, column):
    """A column of numbers: whole ones like 20260403 as the days they spell.
    Anything else stops, since 46115 is a day in Excel and 1970 in pandas."""
    import numpy as np
    import pandas as pd

    filled = series.dropna()
    if not len(filled):
        return pd.Series(np.full(len(series), np.datetime64("NaT", "us")),
                         index=series.index, name=series.name)
    fix, do = None, ("Pick a column of dates, or convert this one first with "
                     "Convert Types.")
    if not pd.api.types.is_bool_dtype(filled):
        size = filled.to_numpy("float64")       # Arrow numbers have no %
        whole = (size == np.floor(size)).all()
        if whole and ((size >= 19000101) & (size <= 21001231)).all():
            codes, values = pd.factorize(series)
            days = [_settled(str(int(v))) for v in values]
            if None not in days:
                days = np.array([*days, "NaT"], "M8[us]")
                return pd.Series(days[codes], index=series.index,
                                 name=series.name)
        if whole and ((size >= 1900) & (size <= 2100)).all():
            fix = _convert(column, "custom...", custom_format="%Y")
            do = ("If they are years, convert the column with Convert Types, "
                  "Date format custom... and Custom pattern %Y.")
        if ((size >= 20000) & (size <= 80000)).all():       # 1954 to 2119
            fix = _convert(column, "Excel serial days")
            do = ("If they are Excel's day numbers, convert the column with "
                  "Convert Types, Date format Excel serial days.")
    raise NotDates(f"'{column}' holds numbers, not dates, such as "
                   f"{mark(filled.iloc[0])}. {do}", column, fix)
