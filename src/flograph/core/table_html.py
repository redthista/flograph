"""A DataFrame as a report table — with the formatting its card is showing.

A Show Table card is not a plain grid: it heatmaps a column, draws in-cell
bars, highlights rows that fail a test, sets icons, formats numbers and
hides helper columns (see table_format). None of that used to survive being
put on a report, because a frame reached the page as a *markdown* table —
a grid of text and nothing else. This module is the other half: the same
rules, evaluated the same way, written as HTML the report's document
understands.

Two decisions worth knowing:

**A table stays text.** It would have been less code to photograph the card
the way a web view is now photographed, but a picture of a table cannot be
selected, searched, or split across a page break — a forty-row table would
arrive as one image that either shrinks to nothing or runs off the paper.
So the styles are written as cell attributes and the text stays text.

**The colours are re-grounded for paper.** The card's palette is built for
a dark grid; the same fills on white would print "low" as a near-black
block and put light auto-text on a white page. `table_format.for_paper`
maps each style onto the page — same hue, same gradient direction, white
underneath (pass ``paper=False`` for a ground that is already dark).

Qt-free, and pandas is imported inside the functions, as everywhere in
core.
"""
from __future__ import annotations

import json
import math
import re
from html import unescape

from flograph.core.report import format_scalar
from flograph.core.table_format import (CellStyle, column_layout,
                                        column_matches, column_stats,
                                        evaluate_column, evaluate_rows,
                                        for_paper, row_height_of, sort_order,
                                        spark_projection, split_rules,
                                        visible_columns, wraps_text)
from flograph.core import sparkline

#: Rows shown before a table is cut with a note. The same default
#: frame_to_markdown uses — a report that quietly showed the first 30 of
#: 4000 rows would be a lie either way.
MAX_ROWS = 30

#: How wide the bar's track is, in points — fixed, not a percentage of the
#: cell. A percentage makes the *cell* greedy: Qt hands the column whatever
#: the nested table asks for, then squeezes the value beside it until "412"
#: wraps to "41 / 2". A fixed track leaves the value cell content-sized, so
#: the number always fits, and every bar in the column is still drawn
#: against the same length. Narrower tables get a shorter track (see
#: _track_width) — at half a page the bars are the greedy part, and a bar
#: is worth less than the column it would squeeze.
BAR_TRACK = 54
MIN_BAR_TRACK = 22

#: Below this table width, in points, the bar goes *under* its value
#: instead of beside it. Side by side reads better and is what a full-width
#: table gets; but the two share one line's width, and on a narrow table Qt
#: pays for that by wrapping the number itself — "412" comes out as three
#: stacked digits, which costs more than the row of height the stacked form
#: costs. See _bar.
STACK_BELOW = 380

#: The track a bar is drawn in. Light enough to sit under a table's rules
#: without being mistaken for a filled cell.
BAR_TRACK_COLOR = "#eceef1"

#: A bar's colour when its rule names none.
BAR_COLOR = "#3b6299"

#: Added to a bar column's measured value width: a width exactly the widest
#: text's leaves nothing for a bold rule, or for a font that sets a hair
#: wider on the page than it measured.
VALUE_SLACK = 4

#: The value cell's own right padding, which Qt counts inside a stated
#: width — so the width written is the text's plus this.
VALUE_PADDING = 6


def frame_to_html(frame, rules=(), hidden=(), shown=(),
                  max_rows: int = MAX_ROWS,
                  width: "int | None" = None, paper: bool = True,
                  font_pt: "float | None" = None, marker: str = "",
                  text_width=None, grand=None, baked=None,
                  live: bool = False) -> str:
    """`frame` as an HTML table carrying `rules` as cell styling.

    `hidden` and `shown` are the card's column projection — what to drop
    and what to keep, in the order to keep it (patterns allowed in both);
    `width`
    is how wide the table should sit, in points, so an embed's `width=`
    reaches a table as well as a chart. Rows past `max_rows` are cut with
    a note, exactly as the markdown form cuts them.

    `font_pt` sets the whole table's text size — an embed's `scale=`, and
    the knob `fit` turns to get a table into the room left on a page.
    `marker` is an invisible string tucked into the first header cell so
    the renderer can find *this* table in the laid-out document and
    measure it; it prints as nothing.

    `text_width(text, font_pt)` says how wide plain text sets, for the
    renderer to pass in — core has no fonts to ask. With it, every data bar
    in a column gives its value the same width, the widest one's, so the
    tracks start level and the bars read by length (U2). Without it, or when
    it returns None, each value cell is sized by its own text as it always
    was: a guessed width has nothing to catch a short guess, and the markup
    that does catch one crashed Qt in a process with no GUI application.

    Total rows and groups (core/table_totals.py) are laid out the way the
    card lays them out, from the same functions: `grand` is a matrix's true
    totals and `baked` the rows Totals in output wrote into the table,
    which come out again before the rows are laid out.

    `live` writes the table for a browser rather than for Qt: every group
    is laid out, folded or not, and each total and group row says what it
    is (`data-fg-kind`, `data-fg-level`, `data-fg-folded`) so the page's
    script can fold it. Qt would drop those attributes — which is why a
    live table is written straight into the finished HTML (see
    ui/report/live.py), never through the document.
    """
    frame = _as_frame(frame)
    if frame is None:
        return "> *(not a table)*"
    from flograph.core import table_totals as tt
    if baked:
        frame = tt.strip_baked(frame, baked)
    plan = tt.plan_from_rules(rules, frame)
    if plan.grouped:
        # the card's projection: a group's value is written in its header
        hidden = list(hidden) + [c for c in plan.group_by
                                 if c not in (shown or ())]
    # a spark may add a column and put away the ones it reads — the same
    # function the card calls, before the projection that has to see both
    frame, rules, spark_hidden = spark_projection(frame, rules)
    if spark_hidden:
        hidden = list(hidden) + spark_hidden
    # again, now the sparks' months are names: a spark drawn on the total
    # rows needs them totalled there (table_totals.Plan.feeds)
    plan = tt.plan_from_rules(rules, frame)
    # the same projection the card applies, from the same function: a
    # printed table showing different columns from the dashboard it came
    # off is the exact failure this whole module exists to avoid
    # column headings (core/table_bands.py), laid out as the card lays
    # them out when the table arrives: a folded heading prints its one
    # column, and a summary or a stub is a column added to the frame
    from flograph.core import table_bands as tb
    frame, carried = tb.with_carried(frame, grand)
    if carried:
        hidden = list(hidden) + carried
    band_plan = tb.plan_from_rules(rules)
    tree = None
    if band_plan.active:
        names = [str(c) for c in frame.columns]
        tree = tb.resolve(band_plan, visible_columns(names, shown, hidden),
                          names)
        if tree:
            frame = tb.with_faces(frame, tree)
            hidden = list(hidden) + tree.synthetic_names()
            plan = tt.plan_from_rules(rules, frame)
    columns = visible_columns(frame.columns, shown, hidden)
    if not columns:
        return "> *(no columns)*"
    arrangement = None
    # A live table folds its headings in the page, so it carries every
    # column any fold state shows — members and faces — and a description
    # of the headings for the page's script to lay out (web_columns).
    bands = None
    if tree and live:
        order = tb.web_columns(tree, columns)
        columns = [name for name, _ in order]
        bands = _bands_meta(tree, order)
    elif tree:
        arrangement = tb.arrange(tree, columns)
        columns = arrangement.names

    # Before the row cut, not after: `rows=`/`fit` keep the *top* of the
    # table, so sorting afterwards would print an arbitrary thirty rows
    # neatly ordered among themselves — which looks right and is wrong.
    order = sort_order(rules)
    if order:
        from flograph.core.table_sort import sorted_frame
        frame = sorted_frame(frame, order[0], order[1])

    arranged = None
    if plan.active:
        try:
            arranged = tt.build_layout(frame, plan, grand=grand,
                                       expand_all=live)
        except Exception:
            arranged = None
    if arranged is not None:
        total = len(arranged)
        entries = arranged.entries[:max_rows]
        shown = frame.take(entries[entries >= 0])
    else:
        total = len(frame)
        shown = frame.head(max_rows) if total > max_rows else frame
    styles = _cell_styles(frame, shown, columns, rules, paper)
    numeric = {c: _is_numeric(frame[c]) for c in columns}
    track = _track_width(width)
    stacked = bool(width) and int(width) < STACK_BELOW
    # Beside its value, every bar in a column starts where the widest value
    # ends. Under its value (stacked), they already start level.
    value_widths = ({} if stacked else
                    _value_widths(shown, columns, styles, font_pt, text_width))

    # `width` / `align` / `label` rules shape the printed table the same
    # way they shape the card — a report that reads differently from the
    # dashboard it came off is what this whole path exists to avoid
    layout = column_layout(rules, columns)
    # how wide each column's sparks may be, from the room the table has
    rooms = _spark_rooms(shown, columns, styles, width, font_pt, text_width,
                         layout)

    size = f' width="{int(width)}"' if width else ""
    text_size = f' style="font-size:{font_pt:g}pt"' if font_pt else ""
    # `wrap` on a live table: the page's CSS lets its cells wrap, which a
    # theme's `white-space: nowrap` had stopped (flograph issue #135). Qt
    # wraps a printed table's cells by itself.
    wrap = " fg-wrap" if live and wraps_text(rules) else ""
    out = [f'<table{size}{text_size} class="flograph-table{wrap}"><thead>']
    depth = arrangement.depth if arrangement is not None else 0
    # one row per level of heading, then the names: [(position, cell)]
    head_rows: list = [[] for _ in range(depth + 1)]

    def spanned(covered: int) -> str:
        """A cell standing in every heading row below `covered`."""
        rows = depth + 1 - covered
        return f' rowspan="{rows}"' if rows > 1 else ""

    lead = bool(arranged is not None and plan.grouped)
    if lead:
        head_rows[0].append(
            (-1, f"<th{spanned(0)}>{_escape(' › '.join(plan.group_by))}"
                 f"</th>"))
    faces = arrangement.faces if arrangement is not None else {}
    for index, column in enumerate(columns):
        entry = layout.get(str(column))
        align = _align_attr(entry, numeric[column])
        # Qt's rich text takes a column's width off the first row that
        # states one, and the header is that row
        fixed = f' width="{entry.width}"' if entry and entry.width else ""
        if live and entry and entry.width:
            # a browser takes `width=` as a floor; the column is held to it
            # by its header and by every cell's box (_fixed_box)
            inner = _fixed_width(entry.width)
            fixed = (f' style="width:{inner}px;min-width:{inner}px;'
                     f'max-width:{inner}px"')
        label = entry.label if entry and entry.label else str(column)
        if not (entry and entry.label) and column in faces:
            label = tb.face_header(tree, arrangement, column) or label
        elif not (entry and entry.label) and bands and column in bands["labels"]:
            label = bands["labels"][column] or label
        covered = (max((sp.level + 1 for sp in arrangement.spans
                        if sp.start <= index < sp.end), default=0)
                   if arrangement is not None else 0)
        head_rows[covered].append(
            (index, f"<th{align}{fixed}{spanned(covered)}>"
                    + (_fixed_box(_escape(label), entry.width)
                       if live and entry and entry.width
                       else _escape(label)) + "</th>"))
    for span in (arrangement.spans if arrangement is not None else ()):
        wide = span.end - span.start
        cols = f' colspan="{wide}"' if wide > 1 else ""
        head_rows[span.level].append(
            (span.start, f'<th align="center"{cols}>{_escape(span.label)}'
                         f'</th>'))
    for level, cells in enumerate(head_rows):
        cells.sort(key=lambda c: c[0])
        html = [cell for _, cell in cells]
        if level == 0 and html:
            # the marker rides in the first header cell rather than in a
            # paragraph of its own, which would print as a blank line
            at = html[0].index(">") + 1
            html[0] = html[0][:at] + marker + html[0][at:]
        out.append("<tr>" + "".join(html) + "</tr>")
    out.append("</thead><tbody>")
    table_height = row_height_of(rules)
    # each column read once: `shown[column].iloc[row]` per cell was 10,000
    # frame lookups for a 500-row table. `.array[row]` boxes a value
    # exactly as `iloc` does (a Timestamp stays a Timestamp).
    arrays = {column: shown[column].array for column in columns}
    specials = (_special_rows(arranged, plan, columns, rules, paper)
                if arranged is not None else {})
    if arranged is not None:
        sequence = [(int(e), None) if e >= 0
                    else (None, arranged.specials[-e - 1])
                    for e in entries.tolist()]
    else:
        sequence = [(r, None) for r in range(len(shown))]
    data_row = -1
    for _pos, special in sequence:
        if special is not None:
            tr = _special_tr(special, plan, columns, specials, numeric,
                             layout_rules=layout_rules_of(rules, columns),
                             lead=lead, rules=rules, live=live,
                             spill=not bands)
            if live:
                tr = _live_tr(special, plan) + tr[len("<tr>"):]
            out.append(tr)
            continue
        data_row += 1
        row = data_row
        if lead:
            out.append("<tr><td></td>")
            out.extend(_data_cells(row, columns, arrays, styles, numeric,
                                   track, stacked, layout, value_widths,
                                   rooms, table_height, font_pt, live))
            out.append("</tr>")
            continue
        # Qt's rich text has no row height to set — `height` on a row or a
        # cell, as an attribute or as CSS, is ignored — but it honours a
        # cell's top and bottom padding. So a tall row is made of padding.
        asked = _asked_height(row, columns, styles, table_height)
        pad = (_row_padding(asked, row, columns, styles, font_pt)
               if asked else None)
        out.append("<tr>")
        for column in columns:
            entry = layout.get(str(column))
            out.append(_cell(arrays[column][row],
                             styles.get((row, column)),
                             numeric[column], track, stacked,
                             align=entry.align if entry else None,
                             value_width=value_widths.get(column),
                             spark_room=rooms.get(column),
                             pad=pad, row_height=asked, live=live,
                             fixed=entry.width if entry else None))
        out.append("</tr>")
    out.append("</tbody></table>")
    if bands:
        from html import escape as _attr
        meta = {"lead": lead, "heads": bands["heads"], "cols": bands["cols"]}
        out[0] = out[0].replace(
            ' class="flograph-table',
            ' data-fg-bands="'
            f'{_attr(json.dumps(meta), quote=True)}" class="flograph-table',
            1)
    if total > max_rows:
        # the marker rides in the note as well as the header: a table that
        # is rebuilt shorter has to take its own "showing N of M" with it,
        # or the page ends up carrying both counts
        out.append(f"<p><i>{marker}Showing {max_rows:,} of "
                   f"{total:,} rows.</i></p>")
    return "".join(out)


def _data_cells(row, columns, arrays, styles, numeric, track, stacked,
                layout, value_widths, rooms, table_height, font_pt,
                live: bool = False) -> list:
    """A data row's `<td>`s — the loop body of frame_to_html, for a grouped
    table whose rows start with an empty group cell."""
    asked = _asked_height(row, columns, styles, table_height)
    pad = (_row_padding(asked, row, columns, styles, font_pt)
           if asked else None)
    cells = []
    for column in columns:
        entry = layout.get(str(column))
        cells.append(_cell(arrays[column][row], styles.get((row, column)),
                           numeric[column], track, stacked,
                           align=entry.align if entry else None,
                           value_width=value_widths.get(column),
                           spark_room=rooms.get(column),
                           pad=pad, row_height=asked, live=live,
                           fixed=entry.width if entry else None))
    return cells


def layout_rules_of(rules, columns) -> dict:
    return column_layout(rules, columns)


def _special_rows(layout, plan, columns, rules, paper) -> dict:
    """{id(special): {column: CellStyle}} for every total and group row,
    evaluated a kind at a time as the card does."""
    from flograph.core import table_totals as tt
    names = [str(c) for c in columns]
    where = None if plan.grouped else tt.label_column(plan, names)

    def values_of(s):
        row = dict(s.values)
        if where is not None and where not in row:
            row[where] = s.label
        return row
    out: dict = {}
    for kind in ("total", "group", "subtotal"):
        of_kind = [s for s in layout.specials if s.kind == kind]
        if not of_kind:
            continue
        try:
            styles = tt.special_styles(of_kind, kind, rules, names, values_of)
        except Exception:
            styles = [{} for _ in of_kind]
        for s, found in zip(of_kind, styles):
            out[id(s)] = {name: (for_paper(style) if paper else style)
                          for name, style in found.items()}
    return out


def _special_tr(special, plan, columns, specials, numeric, layout_rules,
                lead: bool, rules, live: bool = False,
                spill: bool = True) -> str:
    """A total or group row as a `<tr>`.

    With `spill`, the lead cell's label runs on over the empty cells after
    it — a group row with no totals is blank across the row, so a long
    group name takes that room rather than widening the lead column — and
    stops at the first cell that holds a total (flograph issue #136). A
    live table with column headings passes False: its script folds columns
    by cell position, which a span would throw out."""
    import dataclasses

    from flograph.core import table_totals as tt
    names = [str(c) for c in columns]
    found = specials.get(id(special), {})
    first = found.get(names[0]) if names else None
    cells = ["<tr>"]
    where = None if plan.grouped else tt.label_column(plan, names)
    rest = []
    for column, name in zip(columns, names):
        style = found.get(name)
        if name in special.values:
            text = tt.cell_text(special.values[name], plan.how(name), rules,
                                name)
        elif special.kind == "total" and name == where:
            text = special.label
        else:
            text = ""
        entry = layout_rules.get(name)
        rest.append(_cell(None, dataclasses.replace(style, text=text or " ")
                          if style is not None else None,
                          numeric[column] and name in special.values,
                          align=entry.align if entry else None, live=live,
                          fixed=entry.width if entry else None))
    # how many cells after the lead its label covers: up to the first one
    # that shows anything — a total, or a spark or icon on a group row
    spread = 0
    if lead and spill:
        while spread < len(rest) and _blank_cell(rest[spread]):
            spread += 1
    if lead:
        indent = "\u00a0" * 4 * max(0, special.level)
        if special.kind == "group":
            text = f"{indent}{special.label} ({special.count:,})"
        elif special.kind == "subtotal":
            text = f"{indent}{special.label}"
        else:
            text = special.label
        style = first
        td = _cell(None, dataclasses.replace(style, text=text)
                   if style is not None else None, False, live=live)
        if spread:
            td = f'<td colspan="{spread + 1}"' + td[len("<td"):]
        cells.append(td)
    cells.extend(rest[spread:])
    cells.append("</tr>")
    return "".join(cells)


_CELL_TAGS_RE = re.compile(r"<(?!img\b|svg\b|i\b)[^>]*>", re.IGNORECASE)


def _blank_cell(td: str) -> bool:
    """Does this `<td>` show nothing — no text, picture or bar? Its colour
    alone does not count: a group row is one colour across."""
    inner = _CELL_TAGS_RE.sub("", td)
    return not inner.replace("&nbsp;", "").replace("\u00a0", "").strip()


def _bands_meta(tree, order) -> dict:
    """The headings of a live table, as its page script reads them: each
    heading's label, parent and starting fold, and for each column the
    headings over it and the one it is the face of (ui/report/live.py lays
    them out the way table_bands.arrange does)."""
    paths = list(tree.headings)
    ids = {path: i for i, path in enumerate(paths)}
    heads = [{"label": tree.headings[p].label,
              "parent": ids.get(p[:-1], -1),
              "folded": tree.headings[p].start_folded} for p in paths]
    cols = [{"chain": [ids[p] for p in role["chain"] if p in ids],
             "face": ids.get(role["face_of"], -1)
             if role["face_of"] is not None else -1,
             "pure": role["pure"]} for _, role in order]
    from flograph.core import table_bands as tb
    labels = {name: tb.face_label(tree, role["face_of"])
              for name, role in order if role["pure"]}
    return {"heads": heads, "cols": cols, "labels": labels}


def _live_tr(special, plan) -> str:
    """The opening tag of a total or group row in a live table — what the
    page's script reads to fold a group (see ui/report/live.py). A group
    starts folded the way the card's `groups` rule says; the reader's own
    clicks on the card are not carried, since the page is a fresh reading."""
    from flograph.core import table_totals as tt
    folded = (' data-fg-folded="1"' if special.kind == "group"
              and tt.is_collapsed(plan, special.level, special.key, ())
              else "")
    return (f'<tr data-fg-kind="{special.kind}" '
            f'data-fg-level="{special.level}"{folded}>')


def _align_attr(entry, numeric: bool) -> str:
    """The `align=` for a header: what a rule asked for, else the dtype's
    own habit (numbers right, everything else left)."""
    if entry is not None and entry.align:
        return f' align="{entry.align}"'
    return ' align="right"' if numeric else ""


def _track_width(width: "int | None") -> int:
    """How long a data bar may be, given the room the table has.

    A tenth of the table per bar: enough to compare lengths at a glance,
    little enough that a table placed at `width=50%` spends its width on
    the figures rather than on the decoration beside them.
    """
    if not width:
        return BAR_TRACK
    return max(MIN_BAR_TRACK, min(BAR_TRACK, int(width) // 10))


def _as_frame(frame):
    """A DataFrame from a DataFrame or a Series, or None."""
    if frame is None:
        return None
    if hasattr(frame, "to_frame") and not hasattr(frame, "columns"):
        return frame.to_frame()
    return frame if hasattr(frame, "columns") else None


def _is_numeric(series) -> bool:
    try:
        from pandas.api.types import is_numeric_dtype
        return bool(is_numeric_dtype(series))
    except Exception:
        return False


def _cell_styles(frame, shown, columns, rules, paper: bool) -> dict:
    """(row, column) -> the CellStyle to draw, already grounded for paper.

    The composition is the card's, rule for rule: every rule that touches a
    cell is applied in the order it was written, so a later line wins over
    an earlier one and a whole-row highlight sits under a cell one (see
    ui/inspector/pandas_model._cell_style). The *stats* come from the whole
    column and the *styles* from the rows on show, so a heatmap of the
    first 30 of 4000 rows is still shaded against the real range.
    """
    rules = [r for r in (rules or []) if r.mode != "hide"]
    if not rules or shown is None or not len(shown):
        return {}
    column_rules, row_rules = split_rules(rules)
    order = {id(rule): index for index, rule in enumerate(rules)}

    parts: dict = {}         # (row, column) -> [(rule order, CellStyle)]

    def add(row: int, column, index: int, style) -> None:
        if style is not None:
            parts.setdefault((row, column), []).append((index, style))

    for column in columns:
        name = str(column)
        stats = None
        for rule in column_rules:
            if rule.columns and not column_matches(rule.columns, name):
                continue
            if stats is None:
                stats = column_stats(frame[column])
            evaluated = evaluate_column(shown[column], [rule], stats,
                                        frame=shown, pool_frame=frame)
            for row, style in enumerate(evaluated):
                add(row, column, order[id(rule)], style)
    for rule in row_rules:
        for row, style in enumerate(evaluate_rows(shown, [rule],
                                                  pool_frame=frame)):
            for column in columns:
                add(row, column, order[id(rule)], style)

    final: dict = {}
    for key, found in parts.items():
        found.sort(key=lambda pair: pair[0])
        style = None
        for _index, part in found:
            style = part.over(style)
        final[key] = for_paper(style) if paper else style
    return final


def _cell_text(value, style: "CellStyle | None",
               spark_room: "dict | None" = None,
               row_height: "int | None" = None,
               align: "str | None" = None, live: bool = False) -> str:
    """A cell's text as HTML: formatted, escaped and decorated. `align` is
    where the value sits when marks pinned to the right take a slot of
    their own beside it (see `_decorate`)."""
    text = _escape(_text(value, style))
    if style is not None:
        text = _decorate(text, style, spark_room, row_height, align, live)
    return text


#: A report table cell's own top and bottom padding (REPORT_CSS), which a
#: tall row's padding is never less than.
CELL_PAD_Y = 3

#: A report table cell's border (REPORT_CSS), which a cell with a style of
#: its own has to repeat or lose.
CELL_BORDER = "1px solid #999"

#: How much shorter than its row a spark on the value's line is drawn, so a
#: grown line does not touch the rules above and below it.
ROW_SPARK_INSET = 10


def _asked_height(row, columns, styles, table_height) -> "int | None":
    """How tall this row was asked to be: the tallest a highlight's `height`
    asks of any of its cells, else the table's `height` line."""
    heights = [style.row_height for style in
               (styles.get((row, column)) for column in columns)
               if style is not None and style.row_height]
    return max(heights) if heights else table_height


def _row_padding(asked: int, row, columns, styles, font_pt) -> float:
    """Top and bottom padding that makes a row about `asked` tall.

    The row's content is estimated rather than measured — a line of text at
    the table's size, a stacked line for a mark above or below, a spark
    grown to the row — and the padding is what is left, split in two. Never
    less than the cell's own padding: a height shorter than the content is
    as short as the content, on paper as on the card.
    """
    line = float(font_pt or 11.0) * 1.6
    tallest = line
    for column in columns:
        style = styles.get((row, column))
        if style is None:
            continue
        middle = line
        for d in style.decorations:
            if (getattr(d, "spark", None) is not None
                    and d.where not in ("above", "below")):
                middle = max(middle, asked - ROW_SPARK_INSET)
            elif ((getattr(d, "image", None) or getattr(d, "size", None))
                    and d.where not in ("above", "below")):
                middle = max(middle, _mark_height(d, asked))
        stacked = 0.0
        for place in ("above", "below"):
            marks = style.at(place)
            if not marks:
                continue
            sparks = [d.spark for d in marks
                      if getattr(d, "spark", None) is not None]
            pictures = [_mark_height(d) for d in marks
                        if getattr(d, "image", None)
                        or (getattr(d, "size", None)
                            and getattr(d, "spark", None) is None)]
            stacked += max([sparkline.PAPER_LINE_HEIGHT * (2 if s.tall else 1)
                            for s in sparks] + pictures + [line])
        tallest = max(tallest, middle + stacked)
    return round(max(CELL_PAD_Y, (asked - tallest) / 2), 1)


#: What Qt spends on a table cell beyond its content, per column, in the
#: document's units: the report's `padding: 3px 7px`, the 1px rule between
#: columns, and a little rounding.
CELL_ROOM = 16

#: Between a spark and the value beside it — the gap, and the space the
#: two are joined with.
SPARK_GAP = 12

#: The share of a table's spare width handed to its sparks. Not all of it:
#: the text is measured in a font that is near the page's rather than
#: exactly it, and a table promised a hair more than it has is one Qt
#: squeezes by breaking words ("Nort / h") — far worse than a spark a few
#: points shorter than it could have been.
SPARK_SHARE = 0.9

#: Headers set bold, which is wider than the regular text they are
#: measured in.
BOLD_WIDER = 1.15


def _spark_rooms(shown, columns, styles, width, font_pt, text_width,
                 layout) -> dict:
    """column -> {"beside": width, "alone": width} for its sparks, on paper.

    A spark on the card is drawn into the cell it has; on paper it is a
    picture of a stated size, and a fixed size left a wide column mostly
    empty round a small line. So the room is worked out from the table:

    * a column with no spark keeps what its widest text needs (or what a
      `width` rule gives it) and no more;
    * what the table has left is shared between the columns that draw a
      spark;
    * a spark **beside** a value gets its column's share less the widest
      value in the column — one width for the whole column, so the sparks
      in it line up; one standing **alone** (in place of the value, above
      or below it) gets the whole share.

    Empty without a table width to share out, and then every spark takes
    the fixed defaults. The text is measured with `text_width` when the
    renderer supplies it and estimated from its length when it does not.
    """
    if not width or shown is None or not len(shown):
        return {}

    def has_spark(column) -> bool:
        return any(getattr(d, "spark", None) is not None
                   for row in range(len(shown))
                   for d in getattr(styles.get((row, column)),
                                    "decorations", ()) or ())

    sparked = [c for c in columns if has_spark(c)]
    if not sparked:
        return {}
    size = float(font_pt or 11.0)

    def measure(text: str) -> float:
        if not text:
            return 0.0
        got = text_width(text, font_pt) if text_width is not None else None
        return float(got) if got else len(text) * size * 0.55

    widest: dict = {}
    natural: dict = {}
    for column in columns:
        entry = layout.get(str(column))
        label = entry.label if entry and entry.label else str(column)
        values = max((measure(_text(shown[column].iloc[row],
                                    styles.get((row, column))))
                      for row in range(len(shown))), default=0.0)
        widest[column] = values
        natural[column] = (float(entry.width) if entry and entry.width
                           else max(measure(label) * BOLD_WIDER, values))

    taken = sum(natural[c] + CELL_ROOM for c in columns if c not in sparked)
    share = ((float(width) - taken) * SPARK_SHARE / len(sparked)
             - CELL_ROOM)

    def fit(room: float) -> float:
        return round(max(sparkline.PAPER_MIN_WIDTH,
                         min(sparkline.PAPER_MAX_WIDTH, room)), 1)

    rooms = {}
    for column in sparked:
        entry = layout.get(str(column))
        budget = float(entry.width) if entry and entry.width else share
        rooms[column] = {"beside": fit(budget - widest[column] - SPARK_GAP),
                         "alone": fit(budget)}
    return rooms


def _value_widths(shown, columns, styles, font_pt, text_width) -> dict:
    """column -> the width every data bar in it gives its value.

    Each bar is a little table of its own, value then track, and a value
    cell sized by its own text started `1`'s track further left than
    `412`'s — so a column of bars could not be read by length, which is the
    one thing a bar is for (U2). One width per column, the widest value's,
    puts every track at the same place.
    """
    out = {}
    for column in columns:
        widest = 0.0
        for row in range(len(shown)):
            style = styles.get((row, column))
            if style is None or style.bar is None:
                continue
            width = _set_width(_cell_text(shown[column].iloc[row], style),
                               font_pt, text_width)
            if not width:
                # one value that could not be measured and the column cannot
                # promise a width to any of them
                widest = 0.0
                break
            widest = max(widest, width)
        if widest > 0:
            out[column] = int(math.ceil(widest)) + VALUE_SLACK
    return out


def _set_width(html: str, font_pt, text_width) -> float:
    """How wide a cell's HTML sets as text, as the caller measured it — 0
    when there is nothing to measure with (see frame_to_html)."""
    plain = unescape(re.sub(r"<[^>]+>", "", html))
    if not plain or text_width is None:
        return 0.0
    measured = text_width(plain, font_pt)
    return float(measured) if measured is not None else 0.0


def _cell(value, style: "CellStyle | None", numeric: bool,
          track: int = BAR_TRACK, stacked: bool = False,
          align: "str | None" = None,
          value_width: "int | None" = None,
          spark_room: "dict | None" = None,
          pad: "float | None" = None,
          row_height: "int | None" = None,
          live: bool = False, fixed: "int | None" = None) -> str:
    """One `<td>`: the value, plus whatever the rules said about it.
    `pad` is the top and bottom padding that makes its row as tall as a
    `height` asked; `row_height` is that height, which a spark grows into.
    `live` writes it for a browser (see frame_to_html); `fixed` is the
    column's `width` rule, which a browser is held to (see _fixed_box)."""
    text = _cell_text(value, style, spark_room, row_height,
                      align or ("right" if numeric else None), live)
    if style is not None and style.bar is not None and live:
        # the value takes the cell's own alignment, so it stays right
        text = _live_bar(text, style, stacked)
    elif style is not None and style.bar is not None:
        text = _bar(text, style, numeric, track, stacked, value_width)
        numeric = False       # the bar table fills the cell; don't re-align
    css = []
    if pad is not None:
        css.append(f"padding-top:{pad:g}px;padding-bottom:{pad:g}px")
    if style is not None:
        if style.bg:
            css.append(f"background-color:{style.bg}")
        if style.fg:
            css.append(f"color:{style.fg}")
        if style.bold:
            css.append("font-weight:bold")
    if css and not live:
        # Qt's rich text takes a cell's own style *over* the report
        # stylesheet's border width: give a cell any inline style at all — a
        # `height`'s padding, a fill, a colour — and its grid lines went,
        # keeping only their colour (a probe, not a guess). So a styled cell
        # says its border again, the same one REPORT_CSS gives every cell.
        # A browser page has no such grid, so a live cell does not: there
        # the restated line boxed exactly the cells a rule had touched.
        css.insert(0, f"border:{CELL_BORDER}")
    attrs = f' style="{";".join(css)}"' if css else ""
    if style is not None and style.tooltip:
        # `title` is what a browser shows on hover, so a note survives Open
        # in Browser and the exported HTML. On paper it prints as nothing,
        # which is the honest answer: paper has no hover.
        attrs += f' title="{_escape(style.tooltip)}"'
    if align:
        placement = f' align="{align}"'          # an `align` rule was explicit
    elif style is not None and style.hide_value and style.decorations:
        # an icon standing in for the value centres, as the grid centres it
        placement = ' align="center"'
    else:
        placement = ' align="right"' if numeric else ""
    if live and fixed:
        text = _fixed_box(text, fixed)
    return f"<td{placement}{attrs}>{text}</td>"


#: A live cell's side padding (LIVE_CSS `padding: 3px 9px`), which a
#: `width` rule — the whole column on the card — includes.
LIVE_CELL_PAD_X = 9


def _fixed_width(width: int) -> int:
    """The content width a live column of `width` card pixels gets."""
    return max(8, int(width) - 2 * LIVE_CELL_PAD_X)


def _fixed_box(html: str, width: int) -> str:
    """A live cell's content held to its column's `width` rule.

    A browser reads `width` on a header cell as a hint: the column took
    whatever its widest content asked, or whatever spare room a 100% table
    handed it, and the rule only ever made a column *wider*. A box that
    is never wider than the rule caps what the content asks; long text
    wraps inside it, and a run too wide to wrap is cut at its edge rather
    than spilling into the next column (`.fg-fixed` in LIVE_CSS).
    """
    return (f'<div class="fg-fixed" style="max-width:{_fixed_width(width)}'
            f'px">{html}</div>')


def _bar(text: str, style: CellStyle, numeric: bool,
         track_width: int = BAR_TRACK, stacked: bool = False,
         value_width: "int | None" = None) -> str:
    """A data bar and its value.

    Beside the value, not behind it: the card paints the bar under the text
    with a delegate, and Qt's rich text has no way to say that. A
    percentage-width cell is the one proportional shape it *does*
    understand, so the value keeps its own column and the bar gets a fixed
    track beside it — the length still says what the card's says.

    `stacked` puts the bar on a line of its own under the value, for a
    table too narrow to give them a line each (see STACK_BELOW). Taller,
    but the alternative is Qt wrapping the number to make room.
    """
    fraction = max(-1.0, min(1.0, float(style.bar)))
    colour = style.bar_color or BAR_COLOR
    align = ' align="right"' if numeric else ""
    track = (_centred_track(fraction, colour) if style.bar_mode == "center"
             else _left_track(fraction, colour))
    if stacked:
        where = "right" if numeric else "left"
        return f'<div align="{where}">{text}</div>{track}'
    if not text:
        # `only`: no value to sit beside, so the track is the cell — the
        # whole column wide, as the card draws it. Given the value's empty
        # cell and a fixed track instead, a column wider than the track
        # left the bar stranded at one side of it.
        return track
    # No width on the outer table. The value cell states the width its
    # whole column measured (see _value_widths), so every track starts at
    # the same place, and `white-space:nowrap` is what makes stating one
    # safe: a stated width that came up short used to have Qt stack "412"
    # as "4 / 1 / 2", where now it only widens that one row. Given no width,
    # the cell is sized by its own text, as it always was.
    if value_width:
        value_cell = (f'<td{align} width="{value_width + VALUE_PADDING}" '
                      f'style="border:none;padding:0 {VALUE_PADDING}px 0 0;'
                      f'white-space:nowrap">{text}</td>')
    else:
        value_cell = (f'<td{align} style="border:none;padding:0 6px 0 0">'
                      f'{text}</td>')
    return (f'<table cellspacing="0" cellpadding="0"><tr>{value_cell}'
            f'<td width="{track_width}" style="border:none;padding:0">'
            f"{track}</td></tr></table>")


def _live_bar(text: str, style: CellStyle, stacked: bool = False) -> str:
    """A data bar for a browser: the value, then a track drawn by one
    gradient (`.fg-db` in live.py's LIVE_CSS) — not the two tables in a
    cell that `_bar` needs for Qt, which came to ~390 bytes a cell.

    The filled run is `--a` to `--b` along the track: from the start for an
    ordinary bar, from the middle either way for a centred one. The value
    takes all the room the track leaves, so every track in a column ends
    at the cell's edge and they start level with no widths to measure.
    """
    fraction = max(-1.0, min(1.0, float(style.bar)))
    if style.bar_mode == "center":
        half = max(0, min(50, round(abs(fraction) * 50)))
        start, end = (50 - half, 50) if fraction < 0 else (50, 50 + half)
    else:
        start, end = 0, max(0, min(100, round(abs(fraction) * 100)))
    css = ([f"--a:{start}%"] if start else []) + [
        f"--b:{end}%", f"--c:{style.bar_color or BAR_COLOR}"]
    track = f'<i style="{";".join(css)}"></i>'
    value = f"<span>{text}</span>" if text else ""
    kind = "fg-db fg-under" if stacked else "fg-db"
    return f'<span class="{kind}">{value}{track}</span>'


def _left_track(fraction: float, colour: str) -> str:
    filled = max(0, min(100, round(abs(fraction) * 100)))
    return _track([(filled, colour), (100 - filled, None)])


def _centred_track(fraction: float, colour: str) -> str:
    """A column holding negatives grows from the middle, as the card's
    does, so the sign is visible without reading the number."""
    half = max(0, min(50, round(abs(fraction) * 50)))
    if fraction < 0:
        return _track([(50 - half, None), (half, colour), (50, None)])
    return _track([(50, None), (half, colour), (50 - half, None)])


def _track(cells) -> str:
    """The bar itself: cells of the given widths, coloured or empty.

    A zero-width cell is dropped rather than written — Qt gives an empty
    cell its padding whatever its stated width, so a run of them would
    stretch the track wider than the column it sits in.
    """
    out = ['<table width="100%" cellspacing="0" cellpadding="0"'
           f' bgcolor="{BAR_TRACK_COLOR}"><tr>']
    for width, colour in cells:
        if width <= 0:
            continue
        fill = f' bgcolor="{colour}"' if colour else ""
        out.append(f'<td width="{width}%"{fill} '
                   'style="border:none;padding:0">&nbsp;</td>')
    out.append("</tr></table>")
    return "".join(out)


#: Padding inside a printed lozenge. The card rounds its ends; this cannot
#: — Qt's rich text drops `border-radius` outright, which a render probe
#: confirms rather than assumes. So a pill prints as a coloured block: the
#: colour and the breathing room carry the meaning, the corners do not
#: survive. Getting real ends on paper needs the column printed as a
#: picture, which is the same escape hatch U2's data bars are waiting on —
#: decide it once, for both.
_PILL_PAD = "1px 6px"


def _spark_img(d, room: "dict | None" = None,
               row_height: "int | None" = None) -> str:
    """A sparkline as a picture: an SVG in a `data:` address.

    A picture, where every other format on the page is text, because Qt's
    rich text has nothing that draws a line. A `data:` address because it
    needs no file beside it — it works as it is in a browser and in an
    exported page, and a report swaps it for a token round the markdown
    pass that would otherwise drop it (see ui/report/render.py).

    `room` is what its column can spare (see `_spark_rooms`); a width the
    rule named outright wins over it, and with neither the spark takes the
    fixed defaults.
    """
    spark = d.spark
    beside = d.where in ("left", "right")
    if spark.width:
        width = spark.width * 0.75           # card pixels, as points
    elif room:
        width = room["beside" if beside else "alone"]
    elif beside:
        width = sparkline.PAPER_BESIDE
    else:
        width = sparkline.PAPER_ALONE
    height = ((sparkline.PAPER_LINE_HEIGHT if d.where in ("above", "below")
               else sparkline.PAPER_HEIGHT) * (2 if spark.tall else 1))
    if row_height and d.where not in ("above", "below"):
        # on the value's line a spark grows with a `height` — the same as on
        # the card, where it is drawn into whatever height the row has
        height = max(height, row_height - ROW_SPARK_INSET)
    uri = sparkline.data_uri(spark, width, height)
    if uri is None:
        return ""
    return (f'<img src="{uri}" width="{width:g}" height="{height:g}" '
            f'style="vertical-align:middle" />')


#: How tall a picture with no size of its own is on paper — a line of the
#: table's text, the way it is on the card.
PICTURE_HEIGHT = 13


def _glyph_pt(d) -> float:
    """A sized glyph's text size on paper: its card pixels, as points."""
    return round(d.size * 0.75, 1)


def _mark_height(d, row_height: "int | None" = None) -> float:
    """How tall a mark on the value's line stands: a picture's height, or
    a sized glyph's line — so `icon ✓ 24px` grows its row by itself."""
    if getattr(d, "image", None):
        return _picture_height(d, row_height)
    return round(_glyph_pt(d) * 1.6, 1)


def _picture_height(d, row_height: "int | None" = None) -> float:
    """How tall a picture decoration prints: the size its rule named (card
    pixels, as points), else a line — grown with a `height` on the value's
    line, as a spark is."""
    if d.size:
        return round(d.size * 0.75, 1)
    if row_height and d.where not in ("above", "below"):
        return float(max(PICTURE_HEIGHT, row_height - ROW_SPARK_INSET))
    return float(PICTURE_HEIGHT)


def _picture_img(d, row_height: "int | None" = None) -> str:
    """A picture decoration as the `<img>` its `data:` address already is.

    Sized on both axes from the picture's own header, so the page lays the
    row out before it has decoded a single logo — and a report swaps it for
    a token round the markdown pass, as it does a spark.
    """
    from flograph.core.images import TILE_INSET, picture_aspect, tile_radius
    height = _picture_height(d, row_height)
    width = round(height * picture_aspect(d.image), 1)
    tile, shape = getattr(d, "tile", None), getattr(d, "shape", None)
    if not tile and not shape:
        return (f'<img src="{d.image}" width="{width:g}" height="{height:g}" '
                f'style="vertical-align:middle" />')
    # A tile and a shape are CSS, which a browser draws as asked. Qt's rich
    # text drops all three properties, so a report reads the marker and
    # draws the tile itself (ui/report/render.py) — the same picture on the
    # page as in an exported file.
    pad = round(min(width, height) * TILE_INSET, 1) if tile else 0.0
    css = ["vertical-align:middle",
           f"border-radius:{tile_radius(shape, width, height):g}px"]
    if tile:
        css += [f"background-color:{tile}", f"padding:{pad:g}px"]
    return (f'<img src="{d.image}" width="{width - 2 * pad:g}" '
            f'height="{height - 2 * pad:g}" style="{";".join(css)}" '
            f'data-flograph-tile="{tile or ""};{shape or ""}" />')


def _decor_span(d, spark_room: "dict | None" = None,
                row_height: "int | None" = None) -> str:
    """One decoration as an inline span."""
    if getattr(d, "spark", None) is not None:
        return _spark_img(d, spark_room, row_height)
    if getattr(d, "image", None):
        return _picture_img(d, row_height)
    css = []
    if d.color:
        css.append(f"color:{d.color}")
    if d.size:
        # a glyph sized in its rule: card pixels, as points like a picture
        css.append(f"font-size:{_glyph_pt(d):g}pt")
    if d.pill:
        css.append(f"background-color:{d.pill}")
        css.append(f"padding:{_PILL_PAD}")
    if is_emoji(d.text):
        css.append(f"font-family:{EMOJI_FONTS}")
    attrs = f' style="{";".join(css)}"' if css else ""
    return f"<span{attrs}>{_escape(d.text)}</span>"


#: The fonts an emoji mark is set in, named outright. Qt WebEngine — the
#: app's Web preview — draws an emoji only when its span names a font that
#: has it: under the page's plain `sans-serif`, Qt's `'sans-serif'` on a
#: plain table's spans or a theme's own fonts it left a blank where 🔧 was
#: (a probe, not a guess: the same page in Chrome drew every one). Last,
#: the generic face, for a text symbol in the same mark.
EMOJI_FONTS = ("'Twemoji','Noto Color Emoji','Apple Color Emoji',"
               "'Segoe UI Emoji',sans-serif")

#: Emoji drawn as pictures by default below U+1F000 (Unicode's
#: Emoji_Presentation in the BMP). ✓ ✗ ▲ ● are text and stay in the
#: table's own font.
_BMP_EMOJI = frozenset(
    "⌚⌛⏩⏪⏫⏬⏰⏳⏸⏹⏺☔☕♈♉♊♋♌♍♎♏♐♑♒♓♿⚓⚡⚪⚫⚽⚾⛄⛅⛎⛔⛪⛲⛳⛵⛺⛽"
    "✅✊✋✨❌❎❓❔❕❗➕➖➗➰➿⬛⬜⭐⭕")


def is_emoji(text) -> bool:
    """Whether `text` holds an emoji — a picture character, not a symbol."""
    return any(ord(c) >= 0x1F000 or c == "\ufe0f" or c in _BMP_EMOJI
               for c in str(text or ""))


def _in_a_pill(text: str, style: "CellStyle") -> str:
    """The value wrapped in its own lozenge, if a rule asked for one."""
    if not style.pill or not text:
        return text
    css = [f"background-color:{style.pill}", f"padding:{_PILL_PAD}"]
    if style.pill_fg:
        css.append(f"color:{style.pill_fg}")
    return f'<span style="{";".join(css)}">{text}</span>'


def _decorate(text: str, style: "CellStyle",
              spark_room: "dict | None" = None,
              row_height: "int | None" = None,
              align: "str | None" = None, live: bool = False) -> str:
    """`text` with everything the rules hung on it, arranged as the card
    arranges it: a line above, the value between its side marks, a line
    below. `text` is already escaped; the spans added here are not.

    `above` / `below` are `<br>`-separated lines rather than a nested
    table, because a cell that grows has to grow the row it is in, and a
    line break is the one thing Qt's rich text and a browser agree on.
    """
    if not style.decorations and not style.pill:
        return text

    def span(d) -> str:
        return _decor_span(d, spark_room, row_height)

    def run(marks, ordinary: str = MARK_JOIN) -> str:
        """Marks side by side, each followed by the gap its rule asked
        for — the space between marks, not between marks and value.
        `ordinary` is what goes between two that asked for nothing."""
        out = ""
        for i, d in enumerate(marks):
            drawn = span(d)
            if not drawn:
                continue
            if out:
                out += (ordinary if getattr(marks[i - 1], "gap", None)
                        is None else _mark_gap(marks[i - 1], live))
            out += drawn
        return out

    # A mark and its value are held together by a no-break space: joined by
    # an ordinary one, a column squeezed narrow broke "● 243" at the space,
    # the value went under its icon, and that one cell made its row twice
    # the height of the rows around it.
    inside = _held(run(style.at("in")), live)
    if inside:
        middle = inside                   # `only` / `in` — instead of the value
    else:
        left = run(style.at("left"))
        shown = _in_a_pill(text, style) if text or style.pill else ""
        if left and shown:
            # the join goes inside the held run, so nothing can break
            # between the last mark and the value either
            value = (_held(left + MARK_JOIN, live) + shown if live
                     else left + MARK_JOIN + shown)
        else:
            value = _held(left, live) or shown
        right = _held(run(style.at("right")), live)
        middle = (_pinned_right(value, right, align, live)
                  if value and right
                  else value or right)
    # a line of its own may wrap between its marks, as it always could
    lines = [run(style.at("above"), " "), middle,
             run(style.at("below"), " ")]
    # `<br />`, never a bare `<br>`: Qt's markdown reader, which a report
    # page goes through, throws away the *whole* table a bare `<br>` sits in
    # — no error, the table is simply not on the page. The self-closing
    # spellings survive and break the line all the same (a probe, not a
    # guess: `<br>` 0 tables, `<br/>` and `<br />` 1).
    return "<br />".join(line for line in lines if line)


def _held(marks: str, live: bool) -> str:
    """A run of marks a browser must not break: one `white-space:nowrap`
    span. A no-break space between two pictures was not enough — on a
    standards-mode page Chromium broke at it anyway, so a column took the
    width of one icon, stacked the rest and spilled the value out of the
    cell. Qt's rich text keeps the no-break spaces, so paper is as it was.
    """
    if not live or not marks:
        return marks
    return f'<span style="white-space:nowrap">{marks}</span>'


#: Between the value and the marks pinned to the right of its cell.
RIGHT_MARK_GAP = 6

#: Between a mark and its value, or two marks side by side: a space that
#: does not break, in Qt's rich text and in a browser alike.
MARK_JOIN = "&nbsp;"

#: Holds two marks together with no space at all — `gap 0`. Without it a
#: browser may break between two emoji, which Unicode lets a line do.
WORD_JOINER = "\u2060"

#: Roughly how wide a no-break space sets at a table's text size, in card
#: pixels: what a `gap` is counted out in on paper, which cannot be told
#: a margin.
_NBSP_PX = 4


def _mark_gap(d, live: bool = False) -> str:
    """What goes after mark `d` and before the next one beside it.

    The ordinary gap is one no-break space. A rule's `gap N` is N card
    pixels: exactly, as a margin, on a browser page; on paper, where Qt's
    rich text has no margin on a span, the nearest run of no-break spaces
    — or a narrow one for a gap of a pixel or two. Every spelling keeps
    the marks on one line."""
    gap = getattr(d, "gap", None)
    if gap is None:
        return MARK_JOIN
    if gap == 0:
        return WORD_JOINER
    if live:
        return (f'{WORD_JOINER}<span style="display:inline-block;'
                f'width:{gap}px"></span>{WORD_JOINER}')
    if gap <= 2:
        return "\u202f"                  # narrow no-break space
    return MARK_JOIN * max(1, round(gap / _NBSP_PX))


def _pinned_right(value: str, right: str, align: "str | None",
                  live: bool = False) -> str:
    """The value, then `right` marks held against the cell's right edge.

    The card lays a `right` mark from the cell's edge inwards, so a column
    of sparks beside names of different lengths starts at one place on
    every row. Written as "value, space, spark" the spark followed each
    name wherever it ended instead — ragged down the column, and in a
    browser stretching the table the whole gap opened up after it. A
    full-width row of two cells is the shape both Qt's rich text and a
    browser read the same way (the trick `_bar` uses to line up its
    tracks): the value takes whatever the marks leave, and the marks'
    cell, being no wider than its content, sits against the edge.

    `live`: a browser has flex, so the same shape is two spans in one
    (`.fg-pr` in live.py's LIVE_CSS) rather than a table in the cell.
    """
    if live:
        return (f'<span class="fg-pr"><span>{value}</span>'
                f"<span>{right}</span></span>")
    where = f' align="{align}"' if align else ""
    return ('<table width="100%" cellspacing="0" cellpadding="0"><tr>'
            f'<td{where} style="border:none;padding:0">{value}</td>'
            f'<td align="right" style="border:none;'
            f'padding:0 0 0 {RIGHT_MARK_GAP}px;white-space:nowrap">'
            f"{right}</td></tr></table>")


def _text(value, style: "CellStyle | None") -> str:
    """The cell's text: a `format` rule's version if there is one, else the
    report's ordinary scalar formatting. Missing values stay blank."""
    if style is not None and style.hide_value:
        return ""            # an `only` rule: the format stands in for it
    if style is not None and style.text is not None:
        return str(style.text)
    try:
        if value is None or value != value:      # NaN/NaT; pd.NA raises
            return ""
    except Exception:
        return ""
    return format_scalar(value).replace("\n", " ")


def _escape(text: str) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))
