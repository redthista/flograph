"""What the steps of a flow do, read from the text of its file: for somebody
who hasn't decided yet whether to open it (`ui.ask_first`). No line of its code
is run, and no place it names is looked at. No Qt.

What a step with code of its own does, nobody can say. It is named, and the
code is there to be read.
"""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from contextlib import suppress
from dataclasses import dataclass, fields
from itertools import product
from math import prod
from typing import Any, Callable, Collection, Iterator, Mapping, Optional
from urllib.parse import parse_qs, urlsplit

from flograph import secrets
from flograph.core import container, input_panel, packs, varlinks
from flograph.core.controls import lines_to_values, selected_values
from flograph.core.graph import GraphError
from flograph.core.node import NodeInstance
from flograph.engine import cache_persistence
from flograph.engine.check_steps import is_own_code
from flograph.engine.outline import _file_param, _sends
from flograph.unattended import _kind_of

_COMMAND = "flograph.automation.shell_command"
_FILES = "flograph.automation.file_operations"
_REQUEST = "flograph.connect.http_request"
_DUCKDB = "flograph.connect.duckdb_query"
_SQL = "flograph.connect.sql_query"
_SQLITE = "flograph.io.read_sqlite"
_READ_FILE = "flograph.io.read_file"        # can be an SQLite one
_NOTIFY = "flograph.automation.notify"
_DATAIKU = frozenset(f"flograph.connect.dataiku_{what}"
                     for what in ("source", "upload", "action"))
_AI = frozenset(f"flograph.ai.llm_{what}"
                for what in ("classify", "enrich", "extract"))
#: The page of these is typed into them, with gaps for what a table holds.
_PAGES = {"flograph.viz.html_template": "template",
          "flograph.viz.svg_template": "svg_source"}
#: A gap that can become a part of the page itself: it lets one in as it is, or
#: stands in a part and not in quotes.
_GAP = re.compile(r"""\{\{\{|<(?=[a-z/{])
                      (?:[^<>"'{]|\{(?!\{)|"[^"]*"|'[^']*')*\{\{""",
                  re.IGNORECASE | re.VERBOSE)
#: Settings that name a file, or an address, and don't say so by their type.
_NAMES_A_FILE = {"flograph.automation.wait_for_file": "path",
                 "flograph.io.read_html": "url"}

#: What in a page can do something: parts of it, and addresses. A browser reads
#: over the ends of lines in one.
_LIVE = re.compile("|".join((
    r"<(?:script|iframe|frame|object|embed|applet|meta|link|base|form)\b",
    r"[\t\r\n]*".join("javascript:"), "data:text/html")), re.IGNORECASE)
#: Without one of these it is no page.
_COULD_BE_LIVE = re.compile("[<:]")
#: And settings of its parts, from the first part on. An address can be written
#: in numbers. What begins with "on" is code if something is called or set.
_PART = re.compile(r"<[a-z]", re.IGNORECASE)
_LIVE_INSIDE = re.compile(
    r"""[\s/"']on[a-z]+\s*=\s*(?:"[^"(=`&\\+]*|'[^'(=`&\\+]*|[^\s>"'(=`&\\+]*)
                               [(=`&\\+]
        |[\s/"']on[a-z]+\s*=\s*(?:"[^"]*|'[^']*)\bnew\s
        |\bsrcdoc\s*=
        |=\s*(?:"[^"]*|'[^']*|[^\s>"']{0,40})&(?:\#|colon|tab|newline)""",
    re.IGNORECASE | re.VERBOSE)

#: In a page an address can begin with the // alone, and one with \\ is on
#: another PC. Elsewhere both can be a good many other things.
_ADDRESS = re.compile(r"""(?:\b(?:https?|ftp|wss?):|(?<=["'(=]))
                          //[^\s"'<>\\`{}|]+""", re.IGNORECASE | re.VERBOSE)
_SHARE = re.compile(r"""(?<=["'(=])\\\\[^\s"'<>\\`{}|()]+\\[^"'<>`{}|()]*""")
#: names for the parts of a picture, not addresses anybody goes to
_NOT_VISITED = ("www.w3.org",)
#: a key that code asks its surroundings for
_ASKS_FOR = re.compile(
    r"\b(?:environ(?:\.get)?|getenv)\s*[\[(]\s*[\"']([^\"']+)[\"']")

#: What in SQL is no part of the question: texts, names in quotes, remarks. Only
#: as all databases read them alike. What comes right after a -- is no remark to
#: MySQL, and where there is `more` than words, it stays as it is.
_ASIDE = re.compile(r"""
    (?P<text>(?<!q)'[^'\\]*')
    | (?P<name>"[^"\\]*" | `(?:[\w .]|-(?!-))*` | \[(?:[\w .]|-(?!-))*\])
    | (?<!-)--(?:[ \t][^\n]*
                 | (?P<words>[^\n'"`;(\\\#$/[]*)(?=(?P<more>[^\n])?))
    | (?<!/)/\*(?!\w*!)(?:(?!/\*).)*?\*/""",
                    re.VERBOSE | re.DOTALL | re.IGNORECASE)
#: What they don't: quotes that are doubled where a text begins or ends, and
#: characters that end a line, or the SQL, to some...
_READ_IN_TWO_WAYS = re.compile(
    r"""'''|\"""|\r(?!\n)|[\0-\x08\x0b\x0c\x0e-\x1f\x7f\x85\u2028\u2029]""")
#: ...and whatever is left of quotes, brackets and remarks, or not known here.
_NOT_KNOWN = re.compile(r"[^\w\s.,()*+/%=<>!|&~^:@?-]|--|//|/\*|\*/")
#: To explain a question isn't to ask it. EXPLAIN ANALYZE carries it out, and
#: that can be anything.
_ASKS = re.compile(r"[\s(]*(?:(?:explain\s+)?(?:select|with|values)|show"
                   r"|describe)\b", re.IGNORECASE)
#: What begins with one of these changes something...
_CHANGES = re.compile(
    r"(?:^|[;()])\s*(?:insert|update|delete|merge|drop|create|alter|grant"
    r"|revoke|truncate|replace)\b(?!\s*\()", re.IGNORECASE)
#: ...and with one of these in it, it could: there needn't be a ; before it.
_COULD_CHANGE = re.compile(
    r"\b(?:into|insert|update|delete|merge|drop|create|alter|grant|revoke|deny"
    r"|truncate|exec|execute|backup|restore|bulk|dbcc|kill|shutdown|enable"
    r"|disable|reconfigure|rename|receive|writetext|updatetext|nextval"
    r"|next\s+value|(?:on|end|move)\s+conversation)\b(?!\s*\()", re.IGNORECASE)
#: `WITH paid (region, total) AS (SELECT`: a table that is named there. Not the
#: columns of `f(1) AS (values int)`.
_NAMED_THERE = re.compile(
    r"(?<![\w$.])[\w$]+\s*\([^()]*\)(?=\s*as\s*(?:(?:not\s+)?materialized\s*)?"
    r"\([\s(]*(?:(?:select|with)\b(?!\s*[,)])|values\s*\())", re.IGNORECASE)
_BEFORE_A_BRACKET = re.compile(r"(?<![\w$.])[\w$.]+(?=\s*\()")
_AROUND_A_DOT = re.compile(r"(?<!\s)\s*\.\s*")
#: DuckDB takes 'S:/in.csv' for a table.
_NAMES_A_FILE_IN_SQL = re.compile(r"""['"][^'"]*[./\\:*][^'"]*['"]""")
#: "" that it doesn't change anything
_HOW_SURE = ("", "may", "can")
#: What stands before a "(" in a plain question.
_HARMLESS_SQL = frozenset("""
    abs all and any array_agg as asc avg between bit bool boolean by case cast ceil
    ceiling char character charindex chr coalesce concat concat_ws convert cos
    count cross cume_dist current_date current_timestamp date date_add
    date_diff date_format date_part date_sub date_trunc datediff dateadd
    datefromparts datename datepart datetime datetime2 day dayofmonth
    dayofweek dayofyear decimal dense_rank desc distinct else end eomonth
    escape except exists exp extract filter first_value float floor for format
    from full getdate getutcdate greatest group group_concat grouping having
    hour if ifnull iif ilike in initcap inner instr int integer intersect
    interval is isdate isnull isnumeric join json_extract json_query
    json_value julianday key lag last_day
    last_value lateral lead least left len length like limit listagg ln
    localtimestamp locate log log10 lower lpad ltrim max median min minute mod
    month monthname not now nth_value ntile nullif numeric nvarchar nvl nvl2
    offset on or order outer over partition patindex percent_rank
    percentile_cont percentile_disc position power quarter rank regexp_replace
    replace replicate reverse right rlike round row_number rows rpad rtrim
    second select sign sin some space sqrt stddev stddev_pop stddev_samp stdev
    str str_to_date strftime string_agg string_split stuff substr substring
    sum sysdate then time timestamp timestampdiff to_char to_date to_number
    to_timestamp top total translate trim trunc truncate try_cast try_convert
    union unique upper using values var var_pop var_samp varchar variance week
    weekday when where with within year
    """.split())


@dataclass(frozen=True)
class WhatItRuns:
    #: (step, code): its own, a formula that can do more than count, a command
    #: for this PC, a page of its own
    code: tuple[tuple[str, str], ...] = ()
    #: (step, question to a database). What that can do is among `acts`.
    sql: tuple[tuple[str, str], ...] = ()
    #: (step, name of the pack it is from): one of this PC
    packs: tuple[tuple[str, str], ...] = ()
    #: (step, "sends an email to ...")
    acts: tuple[tuple[str, str], ...] = ()
    #: (step, file)
    writes: tuple[tuple[str, str], ...] = ()
    #: files and folders
    reads: tuple[str, ...] = ()
    #: addresses on the web, wherever in the flow they stand
    web: tuple[str, ...] = ()
    #: (name, "goes to api.example.com"): of the user's Secrets, or of what
    #: else there is around flograph
    secrets: tuple[tuple[str, str], ...] = ()
    #: how many saved results it brings along
    results: int = 0
    #: steps nothing can be said of
    unread: tuple[str, ...] = ()


def read(file: container.ProjectFile, known) -> WhatItRuns:
    """`known` are the steps of this flograph. On any thread. Raises GraphError
    if the flow in the file can't be read."""
    flow = _flow_in(file)
    runs, shown = _of_the_steps(flow, known)
    flow = {**flow, "nodes": shown}
    return _together([runs, WhatItRuns(
        reads=(str(flow.get("env_path") or ""), *_shares(flow)),
        web=tuple(_addresses(flow)), results=_results(file))])


def read_copied(payload: Mapping[str, Any], known) -> WhatItRuns:
    """The same of steps that are on the clipboard."""
    try:
        return _of_the_steps({**payload, "nodes": list(payload["nodes"])},
                             known)[0]
    except Exception:           # not as flograph writes them
        return WhatItRuns(unread=("A step",))


def _of_the_steps(flow: Mapping[str, Any], known
                  ) -> tuple[WhatItRuns, list[dict[str, Any]]]:
    """What they run, and the steps with their variables filled in."""
    wired = _wired(flow)
    nodes = [_node(entry, known) for entry in flow["nodes"]]
    values = _values(nodes, wired)
    found, shown = [], []
    for entry, node in zip(flow["nodes"], nodes):
        name = str(entry.get("label") or "") or (
            node.spec.label if node else "") or "A step"
        try:
            params = values.now(node)
            found.append(_of_a_step(name, node, params, values,
                                    wired[node.id]))
            entry = {**entry, "params": params}
        except Exception:       # not as flograph writes one
            code = str(entry.get("code") or "")
            found.append(WhatItRuns(code=((name, code),) if code else (),
                                    unread=(name,)))
        shown.append(entry)
    return _together(found), shown


def _together(found: list[WhatItRuns]) -> WhatItRuns:
    joined = {each.name: tuple(one for runs in found
                               for one in getattr(runs, each.name))
              for each in fields(WhatItRuns) if each.name != "results"}
    for name in ("reads", "web", "secrets"):
        joined[name] = tuple(filter(None, dict.fromkeys(joined[name])))
    return WhatItRuns(**joined, results=sum(runs.results for runs in found))


def _of_a_step(name: str, node: NodeInstance, params: Mapping[str, Any],
               values: "_Values", wired: Collection[str]) -> WhatItRuns:
    """`params`: its settings with the variables filled in. `wired`: its inputs
    that have a wire."""
    code, sql = _code_of(node, values), _sql_of(node, node.params)
    asked = values.ways(sql)
    changes = max(map(_changes, asked or [sql]), key=_HOW_SURE.index)
    if asked is None or values.open_in(sql):
        changes = changes or "may"
    chosen = [params]
    if _does(node, params, "", changes) or any(_opened(node, params)):
        chosen += values.others(node, params)
    servers = [_server(node, each, wired) for each in chosen]
    target = _file_param(node, params)
    pack = packs.loaded(node.spec.pack) if node.spec.pack else None
    files = [one for each in chosen for one in _opened(node, each)
             if one[:5] != "data:"]
    on_the_web = {_place(one): None for one in files if "://" in one
                  and not one.lower().startswith("file:")}
    return WhatItRuns(
        code=((name, code),) if code else (),
        sql=((name, _with_values(sql, asked or [])),) if sql else (),
        packs=((name, pack.name if pack else node.spec.pack),)
        if node.spec.pack and not node.code_override else (),
        acts=tuple((name, one) for one in dict.fromkeys((
            *(_does(node, each, server, changes)
              for each, server in zip(chosen, servers)),
            *(f"asks {place}" for place in on_the_web))) if one),
        writes=((name, _said(params, target) or "a file"),) if target else (),
        reads=tuple(one for one in files if not one.lower().startswith(
            ("http:", "https:", "ftp:"))),
        secrets=(*((key, f"goes to {server}" if server and (
                        f"that {key} names" not in server) else
                    f"is used by {name}")
                   for each, server in zip(chosen, servers)
                   for key in _secrets_of(node, each, wired)),
                 *((key, f"is read by the code of {name}")
                   for key in _ASKS_FOR.findall(code))))


# ----------------------------------------------------------- what is in a file

def _flow_in(file: container.ProjectFile) -> dict[str, Any]:
    try:
        text = container.flow_to_open(file) or b""
        flow = json.loads(text.decode("utf-8"))["graph"]
        steps = flow.get("nodes") or []
        if all(isinstance(entry, dict) for entry in steps):
            return {**flow, "nodes": steps}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    raise GraphError("The flow in the file can't be read.")


def _node(entry: Mapping[str, Any], known) -> Optional[NodeInstance]:
    """None for one that isn't as flograph writes it."""
    try:
        spec = _kind_of(entry, known)
        params = {each.name: each.default for each in spec.params}
        return NodeInstance(str(entry.get("id")), spec, entry.get("code"),
                            {**params, **(entry.get("params") or {})})
    except Exception:
        return None


def _wired(flow: Mapping[str, Any]) -> dict[str, set[str]]:
    """The inputs of each step that have a wire."""
    wired: dict[str, set[str]] = defaultdict(set)
    for wire in flow.get("connections") or ():
        with suppress(Exception):
            step, port = wire["dst"]
            wired[str(step)].add(str(port))
    return wired


def _said(params: Mapping[str, Any], name: str) -> str:
    return str(params.get(name) or "").strip()


# ------------------------------------------------------------- its variables

#: What a control can still hand on: anything, or a list. That is a list of
#: texts in quotes, which a formula reads as one and SQL needn't.
_ANY_TEXT, _A_LIST = "any text", "a list"
#: The controls that hand on a number, a date or a yes, whatever is in the file.
_NO_TEXT = frozenset("""
    slider number range date date_range datetime time toggle colour""".split())
#: How often a value can name another one that does.
_DEEPEST = 5
#: So many of the ways to fill in a text are shown.
_MOST_SHOWN = 20
#: Longer than anybody types one, so nobody looks at what it says. In letters.
_LONGEST_FORMULA, _LONGEST_SQL = 5_000, 20_000


@dataclass(frozen=True)
class _Value:
    """What a `${name}` stands for, as far as the file says."""

    #: what it is now, and what else somebody can choose
    can_be: tuple[str, ...] = ()
    #: whether it can still become something else, see above: nobody has
    #: chosen yet, or another step has a say in it
    open: str = ""


class _Values(dict):
    """{name: its _Value}, and the settings of the steps with those filled in."""

    #: So many letters are filled in for all of a flow, and a text counts for
    #: a few more than it has. What would take more is not looked at.
    left, _EACH = 8 << 20, 20

    def ways(self, text: str, names: "Optional[Collection[str]]" = None,
             fill: Callable[..., str] = varlinks.substitute,
             most: Optional[int] = None) -> Optional[list[str]]:
        """What a text can become by what is chosen for the variables in it,
        first as it is now. None if that is too much to look at. What nobody
        knows yet stays as it is typed."""
        found = varlinks.PATTERN.findall(text)
        if not found:
            return [text]
        choices = {}
        for name in dict.fromkeys(name for env, name in found if not env):
            value = self.get(name, _Value()) if (
                names is None or name in names) else _Value()
            as_typed = [f"${{{name}}}"] if value.open or not value.can_be else []
            choices[name] = [*value.can_be, *as_typed][:most]
        longest = {name: max(map(len, texts)) for name, texts in choices.items()}
        letters = prod(map(len, choices.values())) * (self._EACH + len(
            text) + sum(longest[name] for env, name in found if not env))
        if letters > self.left:
            return None
        self.left -= letters
        env = {name: f"${{env:{name}}}" for env, name in found if env}
        return list(dict.fromkeys(fill(text, dict(zip(choices, chosen)), env)
                                  for chosen in product(*choices.values())))

    def open_in(self, text: str) -> str:
        """Whether one of the variables in a text can become something that the
        file doesn't say, and what."""
        return max((_ANY_TEXT if env else self.get(name, _Value()).open
                    for env, name in varlinks.PATTERN.findall(text)),
                   default="")

    def any_like(self, pattern: re.Pattern, text: str) -> bool:
        """Whether that is in a value that can stand in a text."""
        return any(pattern.search(each)
                   for name in {name for _env, name in
                                varlinks.PATTERN.findall(text)}
                   for each in self.get(name, _Value()).can_be)

    def closed_in(self, text: str) -> bool:
        """Whether a text names a variable whose value could stand there."""
        return any(name in self and self[name].can_be and not self[name].open
                   for env, name in varlinks.PATTERN.findall(text) if not env)

    def now(self, node: NodeInstance) -> dict[str, Any]:
        """The settings of a step, as they are now."""
        filled = {name: self.ways(text, most=1)
                  for name, text in varlinks._param_texts(node)}
        if None in filled.values():
            raise ValueError("more than anybody looks at")
        return {**node.params, **{name: way for name, [way] in filled.items()}}

    def others(self, node: NodeInstance,
               now: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
        """The settings with whatever else can be chosen for the variables in
        one of them. SQL is looked at by itself."""
        for name, text in varlinks._param_texts(node):
            if name != "query":
                yield from ({**now, name: way}
                            for way in self.ways(text) or [text]
                            if way != now[name])


def _values(nodes: "list[Optional[NodeInstance]]",
            wired: Mapping[str, Collection[str]]) -> _Values:
    values = _Values()
    for node in filter(None, nodes):
        with suppress(Exception):
            values.update(_given_by(node, bool(wired[node.id])))
    for _ in range(_DEEPEST):
        values.update({name: _with_others(value, values)
                       for name, value in list(values.items())})
    # What still names another one names itself, or goes on for too long.
    values.update({name: _Value(open=_ANY_TEXT)
                   for name, value in list(values.items())
                   if any(values.closed_in(text) for text in value.can_be)})
    return values


def _given_by(node: NodeInstance, wired: bool) -> dict[str, _Value]:
    """The variables that come from this step."""
    if is_own_code(node, node.params):
        return {name: _Value(open=_ANY_TEXT)
                for name in varlinks.provided_names(node)}
    if varlinks.is_vars(node):
        typed, _problems = varlinks.parse_assignments(
            node.params.get(varlinks.ASSIGNMENTS_PARAM))
        return {name: _Value(open=_ANY_TEXT) if wired else _Value((value,))
                for name, value in typed.items()}
    params, names = node.params, varlinks._control_names(node)
    if varlinks.is_panel(node):
        chosen = input_panel.parse_values(params.get("value"))
        fields = {each["name"]: each for each in input_panel.parse_fields(
            params.get("fields"))[0]}
        return {name: _of_a_control(
            fields[port.key]["shape"],
            [chosen.get(port.key), fields[port.key]["opts"].get("default")],
            str(fields[port.key]["opts"].get("options") or "").split("|"),
            True, wired) for name, port in names.items()}
    return dict.fromkeys(names, _of_a_control(
        node.spec.control, [params.get("value")],
        lines_to_values(params.get("items")), params.get("all_option"), wired))


def _of_a_control(shape: str, now: list, listed: list[str], none_too: Any,
                  wired: bool) -> _Value:
    """`none_too`: a choice of nothing is offered as well."""
    listed = [each.strip() for each in listed if each.strip()]
    if shape in ("multi", "list"):
        picked = [one for each in now for one in selected_values(each)]
        return _Value((str(picked or listed), str(picked + listed)),
                      _A_LIST if wired or not listed else "")
    can_be = [*(str(one).strip() for one in now if one not in (None, "")),
              *listed]
    if can_be and none_too and shape == "choice":
        can_be.append("")
    return _Value(tuple(can_be), _ANY_TEXT if shape not in _NO_TEXT and (
        wired or not can_be) else "")


def _with_others(value: _Value, values: _Values) -> _Value:
    """What is typed into a control can name another one."""
    can_be: dict[str, None] = {}
    for text in value.can_be:
        ways = values.ways(text)
        if ways is None:
            return _Value(open=_ANY_TEXT)
        can_be.update(dict.fromkeys(ways))
    return _Value(tuple(can_be), max(
        value.open, *map(values.open_in, value.can_be), ""))


# --------------------------------------------------------- code of its own

def _code_of(node: NodeInstance, values: _Values) -> str:
    if node.code_override:
        return str(node.code_override)
    if node.type_id == _COMMAND:
        command = _said(node.params, "command")
        return _with_values(command, values.ways(command) or [])
    if node.type_id in varlinks.FORMULAS:
        return _formula_of(node, values)
    no_page = "query" if _sql_of(node, node.params) else ""
    pages = []
    for name, text in node.params.items():
        if isinstance(text, str) and name != no_page and (
                _COULD_BE_LIVE.search(text) or values.any_like(
                    _COULD_BE_LIVE, text)):
            ways = values.ways(text)
            pages += [text] if ways is None else [
                way for way in ways if _is_a_page(node, name, way)][:_MOST_SHOWN]
    return "\n\n".join(pages)


def _formula_of(node: NodeInstance, values: _Values) -> str:
    """The formula, if it can do more than count, whatever is chosen for the
    variables in it. One in quotes is a text there: `varlinks.fill_formula`."""
    setting = varlinks.FORMULAS[node.type_id]
    typed = str(node.params.get(setting) or "")
    outside = "".join(piece for piece, stands_in
                      in varlinks.formula_pieces(typed) if not stands_in)
    ways = values.ways(typed, {name for _env, name in
                               varlinks.PATTERN.findall(outside)},
                       varlinks.fill_formula)
    if ways is None or values.open_in(outside) == _ANY_TEXT:
        return typed
    for filled in ways:
        if any(len(line) > _LONGEST_FORMULA for line in filled.splitlines()) \
                or is_own_code(node, {**node.params, setting: filled}):
            return _with_values(typed, [filled])
    return ""


def _with_values(typed: str, ways: list[str]) -> str:
    if ways in ([], [typed]):
        return typed
    more = len(ways) - _MOST_SHOWN
    return "\n".join([typed, "", "# With the variables filled in:",
                      *ways[:_MOST_SHOWN],
                      *([f"# and {more} more"] if more > 0 else ())])


def _is_a_page(node: NodeInstance, name: str, text: str) -> bool:
    spec = node.spec.param(name)
    if not text.strip() or spec is not None and text == spec.default:
        return False
    if _LIVE.search(text) or (
            _PAGES.get(node.type_id) == name and _GAP.search(text)):
        return True
    part = _PART.search(text)
    return part is not None and _LIVE_INSIDE.search(text, part.end()) is not None


# ------------------------------------------------------ outside the flow

def _does(node: NodeInstance, params: Mapping[str, Any], server: str,
          changes: str) -> str:
    """What a step does outside the flow, with the server it goes to.
    `changes`: whether SQL typed into it does, see `_changes`."""
    kind, does = node.type_id, _sends(node, params)
    if kind == _REQUEST:
        method = _said(params, "method").upper()
        return (f"asks {server or 'the web'}" if method == "GET" else
                f"sends a {method} request to {server or 'the web'}")
    if kind == "flograph.connect.rest_paginate":
        return f"asks {server or 'the web'}"
    if kind == _DUCKDB:         # it has the tables that are wired to it
        return "runs SQL that may read or write files" if (
            changes or _NAMES_A_FILE_IN_SQL.search(_said(params, "query"))
            ) else ""
    if kind in (_SQL, _SQLITE, _READ_FILE) and changes:
        return f"runs SQL that {changes} change {server}"
    if kind in (_SQL, _SQLITE):
        return f"asks {server}"
    if kind == "flograph.connect.sql_write":
        return (f"writes to the table {_said(params, 'table')} in {server}")
    if kind == _FILES and does:
        what, to = _said(params, "source"), _said(params, "destination")
        return does + (f": {what}" if what else "") + (f" to {to}" if to else "")
    if kind in _DATAIKU:
        return (f"runs SQL that {changes} change a database, in Dataiku"
                if changes else does or "reads from Dataiku") + (
            f" on {server}" if server else "")
    if kind == "flograph.ai.llm_config":
        return f"uses the AI service at {server}"
    if kind in _AI:
        does = "sends its table to an AI service"
    if kind == _NOTIFY and _said(params, "channel") == "webhook" and server:
        return f"sends a message to {server}"
    return f"{does}, through {server}" if does and server else does


def _server(node: NodeInstance, params: Mapping[str, Any],
            wired: Collection[str]) -> str:
    """The server a step goes to by its settings, as it can stand in a
    sentence, or ""."""
    kind = node.type_id
    if kind in (_REQUEST, "flograph.connect.rest_paginate"):
        return _place(_said(params, "url"))
    if kind in (_SQL, "flograph.connect.sql_write"):
        return _database(_said(params, "url"))
    if kind in (_SQLITE, _READ_FILE):
        return _database(f"sqlite:///{_said(params, 'path')}")
    if kind in _DATAIKU:
        return _place(_said(params, "host"))
    if kind == _NOTIFY:
        return _place(_said(params, "smtp_host" if _said(
            params, "channel") == "email" else "endpoint"))
    if kind in _AI or kind == "flograph.ai.llm_config":
        if "config" in wired:
            return ""           # the step on that wire has it
        return _place(_said(params, "base_url")) or (
            "api.anthropic.com" if _said(params, "provider") == "anthropic"
            else "api.openai.com")
    return ""


def _place(address: str) -> str:
    """The server in an address, in whatever way that is typed. A part of its
    name that nobody knows yet is there as [customer]."""
    if not address:
        return ""
    with suppress(ValueError):
        kind, sep, rest = _marked(address).rpartition("://")
        server = urlsplit(f"//{rest}").netloc.rpartition("@")[2]
        if name := re.fullmatch(f"{_FROM}(\\w+){_TO}(?::.*)?", server):
            return f"the server that {name.group(1)} names"
        host = urlsplit(f"//{server}").hostname or ""
        for name in re.findall(f"{_FROM}\\w+{_TO}", server):
            host = host.replace(name.lower(), name)
        return _unmarked(host if not sep or kind.lower() in ("http", "https")
                         else f"{kind}://{host}")
    return "a server that can't be read"


def _database(address: str) -> str:
    """The same for the address of a database, which can be a file."""
    if name := varlinks.PATTERN.fullmatch(address):
        return f"the database that {name.group(2)} names"
    with suppress(ValueError):
        parts = urlsplit(_marked(address))
        more = parse_qs(parts.query)
        host = parts.hostname or "".join(more.get("host", ())[:1])
        if host:
            return f"the database on {_place(parts.netloc or host)}"
        if parts.path.strip("/") and not more:
            return "the database " + _unmarked(os.path.basename(
                parts.path.replace("\\", "/")))
    return "a database"


#: What stands around the name of a variable that nobody knows the value of,
#: while an address is taken apart: letters to whatever does that.
_FROM, _TO = "\ue000", "\ue001"


def _marked(text: str) -> str:
    return varlinks.PATTERN.sub(rf"{_FROM}\2{_TO}", text)


def _unmarked(text: str) -> str:
    return text.replace(_FROM, "[").replace(_TO, "]")


def _sql_of(node: NodeInstance, params: Mapping[str, Any]) -> str:
    """What is typed into a step for a database, or ""."""
    kind, sql = node.type_id, _said(params, "query")
    if kind == _DUCKDB or (
            kind == _SQL and _said(params, "mode") != "table") or (
            kind == _SQLITE and _said(params, "source") != "table") or (
            kind == _READ_FILE and _said(params, "source") != "table"
            and _said(params, "format") in ("auto", "sqlite")) or (
            kind in _DATAIKU and _said(params, "operation") == "SQL query"):
        return sql
    return ""


def _changes(sql: str) -> str:
    """Whether SQL "can" change something, or "may", as far as that can be told
    from its text. "" for a plain question, and where a table was only named."""
    if len(sql) > _LONGEST_SQL:
        return "may"
    typed = varlinks.PATTERN.sub("0", sql)  # whoever asks knows of those
    sql, with_words = (_ASIDE.sub(
        lambda aside: " 0 " if aside["text"] else " _name_ " if aside["name"]
        else aside[0] if aside["more"]
        else f" {words and aside['words'] or ''} ", typed).strip(" \t\r\n;")
        for words in (False, True))
    if _CHANGES.search(sql):
        return "can"
    asks = not sql or (
        _ASKS.match(sql) and not _NOT_KNOWN.search(sql)
        and not _COULD_CHANGE.search(with_words)
        and all(name.lower() in _HARMLESS_SQL for name in
                _BEFORE_A_BRACKET.findall(_NAMED_THERE.sub(
                    " ", _AROUND_A_DOT.sub(".", with_words)))))
    return "" if asks and not _READ_IN_TWO_WAYS.search(typed) else "may"


def _opened(node: NodeInstance, params: Mapping[str, Any]) -> Iterator[str]:
    """The files, folders and addresses a step reads by its settings."""
    for spec in node.spec.params:
        if (spec.type in ("file_open", "folder_open")
                or _NAMES_A_FILE.get(node.type_id) == spec.name):
            if named := _said(params, spec.name):
                yield named
    if node.type_id == _DUCKDB:
        for line in _said(params, "files").splitlines():
            if not line.lstrip().startswith("#"):
                yield line.partition("=")[2].strip()


def _secrets_of(node: NodeInstance, params: Mapping[str, Any],
                wired: Collection[str]) -> Iterator[str]:
    """The names of all that its settings take from the PC they run on, and
    what it looks for there by itself."""
    for setting, _text in varlinks._param_texts(node):
        yield from (name for env, name in varlinks.PATTERN.findall(
            str(params[setting])) if env)
    if _said(params, "api_key"):
        return
    if node.type_id in _DATAIKU:
        yield "DKU_API_KEY"
    elif "config" not in wired and (
            node.type_id in _AI or node.type_id == "flograph.ai.llm_config"):
        yield secrets.provider_key(_said(params, "provider"))


# --------------------------------------------------------- all over the flow

def _addresses(flow: Mapping[str, Any]) -> Iterator[str]:
    """Without what comes after a "?", which can be a key and says little."""
    for text in _texts(flow):
        for found in _ADDRESS.findall(_marked(text)):
            address = found.split("?")[0].split("#")[0].rstrip(".,;:)]*/")
            host = _host(address)
            if host and host not in _NOT_VISITED:
                yield _unmarked(address)


def _shares(flow: Mapping[str, Any]) -> Iterator[str]:
    for text in _texts(flow):
        yield from map(_unmarked, _SHARE.findall(_marked(text)))


def _host(address: str) -> Optional[str]:
    try:
        host = urlsplit(address).hostname
        return host if host and re.search(r"\w", host) else None
    except ValueError:
        return None


def _texts(value: Any) -> Iterator[str]:
    """Every text in it, however deep."""
    waiting = [value]
    while waiting:
        each = waiting.pop()
        if isinstance(each, str):
            yield each
        elif isinstance(each, dict):
            waiting.extend(reversed(list(each.values())))
        elif isinstance(each, (list, tuple)):
            waiting.extend(reversed(each))


def _results(file: container.ProjectFile) -> int:
    beside = cache_persistence._cache_dir_for(file)
    return len(file.blob_members()) or (
        sum(1 for _ in beside.glob("*.pkl")) if beside.is_dir() else 0)
