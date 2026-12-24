"""Chart per Value

One chart for every distinct value of a column — the same plot repeated
across regions, products, months — shown as a scrolling stack on the card
and on a dashboard tile.

Set "Split by" to the column to loop over and pick the X and Y columns for
each chart. Each chart sees only that group's rows.

It works because the node returns a **list** of figures, and flograph
renders a list as a stack wherever a single one would go: the canvas card,
a dashboard tile, and a report page, where one `![[Chart per Value]]`
embeds the whole run of them. That is the general mechanism, not a feature
of this node — fork it (Edit Code) and the loop is yours: sort the groups,
skip the small ones, give each chart its own scale, mix chart kinds. Nothing
here is special-cased, so any list of figures a node returns behaves the
same way.

**Bar mode** only matters for the bar kind. matplotlib has no equivalent
of Plotly's barmode: drawn plainly, every series lands on the same x
positions at full width and the later ones simply hide the earlier, so
this node used to show only the last y column. **group** stands them side
by side, **stack** piles them up, and **overlay** is the old draw-on-top
behaviour, which is still useful with an alpha or a single series.

**Same Y scale** bounds every chart by the whole table, so the panels can
be compared by eye. **Min Y / Max Y** override that with a number of your
own: leave one blank to pin only the other end, and leave both blank —
which is the default — for the derived scale. A pinned bound is used
exactly as typed, with none of the 5% headroom a derived one gets, so Min
Y 0 puts the axis on zero. They work with Same Y scale off too: there each
chart is still scaled to its own rows, but the end you pinned stays put.
Typing a Min above the Max flips the axis, which is occasionally the point.

**Fill** is the plain choice: all of them **down** the page, or all of them
**across** it. With Columns and Rows both at 0 that is exactly what you
get — one column, or one row that scrolls sideways.

**Columns / Rows** constrain it into a grid: Columns 3 gives three across
and as many rows as it takes; Rows 2 gives two down and as many columns.
Set both for a fixed grid — if there are more charts than cells it grows
along the fill direction rather than hiding any. The layout is read by
every host, so the card, a dashboard tile and the PDF all agree.

**Scale %** zooms the card's contents the way it does on the single-chart
nodes: below 100 the charts are drawn smaller and more of the stack fits
on the card, above 100 they are drawn larger and you scroll. It changes
how much you see, not how big the card is — Width and Height do that.

Scale, Width, Height, Columns, Rows and Fill are all marked
`"cosmetic": True`, so resizing the card or re-arranging the charts
never marks the node dirty — re-running a slow split just to show it
smaller, or in two columns, would be absurd.

"Max charts" is a guard, not a preference: splitting on a high-cardinality
column by accident would otherwise build thousands of figures and hang the
run. It logs when it trims.

The charts come in the order of the values: by number and by date, also when
those are held as text. Rows with nothing in the Split by column are on no
chart, and the step says how many.

Amounts held as text are drawn as the numbers they are when they are plain
digits. A cell like 1,234.50 or £5 stops the step, which then offers to put
a Convert Types step in front.
"""
NODE = {
    "label": "Chart per Value",
    "category": "Viz",
    "version": "1.1",
    "card": "figure",
    # matplotlib is not thread-safe, so this node runs on its own rather than
    # beside whatever else the flow could otherwise overlap it with.
    "exclusive": True,
    "inputs": [("table", "dataframe")],
    "outputs": [("figures", "any")],
}
PARAMS = [
    {"name": "split_by", "type": "columns", "label": "Split by",
     "multi": False, "default": "",
     "placeholder": "column to make one chart per value of"},
    {"name": "kind", "type": "choice", "label": "Kind",
     "options": ["line", "bar", "scatter", "hist"], "default": "line"},
    # Only the bar kind reads this. Side by side is nearly always what a
    # comparison chart wants, and it matches the Plotly node's default.
    {"name": "barmode", "type": "choice", "label": "Bar mode",
     "options": ["group", "stack", "overlay"], "default": "group"},
    {"name": "x", "type": "columns", "label": "X column", "multi": False,
     "default": "", "placeholder": "(index)"},
    {"name": "y", "type": "columns", "label": "Y columns",
     "default": "", "placeholder": "comma separated; empty = all numeric"},
    {"name": "shared_scale", "type": "bool", "label": "Same Y scale",
     "default": True},
    # Strings, not floats: blank has to mean "not pinned", and a spin box
    # has no way to say that. See core.chart_scale.
    {"name": "min_y", "type": "string", "label": "Min Y", "default": "",
     "placeholder": "(from the data)"},
    {"name": "max_y", "type": "string", "label": "Max Y", "default": "",
     "placeholder": "(from the data)"},
    {"name": "max_charts", "type": "int", "label": "Max charts",
     "default": 40, "min": 1, "max": 500},
    # Layout of the stack, read by every host that shows it (canvas card,
    # dashboard tile, report/PDF). 0 = work it out; see core.chart_grid.
    {"name": "columns", "type": "int", "label": "Columns",
     "default": 0, "min": 0, "max": 12, "cosmetic": True},
    {"name": "rows", "type": "int", "label": "Rows",
     "default": 0, "min": 0, "max": 12, "cosmetic": True},
    {"name": "direction", "type": "choice", "label": "Fill",
     "options": ["down", "across"], "default": "down", "cosmetic": True},
    {"name": "width", "type": "int", "label": "Width",
     "default": 460, "min": 260, "max": 4000, "cosmetic": True},
    {"name": "height", "type": "int", "label": "Height",
     "default": 380, "min": 200, "max": 4000, "cosmetic": True},
    # Cosmetic here, unlike the single-chart nodes: zooming the card is
    # presentation, and re-running a slow split to show it smaller would be
    # as absurd as re-running it to show it in two columns.
    {"name": "scale", "type": "int", "label": "Scale %",
     "default": 100, "min": 25, "max": 400, "cosmetic": True},
]


def _draw_bars(axes, group, x, y, mode):
    """Every y column's bars on one axes, laid out by `mode`.

    Offsetting a series sideways needs numbers to offset from, so the x
    values become tick labels over arange() rather than matplotlib's own
    categories. Rows are taken as they come: one bar per row, not one per
    distinct x, which is what the other kinds here already do.
    """
    import numpy as np

    labels = (group[x] if x else group.index).astype(str)
    positions = np.arange(len(group))
    if mode == "group" and len(y) > 1:
        span = 0.8
        width = span / len(y)
        for index, column in enumerate(y):
            axes.bar(positions - span / 2 + width * (index + 0.5),
                     group[column], width=width, label=str(column))
    elif mode == "stack":
        # separate piles above and below zero, so a negative series does
        # not eat into the height of the positive ones
        up = np.zeros(len(group))
        down = np.zeros(len(group))
        for column in y:
            values = group[column].to_numpy(dtype="float64", na_value=0.0)
            bottom = np.where(values >= 0, up, down)
            axes.bar(positions, values, width=0.8, bottom=bottom,
                     label=str(column))
            up = up + np.clip(values, 0, None)
            down = down + np.clip(values, None, 0)
    else:
        for column in y:
            axes.bar(positions, group[column], width=0.8, label=str(column))
    axes.set_xticks(positions)
    axes.set_xticklabels(labels)


def run(ctx, table):
    import importlib.util

    if importlib.util.find_spec("matplotlib") is None:
        raise RuntimeError(
            "Chart per Value requires the optional matplotlib extra. "
            "Install it with `pip install flograph[matplotlib]` or "
            "Tools > Manage Packages > matplotlib.")

    from matplotlib.figure import Figure   # OO API only — never pyplot

    from flograph.core.amounts import amounts
    from flograph.core.chart_rules import (headed, measured, number_columns,
                                           placed, value_order)
    from flograph.core.chart_scale import as_bound, data_extent, y_limits

    if not (ctx.params.get("split_by") or "").strip():
        raise ValueError("set 'Split by' to the column to make one chart per")
    table, named = headed(table, {
        "split_by": (ctx.params["split_by"], False),
        "x": (ctx.params.get("x"), False), "y": (ctx.params.get("y"), True),
    }, ctx)
    (split_by,), x = named["split_by"], (named["x"] or [""])[0]
    y = named["y"] or number_columns(table, [split_by], ctx)
    if not y and len(table):
        raise ValueError("no numeric columns to plot")

    kind = ctx.params.get("kind", "line")
    by = table[split_by]            # as it came: X may be the same column
    # The bars stand in the order of the rows, so theirs stay as written.
    table = measured(table, {"y": y, "x": "" if kind in ("bar", "hist")
                             else x, "orientation": "v"},
                     "line" if kind == "hist" else kind, ctx)
    if kind not in ("bar", "hist"):
        table = placed(table, x, ctx)
    barmode = ctx.params.get("barmode", "group")
    limit = int(ctx.params.get("max_charts", 40))
    blank = int(by.isna().sum())
    if blank:
        ctx.lost(f"{blank:,} of {len(table):,} rows are on no chart, because "
                 f"{split_by!r} is blank there. Fill it in with Missing "
                 f"Values to give them one.")
    groups = list(table.groupby(by, sort=True, observed=True))
    groups = [groups[at] for at in value_order([v for v, _ in groups],
                                               split_by)]
    if len(groups) > limit:
        ctx.log(f"{len(groups)} values in {split_by!r} — charting the first "
                f"{limit}. Raise 'Max charts' or filter upstream.")
        groups = groups[:limit]

    min_y = as_bound(ctx.params.get("min_y"))
    max_y = as_bound(ctx.params.get("max_y"))
    pinned = min_y is not None or max_y is not None
    stacked = kind == "bar" and barmode == "stack"
    # a histogram's Y is a count the figure works out for itself, so there
    # is no column extent to derive — but both ends pinned by hand still
    # bounds it, and that is the only way to make counts comparable
    scalable = kind != "hist"
    shared = bool(ctx.params.get("shared_scale", True)) and scalable
    if stacked or scalable and (shared or pinned):
        for column in y:        # words have no scale to share, nor a height
            amounts(table[column], column, "chart")

    # one scale across every chart, so the panels can be compared by eye —
    # which is usually the entire reason for splitting a chart up
    limits = None
    if not scalable:
        limits = y_limits(None, min_y, max_y)
    elif shared:
        limits = y_limits(data_extent(table, y, stacked), min_y, max_y)

    figures = []
    for index, (value, group) in enumerate(groups):
        ctx.check_cancelled()
        ctx.progress(index / len(groups))
        figure = Figure(figsize=(7, 3.2), layout="tight")
        axes = figure.add_subplot()
        if kind == "bar":
            _draw_bars(axes, group, x, y, barmode)
        else:
            for column in y:
                if kind == "hist":
                    axes.hist(group[column].dropna(), bins=20,
                              label=str(column))
                elif kind == "scatter":
                    axes.scatter(group[x] if x else group.index,
                                 group[column], s=12, label=str(column))
                else:
                    axes.plot(group[x] if x else group.index, group[column],
                              label=str(column))
        if scalable and not shared and pinned:
            # each chart keeps its own scale, but the pinned end holds —
            # measured on this group's rows, since there is no shared
            # extent to take the free end from
            limits = y_limits(data_extent(group, y, stacked), min_y, max_y)
        if limits is not None:
            axes.set_ylim(*limits)
        axes.set_title(f"{split_by}: {value}")
        if len(y) > 1:
            axes.legend(fontsize="small")
        figures.append(figure)

    ctx.log(f"{len(figures)} chart(s), one per value of {split_by!r}")
    if not figures:
        figure = Figure(figsize=(7, 3.2), layout="tight")
        axes = figure.add_subplot()
        axes.text(0.5, 0.5, "No rows to draw", ha="center", va="center",
                  transform=axes.transAxes)
        figures = [figure]
    return {"figures": figures}
