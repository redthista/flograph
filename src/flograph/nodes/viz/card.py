"""Card

A Power BI-style KPI card: aggregates one column of the incoming table down
to a single value (sum, average, count, …) and shows it big on the canvas.
The raw value is also emitted on the "value" port so it can feed further
logic. Use "Format" for a Python format spec (e.g. ",.2f" or ".1%"); leave
"Label" blank to caption the card with "<Aggregation> of <column>".

Amounts held as text are not added up: the step stops, and offers to put
Convert Types in front. Min and Max stop too where the alphabet has it wrong
(95 above 320), but not for years, codes (1002, 1002A) and other text it has
right. Of names they go by the alphabet, and of dates held as text by time: a
cell that is no date (TBC) is left out, and said.
"""
NODE = {
    "label": "Card",
    "category": "Viz",
    "version": "1.1",
    "card": "kpi",
    "inputs": [("table", "dataframe")],
    "outputs": [("value", "any")],
}
PARAMS = [
    {"name": "column", "type": "columns", "label": "Column",
     "default": "", "multi": False},
    {"name": "aggregation", "type": "choice", "label": "Aggregation",
     "options": ["Sum", "Average", "Median", "Min", "Max",
                 "Count", "Distinct count", "First", "Last"],
     "default": "Sum"},
    {"name": "label", "type": "string", "label": "Label",
     "default": "", "placeholder": "Caption under the value"},
    {"name": "format", "type": "string", "label": "Format",
     "default": "", "placeholder": "Python format spec, e.g. ,.2f"},
    {"name": "width", "type": "int", "label": "Width",
     "default": 220, "min": 140, "max": 1600, "cosmetic": True},
    {"name": "height", "type": "int", "label": "Height",
     "default": 120, "min": 80, "max": 1000, "cosmetic": True},
]


def _worked_out(col, column, method, ctx):
    import pandas as pd

    from flograph.core.amounts import amounts
    from flograph.core.dates import as_time

    col = amounts(col, column, method, ctx,
                  work=lambda cells: getattr(cells, method)())
    if method in ("min", "max"):
        times = as_time(col, column, ctx)
        if times is not None:
            return col.iloc[getattr(times.reset_index(drop=True),
                                    f"idx{method}")()]
        if col.dtype == object or (isinstance(col.dtype, pd.CategoricalDtype)
                                   and not col.dtype.ordered):
            col = col.dropna().astype(object)   # a blank has no place in it
    return getattr(col, method)()


def run(ctx, table):
    from flograph.core.headings import find

    column = str(ctx.params.get("column", ""))
    if not column.strip():
        raise ValueError(
            "no column selected — set 'Column' in the node's properties")
    column = find(table, column)
    col = table[column]
    aggregation = ctx.params.get("aggregation", "Sum")
    if aggregation == "Count":
        value = int(col.count())  # non-null count, like Power BI
    elif aggregation == "Distinct count":
        value = int(col.nunique())
    elif aggregation in ("First", "Last"):
        value = (col.iloc[0 if aggregation == "First" else -1] if len(col)
                 else None)
    else:
        method = {"Sum": "sum", "Average": "mean", "Median": "median",
                  "Min": "min", "Max": "max"}[aggregation]
        try:
            value = _worked_out(col, column, method, ctx)
        except TypeError:
            from flograph.core.losses import mark, showing

            raise showing(
                f"{aggregation} can't work with what '{column}' holds, such as "
                f"'{mark(col.dropna().iloc[0])}'. Choose Count, Distinct count, "
                f"First or Last, or convert the column first with Convert "
                f"Types.") from None
    if hasattr(value, "item"):  # numpy scalar -> plain Python
        value = value.item()
    ctx.log(f"{aggregation}({column}) = {value!r}" if len(table)
            else "The table has no rows")
    return {"value": value}
