"""Which steps a Refresh asks again although nothing says there is anything new.

A Run looks at the files a flow read, and reads those again that have changed.
A database looks the same from here whether it has new rows or not, and so
does the web. Neither does code of somebody's own say what it read. To know,
such a step has to run (`data_read.asks_again`).

Not one that sends something, though: that would send it once more each time.
What was not asked is named beside the button instead, with when it was.

What a Run Flow step runs is in another file, which only `inside` looks at:
the rest goes by the settings alone, and may be asked on the window's thread.
Nothing here loads that flow or runs any code in it. Qt-free.
"""
from __future__ import annotations

import ast
import functools
import json
import os
import re
import zipfile
import zlib
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional

from flograph import places, sources
from flograph.core import container

RUN_FLOW = "flograph.scripting.run_flow"
SHELL_COMMAND = "flograph.automation.shell_command"
_HTTP_REQUEST = "flograph.connect.http_request"
_WATCH_FOLDER = "flograph.io.watch_folder"
_DUCKDB = "flograph.connect.duckdb_query"

#: They ask somebody else, whatever their settings are.
_ASK = frozenset({"flograph.connect.dataiku_source", _HTTP_REQUEST,
                  "flograph.connect.rest_paginate",
                  "flograph.connect.sql_query", SHELL_COMMAND})

#: They read files, and which it is stands in one of these settings. It can be
#: a web address as well.
_READ_FILES = ("flograph.io.read_", "flograph.io.list_files",
               "flograph.io.upload_managed_file")
_FILE = ("path", "url", "folder")
_WRITE_FILES = ("flograph.io.write_", "flograph.io.save_",
                "flograph.automation.file_operations")

#: What SQL looks like that reads more than the tables it was given.
_SQL_READS = re.compile(
    r"""://|\battach\b|\b(?:read_\w+|\w+_scan|glob)\s*\(
      | \b(?:from|join)\s+(['"])[^'"\n]*[./\\][^'"\n]*\1""",
    re.VERBOSE | re.IGNORECASE)

#: What code may bring in and still read nothing, unless it then uses one of
#: `_READERS`.
_HARMLESS = frozenset(
    "__future__ base64 bisect calendar collections colorsys copy csv "
    "dataclasses datetime decimal difflib enum fractions functools hashlib "
    "html io itertools json math matplotlib numpy operator pandas plotly "
    "random re scipy sklearn statistics string textwrap typing unicodedata"
    .split())
_READERS = re.compile(
    r"read|scan_|load(?!s$)|fetch|open$|urlopen|connect|imread|from_?file"
    r"|genfromtxt|memmap|HDFStore|ExcelFile|FileIO|(?:utc)?now$|today$")
#: These can reach anything there is.
_ANYTHING = frozenset({"open", "eval", "exec", "compile", "getattr", "globals",
                       "locals", "vars", "input", "__import__",
                       "__builtins__"})


@dataclass(frozen=True)
class Inside:
    """What a flow does that a Run Flow step runs, all of it together."""

    #: it reads something that leaves no file to look at
    asks: bool = False
    #: it sends something, runs a command or changes a database
    sends: bool = False
    #: it does that, or it writes files
    writes: bool = False


#: Of a flow nobody has looked into, or that can't be read.
UNKNOWN = Inside(sends=True, writes=True)


# ------------------------------------------------------------- of one step

def leaves_no_file(node, params: Mapping[str, Any],
                   record: Optional[Mapping[str, Any]],
                   child: Optional[Inside]) -> bool:
    """Whether only running this step can tell if it has anything new.
    `params` are its settings with each `${name}` filled in, `record` what it
    read last time, and `child` is for a Run Flow."""
    if sources.runs_every_time(node):
        return True
    if _asks(node.type_id, params, _code_of(node), child):
        return True
    # its address was not to be seen in its settings
    return (record is not None and node.type_id.startswith(_READ_FILES)
            and sources.tracks(node) and not sources.files(record))


def sends(node, params: Mapping[str, Any], child: Optional[Inside]) -> bool:
    """Whether running this step once more sends something once more."""
    return _sends(node.type_id, params, _code_of(node), child)


def writes(node, params: Mapping[str, Any], child: Optional[Inside]) -> bool:
    """Whether it does that, or may write a file."""
    if node.type_id == RUN_FLOW and node.code_override is None:
        return (child or UNKNOWN).writes
    return sources.may_write(node, params) or sends(node, params, child)


def is_to_be_asked(node, params: Mapping[str, Any],
                   record: Optional[Mapping[str, Any]],
                   child: Optional[Inside]) -> bool:
    """One that is set to run on every Run does, whatever it does."""
    return sources.runs_every_time(node) or (
        leaves_no_file(node, params, record, child)
        and not sends(node, params, child))


def _code_of(node) -> Optional[str]:
    return node.source if sources.own_code(node) else None


def _asks(kind: str, params: Mapping[str, Any], code: Optional[str],
          child: Optional[Inside]) -> bool:
    if code is not None:
        return may_read(code)
    if kind == RUN_FLOW:
        return child is not None and child.asks
    if kind == _DUCKDB:
        return _SQL_READS.search("\n".join(
            str(params.get(name) or "") for name in ("query", "files"))
            ) is not None
    return kind in _ASK or (
        kind.startswith(_READ_FILES)
        and any("://" in str(params.get(name) or "") for name in _FILE))


def _sends(kind: str, params: Mapping[str, Any], code: Optional[str],
           child: Optional[Inside]) -> bool:
    from .check_steps import _SENDS
    from .outline import _sends as in_words

    if code is not None:
        # to open an address is how code reads it
        return _SENDS.search(code.replace("urlopen", "")) is not None
    if kind == RUN_FLOW:
        return (child or UNKNOWN).sends
    return bool(in_words(_Step(kind, params), params))


@dataclass(frozen=True)
class _Step:
    """As much of a step as `outline` goes by."""

    type_id: str
    params: Mapping[str, Any]


@functools.lru_cache(maxsize=512)
def may_read(code: str) -> bool:
    """Whether a script could take something from outside the flow, or go by
    the clock. Only if it plainly can't is the answer no."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return True
    return any(map(_may_read, ast.walk(tree)))


def _may_read(part: ast.AST) -> bool:
    if isinstance(part, ast.Import):
        return any(not _is_harmless(name.name) for name in part.names)
    if isinstance(part, ast.ImportFrom):
        return (part.level > 0 or not _is_harmless(part.module or "")
                or any(_READERS.match(name.name) for name in part.names))
    if isinstance(part, ast.Attribute):
        return _READERS.match(part.attr) is not None
    if isinstance(part, ast.Name):
        return part.id in _ANYTHING
    return (isinstance(part, ast.Constant) and isinstance(part.value, str)
            and part.value.strip().lower() in ("now", "today"))


def _is_harmless(module: str) -> bool:
    return (module.split(".")[0] in _HARMLESS
            or f"{module}.".startswith("flograph.core."))


# ------------------------------------------------------ of a flow in a file

def settings_of(graph) -> Callable[[Any], Mapping[str, Any]]:
    """What gives a step's settings with each `${name}` filled in, as far as
    that can be known without a run."""
    from .outline import _settings
    return _settings(graph)


def child_flow(node, params: Mapping[str, Any]) -> str:
    """The file of the flow this step runs, as it is set. "" for any other
    step."""
    return (str(params.get("project") or "").strip()
            if node.type_id == RUN_FLOW and node.code_override is None else "")


def child_flows(graph, node_ids: Iterable[str], flags) -> list[str]:
    """The flows to `look_into` before it can be said of these steps whether
    they are to be asked."""
    ids = [nid for nid in node_ids if graph.nodes[nid].type_id == RUN_FLOW
           and not is_held(graph.nodes[nid], flags)]
    settings = settings_of(graph) if ids else None
    paths = (child_flow(graph.nodes[nid], settings(graph.nodes[nid]))
             for nid in ids)
    return list(dict.fromkeys(path for path in paths if path))


def is_held(node, flags) -> bool:
    """Whether a Run of everything passes this step over."""
    return (node.frozen or node.bypassed or node.spec.broken
            or not flags.active(node.id) or flags.manual(node.id))


def look_into(paths: Iterable[str],
              place: Optional[places.Place] = None) -> dict[str, Inside]:
    """`{path: what the flow there does}`, for one flow that stands at
    `place`. Looks at the disk, so never on the window's thread."""
    return {path: inside(places.here(path, place).path) for path in paths}


def inside(path: str) -> Inside:
    """What the flow in this file does when it is run, and every flow that it
    runs itself. Looks at the disk as well."""
    seen, ahead, found = set(), [path], []
    while ahead:
        path = os.path.normcase(os.path.abspath(
            os.path.expanduser(ahead.pop())))
        if path in seen:
            continue
        seen.add(path)
        flow = _read(path)
        if flow is None:
            found.append(UNKNOWN)
            continue
        steps, stands = flow
        for step in filter(_runs, steps):
            found.append(_of_step(step))
            if child := child_flow_in(step):
                ahead.append(places.here(child, places.place_of_a_child(
                    path, *stands, child)).path)
    return Inside(any(each.asks for each in found),
                  any(each.sends for each in found),
                  any(each.writes for each in found))


def _read(path: str) -> "Optional[tuple[list[dict], tuple]]":
    """The steps in a flow's file, and what it says of where it stands: see
    `places.place_of_a_child`. None if it can't be read."""
    try:
        text, _results = container.flow_and_results(
            container.ProjectFile(path, whole=False))
        flow = json.loads(text or b"")["graph"]
        return ([step for step in flow["nodes"]
                 if isinstance(step.get("type"), str)
                 and isinstance(step.get("params", {}), dict)],
                ([folder for folder in flow.get("folders") or ()
                  if isinstance(folder, str)],
                 str(flow.get("starts_from") or "")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError,
            RecursionError, zipfile.BadZipFile, zlib.error):
        return None


def _runs(step: Mapping[str, Any]) -> bool:
    return step.get("active", True) and not (
        step.get("frozen") or step.get("bypassed") or step.get("manual"))


def child_flow_in(step: Mapping[str, Any]) -> str:
    """`child_flow`, for a step as it stands in a file."""
    return (str((step.get("params") or {}).get("project") or "").strip()
            if step["type"] == RUN_FLOW and not isinstance(
                step.get("code"), str) else "")


def _of_step(step: Mapping[str, Any]) -> Inside:
    """Of this step alone. What the flow does that it may run is told by that
    one."""
    kind, params, code = step["type"], step.get("params") or {}, step.get("code")
    if not isinstance(code, str):
        code = None
        if not kind.startswith("flograph."):
            # one of a pack, or of the library here: nothing says what it does
            return Inside(asks=True, sends=True, writes=True)
    out = _sends(kind, params, code, Inside())
    return Inside(
        kind == _WATCH_FOLDER or params.get("always_run") is True
        or _asks(kind, params, code, None),
        out, out or (sources._writes(code) if code is not None
                     else kind.startswith(_WRITE_FILES)))
