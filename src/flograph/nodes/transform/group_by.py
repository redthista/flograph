"""Group By

Group rows and aggregate: one aggregation applied to the chosen value
columns (or all numeric columns if left empty).

Rows with nothing in a group-by column are a group of their own. A column
listed in both boxes comes out twice, the second time as `region_count`.

Amounts held as text are not added up. The step stops, and offers to put
Convert Types in front; with **Value columns** empty they are left out, and
the log names them. Min and max stop too where the alphabet has it wrong (95
above 320), but not for years, codes (1002, 1002A) and other text it has
right. Of names they go by the alphabet, and of dates held as text by time: a
cell that is no date (TBC) is left out, and said. Where every row is a group
by itself, text goes through as it is.
"""
NODE = {
    "label": "Group By",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("aggregated", "dataframe")],
}
PARAMS = [
    {"name": "by", "type": "columns", "label": "Group by",
     "default": "", "placeholder": "comma separated"},
    {"name": "agg", "type": "choice", "label": "Aggregation",
     "options": ["sum", "mean", "median", "min", "max", "count", "std"],
     "default": "sum"},
    {"name": "values", "type": "columns", "label": "Value columns",
     "default": "", "placeholder": "empty = all numeric"},
]


def _values(ctx, table, by):
    """The columns to work out: the ones named, or those with numbers."""
    from flograph.core.amounts import amounts, look, value_columns
    from flograph.core.headings import find_all

    values = find_all(table, ctx.params["values"], ctx, each=True) \
        or list(dict.fromkeys(value_columns(
            table.select_dtypes(exclude="timedelta"), by, ctx, flags=True)))
    if values:
        return values
    others = [c for c in dict.fromkeys(table.columns) if c not in by]
    if not len(table):      # with no rows nothing says which are numbers
        return others
    for at, name in enumerate(table.columns):
        if name in others and look(table.iloc[:, at]).kind in (
                "plain", "marked", "mixed"):
            amounts(table.iloc[:, at], name, "sum")     # stops, with the fix
    raise ValueError("There are no columns of numbers. Choose Value columns, "
                     "and count, min or max if they hold text.")


def _in_order(cells, label, ctx):
    """Text as categories in order, which pandas can take the largest of:
    dates by time, and anything else by the alphabet."""
    import pandas as pd

    from flograph.core.dates import as_time

    times = as_time(cells, label, ctx)
    if times is not None:
        cells = cells.where(times.notna())
    elif cells.dtype == "category":
        cells = cells.astype(object)
    elif cells.dtype != object:
        return cells
    each = pd.DataFrame({"cell": cells, "by": cells if times is None
                         else times}).dropna().drop_duplicates("cell")
    try:
        each = each.sort_values("by", kind="stable")["cell"].tolist()
    except TypeError:
        raise ValueError(
            f"'{label}' holds different kinds of values side by side, such as "
            f"numbers and words, so it has no smallest or largest. Convert "
            f"it first with Convert Types.") from None
    return pd.Series(pd.Categorical(cells, each, ordered=True),
                     index=cells.index)


def run(ctx, table):
    from flograph.core.amounts import is_number, ready
    from flograph.core.headings import find_all
    from flograph.core.pairing import blank

    by = find_all(table, ctx.params["by"], ctx)
    if not by:
        raise ValueError("no group-by columns listed")
    agg = ctx.params["agg"]
    values = _values(ctx, table, by)

    table = table.reset_index(drop=True)    # row numbers may have a name
    for label in by:
        gone = blank(table[label])
        if table[label][gone].nunique(dropna=False) > 1:
            table[label] = table[label].mask(gone)      # "" and nothing at all

    # By position, as two columns may have the same heading.
    places = [at for label in values
              for at, name in enumerate(table.columns) if name == label]
    others = [at for at in places if not is_number(table.iloc[:, at])
              and table.dtypes.iloc[at].kind != "m"
              and table.iloc[:, at].notna().any()]
    how, held = dict.fromkeys(range(len(places)), agg), {}
    alone = others and agg in ("sum", "min", "max") \
        and not table.duplicated(by).any()
    if alone:       # nothing is added up: they stay as they are
        how.update({places.index(at): "first" for at in others})
    table = ready(table, [table.columns[at] for at in places
                          if not alone or at not in others], agg, by, ctx)
    cells = table.iloc[:, places].set_axis(range(len(places)), axis=1)
    for at in cells if others and not alone and agg in ("min", "max") else ():
        dtype = cells[at].dtype
        if not is_number(cells[at]) and dtype.kind not in "mM" \
                and not getattr(dtype, "ordered", False):
            cells.isetitem(at, _in_order(
                cells[at], table.columns[places[at]], ctx))
            held[at] = dtype
    try:
        grouped = cells.groupby([table[label] for label in by], dropna=False,
                                observed=True).agg(how if alone else agg)
    except (TypeError, NotImplementedError):
        if not others:
            raise
        raise ValueError(
            f"The {agg} can't be worked out for what "
            f"{' and '.join(str(table.columns[at]) for at in others)} "
            f"holds. Choose count, or other Value columns.") from None
    for at, dtype in held.items():
        grouped[at] = grouped[at].astype(dtype)
    grouped.columns = [f"{name}_{agg}" if name in by else name
                       for name in table.columns[places]]
    grouped = grouped.reset_index()
    ctx.log(f"{len(table)} rows -> {len(grouped)} groups")
    return grouped
