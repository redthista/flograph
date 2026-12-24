"""Period Comparison

Add columns that compare a measure against a previous period — last
month's revenue next to this month's, the same quarter a year ago, the
year before — with the absolute delta and the change as a ratio
(0.12 = up 12%).

Pick the **Date column**, the **Measure** and the period it repeats over;
rows are aligned by that period and any **Group by** columns, so each
product line compares against its own history, never a neighbour's. Rows
are aggregated to the period first — **Aggregation** sums by default,
which is right for revenue; choose *mean* or another when the table
already holds one value per period or the measure is a rate — and the
comparison columns come back on every original row.

The new columns are named `{measure}_previous`, `{measure}_delta` and
`{measure}_pct`. The first period of a series has nothing to compare
against, so its three columns are missing there.

Rows with nothing in a **Group by** column are compared with each other, as
one group. Text is read as dates in the flow's date order. Months without a
year (Jan, Feb) are taken as those of one year, where each stands once. A date
that can't be read stops the step, and so do amounts held as text.
"""
NODE = {
    "label": "Period Comparison",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "date_column", "type": "columns", "label": "Date column",
     "default": "", "multi": False},
    {"name": "measure", "type": "columns", "label": "Measure",
     "default": "", "multi": False},
    {"name": "group_by", "type": "columns", "label": "Group by",
     "default": "", "placeholder": "empty = compare the whole table"},
    {"name": "period", "type": "choice", "label": "Period",
     "options": ["month", "quarter", "year"], "default": "month"},
    {"name": "basis", "type": "choice", "label": "Compare with",
     "options": ["previous period", "same period last year"],
     "default": "previous period"},
    {"name": "agg", "type": "choice", "label": "Aggregation",
     "options": ["sum", "mean", "median", "min", "max", "first", "last"],
     "default": "sum"},
]

_AGGS = ("sum", "mean", "median", "min", "max", "first", "last")
#: How many periods make a year.
_A_YEAR = {"month": 12, "quarter": 4, "year": 1}


def _dates(ctx, table, column):
    """The dates of a column, and what it holds where that has no year."""
    from types import SimpleNamespace

    from flograph.core.dates import to_dates, without_year
    from flograph.core.losses import blanked, examples, mark, showing

    kind, dates = without_year(table[column]) or ("", None)
    if kind in ("", "time"):
        kind, dates = "", to_dates(table[column], column,
                                   SimpleNamespace(log=ctx.log))
    bad = int(dates.isna().sum())
    if bad == len(dates) and bad:
        raise ValueError(f"column {str(column)!r} has no values that parse "
                         "as dates")
    if bad:
        such = examples(blanked(table[column], dates))
        raise showing(f"column {str(column)!r} has {bad} row(s) that don't "
                      f"parse as dates{such and ', such as ' + mark(such)} — "
                      "fix or drop them first")
    return dates, kind


def _one_year(ctx, column, cells, months, group, enough):
    """Let Jan, Feb, Mar through as the months of one year, or say that the
    year is missing: where a month stands twice, after Dec comes Jan, or a
    year is what is asked for (not `enough`)."""
    import pandas as pd

    from flograph.core.losses import mark, showing

    work = pd.DataFrame({"group": group, "month": months.to_numpy()})
    before = work.groupby("group")["month"].shift()
    if not enough or work.duplicated().any() or (
            (before == 12) & (work["month"] == 1)).any():
        example = str(cells.iloc[0]).strip()
        raise showing(f"column {str(column)!r} has no years, such as "
                      f"{mark(repr(example))}, so which comes before is not "
                      f"known. Write the year as well, as in "
                      f"'{mark(example)} 2026'")
    ctx.log(f"{str(column)!r} has no years, so its months are taken as those "
            f"of one year")


def _amounts(table, column, agg):
    """The measure as numbers. It is always subtracted, so text stops, even
    for first and last."""
    from pandas.api.types import is_bool_dtype

    from flograph.core.amounts import NotNumbers, amounts, is_number
    from flograph.core.losses import examples, mark, showing

    cells = table[column]
    try:
        values = amounts(cells, column,
                         agg if agg in ("sum", "mean", "median") else "range")
        good = is_number(values) or not values.notna().any()
    except NotNumbers as exc:
        if exc.look.kind not in ("words", "numbers"):       # numbers: dates
            raise
        good = False
    if not good:
        raise showing(f"measure column {str(column)!r} is not numeric, "
                      f"such as {mark(examples(cells.dropna()))} — pick a "
                      "column of numbers")
    if is_bool_dtype(values.dtype):
        return values.astype("Int64" if values.isna().any() else "int64")
    return values


def run(ctx, table):
    import pandas as pd

    from flograph.core.headings import find, find_all
    from flograph.core.pairing import whole_safe
    from flograph.core.ranks import group_key

    p = ctx.params
    date_col = (p.get("date_column") or "").strip()
    measure = (p.get("measure") or "").strip()
    period = p["period"]
    basis = p.get("basis", "previous period")
    agg = p.get("agg", "sum")

    for label, name in (("Date column", date_col), ("Measure", measure)):
        if not name:
            raise ValueError(f"no {label.lower()} selected — set {label!r}")
    date_label, value_label = find(table, date_col), find(table, measure)
    groups = find_all(table, p.get("group_by"), ctx)
    if date_label in groups or value_label in groups:
        raise ValueError(
            "'Date column' and 'Measure' must not be 'Group by' columns")
    if agg not in _AGGS:
        raise ValueError(f"unknown aggregation {agg!r}")

    dates, bare = _dates(ctx, table, date_label)
    # Each period as a number, one more than the one before it.
    when = dates.dt.year.astype("int64")
    if period == "month":
        when = when * 12 + dates.dt.month
    elif period == "quarter":
        when = when * 4 + dates.dt.quarter
    back = 1 if basis == "previous period" else _A_YEAR[period]

    work = pd.DataFrame({
        "group": group_key(table[groups].reset_index(drop=True),
                           groups).to_numpy() if groups else 0,
        "when": when.to_numpy(dtype="int64"),
        "value": _amounts(table, value_label, agg).array})
    if bare:
        _one_year(ctx, date_label, table[date_label], dates.dt.month,
                  work["group"], bare == "month" and back == 1
                  and period != "year")
    each = work.groupby(["group", "when"])["value"].agg(agg)
    if each.dtype.kind == "O":          # Decimals: added up exactly, then
        each = each.astype("float64")   # divided as any other number
    each = whole_safe(each.to_frame())["value"]

    this = each.reindex(pd.MultiIndex.from_frame(work[["group", "when"]]))
    prev = each.reindex(pd.MultiIndex.from_arrays(
        [work["group"], work["when"] - back]))
    this, prev = this.reset_index(drop=True), prev.reset_index(drop=True)
    delta = this - prev
    pct = (delta / prev).where(prev.notna() & (prev != 0))

    prev_name = f"{measure}_previous"
    delta_name = f"{measure}_delta"
    pct_name = f"{measure}_pct"
    result = table.copy(deep=False)
    result[prev_name] = prev.array
    result[delta_name] = delta.array
    result[pct_name] = pct.array
    ctx.log(f"{measure!r} {basis} by {period}"
            + (f", per {'/'.join(map(str, groups))}" if groups else "")
            + f" → {prev_name}, {delta_name}, {pct_name}")
    return result
