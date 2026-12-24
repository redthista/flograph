"""Explode List Column

Turn one row with a list-valued cell into several rows, one per element —
pandas `explode`, and the "Expand to New Rows" you reach for after a JSON
read leaves a column full of arrays. `tags = ["a", "b", "c"]` on one row
becomes three rows, `a` / `b` / `c`, with every other column repeated.

If the cell holds a delimited string rather than a real list, set *Split
strings on* to a delimiter and it's split first. Empty lists become one row
with a blank (or are dropped, with *Drop empty*). A whole number is split as
it is written, 1001 and not 1001.0.
"""
NODE = {
    "label": "Explode List Column",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "column", "type": "columns", "label": "Column", "default": "",
     "multi": False},
    {"name": "split_on", "type": "string", "label": "Split strings on",
     "default": "", "placeholder": "e.g. , or ; — leave empty for real lists"},
    {"name": "drop_empty", "type": "bool", "label": "Drop empty",
     "default": False},
    {"name": "reset_index", "type": "bool", "label": "Renumber rows",
     "default": True},
]


def run(ctx, table):
    import pandas as pd

    from flograph.core import headings

    p = ctx.params
    if not p["column"].strip():
        raise ValueError("no column selected — set 'Column'")
    col = headings.find(table, p["column"])
    at = table.columns.get_loc(col)
    cells = table.iloc[:, at].reset_index(drop=True)
    sep = p["split_on"]

    if sep:
        def to_list(v):
            if pd.api.types.is_list_like(v) and not isinstance(v, dict):
                return list(v)
            if not isinstance(v, dict) and pd.isna(v):
                return []
            if isinstance(v, float) and v.is_integer():
                v = int(v)
            return str(v).split(sep)
        cells = cells.astype(object).map(to_list)

    # The column by itself, and then the rows it came from beside it: another
    # heading may be there twice.
    pieces = cells.explode()
    exploded = table.iloc[pieces.index]
    exploded.isetitem(at, pieces.set_axis(exploded.index))

    if p["drop_empty"]:
        exploded = exploded[pieces.notna().to_numpy()]
    if p["reset_index"]:
        exploded = exploded.reset_index(drop=True)

    ctx.log(f"exploded {headings.reads(col)!r}: {len(table)} → {len(exploded)} rows")
    return exploded
