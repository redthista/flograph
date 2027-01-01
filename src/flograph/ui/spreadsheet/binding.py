"""How a Table node's grid commits what is typed into it — live, or held
until Submit.

Live (the default, and how every Table before this worked): each edit is
written to the node's ``data`` param, one undo step apiece, and so marks the
node and everything after it out of date the moment it lands.

Held (``apply = "submit"``): edits collect in the hidden ``draft`` param
instead. ``draft`` is cosmetic, so writing it marks nothing out of date and
starts no run — the flow keeps using the table as last submitted, however
many cells are typed. Submit moves the draft into ``data`` as one undo step
and asks for a run; Discard throws it away. Keeping the draft in a param
rather than in a widget is what makes the rest come free: every edit is
still undoable from the app's own stack, a save keeps work not yet
submitted, and the canvas card and a dashboard tile of the same node always
show the same draft, because both draw from the node.

Everything here is a plain function of (graph, undo stack, node id), so the
card, the tile and the pop-out editor share one set of rules.
"""
from __future__ import annotations

import json
from typing import Optional

LIVE = "live"
SUBMIT = "submit"


def apply_mode(node) -> str:
    return SUBMIT if (node is not None
                      and node.params.get("apply") == SUBMIT) else LIVE


def draft_of(node) -> str:
    return str(node.params.get("draft") or "") if node is not None else ""


def has_draft(node) -> bool:
    return bool(draft_of(node))


def shown_sheet(graph, cache, node_id: str):
    """What a grid of this node should show: the draft when there is one,
    else a linked table's merge with its input, else the stored cells."""
    node = graph.nodes.get(node_id)
    if node is None:
        return None
    sheet = draft_of(node)
    if not sheet and cache is not None:
        from flograph.engine.introspect import merged_linked_sheet
        sheet = merged_linked_sheet(graph, cache, node_id)
    if not sheet:
        sheet = node.params.get("data")
    return _with_helpers(graph, cache, node_id, sheet)


def _with_helpers(graph, cache, node_id: str, sheet):
    """`sheet` with its dropdown lists read from the helper tables wired
    into the node, and those helpers listed for the Dropdown List dialog.
    Untouched (as given) when the node has no helper wired and no list
    reads from one — the common case costs nothing."""
    from flograph.core.sheet import parse_sheet
    from flograph.core.sheet.choice_sources import resolve
    from flograph.engine.introspect import table_helpers
    frames, helpers = table_helpers(graph, cache, node_id)
    if not helpers:
        return sheet
    return resolve(parse_sheet(sheet).copy(), frames, helpers)


def pending_changes(node) -> Optional[int]:
    """How many cells the draft changes, for the "3 changes not submitted"
    line; 0 when the draft changes the shape (rows, columns, a type) rather
    than cells alone, and None when there is no draft."""
    draft = draft_of(node)
    if not draft:
        return None
    from flograph.core.sheet import parse_sheet
    from flograph.core.sheet.rest import without_edits
    old, new = parse_sheet(node.params.get("data")), parse_sheet(draft)
    if new.wired and not new.unplugged:     # as the grid showed it
        old = without_edits(new, old, node.params.get("known_by"))
    if (new.n_rows != old.n_rows or new.n_cols != old.n_cols
            or [(c.name, c.type) for c in new.columns]
            != [(c.name, c.type) for c in old.columns]):
        return 0
    return len(new.again) + sum(1 for a, b in zip(new.rows, old.rows)
                                for x, y in zip(a, b) if x != y)


def describe_pending(node) -> str:
    count = pending_changes(node)
    if count is None:
        return ""
    if count == 0:
        return "Table changed — not submitted"
    return f"{count} change{'s' if count != 1 else ''} not submitted"


def _same_sheet(a, b) -> bool:
    """Do two sheet JSONs (or dicts) hold the same table? Compared parsed:
    the same table can be spelled with its keys in another order."""
    if not a or not b:
        return not a and not b
    from flograph.core.sheet import parse_sheet, sheet_to_dict
    a, b = (sheet_to_dict(parse_sheet(sheet)) | dict.fromkeys(
        ("wired", "before", "unplugged", "known", "away"))
        for sheet in (a, b))
    return a == b


def _is_blank(sheet) -> bool:
    from flograph.core.sheet import parse_sheet
    return not any(cell.strip() for row in parse_sheet(sheet).rows
                   for cell in row)


def _set(graph, node_id: str, name: str, value):
    from ..commands import SetParamCommand
    return SetParamCommand(graph, node_id, name, value, merge=False)


def _for_the_flow(graph, node_id: str, data: dict) -> dict:
    """What an edit in a grid puts into the flow. With an input, its columns
    keep the input's own text where it was typed over, as the next run would
    have it, and what the user has beside rows that the input doesn't have
    now, as behind a slicer, stays in the table (core/sheet/rest.py)."""
    params = graph.nodes[node_id].params
    stored = params.get("data")
    typed = data.get("over") or data.get("again")
    linked = graph.input_connection(node_id, "table") is not None
    if not linked or not data.get("wired") or data.get("before") or (
            not data.get("over") and _same_rows(data, stored)):
        drop = {"again"} if linked else {"again", "over"}
        return {key: data[key] for key in data if key not in drop} \
            if typed else data
    from flograph.core import dates
    from flograph.core.sheet import parse_sheet, sheet_to_dict
    from flograph.core.sheet.rest import with_the_rest
    sheet = parse_sheet(data)
    sheet.give_back()
    with dates.using(graph.date_order):
        whole = with_the_rest(sheet, parse_sheet(stored),
                              params.get("known_by"))
    whole.again = set()
    return data if whole is sheet and not typed else sheet_to_dict(whole)


def _typed_again(graph, node_id: str, data: dict) -> Optional[dict]:
    """An edit in which some cells got the value they had. That says that
    their row is the right one, where the step isn't sure of it. Elsewhere it
    says nothing, and None is for an edit that has nothing else."""
    node = graph.nodes[node_id]
    stored, by = node.params.get("data"), node.params.get("known_by")
    rest = {key: data[key] for key in data if key != "again"}
    from flograph.core import dates
    from flograph.core.sheet import parse_sheet, sheet_to_dict
    from flograph.core.sheet.rest import settles, without_edits
    shown = parse_sheet(draft_of(node) or stored)
    if graph.input_connection(node_id, "table") is not None:
        with dates.using(graph.date_order):
            if not _same_rows(rest, stored) and settles(
                    parse_sheet(data), parse_sheet(stored), by):
                return data
            shown = without_edits(parse_sheet(rest), shown, by)
    return None if _same_sheet(rest, sheet_to_dict(shown)) else rest


def _with_a_key(graph, node_id: str, data: dict) -> dict:
    """An edit with the columns that name the input's rows. flograph chooses
    them when the first thing is typed beside one, and goes by them from then
    on (core/sheet/naming.py). To make a column wider settles nothing."""
    params, known = graph.nodes[node_id].params, data.get("known")
    if params.get("known_by") or data.get("before") or not data.get("wired") \
            or known and known in map(key_in, (
                params.get("data"), params.get("draft"))) \
            or not any(_beside(data)):
        return data
    from flograph.core import dates
    from flograph.core.sheet import parse_sheet, sheet_to_dict
    from flograph.core.sheet.rest import chosen, without_edits
    stored, sheet = parse_sheet(params.get("data")), parse_sheet(data)
    with dates.using(graph.date_order):
        shown = without_edits(sheet, stored)
        if not sheet.again and _beside(data) == _beside(sheet_to_dict(shown)):
            known = stored.known
        else:           # the full editor may not know yet what was chosen
            known = known or shown.known or chosen(sheet, stored)
    data = {key: data[key] for key in data if key != "known"}
    return data | {"known": known} if known else data


def key_in(text: str) -> list:
    """The columns that flograph chose for a stored sheet to go by, without
    reading the sheet, which may have rows by the thousand."""
    at = (text or "").rfind('"known": ')
    try:
        return json.JSONDecoder().raw_decode(text, at + 9)[0] if at > 0 else []
    except ValueError:
        return []


def _beside(data: dict) -> list:
    """All of the user's that belongs to a row."""
    wired = set(data.get("wired") or ())
    own = [[row[c].strip() for row in data["rows"]]
           for c, col in enumerate(data["columns"])
           if col["name"] not in wired]
    return [[*filter(any, own)], *(data.get(name) or [] for name in (
        "notes", "styles", "hidden_rows", "row_heights", "groups", "names"))]


def _same_rows(data: dict, stored: str) -> bool:
    """Are the input's rows the ones the table was stored with? Asked with
    each cell that is typed, so without reading the sheets in full."""
    def given(sheet: dict) -> list:
        names = [col["name"] for col in sheet["columns"]]
        at = [names.index(name) for name in sheet["wired"]]
        return [sheet["wired"], *([row[i] for i in at]
                                  for row in sheet["rows"])]
    try:
        stored = json.loads(stored or "{}")
        return not stored.get("before") and given(data) == given(stored)
    except (ValueError, KeyError, TypeError, IndexError):
        return False


def commit_edit(graph, stack, node_id: str, data: dict) -> bool:
    """Commit one edit from a grid. True when it reached the flow's data
    (live mode) — the caller's cue to re-run if it re-runs on edits; False
    when it was held in the draft, or changed nothing."""
    node = graph.nodes.get(node_id)
    if node is None:
        return False
    plugged = graph.input_connection(node_id, "table") is not None
    if data.get("again"):
        data = _typed_again(graph, node_id, data)
        if data is None:
            return False
    if plugged:
        data = _with_a_key(graph, node_id, data)
    whole = _for_the_flow(graph, node_id, data)
    data = data if plugged else whole
    new_json = json.dumps(data)
    whole_json = "" if whole is data else json.dumps(whole)
    spec = node.spec.param("data")
    look_only = (spec is not None and spec.presentation
                 and spec.only_presentation_changed(
                     node.params.get("data"), whole_json or new_json))
    if data.get("before"):
        # what was tried in front before the wire was cut no longer matters
        if look_only:
            from flograph.core.sheet import parse_sheet, sheet_to_dict
            from flograph.core.sheet.engine import look_on
            sheet = parse_sheet(data)
            look_on(sheet, node.params.get("known_by"))
            data = sheet_to_dict(sheet)
        else:
            data = {key: data[key] for key in data if key != "before"}
        new_json = json.dumps(data)
    if not look_only:
        # Typed in without an input: all of it is the user's, and the next
        # input takes nothing out. The same goes for the first thing typed in
        # a table whose input hasn't run yet.
        if data.get("wired") and not plugged:
            new_json = json.dumps(data | {"unplugged": True})
        elif data.get("wired") is None and (
                not plugged or _is_blank(node.params.get("data"))):
            new_json = json.dumps(data | {"wired": []})
    if apply_mode(node) == SUBMIT:
        if new_json == draft_of(node):
            return False
        if look_only and not has_draft(node):
            # a frozen pane, a note, a hidden column: nothing to submit,
            # since nothing the flow sees changed — in it goes, no run
            stack.push(_set(graph, node_id, "data", whole_json or new_json))
            return False
        if _same_sheet(whole, node.params.get("data")):
            # typed back to what was submitted: nothing is pending any more
            if has_draft(node):
                stack.push(_set(graph, node_id, "draft", ""))
            return False
        stack.push(_set(graph, node_id, "draft", new_json))
        return False
    new_json = whole_json or new_json
    if new_json == node.params.get("data"):
        return False
    stack.push(_set(graph, node_id, "data", new_json))
    return not look_only      # only how it looks: nothing to re-run


def submit(graph, stack, node_id: str) -> bool:
    """Move the draft into the flow's data, as one undo step. True when
    there was something to submit."""
    node = graph.nodes.get(node_id)
    draft = draft_of(node)
    if not draft:
        return False
    # beginMacro, not a parent QUndoCommand holding children: a Python
    # child command built with a parent has no Python owner, its wrapper is
    # collected, and Qt then calls redo() on a dead object (a segfault)
    held = json.loads(draft)
    whole = _for_the_flow(graph, node_id, held)
    draft = draft if whole is held else json.dumps(whole)
    stack.beginMacro(f"submit {node.label} edits")
    try:
        if draft != node.params.get("data"):
            stack.push(_set(graph, node_id, "data", draft))
        stack.push(_set(graph, node_id, "draft", ""))
    finally:
        stack.endMacro()
    return True


def discard(graph, stack, node_id: str) -> bool:
    node = graph.nodes.get(node_id)
    if not has_draft(node):
        return False
    discard_cmd = _set(graph, node_id, "draft", "")
    discard_cmd.setText(f"discard {node.label} edits")
    stack.push(discard_cmd)
    return True


def set_mode(graph, stack, node_id: str, mode: str) -> bool:
    """Switch between live and held. Going live with a draft pending submits
    it — "apply each edit as it is made" has nothing to wait for. True when
    that put new data into the flow."""
    node = graph.nodes.get(node_id)
    if node is None or mode not in (LIVE, SUBMIT) or apply_mode(node) == mode:
        return False
    draft = draft_of(node)
    changed = False
    stack.beginMacro("apply table edits live" if mode == LIVE
                     else "hold table edits until Submit")
    try:
        if mode == LIVE and draft:
            changed = submit(graph, stack, node_id)
        stack.push(_set(graph, node_id, "apply", mode))
    finally:
        stack.endMacro()
    return changed


class SheetHost:
    """What a ribbon asks of whoever owns the grid. The card and the tile
    each hand it one of these; the defaults describe a grid with no node
    behind it (a test, a bare editor), where everything applies at once."""

    def can_hold(self) -> bool:
        """Can edits be held until Submit here? Only with a node behind."""
        return False

    def mode(self) -> str:
        return LIVE

    def pending_text(self) -> str:
        return ""

    def submit(self) -> None:
        pass

    def discard(self) -> None:
        pass

    def set_mode(self, mode: str) -> None:
        pass

    def source_node(self):
        """The Table step behind the grid, or None."""
        return None

    def known_by(self) -> str:
        """The columns set under "Rows are known by"."""
        node = self.source_node()
        return node.params.get("known_by") or "" if node is not None else ""

    def linked(self) -> bool:
        return False

    def input_columns(self) -> Optional[list[str]]:
        """The columns that come in from the step before, which every run
        puts back in front, in order. None while they aren't known."""
        return []

    def input_rows(self) -> Optional[int]:
        """How many rows, from the top, come in from the step before: every
        run puts them back, in its order. None while that isn't known."""
        return 0

    def drops_output(self) -> bool:
        """Whether the node's result goes once a run is over, and with it
        what its input looked like."""
        return False

    def note_input(self) -> None:
        """Keep on record which columns are the input's (Sheet.wired), as
        the user has been told to change them in the step before."""

    def undo_stack(self):
        """The stack Undo/Redo on the ribbon drive, or None to leave the
        buttons off (the app's own Ctrl+Z still works)."""
        return None

    def can_open_editor(self) -> bool:
        return False

    # Helper tables (flograph issue #108). Asked fresh each time rather than
    # read off the grid's sheet, because the full editor works on a copy of
    # the sheet taken when it opened — a helper run meanwhile is news to it.

    def helper_state(self) -> tuple:
        """``({port: frame}, [{"input", "label", "columns"}])`` for the
        helper tables wired into the node now: the frames in memory, and
        every wired helper whether or not it has run."""
        return {}, []

    def can_run_helpers(self) -> bool:
        """Can this grid run its helper tables on request?"""
        return False

    def run_helpers(self) -> bool:
        """Run the nodes that feed the helper ports — those alone, never the
        table itself. True when a run was asked for."""
        return False

    def helpers_busy(self) -> bool:
        """Is a helper's node still queued or running?"""
        return False

    def rules(self) -> str:
        """The conditional-formatting rules text, or "" (none)."""
        return ""

    def can_format(self) -> bool:
        return False

    def set_rules(self, text: str) -> None:
        pass

    def open_editor(self) -> None:
        pass

    def offers_charts(self) -> bool:
        """Does this grid have an Insert ▸ Chart at all? Asked when the
        ribbon is built, which for a canvas card is before it is on a
        canvas — so it can't wait for the library to be reachable."""
        return False

    def can_chart(self) -> bool:
        """Can Insert Chart add a chart node right now? Only with a node
        behind the grid and a library to make one from."""
        return False

    def insert_chart(self, pick) -> str:
        """Add the chart `pick` (a core.sheet.chart.ChartPick) wired to the
        table; returns what to tell the user, or "" when nothing was added."""
        return ""

    def can_pivot(self) -> bool:
        """Can Insert PivotTable add a Show Table here right now?"""
        return False

    def insert_pivot(self, pick) -> str:
        """Add the PivotTable `pick` (a core.sheet.pivot.PivotPick)."""
        return ""


def _box(node) -> tuple:
    """A node's place on the canvas as (x, y, w, h). A card says its size
    in its width/height params; anything else is about a plain node's."""
    params = node.params
    w = params.get("width") if isinstance(params.get("width"), (int, float)) \
        else 0
    h = params.get("height") if isinstance(params.get("height"), (int, float)) \
        else 0
    return (float(node.pos[0]), float(node.pos[1]),
            float(w or 200), float(h or 120))


def insert_view(graph, stack, registry, table_id: str, pick,
                tile_place=None):
    """Add the node `pick` names (a chart, a PivotTable's Show Table — its
    ``node_type``, a chart when it names none), wired from the Table
    `table_id`,
    beside it on the canvas — and, given ``tile_place`` (page id, the
    Table tile's rect, the page's other tile rects), as a tile beside the
    Table's tile on that dashboard page. One undo step. Returns the new
    node, or None when that node isn't in the library."""
    from flograph.core import Tile
    from flograph.core.sheet.chart import CHART_NODE, place_beside
    from ..commands import AddNodeCommand, AddTileCommand, ConnectCommand
    import uuid

    table = graph.nodes.get(table_id)
    node_type = getattr(pick, "node_type", CHART_NODE)
    spec = registry.maybe_get(node_type) if registry is not None else None
    if table is None or spec is None or stack is None:
        return None
    node = registry.instantiate(node_type)
    node.canvas = getattr(table, "canvas", "")
    for name, value in pick.params.items():
        if node.spec.param(name) is not None:
            node.params[name] = value
    title = getattr(pick, "title", "") or pick.params.get("title") or ""
    if title:
        node.label_override = title
    neighbours = [_box(n) for n in graph.nodes.values()
                  if n.id != table_id
                  and getattr(n, "canvas", "") == node.canvas]
    _x, _y, w, h = _box(node)
    node.pos = place_beside(_box(table), (w, h), neighbours)
    in_port = spec.inputs[0].name
    noun = "chart" if node_type == CHART_NODE else pick.kind
    stack.beginMacro(f"insert {noun}{': ' + title if title else ''}")
    try:
        stack.push(AddNodeCommand(graph, node))
        stack.push(ConnectCommand(graph, table_id, table.spec.outputs[0].name,
                                  node.id, in_port))
        if tile_place is not None:
            from ..dashboard.tile_item import (default_tile_port,
                                               default_tile_size)
            page_id, rect, others = tile_place
            size = default_tile_size(node)
            x, y = place_beside(tuple(rect), size, list(others), gap=16.0)
            stack.push(AddTileCommand(graph, page_id, Tile(
                id=uuid.uuid4().hex, node_id=node.id,
                port=default_tile_port(node), rect=(x, y, *size))))
    finally:
        stack.endMacro()
    return node


insert_chart = insert_view


class NodeSheetHost(SheetHost):
    """A SheetHost over a Table node in a graph. ``on_submitted`` is how the
    owner re-runs what follows once new data is in; ``open_editor_fn``
    opens the full-window editor (the card has one, a dialog does not).
    ``graph`` may be a callable returning the graph: a canvas card builds
    its grid before it has a scene to find the graph through."""

    def __init__(self, graph, stack_fn, node_id: str, on_submitted=None,
                 linked_fn=None, open_editor_fn=None, registry_fn=None,
                 tile_fn=None, cache_fn=None, run_fn=None) -> None:
        # cache_fn: the engine's output cache (or None); run_fn(node_ids):
        # asks the window's engine to run those nodes
        self._cache_fn = cache_fn
        self._run_fn = run_fn
        self._registry_fn = registry_fn
        self._tile_fn = tile_fn
        self._graph_ref = graph
        self._stack_fn = stack_fn
        self._node_id = node_id
        self._on_submitted = on_submitted
        self._linked_fn = linked_fn
        self._open_editor_fn = open_editor_fn

    @property
    def _graph(self):
        ref = self._graph_ref
        return ref() if callable(ref) else ref

    def _node(self):
        graph = self._graph
        return graph.nodes.get(self._node_id) if graph is not None else None

    def source_node(self):
        return self._node()

    def can_hold(self) -> bool:
        node = self._node()
        return node is not None and node.spec.param("apply") is not None

    def mode(self) -> str:
        return apply_mode(self._node())

    def pending_text(self) -> str:
        return describe_pending(self._node())

    def submit(self) -> None:
        stack = self._stack_fn()
        if (stack is not None and self._graph is not None
                and submit(self._graph, stack, self._node_id)):
            if self._on_submitted is not None:
                self._on_submitted()

    def discard(self) -> None:
        stack = self._stack_fn()
        if stack is not None and self._graph is not None:
            discard(self._graph, stack, self._node_id)

    def set_mode(self, mode: str) -> None:
        stack = self._stack_fn()
        if (stack is not None and self._graph is not None
                and set_mode(self._graph, stack, self._node_id, mode)):
            if self._on_submitted is not None:
                self._on_submitted()

    def linked(self) -> bool:
        return bool(self._linked_fn and self._linked_fn())

    def _input(self):
        """The table the step before gave last, or None while it isn't
        known; False without a step before."""
        graph = self._graph
        if graph is None or graph.input_connection(
                self._node_id, "table") is None:
            return False
        from flograph.engine.introspect import linked_table_source
        cache = self._cache_fn() if self._cache_fn is not None else None
        return (linked_table_source(graph, cache, self._node_id)
                if cache is not None else None)

    def input_columns(self) -> Optional[list[str]]:
        frame = self._input()
        if frame is False:
            return []
        return None if frame is None else [str(name) for name in frame.columns]

    def input_rows(self) -> Optional[int]:
        frame = self._input()
        if frame is False:
            return 0
        # the grid shows one blank row for an input without any
        return None if frame is None else max(len(frame), 1)

    def note_input(self) -> None:
        node, stack, frame = self._node(), self._stack_fn(), self._input()
        if node is None or stack is None or frame is None or frame is False:
            return
        from flograph.core.sheet import (merge_linked_sheet, parse_sheet,
                                         sheet_from_dataframe)
        given, steps = sheet_from_dataframe(frame.iloc[:0]), []
        for param in ("data", "draft"):     # what Discard goes back to, too
            stored = parse_sheet(node.params.get(param))
            if stored.wired is not None or not node.params.get(param):
                continue                    # it is there from the last edit
            shown = merge_linked_sheet(given, stored)
            if shown.column_names() == stored.column_names():
                steps.append(_set(self._graph, self._node_id, param, json.dumps(
                    json.loads(node.params[param]) | {"wired": shown.wired})))
        if steps:
            stack.beginMacro("note the columns of the input")
            try:
                for step in steps:
                    stack.push(step)
            finally:
                stack.endMacro()

    def drops_output(self) -> bool:
        node = self._node()
        return bool(node is not None and node.drop_output)

    def undo_stack(self):
        return self._stack_fn()

    def can_open_editor(self) -> bool:
        return self._open_editor_fn is not None

    def helper_state(self) -> tuple:
        if self._graph is None or self._node() is None:
            return {}, []
        from flograph.engine.introspect import table_helpers
        cache = self._cache_fn() if self._cache_fn is not None else None
        return table_helpers(self._graph, cache, self._node_id)

    def _helper_nodes(self) -> list[str]:
        graph, node = self._graph, self._node()
        if graph is None or node is None:
            return []
        from flograph.core.sheet.choice_sources import helper_ports
        ids = []
        for port in helper_ports(p.name for p in node.spec.inputs):
            conn = graph.input_connection(self._node_id, port)
            if conn is not None and conn.src_node not in ids:
                ids.append(conn.src_node)
        return ids

    def can_run_helpers(self) -> bool:
        return self._run_fn is not None and bool(self._helper_nodes())

    def run_helpers(self) -> bool:
        ids = self._helper_nodes()
        if self._run_fn is None or not ids:
            return False
        self._run_fn(ids)
        return True

    def helpers_busy(self) -> bool:
        from flograph.core.node import NodeStatus
        graph = self._graph
        return any(graph.nodes[nid].status in (NodeStatus.QUEUED,
                                               NodeStatus.RUNNING)
                   for nid in self._helper_nodes() if nid in graph.nodes)

    def rules(self) -> str:
        node = self._node()
        return str(node.params.get("rules") or "") if node is not None else ""

    def can_format(self) -> bool:
        node = self._node()
        return node is not None and node.spec.param("rules") is not None

    def set_rules(self, text: str) -> None:
        """Write the rules as one undo step. Cosmetic: nothing re-runs."""
        stack = self._stack_fn()
        node = self._node()
        if stack is None or node is None or text == self.rules():
            return
        command = _set(self._graph, self._node_id, "rules", text)
        command.setText("conditional formatting")
        stack.push(command)

    def open_editor(self) -> None:
        if self._open_editor_fn is not None:
            self._open_editor_fn()

    def _registry(self):
        return self._registry_fn() if self._registry_fn is not None else None

    def offers_charts(self) -> bool:
        return self._registry_fn is not None

    def _can_add(self, node_type: str) -> bool:
        registry = self._registry()
        return (self._node() is not None and registry is not None
                and registry.maybe_get(node_type) is not None)

    def can_chart(self) -> bool:
        from flograph.core.sheet.chart import CHART_NODE
        return self._can_add(CHART_NODE)

    def can_pivot(self) -> bool:
        from flograph.core.sheet.pivot import PIVOT_NODE
        return self._can_add(PIVOT_NODE)

    def insert_chart(self, pick) -> str:
        if not self.can_chart():
            return ""
        return self._insert(pick, f"a {pick.kind} chart", "chart")

    def insert_pivot(self, pick) -> str:
        if not self.can_pivot():
            return ""
        return self._insert(pick, "a PivotTable", "show")

    def _insert(self, pick, what: str, verb: str) -> str:
        node = insert_view(self._graph, self._stack_fn(), self._registry(),
                           self._node_id, pick,
                           self._tile_fn() if self._tile_fn else None)
        if node is None:
            return ""
        where = ("beside the table, on this page and on the canvas"
                 if self._tile_fn is not None
                 else "beside the table on the canvas")
        text = f"Added {what} {where}."
        if has_draft(self._node()):
            text += (" It reads the table as last submitted — Submit to "
                     f"{verb} your latest edits.")
        if self._on_submitted is not None:
            self._on_submitted()           # run it, so it draws now
        return text
