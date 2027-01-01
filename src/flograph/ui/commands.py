"""QUndoCommand set — the *only* code allowed to mutate the Graph.

Item interactions and widgets build commands and push them onto the window's
QUndoStack; redo() mutates the graph, graph events update the scene. That
one-way flow is what makes undo/redo, load, and paste all take the same path.
"""
from __future__ import annotations

import copy
import uuid
from typing import Any, Optional

from PySide6.QtGui import QUndoCommand

from flograph import places
from flograph.core import (
    Connection, Frame, Graph, NodeInstance, NodeSpec, NodeStatus, Page, Shape,
    Tile,
)

_ID_MOVE = 1001
_ID_PARAM = 1002
_ID_TILE_RECT = 1003
_ID_DESCRIPTION = 1004
_ID_PAGE_BODY = 1005
_ID_PAGE_CSS = 1006
# The mark is live-applied from the Appearance dialog as the user tries
# things, so merging keeps clicking through sixteen swatches to find the
# right one a single undo step rather than sixteen.
#
# 1009, not 1006: it shared that number with _ID_PAGE_CSS. Harmless as it
# stood, because Qt only merges when the command on top *accepts* the new
# one and both of these check the type first — but these numbers exist to
# say "these two are the same kind of edit", and two unrelated commands
# answering to one is a silent corruption waiting for the first mergeWith
# written without that check.
_ID_MARK = 1009
_ID_PAGE_LOOK = 1007
_ID_TILE_STYLE = 1008
# A report's zoom arrives a wheel-notch at a time — see
# SetPagePreviewViewCommand.
_ID_PAGE_ZOOM = 1010

#: "leave this one alone", for the setters where None is itself a value
#: worth setting — a report's zoom, where None means "fit to the pane".
_KEEP = object()


class HoldSweepsCommand(QUndoCommand):
    """One end of a run of commands that the canvas is swept once for (see
    `NodeGraphScene.one_sweep`). The one command here that edits nothing.

    Undo goes through the run backwards, so the end that lets go when the
    edit is done is the one that holds when it is undone.
    """

    def __init__(self, scene, first: bool) -> None:
        super().__init__("")
        self._scene = scene
        self._first = first

    def redo(self) -> None:
        self._scene.hold_sweeps(self._first)

    def undo(self) -> None:
        self._scene.hold_sweeps(not self._first)


def _out_of_its_run(node: NodeInstance) -> None:
    """A step taken away while it ran or waited to is out of that run for
    good. Brought back as it was, it would say "running" or "queued" with no
    run to end that."""
    if node.status in (NodeStatus.QUEUED, NodeStatus.RUNNING):
        node.status, node.progress = NodeStatus.IDLE, 0.0


class AddNodeCommand(QUndoCommand):
    def __init__(self, graph: Graph, node: NodeInstance,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__(f"add {node.label}", parent)
        self._graph = graph
        self._node = node

    def redo(self) -> None:
        self._graph.add_node(self._node)
        # A redo after an undo brings back a node whose outputs the engine
        # threw away when the undo removed it — see RemoveSelectionCommand.
        self._graph.mark_dirty(self._node.id)

    def undo(self) -> None:
        self._graph.remove_node(self._node.id)
        _out_of_its_run(self._node)


class RemoveSelectionCommand(QUndoCommand):
    """Delete nodes and/or wires. Captures every connection that goes away
    (explicitly selected ones plus those attached to removed nodes) and
    restores everything in dependency order on undo."""

    def __init__(self, graph: Graph, node_ids: list[str],
                 conn_ids: list[str] = (),
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("delete selection", parent)
        self._graph = graph
        self._node_ids = list(node_ids)
        self._extra_conn_ids = [c for c in conn_ids]
        self._nodes: list[NodeInstance] = []
        self._connections: dict[str, Connection] = {}

    def redo(self) -> None:
        self._nodes = []
        self._connections = {}
        for conn_id in self._extra_conn_ids:
            if conn_id in self._graph.connections:
                conn = self._graph.disconnect(conn_id)
                self._connections[conn.id] = conn
        for node_id in self._node_ids:
            node, removed = self._graph.remove_node(node_id)
            self._nodes.append(node)
            _out_of_its_run(node)
            for conn in removed:
                self._connections[conn.id] = conn

    def undo(self) -> None:
        for node in self._nodes:
            self._graph.add_node(node)
        for conn in self._connections.values():
            self._graph.connect(conn.src_node, conn.src_port,
                                conn.dst_node, conn.dst_port, conn_id=conn.id)
        # The engine dropped these nodes' outputs the moment they were
        # deleted (node_removed -> cache.evict), but the objects coming back
        # still carry the dirty flag they had then: clean, for a node that
        # had run. Clean with nothing cached, Run All skipped them — and
        # every node downstream sat dirty waiting for an output that was
        # never going to come, so nothing ran until Reset Caches. Found by
        # Dan. Marked here rather than by the engine on node_added, because
        # opening a project adds every node to a cleared cache too, and
        # its saved outputs are restored only afterwards.
        for node in self._nodes:
            if node.id in self._graph.nodes:
                self._graph.mark_dirty(node.id)


class ConnectCommand(QUndoCommand):
    def __init__(self, graph: Graph, src_node: str, src_port: str,
                 dst_node: str, dst_port: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("connect", parent)
        self._graph = graph
        self._ends = (src_node, src_port, dst_node, dst_port)
        self._conn_id: Optional[str] = None
        self._displaced: Optional[Connection] = None

    def redo(self) -> None:
        conn, displaced = self._graph.connect(*self._ends, conn_id=self._conn_id)
        self._conn_id = conn.id  # stable across undo/redo cycles
        self._displaced = displaced
        # A wire dropped on a spare port grows a permanent one, so the ends
        # this command was built with may name a port that no longer exists
        # ("more" — always empty by design). Keep what the graph actually
        # made, or every later redo would land on the spare and grow again:
        # one undo/redo cycle per extra ghost port.
        self._ends = (conn.src_node, conn.src_port,
                      conn.dst_node, conn.dst_port)

    def undo(self) -> None:
        self._graph.disconnect(self._conn_id)
        if self._displaced is not None:
            d = self._displaced
            self._graph.connect(d.src_node, d.src_port, d.dst_node, d.dst_port,
                                conn_id=d.id)


class DisconnectCommand(QUndoCommand):
    def __init__(self, graph: Graph, conn_id: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("disconnect", parent)
        self._graph = graph
        self._conn_id = conn_id
        self._conn: Optional[Connection] = None

    def redo(self) -> None:
        self._conn = self._graph.disconnect(self._conn_id)

    def undo(self) -> None:
        c = self._conn
        self._graph.connect(c.src_node, c.src_port, c.dst_node, c.dst_port,
                            conn_id=c.id)


class RestackCommand(QUndoCommand):
    """Adopt a new stacking order for one kind (nodes, frames, or one page's
    tiles). The previous order is captured up front rather than recomputed
    in undo(), so a restack of a restack still walks back correctly."""

    def __init__(self, graph: Graph, kind: str, order: list[str],
                 page_id: Optional[str] = None, text: str = "restack",
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__(text, parent)
        self._graph = graph
        self._kind = kind
        self._page_id = page_id
        self._new = list(order)
        self._old = graph.stacking_order(kind, page_id)

    def redo(self) -> None:
        self._graph.restack(self._kind, self._new, self._page_id)

    def undo(self) -> None:
        self._graph.restack(self._kind, self._old, self._page_id)


class MoveNodesCommand(QUndoCommand):
    """One drag (or nudge) of any number of nodes; consecutive moves of the
    same node set merge into a single undo step."""

    def __init__(self, graph: Graph,
                 moves: dict[str, tuple[tuple[float, float], tuple[float, float]]],
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("move", parent)
        self._graph = graph
        self._moves = dict(moves)  # node_id -> (old_pos, new_pos)

    def id(self) -> int:
        return _ID_MOVE

    def redo(self) -> None:
        for node_id, (_, new) in self._moves.items():
            self._graph.move_node(node_id, new)

    def undo(self) -> None:
        for node_id, (old, _) in self._moves.items():
            self._graph.move_node(node_id, old)

    def mergeWith(self, other: QUndoCommand) -> bool:
        if not isinstance(other, MoveNodesCommand):
            return False
        if set(other._moves) != set(self._moves):
            return False
        for node_id, (_, new) in other._moves.items():
            old, _ = self._moves[node_id]
            self._moves[node_id] = (old, new)
        return True


class SetParamCommand(QUndoCommand):
    """Edits of the same param merge while it stays the latest command.

    Pass merge=False for edits that must stay individual undo steps
    (e.g. spreadsheet cell edits, where one Ctrl+Z should revert one cell).
    Pass a token of your own (any object) to merge only with edits carrying
    that same token: the text pop-out's live edits are one step of their
    own, not folded into whatever was typed in the box before it opened.
    A token's edits that merge back to where they started drop out of the
    stack, so a pop-out cancelled leaves no empty step behind.
    """

    def __init__(self, graph: Graph, node_id: str, name: str, new_value: Any,
                 parent: Optional[QUndoCommand] = None, *,
                 merge: Any = True) -> None:
        super().__init__(f"set {name}", parent)
        self._graph = graph
        self._node_id = node_id
        self._name = name
        self._old = graph.node(node_id).params.get(name)
        self._new = new_value
        self._merge = merge

    def id(self) -> int:
        return _ID_PARAM if self._merge else -1   # -1: Qt never merges

    def redo(self) -> None:
        self._graph.set_param(self._node_id, self._name, self._new)

    def undo(self) -> None:
        self._graph.set_param(self._node_id, self._name, self._old)

    def mergeWith(self, other: QUndoCommand) -> bool:
        if (not isinstance(other, SetParamCommand)
                or not self._merge or not other._merge
                or self._merge is not other._merge
                or other._node_id != self._node_id
                or other._name != self._name):
            return False
        self._new = other._new
        if self._merge is not True and self._new == self._old:
            self.setObsolete(True)
        return True

    def was(self) -> dict[tuple[str, str], Any]:
        """What it changes, and what that was before (keeping.PageStack)."""
        return {(self._node_id, self._name): self._old}

    def stand_alone(self) -> None:
        """No later command joins this one any more."""
        self._merge = False


class SetParamsCommand(QUndoCommand):
    """Several settings at once, of one step or of more:
    `{(node id, setting): its new value}`."""

    def __init__(self, graph: Graph, values: dict[tuple[str, str], Any],
                 text: str) -> None:
        super().__init__(text)
        self._graph = graph
        self._new = values
        self._old = {(node_id, name): graph.node(node_id).params.get(name)
                     for node_id, name in values}

    def redo(self) -> None:
        self._set(self._new)

    def undo(self) -> None:
        self._set(self._old)

    def _set(self, values: dict) -> None:
        for (node_id, name), value in values.items():
            self._graph.set_param(node_id, name, value)

    def was(self) -> dict[tuple[str, str], Any]:
        return dict(self._old)


#: Not a setting of any step, but where the names without a folder start.
START = "", "starts_from"


class ChooseFileCommand(SetParamsCommand):
    """Another file in every setting that named the old one. With `beside`,
    names without a folder start from the flow's own from now on, or from this
    `start`."""

    def __init__(self, graph: Graph, values: dict[tuple[str, str], Any],
                 text: str, beside: bool = False,
                 start: "str | None" = "") -> None:
        super().__init__(graph, values, text)
        self._beside, self._new_start = beside, start
        self._start = places.start_to_note(graph)

    def was(self) -> dict[tuple[str, str], Any]:
        start = {START: self._start} if self._beside else {}
        return {**super().was(), **start}

    def redo(self) -> None:
        if self._beside:
            self._graph.set_starts_from(self._new_start)
        super().redo()

    def undo(self) -> None:
        super().undo()
        if self._beside:
            self._graph.set_starts_from(self._start)


class SetCodeCommand(QUndoCommand):
    """Apply new code to a node. The graph re-parses the spec and drops
    connections to vanished/incompatible ports; undo restores the previous
    spec, override state, and those connections.

    The caller must have validated the source with parse_spec first —
    redo() must not raise."""

    def __init__(self, graph: Graph, node_id: str, new_source: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("edit code", parent)
        self._graph = graph
        self._node_id = node_id
        self._new_source = new_source
        node = graph.node(node_id)
        self._old_override = node.code_override
        self._old_spec: NodeSpec = node.spec
        self._old_params = dict(node.params)
        self._dropped: list[Connection] = []

    def redo(self) -> None:
        self._dropped = self._graph.set_code(self._node_id, self._new_source)

    def undo(self) -> None:
        self._graph.restore_spec(self._node_id, self._old_override, self._old_spec)
        self._graph.node(self._node_id).params = dict(self._old_params)
        for conn in self._dropped:
            self._graph.connect(conn.src_node, conn.src_port,
                                conn.dst_node, conn.dst_port, conn_id=conn.id)


class ResetCodeCommand(QUndoCommand):
    """Discard a node's forked code and go back to the library spec."""

    def __init__(self, graph: Graph, node_id: str, library_spec: NodeSpec,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("reset to library", parent)
        self._graph = graph
        self._node_id = node_id
        self._library_spec = library_spec
        node = graph.node(node_id)
        self._old_override = node.code_override
        self._old_spec = node.spec
        self._old_params = dict(node.params)
        self._dropped: list[Connection] = []

    def redo(self) -> None:
        self._dropped = self._graph.apply_spec(
            self._node_id, None, self._library_spec)

    def undo(self) -> None:
        self._graph.restore_spec(self._node_id, self._old_override, self._old_spec)
        self._graph.node(self._node_id).params = dict(self._old_params)
        for conn in self._dropped:
            self._graph.connect(conn.src_node, conn.src_port,
                                conn.dst_node, conn.dst_port, conn_id=conn.id)


class SetEnvPathCommand(QUndoCommand):
    """Repoint the project at a different secrets file.

    Only the *path* is undoable, and only the path is what the project
    holds. The file's contents are not: they live on disk, this never wrote
    them, and an undo that silently rewrote somebody's secrets file would be
    a far worse surprise than one that leaves it alone.
    """

    def __init__(self, graph: Graph, new_path: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("set secrets file", parent)
        self._graph = graph
        self._old = graph.env_path
        self._new = new_path

    def redo(self) -> None:
        self._graph.set_env_path(self._new)

    def undo(self) -> None:
        self._graph.set_env_path(self._old)


class SetDateOrderCommand(QUndoCommand):
    """Read this flow's dates "day" or "month" first (`Graph.date_order`).
    Every result that went by the other order is out of date then."""

    def __init__(self, graph: Graph, order: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("change the date order", parent)
        self._graph = graph
        self._old = graph.date_order
        self._new = order

    def redo(self) -> None:
        self._graph.set_date_order(self._new)

    def undo(self) -> None:
        self._graph.set_date_order(self._old)


class SetAiPrivacyCommand(QUndoCommand):
    """Change what this flow lets the Flo Assistant see: its level and the
    per-column Hidden / Name only / Name and values rules. Saved in the
    flow, so it is an edit like any other — undoable, and it marks the
    file changed."""

    def __init__(self, graph: Graph, privacy: dict,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("change AI privacy", parent)
        self._graph = graph
        self._old = dict(graph.ai_privacy)
        self._new = dict(privacy)

    def redo(self) -> None:
        self._graph.ai_privacy = dict(self._new)

    def undo(self) -> None:
        self._graph.ai_privacy = dict(self._old)


class SetLabelCommand(QUndoCommand):
    def __init__(self, graph: Graph, node_id: str, new_label: Optional[str],
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("rename node", parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).label_override
        self._new = new_label

    def redo(self) -> None:
        self._graph.set_label(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_label(self._node_id, self._old)


class SetDescriptionCommand(QUndoCommand):
    """Edits merge while it stays the latest command, same as SetParamCommand
    -- the field commits on every keystroke, and per-keystroke undo steps
    would make undo useless."""

    def __init__(self, graph: Graph, node_id: str, new_description: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("set node description", parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).description
        self._new = new_description

    def id(self) -> int:
        return _ID_DESCRIPTION

    def redo(self) -> None:
        self._graph.set_description(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_description(self._node_id, self._old)

    def mergeWith(self, other: QUndoCommand) -> bool:
        if not isinstance(other, SetDescriptionCommand) or other._node_id != self._node_id:
            return False
        self._new = other._new
        return True


class SetActiveCommand(QUndoCommand):
    """Deactivate a node (and, in effect, everything downstream) or bring it
    back. Nothing is recomputed either way — switching a branch back on
    leaves it dirty, so the next run picks it up."""

    def __init__(self, graph: Graph, node_id: str, active: bool,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("activate node" if active else "deactivate node",
                         parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).active
        self._new = active
        if not active:
            self._first = _leave_bypass(graph, node_id)

    def redo(self) -> None:
        _redo_all(self)
        self._graph.set_active(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_active(self._node_id, self._old)
        _undo_all(self)


class SetManualCommand(QUndoCommand):
    """Take a node out of every run that does not name it, or put it back.

    Nothing is recomputed either way, and nothing is dirtied: this says what
    future runs should do, and a node that was clean before is still clean.
    """

    def __init__(self, graph: Graph, node_id: str, manual: bool,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("run node only when asked" if manual
                         else "run node with the rest", parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).manual
        self._new = manual
        if manual:
            self._first = (_leave_bypass(graph, node_id)
                           + _stop_dropping(graph, node_id))

    def redo(self) -> None:
        _redo_all(self)
        self._graph.set_manual(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_manual(self._node_id, self._old)
        _undo_all(self)


class SetFrameFlagCommand(QUndoCommand):
    """One run flag — `active` or `manual` — set on the frame itself.

    Deliberately not a bulk edit of the nodes inside. A frame does not own
    its contents, so writing the flag onto whatever happened to be in the
    rectangle at the time would make it a one-off action wearing a
    checkbox's clothes: a node dragged in afterwards would run anyway, a
    node dragged out would stay held, and the frame would have nothing to
    show for being set. The flag lives on the frame, and which nodes it
    reaches is worked out afresh each run (see engine.scheduler.RunFlags).

    Nothing is dirtied and nothing is evicted from the cache. Disabling a
    block of work is a statement about future runs, and quietly throwing
    away results — which undo could not give back — would be more than was
    asked for.
    """

    def __init__(self, graph: Graph, frame_id: str, flag: str, value: bool,
                 text: str, parent: Optional[QUndoCommand] = None) -> None:
        super().__init__(text, parent)
        if flag not in ("active", "manual"):
            raise ValueError(f"unknown frame run flag {flag!r}")
        self._graph = graph
        self._frame_id = frame_id
        self._flag = flag
        self._new = bool(value)
        self._old = bool(getattr(graph.frames[frame_id], flag))

    def _apply(self, value: bool) -> None:
        if self._frame_id in self._graph.frames:
            self._graph.set_frame_run_flag(self._frame_id, self._flag, value)

    def redo(self) -> None:
        self._apply(self._new)

    def undo(self) -> None:
        self._apply(self._old)


class SetFrozenCommand(QUndoCommand):
    """Pin a node's output against every subsequent run, or release it.

    The fingerprint is taken here, at the moment of freezing, so undo can put
    back not just the flag but the reading it was paired with — a redo that
    re-froze against a *newer* fingerprint would quietly launder a pin that
    should have been showing as stale.
    """

    def __init__(self, graph: Graph, node_id: str, frozen: bool,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("freeze node" if frozen else "unfreeze node", parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).frozen
        self._old_fp = graph.node(node_id).frozen_fingerprint
        self._new = frozen
        self._new_fp = None
        if frozen:
            from flograph.engine.cache_persistence import freeze_fingerprint
            try:
                self._new_fp = freeze_fingerprint(graph, node_id)
            except Exception:
                self._new_fp = None     # unhashable params: pin without one
            # Off first, and that order matters: leaving bypass dirties the
            # node, which evicts the pass-through value, so the freeze finds
            # nothing cached and runs the node once for a real value to pin
            # rather than pinning its input.
            self._first = (_leave_bypass(graph, node_id)
                           + _stop_dropping(graph, node_id))

    def redo(self) -> None:
        _redo_all(self)
        self._graph.set_frozen(self._node_id, self._new, self._new_fp)

    def undo(self) -> None:
        self._graph.set_frozen(self._node_id, self._old, self._old_fp)
        _undo_all(self)


def _leave_bypass(graph: Graph, node_id: str) -> list:
    """The step that takes a node off bypass, if it is on it.

    Bypass, Deactivate, Freeze and Run-only-when-asked are one choice, not
    four flags that stack: a bypassed node's script is not being run, so a
    pin or a hold on it would be a statement about nothing. Each command that
    puts a node into one of them takes it out of the others first, inside
    the same undo step.
    """
    if graph.node(node_id).bypassed:
        return [SetBypassCommand(graph, node_id, False)]
    return []


def _stop_dropping(graph: Graph, node_id: str) -> list:
    """The step that turns Drop Output off, if it is on. Freeze and
    Run-only-when-asked both exist to serve a held value, so neither can
    stand beside a node that drops its own."""
    if graph.node(node_id).drop_output:
        return [SetDropOutputCommand(graph, node_id, False)]
    return []


# Sub-steps are composed in Python rather than as Qt child commands: a
# QUndoCommand child is owned by C++ *and* by its Python wrapper, and the two
# free it twice when the stack goes. `_first` runs before the command's own
# change and is undone after it.
def _redo_all(command: QUndoCommand) -> None:
    for step in getattr(command, "_first", ()):
        step.redo()


def _undo_all(command: QUndoCommand) -> None:
    for step in reversed(getattr(command, "_first", ())):
        step.undo()


class SetDropOutputCommand(QUndoCommand):
    """Keep a node's output, or drop it once the nodes reading it are done
    (see core.drop_output). Turning it on also clears Freeze and
    Run-only-when-asked, in the same step, so undo restores them too."""

    def __init__(self, graph: Graph, node_id: str, drop: bool,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("drop node output" if drop
                         else "keep node output", parent)
        self._graph = graph
        self._node_id = node_id
        node = graph.node(node_id)
        self._old = node.drop_output
        self._new = drop
        self._first = []
        if drop:
            if node.frozen:
                self._first.append(SetFrozenCommand(graph, node_id, False))
            if node.manual:
                self._first.append(SetManualCommand(graph, node_id, False))

    def redo(self) -> None:
        _redo_all(self)
        self._graph.set_drop_output(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_drop_output(self._node_id, self._old)
        _undo_all(self)


class SetBypassCommand(QUndoCommand):
    """Skip a node and hand its inputs straight on (see core.bypass), or
    put it back. Turning it on also clears Deactivate, Freeze and
    Run-only-when-asked, in the same step, so undo restores them too."""

    def __init__(self, graph: Graph, node_id: str, bypassed: bool,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("bypass node" if bypassed else "stop bypassing node",
                         parent)
        self._graph = graph
        self._node_id = node_id
        node = graph.node(node_id)
        self._old = node.bypassed
        self._new = bypassed
        self._first = []
        if bypassed:
            if not node.active:
                self._first.append(SetActiveCommand(graph, node_id, True))
            if node.frozen:
                self._first.append(SetFrozenCommand(graph, node_id, False))
            if node.manual:
                self._first.append(SetManualCommand(graph, node_id, False))

    def redo(self) -> None:
        _redo_all(self)
        self._graph.set_bypassed(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_bypassed(self._node_id, self._old)
        _undo_all(self)


class SetLockedCommand(QUndoCommand):
    """Freeze a node's params, code and position, or release them."""

    def __init__(self, graph: Graph, node_id: str, locked: bool,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("lock node" if locked else "unlock node", parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).locked
        self._new = locked

    def redo(self) -> None:
        self._graph.set_locked(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_locked(self._node_id, self._old)


class SetPreviewEnabledCommand(QUndoCommand):
    def __init__(self, graph: Graph, node_id: str, enabled: bool,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("toggle canvas preview", parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).canvas_preview_enabled
        self._new = enabled

    def redo(self) -> None:
        self._graph.set_preview_enabled(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_preview_enabled(self._node_id, self._old)


class SetExclusiveCommand(QUndoCommand):
    """Make one node run on its own, or let it run beside others. `exclusive`
    of None hands the node back to what its script declares."""

    def __init__(self, graph: Graph, node_id: str, exclusive: Optional[bool],
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("toggle exclusive execution", parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).exclusive_override
        self._new = exclusive

    def redo(self) -> None:
        self._graph.set_exclusive(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_exclusive(self._node_id, self._old)


class SetPortLabelsCommand(QUndoCommand):
    """Show/hide one node's floating port names. `shown` of None hands the
    node back to the canvas-wide preference."""

    def __init__(self, graph: Graph, node_id: str, shown: Optional[bool],
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("toggle port names", parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).port_labels
        self._new = shown

    def redo(self) -> None:
        self._graph.set_port_labels(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_port_labels(self._node_id, self._old)


class SetFlowPinsCommand(QUndoCommand):
    """Show/hide one node's two flow pins. `shown` of None hands the node
    back to the canvas-wide preference."""

    def __init__(self, graph: Graph, node_id: str, shown: Optional[bool],
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("toggle flow pins", parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).flow_pins
        self._new = shown

    def redo(self) -> None:
        self._graph.set_flow_pins(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_flow_pins(self._node_id, self._old)


class SetPortsCollapsedCommand(QUndoCommand):
    """Gather a node's pins into its header, or fan them back out."""

    def __init__(self, graph: Graph, node_id: str, collapsed: bool,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("collapse ports" if collapsed else "expand ports",
                         parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).ports_collapsed
        self._new = collapsed

    def redo(self) -> None:
        self._graph.set_ports_collapsed(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_ports_collapsed(self._node_id, self._old)


class SetNodeColorCommand(QUndoCommand):
    def __init__(self, graph: Graph, node_id: str, color: Optional[str],
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("change node colour", parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).color
        self._new = color

    # Deliberately does not merge, unlike the mark it sits beside in the
    # Appearance dialog: a colour arrives through a modal picker, so each one
    # is already a single deliberate act, and resetting to the theme default
    # is its own decision that deserves its own step back.

    def redo(self) -> None:
        self._graph.set_color(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_color(self._node_id, self._old)


class SetCompactViewCommand(QUndoCommand):
    def __init__(self, graph: Graph, node_id: str, compact: Optional[bool],
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("change node view", parent)
        self._graph = graph
        self._node_id = node_id
        self._old = graph.node(node_id).compact_view
        self._new = compact

    def redo(self) -> None:
        self._graph.set_compact_view(self._node_id, self._new)

    def undo(self) -> None:
        self._graph.set_compact_view(self._node_id, self._old)


class SetNodeMarkCommand(QUndoCommand):
    def __init__(self, graph: Graph, node_id: str, mark: str, mark_text: str,
                 mark_image: str = "",
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("change node mark", parent)
        self._graph = graph
        self._node_id = node_id
        node = graph.node(node_id)
        self._old = (node.mark, node.mark_text, node.mark_image)
        self._new = (mark, mark_text, mark_image)

    def id(self) -> int:
        return _ID_MARK

    def redo(self) -> None:
        self._graph.set_mark(self._node_id, *self._new)

    def undo(self) -> None:
        self._graph.set_mark(self._node_id, *self._old)

    def mergeWith(self, other: QUndoCommand) -> bool:
        if (not isinstance(other, SetNodeMarkCommand)
                or other._node_id != self._node_id):
            return False
        self._new = other._new
        return True


class AddFrameCommand(QUndoCommand):
    def __init__(self, graph: Graph, frame: Frame,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("add frame", parent)
        self._graph = graph
        self._frame = frame

    def redo(self) -> None:
        self._graph.add_frame(self._frame)

    def undo(self) -> None:
        self._graph.remove_frame(self._frame.id)


class RemoveFrameCommand(QUndoCommand):
    def __init__(self, graph: Graph, frame_id: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("remove frame", parent)
        self._graph = graph
        self._frame_id = frame_id
        self._frame: Optional[Frame] = None

    def redo(self) -> None:
        self._frame = self._graph.remove_frame(self._frame_id)

    def undo(self) -> None:
        self._graph.add_frame(self._frame)


class UpdateFrameCommand(QUndoCommand):
    def __init__(self, graph: Graph, frame_id: str, *,
                 title: Optional[str] = None,
                 rect: Optional[tuple] = None,
                 color: Optional[str] = None,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("edit frame", parent)
        self._graph = graph
        self._frame_id = frame_id
        frame = graph.frames[frame_id]
        self._old = (frame.title, frame.rect, frame.color)
        self._new = (title if title is not None else frame.title,
                     tuple(rect) if rect is not None else frame.rect,
                     color if color is not None else frame.color)

    def redo(self) -> None:
        title, rect, color = self._new
        self._graph.update_frame(self._frame_id, title=title, rect=rect, color=color)

    def undo(self) -> None:
        title, rect, color = self._old
        self._graph.update_frame(self._frame_id, title=title, rect=rect, color=color)


class SetFrameCanvasCommand(QUndoCommand):
    """Turn a frame into a model canvas, or back into a frame (G13).

    Snapshots the conversion whole — the canvas its contents live on, the
    ports its box shows, the box-sized rect and the size to grow back to —
    for the reason SetFrameCollapsedCommand does: undoing half of it would
    leave a box standing for a canvas nothing is on, or a region whose
    contents are somewhere else.

    Moving the contents between canvases is a separate command per item
    (SetItemCanvasCommand); the caller puts both in one macro, so one
    Ctrl+Z is one conversion.
    """

    def __init__(self, graph: Graph, frame_id: str, own_canvas: str,
                 ports: tuple = (), box_size: tuple = (60.0, 60.0),
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("turn into a model canvas" if own_canvas
                         else "turn back into a frame", parent)
        self._graph = graph
        self._frame_id = frame_id
        frame = graph.frames[frame_id]
        self._old = (frame.own_canvas, frame.ports, frame.rect,
                     frame.expanded_size)
        x, y, width, height = frame.rect
        if own_canvas:
            # The box stands where the frame's top-left was, and the region
            # it drew is remembered so turning it back gives it back. A
            # frame that is *already* a canvas keeps the size it remembered:
            # re-declaring its ports comes through here too, and the box's
            # own size is not the region it would grow back into.
            keep = (frame.expanded_size if frame.own_canvas
                    else (width, height))
            self._new = (own_canvas, tuple(ports), (x, y, *box_size), keep)
        else:
            grow = frame.expanded_size or (width, height)
            self._new = ("", (), (x, y, *grow), None)

    def _apply(self, state) -> None:
        own_canvas, ports, rect, expanded_size = state
        self._graph.apply_frame_canvas(
            self._frame_id, own_canvas=own_canvas, ports=ports, rect=rect,
            expanded_size=expanded_size)

    def redo(self) -> None:
        self._apply(self._new)

    def undo(self) -> None:
        self._apply(self._old)


class SetItemCanvasCommand(QUndoCommand):
    """Move one node, frame or shape to another canvas (G12/G13). Position
    and wires are untouched — only which canvas draws it."""

    def __init__(self, graph: Graph, kind: str, item_id: str, canvas: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("move to canvas", parent)
        self._graph = graph
        self._kind = kind
        self._item_id = item_id
        table = {"node": graph.nodes, "frame": graph.frames,
                 "shape": graph.shapes}[kind]
        self._old = getattr(table[item_id], "canvas", "")
        self._new = canvas

    def redo(self) -> None:
        self._graph.set_item_canvas(self._kind, self._item_id, self._new)

    def undo(self) -> None:
        self._graph.set_item_canvas(self._kind, self._item_id, self._old)


class AddShapeCommand(QUndoCommand):
    def __init__(self, graph: Graph, shape: Shape,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("add shape", parent)
        self._graph = graph
        self._shape = shape

    def redo(self) -> None:
        self._graph.add_shape(self._shape)

    def undo(self) -> None:
        self._graph.remove_shape(self._shape.id)


class RemoveShapeCommand(QUndoCommand):
    def __init__(self, graph: Graph, shape_id: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("remove shape", parent)
        self._graph = graph
        self._shape_id = shape_id
        self._shape: Optional[Shape] = None

    def redo(self) -> None:
        self._shape = self._graph.remove_shape(self._shape_id)

    def undo(self) -> None:
        self._graph.add_shape(self._shape)


class UpdateShapeCommand(QUndoCommand):
    """Rewrite one or more style / geometry / text fields on a shape.

    Only the named fields are snapshotted and restored, so an unrelated
    later edit to the same shape does not get reverted by an undo of this
    one — the same reasoning `apply_frame_collapse` records on the core
    side. One command per completed gesture; drags push on release.
    """

    def __init__(self, graph: Graph, shape_id: str, *,
                 label: str = "edit shape",
                 parent: Optional[QUndoCommand] = None, **fields: Any) -> None:
        super().__init__(label, parent)
        self._graph = graph
        self._shape_id = shape_id
        shape = graph.shapes[shape_id]
        self._new = dict(fields)
        self._old = {name: getattr(shape, name) for name in fields}

    def redo(self) -> None:
        self._graph.update_shape(self._shape_id, **self._new)

    def undo(self) -> None:
        self._graph.update_shape(self._shape_id, **self._old)


class SetFrameCollapsedCommand(QUndoCommand):
    """Fold a frame down to a single box, or open it back out.

    Snapshots the whole fold — collapsed flag, rect, the size to grow back
    to, and the membership — because they only make sense together: undoing
    a collapse has to give back the region *and* exactly the nodes it took,
    not recompute a membership from geometry that has since moved.

    `members` / `member_frames` are supplied by the caller rather than
    worked out here: deciding what sits inside a frame needs the items'
    drawn bounds, which is the canvas's business, not the graph's.
    """

    def __init__(self, graph: Graph, frame_id: str, collapsed: bool,
                 members: tuple = (), member_frames: tuple = (),
                 collapsed_size: tuple = (60.0, 60.0),
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("collapse frame" if collapsed else "expand frame",
                         parent)
        self._graph = graph
        self._frame_id = frame_id
        frame = graph.frames[frame_id]
        self._old = (frame.collapsed, frame.rect, frame.expanded_size,
                     frame.members, frame.member_frames)
        x, y, width, height = frame.rect
        if collapsed:
            self._new = (True, (x, y, *collapsed_size), (width, height),
                         tuple(members), tuple(member_frames))
        else:
            # grow back to whatever it was before it folded; a frame with no
            # remembered size was never folded, so its rect already is one
            grow = frame.expanded_size or (width, height)
            self._new = (False, (x, y, *grow), None, (), ())

    def _apply(self, state) -> None:
        collapsed, rect, expanded_size, members, member_frames = state
        self._graph.apply_frame_collapse(
            self._frame_id, collapsed=collapsed, rect=rect,
            expanded_size=expanded_size, members=members,
            member_frames=member_frames)

    def redo(self) -> None:
        self._apply(self._new)

    def undo(self) -> None:
        self._apply(self._old)


class SetFrameSourceCommand(QUndoCommand):
    """Record which library component a frame came from (or became)."""

    def __init__(self, graph: Graph, frame_id: str, source: str,
                 fingerprint: str, source_id: str = "", mark: str = "",
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("link frame to component", parent)
        self._graph = graph
        self._frame_id = frame_id
        frame = graph.frames[frame_id]
        self._old = (frame.source, frame.source_fingerprint,
                     frame.source_id, frame.source_mark)
        self._new = (source, fingerprint, source_id, mark)

    def redo(self) -> None:
        self._graph.set_frame_source(self._frame_id, *self._new)

    def undo(self) -> None:
        self._graph.set_frame_source(self._frame_id, *self._old)


class AddPageCommand(QUndoCommand):
    def __init__(self, graph: Graph, page: Page,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("add page", parent)
        self._graph = graph
        self._page = page

    def redo(self) -> None:
        self._graph.add_page(self._page)

    def undo(self) -> None:
        self._graph.remove_page(self._page.id)


class RemovePageCommand(QUndoCommand):
    def __init__(self, graph: Graph, page_id: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("remove page", parent)
        self._graph = graph
        self._page_id = page_id
        self._page: Optional[Page] = None  # tiles ride along with the Page
        self._order = list(graph.pages)    # so undo restores the tab position

    def redo(self) -> None:
        self._page = self._graph.remove_page(self._page_id)

    def undo(self) -> None:
        self._graph.add_page(self._page)   # lands last; put it back where it was
        self._graph.reorder_pages(self._order)


class RenamePageCommand(QUndoCommand):
    def __init__(self, graph: Graph, page_id: str, title: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("rename page", parent)
        self._graph = graph
        self._page_id = page_id
        self._old = graph.page(page_id).title
        self._new = title

    def redo(self) -> None:
        self._graph.update_page(self._page_id, title=self._new)

    def undo(self) -> None:
        self._graph.update_page(self._page_id, title=self._old)


class SetPageBodyCommand(QUndoCommand):
    """One report-page edit. Consecutive edits of the same page merge, so a
    burst of typing is one Ctrl+Z rather than one per character — the same
    bargain SetParamCommand makes for a text param."""

    def __init__(self, graph: Graph, page_id: str, body: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("edit report", parent)
        self._graph = graph
        self._page_id = page_id
        self._old = graph.page(page_id).body
        self._new = body

    def id(self) -> int:
        return _ID_PAGE_BODY

    def redo(self) -> None:
        self._graph.set_page_body(self._page_id, self._new)

    def undo(self) -> None:
        self._graph.set_page_body(self._page_id, self._old)

    def mergeWith(self, other: QUndoCommand) -> bool:
        if (not isinstance(other, SetPageBodyCommand)
                or other._page_id != self._page_id):
            return False
        self._new = other._new
        return True


class SetPageCustomCssCommand(QUndoCommand):
    """One report stylesheet edit, merged like Markdown body edits.

    `merge=False` is a step of its own — a colour picked from the colour
    dialog — which neither swallows the typing before it nor is swallowed
    by the typing after."""

    def __init__(self, graph: Graph, page_id: str, css: str,
                 parent: Optional[QUndoCommand] = None,
                 merge: bool = True) -> None:
        super().__init__("edit report CSS" if merge else "pick a colour",
                         parent)
        self._graph = graph
        self._page_id = page_id
        self._old = graph.page(page_id).custom_css
        self._new = css
        self._merge = merge

    def id(self) -> int:
        return _ID_PAGE_CSS if self._merge else -1

    def redo(self) -> None:
        self._graph.set_page_custom_css(self._page_id, self._new)

    def undo(self) -> None:
        self._graph.set_page_custom_css(self._page_id, self._old)

    def mergeWith(self, other: QUndoCommand) -> bool:
        if (not isinstance(other, SetPageCustomCssCommand)
                or other._page_id != self._page_id):
            return False
        self._new = other._new
        return True


class SetPageColorCommand(QUndoCommand):
    def __init__(self, graph: Graph, page_id: str, color: Optional[str],
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("change page colour", parent)
        self._graph = graph
        self._page_id = page_id
        self._old = graph.page(page_id).color
        self._new = color

    def redo(self) -> None:
        self._graph.set_page_color(self._page_id, self._new)

    def undo(self) -> None:
        self._graph.set_page_color(self._page_id, self._old)


class SetPageGroupCommand(QUndoCommand):
    """Put a page in a section of the tab bar (AB4), or "" for none. The
    window pairs it with a ReorderPagesCommand in one macro when the page
    has to move to sit with the rest of its group."""

    def __init__(self, graph: Graph, page_id: str, group: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("group page" if group else "ungroup page", parent)
        self._graph = graph
        self._page_id = page_id
        self._old = graph.page(page_id).group
        self._new = str(group or "").strip()

    def redo(self) -> None:
        self._graph.set_page_group(self._page_id, self._new)

    def undo(self) -> None:
        self._graph.set_page_group(self._page_id, self._old)


class SetPageGroupColorCommand(QUndoCommand):
    """Give a tab-bar group a colour of its own, or None to go back to its
    first coloured page's. The pages' own colours are not touched."""

    def __init__(self, graph: Graph, group: str, color: Optional[str],
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("group colour", parent)
        self._graph = graph
        self._group = group
        self._old = graph.page_group_colors.get(group)
        self._new = color or None

    def redo(self) -> None:
        self._graph.set_page_group_color(self._group, self._new)

    def undo(self) -> None:
        self._graph.set_page_group_color(self._group, self._old)


class SetPageMaximizedTileCommand(QUndoCommand):
    """Maximize a tile over its page, or restore the normal layout. Saved
    with the project, so it goes through the undo stack like every other
    page edit rather than being written behind it."""

    def __init__(self, graph: Graph, page_id: str, tile_id: Optional[str],
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("maximize tile" if tile_id else "restore tile",
                         parent)
        self._graph = graph
        self._page_id = page_id
        self._old = graph.page(page_id).maximized_tile
        self._new = tile_id

    def redo(self) -> None:
        self._graph.set_page_maximized_tile(self._page_id, self._new)

    def undo(self) -> None:
        self._graph.set_page_maximized_tile(self._page_id, self._old)

    def was(self) -> dict[tuple[str, str], Any]:
        return {(self._page_id, "maximized_tile"): self._old}


class SetPageViewModeCommand(QUndoCommand):
    """Switch a page between edit and view mode. Saved with the project, so
    like maximizing a tile it goes through the undo stack rather than being
    written behind it."""

    def __init__(self, graph: Graph, page_id: str, view_mode: bool,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("view mode" if view_mode else "edit mode", parent)
        self._graph = graph
        self._page_id = page_id
        self._old = graph.page(page_id).view_mode
        self._new = bool(view_mode)

    def redo(self) -> None:
        self._graph.set_page_view_mode(self._page_id, self._new)

    def undo(self) -> None:
        self._graph.set_page_view_mode(self._page_id, self._old)


class SetPageFitToWindowCommand(QUndoCommand):
    """Turn a page's scale-to-window on or off. Saved with the project, so
    it goes through the undo stack like the lock beside it."""

    def __init__(self, graph: Graph, page_id: str, fit: bool,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("scale page to the window" if fit
                         else "stop scaling the page", parent)
        self._graph = graph
        self._page_id = page_id
        self._old = graph.page(page_id).fit_to_window
        self._new = bool(fit)

    def redo(self) -> None:
        self._graph.set_page_fit_to_window(self._page_id, self._new)

    def undo(self) -> None:
        self._graph.set_page_fit_to_window(self._page_id, self._old)


class SetOpenPageCommand(QUndoCommand):
    """Choose the page others see first (`Graph.open_page`), "" for none."""

    def __init__(self, graph: Graph, page_id: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("open on this page" if page_id
                         else "open on no page in particular", parent)
        self._graph = graph
        self._old, self._new = graph.open_page, page_id

    def redo(self) -> None:
        self._graph.set_open_page(self._new)

    def undo(self) -> None:
        self._graph.set_open_page(self._old)


class SetOpensAsAppCommand(QUndoCommand):
    """Whether others see only the pages (`Graph.opens_as_app`)."""

    def __init__(self, graph: Graph, on: bool,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("open as an app" if on else "open for editing",
                         parent)
        self._graph = graph
        self._old, self._new = graph.opens_as_app, bool(on)

    def redo(self) -> None:
        self._graph.set_opens_as_app(self._new)

    def undo(self) -> None:
        self._graph.set_opens_as_app(self._old)


class SetPageSetupCommand(QUndoCommand):
    """Replace a report page's page geometry.

    Both states are copied out of the model rather than referenced: the
    setup is a mutable dataclass, and an undo that handed back the same
    object the dialog had been editing would restore nothing.
    """

    def __init__(self, graph: Graph, page_id: str, setup,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("page setup", parent)
        self._graph = graph
        self._page_id = page_id
        self._old = graph.page(page_id).setup.copy()
        self._new = setup.copy()

    def redo(self) -> None:
        self._graph.set_page_setup(self._page_id, self._new)

    def undo(self) -> None:
        self._graph.set_page_setup(self._page_id, self._old)


class SetPageWebCommand(QUndoCommand):
    """Replace a report page's web settings (sidebar, top bar, width, the
    address). Copied both ways, like SetPageSetupCommand."""

    def __init__(self, graph: Graph, page_id: str, web,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("web settings", parent)
        self._graph = graph
        self._page_id = page_id
        self._old = graph.page(page_id).web.copy()
        self._new = web.copy()

    def redo(self) -> None:
        self._graph.set_page_web(self._page_id, self._new)

    def undo(self) -> None:
        self._graph.set_page_web(self._page_id, self._old)


class SetPagePreviewModeCommand(QUndoCommand):
    """Select the report preview target, saved with the page."""

    def __init__(self, graph: Graph, page_id: str, mode: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        mode = "web" if mode == "web" else "pages"
        super().__init__("web preview" if mode == "web"
                         else "pages preview", parent)
        self._graph = graph
        self._page_id = page_id
        self._old = graph.page(page_id).preview_mode
        self._new = mode

    def redo(self) -> None:
        self._graph.set_page_preview_mode(self._page_id, self._new)

    def undo(self) -> None:
        self._graph.set_page_preview_mode(self._page_id, self._old)

    def was(self) -> dict[tuple[str, str], Any]:
        return {(self._page_id, "preview_mode"): self._old}


class SetPagePreviewViewCommand(QUndoCommand):
    """How a report's paper is being looked at: the zoom, and whether the
    sheets lie side by side. Saved with the page, like its preview mode.

    A zoom arrives **a wheel notch at a time**, so consecutive zooms of the
    same page merge: spinning the wheel until the text is the size you want
    is one thing a person did, and it should undo in one step rather than
    eighteen. Toggling side-by-side is a single click, so it does not merge
    — which also stops it swallowing the zoom that came before it, the way
    it would if the whole command class merged on one id.

    Both halves are always written, and `redo`/`undo` restore the pair, so
    a zoom made after a flow toggle cannot undo into a state neither of
    them was ever in.
    """

    def __init__(self, graph: Graph, page_id: str, *,
                 zoom: Any = _KEEP, flow: Any = _KEEP, live: Any = _KEEP,
                 parent: Optional[QUndoCommand] = None) -> None:
        page = graph.page(page_id)
        if live is not _KEEP:
            label = "live preview" if live else "preview on request"
        elif flow is _KEEP:
            label = "zoom"
        else:
            label = ("pages side by side" if flow
                     else "pages in one column")
        super().__init__(label, parent)
        self._graph = graph
        self._page_id = page_id
        self._old = (page.preview_zoom, page.preview_flow,
                     page.preview_live)
        self._new = (page.preview_zoom if zoom is _KEEP else zoom,
                     page.preview_flow if flow is _KEEP else flow,
                     page.preview_live if live is _KEEP else live)
        # only zooms merge — a toggle is one click, one undo step
        self._merges = flow is _KEEP and live is _KEEP

    def id(self) -> int:
        return _ID_PAGE_ZOOM if self._merges else -1   # -1: Qt never merges

    def redo(self) -> None:
        self._apply(self._new)

    def undo(self) -> None:
        self._apply(self._old)

    def _apply(self, state) -> None:
        zoom, flow, live = state
        if self._page_id in self._graph.pages:
            self._graph.set_page_preview_view(self._page_id, zoom=zoom,
                                              flow=flow, live=live)

    def mergeWith(self, other: QUndoCommand) -> bool:
        if (not isinstance(other, SetPagePreviewViewCommand)
                or other._page_id != self._page_id):
            return False
        self._new = other._new
        return True

    def was(self) -> dict[tuple[str, str], Any]:
        return {(self._page_id, f"preview_{name}"): value
                for name, value in zip(("zoom", "flow", "live"), self._old)}

    def stand_alone(self) -> None:
        self._merges = False


class ReorderPagesCommand(QUndoCommand):
    def __init__(self, graph: Graph, order: list[str],
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("reorder pages", parent)
        self._graph = graph
        self._old = list(graph.pages)
        self._new = list(order)

    def redo(self) -> None:
        self._graph.reorder_pages(self._new)

    def undo(self) -> None:
        self._graph.reorder_pages(self._old)


class DuplicatePageCommand(QUndoCommand):
    def __init__(self, graph: Graph, page_id: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("duplicate page", parent)
        self._graph = graph
        self._page_id = page_id
        self._new_page: Optional[Page] = None

    def redo(self) -> None:
        if self._new_page is not None:
            # Already created; just ensure it's in the graph (redo may be called again after undo)
            if self._new_page.id not in self._graph.pages:
                self._graph.add_page(self._new_page)
            return
        src = self._graph.page(self._page_id)
        # one id per copied tile: page.tiles is keyed by it *and* it is stored
        # on the tile, and remove_tile looks the tile up by that key
        id_map = {tile_id: uuid.uuid4().hex for tile_id in src.tiles}
        new_tiles = {
            # z carried over: these bypass add_tile (they go straight into the
            # new Page), so without it the copy would lose the stacking the
            # original was arranged into
            id_map[tile_id]: Tile(id=id_map[tile_id], node_id=t.node_id,
                                  port=t.port, rect=t.rect, z=t.z,
                                  aspect=t.aspect, style=t.style.copy())
            for tile_id, t in src.tiles.items()
        }
        self._new_page = Page(
            id=uuid.uuid4().hex,
            title=f"{src.title} (copy)",
            kind=src.kind,
            body=src.body,
            custom_css=src.custom_css,
            frame=src.frame,
            tiles=new_tiles,
            color=src.color,
            # a copy lands straight after its original (the window moves it
            # there), so it belongs to the same section of the tab bar
            group=src.group,
            # the copy opens looking like the original, remapped to its tiles
            maximized_tile=id_map.get(src.maximized_tile),
            view_mode=src.view_mode,
            # copied, not shared: two pages pointing at one mutable setup
            # would mean editing either one changed both
            setup=src.setup.copy(),
            web=src.web.copy(),
            preview_mode=src.preview_mode,
            # the copy opens the way the original was being read
            preview_zoom=src.preview_zoom,
            preview_flow=src.preview_flow,
            background=src.background,
            tile_style=src.tile_style.copy(),
            unknown=copy.deepcopy(src.unknown),
        )
        self._graph.add_page(self._new_page)

    def undo(self) -> None:
        if self._new_page is not None and self._new_page.id in self._graph.pages:
            self._graph.remove_page(self._new_page.id)


class AddTileCommand(QUndoCommand):
    def __init__(self, graph: Graph, page_id: str, tile: Tile,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("add tile", parent)
        self._graph = graph
        self._page_id = page_id
        self._tile = tile

    def redo(self) -> None:
        self._graph.add_tile(self._page_id, self._tile)

    def undo(self) -> None:
        self._graph.remove_tile(self._page_id, self._tile.id)


class RemoveTileCommand(QUndoCommand):
    def __init__(self, graph: Graph, page_id: str, tile_id: str,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("remove tile", parent)
        self._graph = graph
        self._page_id = page_id
        self._tile_id = tile_id
        self._tile: Optional[Tile] = None

    def redo(self) -> None:
        self._tile = self._graph.remove_tile(self._page_id, self._tile_id)

    def undo(self) -> None:
        self._graph.add_tile(self._page_id, self._tile)


class MoveResizeTileCommand(QUndoCommand):
    """One drag of a tile (move or resize — both are just rect changes);
    consecutive rect changes of the same tile merge into one undo step."""

    def __init__(self, graph: Graph, page_id: str, tile_id: str,
                 old_rect: tuple, new_rect: tuple,
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("move tile", parent)
        self._graph = graph
        self._page_id = page_id
        self._tile_id = tile_id
        self._old = tuple(old_rect)
        self._new = tuple(new_rect)

    def id(self) -> int:
        return _ID_TILE_RECT

    def redo(self) -> None:
        self._graph.update_tile(self._page_id, self._tile_id, rect=self._new)

    def undo(self) -> None:
        self._graph.update_tile(self._page_id, self._tile_id, rect=self._old)

    def mergeWith(self, other: QUndoCommand) -> bool:
        if (not isinstance(other, MoveResizeTileCommand)
                or other._page_id != self._page_id
                or other._tile_id != self._tile_id):
            return False
        self._new = other._new
        return True


class SetTilePortCommand(QUndoCommand):
    """Which output of its step a tile shows."""

    def __init__(self, graph: Graph, page_id: str, tile_id: str,
                 port: Optional[str],
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__("show another output", parent)
        self._graph = graph
        self._page_id = page_id
        self._tile_id = tile_id
        self._old = graph.page(page_id).tiles[tile_id].port
        self._new = port

    def redo(self) -> None:
        self._graph.update_tile(self._page_id, self._tile_id, port=self._new)

    def undo(self) -> None:
        self._graph.update_tile(self._page_id, self._tile_id, port=self._old)


class SetTileShapeCommand(QUndoCommand):
    """Give tiles a shape, a size, or take a shape away — one undo step.

    `changes` holds one (tile_id, new_rect, new_aspect) per tile. What each
    tile was is read when the command is made, so undo restores its size
    and its shape together: the rect a shape produced means nothing
    without the shape that produced it. Never merges, unlike a drag —
    picking a shape and then dragging the tile are two things to undo.
    """

    def __init__(self, graph: Graph, page_id: str, changes: list,
                 text: str = "set tile shape",
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__(text, parent)
        self._graph = graph
        self._page_id = page_id
        tiles = graph.page(page_id).tiles
        self._new = [(tile_id, tuple(rect), aspect)
                     for tile_id, rect, aspect in changes]
        self._old = [(tile_id, tuple(tiles[tile_id].rect),
                      tiles[tile_id].aspect)
                     for tile_id, _, _ in changes]

    def redo(self) -> None:
        self._apply(self._new)

    def undo(self) -> None:
        self._apply(self._old)

    def _apply(self, states: list) -> None:
        for tile_id, rect, aspect in states:
            self._graph.update_tile(self._page_id, tile_id,
                                    rect=rect, aspect=aspect)


class SetPageLookCommand(QUndoCommand):
    """Change a dashboard page's background or the look its tiles share.

    `key` names what changed ("background", or a style field) so a run of
    edits to one setting — a spin box stepped five times — merges into one
    undo step, while a different setting starts a new one.
    """

    _KEEP = object()

    def __init__(self, graph: Graph, page_id: str, *, background: Any = _KEEP,
                 tile_style: Any = _KEEP, key: str = "",
                 text: str = "format page",
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__(text, parent)
        self._graph = graph
        self._page_id = page_id
        self._key = key
        page = graph.page(page_id)
        self._old = (page.background, page.tile_style.copy())
        self._new = (
            page.background if background is self._KEEP else background,
            page.tile_style.copy() if tile_style is self._KEEP
            else tile_style.copy())

    def id(self) -> int:
        return _ID_PAGE_LOOK

    def redo(self) -> None:
        self._apply(self._new)

    def undo(self) -> None:
        self._apply(self._old)

    def _apply(self, state: tuple) -> None:
        background, tile_style = state
        self._graph.set_page_look(self._page_id, background=background,
                                  tile_style=tile_style)

    def mergeWith(self, other: QUndoCommand) -> bool:
        if (not isinstance(other, SetPageLookCommand) or not self._key
                or other._page_id != self._page_id
                or other._key != self._key):
            return False
        self._new = other._new
        return True


class SetTileStylesCommand(QUndoCommand):
    """Give one or more tiles a new style — one undo step.

    `styles` maps tile id to the tile's whole new style; what each had is
    read when the command is made. Merges with the next edit of the same
    setting on the same tiles, like SetPageLookCommand.
    """

    def __init__(self, graph: Graph, page_id: str, styles: dict,
                 key: str = "", text: str = "format visual",
                 parent: Optional[QUndoCommand] = None) -> None:
        super().__init__(text, parent)
        self._graph = graph
        self._page_id = page_id
        self._key = key
        tiles = graph.page(page_id).tiles
        self._new = {tile_id: style.copy() for tile_id, style in styles.items()}
        self._old = {tile_id: tiles[tile_id].style.copy()
                     for tile_id in self._new}

    def id(self) -> int:
        return _ID_TILE_STYLE

    def redo(self) -> None:
        self._apply(self._new)

    def undo(self) -> None:
        self._apply(self._old)

    def _apply(self, styles: dict) -> None:
        page = self._graph.pages.get(self._page_id)
        for tile_id, style in styles.items():
            if page is not None and tile_id in page.tiles:
                self._graph.update_tile(self._page_id, tile_id, style=style)

    def mergeWith(self, other: QUndoCommand) -> bool:
        if (not isinstance(other, SetTileStylesCommand) or not self._key
                or other._page_id != self._page_id
                or other._key != self._key
                or set(other._new) != set(self._new)):
            return False
        self._new = other._new
        return True
