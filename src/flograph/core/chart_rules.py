"""Chart rules — a text language for styling a Plotly chart, and for the
extra series drawn over it.

Qt-free on purpose, and shared by Show Plotly, Chart per Value (Plotly) and
Plotly Style, so one line means the same thing on all three and a style
travels down a Plotly Style chain as text.

One rule per line; blank lines are skipped and ``#`` starts a comment (a
whole line, or trailing after a rule). A line that cannot be read is
reported and **skipped** — the chart still draws, the way a table's
conditional formatting does::

    title "Revenue by region" center
    axis y title "Units" format ,.0f grid off
    axis x hide title
    legend bottom horizontal
    series total line thick blue as "Total"
    series total from compare dashed grey as "Last year"
    line at 100 dashed red label "Target"
    note "Draft" top right

The verbs, each with its own line:

``series``
    An extra trace over the chart, with its own legend entry. What to plot
    comes first: a **column** of the table, or ``total`` / ``average`` /
    ``min`` / ``max`` / ``count``, worked out across the columns the chart
    already plots (``total of units, revenue`` to choose them). ``from
    compare`` reads the node's second table instead, matched on the chart's
    X column. Then how to draw it: ``line`` (the default), ``dashed``,
    ``dotted``, ``step``, ``area``, ``bars``, ``markers``, ``points``, with
    ``thick``, a colour, ``right`` to put it on a second Y axis, and ``as
    "Label"`` for the legend.

``axis``
    ``axis x|y|y2 …``: ``title "…"``, ``hide title``, ``hide``, ``show``,
    ``hide ticks``, ``format ,.0f``, ``range 0 100``, ``log``, ``grid
    on|off``, ``angle -45``, ``order category ascending``, ``slider``. Any
    number of them on the one line.

``legend``
    ``hide``/``show``, a position (``top``, ``bottom``, ``left``,
    ``right``, ``inside top left`` …), ``horizontal``/``vertical``,
    ``title "…"``, ``hide title``, ``size 12``, ``background #fff``,
    ``border #ccc 1``, ``order reversed``, ``clicks off|isolate``.

``title`` / ``subtitle``
    ``title "Sales" center``.

``line``
    A reference line: ``line at 100 on y dashed red label "Target"``.

``note``
    ``note "Draft" top right``.

``font`` / ``background`` / ``margin`` / ``hover`` / ``bars`` / ``colorbar``
    ``font Georgia 12 #333``, ``background plot #fff``, ``background paper
    transparent``, ``margin 40 20 30 50``, ``hover unified``, ``bars stack
    gap 0.2``, ``colorbar hide``.

``layout`` / ``traces`` / ``config``
    The escape hatches, a JSON object each, handed straight to
    ``update_layout``, ``update_traces`` and the render config — so
    anything plotly can do is reachable from this box, even where there is
    no word for it yet.

Rules run top to bottom, after the node's own settings, so a rule wins over
a setting and a later rule wins over an earlier one.
"""
from __future__ import annotations

import json
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

#: Traffic-light and everyday colour names, matching the chart nodes' own
#: `Color from column`. Anything else (a CSS name, #hex, rgb()) is passed to
#: plotly as written.
BASIC_COLORS = {
    "red": "#ef4444", "amber": "#f59e0b", "orange": "#f97316",
    "yellow": "#eab308", "green": "#22c55e", "blue": "#3b82f6",
    "purple": "#a855f7", "pink": "#ec4899", "brown": "#92400e",
    "black": "#000000", "white": "#ffffff", "gray": "#6b7280",
    "grey": "#6b7280",
}

#: What `series total` can work out across the chart's own Y columns.
AGGREGATES = ("total", "sum", "average", "mean", "min", "max", "count",
              "median")

#: How a series is drawn -> (plotly mode, dash, fill).
SERIES_STYLES = {
    "line": ("lines", None, None),
    "dashed": ("lines", "dash", None),
    "dotted": ("lines", "dot", None),
    "step": ("lines", None, None),
    "area": ("lines", None, "tozeroy"),
    "markers": ("markers", None, None),
    "points": ("markers", None, None),
    "both": ("lines+markers", None, None),
    "bars": ("bars", None, None),
}

LEGEND_POSITIONS = {
    "right": {"x": 1.02, "y": 1.0, "xanchor": "left", "yanchor": "top"},
    "left": {"x": -0.15, "y": 1.0, "xanchor": "right", "yanchor": "top"},
    "top": {"x": 0.5, "y": 1.1, "xanchor": "center", "yanchor": "bottom",
            "orientation": "h"},
    "bottom": {"x": 0.5, "y": -0.2, "xanchor": "center", "yanchor": "top",
               "orientation": "h"},
    "inside top left": {"x": 0.02, "y": 0.98, "xanchor": "left",
                        "yanchor": "top"},
    "inside top right": {"x": 0.98, "y": 0.98, "xanchor": "right",
                         "yanchor": "top"},
    "inside bottom left": {"x": 0.02, "y": 0.02, "xanchor": "left",
                           "yanchor": "bottom"},
    "inside bottom right": {"x": 0.98, "y": 0.02, "xanchor": "right",
                            "yanchor": "bottom"},
}

_CORNERS = ("top left", "top right", "bottom left", "bottom right")

_CATEGORY_ORDERS = (
    "as plotted", "category ascending", "category descending",
    "total ascending", "total descending", "min ascending", "min descending",
    "max ascending", "max descending", "sum ascending", "sum descending",
)


@dataclass
class Rule:
    """One line of the box, read."""

    kind: str
    opts: dict[str, Any] = field(default_factory=dict)
    raw: str = ""
    lineno: int = 0


def colour(text: str) -> str:
    """A colour word as plotly should see it."""
    text = str(text or "").strip()
    return BASIC_COLORS.get(text.lower(), text)


def is_colour(token: str) -> bool:
    token = token.strip()
    return bool(token) and (
        token.lower() in BASIC_COLORS or token.startswith("#")
        or token.lower().startswith(("rgb(", "rgba(", "hsl("))
        or token.lower() in _CSS_COLORS)


#: Enough CSS names that a colour typed without a # is recognised as one
#: rather than read as the next word of the rule. Plotly knows the whole
#: list; this only has to decide "is this token a colour".
_CSS_COLORS = frozenset("""
crimson coral salmon tomato firebrick maroon gold khaki olive lime teal cyan
aqua navy indigo violet magenta fuchsia plum orchid tan beige ivory silver
slategray slategrey lightgray lightgrey darkgray darkgrey dimgray dimgrey
steelblue skyblue royalblue midnightblue seagreen forestgreen darkgreen
springgreen turquoise chocolate sienna peru wheat linen snow transparent
""".split())


def tokens(line: str) -> list[tuple[str, bool]]:
    """The line as (text, was quoted) pairs, quotes removed."""
    out: list[tuple[str, bool]] = []
    for match in re.finditer(r'"([^"]*)"|\'([^\']*)\'|(\S+)', line):
        if match.group(3) is None:
            out.append((match.group(1) if match.group(1) is not None
                        else match.group(2), True))
        else:
            out.append((match.group(3), False))
    return out


def column_name(name: str) -> str:
    """`name` as a rule writes it: bare when it reads back as that one
    column, else in quotes — a space would split it into two words, and a
    word the language uses (`total`, `from`, `right`) would be taken as
    that word instead."""
    name = str(name).strip()
    if len(name) > 1 and name[0] == name[-1] and name[0] in "\"'":
        name = name[1:-1]            # quoted already, by whoever typed it
    reserved = (set(AGGREGATES) | set(SERIES_STYLES)
                | {"of", "from", "as", "right", "left", "thick", "width"})
    if (name and not re.search(r"[\s,\"'#]", name)
            and name.lower() not in reserved):
        return name
    return '"{}"'.format(name.replace('"', "'"))


def strip_comment(line: str) -> str:
    """Drop a trailing `# comment`, leaving a # colour alone."""
    out = []
    quote = None
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "#":
            # a colour is #abc123 with no space before the digits, and it
            # never starts a word on its own
            following = line[index + 1:index + 2]
            if index and line[index - 1] not in " \t" or following.isalnum():
                pass
            else:
                break
        out.append(char)
    return "".join(out)


def parse_rule_lines(text: str) -> list[tuple[str, Optional[Rule],
                                              Optional[str]]]:
    """Every line as ``(raw, Rule | None, error | None)``.

    Blank lines and comments come back as ``(raw, None, None)``, so a
    wizard can edit one line without disturbing the others.
    """
    out = []
    for lineno, raw in enumerate(str(text or "").splitlines(), 1):
        body = strip_comment(raw).strip()
        if not body:
            out.append((raw, None, None))
            continue
        try:
            out.append((raw, _parse_line(body, lineno), None))
        except ValueError as exc:
            out.append((raw, None, str(exc)))
    return out


def parse(text: str) -> tuple[list[Rule], list[str]]:
    """The rules a box holds, and a message for each line that failed."""
    rules, problems = [], []
    for raw, rule, error in parse_rule_lines(text):
        if rule is not None:
            rules.append(rule)
        elif error:
            problems.append(error)
    return rules, problems


def _parse_line(body: str, lineno: int) -> Rule:
    parsed = tokens(body)
    verb = parsed[0][0].lower()
    parser = _PARSERS.get(verb)
    if parser is None:
        raise ValueError(
            f"line {lineno}: {verb!r} is not a chart rule — expected one of "
            f"{', '.join(sorted(_PARSERS))}")
    rule = parser(parsed[1:], lineno)
    rule.raw = body
    rule.lineno = lineno
    return rule


def _number(token: str, lineno: int, what: str) -> float:
    try:
        return float(token)
    except (TypeError, ValueError):
        raise ValueError(f"line {lineno}: {what} wants a number, got "
                         f"{token!r}") from None


def _words(parsed, start=0) -> str:
    return " ".join(text for text, _ in parsed[start:]).lower()


# ------------------------------------------------------------------ verbs

def _parse_series(parsed, lineno) -> Rule:
    if not parsed:
        raise ValueError(
            f'line {lineno}: series wants something to plot, e.g. '
            f'series total line blue as "Total"')
    opts: dict[str, Any] = {"style": "line", "axis": "left"}
    index = 0
    first, quoted = parsed[0]
    # quoted is always a column — how a column called "total" is plotted
    if not quoted and first.lower() in AGGREGATES:
        opts["aggregate"] = first.lower()
        index = 1
        if index < len(parsed) and parsed[index][0].lower() == "of":
            index += 1
            columns, index = _column_list(parsed, index)
            if not columns:
                raise ValueError(f"line {lineno}: 'of' wants column names")
            opts["columns"] = columns
    else:
        opts["column"] = first
        index = 1

    while index < len(parsed):
        word = parsed[index][0].lower()
        if word == "from" and index + 1 < len(parsed):
            opts["source"] = parsed[index + 1][0]
            index += 2
        elif word == "as" and index + 1 < len(parsed):
            opts["label"] = parsed[index + 1][0]
            index += 2
        elif word in SERIES_STYLES:
            opts["style"] = word
            index += 1
        elif word in ("right", "left"):
            opts["axis"] = word
            index += 1
        elif word == "thick":
            opts["width"] = 3
            index += 1
        elif word == "width" and index + 1 < len(parsed):
            opts["width"] = _number(parsed[index + 1][0], lineno, "width")
            index += 2
        elif is_colour(parsed[index][0]):
            opts["colour"] = colour(parsed[index][0])
            index += 1
        else:
            raise ValueError(
                f"line {lineno}: series does not understand "
                f"{parsed[index][0]!r}")
    return Rule("series", opts)


def _column_list(parsed, index) -> tuple[list[str], int]:
    """Comma-separated column names from `index` on, stopping at a keyword.

    A quoted name is one column whatever it holds — spaces, commas, a word
    the language uses — and the comma after it arrives as a token of its
    own (`"Net sales", units` is `Net sales` then `,` then `units`), so a
    list carries on past either kind of comma."""
    columns: list[str] = []
    stop = {"from", "as", "right", "left", "thick", "width"} | set(
        SERIES_STYLES)
    while index < len(parsed):
        text, quoted = parsed[index]
        if not quoted and text.lower().strip(",") in stop:
            break
        for part in [text] if quoted else text.split(","):
            if part.strip():
                columns.append(part.strip())
        index += 1
        more = not quoted and text.endswith(",")
        if (index < len(parsed) and not parsed[index][1]
                and parsed[index][0].startswith(",")):
            more = True
        if not more:
            break
    return columns, index


def _parse_axis(parsed, lineno) -> Rule:
    if not parsed:
        raise ValueError(f"line {lineno}: axis wants x, y or y2")
    which = parsed[0][0].lower()
    if which not in ("x", "y", "y2"):
        raise ValueError(
            f"line {lineno}: axis wants x, y or y2, got {which!r}")
    opts: dict[str, Any] = {"axis": which}
    index = 1
    while index < len(parsed):
        word = parsed[index][0].lower()
        rest = _words(parsed, index)
        if word == "title" and index + 1 < len(parsed):
            opts["title"] = parsed[index + 1][0]
            index += 2
        elif word == "hide":
            following = (parsed[index + 1][0].lower()
                         if index + 1 < len(parsed) else "")
            if following == "title":
                opts["hide_title"] = True
                index += 2
            elif following in ("ticks", "labels"):
                opts["hide_ticks"] = True
                index += 2
            else:
                opts["hide"] = True
                index += 1
        elif word == "show":
            opts["hide"] = False
            index += 1
        elif word == "format" and index + 1 < len(parsed):
            opts["format"] = parsed[index + 1][0]
            index += 2
        elif word == "range" and index + 2 < len(parsed):
            opts["range"] = [_number(parsed[index + 1][0], lineno, "range"),
                             _number(parsed[index + 2][0], lineno, "range")]
            index += 3
        elif word == "log":
            opts["log"] = True
            index += 1
        elif word == "grid" and index + 1 < len(parsed):
            opts["grid"] = parsed[index + 1][0].lower() == "on"
            index += 2
        elif word == "angle" and index + 1 < len(parsed):
            opts["angle"] = _number(parsed[index + 1][0], lineno, "angle")
            index += 2
        elif word == "slider":
            opts["slider"] = True
            index += 1
        elif word == "order":
            found = next((o for o in _CATEGORY_ORDERS
                          if rest.startswith("order " + o)), None)
            if found is None:
                raise ValueError(
                    f"line {lineno}: order wants one of "
                    f"{', '.join(_CATEGORY_ORDERS)}")
            opts["order"] = found
            index += 1 + len(found.split())
        else:
            raise ValueError(
                f"line {lineno}: axis does not understand "
                f"{parsed[index][0]!r}")
    return Rule("axis", opts)


def _parse_legend(parsed, lineno) -> Rule:
    opts: dict[str, Any] = {}
    index = 0
    while index < len(parsed):
        word = parsed[index][0].lower()
        rest = _words(parsed, index)
        position = next((p for p in sorted(LEGEND_POSITIONS, key=len,
                                           reverse=True)
                         if rest.startswith(p)), None)
        if word == "hide":
            if index + 1 < len(parsed) and parsed[index + 1][0].lower() == "title":
                opts["hide_title"] = True
                index += 2
            else:
                opts["show"] = False
                index += 1
        elif word == "show":
            opts["show"] = True
            index += 1
        elif word == "title" and index + 1 < len(parsed):
            opts["title"] = parsed[index + 1][0]
            index += 2
        elif position is not None:
            opts["position"] = position
            index += len(position.split())
        elif word in ("horizontal", "vertical"):
            opts["orientation"] = "h" if word == "horizontal" else "v"
            index += 1
        elif word == "size" and index + 1 < len(parsed):
            opts["size"] = _number(parsed[index + 1][0], lineno, "size")
            index += 2
        elif word == "background" and index + 1 < len(parsed):
            opts["background"] = colour(parsed[index + 1][0])
            index += 2
        elif word == "border" and index + 1 < len(parsed):
            opts["border"] = colour(parsed[index + 1][0])
            index += 2
            if index < len(parsed):
                try:
                    opts["border_width"] = float(parsed[index][0])
                    index += 1
                except ValueError:
                    pass
        elif word == "order" and index + 1 < len(parsed):
            opts["order"] = parsed[index + 1][0].lower()
            index += 2
        elif word == "clicks" and index + 1 < len(parsed):
            opts["clicks"] = parsed[index + 1][0].lower()
            index += 2
        else:
            raise ValueError(
                f"line {lineno}: legend does not understand "
                f"{parsed[index][0]!r}")
    if not opts:
        raise ValueError(
            f"line {lineno}: legend wants something to do, e.g. legend bottom")
    return Rule("legend", opts)


def _parse_title(parsed, lineno) -> Rule:
    if not parsed:
        raise ValueError(f'line {lineno}: title wants text, e.g. title "Sales"')
    opts: dict[str, Any] = {"text": parsed[0][0]}
    for text, _ in parsed[1:]:
        word = text.lower()
        if word in ("left", "center", "centre", "right"):
            opts["align"] = "center" if word == "centre" else word
        else:
            raise ValueError(
                f"line {lineno}: title does not understand {text!r}")
    return Rule("title", opts)


def _parse_subtitle(parsed, lineno) -> Rule:
    if not parsed:
        raise ValueError(f"line {lineno}: subtitle wants text")
    return Rule("subtitle", {"text": parsed[0][0]})


def _parse_note(parsed, lineno) -> Rule:
    if not parsed:
        raise ValueError(f'line {lineno}: note wants text, e.g. note "Draft"')
    opts: dict[str, Any] = {"text": parsed[0][0], "position": "top left"}
    rest = _words(parsed, 1)
    if rest:
        corner = next((c for c in _CORNERS if rest.startswith(c)), None)
        if corner is None:
            raise ValueError(
                f"line {lineno}: note wants a corner "
                f"({', '.join(_CORNERS)}), got {rest!r}")
        opts["position"] = corner
    return Rule("note", opts)


def _parse_reference_line(parsed, lineno) -> Rule:
    opts: dict[str, Any] = {"axis": "y", "dash": "dash"}
    index = 0
    if parsed and parsed[0][0].lower() == "at":
        index = 1
    if index >= len(parsed):
        raise ValueError(
            f"line {lineno}: line wants a value, e.g. line at 100 red")
    opts["at"] = _number(parsed[index][0], lineno, "line at")
    index += 1
    while index < len(parsed):
        word = parsed[index][0].lower()
        if word == "on" and index + 1 < len(parsed):
            axis = parsed[index + 1][0].lower()
            if axis not in ("x", "y"):
                raise ValueError(f"line {lineno}: line on wants x or y")
            opts["axis"] = axis
            index += 2
        elif word in ("dashed", "dotted", "solid", "dashdot"):
            opts["dash"] = {"dashed": "dash", "dotted": "dot",
                            "solid": "solid", "dashdot": "dashdot"}[word]
            index += 1
        elif word == "label" and index + 1 < len(parsed):
            opts["label"] = parsed[index + 1][0]
            index += 2
        elif word == "width" and index + 1 < len(parsed):
            opts["width"] = _number(parsed[index + 1][0], lineno, "width")
            index += 2
        elif is_colour(parsed[index][0]):
            opts["colour"] = colour(parsed[index][0])
            index += 1
        else:
            raise ValueError(
                f"line {lineno}: line does not understand "
                f"{parsed[index][0]!r}")
    return Rule("refline", opts)


def _parse_font(parsed, lineno) -> Rule:
    opts: dict[str, Any] = {}
    family: list[str] = []
    for text, quoted in parsed:
        if not quoted and re.fullmatch(r"\d+(\.\d+)?", text):
            opts["size"] = float(text)
        elif is_colour(text):
            opts["colour"] = colour(text)
        else:
            family.append(text)
    if family:
        opts["family"] = " ".join(family).strip(",")
    if not opts:
        raise ValueError(
            f"line {lineno}: font wants a family, a size or a colour")
    return Rule("font", opts)


def _parse_background(parsed, lineno) -> Rule:
    opts: dict[str, Any] = {}
    index = 0
    while index < len(parsed):
        word = parsed[index][0].lower()
        if word in ("plot", "paper", "card") and index + 1 < len(parsed):
            key = "plot" if word == "plot" else "paper"
            opts[key] = colour(parsed[index + 1][0])
            index += 2
        elif is_colour(parsed[index][0]):
            opts["plot"] = opts["paper"] = colour(parsed[index][0])
            index += 1
        else:
            raise ValueError(
                f"line {lineno}: background wants plot or paper and a "
                f"colour, got {parsed[index][0]!r}")
    if not opts:
        raise ValueError(f"line {lineno}: background wants a colour")
    return Rule("background", opts)


def _parse_margin(parsed, lineno) -> Rule:
    numbers = [_number(text, lineno, "margin")
               for text, _ in parsed if text.strip(",")]
    if len(numbers) == 1:
        numbers *= 4                    # `margin 0`: every side the same
    if len(numbers) != 4:
        raise ValueError(
            f"line {lineno}: margin wants one number for every side, or "
            f"four — left, right, top, bottom")
    return Rule("margin", {"values": numbers})


def _parse_hover(parsed, lineno) -> Rule:
    rest = _words(parsed)
    modes = {"unified": "x unified", "x unified": "x unified", "x": "x",
             "y": "y", "closest": "closest", "off": False}
    if rest not in modes:
        raise ValueError(
            f"line {lineno}: hover wants one of {', '.join(modes)}")
    return Rule("hover", {"mode": modes[rest]})


def _parse_bars(parsed, lineno) -> Rule:
    opts: dict[str, Any] = {}
    index = 0
    while index < len(parsed):
        word = parsed[index][0].lower()
        if word in ("group", "stack", "overlay", "relative"):
            opts["mode"] = word
            index += 1
        elif word == "gap" and index + 1 < len(parsed):
            opts["gap"] = _number(parsed[index + 1][0], lineno, "gap")
            index += 2
        else:
            raise ValueError(
                f"line {lineno}: bars does not understand "
                f"{parsed[index][0]!r}")
    if not opts:
        raise ValueError(
            f"line {lineno}: bars wants group, stack, overlay or relative")
    return Rule("bars", opts)


def _parse_colorbar(parsed, lineno) -> Rule:
    opts: dict[str, Any] = {}
    if parsed and parsed[0][0].lower() == "hide":
        opts["hide"] = True
    elif len(parsed) >= 2 and parsed[0][0].lower() == "title":
        opts["title"] = parsed[1][0]
    else:
        raise ValueError(f'line {lineno}: colorbar wants hide or title "…"')
    return Rule("colorbar", opts)


def _raw_parser(kind: str) -> Callable:
    def parse_raw(parsed, lineno) -> Rule:
        text = " ".join(t for t, _ in parsed).strip()
        if not text:
            raise ValueError(f"line {lineno}: {kind} wants a JSON object")
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise ValueError(
                f"line {lineno}: {kind} is not valid JSON — {exc}") from None
        if not isinstance(value, dict):
            raise ValueError(
                f'line {lineno}: {kind} wants a JSON object like '
                f'{{"bargap": 0.3}}')
        return Rule(kind, {"json": value})
    return parse_raw


_PARSERS: dict[str, Callable] = {
    "series": _parse_series,
    "axis": _parse_axis,
    "legend": _parse_legend,
    "title": _parse_title,
    "subtitle": _parse_subtitle,
    "note": _parse_note,
    "line": _parse_reference_line,
    "font": _parse_font,
    "background": _parse_background,
    "margin": _parse_margin,
    "hover": _parse_hover,
    "bars": _parse_bars,
    "colorbar": _parse_colorbar,
    "layout": _raw_parser("layout"),
    "traces": _raw_parser("traces"),
    "config": _raw_parser("config"),
}

#: Every word the language knows, for completion and the wizard.
KEYWORDS: tuple[str, ...] = tuple(sorted(
    set(_PARSERS)
    | set(AGGREGATES) | set(SERIES_STYLES) | set(BASIC_COLORS)
    | {"from", "compare", "as", "of", "right", "left", "thick", "width",
       "hide", "show", "title", "ticks", "labels", "format", "range", "log",
       "grid", "on", "off", "angle", "slider", "order", "horizontal",
       "vertical", "size", "background", "border", "clicks", "isolate",
       "center", "top", "bottom", "at", "label", "dashed", "dotted", "solid",
       "plot", "paper", "gap", "group", "stack", "overlay", "relative",
       "unified", "closest", "colorbar", "x", "y", "y2"}))


def lint(text: str) -> list[tuple[int, str]]:
    """(line number, message) for each line that cannot be read — what the
    box's editor underlines."""
    out = []
    for lineno, (_, rule, error) in enumerate(parse_rule_lines(text), 1):
        if error:
            out.append((lineno, error))
    return out


# ------------------------------------------------------------------ apply

def apply_rules(fig, rules, *, frame=None, raw=None, compare=None,
                x: str = "", ys: tuple = (), aggregate: str = "",
                empty: str = "gap", ctx: Any = None) -> list[str]:
    """Apply `rules` to `fig`, in order. Returns what could not be done.

    `empty` is the chart's Empty values setting: "gap" leaves a series'
    missing points missing, "zero" draws them as 0.

    A rule naming a column that isn't there, or a series on a node with no
    data to draw from, is reported and skipped so the chart still draws —
    the same bargain a table's formatting rules make. Only a series over
    amounts held as text (£1,200), or over dates in the other order, stops
    the chart: Convert Types puts it right, and a gap would pass for a fact.
    """
    from .amounts import NotNumbers
    from .dates import DateOrderError

    problems: list[str] = []
    for rule in rules:
        try:
            extra = ({"empty": empty, "ctx": ctx} if rule.kind == "series"
                     else {})
            _APPLIERS[rule.kind](fig, rule, frame, raw, compare, x, ys,
                                 aggregate, **extra)
        except Exception as exc:                        # noqa: BLE001
            if isinstance(exc, DateOrderError) or (
                    isinstance(exc, NotNumbers) and exc.look is not None
                    and exc.look.kind in ("marked", "mixed")):
                raise
            problems.append(f"line {rule.lineno}: {exc}")
    return problems


def _apply_axis(fig, rule, frame, raw, compare, x, ys, aggregate) -> None:
    opts = rule.opts
    which = opts["axis"]
    settings: dict[str, Any] = {}
    if "title" in opts:
        settings["title_text"] = opts["title"]
    if opts.get("hide_title"):
        settings["title_text"] = ""
    if opts.get("hide_ticks"):
        settings["showticklabels"] = False
    if "hide" in opts:
        settings["visible"] = not opts["hide"]
    if "format" in opts:
        settings["tickformat"] = opts["format"]
    if "range" in opts:
        settings["range"] = opts["range"]
    if opts.get("log"):
        settings["type"] = "log"
    if "grid" in opts:
        settings["showgrid"] = opts["grid"]
    if "angle" in opts:
        settings["tickangle"] = opts["angle"]
    if opts.get("slider"):
        settings["rangeslider_visible"] = True
    if "order" in opts:
        order = opts["order"]
        settings["categoryorder"] = ("trace" if order == "as plotted"
                                     else order)
    if not settings:
        return
    if which == "x":
        fig.update_xaxes(**settings)
    elif which == "y":
        # update_yaxes walks *every* y axis, which is what a faceted chart
        # wants and what a chart with a right-hand axis does not: the
        # second axis is put back as it was, so `axis y` and `axis y2` stay
        # separate. A facet's own second axis has no `overlaying` and is
        # left to be styled with the rest.
        before = fig.to_plotly_json().get("layout", {}).get("yaxis2") or {}
        fig.update_yaxes(**settings)
        if before.get("overlaying"):
            fig.update_layout(overwrite=True, yaxis2=before)
    else:
        _second_axis(fig, _y2_settings(settings))


def _y2_settings(settings: dict) -> dict:
    """update_yaxes takes `title_text`; a layout dict wants `title`."""
    out = dict(settings)
    if "title_text" in out:
        out["title"] = {"text": out.pop("title_text")}
    if "rangeslider_visible" in out:
        out["rangeslider"] = {"visible": out.pop("rangeslider_visible")}
    return out


def _second_axis(fig, settings: dict) -> None:
    """Add to the right-hand Y axis, making it if this is the first thing
    on it. Read through `to_plotly_json` because `fig.layout.yaxis2` raises
    until something has put one there — a rule may name the axis before the
    series that fills it, or after."""
    current = fig.to_plotly_json().get("layout", {}).get("yaxis2", {})
    fig.update_layout(yaxis2={"overlaying": "y", "side": "right",
                              **current, **settings})


def _apply_legend(fig, rule, *_args) -> None:
    opts = rule.opts
    layout: dict[str, Any] = {}
    spec: dict[str, Any] = {}
    if "show" in opts:
        layout["showlegend"] = opts["show"]
    if "title" in opts:
        layout["legend_title_text"] = opts["title"]
    if opts.get("hide_title"):
        layout["legend_title_text"] = ""
    if "position" in opts:
        spec.update(LEGEND_POSITIONS[opts["position"]])
    if "orientation" in opts:
        spec["orientation"] = opts["orientation"]
    if "size" in opts:
        spec["font"] = {"size": opts["size"]}
    if "background" in opts:
        spec["bgcolor"] = opts["background"]
    if "border" in opts:
        spec["bordercolor"] = opts["border"]
    if "border_width" in opts:
        spec["borderwidth"] = opts["border_width"]
    if "order" in opts:
        spec["traceorder"] = opts["order"].replace(" ", "+")
    if "clicks" in opts:
        clicks = {"off": (False, False), "isolate": ("toggleothers", "toggle"),
                  "toggle": ("toggle", "toggleothers")}
        if opts["clicks"] not in clicks:
            raise ValueError(f"legend clicks wants off, toggle or isolate")
        spec["itemclick"], spec["itemdoubleclick"] = clicks[opts["clicks"]]
    if spec:
        layout["legend"] = spec
    if layout:
        fig.update_layout(**layout)


def _apply_title(fig, rule, *_args) -> None:
    layout: dict[str, Any] = {"title_text": rule.opts["text"]}
    align = rule.opts.get("align")
    if align:
        layout["title_x"] = {"left": 0.0, "center": 0.5, "right": 1.0}[align]
        layout["title_xanchor"] = align
    fig.update_layout(**layout)


def _apply_subtitle(fig, rule, *_args) -> None:
    fig.update_layout(title_subtitle_text=rule.opts["text"])


def _apply_note(fig, rule, *_args) -> None:
    anchors = {"top left": (0.01, 0.99, "left", "top"),
               "top right": (0.99, 0.99, "right", "top"),
               "bottom left": (0.01, 0.01, "left", "bottom"),
               "bottom right": (0.99, 0.01, "right", "bottom")}
    x, y, xanchor, yanchor = anchors[rule.opts["position"]]
    fig.add_annotation(text=rule.opts["text"], xref="paper", yref="paper",
                       x=x, y=y, xanchor=xanchor, yanchor=yanchor,
                       showarrow=False)


def _apply_refline(fig, rule, *_args) -> None:
    opts = rule.opts
    line: dict[str, Any] = {"line_dash": opts["dash"]}
    if "colour" in opts:
        line["line_color"] = opts["colour"]
    if "width" in opts:
        line["line_width"] = opts["width"]
    if "label" in opts:
        line["annotation_text"] = opts["label"]
    if opts["axis"] == "y":
        fig.add_hline(y=opts["at"], **line)
    else:
        fig.add_vline(x=opts["at"], **line)


def _apply_font(fig, rule, *_args) -> None:
    font = {}
    if "family" in rule.opts:
        font["family"] = rule.opts["family"]
    if "size" in rule.opts:
        font["size"] = rule.opts["size"]
    if "colour" in rule.opts:
        font["color"] = rule.opts["colour"]
    fig.update_layout(font=font)


def _apply_background(fig, rule, *_args) -> None:
    layout = {}
    if "plot" in rule.opts:
        layout["plot_bgcolor"] = rule.opts["plot"]
    if "paper" in rule.opts:
        layout["paper_bgcolor"] = rule.opts["paper"]
    fig.update_layout(**layout)


def _apply_margin(fig, rule, *_args) -> None:
    left, right, top, bottom = rule.opts["values"]
    fig.update_layout(margin={"l": left, "r": right, "t": top, "b": bottom})


def _apply_hover(fig, rule, *_args) -> None:
    fig.update_layout(hovermode=rule.opts["mode"])


def _apply_bars(fig, rule, *_args) -> None:
    layout = {}
    if "mode" in rule.opts:
        layout["barmode"] = rule.opts["mode"]
    if "gap" in rule.opts:
        layout["bargap"] = rule.opts["gap"]
    fig.update_layout(**layout)


def _apply_colorbar(fig, rule, *_args) -> None:
    if rule.opts.get("hide"):
        fig.update_coloraxes(showscale=False)
        for trace in fig.data:
            if "showscale" in trace:
                trace.showscale = False
    if "title" in rule.opts:
        fig.update_coloraxes(colorbar_title_text=rule.opts["title"])


def _apply_layout(fig, rule, *_args) -> None:
    fig.update_layout(**rule.opts["json"])


def _apply_traces(fig, rule, *_args) -> None:
    fig.update_traces(**rule.opts["json"])


def _apply_config(fig, rule, *_args) -> None:
    fig._flograph_config = {**getattr(fig, "_flograph_config", {}),
                            **rule.opts["json"]}


def _apply_series(fig, rule, frame, raw, compare, x, ys, aggregate,
                  empty: str = "gap", ctx: Any = None) -> None:
    import pandas as pd
    import plotly.graph_objects as go

    opts = rule.opts
    source = opts.get("source", "")
    data = frame
    if source:
        if source.lower() not in ("compare", "this", "table"):
            raise ValueError(
                f"'from {source}' — the only other table is 'compare', the "
                f"node's second input")
        if source.lower() == "compare":
            if compare is None:
                raise ValueError(
                    "'from compare' needs a table wired into the node's "
                    "compare input")
            data = compare
    if data is None:
        raise ValueError(
            "a series needs the chart's data — add it on the chart node "
            "rather than on Plotly Style")
    if not x:
        raise ValueError("a series needs the chart to have an X column")

    # A column "Group and total" summarised away is still on the raw rows,
    # and grouping it here by X gives the line the same shape as the bars.
    if ("column" in opts and data is frame and raw is not None
            and not _there(data, [opts["column"]])
            and _there(raw, [opts["column"]])):
        data = raw
    with _stops_on("compare" if data is compare else "table"):
        labels, values, name = _series_values(
            opts, data, x, ys, aggregate,
            None if data is frame or frame is None else frame[x], ctx)
    if empty == "zero":
        values = [0 if pd.isna(v) else v for v in values]
    style = SERIES_STYLES[opts["style"]]
    mode, dash, fill = style
    if "lines" in mode:
        labels, values = _left_to_right(fig, labels, values)
    marker_line: dict[str, Any] = {}
    if "colour" in opts:
        marker_line["color"] = opts["colour"]
    if mode == "bars":
        trace = go.Bar(x=labels, y=values, name=opts.get("label", name),
                       marker_color=opts.get("colour"))
    else:
        line: dict[str, Any] = {}
        if dash:
            line["dash"] = dash
        if opts.get("style") == "step":
            line["shape"] = "hv"
        if "colour" in opts:
            line["color"] = opts["colour"]
        if "width" in opts:
            line["width"] = opts["width"]
        trace = go.Scatter(
            x=labels, y=values, mode=mode, name=opts.get("label", name),
            line=line or None, fill=fill,
            marker=marker_line or None)
    if opts.get("axis") == "right":
        trace.update(yaxis="y2")
        _second_axis(fig, {})
    fig.add_trace(trace)


def _left_to_right(fig, labels: list, values: list) -> tuple:
    """The points of a line in the order of their places on the chart. The
    rows may stand in another, and the line would run back and forth across
    bars that are in order of time."""
    import pandas as pd

    from .conditions import shown

    by, scale = pd.Series(labels), _on_a_scale(fig)
    sort = fig.layout.xaxis.categoryorder or ""
    if scale and by.dtype.kind not in "iufM":
        numbers = pd.to_numeric(by, errors="coerce")
        by = numbers if numbers.notna().any() else by.map(
            str, na_action="ignore")            # 2026-04-21
    elif not scale:                 # 1040 goes to the bar called '1040'
        by = by.map(shown, na_action="ignore")
        if sort in ("", "array", "trace"):
            told = [one.categoryarray for one in fig.select_xaxes()
                    if one.categoryorder in (None, "array")]
            drawn = [trace.x for trace in fig.data if "x" in trace]
            names = dict.fromkeys(name for held in told + drawn
                                  if held is not None for name in held)
            places = {name: at for at, name in enumerate(
                dict.fromkeys(map(shown, names)))}
            by = by.map(lambda name: places.get(name, len(places)),
                        na_action="ignore")
        elif not sort.startswith("category"):
            return labels, values   # by total: only the page knows the order
    order = by.sort_values(kind="stable", ascending=scale or not sort.endswith(
        "descending")).index
    return [labels[at] for at in order], [values[at] for at in order]


def _on_a_scale(fig) -> bool:
    """Whether X is a scale, of numbers or of days, and no row of names. If it
    isn't told, Plotly goes by the first trace: more than two in three have to
    be names. In the styles that come with it, numbers held as text are."""
    import pandas as pd
    from pandas.api.types import is_bool

    along, layout = fig.layout.xaxis, fig.layout
    if along.type not in (None, "-"):
        return along.type != "category"
    marks = pd.Series(next((
        trace.x for trace in fig.data if "x" in trace
        and trace.x is not None and len(trace.x)), ())).dropna().unique()
    texts = [str(mark) for mark in marks
             if isinstance(mark, str) or is_bool(mark)]
    names = len(texts)
    how = (along.autotypenumbers or layout.autotypenumbers
           or layout.template.layout.xaxis.autotypenumbers
           or layout.template.layout.autotypenumbers)
    if how != "strict":
        names -= pd.to_numeric(pd.Series(texts, dtype=object),
                               errors="coerce").notna().sum()
    return names <= 2 * (len(marks) - names) or all(
        map(_YEAR_FIRST.fullmatch, texts))


def _there(table, names) -> list:
    """Those of `names` that are columns of `table`, as its own labels."""
    from .headings import find, reads

    held = set(map(reads, getattr(table, "columns", ())))
    return [find(table, name) for name in names if reads(name) in held]


def _series_values(opts, data, x, ys, aggregate, drawn=None, ctx=None):
    """(x labels, y values, default legend name) for one series. `drawn` is
    the chart's own X, for a series from another table."""
    import pandas as pd

    from .headings import find

    along = find(data, x)
    if "column" in opts:
        columns, how = [find(data, opts["column"])], aggregate or "sum"
        name = opts["column"]
    else:
        how = opts["aggregate"]
        columns = _there(data, opts.get("columns") or ys)
        if not columns:
            missing = opts.get("columns") or list(ys)
            raise ValueError(
                "none of the chart's Y columns are in that table"
                if not missing else
                f"column(s) {', '.join(missing)} not in that table")
        name = {"total": "Total", "sum": "Total", "average": "Average",
                "mean": "Average", "min": "Minimum", "max": "Maximum",
                "count": "Count", "median": "Median"}[how]
    how = {"total": "sum", "average": "mean", "mean": "mean"}.get(how, how)
    numbers = pd.DataFrame({
        at: (data[column] if how == "count" else _amount(
            data[column], column, how, ctx, must=True)).array
        for at, column in enumerate(columns)})
    # A row, or an X, with no number in it is <NA> rather than 0 — pandas'
    # own sum makes nothing 0, which drew a missing month as a fall to zero
    # (and a renamed column's blank rows as zeros beside the real ones).
    if how == "count":
        per_row = numbers.notna().sum(axis=1)
    elif how == "sum":
        per_row = numbers.sum(axis=1, min_count=1)
    else:
        per_row = getattr(numbers, how)(axis=1)
    place = data[along] if drawn is None else _along(data[along], x, drawn)
    grouped = per_row.groupby(place.array, sort=False, dropna=False)
    if how == "count":
        totals = grouped.sum()
    elif how == "sum":
        totals = grouped.sum(min_count=1)
    else:
        totals = getattr(grouped, how)()
    return list(totals.index), list(totals.values), name


def _along(cells, column, drawn):
    """The X of another table, read the way the chart's own `drawn` was: as
    dates where that is on a date axis. Along a row of names, a day goes by
    the name it has there."""
    from . import amounts, dates

    dated = drawn.dtype.kind == "M" or (
        len(drawn) and drawn.dropna().astype(str).str.match(
            r"\d{4}-\d\d-\d\d").all())
    number = amounts.is_number(cells)
    if number and dated:                    # 20260420 is a day beside days
        try:
            return dates.to_dates(cells, column)
        except dates.NotDates as exc:       # and 2026 the first of January
            if "custom_format" not in (exc.fix or {}).get("params", ()):
                raise
        return dates.to_dates(amounts.whole_text(cells), column)
    times = dates.as_time(cells, column) if dated else None
    if times is None and dated and _has_text(cells) and _whole_days(cells):
        times = dates.to_dates(cells, column)       # 2026/04/20
    if times is not None:
        return times
    own = {} if axis_of(drawn) != "names" else {
        name: name for name in drawn.dropna().unique()}
    names: dict = {}
    for name in own:
        when = dates.moment(name)
        names.setdefault(when and when.replace(tzinfo=None), name)
    names.pop(None, None)
    if number and names:
        cells = amounts.whole_text(cells)
    elif number:
        return amounts.amounts(cells, column, "chart")
    if not names:
        return _as_written(cells)
    def name_of(cell):          # by the clock it shows, whatever its zone
        year = re.fullmatch(r"(19|20)\d\d", str(cell).strip())
        when = dates.one(f"{cell}-01-01" if year else cell)
        return names.get(when and when.replace(tzinfo=None))

    each = cells.dropna().drop_duplicates().astype(object)
    # One day that can't be in the flow's order puts the others in doubt.
    dates.as_time(each[[cell not in own for cell in each]], column)
    return cells.astype(object).map({
        cell: own.get(cell) or name_of(cell) or text
        for cell, text in zip(each, _shown(each))}, na_action="ignore")


_APPLIERS: dict[str, Callable] = {
    "series": _apply_series,
    "axis": _apply_axis,
    "legend": _apply_legend,
    "title": _apply_title,
    "subtitle": _apply_subtitle,
    "note": _apply_note,
    "refline": _apply_refline,
    "font": _apply_font,
    "background": _apply_background,
    "margin": _apply_margin,
    "hover": _apply_hover,
    "bars": _apply_bars,
    "colorbar": _apply_colorbar,
    "layout": _apply_layout,
    "traces": _apply_traces,
    "config": _apply_config,
}


# --------------------------------------------- the table a chart draws from
#
# Not about rules, but every chart step that has them needs it, and Show Plot
# and Chart per Value with them: columns found by how their headings read,
# amounts held as text read or refused, text dates put on a date axis.

#: What is an amount on any chart, and no use as words.
_NEEDS_NUMBERS = ("values", "size", "a", "b", "c", "error_x", "error_x_minus",
                  "error_y", "error_y_minus", "error_z")
_LIKE = "Put a date there to have those rows on the chart."
#: What colours, labels or splits the marks, by names rather than numbers.
_NAMED_BY = ("color", "symbol", "line_dash", "pattern_shape", "line_group",
             "text", "hover_name", "hover_data", "facet_row", "facet_col",
             "animation_frame", "animation_group", "names", "parents", "ids",
             "path")


@contextmanager
def _stops_on(port: str):
    """Has a stop inside name the input that its fix goes in front of."""
    try:
        yield
    except ValueError as exc:
        if getattr(exc, "fix", None):
            exc.fix["port"] = port
        raise


def headed(table, settings: dict, ctx: Any = None, each: bool = False):
    """(`table` with headings a chart library can take, {setting: the columns
    it names, by those headings}).

    Every heading is made text, and one that is there twice gets a number, so
    that a chart of other columns has no trouble with it. `settings` is
    {setting: (its text, whether it may name several)}. With `each`, one that
    names several takes every column of that heading. A table whose headings
    are fine comes back as it is."""
    from . import headings

    labels = list(table.columns)
    names = headings.unique(
        label if isinstance(label, str) and label == label.strip()
        else headings.reads(label) for label in labels)
    named: dict = {}
    for label, name in zip(labels, names):
        named.setdefault((type(label), label), []).append(name)

    def columns(text, several) -> list:
        if not str(text or "").strip(" ,"):
            return []
        if several:
            found = headings.find_all(table, text, ctx, each)
        else:
            try:
                found = [headings.find(table, text)]
            except ValueError:      # an old list in a one-column setting
                first = headings.split(text)[0]
                if first == str(text).strip():
                    raise
                found = [headings.find(table, first)]
        return [name for label in found for name in named[type(label), label]]

    picked = {setting: columns(*value) for setting, value in settings.items()}
    if names != labels:
        table = table.set_axis(names, axis=1)
    if set(table.index.names) & set(names):
        # Row numbers called "region" beside a column of that name.
        table = table.rename_axis([None if name in names else name
                                   for name in table.index.names])
    return table, picked


def number_columns(table, skip=(), ctx: Any = None, flags=False) -> list:
    """What a chart draws when no column was named, with the true/false
    columns if it takes `flags`."""
    from .amounts import value_columns

    return [column for column in value_columns(table, skip, ctx, flags=flags)
            if table[column].dtype.kind != "m"]


def measured(table, drawn: dict, kind: str, ctx: Any = None, how: str = "",
             port: str = "table", settings: Optional[Callable] = None):
    """`table` with its amounts as numbers, and with days held as text on an
    axis as dates. `drawn` is what the chart was told: {"x": "day", "y":
    ["qty"]}. `how` is set where Y is added up per X, or averaged, or counted.

    Plain digits are read, and words among them left out and said. £1,200 or
    1.234,56 stops with NotNumbers. Words by themselves stay words where an
    axis can show them, and so does every other label along one: codes,
    months, quarters, times of day, and days with a TBC or a Total among them.
    So do days, where `_by_name` says so: `settings` makes an empty figure
    with the chart's settings on it, for that to look at.

    A column that is on an axis and names the colours or the labels as well
    is there twice afterwards, and `drawn` says which is for what."""
    from . import amounts, dates

    def columns(*args) -> list:
        out: list = []
        for arg in args:
            value = drawn.get(arg)
            out += (value if isinstance(value, (list, tuple))
                    else [value] if isinstance(value, str) else [])
        return [name for name in dict.fromkeys(out) if name in table.columns]

    along, across = (("y", "x") if drawn.get("orientation") == "h"
                     else ("x", "y"))
    counted = columns(across) if how == "count" else []
    spans = columns("x_start", "x_end")
    came = {name: table[name] for name in columns(*drawn)}
    new: dict = {}

    def now(name):
        return new.get(name, came[name])

    with _stops_on(port):
        for name in spans:
            new[name] = dates.to_dates(came[name], name, ctx)
        months = set()          # 01.2026 is a label, though it reads as 1.2026
        by_name = None
        for name in columns("x", "y", "z"):
            if name in new or name in counted or not _has_text(came[name]):
                continue
            days = None
            if _whole_days(came[name]):
                if by_name is None:
                    by_name = _by_name(drawn, kind, settings)
                told = [by_name[axis] for axis in by_name
                        if name in columns(axis)]
                named = _day_names(came[name], name, None if how or any(told)
                                   else ctx) if told else None
                if named is not None:
                    new[name] = named
                    months.add(name)
                    continue
                days = _days(came[name], name, ctx)
            new[name] = _as_written(came[name]) if days is None else days
            if days is None and _digit_months(came[name]):
                months.add(name)

        def holds(name) -> str:
            return "words" if name in months else amounts.look(now(name)).kind

        if how:
            sure, maybe = columns(across), []
        elif kind in ("line", "area"):
            sure, maybe = columns(across), []
        elif kind == "scatter":
            sure, maybe = columns("y"), columns("x")
        elif kind in ("scatter_3d", "line_3d", "density_heatmap",
                      "density_contour"):
            sure, maybe = columns("z"), columns("x", "y")
        elif kind == "scatter_matrix":
            sure, maybe = [], columns("dimensions")
        elif kind == "parallel_coordinates":
            sure, maybe = columns("dimensions"), []
        elif kind == "ecdf":
            sure, maybe = columns(across), columns(along)
            if not (sure and maybe) or amounts.is_number(now(maybe[0])) \
                    and not _truth(now(maybe[0])):
                sure, maybe = [], sure + maybe
        elif kind in ("bar", "funnel", "histogram", "box", "violin", "strip"):
            sure, maybe = _lengths(columns, now, holds, drawn, across, ctx), []
            if kind == "histogram" and not (columns("x") and columns("y")):
                sure, maybe = [], sure
        else:
            sure, maybe = columns("r"), []
        needed = columns(*_NEEDS_NUMBERS)
        several = columns(across)       # of which one can't be words alone
        if len(several) > 1 and any(amounts.is_number(now(name))
                                    for name in several):
            needed += [name for name in sure if name in several]
        if not how:
            sure, maybe = ([name for name in names if name not in months]
                           for names in (sure, maybe))
        if not how and kind in ("line", "scatter") and len(sure) == 1 and (
                _truth(now(sure[0])) or _padded(now(sure[0]))):
            flags = now(sure[0])
            if _truth(flags) and flags.hasnans:     # no <NA> for matplotlib
                new[sure[0]] = flags.astype(object).where(flags.notna(), None)
            sure = []               # True and False, or shop 007, up the side
        for name in dict.fromkeys(needed + sure):
            if name not in counted:
                new[name] = _amount(now(name), name, how or "chart", ctx,
                                    must=bool(how) or name in needed)
        if kind in ("line", "area"):
            for name in columns(along):
                if (now(name) is came[name] and not amounts.is_number(
                        came[name]) and holds(name) == "plain"):
                    _as_names(came[name], name, ctx)
        for name in maybe:
            new[name] = _scale(now(name), name, ctx, len(maybe) > 1)
        for name in columns("size"):
            none = int(now(name).isna().sum())
            if none:                    # and Plotly refuses the whole chart
                new[name] = now(name).fillna(0)
                if ctx is not None:
                    ctx.lost(f"{none:,} of {len(table):,} rows are not drawn, "
                             f"because '{name}' is blank there and gives the "
                             f"marks their size.")
        for name in columns("x", "y", "z"):
            cells = now(name)
            if (name not in counted and cells.dtype.kind == "O"
                    and amounts.is_number(cells) and not _truth(cells)):
                new[name] = amounts.amounts(cells, name, "chart")
    new = {name: cells for name, cells in new.items()
           if cells is not came[name]}
    if not new:
        return table
    _named_as_before(table, drawn, came, new, columns(across) if how else ())
    return table.assign(**new)


def _named_as_before(table, drawn: dict, came: dict, new: dict,
                     totalled) -> None:
    """Has what names the marks go by the cells as they came, where the same
    column is drawn as dates or numbers: by a copy that `new` gets, under the
    old name on the chart. A colour picked for 21/04/2026 then still finds it.
    What is `totalled` has no such cells any more."""
    copies: dict = {}

    def other(name):
        if (not isinstance(name, str) or name not in new or name in totalled
                or came[name].dtype.kind in "iuf"):
            return name
        if name not in copies:
            copy = f"{name} "
            while copy in table.columns:
                copy += " "
            copies[name] = copy
        return copies[name]

    for arg in _NAMED_BY:
        value = drawn.get(arg)
        if isinstance(value, (list, tuple)):
            drawn[arg] = [other(name) for name in value]
        elif value is not None:
            drawn[arg] = other(value)
    if copies:
        labels = drawn.get("labels") or {}
        drawn["labels"] = {**labels, **{
            copy: labels.get(name, name) for name, copy in copies.items()}}
        for name, copy in copies.items():
            cells = came[name].astype(object)
            new[copy] = cells.where(cells.notna(), None)    # Plotly stops at <NA>


def _has_text(cells) -> bool:
    from pandas.api.types import is_string_dtype
    return is_string_dtype(getattr(cells.dtype, "categories", cells).dtype)


def _whole_days(cells) -> bool:
    """Whether a column of text holds days and nothing else. Those written
    year first are left as they are: Plotly reads them."""
    import pandas as pd

    from . import dates

    each = cells.dropna().unique().tolist()
    return dates.only_days(pd.Series(each[:1000], dtype=object)) and not all(
        isinstance(cell, str) and _ISO_DAY.fullmatch(cell)
        for cell in each) and dates.only_days(cells)


def _days(cells, column, ctx):
    """A column of `_whole_days` as dates; or None, and it is no more than
    names."""
    from . import dates
    from .losses import unread

    times = dates.as_time(cells, column)
    if times is not None:
        unread(ctx, column, cells, times, "dates", _LIKE)
    return times


#: Plotly makes bins of its own for these, with several days in one if the
#: days are on a scale.
_BINNED = ("histogram", "density_heatmap", "density_contour")


def _by_name(drawn: dict, kind: str, settings: Optional[Callable]) -> dict:
    """The axes where days held as text stay names, as {axis: whether it is
    told an order}: each day has a bar of its own in a histogram without Bins,
    and a sorted axis, a range from -0.5 to 2.5 and a line at 2 go by places,
    which only names have."""
    def places(*values) -> bool:    # 1776643200000 is a day, to Plotly
        return any(isinstance(value, (int, float)) and abs(value) < 1e6
                   for value in values)

    found = {axis: False for axis in "xy" if kind in _BINNED and not (
        drawn.get("nbins") or drawn.get(f"nbins{axis}"))}
    if settings is None:
        return found
    layout = settings().layout
    for axis in "xy":
        along = layout[f"{axis}axis"]
        if along.categoryorder or along.categoryarray is not None:
            found[axis] = True
        elif along.type == "category" or places(*(along.range or ())) or any(
                (mark[f"{axis}ref"] or axis) == axis
                and places(mark[f"{axis}0"], mark[f"{axis}1"])
                for mark in layout.shapes):
            found.setdefault(axis, False)
    return found


def _day_names(cells, column, ctx):
    """Days held as text as the names they are, with one for each day where
    some have two (1/4/2026 and 01/04/2026). None where `_days` has none."""
    import pandas as pd

    from . import dates

    cells = _as_written(cells)
    try:
        names = _in_time(cells, column)
    except dates.DateOrderError as exc:
        unordered(ctx, column, exc)
        return cells
    if names is None:
        return None
    if not names.dropna().duplicated().any():
        return cells
    first: dict = {}
    return cells.astype(object).map({
        name: name if pd.isna(time) else first.setdefault(time, name)
        for name, time in names.items()})


def _in_time(cells, column):
    """The names in a column of `_whole_days` in order of time, as a Series
    with the time of each. None for any other column, and where the alphabet
    has the order. Raises as `time_order` does."""
    import pandas as pd

    from . import dates

    if getattr(cells.dtype, "ordered", False) or not _whole_days(cells):
        return None
    each = cells.dropna().unique().tolist()
    times = dates.as_time(pd.Series(each, dtype=object), column)
    return None if times is None else \
        times.set_axis(each).sort_values(kind="stable")


def unordered(ctx, column, exc) -> None:
    """Say that names stand in the order of the rows, since the flow's date
    order can't be right for one of them."""
    if ctx is not None:
        why = (f"'{exc.cell}' can't be in this flow's date order: change "
               f"that, if it is the wrong one." if getattr(exc, "fix", None)
               else exc)
        ctx.lost(f"The labels of '{column}' don't stand in order of time. "
                 f"{why}")


def _digit_months(cells) -> bool:
    """Whether a column holds months that could be taken for numbers."""
    from . import amounts, dates

    first = cells.dropna().iloc[:1000].unique()
    return any(amounts.cell(text) is not None for text in dates.periods(first))


def _as_written(cells):
    """A row of names with the real dates and times that Excel has among them
    (or a column of times) as the text that a table shows."""
    from pandas.api.types import infer_dtype

    if cells.dtype != object or infer_dtype(cells, skipna=True) not in (
            "mixed", "time"):
        return cells
    return _shown(cells)


def _shown(cells):
    import datetime

    from .conditions import shown

    real = (datetime.date, datetime.time)
    return cells.map(lambda v: shown(v) if isinstance(v, real) else v,
                     na_action="ignore")


#: The texts that Plotly's own reading takes for a date (its axis can't tell
#: 10-12 from December 2010), and those of them that are nothing else.
_PLOTLY_DATE = re.compile(
    r"(\d{4}|\d\d)-(0?[1-9]|1[0-2])(-[0-3]?\d([ T]\d.*)?)?")
_YEAR_FIRST = re.compile(r"\d{4}-(0[1-9]|1[0-2])(-\d\d([ T].*)?)?")
_ISO_DAY = re.compile(r"\d{4}-\d\d-\d\d([ T]\d\d:\d\d(:\d\d(\.\d+)?)?)?")
_ZONE = re.compile(r"(?<=:\d\d)(\.\d+)? ?(Z|[+-]\d\d(:?\d\d)?)$")


def axis_of(cells) -> str:
    """How Plotly shows a column along an axis: as "names", "days" or
    "numbers", or "" where only it knows."""
    if cells.dtype.kind in "iufM":
        return "days" if cells.dtype.kind == "M" else "numbers"
    if not _has_text(cells):
        return ""
    from .dates import periods

    texts = _labels(cells)
    if not texts:
        return ""
    if not all(map(_YEAR_FIRST.fullmatch, texts)):
        return "names"
    months = [text for text in texts if len(text) == 7]     # or 2009-10
    return "names" if months and not periods(months) else "days"


def moments(cells):
    """A column as dates by the clock they show, as Plotly has them: it leaves
    a time zone out, and one column may have two."""
    import pandas as pd

    from . import dates

    def clock(cell):
        if isinstance(cell, str):
            return _ZONE.sub(r"\1", cell.strip())
        return cell.replace(tzinfo=None) if hasattr(cell, "tzinfo") else cell

    if cells.dtype.kind in "iufM":
        times = pd.to_datetime(cells, errors="coerce")
    else:
        times = dates.to_dates(cells.astype(object).map(
            clock, na_action="ignore"), cells.name)
    return times.dt.tz_localize(None).astype("datetime64[us]")


def _labels(cells) -> list:
    each = map(str.strip, map(str, cells.dropna().unique().tolist()))
    return [text for text in each if text]


def keep_names(fig, table, drawn: dict, known: Optional[dict] = None) -> None:
    """Has Plotly show a row of names as one. Left to itself it puts them on a
    date axis if more than a few read as dates, and leaves out the others: the
    TBC beside 2026-04-21, and 13-15 beside 10-12. Days that stayed names (see
    `measured`) are put in order of time; `known` keeps that for the next chart
    of the same table."""
    known = {} if known is None else known
    for axis in ("x", "y"):
        name = drawn.get(axis)
        if (not isinstance(name, str) or name not in table.columns
                or axis_of(table[name]) != "names"):
            continue
        dated = any(map(_PLOTLY_DATE.fullmatch, _labels(table[name])))
        if name not in known:
            try:
                days = _in_time(table[name], name)
            except ValueError:          # said, see `unordered`
                days = None
            known[name] = [] if days is None else days.index.tolist()
        days = known[name]
        if not dated and not days:
            continue
        there, along = set(), {}
        for trace in fig.data:
            if trace[axis] is None:
                continue
            if days:
                there.update(trace[axis])
            if "scene" in trace:
                at = trace.scene or "scene"
                along[at] = fig.layout[at][f"{axis}axis"]
            else:
                at = f"{axis}axis{(trace[f'{axis}axis'] or axis)[1:]}"
                along[at] = fig.layout[at]
        order = [day for day in days if day in there]
        for one in along.values():
            if dated:
                one.type = "category"
            if order:
                # Up the side, Plotly Express has the first of them at the top.
                down = axis == "y" and one.categoryarray is not None
                one.categoryorder = "array"
                one.categoryarray = order[::-1] if down else order


def _truth(cells) -> bool:
    from pandas.api.types import infer_dtype, is_bool_dtype
    return is_bool_dtype(cells.dtype) or (
        cells.dtype == object and infer_dtype(cells, skipna=True) == "boolean")


def _amount(cells, column, how: str, ctx, must: bool = False):
    """A column of amounts as numbers. Words by themselves come back as they
    are, unless there `must` be numbers."""
    import pandas as pd

    from .amounts import NotNumbers, amounts

    if cells.dtype.kind == "m":
        return pd.to_numeric(cells).where(cells.notna()) if how != "chart" \
            else cells
    try:
        got = amounts(cells, column, how, ctx, plain=True)
    except NotNumbers as exc:
        if must or exc.look is None or exc.look.kind != "words":
            raise
        return cells
    got = amounts(got, column, "chart")         # Decimals, for one
    if _truth(got):
        got = got.astype("boolean").astype("Int64")
    return _plain(got)


def _plain(cells):
    """Numbers as numpy holds them. Plotly can't lay a column of Arrow's
    beside one of Int64, and matplotlib stops at the <NA> in either."""
    import numpy as np
    import pandas as pd

    kind = cells.dtype.kind
    if isinstance(cells.dtype, np.dtype) or kind not in "iuf":
        return cells
    return pd.Series(
        cells.to_numpy("float64", na_value=np.nan) if kind == "f"
        or cells.hasnans else cells.to_numpy(f"{kind}8"),
        index=cells.index, name=cells.name)


def _lengths(columns, now, holds, drawn: dict, across: str, ctx) -> list:
    """The columns that say how long the bars are. Plotly takes the axis that
    holds numbers, so that is asked first, then which text could be some."""
    from .amounts import NotNumbers, is_number, look

    if drawn.get("orientation") in ("h", "v"):
        return columns(across)

    def held(axis, test) -> bool:
        return bool(columns(axis)) and all(map(test, columns(axis)))

    def number(name) -> bool:
        return is_number(now(name)) and not _truth(now(name))

    def as_text(name) -> bool:
        return holds(name) in ("plain", "marked", "mixed")

    ys = columns("y")
    if held("y", number) or len(ys) > 1 and any(map(number, ys)):
        return ys
    if held("x", number):
        # Sales in shop 104, lying down; or a year, and amounts held as text.
        x = columns("x")[0]
        years, in_a_row = _names_bars(now(x))
        if years and held("y", as_text):
            return ys
        if in_a_row and held("y", lambda name: holds(name) in (
                "plain", "mixed") and not _names_themselves(now(name))) \
                and now(x).dropna().drop_duplicates().is_monotonic_increasing:
            if ctx is not None:
                ctx.log(f"'{ys[0]}' is text, and is drawn as the amounts, "
                        f"since '{x}' counts up the way months do. If "
                        f"'{ys[0]}' only names the bars, set Orientation to "
                        f"horizontal.")
            return ys
        for name in ys:
            kind = holds(name)
            if kind == "marked" and in_a_row:
                try:
                    _amount(now(name), name, "chart", ctx)
                except NotNumbers as exc:
                    raise exc.reword(
                        lambda said, name=name:
                        f"{said} If '{name}' only names the bars, set "
                        f"Orientation to horizontal.") from None
            if as_text(name) and ctx is not None:
                ctx.log(f"'{name}' is text, so it names the bars, and '{x}' "
                        f"says how long they are. If '{name}' holds the "
                        f"amounts, put a Convert Types step in front of this "
                        f"one.")
        return [x]
    return next((columns(axis) for axis in ("y", "x") if held(
        axis, lambda name: is_number(now(name)) or as_text(name))), [])


def _names_themselves(cells) -> bool:
    """Whether digits held as text number things rather than say how much:
    007, or 101, 102, 103."""
    from .amounts import read

    return _padded(cells) or bool(_names_bars(read(cells))[1])


def _padded(cells) -> bool:
    """Whether a column of digits held as text has some like 007."""
    return _has_text(cells) and bool(cells.dropna().astype(str).str.fullmatch(
        r"\s*0\d+\s*").any())


def _as_names(cells, column, ctx) -> None:
    """Say that digits held as text are drawn as names, where that moves them:
    2024, 2025, 2026 are as far apart as they would be on a scale."""
    import numpy as np

    from .amounts import read

    steps = np.diff(np.sort(read(cells).dropna().unique()))
    if ctx is not None and len(steps) and (steps != steps[0]).any():
        ctx.log(f"'{column}' is text, so each of its values has a place of "
                f"its own along the axis, all equally far apart. For a scale "
                f"of numbers, put a Convert Types step in front of this one.")


def _names_bars(cells) -> tuple:
    """(whether a column of numbers holds years, whether they run on with few
    gaps, as years and months do). Such numbers name bars; lengths are
    scattered."""
    numbers = cells.dropna().astype("float64").unique()
    if not len(numbers) or (numbers % 1).any():
        return False, False
    low, high = numbers.min(), numbers.max()
    years = low >= 1900 and high <= 2100
    return years, years or (
        len(numbers) > 2 and len(numbers) * 2 >= high - low + 1)


def _scale(cells, column, ctx, among: bool):
    """A column that may be a scale of numbers or a row of names: the X of a
    scatter chart. Whole numbers of one length, and any with a 0 in front,
    are taken for names (2024, 2025; 007), which `ctx` is told."""
    import pandas as pd

    from .amounts import BLANK_WORDS, is_number, look

    if is_number(cells):
        return _amount(cells, column, "chart", ctx) \
            if among or not _truth(cells) else cells
    k = look(cells)
    if (isinstance(cells.dtype, pd.CategoricalDtype)
            or k.kind not in ("plain", "marked", "mixed") or any(
                text.lower() not in BLANK_WORDS for text, _ in k.left)):
        return cells
    texts = pd.Series(cells.dropna().unique()).astype(str).str.strip()
    texts = texts[~texts.str.lower().isin(BLANK_WORDS | {""})]
    if k.kind != "marked" and texts.str.fullmatch(r"\d+").all() and (
            texts.str.len().nunique() == 1
            or texts.str.match(r"0\d").any()):
        _as_names(cells, column, ctx)
        return cells
    return _amount(cells, column, "chart", ctx)


def placed(table, column: str, ctx: Any = None, names: bool = False):
    """`table` with the X of a matplotlib chart as it can take it: that has
    2026-04-25 held as text for a name, moves a time in a zone to Greenwich,
    and breaks on a name that isn't there. With `names`, as for bars, text
    dates stay names."""
    import pandas as pd

    from . import amounts, dates
    from .losses import unread

    if not column:
        return table
    cells = _as_written(table[column])
    if cells is not table[column]:
        table = table.assign(**{column: cells})
    if isinstance(cells.dtype, pd.DatetimeTZDtype):
        return table.assign(**{column: cells.dt.tz_localize(None)})
    if cells.dtype.kind in "biufcmM" or amounts.is_number(cells):
        return table
    each = pd.Series(cells.dropna().unique()).astype(str).str.strip()
    each = each[~each.str.lower().isin(amounts.BLANK_WORDS | {""})]
    if not names and len(each) and each.str.match(
            r"\d{4}([/.\-])\d\d\1\d\d(?!\d)").all() and (
            dates.to_dates(each, column).notna().all()):
        times = dates.to_dates(cells, column)
        unread(ctx, column, cells, times, "dates", _LIKE)
        return placed(table.assign(**{column: times}), column)
    if len(cells) and cells.isna().all():       # as a column of numbers with nothing in it
        return table.assign(**{column: float("nan")})
    if cells.isna().any():
        return table.assign(**{column: cells.astype(object).where(
            cells.notna(), "(blank)")})
    return table


def time_order(values: list, column) -> Optional[list]:
    """These labels in order of time, as positions in `values`, and any other
    name (TBC, Total) after them. None where they are no days, months,
    quarters or times. A quarter comes after its months, unless they are in
    order as they stand, with Q1 2026 above January.

    Raises DateOrderError at a day that can't be in the flow's order."""
    import pandas as pd

    from . import dates

    if not any(isinstance(value, str) for value in values):
        return None
    times = dates.as_time(pd.Series(values, dtype=object), column)
    if times is None:
        return None
    if times.dt.tz is not None:
        times = times.dt.tz_convert(None)
    when = {at: (time, time) for at, time in enumerate(times)
            if not pd.isna(time)}
    labels = dates.periods(values)
    for at in when:
        if values[at] in labels:
            first, after = dates.span(values[at])
            when[at] = first, after - pd.Timedelta(microseconds=1)
    places, latest, back = list(when), None, False
    for start, end in when.values():
        back = back or latest is not None and end < latest
        latest = start if latest is None else max(latest, start)
    if back:
        places.sort(key=lambda at: (when[at][1], when[at][1] - when[at][0]))
    return places + [at for at in range(len(values)) if at not in when]


def value_order(values: list, column) -> list:
    """The order for a chart per value, as positions in `values`: text dates
    by date and numbers held as text by number. The rest stays as it is."""
    import pandas as pd

    from . import amounts

    order = time_order(values, column)
    if order is not None:
        return order
    cells = pd.Series(values, dtype=None if values else object)
    if not amounts.is_number(cells):
        k = amounts.look(cells)
        if k.kind in ("plain", "marked"):
            order = amounts.read(cells, k.marks)
    return (cells if order is None else order.sort_values(
        kind="stable")).index.tolist()


def rows_for(table, column: str, value):
    """The rows of a second table that go with one value of `column`. All of
    them, if it has no such column."""
    from .conditions import same_value

    label = _there(table, [column])
    if not label:
        return table
    cells = table[label[0]]
    hits = (cells == value).fillna(False).astype(bool)
    if not hits.any():
        with _stops_on("compare"):
            hits = same_value(cells, [value])
    return table[hits.to_numpy()]
