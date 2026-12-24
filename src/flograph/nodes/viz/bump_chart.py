"""Bump Chart

**Who is winning, and when did that change?** A line per contender, running
left to right through the periods, but the height is the *place* — first at
the top — rather than the score. Crossings are overtakes, and you can see
who overtook whom, in which month, from across the room.

Use it when the ranking is the story and the raw numbers are not: brands by
share, teams by points, products by sales, keywords by traffic, regions by
anything. A line chart of the same figures answers "how much?" and buries
the overtake somewhere in the middle of a bundle of lines; this answers "who
is ahead?" and can do nothing else, which is the point.

A tie holds the same place. A contender missing from a period leaves a gap
in its line rather than a plunge to the bottom — not reporting is not the
same as coming last.

Nothing is downloaded and no script draws it: Python works out every
coordinate and writes the SVG, so it looks the same on the card, in a tile,
printed into a report, and in a browser with the app closed.

**Click a line** to filter — that contender goes to **selected**, and
**table** is your rows cut down to it. Colours and type come from a
**Visual Style** node on the `style` input.

Rows for the same contender in the same period are added together before
anybody is ranked, and the log says so. The number may be text if it is
plain digits; one written £1,250 or 12% needs Convert Types in front. A row
with a number but no contender or no period is left out, and the step says so.
"""
NODE = {
    "label": "Bump Chart",
    "category": "Viz",
    "version": "1.1",
    "card": "webview",
    "interactive": True,
    "inputs": [("table", "dataframe"),
               ("style", "object",
                {"optional": True, "suggest": ["flograph.viz.visual_style"]})],
    "outputs": [("html", "string"), ("table", "dataframe"),
                ("selected", "any"), ("style", "object")],
}

PARAMS = [
    {"name": "more", "type": "bool", "label": "More options",
     "default": False, "cosmetic": True},

    {"name": "label_column", "type": "columns", "label": "Contender",
     "multi": False, "default": "",
     "placeholder": "(the first text column)"},
    {"name": "period_column", "type": "columns", "label": "Period",
     "multi": False, "default": "",
     "placeholder": "(the second text column) — across the bottom"},
    {"name": "value_column", "type": "columns", "label": "Ranked by",
     "multi": False, "default": "",
     "placeholder": "(the first number column)"},
    {"name": "best", "type": "choice", "label": "First place is",
     "options": ["the highest", "the lowest"], "default": "the highest"},
    {"name": "top", "type": "int", "label": "Places shown", "default": 0,
     "min": 0, "max": 60, "placeholder": "0 = all of them"},

    {"name": "title", "type": "string", "label": "Title", "default": "",
     "placeholder": "heading across the top"},
    {"name": "subtitle", "type": "string", "label": "Subtitle",
     "default": "", "placeholder": "a line under the heading"},
    {"name": "on_click", "type": "choice", "label": "On click",
     "options": ["nothing", "select one", "select many"],
     "default": "select one"},
    {"name": "selected", "type": "string", "label": "Selected values",
     "default": "", "placeholder": 'written by a click, e.g. ["Alpha"]'},

    {"name": "dots", "type": "choice", "label": "In the dots",
     "options": ["the place", "the value", "nothing"],
     "default": "the place", "visible_when": {"more": ["True"]}},
    {"name": "value_format", "type": "string", "label": "Value format",
     "default": ",.0f", "placeholder": "$,.0f   .1%   ,.2f",
     "visible_when": {"more": ["True"]}},
    {"name": "labels", "type": "choice", "label": "Names",
     "options": ["both ends", "left", "right", "nothing"],
     "default": "both ends", "visible_when": {"more": ["True"]}},
    {"name": "curve", "type": "float", "label": "Curve", "default": 0.5,
     "min": 0.0, "max": 0.8, "visible_when": {"more": ["True"]}},
    {"name": "legend", "type": "bool", "label": "Legend", "default": False,
     "visible_when": {"more": ["True"]}},

    {"name": "width", "type": "int", "label": "Width", "default": 520,
     "min": 260, "max": 4000, "cosmetic": True},
    {"name": "height", "type": "int", "label": "Height", "default": 340,
     "min": 200, "max": 4000, "cosmetic": True},
    {"name": "scale", "type": "int", "label": "Scale %", "default": 100,
     "min": 25, "max": 400, "cosmetic": True},
]

_W = 1000.0
_TOP = 70.0              # the period headings
_BOTTOM = 24.0
_PLACE = 52.0            # vertical room one place wants
_DOT = 15.0
_NAME_SIZE = 24.0        # the contenders' names down each edge


def _named(ctx, table, *settings):
    """The columns these settings name, "" for one left empty."""
    from flograph.core.headings import find

    names = [str(ctx.params.get(setting, "") or "") for setting in settings]
    return [str(find(table, name)) if name.strip() else "" for name in names]


def _texts(table, column):
    """A column as the names drawn, "" where there is none."""
    from flograph.core.conditions import shown_text
    from flograph.core.headings import find
    from flograph.core.svgplot import text_of

    return shown_text(table[find(table, column)]).map(text_of)


def _figures(ctx, table, column):
    """A column as numbers, None where a cell is blank."""
    from flograph.core.amounts import amounts, is_number, read
    from flograph.core.headings import find
    from flograph.core.svgplot import to_number

    cells = amounts(table[find(table, column)], column, "chart", ctx,
                    plain=True)
    return [to_number(cell) for cell in
            (read(cells) if is_number(cells) else cells)]


def _first_number(ctx, table, rows, taken):
    """The first other column with a number in it, for a setting left empty.
    The log names the ones that hold amounts as text."""
    from flograph.core.amounts import value_columns
    from flograph.core.svgplot import to_number

    others = table.loc[:, [str(c) not in taken for c in table.columns]]
    found = next((c for c in map(str, others.columns)
                  if any(to_number(row.get(c)) is not None for row in rows)),
                 "")
    value_columns(others.loc[:, [str(c) != found for c in others.columns]],
                  ctx=ctx)
    return found


def _say_added(ctx, rows_in):
    """Which places on the chart had more than one row, in the log."""
    several = [(name, when, rows) for (name, when), rows in rows_in.items()
               if rows > 1]
    if several:
        name, when, rows = several[0]
        ctx.log(f"added up {rows} rows for '{name}' in '{when}'"
                + (f", and {len(several) - 1:,} more like it"
                   if len(several) > 1 else ""))


def _pick_columns(ctx, table, rows):
    """Contender, period and value — named, or worked out from the table."""
    from flograph.core.svgplot import to_number

    label, period, value = _named(ctx, table, "label_column",
                                  "period_column", "value_column")
    if not rows:
        return label, period, value

    columns = list(dict.fromkeys(map(str, table.columns)))
    texty = [c for c in columns
             if any(to_number(row.get(c)) is None and row.get(c) is not None
                    for row in rows)]
    if not label:
        label = next((c for c in texty if c != period), "")
    if not period:
        period = next((c for c in texty if c != label), "")
    if not value:
        value = _first_number(ctx, table, rows, {label, period})

    if not label:
        raise ValueError("a bump chart needs a Contender column — the thing "
                         "each line stands for")
    if not period:
        raise ValueError("a bump chart needs a Period column — what runs "
                         "along the bottom")
    if not value:
        raise ValueError("a bump chart needs something to rank by — a "
                         "number column")
    return label, period, value


def _runs(places, count):
    """Split a contender's places into unbroken stretches.

    A missing period breaks the line in two rather than being drawn
    through: a contender that did not report in March did not slide from
    second to fifth and back, and a line that says so is a lie the reader
    has no way to catch.
    """
    out, run = [], []
    for index in range(count):
        if index in places:
            run.append(index)
        elif run:
            out.append(run)
            run = []
    if run:
        out.append(run)
    return out


def _draw(names, periods, places, values, params, tok, colours, picked, mode):
    from flograph.core import infographic, svgplot

    deepest = max((place for row in places.values() for place in row.values()),
                  default=1)
    height = max(_W * 0.42, _TOP + _BOTTOM + _PLACE * deepest)
    top, bottom = _TOP, height - _BOTTOM

    label_mode = str(params.get("labels", "both ends") or "nothing")
    # Sized to the names there actually are. A fixed gutter either wastes
    # half the drawing on "Q1" or cuts "Yorkshire and The Humber" off at
    # both ends, and which of those happens is not the chart's to choose.
    wanted = svgplot.gutter(names, _NAME_SIZE, pad=_DOT + 24)
    left_room = wanted if label_mode in ("both ends", "left") else 40.0
    right_room = wanted if label_mode in ("both ends", "right") else 40.0
    left, right = left_room, _W - right_room
    step = (right - left) / max(1, len(periods) - 1)

    def at(index, place):
        x = left + step * index if len(periods) > 1 else (left + right) / 2
        y = top + (bottom - top) * ((place - 0.5) / max(1, deepest))
        return x, y

    spec = str(params.get("value_format", ",.0f") or "")
    inside = str(params.get("dots", "the place") or "nothing")
    tension = max(0.0, min(0.8, float(params.get("curve", 0.5) or 0)))
    chosen = set(picked)

    out = [svgplot.svg_open(_W, height)]

    # Each heading has one slot, and eight quarters in the room four of them
    # used is how a header comes out reading "2024 Q12024 Q2". Sized to the
    # slot rather than fixed, and only shortened once shrinking has run out
    # of room — the same trade the name gutter above makes.
    room = max(24.0, (step if len(periods) > 1 else right - left) - 10.0)
    widest = max((len(str(p)) for p in periods), default=1)
    heading = max(13.0, min(25.0, room / max(1.0, widest * svgplot.GLYPH)))

    for index, period in enumerate(periods):
        x = left + step * index if len(periods) > 1 else (left + right) / 2
        out.append(
            f"<text x='{svgplot.num(x)}' y='{svgplot.num(top - 32)}' "
            f"fill='{tok['muted']}' font-size='{svgplot.num(heading)}' "
            f"font-weight='600' text-anchor='middle'>"
            f"{svgplot.escape(svgplot.fit(str(period), room, heading))}</text>"
            f"<line x1='{svgplot.num(x)}' y1='{svgplot.num(top - 16)}' "
            f"x2='{svgplot.num(x)}' y2='{svgplot.num(bottom)}' "
            f"stroke='{tok['border']}' stroke-width='1.5'/>")

    for name in names:
        row = places[name]
        colour = colours[name]
        if chosen and name not in chosen:
            colour = svgplot.fade(colour, 0.7)
        klass = f"bump{svgplot.hit_class(mode)}"
        out.append(f"<g class='{klass}'{svgplot.click_attr(name, mode)}>")

        for run in _runs(row, len(periods)):
            points = [at(index, row[index]) for index in run]
            path = svgplot.smooth_path(points, tension)
            if len(points) > 1:
                out.append(
                    f"<path d='{path}' fill='none' stroke='transparent' "
                    f"stroke-width='26'/>"
                    f"<path d='{path}' fill='none' stroke='{colour}' "
                    f"stroke-width='5' stroke-linecap='round'/>")

        for index, place in sorted(row.items()):
            x, y = at(index, place)
            out.append(
                f"<circle cx='{svgplot.num(x)}' cy='{svgplot.num(y)}' "
                f"r='{svgplot.num(_DOT)}' fill='{colour}' "
                f"stroke='{tok['bg']}' stroke-width='2.5'/>")
            text = ""
            if inside == "the place":
                text = str(place)
            elif inside == "the value":
                text = infographic.format_value(values[name].get(index), spec)
            if text:
                out.append(
                    f"<text x='{svgplot.num(x)}' y='{svgplot.num(y)}' "
                    f"fill='{svgplot.readable_on(colour)}' font-size='17' "
                    f"font-weight='700' text-anchor='middle' "
                    f"dominant-baseline='central'>"
                    f"{svgplot.escape(text)}</text>")

        ends = sorted(row)
        shown = svgplot.fit(name, wanted - _DOT - 24, _NAME_SIZE)
        if ends and label_mode in ("both ends", "left"):
            x, y = at(ends[0], row[ends[0]])
            out.append(
                f"<text x='{svgplot.num(x - _DOT - 12)}' "
                f"y='{svgplot.num(y + 8)}' text-anchor='end' "
                f"font-size='{svgplot.num(_NAME_SIZE)}' "
                f"fill='{tok['fg']}'>{svgplot.escape(shown)}</text>")
        if ends and label_mode in ("both ends", "right"):
            x, y = at(ends[-1], row[ends[-1]])
            out.append(
                f"<text x='{svgplot.num(x + _DOT + 12)}' "
                f"y='{svgplot.num(y + 8)}' text-anchor='start' "
                f"font-size='{svgplot.num(_NAME_SIZE)}' "
                f"fill='{tok['fg']}'>{svgplot.escape(shown)}</text>")
        out.append("</g>")

    out.append("</svg>")
    return "".join(out)


def run(ctx, table, style=None):
    from flograph.core import infographic, svgplot, visual_style
    from flograph.core.controls import selected_values

    params = ctx.params
    rows = infographic.rows_from_frame(table)
    label, period, value = _pick_columns(ctx, table, rows)

    merged_style = visual_style.merge_styles(
        style if visual_style.is_style(style) else None, None)
    tok = visual_style.tokens(merged_style)
    headings = {name: str(params.get(name, "") or "")
                for name in ("title", "subtitle")}
    if not rows:
        ctx.log("no rows to draw")
        return {"html": svgplot.chart_page(
                    "<div class='note'>No rows to draw</div>", tok,
                    **headings),
                "table": table, "selected": [], "style": merged_style}

    # Periods in the order the table has them, so an upstream sort decides
    # what "left to right" means — dates, quarters, seasons and made-up
    # names all order themselves differently, and only the flow knows how.
    whens = _texts(table, period)
    periods = [text for text in dict.fromkeys(whens) if text]
    if not periods:
        raise ValueError(f"{period!r} has no periods to plot")

    # One number for each contender in each period, or the second row for one
    # would push everybody below it down a place.
    contenders = _texts(table, label)
    totals, rows_in, nameless = {}, {}, []
    for name, when, number in zip(contenders, whens,
                                  _figures(ctx, table, value)):
        if number is None:
            continue
        if not name or not when:
            nameless.append(number)
            continue
        spot = (name, when)
        rows_in[spot] = rows_in.get(spot, 0) + 1
        totals[spot] = totals[spot] + number if spot in totals else number
    _say_added(ctx, rows_in)
    if nameless:
        ctx.lost(f"{len(nameless):,} of {len(rows):,} rows have nothing in "
                 f"'{label}' or '{period}' and are not ranked "
                 f"({sum(nameless):,g} of '{value}'). Missing Values can "
                 f"fill them in.")

    highest = str(params.get("best", "the highest")) != "the lowest"
    ranks = svgplot.rank_within(
        [{"when": when, "number": number}
         for (_, when), number in totals.items()],
        group="when", value="number", highest_first=highest)
    top = int(params.get("top", 0) or 0)

    places: dict[str, dict[int, int]] = {}
    values: dict[str, dict[int, float]] = {}
    at = {when: column for column, when in enumerate(periods)}
    for index, ((name, when), number) in enumerate(totals.items()):
        place = ranks[index]
        if top and place > top:
            continue
        places.setdefault(name, {})[at[when]] = place
        values.setdefault(name, {})[at[when]] = number

    if not places:
        raise ValueError(
            "nothing to rank — no row has both a contender and a number"
            + (f" inside the top {top}" if top else ""))

    # First seen at its best place, so the leaders take the first palette
    # colours and the legend reads top-down.
    names = sorted(places, key=lambda n: (min(places[n].values()), n))
    colours = svgplot.series_colours(names, tok["palette"])

    picked = selected_values(params.get("selected", ""))
    mode = str(params.get("on_click", "select one") or "nothing")
    if mode == "nothing":
        picked = []
    picked = infographic.still_drawn(ctx, picked, places)

    drawing = _draw(names, periods, places, values, params, tok, colours,
                    picked, mode)

    legend_html = ""
    if params.get("legend", False):
        legend_html = svgplot.legend(
            [(name, colours[name], "") for name in names], mode, picked)

    first, last = periods[0], periods[-1]
    # The biggest move in *either* direction. Reporting only the climbers
    # would headline a one-place gain on a chart whose actual story is
    # somebody falling from first to fourth.
    moves = [(name, places[name][0] - places[name][len(periods) - 1])
             for name in names
             if 0 in places[name] and len(periods) - 1 in places[name]]
    note = f"{len(names)} contenders over {len(periods)} periods"
    if moves:
        who, moved = max(moves, key=lambda pair: abs(pair[1]))
        if moved:
            note += (f" — {who} {'climbed' if moved > 0 else 'fell'} "
                     f"{abs(moved)} place{'s' if abs(moved) != 1 else ''} "
                     f"from {first} to {last}")
        else:
            note += f" — nobody changed place between {first} and {last}"

    html = svgplot.chart_page(
        drawing, tok, **headings,
        legend_html=legend_html, note=note, mode=mode, picked=picked)

    ctx.log(f"{len(names)} contender(s) ranked over {len(periods)} period(s), "
            f"{first} to {last}, by {value.strip()}"
            + (f" (top {top} only)" if top else ""))

    filtered = table
    if picked:
        filtered = table[contenders.isin(picked)]
        ctx.log(f"clicked {', '.join(picked)}: kept {len(filtered)} of "
                f"{len(table)} rows")

    return {"html": html, "table": filtered, "selected": picked,
            "style": merged_style}
