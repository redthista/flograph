"""Crosstab

A two-way frequency matrix from two category columns — rows on one side,
columns on the other, a count in every cell. The device × browser grid or
product × region matrix you'd hand-build as a Pivot with two aggregations,
as one step. The result is an ordinary table with the row names in its
first column, so it feeds Group By, a chart, or Write Excel like anything
else.

Counts by default; give a **Values** column to aggregate it instead, with
the **Aggregation** to apply. **Normalise** rescales the cells to shares
of the row, column, or whole table. **Fill value** goes into cells with no
rows behind them; **Row and column totals** adds a Total row and column
(labelled by **Total label**). Categories keep the order they first appear
in the table unless **Order** is set to sorted. Rows without a category are
left out, and the log says how many; **Keep missing** gives them a row or
column of their own, the last one.
"""
NODE = {
    "label": "Crosstab",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "rows", "type": "columns", "label": "Rows", "default": "",
     "multi": False},
    {"name": "cols", "type": "columns", "label": "Columns", "default": "",
     "multi": False},
    {"name": "values", "type": "columns", "label": "Values", "default": "",
     "multi": False, "placeholder": "empty = count the rows"},
    {"name": "agg", "type": "choice", "label": "Aggregation",
     "options": ["sum", "mean", "median", "min", "max", "first", "last"],
     "default": "sum"},
    {"name": "normalize", "type": "choice", "label": "Normalise",
     "options": ["none", "rows", "columns", "all"], "default": "none"},
    {"name": "fill_value", "type": "string", "label": "Fill value",
     "default": "", "placeholder": "empty = leave blank"},
    {"name": "keep_missing", "type": "bool", "label": "Keep missing",
     "default": False},
    {"name": "margins", "type": "bool", "label": "Row and column totals",
     "default": False},
    {"name": "margins_name", "type": "string", "label": "Total label",
     "default": "Total"},
    {"name": "order", "type": "choice", "label": "Order",
     "options": ["as seen", "sorted"], "default": "as seen"},
]


def _number(text):
    """The Fill value box: 0 is a number, and a whole one stays whole."""
    for kind in (int, float):
        try:
            return kind(text)
        except ValueError:
            pass
    return text or None


def _shares(cells, how, margins):
    """`cells`, whose last row and column are the totals, as shares of each
    row, each column, or the whole table. The totals become the share each
    row or column has of all of it. A label without one amount has no share,
    and stays blank."""
    inner = cells.iloc[:-1, :-1]
    down, across = cells.iloc[-1, :-1], cells.iloc[:-1, -1]
    if how == "rows":
        out = inner.div(inner.sum(axis=1), axis=0)
    else:
        out = inner / (inner.sum() if how == "columns" else inner.sum().sum())
    if margins and how != "rows":
        out[cells.columns[-1]] = across / across.sum()
    if margins and how != "columns":
        out.loc[len(out)] = down / down.sum()
        if how == "all":
            out.iloc[-1, -1] = 1.0
    out = out.fillna(0)
    out[down.index[down.isna()]] = float("nan")
    out.loc[across.index[across.isna()]] = float("nan")
    return out


def run(ctx, table):
    import pandas as pd

    from flograph.core.amounts import amounts
    from flograph.core.headings import find
    from flograph.core.matrix import pivot

    p = ctx.params
    rows, cols, values = (p.get(name) or "" for name in
                          ("rows", "cols", "values"))
    if not rows.strip():
        raise ValueError("no row column selected — set 'Rows'")
    if not cols.strip():
        raise ValueError("no column column selected — set 'Columns'")
    rows, cols = find(table, rows), find(table, cols)
    values = find(table, values) if values.strip() else None
    if values is not None and values in (rows, cols):
        raise ValueError(
            "'Values' must be a different column from Rows and Columns")

    held, by_sort = table[rows].dtype, p.get("order") == "sorted"
    if not by_sort:
        # sorted all the same, but as they are first seen in the whole table
        table = table.copy(deep=False)
        for name in (rows, cols):
            seen = table[name].dropna().unique()
            table[name] = pd.Categorical(table[name], list(seen), ordered=True)
    if not p.get("keep_missing", False):
        gone = (table[rows].isna() | table[cols].isna()).to_numpy()
        if gone.any():
            table, n = table[~gone], int(gone.sum())
            ctx.log(f"left out {n:,} row{'s' * (n > 1)} with no {rows} or no "
                    f"{cols}; tick Keep missing to show "
                    f"{'them' if n > 1 else 'it'}")

    counting, share = values is None, p.get("normalize") or "none"
    if not len(table):
        share = "none"
    margins, agg = bool(p.get("margins", False)), p.get("agg") or "sum"
    if counting:
        values, agg = "\x00one", "sum"
        table = table.assign(**{values: 1})
    elif share != "none":
        table = table.copy(deep=False)
        table[values] = amounts(table[values], values, "share")
    plain = share == "none"
    out = pivot(
        table, [rows], [cols], [values], agg, "sorted",
        fill=_number((p.get("fill_value") or "").strip())
        if plain and not counting else None,
        totals="rows + columns" if margins or not plain else "off",
        total_label=p.get("margins_name") or "Total", ctx=ctx)
    names, cells = out.iloc[:, 0], out.iloc[:, 1:].copy()
    if names.dtype == "category":
        names = names.astype(held)
    if counting:
        cells = cells.fillna(0).astype("int64")
    if not plain:
        cells = _shares(cells, share, margins)
        names = names.iloc[:len(cells)]
    ctx.log(f"{rows!r} × {cols!r} → a {len(cells)}×{cells.shape[1]} table"
            + (" (counts)" if counting else f" of {values!r} {agg}"))
    cells.insert(0, rows, names)
    # The names stay on the rows as well, for a chart without an X and for
    # code that looks a row up by its name.
    cells.index = pd.Index(names).rename(None)
    return cells
