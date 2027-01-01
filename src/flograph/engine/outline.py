"""What `flograph run` will make of a saved flow, before it does.

The window shows this where somebody is about to have a flow run with nobody
there: what is made and where, what is sent, what is left out, and what a saved
result answers for. So it goes by the runner's own rules (`engine.headless`),
and not by a second set of them that would one day say something else. The run
asks here as well, for what it should have made (`products`).

It is worked out from the project file, since that is what a run starts from,
and not from what is on the canvas and hasn't been saved. Nothing is run, and
nothing in the graph is changed.

What a step with code of the user's own will do, nobody can say. It is named as
such.
"""
from __future__ import annotations

import copy
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional

from flograph import places, secrets
from flograph.core import varlinks
from flograph.core.controls import (
    as_iso_date, as_number, as_offered, cast_choice, colour_value,
    datetime_value, lines_to_values, time_value,
)
from flograph.core.events import GraphEvents
from flograph.core.reportlinks import is_reader, page_of

from .cache_persistence import resolve_entries
from .check_steps import adds, is_own_code
from .headless import (
    _cant_tell_what_is_in, _held_by, _kept_back, _not_settable, _Stored,
    apply_overrides, frame_members, left_out, switched_off,
)
from .report_export import ReportExportError, target_path
from .scheduler import RunFlags


@dataclass(frozen=True)
class Makes:
    """A file that a step writes."""
    node_id: str
    label: str
    what: str           # "the report page Weekly sales, as PDF"
    #: in full, as it is called on that day. [region] stands in it for a value
    #: only the run will know. "" if the step has no file name to go by
    path: str
    #: "new": a file of its own each time; "over": in place of the last one;
    #: "adds": behind what is there; "parts": a folder with one for each value,
    #: and only those of its own values are replaced; "fails": it stops if there
    #: is one already
    each_time: str
    relative: bool      # it lies where the project lies


@dataclass(frozen=True)
class Sends:
    """A step that does something outside the flow, other than write a file."""
    node_id: str
    label: str
    what: str           # to go after its name: "sends an email to a@b.example"


@dataclass(frozen=True)
class OwnCode:
    node_id: str
    label: str


@dataclass(frozen=True)
class Held:
    """A step that isn't run: it is left out, with what hangs below it, or a
    saved result answers for it."""
    node_id: str
    label: str
    why: str                        # "frozen" | "asked" | "off" | "bypassed"
    words: str                      # to go after its name: "is switched off"
    saved_from: Optional[datetime]  # when that result was made
    below: int                      # how many steps are left out with it
    #: the names of those that would have made or sent something, it included
    makes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Var:
    """A variable that --var, or a schedule, can give another value."""
    name: str
    value: str                  # in the flow
    from_wire: Optional[str]    # the step whose value may come before it
    fixed_date: bool            # it is one day or month, whenever it runs
    node_id: str = ""


@dataclass
class Outline:
    makes: list[Makes] = field(default_factory=list)
    sends: list[Sends] = field(default_factory=list)
    own_code: list[OwnCode] = field(default_factory=list)
    held: list[Held] = field(default_factory=list)
    variables: list[Var] = field(default_factory=list)
    #: why a run would not even start, in the run's own words. "" if it would
    refused: str = ""


def outline(graph, project: "str | Path",
            values: Optional[Mapping[str, str]] = None,
            when: Optional[datetime] = None) -> Outline:
    """What a run of this saved project makes on that day, with these values
    for its variables."""
    found = Outline(variables=_variables(graph))
    project = os.path.abspath(project)
    graph = _a_copy(graph)
    try:
        named, changed = apply_overrides(graph, dict(values or {}))
    except ValueError as exc:
        found.refused = str(exc)
        return found
    holds, unknown = frame_members(graph)
    flags = RunFlags(graph, holds)
    stored = _Stored(resolve_entries(graph, project))
    found.refused = " ".join(
        [_cant_tell_what_is_in(unknown, project).replace("\n", " ")] if unknown
        else _not_settable(graph, project, stored, flags, holds, named,
                           changed))

    out, waiting = left_out(graph, stored, flags)
    served = _kept_back(graph, flags) & set(stored) - out
    running = set(graph.nodes) - out - served
    makers = products(graph)

    def held(node_id: str, why: str, words: str, taken=(),
             made: Optional[float] = None) -> Held:
        return Held(node_id, graph.nodes[node_id].label, why, words,
                    datetime.fromtimestamp(made) if made else None,
                    max(len(taken) - 1, 0),
                    tuple(graph.nodes[n].label for n in graph.topo_order()
                          if n in makers and n in {node_id, *taken}))

    off = switched_off(graph, flags)
    known = secrets.values(graph)
    settings = _settings(graph)
    own = os.path.dirname(project)
    starts = places.place_of(graph, project, run=True, started_in=own).base
    for node_id in graph.topo_order():
        node, below = graph.nodes[node_id], graph.successors(node_id)
        if node_id in off:
            found.held.append(held(
                node_id, "off", _held_by(graph, holds, node_id, "active"),
                off[node_id]))
        elif node_id in waiting:
            found.held.append(held(
                node_id, "asked", _held_by(graph, holds, node_id, "manual"),
                waiting[node_id]))
        elif node_id in served:
            # not one in the middle of others that don't run either
            if not below or not running.isdisjoint(below):
                found.held.append(held(
                    node_id, *(("frozen", "is frozen") if node.frozen else
                               ("asked", _held_by(graph, holds, node_id,
                                                  "manual"))),
                    made=stored[node_id].get("timestamp")))
        elif node_id in out:
            continue
        elif node.bypassed:
            if node_id in makers:
                found.held.append(held(node_id, "bypassed", "is bypassed"))
        else:
            params = settings(node)
            _tell(found, graph, node, params, own, starts,
                  when or datetime.now(),
                  lambda text: secrets.hide(text, known))
    return found


def products(graph) -> set[str]:
    """The steps that are there to make a file or to send something, whether
    or not they run."""
    settings = _settings(graph)
    return {node_id for node_id, node in graph.nodes.items()
            for params in [settings(node)]
            if _file_param(node, params) or _sends(node, params)}


def _tell(found: Outline, graph, node, params: Mapping[str, Any], own: str,
          starts: str, when: datetime, hide) -> None:
    """Add what a step that runs does. A name without a folder `starts` from
    there, mostly the flow's `own` folder."""
    name = _file_param(node, params)
    if name:
        path = _path(graph, node, params, name, when)
        found.makes.append(Makes(
            node.id, node.label, hide(_what(graph, node, params)),
            hide(os.path.normpath(os.path.join(starts, path))) if path else "",
            _each_time(node, params, name),
            bool(path) and not os.path.isabs(path) and starts == own))
    sends = _sends(node, params)
    if sends:
        found.sends.append(Sends(node.id, node.label, hide(sends)))
    if is_own_code(node, params):
        found.own_code.append(OwnCode(node.id, node.label))


# ------------------------------------------------------------------ its values

def _a_copy(graph):
    """The same graph with settings of its own, and nobody listening to it."""
    other = copy.copy(graph)
    for name, value in vars(graph).items():
        if isinstance(value, (dict, set, list)):
            setattr(other, name, copy.copy(value))
    other.events = GraphEvents()
    for node_id, node in graph.nodes.items():
        other.nodes[node_id] = copy.copy(node)
        other.nodes[node_id].params = dict(node.params)
    return other


def _settings(graph):
    """What gives a step's settings with each `${name}` filled in, as far as
    they can be known: `[name]` stands for a value that only the run will
    have."""
    values: dict[str, Any] = {}
    for node in graph.nodes.values():
        for name in varlinks.provided_names(node):
            values[name] = f"[{name}]"
        if varlinks.is_vars(node):
            if not _wired(graph, node):
                values.update(varlinks.parse_assignments(
                    node.params.get(varlinks.ASSIGNMENTS_PARAM))[0])
        elif _is_settable(node):
            value = _handed_on(graph, node)
            if value is not None:
                values[varlinks.published_name(node)] = value

    def settings(node) -> Mapping[str, Any]:
        try:
            return varlinks.substitute_params(node, values, graph.env,
                                              graph.row_variables)
        except varlinks.VariableError:      # it will stop at that
            return node.params

    return settings


#: What a control hands on for the value it has
_AS_GIVEN = {"colour": colour_value, "date": as_iso_date,
             "datetime": datetime_value, "time": time_value,
             "list": lambda _value: "", "multi": lambda _value: ""}
#: The settings that make a difference to it
_GOES_BY = ("value", "minimum", "maximum", "decimals", "items", "value_type")


def _handed_on(graph, node) -> Any:
    """The value of a control, or None if it may hand on another one: a Time
    gives 07:30 for 7:30, and a slider no more than where it ends."""
    shape, params = node.spec.control, node.params
    value = params.get("value")
    if value in ("", None) or any(
            varlinks.MARKER in str(params.get(name)) for name in _GOES_BY):
        return None
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if number:
        value = round(float(value), int(params.get("decimals") or 0) or None)
    given = _AS_GIVEN[shape](value) if shape in _AS_GIVEN else value
    if shape in ("slider", "number", "date"):
        if _wired(graph, node) or not (number or shape == "date"):
            return None
        low, high = (params.get(end) or given if shape == "date" else
                     as_number(params.get(end), given)
                     for end in ("minimum", "maximum"))
        if not low <= given <= high:
            return None
    elif shape == "choice":
        given = cast_choice(as_offered(str(value), lines_to_values(
            params.get("items"))), params.get("value_type"))
    return value if str(given) == str(value) else None


def _is_settable(node) -> bool:
    """Whether --var sets this control: `headless.apply_overrides`."""
    return (bool(varlinks.published_name(node)) and len(node.spec.outputs) == 1
            and node.spec.param("value") is not None)


def _wired(graph, node) -> Optional[str]:
    """The step whose values come before those typed into a Variables step."""
    wires = (graph.input_connection(node.id, port.name)
             for port in node.spec.inputs)
    return next((graph.nodes[wire.src_node].label for wire in wires if wire),
                None)


#: 2026-12-26, with or without a time; 2026-12; 26/12/2026 or 26.12.26
_ONE_DAY = re.compile(r"\d{4}-\d{1,2}(-\d{1,2}([T ]\d{1,2}:\d{2}.*)?)?"
                      r"|\d{1,2}([./-])\d{1,2}\3\d{2}(\d{2})?")


def _variables(graph) -> list[Var]:
    found = []
    for node in graph.nodes.values():
        wire = None
        if varlinks.is_vars(node):
            values, _ = varlinks.parse_assignments(
                node.params.get(varlinks.ASSIGNMENTS_PARAM))
            wire = _wired(graph, node)
        elif _is_settable(node):
            values = {varlinks.published_name(node):
                      str(node.params.get("value", ""))}
        else:
            continue
        found += [Var(name, value, wire,
                      _ONE_DAY.fullmatch(value.strip()) is not None, node.id)
                  for name, value in values.items()]
    return found


# ------------------------------------------------------------ what a step does

_WATCH_FOLDER = "flograph.io.watch_folder"      # writes down what it has seen
_MARKDOWN = "flograph.io.save_report_markdown"

_FILES = {
    "flograph.io.write_csv": "a CSV file",
    "flograph.io.write_excel": "an Excel file",
    "flograph.io.write_excel_sheets": "an Excel file",
    "flograph.io.write_icon": "an icon",
    "flograph.io.write_json": "a JSON file",
    "flograph.io.write_parquet": "a Parquet file",
    "flograph.io.write_text": "a text file",
}


def _file_param(node, params: Mapping[str, Any]) -> str:
    """The setting that names the file this step writes, "" if it writes
    none."""
    name = next((p.name for p in node.spec.params if p.type == "file_save"),
                "")
    if not name or node.type_id == _WATCH_FOLDER:
        return ""
    if str(params.get(name) or "").strip():
        return name
    # Without a name one of flograph's own stops, and that has to be seen. But
    # a report can go to the next step instead, and what somebody else's step
    # does without one only they know.
    return ("" if params.get("output_html")
            or not node.type_id.startswith("flograph.")
            or node.type_id.startswith("flograph.scripting.") else name)


def _path(graph, node, params: Mapping[str, Any], name: str,
          when: datetime) -> str:
    text = str(params.get(name) or "").strip()
    if is_reader(node):
        page = page_of(graph, node)
        try:
            return target_path(text, _format(node, params),
                               page.title if page else "", "Overwrite", when)
        except ReportExportError:
            return ""
    if node.type_id == "flograph.io.write_icon":
        if not text and graph.input_connection(node.id, "source") is None:
            text = os.path.splitext(str(params.get("path") or ""))[0]
        if text and not os.path.splitext(text)[1]:
            text += ".ico"
    return os.path.expanduser(text)


def _format(node, params: Mapping[str, Any]) -> str:
    return ("Markdown" if node.type_id == _MARKDOWN else
            str(params.get("format") or "HTML"))


def _what(graph, node, params: Mapping[str, Any]) -> str:
    if is_reader(node):
        page = page_of(graph, node)
        return (f"the report page {page.title}, as {_format(node, params)}"
                if page else "a report, with no page chosen")
    if node.type_id == "flograph.io.write_sqlite":
        return f"the table {params.get('table_name')} in a database file"
    if _in_folders(node, params):
        return "a folder of Parquet files"
    return _FILES.get(node.type_id, "a file")


def _in_folders(node, params: Mapping[str, Any]) -> bool:
    """Whether it writes a folder for each value of a column."""
    return node.type_id == "flograph.io.write_parquet" and any(
        name.strip() for name in
        str(params.get("partition_cols") or "").split(","))


def _each_time(node, params: Mapping[str, Any], name: str) -> str:
    rule = str(params.get("if_exists") or "").lower()
    if is_reader(node) and (rule == "add a number" or re.search(
            r"\{(date|time|datetime)\}", str(params.get(name)), re.I)):
        return "new"
    if rule == "fail":
        return "fails"
    if _in_folders(node, params):
        return "parts"
    return "adds" if adds(node, params) else "over"


_NOTIFIES = {"slack": "sends a message to Slack",
             "discord": "sends a message to Discord",
             "webhook": "sends a message to a web address",
             "ntfy": "sends a notification with ntfy"}
_FILE_OPERATIONS = {"copy": "copies files", "move": "moves files",
                    "rename": "renames files", "zip": "makes a zip file",
                    "delete": "deletes files"}
_DATAIKU = {"run scenario": "runs a scenario in Dataiku",
            "build": "has Dataiku build something",
            "set variables": "changes variables in Dataiku"}


def _sends(node, params: Mapping[str, Any]) -> str:
    """What a step does outside the flow, to go after its name. "" for one
    that does nothing there."""
    def said(name: str) -> str:
        return str(params.get(name) or "").strip()

    kind = node.type_id
    if kind == "flograph.automation.notify":
        if said("channel") != "email":
            return _NOTIFIES.get(said("channel"), "sends a message")
        return "sends an email" + (
            f" to {said('email_to')}" if said("email_to") else "")
    if kind == "flograph.automation.draft_emails":
        return ("" if said("mode") == "Preview only" else
                "opens draft emails on the screen, for somebody to send")
    if kind == "flograph.automation.shell_command":
        return "runs a command"
    if kind == "flograph.automation.file_operations":
        return ("" if params.get("dry_run") is True else
                _FILE_OPERATIONS.get(said("operation"), "changes files"))
    if kind == "flograph.connect.sql_write":
        return f"writes to the table {said('table')} in a database"
    if kind == "flograph.connect.dataiku_upload":
        return "uploads to Dataiku"
    if kind == "flograph.connect.dataiku_action":
        return _DATAIKU.get(said("operation"), "does something in Dataiku")
    if kind == "flograph.connect.http_request":
        method = said("method").upper()
        return "" if method == "GET" else f"sends a {method} request to the web"
    if kind == "flograph.scripting.run_flow":
        child = os.path.basename(said("project").replace("\\", "/"))
        return f"runs the flow {child or 'it is set to'}"
    return ""
