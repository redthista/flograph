"""Correlation Matrix

How strongly each number column moves with every other one, as a coloured
grid and as a table — the first look before choosing what to feed a model.
+1 is "rise together", −1 is "one rises as the other falls", 0 is no
straight-line link at all.

**Method**: *pearson* measures a straight-line link; *spearman* only asks
whether the order agrees, so it suits skewed numbers and ranks; *kendall*
is spearman's more cautious cousin for small tables.

Leave **Columns** empty to use every number column. **matrix** is the same
numbers as a table, one row per column, for sorting or a Show Table.

A column you name may hold its numbers as text if they are plain digits; one
written £1,250 or 12% needs Convert Types in front.
"""
NODE = {
    "label": "Correlation Matrix",
    "category": "ML",
    "version": "1.1",
    # an interactive Plotly chart: hover a cell for its pair and value
    "card": "webview",
    "inputs": [("table", "dataframe")],
    "outputs": [("figure", "object"), ("matrix", "dataframe")],
}
PARAMS = [
    {"name": "method", "type": "choice", "label": "Method",
     "options": ["pearson", "spearman", "kendall"], "default": "pearson"},
    {"name": "columns", "type": "columns", "label": "Columns",
     "default": "", "placeholder": "empty = every number column"},
    {"name": "colormap", "type": "choice", "label": "Colours",
     "options": ["RdBu_r", "Tealrose", "PiYG", "BrBG", "Viridis"],
     "default": "RdBu_r"},
    {"name": "annotate", "type": "bool", "label": "Write the numbers",
     "default": True},
    {"name": "title", "type": "string", "label": "Title", "default": ""},
    {"name": "width", "type": "int", "label": "Width",
     "default": 420, "min": 260, "max": 4000, "cosmetic": True},
    {"name": "height", "type": "int", "label": "Height",
     "default": 380, "min": 200, "max": 4000, "cosmetic": True},
    {"name": "scale", "type": "int", "label": "Scale %",
     "default": 100, "min": 25, "max": 400, "cosmetic": True},
]


def _called(columns):
    """Headings as text: as they read, or as they are where two read alike."""
    from flograph.core.headings import heading_text, reads

    names = list(map(reads, columns))
    return names if len(set(names)) == len(names) else \
        list(map(heading_text, columns))


def run(ctx, table):
    import numpy as np
    import pandas as pd

    from flograph.core import mlkit
    from flograph.core.amounts import amounts, look, value_columns
    from flograph.core.headings import find_all

    p = ctx.params
    named = find_all(table, p["columns"], ctx)
    frame = table[named] if named else table.loc[
        :, table.columns.isin(value_columns(table, ctx=ctx))]

    each, others = [], []
    for column, cells in frame.items():
        values = cells
        if look(cells).kind != "words":
            values = amounts(cells, column, "fit", ctx, plain=True)
        values = pd.to_numeric(values, errors="coerce") \
            .where(cells.notna()).astype(float)
        if values.notna().any() or not len(table):
            each.append((column, values))
        elif cells.notna().any():
            others.append(str(column))
    if others:
        ctx.lost(f"Not in the matrix, as there are no numbers in them: "
                 f"{', '.join(others)}.")
    if len(each) < 2 and len(table):
        raise ValueError("need at least two number columns to correlate")
    names = _called([column for column, _ in each])
    frame = pd.DataFrame({at: values for at, (_, values) in enumerate(each)},
                         index=table.index)
    frame.columns = pd.Index(names, name=table.columns.name)

    corr = frame.corr(method=p["method"])
    title = p["title"] or f"{p['method'].title()} correlation"
    fig = mlkit.heatmap(corr.to_numpy(), names, names,
                        colorscale=p["colormap"],
                        zmin=-1.0, zmax=1.0, annotate=bool(p["annotate"]),
                        title=title if len(table) else "No rows")

    matrix = corr.reset_index().rename(columns={"index": "column"})
    matrix.columns = [str(c) for c in matrix.columns]
    pairs = np.abs(corr.to_numpy())
    pairs[np.triu_indices(len(pairs))] = np.nan
    if not np.isnan(pairs).all():
        a, b = np.unravel_index(np.nanargmax(pairs), pairs.shape)
        ctx.log(f"{p['method']} over {frame.shape[1]} columns; strongest "
                f"pair {names[a]} ~ {names[b]} = {corr.iat[a, b]:.2f}")
    return {"figure": fig, "matrix": matrix}
