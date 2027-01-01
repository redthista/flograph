"""Introspection of cached upstream data.

flograph's take on table-spec propagation: nodes are arbitrary Python,
so output schemas can't be declared statically — but after a run the real
outputs sit in the cache. The properties panel uses this to offer column
pickers populated from whatever DataFrames actually feed a node.
"""
from __future__ import annotations

import sys
from pathlib import PurePath
from typing import TYPE_CHECKING

from flograph.core import Graph, dates

from .cache import OutputCache

if TYPE_CHECKING:  # the slicer's option model — imported lazily at runtime
    from flograph.core.docpages import WikiFolder
    from flograph.core.slicer import SlicerOptions


def cached_input(graph: Graph, cache: OutputCache, node_id: str,
                 port: str):
    """Whatever is sitting in the cache on the far end of `node_id`'s `port`
    input, or None when it's unconnected or hasn't run."""
    conn = graph.input_connection(node_id, port)
    entry = cache.get(conn.src_node) if conn else None
    return entry.outputs.get(conn.src_port) if entry else None


def slicer_options(graph: Graph, cache: OutputCache,
                   node_id: str) -> "SlicerOptions | None":
    """The values a Slicer's card should list.

    Connected, that's the distinct combinations (sorted, as strings) of the
    column or columns it filters on, read from the cached *upstream*
    DataFrame — the slicer's own output is already filtered, so it can't be
    the source. Named several columns, each combination is a **path** down
    them and the card draws a tree; the row count under every path comes
    back with it, since the group-by that finds the paths has already
    counted them. Unconnected, the paths come from the "values" param and
    need no run at all: a standalone slicer is a value picker, so making it
    demand a run before showing anything would be asking for data it doesn't
    have.

    None means "nothing usable yet", so hosts can show a run-me placeholder.
    """
    from flograph.core.conditions import listing, shown_text
    from flograph.core.slicer import (BLANK, SlicerOptions, as_leaves,
                                      blank_mask, parse_path, slicer_columns,
                                      trim_path)

    node = graph.nodes.get(node_id)
    if node is None:
        return None
    setting = node.params.get("column", "")
    columns = slicer_columns(setting)
    if graph.input_connection(node_id, "table") is None:
        from flograph.core.controls import lines_to_values
        depth = max(1, len(columns))
        paths = []
        for value in lines_to_values(node.params.get("values", "")):
            # a one-level picker takes the line whole, ">" and all: only a
            # hierarchy has anywhere to put the pieces, and splitting
            # regardless would mangle a value that simply contains one
            path = parse_path(value)[:depth] if depth > 1 else (value,)
            if path:
                paths.append(path)
        return SlicerOptions(columns or ["value"], paths)
    # asked of sys.modules rather than imported: this runs on every card
    # refresh, and a graph with no data in it should not pay for pandas
    pd = sys.modules.get("pandas")
    if pd is None:
        return None
    source = cached_input(graph, cache, node_id, "table")
    if not isinstance(source, pd.DataFrame):
        return None
    try:
        columns = slicer_columns(setting, source)
    except ValueError:      # not there, or there twice: the run says which
        return None
    if not columns:
        return None
    levels = [source[c] for c in columns]
    # 2026 rather than 2026.0, which is what a blank in the column made of it
    texts = [shown_text(level).mask(blank_mask(level), BLANK).rename(i)
             for i, level in enumerate(levels)]
    sizes = pd.concat(texts, axis=1).groupby(
        list(range(len(texts))), sort=True).size()
    # a path ends where its data does, so trailing blanks come off — which
    # can land two groups on the same path, and they are one row of the tree
    totals: dict = {}
    for key, size in sizes.items():
        raw = tuple(key) if isinstance(key, tuple) else (str(key),)
        # blank all the way down still has rows behind it, and on a
        # one-column slicer "no region" is a perfectly good thing to pick,
        # so the top level is kept even when there is nothing in it
        path = trim_path(raw) or (BLANK,)
        totals[path] = totals.get(path, 0) + int(size)
    paths, counts = as_leaves(totals, len(columns)), {}
    for path, size in zip(paths, totals.values()):
        # every ancestor of a leaf gets that leaf's rows, so a collapsed
        # parent still reports what picking it would keep
        for depth in range(1, len(path) + 1):
            prefix = path[:depth]
            counts[prefix] = counts.get(prefix, 0) + size
    return SlicerOptions(columns, paths, counts, map(listing, levels))


def control_upstream(graph: Graph, cache: OutputCache,
                     node_id: str) -> dict:
    """Everything a control node's own input ports currently supply, keyed by
    port name, ready for ControlWidget.set_upstream().

    Only connected ports with something cached appear, so an unwired setting
    simply falls through to the node's typed-in param. Each port name says
    how to read what arrived: `minimum`/`maximum` reduce a column to one end
    of its range, `options` becomes a list, anything else is passed as-is.

    Resolved here rather than in the widget so the canvas card and the
    dashboard tile of the same node can't disagree about what upstream said.
    """
    from flograph.core.controls import (as_iso_date, reduce_bound,
                                        values_from_source)

    node = graph.nodes.get(node_id)
    if node is None:
        return {}
    # the calendar shapes read their bounds as ISO dates
    is_date = node.spec.control in ("date", "date_range")
    resolved: dict = {}
    for port in node.spec.inputs:
        source = cached_input(graph, cache, node_id, port.name)
        if source is None:
            continue
        if port.name == "options":
            resolved[port.name] = values_from_source(
                source, node.params.get("column", ""))
        elif port.name in ("minimum", "maximum"):
            with dates.using(graph.date_order):     # as the step reads it
                bound = reduce_bound(source, high=port.name == "maximum")
            if bound is None:
                continue
            resolved[port.name] = as_iso_date(bound) if is_date else bound
        else:
            resolved[port.name] = source
    # `v != ""` only for text: on a DataFrame (an Input Panel's data) it is
    # an elementwise comparison, whose truth is an error
    return {k: v for k, v in resolved.items()
            if v is not None and not (isinstance(v, str) and v == "")}


def wiki_folder(graph: "Graph | None", cache: "OutputCache | None",
                node) -> "WikiFolder":
    """The folder a Markdown Wiki step shows: what is wired in, or else its
    own setting with every `${name}` filled in.

    One answer for the card and the tile, and one that owns up: until the
    folder is known it says what it waits for. The handbook in its place
    would pass for the notes, and "not on this PC" would be untrue."""
    from flograph.core.docpages import WikiFolder
    from flograph.core.varlinks import (PATTERN, VariableError,
                                        fill_path, provided_values,
                                        providers, var_problem)

    def waits_for(what: str, source) -> "WikiFolder":
        return WikiFolder(why=f"{what} the step **{source.label}**, " + (
            "whose result is not kept. Turn **Drop Output** off for it."
            if source.released else
            "which has to run first. Press **Run**."))

    def outputs(source) -> dict:
        entry = cache.get(source.id) if cache is not None else None
        return entry.outputs if entry is not None else {}

    conn = (graph.input_connection(node.id, "folder")
            if graph is not None else None)
    if conn is not None:
        source = graph.nodes[conn.src_node]
        given = outputs(source)
        if conn.src_port not in given:
            return waits_for("The folder comes from", source)
        wired = given[conn.src_port]
        if isinstance(wired, (str, PurePath)) and str(wired).strip():
            return WikiFolder(str(wired), giver=source.label)
    folder = str(node.params.get("folder", "") or "")
    if graph is None or not PATTERN.search(folder):
        return WikiFolder(folder)
    # Not graph.var_sources: that is brought up to date after the card has
    # heard that its setting changed.
    values: dict = {}
    by_name = providers(graph)
    for from_env, name in PATTERN.findall(folder):
        givers = by_name.get(name, ())
        if from_env or len(givers) != 1:
            continue
        source = graph.nodes[givers[0]]
        values.update(provided_values(source, outputs(source)))
        if name not in values:
            return waits_for("The folder is written with a value from",
                             source)
    try:
        return WikiFolder(fill_path(folder, values, graph.env,
                                    graph.row_variables))
    except VariableError as exc:
        problem = var_problem(graph, node.id) or str(exc)
    return WikiFolder(why=f"**Notes folder** is `{folder}`: "
                          f"{problem.removeprefix('not configured: ')}.")


def form_upstream(graph: Graph, cache: OutputCache, node_id: str) -> dict:
    """The optional field-schema input supplied to a User Form node."""
    if graph.input_connection(node_id, "fields") is None:
        return {}
    value = cached_input(graph, cache, node_id, "fields")
    return {"fields": value} if value is not None else {}


def choice_options(graph: Graph, cache: OutputCache,
                   node_id: str) -> "list[str] | None":
    """The options a Choice control should offer: derived from whatever is
    cached on its "options" input, or None when that input is unconnected —
    at which point the control falls back to its own typed-in list.

    Both the hosts and the node's own run() go through
    core.controls.values_from_source, so what the dropdown shows and what
    the node validates against can't drift apart."""
    from flograph.core.controls import values_from_source

    node = graph.nodes.get(node_id)
    if node is None or graph.input_connection(node_id, "options") is None:
        return None
    source = cached_input(graph, cache, node_id, "options")
    return values_from_source(source, node.params.get("column", "")) \
        if source is not None else None


def linked_table_source(graph: Graph, cache: OutputCache, node_id: str):
    """The cached upstream DataFrame feeding a Table node's "table" input,
    or None when it's unconnected, hasn't run, or isn't a frame.

    A node above with nothing to give any more leaves what the Table was
    given last, out of the Table's own result: that one failed after a Reset,
    or it reads a password, which keeps its rows out of the project file."""
    conn = graph.input_connection(node_id, "table")
    if conn is None:
        return None
    entry = cache.get(conn.src_node)
    value = entry.outputs.get(conn.src_port) if entry else None
    if value is None:
        entry = cache.get(node_id)
        value = entry.outputs.get("table") if entry else None
        given = getattr(value, "attrs", {}).get("from_input")
        if isinstance(given, list):
            value = value.loc[:, value.columns.isin(given)]
        else:       # how many, in front: a result from before 0.1.32
            value = value.iloc[:, :given] if given else None
    return value if hasattr(value, "itertuples") else None


def table_helpers(graph: Graph, cache: "OutputCache | None",
                  node_id: str) -> "tuple[dict, list]":
    """The helper tables wired into a Table node, for its dropdown lists
    (core/sheet/choice_sources.py): ``({port: frame}, [{"input", "label",
    "columns"}])``.

    The frames are only those already in memory — never read back from
    disk, since this runs every time a grid is drawn. A spilled helper is
    still listed (with the columns its cache entry recorded), and a list
    reading from it keeps the values it last read."""
    from flograph.core.sheet.choice_sources import helper_ports
    node = graph.nodes.get(node_id)
    if node is None:
        return {}, []
    frames: dict = {}
    helpers: list = []
    for port in helper_ports(p.name for p in node.spec.inputs):
        conn = graph.input_connection(node_id, port)
        if conn is None:
            continue
        src = graph.nodes.get(conn.src_node)
        entry = cache.get(conn.src_node) if cache is not None else None
        value = entry.outputs.get(conn.src_port) if entry else None
        if hasattr(value, "columns") and hasattr(value, "itertuples"):
            frames[port] = value
            columns = [str(c) for c in value.columns]
        else:
            recorded = entry.columns(conn.src_port) if entry else None
            columns = [str(c) for c in recorded or ()]
        helpers.append({"input": port,
                        "label": src.label if src is not None else port,
                        "columns": columns})
    return frames, helpers


def merged_linked_sheet(graph: Graph, cache: OutputCache,
                        node_id: str) -> "dict | None":
    """A linked Table node's sheet as it should be *shown* after a run —
    input-owned columns refreshed from upstream, the user's own columns
    (formula sources intact) carried over — as a sheet dict.

    None when there's no usable input, which means the node's stored sheet
    already stands on its own — and None as well when the input is past
    what a grid can hold (MAX_LINKED_ROWS), which the node's own run
    refuses with a message. Turning millions of rows into cells here would
    take the app down on the UI thread, showing nobody anything.

    Every host that displays a Table node's grid goes through here, so the
    canvas card and a dashboard tile of the same node never disagree about
    what a run produced."""
    from flograph.core.sheet import sheet_to_dict
    sheet = _merged_sheet(graph, cache, node_id)
    if sheet is None:
        return None
    # why the step stops, for the cells that show #REF! for it
    return sheet_to_dict(sheet) | (
        {"stops": sheet.stops} if sheet.stops else {})


def values_kept_out_of_sight(graph: Graph, cache: OutputCache,
                             node_id: str) -> int:
    """How many values typed in a Table are for rows that its input doesn't
    have now."""
    sheet = _merged_sheet(graph, cache, node_id)
    return sum(sheet.moved.absent.values()) if sheet and sheet.moved else 0


def _merged_sheet(graph: Graph, cache: OutputCache, node_id: str):
    from flograph.core import dates
    from flograph.core.sheet import (merge_linked_sheet, parse_sheet,
                                     sheet_from_dataframe)
    from flograph.core.sheet.engine import MAX_LINKED_ROWS
    frame = linked_table_source(graph, cache, node_id)
    node = graph.nodes.get(node_id)
    if frame is None or node is None or len(frame) > MAX_LINKED_ROWS:
        return None
    with dates.using(graph.date_order):
        return merge_linked_sheet(sheet_from_dataframe(frame),
                                  parse_sheet(node.params.get("data")),
                                  node.params.get("known_by"))


def orphaned_table_sheets(graph: Graph, cache: OutputCache, *,
                          conn_ids=(), node_ids=()) -> "list[tuple[str, str]]":
    """(table_node_id, sheet JSON) for every linked Table node that is about
    to lose its input because these wires — and the wires attached to these
    doomed nodes — are being removed.

    Call it *before* the removal, while the connections are still there to
    follow, and store each result in the node's "data" param in the same
    undo step. That is the whole of "the contents stay on the table when I
    disconnect the input": a linked Table's grid is a merge of upstream data
    with the user's own columns, and only the user's half is persisted, so
    without this the upstream half evaporates the moment the wire goes.

    Nodes being removed are skipped (their sheet is going with them), as are
    tables that never got anything from their input — an unrun link has nothing
    to preserve, and writing the empty merge over the stored sheet would
    *destroy* the user's columns rather than protect them.
    """
    import json

    from flograph.core.sheet import parse_sheet, sheet_to_json
    doomed, cut = set(node_ids), set(conn_ids)
    from flograph.core.sheet.choice_sources import helper_ports, resolve
    from flograph.core.sheet.engine import cut_off
    losing: dict[str, bool] = {}     # table id -> losing its linked input
    for conn in graph.connections.values():
        if conn.dst_node in doomed:
            continue
        if conn.id not in cut and conn.src_node not in doomed:
            continue
        node = graph.nodes.get(conn.dst_node)
        if node is None or node.spec.card != "grid":
            continue
        if conn.dst_port == "table":
            losing[conn.dst_node] = True
        elif helper_ports([conn.dst_port]):
            # a helper table going (flograph issue #108): the dropdown
            # lists read from it keep the values they last showed
            losing.setdefault(conn.dst_node, False)

    snapshots = []
    for table_id, link in losing.items():
        stored = graph.nodes[table_id].params.get("data")
        merged = merged_linked_sheet(graph, cache, table_id)
        if merged is None and link:
            continue
        frames, _helpers = table_helpers(graph, cache, table_id)
        sheet = parse_sheet(merged if merged is not None else stored)
        if merged is not None and link:
            cut_off(sheet, parse_sheet(stored))
        for each in filter(None, (sheet, sheet.before)) if frames else ():
            resolve(each, frames)
        new = sheet_to_json(sheet)
        # a no-op write would still land as an undo step, leaving the user
        # pressing Ctrl+Z twice to get one wire back
        if sheet_to_json(parse_sheet(stored)) != new:
            snapshots.append((table_id, new))
    return snapshots


def upstream_columns(graph: Graph, cache: OutputCache, node_id: str) -> list[str]:
    """Column names of every cached DataFrame feeding node_id's inputs,
    in port order, deduplicated. Empty when nothing upstream has run yet.

    Answers from what the entry *records* rather than from the frame, so a
    project opened lazily can list its columns without any of it being read
    back. Before that was recorded this walked `entry.outputs`, which a
    spilled entry leaves empty — so every column picker in a just-opened
    project came up blank until the flow had been re-run, and whether one
    worked came down to whether some card happened to have pulled that
    node's value in for its own sake."""
    if node_id not in graph.nodes:
        return []
    node = graph.nodes[node_id]
    seen: dict[str, None] = {}
    by_port = {p.name: p for p in node.spec.inputs}
    for conn in graph.connections.values():
        if conn.dst_node != node_id or conn.dst_port not in by_port:
            continue
        entry = cache.get(conn.src_node)
        if entry is None:
            continue
        columns = entry.columns(conn.src_port)
        if columns is None:
            # A side-car written before columns were recorded. The names are
            # only in the value, so read it back — a one-off per old project,
            # and the alternative is an empty picker with nothing to say why.
            cache.outputs_for(conn.src_node)
            entry = cache.get(conn.src_node)
            columns = (entry.columns(conn.src_port) or ()) if entry else ()
        for col in columns:
            seen.setdefault(col)
    return list(seen)
