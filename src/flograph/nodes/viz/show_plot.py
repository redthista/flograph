"""Show Plot

Plot and Show Figure combined into a single card: wire a DataFrame straight
in and it draws the chart and renders it directly on the node, with
pan/zoom/save controls built in. Leave "Y columns" empty to plot every
numeric column. Outputs the drawn figure so you can keep it wired into
further consumers (e.g. an export node).

Amounts held as text are drawn as the numbers they are when they are plain
digits. A cell like 1,234.50 or £5 stops the step, which then offers to put
a Convert Types step in front. A column of days held as text on the X axis is
read in the flow's date order; months, quarters and other names stay names.
"""
NODE = {
    "label": "Show Plot",
    "category": "Viz",
    "version": "1.1",
    "card": "figure",
    # matplotlib is not thread-safe, so this node runs on its own rather than
    # beside whatever else the flow could otherwise overlap it with.
    "exclusive": True,
    "inputs": [("table", "dataframe")],
    "outputs": [("figure", "figure")],
}
PARAMS = [
    {"name": "kind", "type": "choice", "label": "Kind",
     "options": ["line", "scatter", "bar", "hist"], "default": "line"},
    {"name": "x", "type": "columns", "label": "X column", "multi": False,
     "default": "", "placeholder": "(index)"},
    {"name": "y", "type": "columns", "label": "Y columns",
     "default": "", "placeholder": "comma separated; empty = all numeric"},
    {"name": "title", "type": "string", "label": "Title", "default": ""},
    {"name": "width", "type": "int", "label": "Width",
     "default": 420, "min": 260, "max": 4000, "cosmetic": True},
    {"name": "height", "type": "int", "label": "Height",
     "default": 320, "min": 200, "max": 4000, "cosmetic": True},
    # Cosmetic: run() never reads it — the zoom is applied to the card, to
    # the figure this node already produced. Dirtying on it would re-run the
    # plot, and everything downstream, to arrive at the same figure.
    {"name": "scale", "type": "int", "label": "Scale %",
     "default": 100, "min": 25, "max": 400, "cosmetic": True},
]


def run(ctx, table):
    import importlib.util

    if importlib.util.find_spec("matplotlib") is None:
        raise RuntimeError(
            "Show Plot requires the optional matplotlib extra. "
            "Install it with `pip install flograph[matplotlib]` or "
            "Tools > Manage Packages > matplotlib."
        )

    from matplotlib.figure import Figure  # OO API only — never pyplot in nodes

    from flograph.core.chart_rules import (headed, measured, number_columns,
                                           placed)

    fig = Figure(figsize=(7, 4.5), layout="tight")
    ax = fig.add_subplot()

    kind = ctx.params["kind"]
    table, named = headed(table, {"x": (ctx.params["x"], False),
                                  "y": (ctx.params["y"], True)}, ctx)
    x_col = named["x"][0] if named["x"] else ""
    if len(table):
        y_cols = named["y"] or number_columns(table, [x_col], ctx, flags=True)
        if not y_cols:
            raise ValueError("no numeric columns to plot")
    else:
        y_cols = []
        ax.text(0.5, 0.5, "No rows to draw", ha="center", va="center",
                transform=ax.transAxes)
    # Bars stand in the order of the rows, each on its name as it is written.
    table = measured(table, {"x": "" if kind in ("bar", "hist") else x_col,
                             "y": y_cols, "orientation": "v"},
                     "line" if kind == "hist" else kind, ctx)
    if kind != "hist":
        table = placed(table, x_col, ctx, names=kind == "bar")
    x = table[x_col] if x_col else table.index

    for col in y_cols:
        if kind == "line":
            ax.plot(x, table[col], label=col)
        elif kind == "scatter":
            ax.scatter(x, table[col], label=col, s=12)
        elif kind == "bar":
            ax.bar(x, table[col], label=col)
        elif kind == "hist":
            ax.hist(table[col].dropna(), label=col, bins=30, alpha=0.7)

    if len(y_cols) > 1 or (y_cols and kind == "hist"):
        ax.legend()
    ax.set_xlabel(x_col or "index")
    if ctx.params["title"]:
        ax.set_title(ctx.params["title"])
    ctx.log(f"plotted {len(y_cols)} series ({kind})")
    return {"figure": fig}
