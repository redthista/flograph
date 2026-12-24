"""Which way is up for a DataFrame column, and applying that to a frame.

Split out of ``ui/table_sort.py`` when a table gained a *default* sort. A
sort typed as a rule has to reach the printed report as well as the card,
and the report renderer is core and Qt-free — so the "which way is up" half
moved here, where both can use it, and the click-a-header interaction
(``HeaderSortCycler``) stayed in ui with the QHeaderView it drives.

Both halves matter for the same reason the rest of `table_html` exists: a
report that orders its rows differently from the dashboard it came off is
worse than one with no sort at all.

Qt-free, and pandas is imported inside the functions, as everywhere in core.
"""
from __future__ import annotations

# Fraction of a sampled object column that must parse as one type before we
# sort the whole column as that type. High enough that a stray numeric code
# in a text column doesn't flip it, low enough to tolerate a few bad cells.
_DETECT_THRESHOLD = 0.9
_DETECT_SAMPLE = 1000

# With more different values than this an object column of dates, amounts or
# times as text sorts lexically: each is read by itself (core/dates.py), and
# that would freeze the UI thread for seconds. The same few days over and
# over cost nothing. Numeric coercion stays on at any size — it is vectorised
# C and cheap. (ISO dates sort correctly lexically anyway.)
_MAX_TEXT_DATE_ROWS = 200_000


def _text_key(series):
    """Case-insensitive string key — the fallback for anything not sniffed
    as a number or a date, and for a column too large to date-parse."""
    return series.astype("string").str.casefold()


def _numbers(series):
    import pandas as pd

    if isinstance(series.dtype, pd.ArrowDtype):
        # there a word comes out as a NaN that counts as a number
        series = series.astype(object)
    return pd.to_numeric(series, errors="coerce")


def _whole_dates(series):
    """Dates, in the flow's order — or the other way round where only that
    fits, since a card's sort has nobody to stop for."""
    from . import dates

    try:
        return dates.to_dates(series, series.name)
    except dates.DateOrderError:
        other = dates.DAY if dates.order() == dates.MONTH else dates.MONTH
        return dates.to_dates(series, series.name, own=other)


def _whole_months(series):
    """Labels like "Apr 2026" and "Q2 2026", which are no dates, by when they
    begin. The ones without a year, "Apr" or "3 Apr", are put in one."""
    import pandas as pd
    from .dates import periods, without_year

    months = periods(series.dropna().unique())
    if not months and (bare := without_year(series, series.name)) \
            and bare[0] != "time":      # which _measures reads
        return bare[1]
    return pd.to_datetime(series.astype(object).map(months))


def _amounts(series):
    """1,200 and £30 and 9%, by how much they are."""
    from . import amounts

    return amounts.read(series,
                        amounts.look(series).marks or amounts.Marks())


def _measures(series):
    """Times of day, lengths of time and other things in one unit (10 kg,
    3rd) by size."""
    from collections import Counter
    from .conditions import _measure

    found = {value: _measure(str(value)) for value in series.dropna().unique()}
    units = Counter(size[0] for size in found.values() if size)
    unit = max(units, key=units.get, default=None)
    return series.map({value: size[1] for value, size in found.items()
                       if size and size[0] == unit}).astype(float)


def _filled(series):
    """Without the empty text a CSV or a grid leaves, which says nothing about
    what a column holds."""
    return series[(series.astype(str).str.strip() != "").to_numpy()]


def pandas_sort_key(series):
    """The series pandas should actually order when sorting ``series``.

    Same shape out as in (usable as ``key=`` to
    :meth:`Series.sort_values`); NaT/NaN survive so ``na_position`` still
    applies. Never raises: a sniff or parse that fails falls back to a
    plain string key, because this runs inside the Qt slot that reorders
    the view.
    """
    import pandas as pd
    from pandas.api import types as pdt

    try:
        # Numbers, datetimes, timedeltas, bools and categoricals already
        # order correctly; only string / object / mixed columns need sniffing.
        if (pdt.is_numeric_dtype(series)
                or pdt.is_datetime64_any_dtype(series)
                or pdt.is_timedelta64_dtype(series)
                or isinstance(series.dtype, pd.CategoricalDtype)):
            return series

        sample = _filled(series.dropna().head(_DETECT_SAMPLE))
        if sample.empty:        # a column that starts later on, or never
            sample = _filled(series.dropna()).head(_DETECT_SAMPLE)
        if sample.empty:
            return series

        best, most = None, 0.0
        for read in (_numbers, _amounts, _whole_dates, _whole_months,
                     _measures):
            share = read(sample).notna().mean()
            if share > most:
                best, most = read, share
            if most == 1:
                break
        if most < _DETECT_THRESHOLD or (
                best is not _numbers
                and series.nunique() > _MAX_TEXT_DATE_ROWS):
            return _text_key(series)
        return best(series)
    except Exception:
        try:
            return _text_key(series)
        except Exception:
            return series


def sort_positions(frame, column: int, ascending: bool = True):
    """Row positions that put `frame` in order of its `column`-th column,
    or None if it cannot be done.

    Positions rather than a sorted frame, because the card's model needs
    them to `take()` and to keep its own row bookkeeping straight.

    The column is addressed by **position, not label**: a frame with two
    columns of the same name — a bad join or concat — is common enough,
    and ``sort_values(by="X")`` raises on it.
    """
    if not 0 <= column < len(getattr(frame, "columns", ())):
        return None
    try:
        key = pandas_sort_key(frame.iloc[:, column]).reset_index(drop=True)
        return key.sort_values(ascending=ascending, kind="stable",
                               na_position="last").index.to_numpy()
    except Exception:
        return None


def sorted_frame(frame, column: "str | None", ascending: bool = True):
    """`frame` ordered by the column *named* `column`, or unchanged.

    Unchanged is the answer to every "can't": no column named, a name the
    frame does not have, or a sort that raised. A table that quietly keeps
    its existing order is recoverable; one that raises in a render path
    blanks the card.
    """
    if not column:
        return frame
    names = [str(c) for c in getattr(frame, "columns", ())]
    try:
        index = names.index(str(column))
    except ValueError:
        return frame
    positions = sort_positions(frame, index, ascending)
    return frame if positions is None else frame.take(positions)
