"""Sparkline Card

A KPI card with a little line under the big number — one glance answers
"how much?" *and* "which way is it going?".

The big number is **Value** reduced by **Aggregation**, as on a Card. The
line under it is **Trend column** in row order (blank = the Value column) —
sort the table first, or set **Order by** to a date column, so it reads left
to right through time. A row without a date there has no place in the line,
and is neither First nor Last: the card says how many there are. The arrow and
percentage compare the line's last point with its first, coloured by whether
that's good: tick off **Higher is better** for a cost or a wait time, where
going down is the good news.

Numbers held as text are read if they are plain digits; ones written £1,250
or 12% need Convert Types in front. Min and Max of names go by the alphabet,
and of dates by time. First and Last show the cell as it is written.

**value** is the big number and **trend** the change as a ratio
(0.12 = up 12%), for a Status Light or a Plain-English Summary to pick up.

Colours, type and corners follow a **Visual Style** on the `style` input.
"""
NODE = {
    "label": "Sparkline Card",
    "category": "Viz",
    "version": "1.2",
    "card": "webview",
    "inputs": [("table", "dataframe"),
               ("style", "object",
                {"optional": True, "suggest": ["flograph.viz.visual_style"]})],
    "outputs": [("html", "string"), ("value", "any"), ("trend", "number")],
}
PARAMS = [
    {"name": "column", "type": "columns", "label": "Value",
     "default": "", "multi": False},
    {"name": "aggregation", "type": "choice", "label": "Aggregation",
     "options": ["Sum", "Average", "Median", "Min", "Max", "Count",
                 "Distinct count", "First", "Last"], "default": "Sum"},
    {"name": "trend_column", "type": "columns", "label": "Trend column",
     "default": "", "multi": False, "placeholder": "(the Value column)"},
    {"name": "order_by", "type": "columns", "label": "Order by",
     "default": "", "multi": False, "placeholder": "(row order)"},
    {"name": "label", "type": "string", "label": "Label", "default": "",
     "placeholder": "Caption over the value"},
    {"name": "format", "type": "string", "label": "Format", "default": "",
     "placeholder": "Python format spec, e.g. $,.0f"},
    {"name": "higher_is_better", "type": "bool", "label": "Higher is better",
     "default": True},
    {"name": "width", "type": "int", "label": "Width",
     "default": 240, "min": 140, "max": 4000, "cosmetic": True},
    {"name": "height", "type": "int", "label": "Height",
     "default": 150, "min": 90, "max": 4000, "cosmetic": True},
    {"name": "scale", "type": "int", "label": "Scale %", "default": 100,
     "min": 25, "max": 400, "cosmetic": True},
]

_AGG = {"Sum": "sum", "Average": "mean", "Median": "median", "Min": "min",
        "Max": "max"}


def _worked_out(ctx, col, column, method):
    """The figure, and the numbers it came from: None for names and dates,
    which have a smallest and a largest but no line."""
    import pandas as pd

    from flograph.core.amounts import amounts, is_number, look
    from flograph.core.dates import as_time

    compared = method in ("min", "max")
    if compared:
        times = as_time(col, column, ctx)
        if times is not None:
            return col.iloc[getattr(times.reset_index(drop=True),
                                    f"idx{method}")()], None
    words = compared and look(col).kind == "words"
    col = amounts(col, column, method, ctx, plain=not words)
    if is_number(col):
        col = pd.to_numeric(col)
        return getattr(col, method)(), col
    if compared:
        col = col.dropna().astype(object)       # a blank has no place in it
    return getattr(col, method)(), None


def _line(ctx, cells, column, asked):
    """The line under the figure, as numbers. Unless it was asked for by name,
    a column that can't be drawn leaves the card without one."""
    import pandas as pd

    from flograph.core.amounts import NotNumbers, amounts, is_number

    why = ""
    try:
        cells = amounts(cells, column, "chart", ctx, plain=True)
        if cells.dtype.kind != "m" and not is_number(cells):
            why = "holds dates"
    except NotNumbers as exc:
        words = exc.look.kind == "words"
        if asked and not words:
            raise
        why = "holds words" if words else (
            f"is text, such as '{exc.look.example}'. Convert Types turns it "
            f"into numbers")
        asked = asked or not words
    if not why:
        return pd.to_numeric(cells, errors="coerce")
    if asked:
        ctx.lost(f"The card has no line: '{column}' {why}.")
    return pd.Series(dtype=float)


def _in_line(ctx, table, column, shown):
    """The places of the rows that have one in the order of `column`, the
    first in front. Says how many have none, but have a value in one of the
    columns `shown`."""
    from flograph.core.amounts import filled, look, read, rows_in_order

    cells = rows_in_order(table, [column], ctx=ctx)[0]
    k = look(cells)
    if k.kind == "mixed" and not k.codes:
        cells = read(cells, k.marks)            # a TBC among 1, 2, 3
    gone = filled(cells).isna()
    if gone.all():
        if len(cells):
            ctx.lost(f"'{column}' has nothing to go by, so the rows are taken "
                     f"as they come.")
        return range(len(cells))
    n = int(table[shown].notna().any(axis=1).iloc[cells.index[gone]].sum())
    if n:
        ctx.lost(f"{n:,} of {len(cells):,} rows "
                 f"{'has' if n == 1 else 'have'} nothing in '{column}' to go "
                 f"by, so {'it is' if n == 1 else 'they are'} left out of the "
                 f"line, and of First and Last.")
    return cells.index[~gone]


def run(ctx, table, style=None):
    from flograph.core import status_cards as sc
    from flograph.core.conditions import shown
    from flograph.core.headings import find, reads
    from flograph.core.infographic import format_value
    from flograph.core.svgplot import escape

    p = ctx.params
    if not str(p["column"]).strip():
        raise ValueError("no column selected — set 'Value'")
    column, trend_col, order = (
        find(table, str(name)) if str(name).strip() else None
        for name in (p["column"], p["trend_column"], p["order_by"]))
    places = range(len(table)) if order is None else _in_line(
        ctx, table, order, [name for name in (column, trend_col)
                            if name is not None])

    col, numbers = table[column], None
    agg = p["aggregation"]
    if agg == "Count":
        value = int(col.count())
    elif agg == "Distinct count":
        value = int(col.nunique())
    elif agg in ("First", "Last"):
        value = (col.iloc[places[0 if agg == "First" else -1]] if len(col)
                 else None)
    else:
        value, numbers = _worked_out(ctx, col, column, _AGG[agg])
    if hasattr(value, "item"):
        value = value.item()

    if numbers is None or trend_col not in (None, column):
        own = trend_col is not None
        numbers = _line(ctx, table[trend_col if own else column],
                        trend_col if own else column, own)
    points = (numbers.iloc[places] if len(numbers) else numbers) \
        .dropna().tolist()
    trend = float("nan")
    if len(points) >= 2 and points[0]:
        trend = (points[-1] - points[0]) / abs(points[0])
    tone = sc.judge(trend if trend == trend else None,
                    bool(p["higher_is_better"]))
    tok = sc.tokens(style)
    ink = sc.tone_colour(tone, tok)
    line_colour = tok["palette"][0] if tone == "neutral" else ink

    label = str(p["label"]) or f"{agg} of {reads(column)}"
    # A date takes a format like %d %b, not one made for numbers.
    big = (shown(value) if hasattr(value, "isoformat")
           and "%" not in str(p["format"]) else
           format_value(value, p["format"]))
    sub = "" if len(table) else "<div class='sub'>No rows</div>"
    if trend == trend:
        sub = (f"<div class='sub' style='color:{ink}'>{sc.arrow(trend)} "
               f"{abs(trend):.1%}</div>")
    body = (f"<div class='card'><div class='label'>{escape(label)}</div>"
            f"<div class='big'>{escape(big)}"
            f"</div>{sub}<div class='spark'>"
            f"{sc.spark_svg(points, line_colour)}</div></div>")
    html, _ = sc.page(body, style, title=label)
    ctx.log(f"{agg}({column}) = {value!r}; trend over {len(points)} "
            f"point(s)" + (f" {trend:+.1%}" if trend == trend else ""))
    return {"html": html, "value": value, "trend": trend}
