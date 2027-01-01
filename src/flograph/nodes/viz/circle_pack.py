"""Circle Pack

Nested bubbles: every group is a circle, every circle holds its members,
and area is the value. Where a treemap gives you rectangles that are easy
to measure and hard to like, circle packing gives you shape — one huge
customer inside an otherwise even region, a category that is really six
equal things, a long tail that looks like a long tail.

**Install the D3 web library once** from Tools ▸ Web Libraries. From then
on it draws from your own machine, offline.

Point **Group by** at one or more columns — that is the nesting, outermost
first (`region, city, store`) — and **Size by** at a number. Leave **Size
by** empty to size by row count, which is the right answer when the rows
*are* the thing being counted.

**Click a circle** to filter: its name goes to **selected** and **table**
narrows to the rows underneath it, at whatever level you clicked. Click the
same one again to clear.

A **Size by** held as text is read if it is plain digits; one written £1,250
or 12% needs Convert Types in front. A row with a size but nothing in one of
the groups, or with a size below 0, can't be a circle, and the step says how
many there were.

Bubbles are labelled where the label fits; the rest carry their name in the
tooltip, because a circle too small for text is exactly the one you want to
hover.
"""
NODE = {
    "label": "Circle Pack",
    "category": "Viz",
    "version": "1.3",
    "card": "webview",
    "interactive": True,
    "inputs": [("table", "dataframe")],
    "outputs": [("html", "string"), ("selected", "any"),
                ("table", "dataframe")],
}
PARAMS = [
    {"name": "group_by", "type": "columns", "label": "Group by",
     "default": "", "placeholder": "outermost first, e.g. region, city"},
    {"name": "size_by", "type": "columns", "label": "Size by", "multi": False,
     "default": "", "placeholder": "blank counts rows"},
    {"name": "palette", "type": "choice", "label": "Palette",
     "options": ["cool", "warm", "mixed"], "default": "cool"},
    {"name": "on_click", "type": "choice", "label": "On click",
     "options": ["nothing", "select one", "select many"],
     "default": "select one"},
    {"name": "selected", "type": "string", "label": "Clicked circles",
     "default": "", "placeholder": '["north"] — blank keeps every row',
     "visible_when": {"on_click": ["select one", "select many"]}},
    {"name": "width", "type": "int", "label": "Width", "default": 460,
     "min": 260, "max": 4000, "cosmetic": True},
    {"name": "height", "type": "int", "label": "Height", "default": 460,
     "min": 200, "max": 4000, "cosmetic": True},
    {"name": "scale", "type": "int", "label": "Scale %", "default": 100,
     "min": 25, "max": 400, "cosmetic": True},
]

_PALETTES = {
    "cool": ["#1e3a8a", "#2563eb", "#38bdf8", "#67e8f9"],
    "warm": ["#7c2d12", "#ea580c", "#f59e0b", "#fde047"],
    "mixed": ["#2563eb", "#10b981", "#f59e0b", "#ef4444", "#a855f7"],
}

#: The size the packing is laid out at when there is no box to measure
#: (a report snapshot). It matches this node's default card size, so an
#: unresized card is drawn 1:1; a constant rather than the width/height
#: params, which are cosmetic and must not reach run().
_NOMINAL = 460

# Not an f-string — see the note in network_graph.py.
_PAGE = """
<style>
  html, body { margin: 0; height: 100%; background: #0b1220;
               overflow: hidden; font-family: system-ui, sans-serif; }
  /* display:block, or the SVG sits on a text baseline and the few pixels
     of descender space below it overflow the card — which shows up as a
     scrollbar that never goes away however the card is sized. */
  #pack { display: block; width: 100%; height: 100%; }
  circle { cursor: pointer; }
  circle.picked { stroke: #f8fafc; stroke-width: 2.5px; }
  text { pointer-events: none; fill: #e2e8f0; text-anchor: middle;
         paint-order: stroke; stroke: rgba(2,6,23,.65); stroke-width: 2.5px; }
</style>
<svg id="pack"></svg>
<script>
  var TREE = /*TREE*/, RAMP = /*RAMP*/, NOMINAL = /*NOMINAL*/;
  var PICKED = /*PICKED*/, MODE = /*MODE*/, UNIT = /*UNIT*/;

  var svg = d3.select("#pack");
  var colour = d3.scaleOrdinal().range(RAMP);

  function draw() {
    var box = document.getElementById("pack").getBoundingClientRect();
    // Fall back to a nominal size when there is no box to measure, which
    // is what happens wherever the view is not on screen — a report taking
    // its picture of the card. Laying out at the few pixels a zero box
    // implies is not merely small: labels are only drawn where they fit
    // their circle, so at that size nearly every one was dropped and the
    // printed picture came out as bubbles with no names on them.
    var live = box.width > 0 && box.height > 0;
    var size = live ? Math.min(box.width, box.height) - 4 : NOMINAL;
    // A viewBox rather than pixel width/height: the drawing then scales to
    // whatever box it lands in, square in a square, letterboxed in a wide
    // one — which is what circle packing wants either way.
    svg.attr("viewBox", "0 0 " + size + " " + size)
       .attr("preserveAspectRatio", "xMidYMid meet");
    svg.selectAll("*").remove();

    var root = d3.hierarchy(TREE)
        .sum(function (d) { return d.value || 0; })
        .sort(function (a, b) { return b.value - a.value; });
    d3.pack().size([size, size]).padding(3)(root);

    var node = svg.selectAll("g")
      .data(root.descendants().filter(function (d) { return d.depth > 0; }))
      .join("g")
        .attr("transform", function (d) {
          return "translate(" + d.x + "," + d.y + ")"; });

    node.append("circle")
        .attr("r", function (d) { return d.r; })
        .attr("fill", function (d) { return colour(d.depth); })
        .attr("fill-opacity", function (d) { return d.children ? 0.25 : 0.85; })
        .attr("class", function (d) {
          return PICKED.indexOf(d.data.name) !== -1 ? "picked" : null; })
        .on("click", function (event, d) {
          event.stopPropagation();
          if (MODE === "nothing") { return; }
          var name = d.data.name;
          if (MODE === "select many") {
            var at = PICKED.indexOf(name);
            if (at === -1) { PICKED.push(name); } else { PICKED.splice(at, 1); }
          } else {
            PICKED = (PICKED.length === 1 && PICKED[0] === name) ? [] : [name];
          }
          draw();
          flograph.select(PICKED);
        })
      .append("title")
        .text(function (d) {
          return d.data.name + " — " + d3.format(",")(d.value) + " " + UNIT; });

    // Only where it fits: a label wider than its circle is worse than none.
    node.filter(function (d) { return !d.children && d.r > 14; })
        .append("text")
        .attr("dy", "0.35em")
        .style("font-size", function (d) {
          return Math.min(12, d.r / 2.2) + "px"; })
        .text(function (d) {
          var room = Math.floor(d.r / 3.2);
          return d.data.name.length > room
            ? d.data.name.slice(0, Math.max(1, room - 1)) + "…"
            : d.data.name; });
  }

  draw();
  window.addEventListener("resize", draw);
</script>
"""


_NO_ROWS = ("<!doctype html><html><head><meta charset='utf-8'></head>"
            "<body style='background:#0b1220;color:#94a3b8;padding:2em;"
            "font-family:system-ui,sans-serif;text-align:center'>"
            "No rows to draw</body></html>")


def _texts(cells):
    """A column as the names drawn, "" where there is none."""
    from flograph.core.conditions import shown_text

    return shown_text(cells).fillna("").str.strip()


def _sizes(ctx, table, column):
    """What each row counts for. With no column to go by, every row that has
    something in it counts one."""
    import pandas as pd

    from flograph.core.amounts import amounts, is_number

    if column is None:
        return table.notna().any(axis=1).astype(float)
    cells = amounts(table[column], column, "chart", ctx, plain=True)
    if not is_number(cells) and cells.dtype.kind != "m":
        raise ValueError(f"'{column}' holds dates, so it can't be drawn as a "
                         f"size. Choose a column of numbers, or leave it "
                         f"empty to count rows.")
    return pd.to_numeric(cells)


def run(ctx, table):

    import pandas as pd

    from flograph.core.controls import as_offered, selected_values
    from flograph.core.headings import find, find_all, reads
    from flograph.core.html import for_script
    from flograph.weblibs import markup

    params = ctx.params
    groups = find_all(table, params.get("group_by", ""), ctx)
    if not groups:
        raise ValueError("set 'Group by' — circle packing needs at least one "
                         "column to nest by")
    size_by = str(params.get("size_by", "") or "")
    size_by = find(table, size_by) if size_by.strip() else None
    unit = "rows" if size_by is None else reads(size_by)
    picked = selected_values(params.get("selected", ""))
    if not len(table):
        ctx.log("no rows to draw")
        return {"html": _NO_ROWS, "selected": picked, "table": table}

    # By position, so that no heading of the table can be in the way.
    names = pd.DataFrame({f"level {at}": _texts(table[column])
                          for at, column in enumerate(groups)})
    sizes = _sizes(ctx, table, size_by)
    nameless = (names == "").any(axis=1)
    below = ~nameless & (sizes < 0).fillna(False).astype(bool)
    usable = ~nameless & (sizes > 0).fillna(False).astype(bool)
    if not usable.any():
        raise ValueError(
            "nothing to draw — no row has something in every group"
            if size_by is None else
            f"nothing to draw — no row had a positive number in '{unit}'"
            + (" and something in every group" if nameless.any() else ""))
    if not usable.all():
        why = [f"{int(rows.sum()):,} {words}" for rows, words in (
            (nameless, "with nothing in one of the groups"),
            (below, "with a size below 0"),
            (~(usable | nameless | below), "with no size")) if rows.any()]
        amounts_lost = below.any() or (nameless & sizes.notna()
                                       & (sizes != 0)).any()
        (ctx.lost if amounts_lost else ctx.log)(
            f"{int((~usable).sum()):,} of {len(table):,} rows are not drawn: "
            f"{', '.join(why)}")

    totals = names[usable].assign(size=sizes[usable]).groupby(
        list(names.columns), as_index=False)["size"].sum()

    # A dict tree, built level by level. Circle packing wants leaves to
    # carry the value and branches to carry only children — d3's .sum()
    # rolls the branches up, and giving a branch its own value as well
    # would double-count it.
    root: dict = {"name": "all", "children": []}
    index: dict = {(): root}
    # Positional, not by attribute: `totals` is the grouping columns then
    # the value, and itertuples renames anything with a space in it.
    for row in totals.itertuples(index=False, name=None):
        path = tuple(str(value) for value in row[:len(groups)])
        parent = root
        for depth, _ in enumerate(path):
            key = path[:depth + 1]
            if key not in index:
                child = {"name": key[-1]}
                if depth < len(path) - 1:
                    child["children"] = []
                index[key] = child
                parent.setdefault("children", []).append(child)
            parent = index[key]
        parent["value"] = round(float(row[-1]), 4)

    ctx.log(f"{len(totals)} leaf circle(s) over {len(groups)} level(s), "
            f"{totals['size'].sum():g} {unit} total")

    drawn = {name for path in index for name in path}
    picked = [as_offered(name, drawn) for name in picked]
    mode = str(params.get("on_click", "select one") or "nothing")
    filtered = table
    if mode != "nothing" and picked:
        # A click can land on any level, so a row matches if the name shows
        # up in any of the grouping columns.
        filtered = table[names.isin(picked).any(axis=1)]
        ctx.log(f"clicked {', '.join(picked)}: kept {len(filtered)} of "
                f"{len(table)} rows")

    ramp = _PALETTES.get(str(params.get("palette", "cool")), _PALETTES["cool"])
    page = (_PAGE
            .replace("/*TREE*/", for_script(root))
            .replace("/*RAMP*/", for_script(ramp))
            .replace("/*NOMINAL*/", str(_NOMINAL))
            .replace("/*PICKED*/", for_script(picked))
            .replace("/*MODE*/", for_script(mode))
            .replace("/*UNIT*/", for_script(unit)))
    html = ("<!doctype html><html><head><meta charset='utf-8'>"
            f"{markup('d3')}</head><body>{page}</body></html>")
    return {"html": html, "selected": picked, "table": filtered}
