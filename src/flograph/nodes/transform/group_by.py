"""Group By

One row for each group. Results says what to work out, a line to each:

    Revenue = sum of amount
    Orders = rows
    Average price = mean of unit price
    Customers = distinct count of customer
    First order = min of day

`name = calculation of column`. The calculations are sum, mean, median, min,
max, std, count, distinct count, first and last, and rows, which takes no
column. *count* is the cells with something in them; for all rows, blanks
included, use *rows*. *first* and *last* go by the order of the rows and pass
over blank cells. The column is all that follows "of" and needs no quotes.
A name or a heading with an = in it goes in backticks. Lines that start with #
are notes.

With Results empty, one **Aggregation** is applied to all the **Value
columns**, or to every column of numbers if that is empty too. A column listed
in both boxes comes out twice, the second time as `region_count`.

Rows with nothing in a group-by column are a group of their own.

Amounts held as text are not added up. The step stops, and offers to put
Convert Types in front. With Results and Value columns both empty they are
left out, and the log names them. Min and max stop too where the alphabet has
it wrong (95 above 320), but not for years, codes (1002, 1002A) and other text
it has right. Of names they go by the alphabet, and of dates held as text by
time: a cell that is no date (TBC) is left out, and said. With one Aggregation
and every row a group by itself, text goes through as it is.
"""
NODE = {
    "label": "Group By",
    "category": "Transform",
    "version": "1.2",
    "inputs": [("table", "dataframe")],
    "outputs": [("aggregated", "dataframe")],
}
PARAMS = [
    {"name": "by", "type": "columns", "label": "Group by",
     "default": "", "placeholder": "comma separated"},
    {"name": "results", "type": "text", "label": "Results",
     "default": "", "wizard": "results", "insert_columns": "inline",
     "placeholder": "Revenue = sum of amount\nOrders = rows\n"
                    "Customers = distinct count of customer"},
    # for one calculation: they stand aside while Results has text
    {"name": "agg", "type": "choice", "label": "Aggregation",
     "options": ["sum", "mean", "median", "min", "max", "count", "std"],
     "default": "sum", "visible_when": {"results": ""}},
    {"name": "values", "type": "columns", "label": "Value columns",
     "default": "", "placeholder": "empty = all numeric",
     "visible_when": {"results": ""}},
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


def _one(ctx, table, by):
    """One Aggregation of all the Value columns: the table, and what to work
    out as `worked_out` takes it."""
    from flograph.core.amounts import is_number, ready

    agg, values = ctx.params["agg"], _values(ctx, table, by)
    # By position, as two columns may have the same heading.
    places = [at for label in values
              for at, name in enumerate(table.columns) if name == label]
    as_is = [at for at in places if not is_number(table.iloc[:, at])
             and table.dtypes.iloc[at].kind != "m"
             and table.iloc[:, at].notna().any()]
    if as_is and (agg not in ("sum", "min", "max")
                  or table.duplicated(by).any()):
        as_is = []          # else nothing is added up: they stay as they are
    table = ready(table, [table.columns[at] for at in places
                          if at not in as_is], agg, by, ctx)
    return table, [(f"{name}_{agg}" if name in by else name,
                    "first" if at in as_is else agg, name, table.iloc[:, at])
                   for at in places for name in [table.columns[at]]]


def run(ctx, table):
    from flograph.core.headings import find_all
    from flograph.core.summarise import one_blank, wanted, worked_out

    by = find_all(table, ctx.params["by"], ctx)
    if not by:
        raise ValueError("no group-by columns listed")
    table, results = one_blank(table, by), ctx.params.get("results") or ""
    if results.strip():
        results = wanted(table, results, by, ctx)
    else:
        table, results = _one(ctx, table, by)
    grouped = worked_out(table, by, results, ctx)
    ctx.log(f"{len(table)} rows -> {len(grouped)} groups")
    return grouped
