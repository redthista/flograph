"""Complete Date Range

Make every date in a span appear, so a daily (or weekly, monthly) series has
no holes. Rows you don't have are added with the date filled in and the other
columns left empty, set to 0, or carried forward from the last real row.

Choose a *Date column* and a *Step*. Add *Group by* columns to complete each
group on its own (one series per product, say); the group values are copied
onto the added rows. *Span* decides the ends: each group's own first and last
date, the whole table's, or an explicit *From* / *To*. Within a group each date
may appear once — aggregate first if it doesn't. Dates are floored to the step
(a week starts on Monday), and rows with no date are kept at the end. Real rows
outside *From* and *To* are left out, and the log says how many.

Only the added rows are filled: a cell that was blank stays blank. Text is
read as dates in the flow's date order, or day first when that is ticked;
2026-04-03 is never in doubt.
"""
NODE = {
    "label": "Complete Date Range",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "date_column", "type": "columns", "label": "Date column",
     "default": "", "multi": False},
    {"name": "group_by", "type": "columns", "label": "Group by", "default": "",
     "multi": True, "placeholder": "empty = one series"},
    {"name": "step", "type": "choice", "label": "Step",
     "options": ["day", "week", "month", "quarter", "year"], "default": "day"},
    {"name": "span", "type": "choice", "label": "Span",
     "options": ["each group's own", "whole table", "explicit"],
     "default": "each group's own"},
    {"name": "start", "type": "string", "label": "From", "default": "",
     "placeholder": "explicit span only, e.g. 2026-01-01",
     "visible_when": {"span": ["explicit"]}},
    {"name": "end", "type": "string", "label": "To", "default": "",
     "placeholder": "explicit span only",
     "visible_when": {"span": ["explicit"]}},
    {"name": "fill", "type": "choice", "label": "Fill added rows with",
     "options": ["empty", "zero", "forward fill"], "default": "empty"},
    {"name": "dayfirst", "type": "bool", "label":
     "Day first, whatever the flow's order", "default": False},
]

_FREQ = {"day": "D", "week": "W-SUN", "month": "M", "quarter": "Q", "year": "Y"}



def _dates(ctx, table, col, own):
    import pandas as pd

    from flograph.core.dates import to_dates

    dates = pd.to_datetime(to_dates(table[col], col, ctx, own))
    if len(dates) and dates.isna().all():
        raise ValueError(f"column {str(col)!r} has no values that parse as "
                         "dates")
    return dates if dates.dt.tz is None else dates.dt.tz_localize(None)


def _typed(label, text, own):
    """A date typed into a setting; a month, a quarter or a year is its first
    day."""
    import re

    import pandas as pd

    from flograph.core import dates

    if text in ("today", "now"):
        return pd.Timestamp.now()
    found = dates.span(text, own)
    if found:
        return found[0].tz_localize(None)
    if re.fullmatch(r"\d{4}-?[Qq][1-4]", text):
        return pd.Period(text).start_time
    asked = own or dates.order()
    turned = dates.one(text, "month" if asked == "day" else "day")
    if turned is None:
        raise ValueError(f"{label!r} {text!r} is not a date")
    raise ValueError(f"{label!r} {text!r} can't be {asked} first, the order "
                     f"it is read in. Write it as {turned:%Y-%m-%d}")


def _zeros(ctx, column, cells, added):
    """`cells` with 0 in the added rows, if it is a column of numbers."""
    from pandas.api.types import infer_dtype, is_bool_dtype

    from flograph.core.amounts import is_number, look

    if is_number(cells) and not is_bool_dtype(cells.dtype) \
            and infer_dtype(cells, skipna=True) != "boolean":
        # In a column of Decimals a Decimal 0, to go on adding up exactly.
        one = cells.dropna().iloc[:1]
        cells = cells.copy()
        cells[added] = type(one.iloc[0])(0) if cells.dtype == object else 0
    elif look(cells).kind in ("plain", "marked", "mixed"):
        ctx.lost(f"The added rows are blank in '{column}', and not 0: it "
                 "holds its numbers as text. Put a Convert Types step in "
                 "front of this one.")
    return cells


def run(ctx, table):
    import numpy as np
    import pandas as pd

    from flograph.core.headings import find, find_all
    from flograph.core.pairing import whole_safe

    p = ctx.params
    col = p["date_column"].strip()
    if not col:
        raise ValueError("no column selected — set 'Date column'")
    col = find(table, col)
    groups = find_all(table, p["group_by"], ctx)
    if col in groups:
        raise ValueError("the date column cannot also be a group column")

    own = "day" if p.get("dayfirst") else ""
    period = _FREQ[p["step"]]

    def steps(dates):
        """Which day, week or month each date is in, counted from 1970."""
        return pd.Series(dates).dt.to_period(period).array.asi8

    dates = _dates(ctx, table, col, own)
    dated = np.flatnonzero(dates.notna())
    undated = np.flatnonzero(dates.isna())
    when = steps(dates.iloc[dated])
    if groups:
        group = table[groups].iloc[dated].reset_index(drop=True).groupby(
            groups, dropna=False, observed=True).ngroup().to_numpy()
    else:
        group = np.zeros(len(dated), dtype="int64")
    if pd.DataFrame({"group": group, "when": when}).duplicated().any():
        raise ValueError(
            f"{str(col)!r} has repeated dates within a group — aggregate to "
            "one row per date first (Group By)")

    # The first and last step of each group.
    ends = pd.Series(when).groupby(group)
    first, last = np.array(ends.min()), np.array(ends.max())
    if p["span"] == "explicit":
        lo, hi = p["start"].strip(), p["end"].strip()
        if not lo or not hi:
            raise ValueError("'explicit' span needs both 'From' and 'To'")
        first[:], last[:] = steps([_typed("From", lo, own),
                                   _typed("To", hi, own)])
    elif p["span"] == "whole table" and len(when):
        first[:], last[:] = when.min(), when.max()

    # One place for every step of every group, and the row that goes there.
    ctx.check_cancelled()
    size = np.maximum(last - first + 1, 0)
    start = np.cumsum(size) - size
    of = np.repeat(np.arange(len(size)), size)
    inside = (when >= first[group]) & (when <= last[group])
    rows = np.full(size.sum(), -1, dtype="int64")
    rows[(start[group] + when - first[group])[inside]] = dated[inside]
    stamps = pd.PeriodIndex.from_ordinals(
        first[of] + np.arange(len(of)) - start[of], freq=period).start_time

    # Then the rows without a date.
    _, one_of = np.unique(group, return_index=True)
    member = np.concatenate([dated[one_of][of], undated])
    rows = np.concatenate([rows, undated])
    of = np.concatenate([of, np.full(len(undated), -1)])
    added = rows == -1
    if added.any():
        table = whole_safe(table, skip=groups)
    source = table.reset_index(drop=True)
    out = source.reindex(rows).reset_index(drop=True)
    for at, name in enumerate(table.columns):
        if name == col:
            out.isetitem(at, pd.Series(stamps).reindex(range(len(rows))))
        elif name in groups:
            out.isetitem(at, source.iloc[:, at].take(member).array)
        elif p["fill"] == "zero" and added.any():
            out.isetitem(at, _zeros(ctx, name, out.iloc[:, at], added))
        elif p["fill"] == "forward fill" and added.any():
            # Only the added rows: a blank that was there stays one.
            cells = out.iloc[:, at]
            out.isetitem(at, cells.where(~added, cells.groupby(of).ffill()))
    ctx.log(f"{int(added.sum())} row(s) added; {len(out)} total")
    if not inside.all():
        ctx.log(f"{int((~inside).sum()):,} of {len(dates):,} rows have a date "
                "outside 'From' and 'To' and were left out")
    return out
