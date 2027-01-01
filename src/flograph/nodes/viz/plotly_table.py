"""Plotly Table

A table drawn *as a Plotly figure* — themed like the charts beside it,
snapshotting into a report or PDF the same way, and sitting on a dashboard
tile as a picture rather than a widget.

This is not the node for looking at data: **Show Table** is, and it is
better at it — a real paged viewer that handles millions of rows, sorts and
scrolls. Use this one when the table has to *match* the charts: same theme,
same fonts, same export path into a report page.

It exists as its own node because Plotly Express has no table function.
Every other chart flograph draws comes from `px.<kind>()` and shares one
generated parameter set (`flograph.core.plotly_spec`); a table is a
`graph_objects` trace with a different shape entirely — headers and columns
rather than x and y — so folding it into the Kind dropdown would have meant
a chart kind that quietly ignored two-thirds of the settings around it.

**Columns** picks and orders what is shown; blank shows the lot as they
arrive. **Max rows** is a guard, not a preference: a table figure carries
every cell it draws into the page, so a million-row frame would build a
document nothing can open. It logs when it trims.

**Number format** takes a d3 format string and applies it to the numeric
columns — `,.0f` for thousands separators, `.1%` for percentages, `$,.2f`
for money. Text columns are left alone.

**Striped** shades alternate rows. **Header fill**, **Header text** and
**Font size** cover the rest; leave them blank to follow the theme.

**On click** turns the table into a filter, the way it does on Show
Plotly: set it to *select one* or *select many* and clicking a row writes
that row's value in **Click column** (the first column shown, when blank)
into **Clicked values**, shades the rows that match, and re-runs everything
downstream. **table** is the input filtered to those rows and **selected**
is the bare list. Clicking the selected row again clears it; a header is
not a row and does nothing. A number or a date is matched by its value, so
2026 still finds its rows when a blank has made the column read 2026.0.

**This node stands alone.** It imports nothing from flograph that it
cannot do without, so the file can be copied into a user-nodes folder on an
older flograph and will work there — including sharing the one figure lock
with everything else, which it parks in `sys.modules` when there is no
`core.plotly_spec` to take it from.

Needs the optional 'plotly' extra; install it from Tools > Manage Packages
if it is missing.
"""
NODE = {
    "label": "Plotly Table",
    "category": "Viz",
    "version": "1.2",
    "card": "webview",
    # Lets the table's own page write this node's "selected" param when a row
    # is clicked — see "On click" above and flograph.core.bridge.
    "interactive": True,
    "inputs": [("table", "dataframe")],
    "outputs": [("figure", "object"), ("selected", "any"),
                ("table", "dataframe")],
}
PARAMS = [
    {"name": "columns", "type": "columns", "label": "Columns", "default": "",
     "placeholder": "comma separated; empty = all, in order"},
    {"name": "max_rows", "type": "int", "label": "Max rows", "default": 100,
     "min": 1, "max": 5000},
    {"name": "number_format", "type": "string", "label": "Number format",
     "default": "", "placeholder": ",.0f   .1%   $,.2f"},
    {"name": "align", "type": "choice", "label": "Align",
     "options": ["left", "center", "right"], "default": "left"},
    {"name": "striped", "type": "bool", "label": "Striped rows",
     "default": True},
    {"name": "header_fill", "type": "string", "label": "Header fill",
     "default": "", "placeholder": "(from the theme)"},
    {"name": "header_color", "type": "string", "label": "Header text",
     "default": "", "placeholder": "(from the theme)"},
    {"name": "row_fill", "type": "string", "label": "Row fill",
     "default": "", "placeholder": "(from the theme)"},
    {"name": "font_size", "type": "int", "label": "Font size", "default": 0,
     "min": 0, "max": 32},
    {"name": "row_height", "type": "int", "label": "Row height",
     "default": 0, "min": 0, "max": 120},
    {"name": "template", "type": "choice", "label": "Theme",
     "options": ["default", "plotly", "plotly_white", "plotly_dark",
                 "ggplot2", "seaborn", "simple_white", "presentation",
                 "none"],
     "default": "default"},
    # ------------------------------------------------------ click to filter
    {"name": "on_click", "type": "choice", "label": "On click",
     "options": ["nothing", "select one", "select many"],
     "default": "nothing"},
    {"name": "click_column", "type": "columns", "label": "Click column",
     "multi": False, "default": "",
     "placeholder": "blank = the first column shown",
     "visible_when": {"on_click": ["select one", "select many"]}},
    # Written by the table's own page when a row is clicked. Visible for the
    # same reason as Show Plotly's: when a click isn't filtering what you
    # expect, this is where what it sent shows up.
    {"name": "selected", "type": "string", "label": "Clicked values",
     "default": "",
     "placeholder": 'e.g. ["north"] — blank keeps every row',
     "visible_when": {"on_click": ["select one", "select many"]}},
    {"name": "title", "type": "string", "label": "Title", "default": ""},
    {"name": "width", "type": "int", "label": "Width",
     "default": 460, "min": 260, "max": 4000, "cosmetic": True},
    {"name": "height", "type": "int", "label": "Height",
     "default": 320, "min": 200, "max": 4000, "cosmetic": True},
    # Cosmetic: the zoom is the embedded browser's own, applied to the
    # figure this node already produced.
    {"name": "scale", "type": "int", "label": "Scale %",
     "default": 100, "min": 25, "max": 400, "cosmetic": True},
]

#: The shade laid over alternate rows when no Row fill is given. Deliberately
#: a translucent white rather than a colour: it lightens a dark theme and
#: darkens nothing, so one value works against every template.
_STRIPE = "rgba(128, 128, 128, 0.12)"

#: The shade behind a row whose value is among the clicked ones — the only
#: sign on the table itself of what it is filtering to.
_PICKED = "rgba(59, 130, 246, 0.30)"

#: Run by plotly once the table is drawn ({plot_id} is its div). A table
#: trace sends no plotly_click, so this listens on the page itself and asks
#: the cell what row it is: plotly binds each `.column-cell` its datum, whose
#: `rowNumber` is the row's place in what was drawn, and `values` is the
#: click column of exactly those rows. The header is a `.column-block` of
#: type "header" and is skipped; so is the end of a drag-to-scroll.
_CLICK_JS = """
var gd = document.getElementById("{plot_id}");
var picked = %(picked)s, multi = %(multi)s, values = %(values)s;
var downX = 0, downY = 0;
gd.addEventListener("mousedown", function (event) {
  downX = event.clientX; downY = event.clientY;
}, true);
gd.addEventListener("click", function (event) {
  if (Math.abs(event.clientX - downX) + Math.abs(event.clientY - downY) > 4) {
    return;
  }
  var target = event.target;
  var cell = target && target.closest ? target.closest(".column-cell") : null;
  if (!cell || !cell.__data__) { return; }
  var block = cell.closest(".column-block");
  if (block && block.__data__ && block.__data__.type === "header") { return; }
  var row = cell.__data__.rowNumber;
  if (typeof row !== "number" || row < 0 || row >= values.length) { return; }
  var value = values[row];
  if (multi) {
    var at = picked.indexOf(value);
    if (at === -1) { picked.push(value); } else { picked.splice(at, 1); }
  } else {
    // Clicking the selected one again clears it, so a filter can always be
    // undone from the visual itself.
    picked = (picked.length === 1 && picked[0] === value) ? [] : [value];
  }
  flograph.select(picked);
}, true);
"""


def _column_list(value):
    """A comma-separated columns param as a list, blanks dropped.

    A copy of `core.plotly_spec.column_list` rather than an import of it,
    to keep this node self-contained — see the note above `_figure_lock`.
    Six lines is a cheap price for a file that can be dropped into a
    user-nodes folder and just work.
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v).strip()]
    return [c.strip() for c in str(value).split(",") if c.strip()]


def _figure_lock():
    """The process-wide lock that serialises Plotly figure building.

    Building a figure is not thread-safe and node bodies share the
    process, so every node that builds one has to take the *same* lock —
    see `core.plotly_spec.FIGURE_LOCK` for what goes wrong otherwise.

    Prefers flograph's own, so this node queues behind the built-in chart
    nodes rather than beside them. Falls back to one parked in
    `sys.modules` when there isn't one, which is what makes this file
    droppable into an older flograph: node scripts are executed in
    separate namespaces and so cannot share a module-level lock, but they
    do share `sys.modules`. `setdefault` is atomic, so two nodes racing to
    create the fallback still end up holding the same lock.
    """
    try:
        from flograph.core.plotly_spec import FIGURE_LOCK
        return FIGURE_LOCK
    except ImportError:
        import sys
        import threading
        import types

        name = "_flograph_plotly_figure_lock"
        module = sys.modules.get(name)
        if module is None:
            candidate = types.ModuleType(name)
            candidate.lock = threading.Lock()
            module = sys.modules.setdefault(name, candidate)
        return module.lock


def _selected(raw) -> list:
    """The clicked values as a list of strings — a JSON array normally (the
    page's own handler writes that), a comma-separated list for hand edits.

    Guarded like `_figure_lock` above, to keep this file droppable into an
    older flograph: it carries its own copy for when there is no
    `core.controls` to borrow from.
    """
    try:
        from flograph.core.controls import selected_values
        return selected_values(raw)
    except ImportError:
        import json

        text = str(raw or "").strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except ValueError:
            return [part.strip() for part in text.split(",") if part.strip()]
        if isinstance(parsed, list):
            return [str(v) for v in parsed]
        return [str(parsed)]


def _headed(ctx, table, settings) -> tuple:
    """(`table` with each heading once, how those headings read, {setting:
    the columns it names}). `settings` is {setting: may it name several}."""
    texts = {name: ctx.params.get(name) or "" for name in settings}
    try:
        from flograph.core import chart_rules, headings
    except ImportError:         # an older flograph
        found = {name: _column_list(text) if settings[name]
                 else [text.strip()] if text.strip() else []
                 for name, text in texts.items()}
        for name, columns in found.items():
            for column in columns:
                if column not in table.columns:
                    raise ValueError(f"No column called {column!r}") from None
        return table, {c: str(c) for c in table.columns}, found
    labels = list(table.columns)
    table, found = chart_rules.headed(
        table, {name: (text, settings[name]) for name, text in texts.items()},
        ctx, each=True)
    return table, dict(zip(table.columns,
                           map(headings.heading_text, labels))), found


def _clicks(cells, chosen: list, limit: int) -> tuple:
    """(what a click on each row shown sends, the saved picks as those read
    now, which rows of all are picked). By value where the column holds
    numbers or dates."""
    try:
        from flograph.core.conditions import listing, picker, shown_text
    except ImportError:         # an older flograph
        keys = cells.astype(str)
        return (keys.head(limit).tolist(), chosen,
                keys.isin(chosen).to_numpy())
    keys = shown_text(cells.head(limit))
    # A blank sends "nan", as it always did.
    keys = keys.where(keys.notna(), cells.head(limit).map(str))
    return (keys.tolist(), list(dict.fromkeys(map(listing(cells), chosen))),
            picker(cells, missing=True)(chosen).to_numpy())


def _is_number(cells) -> bool:
    try:
        from flograph.core.amounts import is_number
    except ImportError:         # an older flograph
        return cells.dtype.kind in "iufc"
    return is_number(cells) and cells.dtype.kind != "b"


def run(ctx, table):
    import importlib.util

    if importlib.util.find_spec("plotly") is None:
        raise RuntimeError(
            "Plotly Table requires the optional plotly extra. Install it "
            "with `pip install flograph[plotly]` or "
            "Tools > Manage Packages > plotly.")

    import plotly.graph_objects as go

    mode = str(ctx.params.get("on_click", "nothing") or "nothing")
    clicking = mode in ("select one", "select many")
    settings = {"columns": True}
    if clicking:
        settings["click_column"] = False
    read, headings, named = _headed(ctx, table, settings)
    picked = named["columns"] or list(read.columns)
    if not picked:
        raise ValueError("nothing to show — the input table has no columns")

    limit = int(ctx.params.get("max_rows", 100))
    shown = read.head(limit)
    if len(table) > limit:
        ctx.log(f"{len(table)} rows — showing the first {limit}. Raise "
                f"'Max rows', or filter or aggregate upstream.")

    header = {"values": [f"<b>{headings[c]}</b>" for c in picked],
              "align": ctx.params.get("align", "left")}
    if ctx.params.get("header_fill"):
        header["fill_color"] = ctx.params["header_fill"]
    if ctx.params.get("header_color"):
        header["font"] = {"color": ctx.params["header_color"]}

    cells = {"values": [shown[c].tolist() for c in picked],
             "align": ctx.params.get("align", "left")}

    if not len(shown):
        cells["values"] = [["No rows"], *([""] for _ in picked[1:])]

    chosen = _selected(ctx.params.get("selected", "")) if clicking else []
    click_column = (named.get("click_column") or picked)[0]
    keys, listed, hits = (_clicks(read[click_column], chosen, limit)
                          if clicking else ([], [], []))
    marked = {at for at, hit in enumerate(hits[:limit]) if hit}

    fill = _row_fill(ctx.params, len(shown), len(picked), marked)
    if fill is not None:
        cells["fill_color"] = fill
    # A d3 format is per column and means nothing to a column of words, so
    # the numeric ones get it and the rest get an empty format, which
    # plotly reads as "leave it alone".
    fmt = str(ctx.params.get("number_format") or "").strip()
    if fmt:
        cells["format"] = [fmt if _is_number(read[c]) else ""
                           for c in picked]
    if int(ctx.params.get("row_height") or 0):
        cells["height"] = int(ctx.params["row_height"])

    layout = {"margin": {"t": 40 if ctx.params.get("title") else 10,
                         "b": 10, "l": 10, "r": 10}}
    if ctx.params.get("title"):
        layout["title_text"] = ctx.params["title"]
    template = ctx.params.get("template", "default")
    if template and template != "default":
        layout["template"] = template
    if int(ctx.params.get("font_size") or 0):
        layout["font"] = {"size": int(ctx.params["font_size"])}

    # Building a figure, and stamping a theme onto one, are not
    # thread-safe — see _figure_lock.
    with _figure_lock():
        figure = go.Figure(go.Table(header=header, cells=cells))
        figure.update_layout(**layout)

    ctx.log(f"{len(shown)} row(s) x {len(picked)} column(s)")

    filtered = table
    if clicking:
        import json

        # "</" is escaped so a cell holding "</script>" cannot end the
        # script it is embedded in.
        figure._flograph_post_script = _CLICK_JS % {
            "picked": json.dumps(listed).replace("</", "<\\/"),
            "multi": "true" if mode == "select many" else "false",
            "values": json.dumps(keys).replace("</", "<\\/"),
        }
        if chosen:
            filtered = table[hits]
            ctx.log(f"click filter on {click_column!r}: kept "
                    f"{len(filtered)} of {len(table)} rows")
    return {"figure": figure, "selected": chosen, "table": filtered}


def _row_fill(params, rows, columns, marked=()):
    """What to paint behind the cells, or None to leave it to the theme.

    Plotly wants one entry per *column*, each either a colour or a list of
    colours down the rows — so striping means building the row pattern once
    and handing the same list to every column. `marked` rows, the ones a
    click is filtering to, are shaded over whatever else they would be.
    """
    plain = str(params.get("row_fill") or "").strip()
    base = plain or "rgba(0, 0, 0, 0)"
    if params.get("striped", True):
        pattern = [base if index % 2 == 0 else _STRIPE
                   for index in range(rows)]
    elif marked:
        pattern = [base] * rows
    else:
        return [plain] * columns if plain else None
    for index in marked:
        pattern[index] = _PICKED
    return [pattern] * columns
