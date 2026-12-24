"""Window Function

SQL window semantics as one node: partition the rows, order them, and add a
column computed over each partition without collapsing it — the thing you'd
write `OVER (PARTITION BY ... ORDER BY ...)` for.

Pick a **function**:

    row_number   rank      dense_rank    percent_rank    ntile
    lag          lead      cumsum        cummax          cummin
    running_avg  pct_of_partition        rolling_mean    rolling_sum

`row_number` / `rank` / `dense_rank` / `percent_rank` / `ntile` need only an
order; `lag` / `lead` / `cumsum` / the rolling and pct ones need a **value
column** too. `N` comes from the **Parameter** field (lag/lead offset, ntile
bucket count, or rolling window size).

As in SQL, rows share a rank only when they agree in every *Order by*
column, `percent_rank` runs from 0 for the first row to 1, and the first
buckets of `ntile` take the rows left over. Rows with nothing in a
*Partition by* column are a partition of their own; a row with nothing in
the first *Order by* column has no rank. Numbers held as text stop the step
where they would be added up, or compared or put in order wrongly, also with
a few words (TBC) among them; the rolling ones and `running_avg` read them if
they are plain digits. With a code such as 10A among them, they are put in
order by the alphabet, and the step says so. Dates
held as text go by time, and stay as they were written. A few cells that are
no dates (TBC) come after them as blanks do, and the step says so.

The output column is named after the function unless you set **Output
column**. Rows come back in their original order.
"""
NODE = {
    "label": "Window Function",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "function", "type": "choice", "label": "Function",
     "options": [
         "row_number", "rank", "dense_rank", "percent_rank", "ntile",
         "lag", "lead", "cumsum", "cummax", "cummin",
         "running_avg", "pct_of_partition", "rolling_mean", "rolling_sum",
     ], "default": "row_number"},
    {"name": "partition_by", "type": "columns", "label": "Partition by",
     "default": "", "placeholder": "empty = whole table is one partition"},
    {"name": "order_by", "type": "columns", "label": "Order by",
     "default": "", "placeholder": "comma separated"},
    {"name": "descending", "type": "bool", "label": "Order descending",
     "default": False},
    {"name": "value_column", "type": "columns", "label": "Value column",
     "default": "", "multi": False,
     "placeholder": "for lag/lead/cumsum/rolling/pct"},
    {"name": "param_n", "type": "int", "label": "Parameter (N)",
     "default": 1, "min": 1, "max": 100000},
    {"name": "output_column", "type": "string", "label": "Output column",
     "default": "", "placeholder": "empty = name after the function"},
]

_NEEDS_VALUE = {"lag", "lead", "cumsum", "cummax", "cummin", "running_avg",
                "pct_of_partition", "rolling_mean", "rolling_sum"}
_NEEDS_ORDER = {"row_number", "rank", "dense_rank", "percent_rank", "ntile",
                "lag", "lead"}
_RANKS = {"rank": "rank", "dense_rank": "dense", "percent_rank": "percent"}
# How core.amounts is asked for the value column, by function.
_AMOUNTS = {"cumsum": "running", "cummax": "max", "cummin": "min",
            "pct_of_partition": "share", "running_avg": "mean",
            "rolling_mean": "mean", "rolling_sum": "running"}


def _so_far(cells, column, fn, key, ctx):
    """The largest or smallest up to each row of a column that isn't numbers:
    dates held as text by time, and words by the alphabet."""
    import pandas as pd

    from flograph.core.dates import as_time

    times, dtype = as_time(cells, column, ctx), cells.dtype
    if not getattr(dtype, "ordered", False):
        cells = cells.astype(object)
    by, cells = (cells if times is None else times).dropna(), \
        cells.astype(object)
    try:
        each = cells.loc[by.sort_values(kind="stable").index].unique()
    except TypeError:
        raise ValueError(
            f"{column}: numbers and words side by side have no order "
            f"together. Convert the column first with Convert Types.") from None
    place = cells.map({cell: at for at, cell in enumerate(each)}).astype(float)
    place = place if key is None else place.groupby(key, sort=False)
    return getattr(place, fn)().map(dict(enumerate(each))).astype(dtype)


def run(ctx, table):
    import pandas as pd

    from flograph.core.amounts import amounts, is_number, rows_in_order
    from flograph.core.headings import find, find_all
    from flograph.core.ranks import group_key, places, tiles

    p = ctx.params
    fn = p["function"]
    value = p.get("value_column") or ""
    n = max(1, int(p.get("param_n", 1) or 1))
    out_name = (p.get("output_column") or "").strip() or fn

    part = find_all(table, p.get("partition_by"), ctx)
    order = find_all(table, p.get("order_by"), ctx)
    if fn in _NEEDS_VALUE and not value.strip():
        raise ValueError(f"{fn} needs a value column — set 'Value column'")
    if fn in _NEEDS_ORDER and not order:
        raise ValueError(f"{fn} needs an order — set 'Order by'")
    if fn == "pct_of_partition":
        order = []                  # a share is the same in any order

    # Rows are known by their position until the end.
    result = table.reset_index(drop=True)
    # One number per partition, so that blanks are one too.
    key = group_key(result, part) if part else None
    work = rows_in_order(result, order, p.get("descending", False), ctx,
                         within=key) if order else result[[]]
    key = None if key is None else key.loc[work.index]
    everyone = pd.Series(0, index=work.index) if key is None else key

    if fn in _NEEDS_VALUE:
        value = find(table, value)
        values = result[value].loc[work.index]
        if fn in _AMOUNTS:
            values = amounts(
                values, value, _AMOUNTS[fn], ctx,
                plain=fn in ("running_avg", "rolling_mean", "rolling_sum"),
                work=lambda cells: getattr(cells if key is None else
                                           cells.groupby(key, sort=False),
                                           fn)())
            if values.dtype == object and is_number(values):
                values = pd.to_numeric(values)
            if fn.startswith("r") and not is_number(values):
                raise ValueError(f"'{value}' doesn't hold numbers, so it "
                                 f"can't be averaged or added up")
        gv = values if key is None else values.groupby(key, sort=False)

    by_place = fn in ("cummax", "cummin") and not is_number(values) \
        and values.dtype.kind not in "mM"

    if fn == "row_number":
        res = work.groupby(everyone, sort=False).cumcount() + 1
    elif fn in _RANKS:
        res = places(work, list(work.columns), everyone, _RANKS[fn])
    elif fn == "ntile":
        rows = work.groupby(everyone, sort=False)
        res = tiles(rows.cumcount(), everyone.map(rows.size()), n)
    elif fn == "lag":
        res = gv.shift(n)
    elif fn == "lead":
        res = gv.shift(-n)
    elif by_place:
        res = _so_far(values, value, fn, key,
                      None if value in order else ctx)    # said already
    elif fn in ("cumsum", "cummax", "cummin"):
        res = getattr(gv, fn)()
    elif fn == "running_avg":
        res = gv.expanding().mean()
    elif fn == "pct_of_partition":
        res = values / (values.sum() if key is None else gv.transform("sum"))
    elif fn in ("rolling_mean", "rolling_sum"):
        rolling = gv.rolling(n, min_periods=1)
        res = rolling.mean() if fn == "rolling_mean" else rolling.sum()
    else:  # pragma: no cover - guarded by the choice widget
        raise ValueError(f"unknown function {fn!r}")
    if res.index.nlevels > 1:       # rolling puts the partition in front
        res = res.reset_index(level=0, drop=True)

    result[out_name] = res          # by position, so back in the first order
    ctx.log(f"{fn} → {out_name!r} over "
            f"{'/'.join(map(str, part)) if part else 'whole table'}")
    return result
