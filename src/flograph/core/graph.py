"""The graph model: nodes, connections, frames, and every invariant-preserving
mutation. Pure Python, no Qt. The UI mutates the graph exclusively through
QUndoCommands that call these methods; the scene and engine react to
`graph.events`.
"""
from __future__ import annotations

import re
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence

from . import links, reportlinks, varlinks
from .datatypes import PortType, can_connect
from .events import GraphEvents
from .layers import next_z, order_of
from .node import NodeInstance, NodeStatus, NodeSpec
from .page_setup import PageSetup
from .web_layout import WebSettings
from .tile_style import TileStyle, clean_background
from .ports import PortDirection, PortSpec, is_flow


class GraphError(Exception):
    pass


@dataclass(frozen=True)
class Connection:
    id: str
    src_node: str
    src_port: str
    dst_node: str
    dst_port: str


@dataclass(frozen=True)
class _EdgeIndex:
    """Three views of the same edge set, so the topology reads below are
    dictionary lookups rather than scans of every wire in the graph.

    Built by `Graph._edges()`; every field keeps the iteration order of
    `_iter_edges` — wires first, then derived links — because callers rely
    on it (`input_connection` returns the first match, and a real wire has
    to win over a link on the same port).
    """
    by_input: dict[tuple[str, str], Connection]
    into: dict[str, list[Connection]]
    out_of: dict[str, list[Connection]]


@dataclass
class FramePort:
    """One declared port on a frame that has become a model canvas (G13).

    A name on the box, and the port of an inner node it stands for. A wire
    to the box is a real wire to that node — the pin only decides where it
    is drawn — so nothing downstream of here (the engine, a run, a save)
    learns about boxes at all.
    """
    name: str
    node_id: str
    port: str
    side: str = "input"          # "input" | "output", as seen from outside


@dataclass
class Frame:
    id: str
    title: str = "Frame"
    rect: tuple[float, float, float, float] = (0.0, 0.0, 300.0, 200.0)
    color: str = "#33415c"
    # The canvas it sits on (G12), "" for the model canvas. A frame holds
    # what is inside it *on its own canvas*: two canvases share one
    # coordinate space, so without this a frame would claim nodes it has
    # never been on the same tab as.
    canvas: str = ""
    # A frame turned into a model canvas (G13) keeps the id of the canvas
    # its contents moved to, and draws as a node-like box on the canvas it
    # sits on. "" is an ordinary frame — a region on the canvas, behaving
    # exactly as frames always have.
    #
    # Nothing else changes: the contents are nodes on another canvas, which
    # the canvas filter already hides here, and the wires that reach them
    # are the same wires. `ports` is what the box shows for them — declared,
    # named and ordered, rather than derived from whatever happens to cross.
    own_canvas: str = ""
    ports: tuple[FramePort, ...] = ()
    z: Optional[int] = None   # stacking order among frames; see core.layers
    # The two run flags a frame carries on behalf of whatever is inside it,
    # with the same meanings they have on a node: `active=False` takes the
    # block out of every run, `manual=True` takes it out of every run that
    # did not name it.
    #
    # State on the frame, not a bulk edit of the nodes that happened to be
    # inside when it was set — which is the difference between a frame that
    # *is* held back and one that once held back some nodes. A node dragged
    # in afterwards is held too, a node dragged out stops being held, and
    # nothing has to be written to either of them for that to be true.
    #
    # Which nodes a frame holds is still the canvas's containment rule
    # rather than anything stored here (see MainWindow._nodes_of): frames
    # do not own their contents, they sit behind them.
    active: bool = True
    manual: bool = False
    # Drawn as a single node-sized square instead of a region, with its
    # contents hidden and the wires crossing its boundary re-routed to pins
    # on the box.
    #
    # `rect` is always the geometry the frame actually occupies, so while
    # collapsed it *is* the small box — the frame claims no canvas it isn't
    # drawing. An earlier version kept the full rect throughout and only
    # drew small, which meant a folded frame dragged around an invisible
    # 300x200 footprint: it absorbed whatever it was dropped on the next
    # time it folded, and carried unrelated nodes along when moved.
    collapsed: bool = False
    #: Size to restore on expand. None until the frame has been collapsed.
    expanded_size: Optional[tuple[float, float]] = None
    #: Who the frame owns while collapsed. Captured when it folds, because
    #: the region it would otherwise be derived from is not on the canvas to
    #: be read — and being real state rather than a recomputation is what
    #: makes undo give back exactly the membership it took away.
    members: tuple[str, ...] = ()
    member_frames: tuple[str, ...] = ()
    # Where this frame came from, when it was inserted from the user library
    # (see core.user_frames). `source` is the library frame's id and
    # `source_fingerprint` the hash of the payload it was stamped from, so a
    # copy that nobody has edited can still be recognised and updated later.
    # `source_id` is what the file goes by when it is renamed or moved, and
    # `source_mark` the hash of the copy as it was put in, switches and
    # colours included. Both are empty in a copy from before they were kept.
    source: str = ""
    source_fingerprint: str = ""
    source_id: str = ""
    source_mark: str = ""


@dataclass
class Shape:
    """A free-floating drawing on the model canvas — a rectangle, ellipse,
    diamond, triangle, line, arrow or text label.

    Not a node and not a frame: it has no spec, no ports, no run flags, and
    the engine, scheduler and headless runner never see it. It is graph
    state only so that it saves with the project and rides the undo stack.
    Shapes always draw behind the nodes (above the frame backdrop) — a
    background box, a label, an arrow read in the gaps — and stack among
    themselves by `z` (see `ui/canvas/stacking.py`).

    `rect` is always a normalised bounding box (positive width/height). For
    `line` / `arrow` the two endpoints are that box's diagonal — top-left to
    bottom-right, or bottom-left to top-right when `flip` is True — so a
    connector can point any direction while `rect` stays a plain bbox.

    Empty colour strings mean "the theme's default", resolved in the scene
    item, so a saved file carries no theme assumption.
    """
    id: str
    kind: str = "rect"   # rect|rounded|ellipse|diamond|triangle|line|arrow|text
    rect: tuple[float, float, float, float] = (0.0, 0.0, 160.0, 110.0)
    canvas: str = ""     # the canvas it is drawn on (G12), "" = the model one
    z: Optional[int] = None   # stacking order among shapes; see core.layers
    hidden: bool = False      # kept in the graph, not painted (Selection pane)
    stroke: str = ""          # outline colour; "" = theme default
    fill: str = ""            # "" = no fill
    stroke_width: float = 2.0
    dashed: bool = False
    text: str = ""            # centred label (box kinds and `text`)
    text_color: str = ""      # "" = theme default
    font_size: float = 0.0    # 0 = default
    flip: bool = False        # line/arrow: use the other diagonal


@dataclass
class Tile:
    """A dashboard tile: a placed view of one node's output on a Page.

    `node_id` may dangle (the node was deleted, or the file references a
    node that no longer loads) — the UI shows a placeholder rather than the
    graph rejecting the tile, which keeps undo orderings and old files safe.
    """
    id: str
    node_id: str
    port: Optional[str] = None  # output port to render; None for action buttons
    rect: tuple[float, float, float, float] = (0.0, 0.0, 420.0, 320.0)
    z: Optional[int] = None   # stacking order on its page; see core.layers
    # The shape this tile keeps, as width / height (see core.aspect), or
    # None for any shape. Stated from the tile's Shape menu, and kept by a
    # resize drag, so a 16:9 chart stays 16:9 however big it is made.
    aspect: Optional[float] = None
    # How this tile looks where it differs from its page: frame, corners,
    # fill, padding, shadow, title. Empty means "as the page says" — see
    # core.tile_style.
    style: TileStyle = field(default_factory=TileStyle)


@dataclass
class Page:
    """A page in the project: a dashboard (an infinite canvas of tiles) or a
    report (a markdown document that embeds node outputs by name).

    One dataclass for both because everything else about a page — title,
    colour, tab order, duplication, undo — is identical, and `kind` is what
    the window switches on to build the right widget. A report ignores
    `tiles`/`maximized_tile`; a dashboard ignores `body`. Files written
    before reports existed have no `kind` and load as dashboards.

    A third kind, "canvas" (G12), is another tab onto the model canvas, at
    a zoom and place of its own: the whole canvas (+ ▸ Model canvas), or
    one frame of it with the rest of the flow out of view (a frame's Open in
    New Tab), whose id it keeps in `frame`. It holds nothing else — no
    tiles, no body. It is a way of looking at the flow for whoever builds
    it, so the things that list pages for someone *reading* a dashboard
    (Page Links, Go to page) leave it out.
    """
    id: str
    title: str = "Page"
    kind: str = "dashboard"       # "dashboard" | "report" | "canvas"
    body: str = ""                # report pages: the markdown source
    custom_css: str = ""           # report pages: browser-preview stylesheet
    # canvas pages: the id of the frame the tab is fenced to, "" for the
    # whole canvas. May dangle (the frame was deleted) exactly like
    # Tile.node_id — the tab then says so.
    frame: str = ""
    tiles: dict[str, Tile] = field(default_factory=dict)
    color: Optional[str] = None   # None = the theme's default tab colour
    # The section of the tab bar this page sits in (AB4), "" for none. Just
    # a name: a group exists while some page carries it, so there is no
    # list of groups to keep in step. Pages of one group are kept next to
    # each other in tab order by whoever changes it (see core.page_nav).
    group: str = ""
    # The tile shown maximized over the whole page, or None for the normal
    # layout. Saved with the project so a dashboard travels the way it was
    # laid out. May dangle (the tile was deleted) exactly like Tile.node_id
    # does — the UI ignores an id it can't resolve.
    maximized_tile: Optional[str] = None
    # Presentation mode. False = edit: a dashboard shows its visuals panel
    # and its tiles move and resize; a report shows its markdown source
    # beside the preview. True = view: the chrome for *arranging* the page
    # goes away and what is left is the page itself. Contents stay live
    # either way — a slicer still filters, a table still takes typing — so
    # this locks the layout, it does not make the page read-only.
    # Saved with the project, so a page handed over in view mode opens that
    # way for whoever opens it next.
    view_mode: bool = False
    # Scale the whole page to whatever window it lands in: the view zooms on
    # every resize so the same tiles stay framed, instead of a bigger window
    # simply revealing more empty canvas around them. Independent of
    # view_mode — a page being built can scale too — and saved with the
    # project, because "this dashboard fills the screen it is opened on" is a
    # property of the dashboard, not of the machine reading it.
    fit_to_window: bool = False
    # Report pages: how the document sits on the page — size, orientation,
    # margins, cover, running headers and footers. A dashboard ignores it.
    # Its defaults reproduce what reports did before it existed, so a page
    # nobody has set up behaves exactly as before.
    setup: PageSetup = field(default_factory=PageSetup)
    # Report pages: the preview target. Pages is the PDF-faithful view;
    # web is the continuously scrolling browser view. A report page made in
    # the window opens on web (MainWindow._add_page) — most reports are read
    # on a screen before they are printed; "pages" stays the model's and
    # the file's default, so a page saved without one reads as it did.
    preview_mode: str = "pages"
    # Report pages: how the paper is being looked at — an explicit zoom
    # (None fits a sheet to the pane) and whether the sheets lie left to
    # right and wrap rather than stacking in one column.
    #
    # Saved with the page for the reason fit_to_window is saved: how a
    # finished report is meant to be *read* is a property of the report,
    # not of the machine opening it. It matters more here than there,
    # because locking a report takes its whole toolbar away — so a page
    # that did not remember this could never be set up to open two-up at
    # all, only left that way until it was next closed.
    preview_zoom: Optional[float] = None
    preview_flow: bool = False
    # Report pages: whether the preview follows the editor as you type
    # (live) or waits to be asked — Update preview, Ctrl+Enter. A page big
    # enough that every keystroke waits on a re-render is set to wait; the
    # flow running still refreshes it. Saved with the page: it is the page
    # that is big, not the machine.
    preview_live: bool = True
    # Report pages: the web version's shape — a sidebar of the headings, a
    # bar across the top, how wide the text runs, whether the address keeps
    # what is open (core.web_layout). The PDF ignores it.
    web: WebSettings = field(default_factory=WebSettings)
    # Dashboard pages: the colour behind the tiles ("#rrggbb"), None for the
    # theme's canvas, and the look every tile on the page takes unless it
    # says otherwise. A report ignores both.
    background: Optional[str] = None
    tile_style: TileStyle = field(default_factory=TileStyle)
    # What the file says of this page that this flograph doesn't know, from a
    # newer one: kept as it is, and written back.
    unknown: dict = field(default_factory=dict)


#: `update_tile`'s "leave it as it is", for the one argument where None is
#: itself a value worth setting: a tile's aspect, where None means any shape.
_KEEP = object()


class Graph:
    def __init__(self) -> None:
        self.nodes: dict[str, NodeInstance] = {}
        self.connections: dict[str, Connection] = {}
        # Derived Goto/From links, never serialized and never user-editable
        # directly: see core.links and _refresh_links. Topology reads union
        # them with `connections`; persistence and wire-drawing don't.
        self.links: dict[str, Connection] = {}
        # Derived `${name}` variable edges — same deal as `links` above, and
        # derived by the same kind of pure function (see core.varlinks). The
        # one difference: a variable edge carries no value to a port, so its
        # `dst_port` is empty and `_edges` keeps it out of the by-input
        # index. It exists only to say "this node depends on that one".
        self.var_links: dict[str, Connection] = {}
        # Derived report edges: every node a report page embeds, into each
        # node that renders that page (Save Report). Portless like
        # `var_links`; see core.reportlinks.
        self.report_links: dict[str, Connection] = {}
        self.frames: dict[str, Frame] = {}
        self.shapes: dict[str, Shape] = {}
        self.pages: dict[str, Page] = {}
        # A colour of its own for a section of the tab bar (AB4), by group
        # name. Kept apart from the pages' colours, which it never touches; a
        # group without one borrows its first coloured page's. May hold a
        # group no page is in any more (an undo can bring the pages back) —
        # only the ones in use are saved.
        self.page_group_colors: dict[str, str] = {}
        # How the tab bar and the canvas tabs were left: which sections are
        # folded away, whether the Model tab's canvases are, and where each
        # canvas tab was looking (0.1.15 #3 and #4).
        #
        # In the file, so a project opens the way it was left for whoever
        # opens it — the same reasoning as `view_mode` and `fit_to_window`,
        # which are also about how a page presents itself rather than what
        # it holds. Not on the undo stack and not a `page_changed`: folding
        # a section or panning a canvas must not mark the project modified,
        # or tidying the bar would ask you to save. The window writes these
        # as it saves and reads them as it opens (`_capture_view_state` /
        # `_restore_view_state`), so they persist with a save you were
        # making anyway and are simply not kept by one you don't make.
        #
        # A fold belongs to the *section*, like its colour does — a flag on
        # each page could disagree with the others and leave "is this group
        # folded?" with no answer. May name a group no page is in any more,
        # for the same reason `page_group_colors` may; only groups in use
        # are saved.
        self.folded_page_groups: set[str] = set()
        self.canvases_folded: bool = False
        #: page id -> (zoom, centre x, centre y). "" is the model canvas,
        #: which is a tab without a Page of its own.
        self.canvas_views: dict[str, tuple[float, float, float]] = {}
        # Where this project's secrets live, for `${env:NAME}`. A *path*,
        # relative to the project file where it can be — never the values,
        # which must not enter a file that gets emailed around. Empty means
        # the per-user default (see core.dotenv.resolve_path).
        self.env_path: str = ""
        # The secrets themselves, loaded from that file. Runtime-only and
        # never serialized; whoever knows the project's location fills it
        # (the main window on open, the env dialog on save, the headless
        # runner on load), which keeps the engine from needing to know where
        # anything is on disk.
        self.env: dict[str, str] = {}
        #: {secret: its name} for those `env` held earlier on. Runtime only:
        #: see engine.cache_persistence.KeepOut
        self.secrets_seen: dict[str, str] = {}
        # Just the keys the *file* declares. `env` also carries the whole
        # process environment as a fallback, which is right for resolving a
        # reference and wrong for offering one: a completion list holding
        # PATH, HOME and everything else the shell exported would be useless.
        self.env_keys: list[str] = []
        #: The variables whose value is a cell of a table in this run, where a
        #: flow is run once for each row. Runtime only: see varlinks.fill_path
        self.row_variables: frozenset[str] = frozenset()
        # Which way round this flow reads a date like 03/04/2026: "day"
        # (3 April) or "month" (4 March), the same in every step of it. ""
        # is a flow that does not say, saved before there was a choice;
        # whoever opens or runs it gives it this PC's (engine.date_order).
        # See core.dates.
        self.date_order: str = ""
        # What the Flo Assistant may see of this flow's data — its level and
        # the per-column Hidden / Name only / Name and values rules, as
        # `core.ai_disclosure.Privacy.to_dict()`. In the file on purpose: a
        # flow handed to someone keeps its rules. Empty = defaults.
        self.ai_privacy: dict = {}
        # The page others see first, by id, "" for none chosen. May dangle,
        # as Tile.node_id may: the page was deleted.
        self.open_page: str = ""
        # Whether the flow opens on its pages alone, for whoever is to read
        # and refresh it rather than change it (ui/app_view.py).
        self.opens_as_app: bool = False
        # The folders the flow stood in when it was saved, newest first, where
        # a path in it begins with one: see places.py.
        self.saved_in: list[str] = []
        # The folder that names without one start from, for every step alike:
        # "" for the flow's own, None if the file doesn't say, being from
        # before (places.Start).
        self.starts_from: Optional[str] = ""
        # Where it stands on this PC, a places.Place. Runtime only. None for
        # a flow that no file holds, and paths are then taken as they are.
        self.place: Optional[Any] = None
        # The flograph its file was written by. Never written: a save puts in
        # its own.
        self.made_with: str = ""
        # What the file says of the flow that this flograph doesn't know, from
        # a newer one: kept as it is, and written back.
        self.unknown: dict = {}
        # Wires the file held that no longer fit the nodes they join — a
        # builtin's port renamed since it was saved, a node id the file does
        # not contain — one line each, for whoever opened it to be told.
        # Filled by `graph_from_dict` only; runtime-only, never serialized,
        # and a save simply does not write the wires that were left off.
        self.dropped_connections: list[str] = []
        # The canvases that nothing in the file led to, which have been given
        # a tab (core.boxes). Filled and kept as the line above is.
        self.recovered_canvases: list[str] = []
        # What the Flo Assistant has proposed and the user has not yet kept
        # or discarded: nodes it added, which don't run until kept
        # (engine.scheduler.RunFlags), and existing nodes it changed. Shown
        # on the canvas, never saved — a proposal saved with the file has
        # simply been kept.
        self.proposed_new: set[str] = set()
        # Which nodes each switched-off or held frame reaches, as
        # `{frame_id: [node_id, ...]}`. The canvas decides that (frames do
        # not own their contents) and refreshes this as it saves; the file
        # carries it so that `flograph run`, which has no canvas, holds back
        # the same nodes (flograph issue #145). Derived, never edited.
        self.frame_holds: dict[str, list[str]] = {}
        self.proposed_changed: set[str] = set()
        self.events = GraphEvents()
        # Lookup tables over the edge set, rebuilt on demand rather than
        # patched at each mutation: there are only three places edges change
        # and hundreds that read them, so a whole rebuild costs nothing
        # amortised and cannot drift out of step with the dicts above the way
        # an incrementally-maintained index can. None means "stale".
        self._edge_index: Optional[_EdgeIndex] = None

    # ---------------------------------------------------------------- nodes

    def node(self, node_id: str) -> NodeInstance:
        try:
            return self.nodes[node_id]
        except KeyError:
            raise GraphError(f"no node with id {node_id!r}") from None

    def add_node(self, node: NodeInstance) -> NodeInstance:
        if node.id in self.nodes:
            raise GraphError(f"node id {node.id!r} already in graph")
        if node.z is None:
            node.z = next_z(self.nodes.values())
        self.nodes[node.id] = node
        self.events.node_added.emit(node)
        self._refresh_links()
        return node

    def remove_node(self, node_id: str) -> tuple[NodeInstance, list[Connection]]:
        """Remove a node and every connection touching it.

        Returns (node, removed_connections) so an undo command can restore
        both.
        """
        node = self.node(node_id)
        removed = [
            c for c in self.connections.values()
            if node_id in (c.src_node, c.dst_node)
        ]
        for conn in removed:
            # the node going away keeps its grown ports: undo puts it back
            # with its wires, and they must find the ports they left
            self.disconnect(conn.id, shrink=conn.dst_node != node_id)
        del self.nodes[node_id]
        node.lost = ()      # that was its result's, which goes with it
        proposed = node_id in self.proposed_new or node_id in self.proposed_changed
        self.proposed_new.discard(node_id)
        self.proposed_changed.discard(node_id)
        self.events.node_removed.emit(node_id)
        if proposed:
            self.events.proposed_changed.emit()
        self._refresh_links()
        return node, removed

    def propose(self, new=(), changed=()) -> None:
        """Mark nodes as part of the Flo Assistant's pending proposal: `new`
        ones it added (held from running), `changed` ones it altered. A
        node it added and then changed stays new."""
        new = {n for n in new if n in self.nodes} - self.proposed_new
        changed = ({n for n in changed if n in self.nodes}
                   - self.proposed_new - new - self.proposed_changed)
        if not new and not changed:
            return
        self.proposed_new |= new
        self.proposed_changed -= new
        self.proposed_changed |= changed
        self.events.proposed_changed.emit()

    def clear_proposed(self) -> None:
        """The proposal was kept or discarded: every node is ordinary again."""
        if not self.proposed_new and not self.proposed_changed:
            return
        self.proposed_new = set()
        self.proposed_changed = set()
        self.events.proposed_changed.emit()

    def move_node(self, node_id: str, pos: tuple[float, float]) -> None:
        node = self.node(node_id)
        node.pos = (float(pos[0]), float(pos[1]))
        self.events.node_moved.emit(node_id, node.pos)

    def set_item_canvas(self, kind: str, item_id: str, canvas: str) -> None:
        """Move a node, frame or shape to another canvas (G12/G13).

        The item keeps its position — canvases share one coordinate space —
        so this is only about which canvas draws it. Everything else about
        it, wires included, is untouched.
        """
        table = {"node": self.nodes, "frame": self.frames,
                 "shape": self.shapes}.get(kind)
        if table is None:
            raise GraphError(f"unknown item kind {kind!r}")
        item = table.get(item_id)
        if item is None:
            raise GraphError(f"no {kind} with id {item_id!r}")
        item.canvas = str(canvas or "")
        self.events.item_canvas_changed.emit(kind, item_id)

    def set_label(self, node_id: str, label: Optional[str]) -> None:
        node = self.node(node_id)
        node.label_override = label or None
        self.events.label_changed.emit(node_id)
        if reportlinks.readers(self):
            # a report embeds by label, so a rename can move its edges
            self._refresh_links()

    def set_description(self, node_id: str, description: str) -> None:
        node = self.node(node_id)
        node.description = description
        self.events.description_changed.emit(node_id)

    def set_active(self, node_id: str, active: bool) -> None:
        """Include this node in runs, or skip it and everything below it."""
        node = self.node(node_id)
        node.active = active
        self.events.active_changed.emit(node_id, active)

    def set_manual(self, node_id: str, manual: bool) -> None:
        """Run this node only when a run names it, or put it back in every
        run.

        No dirtying either way, unlike set_frozen. Releasing a pin is a
        request for the expensive thing to happen again and has to leave
        something for the next run to do; taking a node off manual is only a
        statement about future runs, and dirtying it here would re-run a step
        the user had just said they wanted control of.
        """
        node = self.node(node_id)
        node.manual = manual
        self.events.manual_changed.emit(node_id, manual)

    def set_frozen(self, node_id: str, frozen: bool,
                   fingerprint: Optional[str] = None) -> None:
        """Pin this node's output, or release it.

        `fingerprint` is what the node's params and inputs hashed to at this
        moment; it is stored so a pin can later be told from one the graph
        has moved on from. The caller supplies it because computing it needs
        the engine's hashing, which core does not import.
        """
        node = self.node(node_id)
        node.frozen = frozen
        node.frozen_fingerprint = fingerprint if frozen else None
        self.events.frozen_changed.emit(node_id, frozen)
        if not frozen:
            # Releasing a pin is how you ask for the expensive thing to
            # happen again, so the node has to be dirty afterwards or the
            # next run would find nothing to do and quietly change nothing.
            # Harmless on the way back: re-freezing pins the cached value
            # again and dirtiness stops mattering.
            self.mark_dirty(node_id)

    def set_bypassed(self, node_id: str, bypassed: bool) -> None:
        """Skip this node and hand its inputs straight on, or put it back.

        Dirties the node and everything below it both ways: what those nodes
        last ran on is exactly what a bypass changes, and a switch that left
        them clean would have the next run do nothing at all.
        """
        node = self.node(node_id)
        if node.bypassed == bypassed:
            return
        node.bypassed = bypassed
        self.events.bypassed_changed.emit(node_id, bypassed)
        self.mark_dirty(node_id)

    def set_drop_output(self, node_id: str, drop: bool) -> None:
        """Drop this node's output once it has been read, or hold on to it.

        No dirtying either way: nothing the node produces changes. Turning
        it on lets the engine drop a value already held (unless a run is
        still using it); turning it off does not bring one back — the
        next run that wants it runs the node (see engine.build_plan).
        """
        node = self.node(node_id)
        if node.drop_output == drop:
            return
        node.drop_output = drop
        self.events.drop_output_changed.emit(node_id, drop)

    def set_released(self, node_id: str, released: bool) -> None:
        """The engine's note that this node's value was dropped (or is held
        again). Runtime only."""
        node = self.node(node_id)
        if node.released == released:
            return
        node.released = released
        self.events.released_changed.emit(node_id, released)

    def set_lost(self, node_id: str, lines: Iterable[str]) -> None:
        """What this node's result leaves out, as the step said it. Runtime
        state, not undoable: it belongs to the result."""
        node = self.node(node_id)
        lines = tuple(lines)
        if node.lost != lines:
            node.lost = lines
            self.events.lost_changed.emit(node_id, lines)

    def set_locked(self, node_id: str, locked: bool) -> None:
        """Freeze this node's params, code and position against editing."""
        node = self.node(node_id)
        node.locked = locked
        self.events.locked_changed.emit(node_id, locked)

    def set_exclusive(self, node_id: str, exclusive: Optional[bool]) -> None:
        """Run this node on its own, or alongside others; None hands it back
        to whatever its script declares.

        No event: nothing on the canvas is drawn from this, and the menu that
        offers it reads the value when it opens. A signal would exist only to
        be ignored.
        """
        self.node(node_id).exclusive_override = exclusive

    def set_preview_enabled(self, node_id: str, enabled: bool) -> None:
        node = self.node(node_id)
        node.canvas_preview_enabled = enabled
        self.events.preview_enabled_changed.emit(node_id, enabled)

    def set_port_labels(self, node_id: str,
                        shown: Optional[bool]) -> None:
        """Show/hide this node's floating port names. None hands the node
        back to the canvas-wide preference."""
        node = self.node(node_id)
        node.port_labels = shown
        self.events.port_labels_changed.emit(node_id)

    def set_flow_pins(self, node_id: str, shown: Optional[bool]) -> None:
        """Show/hide this node's two flow pins. None hands the node back to
        the canvas-wide preference."""
        node = self.node(node_id)
        node.flow_pins = shown
        self.events.flow_pins_changed.emit(node_id)

    def set_ports_collapsed(self, node_id: str, collapsed: bool) -> None:
        """Gather this node's pins into the header, or fan them back out."""
        node = self.node(node_id)
        node.ports_collapsed = collapsed
        self.events.ports_collapsed_changed.emit(node_id)

    def set_compact_view(self, node_id: str,
                         compact: Optional[bool]) -> None:
        """Draw this node as the compact square or the wide box. None hands
        the node back to the canvas-wide preference."""
        node = self.node(node_id)
        node.compact_view = compact
        self.events.compact_view_changed.emit(node_id)

    def set_color(self, node_id: str, color: Optional[str]) -> None:
        node = self.node(node_id)
        node.color = color or None
        self.events.color_changed.emit(node_id)

    def set_mark(self, node_id: str, mark: str, mark_text: str,
                 mark_image: str = "") -> None:
        """What a compact node draws in its square. All three empty hands the
        node back to its category's default mark. Set together because they
        are one choice with four states, not three independent settings."""
        node = self.node(node_id)
        node.mark = mark or ""
        node.mark_text = mark_text or ""
        node.mark_image = mark_image or ""
        self.events.mark_changed.emit(node_id)

    def set_param(self, node_id: str, name: str, value: Any) -> None:
        node = self.node(node_id)
        spec = node.spec.param(name)
        if spec is None:
            raise GraphError(f"node {node.label!r} has no param {name!r}")
        previous = node.params.get(name)
        node.params[name] = value
        self.events.param_changed.emit(node_id, name, value)
        if name == links.SOURCE_PARAM and links.is_from(node):
            self._refresh_links()   # marks the Froms it moved dirty itself
        elif (self._may_change_var_links(node, spec, previous, value)
              or (reportlinks.is_reader(node)
                  and name == node.spec.reads_report)
              or (name == "text"
                  and reportlinks.moves_edges(self, node, previous))):
            # An edit that adds or removes a `${name}` changes the derived
            # edge set, so it has to be re-derived — but only then. The
            # guard keeps every ordinary param edit off the scan, which is
            # every param edit anyone makes.
            self._refresh_links()
        if name == links.NAME_PARAM and links.is_link_node(node):
            return  # renaming a link is cosmetic: don't invalidate its subtree
        if spec.cosmetic:
            # declared presentation-only, so the cached output is still
            # correct — dirtying would re-run the node (and everything
            # downstream) to produce exactly what it already produced
            return
        if spec.presentation and spec.only_presentation_changed(previous,
                                                                 value):
            return      # only how it looks changed (a Table's frozen pane)
        self.mark_dirty(node_id)

    def set_code(self, node_id: str, source: str) -> list[Connection]:
        """Apply new code to a node: re-parse its spec, drop connections whose
        ports vanished or became incompatible.

        Raises NodeScriptError if the source doesn't satisfy the contract.
        Returns the dropped connections (for undo).
        """
        from .script import parse_spec  # local import: avoid cycle

        node = self.node(node_id)
        new_spec = parse_spec(source, node.spec.type_id, builtin=False)
        return self.apply_spec(node_id, source, new_spec)

    def apply_spec(self, node_id: str, code_override: Optional[str],
                   spec: NodeSpec) -> list[Connection]:
        """Swap a node's spec (fork or reset-to-library), dropping connections
        the new port set can't carry. Returns the dropped connections."""
        node = self.node(node_id)
        node.code_override = code_override
        node.spec = spec
        # the freshly parsed spec knows nothing of ports this instance grew;
        # put them back before judging connections, so wires into grown
        # ports survive a fork (and are dropped only if the forked code
        # genuinely broke them, e.g. changed the port type)
        if node.extra_inputs:
            node.adopt_extra_inputs(node.extra_inputs)
        # keep param values that still exist; adopt defaults for new ones
        node.params = {**spec.default_params(),
                       **{k: v for k, v in node.params.items() if spec.param(k)}}
        removed = [c for c in self._connections_of(node_id)
                   if not self._still_valid(c)]
        for conn in removed:
            self.disconnect(conn.id)
        self.events.code_changed.emit(node_id)
        self._refresh_links()  # editing a node's code can add/remove its card
        self.mark_dirty(node_id)
        return removed

    def restore_spec(self, node_id: str, code_override: Optional[str], spec: NodeSpec) -> None:
        """Low-level: put back a previous spec/override pair (undo of set_code
        or 'reset to library'). Caller restores dropped connections itself."""
        node = self.node(node_id)
        node.code_override = code_override
        node.spec = spec
        if node.extra_inputs:
            node.adopt_extra_inputs(node.extra_inputs)
        node.params = {**spec.default_params(),
                       **{k: v for k, v in node.params.items() if spec.param(k)}}
        self.events.code_changed.emit(node_id)
        self._refresh_links()
        self.mark_dirty(node_id)

    # ---------------------------------------------------------------- links

    def _refresh_links(self) -> None:
        """Re-derive both derived edge sets — Goto/From links and `${name}`
        variable edges — and adopt them.

        Rebuilt whole, never patched — a From can exist before the Goto it
        reads (the load path adds nodes in file order), and so can a node
        referencing a variable. Goto/From first: variable-edge loop
        rejection tests candidates against the links as well as the wires,
        so those have to be settled before it runs.

        Every caller of this method gets both sets for free, which is why it
        keeps the old name — the six sites that call it are unchanged.
        """
        self._adopt_edges("links", links.resolve_links(self))
        self._adopt_edges("var_links", varlinks.resolve_var_links(self))
        self._adopt_edges("report_links",
                          reportlinks.resolve_report_links(self))

    def _adopt_edges(self, attr: str, resolved: dict[str, Connection]) -> None:
        """Swap in a freshly derived edge set, dirtying whoever it moved
        under. A node whose incoming derived edge appeared or vanished is
        marked dirty here: its inputs changed without its own params
        changing, so nothing else would."""
        current: dict[str, Connection] = getattr(self, attr)
        if resolved == current:
            return
        moved = {
            (resolved.get(key) or current[key]).dst_node
            for key in set(resolved) | set(current)
            if resolved.get(key) != current.get(key)
        }
        setattr(self, attr, resolved)
        self._invalidate_edges()
        self.events.links_changed.emit()
        for node_id in sorted(moved):
            if node_id in self.nodes:
                self.mark_dirty(node_id)

    # --------------------------------------------------------- date order

    def set_date_order(self, order: str) -> None:
        """Read this flow's dates "day" or "month" first. Which results that
        makes out of date is for the engine to say: each one's record tells
        whether it went by the order (`flograph.sources`)."""
        order = order if order in ("day", "month") else ""
        if order != self.date_order:
            self.date_order = order
            self.events.date_order_changed.emit(order)

    def set_starts_from(self, folder: Optional[str]) -> None:
        """Have names without a folder start from this one, "" for the flow's
        own."""
        from ..places import by_name, place_of
        self.starts_from = folder
        self.place = place_of(self, self.place and self.place.flow)
        for node_id in by_name(self):
            self.mark_dirty(node_id)
        self.events.starts_from_changed.emit()

    # ------------------------------------------------------------ secrets

    def set_env_path(self, path: str) -> None:
        """Point the project at a different .env file."""
        self.env_path = str(path or "")
        self._dirty_env_readers()

    def set_env(self, values: dict[str, str],
                file_keys: Optional[Iterable[str]] = None) -> None:
        """Adopt freshly loaded secrets. Runtime state, not undoable: it
        mirrors a file on disk, and undo cannot put that back.

        `file_keys` names the subset that came from the .env file itself;
        it defaults to all of them, which is what a caller passing only the
        file's contents means.
        """
        if self.env and self.env != dict(values):
            from .. import secrets
            self.secrets_seen.update(secrets.named(self))
        self.env = dict(values)
        self.env_keys = sorted(self.env if file_keys is None else file_keys)
        self._dirty_env_readers()

    def _dirty_env_readers(self) -> None:
        """Re-run whatever reads a secret. Nothing else can notice: a
        `${env:NAME}` creates no edge — there is no node to depend on — so
        the usual invalidation has nothing to follow.
        """
        for node_id, node in self.nodes.items():
            if varlinks.uses_env(node):
                self.mark_dirty(node_id)

    @staticmethod
    def _may_change_var_links(node, spec, previous: Any, value: Any) -> bool:
        """Could this param edit have changed the variable-edge set?

        Two ways: the edit renamed or removed a variable somebody reads
        (a Variables node's assignments), or it added/removed a `${name}`
        reference. Everything else — and it is the overwhelming majority of
        param edits — skips the re-derivation entirely.
        """
        if varlinks.is_vars(node) and spec.name == varlinks.ASSIGNMENTS_PARAM:
            return True
        if (spec.name == varlinks.VARIABLE_PARAM
                and node.spec.card == varlinks.CONTROL_CARD):
            return True     # a control published, renamed or withdrew one
        if varlinks.is_panel(node) and spec.name in ("fields", "publish"):
            return True     # an Input Panel's fields are its variables
        if (spec.type not in varlinks.SUBSTITUTABLE
                and spec.type not in varlinks.BINDABLE):
            return False
        return varlinks.MARKER in f"{previous}{value}"

    def var_sources(self, node_id: str) -> list[str]:
        """The Variables nodes this node reads `${name}` values from.

        Its own accessor because the edges are portless: the by-port reads
        below cannot see them, so anything that needs a node's *full*
        dependency set — the cache fingerprint above all — has to ask here.
        """
        return sorted({conn.src_node for conn in self.var_links.values()
                       if conn.dst_node == node_id})

    def report_sources(self, node_id: str) -> list[str]:
        """The nodes whose output the report this node renders shows. Its
        own accessor for the same reason `var_sources` is: portless."""
        return sorted({conn.src_node for conn in self.report_links.values()
                       if conn.dst_node == node_id})

    def order_sources(self, node_id: str) -> list[str]:
        """The nodes this one has been told to run after — the sources of its
        incoming order edges (see core.ports.FLOW_INPUT).

        Its own accessor for the same reason `var_sources` is: the edge lands
        on the flow port, which the by-port reads deliberately ignore, so
        anything needing a node's full dependency set has to ask here.
        """
        return sorted({conn.src_node for conn in self.connections.values()
                       if conn.dst_node == node_id and is_flow(conn.dst_port)})

    # ----------------------------------------------------------- connections

    def connect(
        self,
        src_node: str,
        src_port: str,
        dst_node: str,
        dst_port: str,
        conn_id: Optional[str] = None,
    ) -> tuple[Connection, Optional[Connection]]:
        """Create a connection, validating everything.

        An input port holds at most one connection: an existing one is
        disconnected ("displaced") and returned so undo can restore it.
        """
        src = self.node(src_node)
        dst = self.node(dst_node)
        out_spec = src.spec.output(src_port)
        in_spec = dst.spec.input(dst_port)
        if in_spec is None and self._regrow_input(dst, dst_port):
            in_spec = dst.spec.input(dst_port)
        # A wire landing on the trailing spare grows the node first, so the
        # rest of this method validates against the port that will really
        # carry it. Only when the wire is otherwise acceptable — the source
        # port exists, the types agree, no cycle — does the node grow: a
        # refused drag must not leave a new empty slot behind as litter.
        if (out_spec is not None and in_spec is not None and in_spec.spare
                and can_connect(out_spec.type, in_spec.type)
                and not self.would_cycle(src_node, dst_node)):
            dst_port = self._grow_input(dst, in_spec.type)
            in_spec = dst.spec.input(dst_port)
        if out_spec is None:
            raise GraphError(f"node {src.label!r} has no output port {src_port!r}")
        if in_spec is None:
            raise GraphError(f"node {dst.label!r} has no input port {dst_port!r}")
        if not can_connect(out_spec.type, in_spec.type):
            raise GraphError(
                f"cannot connect {out_spec.type.value} -> {in_spec.type.value}"
            )
        if self.would_cycle(src_node, dst_node):
            raise GraphError("connection would create a cycle")

        if is_flow(dst_port):
            # An order edge displaces nothing: a node may have to wait for
            # several others, and "run after A and B" has no reading in which
            # wiring B throws A away. The same wire twice is refused instead
            # of quietly doubling up.
            if any(c.src_node == src_node and c.dst_node == dst_node
                   and is_flow(c.dst_port) for c in self.connections.values()):
                raise GraphError("those nodes are already ordered")
            displaced = None
        else:
            # only a real wire can be displaced: links aren't the user's to drop
            displaced = self.input_connection(dst_node, dst_port,
                                              include_links=False)
            if displaced is not None:
                # the new wire takes this very port: don't shrink it away
                self.disconnect(displaced.id, shrink=False)

        conn = Connection(
            id=conn_id or uuid.uuid4().hex,
            src_node=src_node, src_port=src_port,
            dst_node=dst_node, dst_port=dst_port,
        )
        self.connections[conn.id] = conn
        # before the emit and before mark_dirty: both walk the topology and
        # must see the edge that was just made
        self._invalidate_edges()
        self.events.connected.emit(conn)
        self.mark_dirty(dst_node)
        # links are only accepted when they don't close a loop, so the real
        # edge set is part of their input -- and the displacement above left a
        # transient state. Re-derive once, here at the end, and the invariant
        # "graph.links is acyclic against the current wires" holds after every
        # public mutation.
        self._refresh_links()
        return conn, displaced

    def disconnect(self, conn_id: str, shrink: bool = True) -> Connection:
        """Remove a wire. A grown port it leaves empty goes with it
        (`shrink`), so a node takes back the slots it no longer needs and
        only the trailing spare stays open."""
        conn = self.connections.pop(conn_id, None)
        if conn is None:
            raise GraphError(f"no connection with id {conn_id!r}")
        self._invalidate_edges()
        self.events.disconnected.emit(conn)
        if conn.dst_node in self.nodes:
            self.mark_dirty(conn.dst_node)
        self._refresh_links()  # removing a wire can unblock a refused link
        if shrink:
            self._shrink_inputs(conn.dst_node)
        return conn

    def _iter_edges(self) -> Iterable[Connection]:
        """Every edge the topology follows: drawn wires, derived Goto/From
        links, and derived `${name}` variable edges. The one place
        link-awareness lives — everything below inherits it. Persistence and
        wire-drawing read `self.connections` instead."""
        return (*self.connections.values(), *self.links.values(),
                *self.var_links.values(), *self.report_links.values())

    def _invalidate_edges(self) -> None:
        """Call after any change to `connections` or `links`. Cheap enough to
        call freely; the rebuild is deferred to the next read."""
        self._edge_index = None

    def _edges(self) -> _EdgeIndex:
        index = self._edge_index
        if index is None:
            by_input: dict[tuple[str, str], Connection] = {}
            into: dict[str, list[Connection]] = {}
            out_of: dict[str, list[Connection]] = {}
            for conn in self._iter_edges():
                # setdefault, not assignment: first edge on a port wins, which
                # is what the old `next(...)` scan did and is what keeps a real
                # wire ahead of a link claiming the same input
                if conn.dst_port and not is_flow(conn.dst_port):
                    by_input.setdefault((conn.dst_node, conn.dst_port), conn)
                # ...and neither a variable edge, which has no destination
                # port at all, nor an order edge, whose flow port is not a
                # destination for any value: `input_connection` must only
                # ever answer with an edge that actually carries a value to
                # that port. Both still count for ordering and dirtying
                # below, which is the whole of what they are for.
                into.setdefault(conn.dst_node, []).append(conn)
                out_of.setdefault(conn.src_node, []).append(conn)
            index = self._edge_index = _EdgeIndex(by_input, into, out_of)
        return index

    def input_connection(self, node_id: str, port: str,
                         include_links: bool = True) -> Optional[Connection]:
        if not include_links:
            # Only `connect` asks this, to find a wire it may displace — a
            # link is not the user's to drop. Not worth its own index.
            return next(
                (c for c in self.connections.values()
                 if c.dst_node == node_id and c.dst_port == port),
                None,
            )
        return self._edges().by_input.get((node_id, port))

    def in_connections(self, node_id: str) -> list[Connection]:
        return list(self._edges().into.get(node_id, ()))

    def out_connections(self, node_id: str) -> list[Connection]:
        return list(self._edges().out_of.get(node_id, ()))

    def _connections_of(self, node_id: str) -> list[Connection]:
        return [c for c in self.connections.values()
                if node_id in (c.src_node, c.dst_node)]

    def _grow_input(self, node: NodeInstance, port_type: PortType) -> str:
        """Turn a wire's landing on the spare into a permanent new port.

        The connection is recorded under the fresh name, the grown port
        takes its place above the trailing spare, and a new empty spare
        appears below it — there is always exactly one invitation. Names
        are `in<N>`, one past whatever this instance has already grown, so
        they survive save/load, undo of neighbouring wires and forks.

        Emits code_changed because that is the event the canvas already
        listens to for "this node's ports changed" — rebuild_ports and the
        wire reattachment come with it, no new UI path.
        """
        # continue the script's own numbering: two declared tables make the
        # first grown port in3, whatever the declaration looks like
        fixed_count = sum(
            1 for p in node.spec.inputs
            if not p.spare and not re.fullmatch(r"in\d+", p.name))
        used = [int(m.group(1)) for c in node.extra_inputs
                if (m := re.fullmatch(r"in(\d+)", c.name))]
        name = f"in{max(used, default=fixed_count) + 1}"
        node.adopt_extra_inputs(node.extra_inputs + [
            PortSpec(name, port_type, PortDirection.INPUT, optional=True)])
        self.events.code_changed.emit(node.id)
        self.mark_dirty(node.id)
        return name

    def _shrink_inputs(self, node_id: str) -> None:
        """Drop the grown ports nothing is wired into any more.

        The survivors keep their names — renumbering would rename the ports
        under their wires — so a node can read in2, in4, more; the next
        growth continues past the highest. Announced as code_changed, like
        growing, so the canvas rebuilds the pins the same way.
        """
        node = self.nodes.get(node_id)
        if node is None or not node.extra_inputs:
            return
        by_input = self._edges().by_input
        keep = [p for p in node.extra_inputs
                if (node_id, p.name) in by_input]
        if len(keep) == len(node.extra_inputs):
            return
        node.adopt_extra_inputs(keep)
        self.events.code_changed.emit(node_id)

    def _regrow_input(self, node: NodeInstance, name: str) -> bool:
        """Put back a grown port a disconnect took away, in its old place.

        Undo and redo reconnect by port name, and since disconnecting now
        shrinks the node, that name may be gone. Only `in<N>` on a node
        with a spare can come back; grown names only ever increase, so
        sorting by number restores the original order — which is the
        order Concatenate stacks its tables in.
        """
        m = re.fullmatch(r"in(\d+)", name)
        spare = next((p for p in node.spec.inputs if p.spare), None)
        if m is None or spare is None:
            return False
        extras = sorted(
            [*node.extra_inputs,
             PortSpec(name, spare.type, PortDirection.INPUT, optional=True)],
            key=lambda p: int(p.name[2:]) if p.name[2:].isdigit() else 0)
        node.adopt_extra_inputs(extras)
        self.events.code_changed.emit(node.id)
        return True

    def _still_valid(self, conn: Connection) -> bool:
        src = self.nodes.get(conn.src_node)
        dst = self.nodes.get(conn.dst_node)
        if src is None or dst is None:
            return False
        out_spec = src.spec.output(conn.src_port)
        in_spec = dst.spec.input(conn.dst_port)
        return (
            out_spec is not None
            and in_spec is not None
            and can_connect(out_spec.type, in_spec.type)
        )

    # ------------------------------------------------------------- topology

    def successors(self, node_id: str) -> set[str]:
        return {c.dst_node for c in self._edges().out_of.get(node_id, ())}

    def predecessors(self, node_id: str) -> set[str]:
        return {c.src_node for c in self._edges().into.get(node_id, ())}

    def would_cycle(self, src_node: str, dst_node: str) -> bool:
        """Would a wire src_node -> dst_node close a cycle? True iff src_node
        is reachable downstream from dst_node (or they are the same node)."""
        if src_node == dst_node:
            return True
        return src_node in self.downstream(dst_node)

    def downstream(self, node_id: str) -> set[str]:
        """All nodes strictly downstream of node_id."""
        seen: set[str] = set()
        stack = [node_id]
        while stack:
            for nxt in self.successors(stack.pop()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return seen

    def upstream(self, node_id: str) -> set[str]:
        """All nodes strictly upstream of node_id."""
        # nothing can be above itself: a wire that closes a loop is refused
        return self.with_upstream([node_id]) - {node_id}

    def with_upstream(self, node_ids: Iterable[str]) -> set[str]:
        """These nodes and all that is upstream of any of them, in one walk:
        Run All asks this of every node there is."""
        seen = set(node_ids)
        stack = list(seen)
        while stack:
            for prev in self.predecessors(stack.pop()):
                if prev not in seen:
                    seen.add(prev)
                    stack.append(prev)
        return seen

    def topo_order(self, subset: Optional[Iterable[str]] = None) -> list[str]:
        """Kahn's algorithm over the whole graph (or an induced subgraph),
        deterministic in node insertion order."""
        ids = list(self.nodes) if subset is None else [
            n for n in self.nodes if n in set(subset)
        ]
        id_set = set(ids)
        # Insertion rank up front: the tie-break below used ids.index, a
        # linear search per successor, which made a topological sort of a
        # large graph quadratic on its own.
        rank = {node_id: i for i, node_id in enumerate(ids)}
        indegree = {
            n: sum(1 for p in self.predecessors(n) if p in id_set) for n in ids
        }
        queue = deque(n for n in ids if indegree[n] == 0)
        order: list[str] = []
        while queue:
            current = queue.popleft()
            order.append(current)
            in_subset = [n for n in self.successors(current) if n in id_set]
            for nxt in sorted(in_subset, key=rank.__getitem__):
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    queue.append(nxt)
        if len(order) != len(ids):
            raise GraphError("graph contains a cycle")
        return order

    # ------------------------------------------------------- dirty & status

    def mark_dirty(self, node_id: str) -> None:
        """Mark a node and everything downstream of it dirty.

        Counted even for one that is dirty already: a node *running* now is
        dirty until it finishes, and the count is how the engine tells that
        what it was given has moved on meanwhile (flograph issue #143).
        """
        for nid in [node_id, *self.downstream(node_id)]:
            self.mark_behind(nid)

    def mark_behind(self, node_id: str) -> None:
        """`mark_dirty` for this node alone. For the engine, which works out
        for itself how far newer data reaches."""
        node = self.nodes[node_id]
        node.changes += 1
        if not node.dirty:
            node.dirty = True
            self.events.dirty_changed.emit(node_id, True)
        else:
            self.events.dirtied_again.emit(node_id)

    def mark_clean(self, node_id: str) -> None:
        node = self.node(node_id)
        if node.dirty:
            node.dirty = False
            self.events.dirty_changed.emit(node_id, False)

    def set_status(self, node_id: str, status: NodeStatus, message: str = "",
                   error: Any = None) -> None:
        """`error` is the engine's NodeError the message is of, if it has one."""
        node = self.node(node_id)
        node.status = status
        node.status_message = message
        node.error = error
        # Leaving RUNNING — finished, failed, cancelled, re-queued — retires
        # whatever fraction the node last reported. Clearing it in the one
        # place every status change goes through beats resetting it at each
        # of the scheduler's exits and missing one.
        if status is not NodeStatus.RUNNING and node.progress:
            node.progress = 0.0
            self.events.progress_changed.emit(node_id, 0.0)
        self.events.status_changed.emit(node_id, status, message)

    def set_progress(self, node_id: str, fraction: float) -> None:
        """How far through its work the running node says it is (0..1)."""
        node = self.node(node_id)
        node.progress = max(0.0, min(1.0, float(fraction)))
        self.events.progress_changed.emit(node_id, node.progress)

    # --------------------------------------------------------------- frames

    def add_frame(self, frame: Frame) -> Frame:
        if frame.id in self.frames:
            raise GraphError(f"frame id {frame.id!r} already in graph")
        if frame.z is None:
            frame.z = next_z(self.frames.values())
        self.frames[frame.id] = frame
        self.events.frame_added.emit(frame)
        return frame

    def remove_frame(self, frame_id: str) -> Frame:
        frame = self.frames.pop(frame_id, None)
        if frame is None:
            raise GraphError(f"no frame with id {frame_id!r}")
        self.events.frame_removed.emit(frame_id)
        return frame

    def update_frame(self, frame_id: str, *, title: Optional[str] = None,
                     rect: Optional[tuple[float, float, float, float]] = None,
                     color: Optional[str] = None) -> Frame:
        frame = self.frames.get(frame_id)
        if frame is None:
            raise GraphError(f"no frame with id {frame_id!r}")
        if title is not None:
            frame.title = title
        if rect is not None:
            frame.rect = tuple(float(v) for v in rect)  # type: ignore[assignment]
        if color is not None:
            frame.color = color
        self.events.frame_changed.emit(frame)
        return frame

    def apply_frame_collapse(self, frame_id: str, *, collapsed: bool,
                             rect: tuple[float, float, float, float],
                             expanded_size: Optional[tuple[float, float]],
                             members: tuple[str, ...],
                             member_frames: tuple[str, ...]) -> Frame:
        """Fold a frame down to a box, or open it back out.

        Everything the fold touches moves together, in one call, because
        every part of it has to be restored together: the rect shrinks, the
        size to grow back to is remembered, and the membership the frame can
        no longer read off the canvas is written down. A command that
        snapshots this tuple can undo the whole fold exactly.

        Deliberately not routed through `update_frame`, which snapshots and
        rewrites exactly (title, rect, color) — anything else passing
        through it would be reverted by an unrelated frame edit.
        """
        frame = self.frames.get(frame_id)
        if frame is None:
            raise GraphError(f"no frame with id {frame_id!r}")
        frame.collapsed = bool(collapsed)
        frame.rect = tuple(float(v) for v in rect)  # type: ignore[assignment]
        frame.expanded_size = (tuple(float(v) for v in expanded_size)
                               if expanded_size is not None else None)
        frame.members = tuple(members)
        frame.member_frames = tuple(member_frames)
        self.events.frame_changed.emit(frame)
        return frame

    def set_frame_run_flag(self, frame_id: str, flag: str,
                           value: bool) -> Frame:
        """Set `active` or `manual` on the frame itself.

        Deliberately not routed through `update_frame`, for the reason
        `apply_frame_collapse` is not: that one snapshots and rewrites
        exactly title/rect/colour, so anything else passing through it would
        be reverted by an unrelated frame edit.
        """
        if flag not in ("active", "manual"):
            raise GraphError(f"unknown frame run flag {flag!r}")
        frame = self.frames.get(frame_id)
        if frame is None:
            raise GraphError(f"no frame with id {frame_id!r}")
        setattr(frame, flag, bool(value))
        self.events.frame_changed.emit(frame)
        return frame

    def apply_frame_canvas(self, frame_id: str, *, own_canvas: str,
                           ports: tuple, rect: tuple[float, float, float, float],
                           expanded_size: Optional[tuple[float, float]]) -> Frame:
        """Turn a frame into a model canvas, or back into a frame (G13).

        One call, because the parts only make sense together: the canvas its
        contents live on, the ports the box shows for the wires that reach
        them, the box-sized rect, and the size to grow back to. A command
        that snapshots this tuple can undo the whole conversion exactly —
        the same reasoning as `apply_frame_collapse`, and deliberately not
        routed through `update_frame` for the same reason.
        """
        frame = self.frames.get(frame_id)
        if frame is None:
            raise GraphError(f"no frame with id {frame_id!r}")
        frame.own_canvas = str(own_canvas or "")
        frame.ports = tuple(ports)
        frame.rect = tuple(float(v) for v in rect)  # type: ignore[assignment]
        frame.expanded_size = (tuple(float(v) for v in expanded_size)
                               if expanded_size is not None else None)
        self.events.frame_changed.emit(frame)
        return frame

    def set_frame_source(self, frame_id: str, source: str, fingerprint: str,
                         source_id: str = "", mark: str = "") -> Frame:
        """Stamp where this frame was inserted from — see core.user_frames."""
        frame = self.frames.get(frame_id)
        if frame is None:
            raise GraphError(f"no frame with id {frame_id!r}")
        frame.source = source
        frame.source_fingerprint = fingerprint
        frame.source_id = source_id
        frame.source_mark = mark
        self.events.frame_changed.emit(frame)
        return frame

    # --------------------------------------------------------------- shapes

    #: The fields `update_shape` is allowed to rewrite. `id` and `z` are not
    #: here — z moves through `restack`, id never changes.
    SHAPE_FIELDS = frozenset({
        "kind", "rect", "hidden", "stroke", "fill", "stroke_width",
        "dashed", "text", "text_color", "font_size", "flip",
    })

    def add_shape(self, shape: Shape) -> Shape:
        if shape.id in self.shapes:
            raise GraphError(f"shape id {shape.id!r} already in graph")
        if shape.z is None:
            shape.z = next_z(self.shapes.values())
        self.shapes[shape.id] = shape
        self.events.shape_added.emit(shape)
        return shape

    def remove_shape(self, shape_id: str) -> Shape:
        shape = self.shapes.pop(shape_id, None)
        if shape is None:
            raise GraphError(f"no shape with id {shape_id!r}")
        self.events.shape_removed.emit(shape_id)
        return shape

    def update_shape(self, shape_id: str, **fields: Any) -> Shape:
        shape = self.shapes.get(shape_id)
        if shape is None:
            raise GraphError(f"no shape with id {shape_id!r}")
        unknown = set(fields) - self.SHAPE_FIELDS
        if unknown:
            raise GraphError(f"cannot set {sorted(unknown)!r} on a shape")
        if "rect" in fields:
            fields["rect"] = tuple(float(v) for v in fields["rect"])
        for name, value in fields.items():
            setattr(shape, name, value)
        self.events.shape_changed.emit(shape)
        return shape

    # ---------------------------------------------------------------- pages

    def page(self, page_id: str) -> Page:
        try:
            return self.pages[page_id]
        except KeyError:
            raise GraphError(f"no page with id {page_id!r}") from None

    def add_page(self, page: Page) -> Page:
        if page.id in self.pages:
            raise GraphError(f"page id {page.id!r} already in graph")
        self.pages[page.id] = page
        self.events.page_added.emit(page)
        self._report_changed(page.id)   # an undo can bring a saved page back
        return page

    def remove_page(self, page_id: str) -> Page:
        page = self.pages.pop(page_id, None)
        if page is None:
            raise GraphError(f"no page with id {page_id!r}")
        self.events.page_removed.emit(page_id)
        self._report_changed(page_id)
        return page

    def update_page(self, page_id: str, *, title: Optional[str] = None) -> Page:
        page = self.page(page_id)
        if title is not None:
            page.title = title
        self.events.page_changed.emit(page)
        if title is not None:
            self._report_changed(page_id)   # it heads the saved file
        return page

    def set_page_color(self, page_id: str, color: Optional[str]) -> Page:
        """Separate from update_page so that None can mean "reset to the
        theme default" rather than "leave unchanged" (mirrors set_color)."""
        page = self.page(page_id)
        page.color = color or None
        self.events.page_changed.emit(page)
        return page

    def set_page_group(self, page_id: str, group: str) -> Page:
        """Put a page in a section of the tab bar, or "" for none. Separate
        from update_page for the same reason as set_page_color: "" has to
        mean "no group", not "leave unchanged"."""
        page = self.page(page_id)
        page.group = str(group or "").strip()
        self.events.page_changed.emit(page)
        return page

    def set_page_group_color(self, group: str, color: Optional[str]) -> None:
        """Give a group of the tab bar a colour of its own, or None to go
        back to borrowing its first coloured page's."""
        group = str(group or "").strip()
        if not group:
            return
        if color:
            self.page_group_colors[group] = str(color)
        else:
            self.page_group_colors.pop(group, None)
        self.events.page_groups_changed.emit()

    def set_page_group_colors(self, colors: dict) -> None:
        """Replace every group's colour at once — a project being opened."""
        self.page_group_colors = {str(g): str(c) for g, c in colors.items()
                                  if g and c}
        self.events.page_groups_changed.emit()

    def set_page_body(self, page_id: str, body: str) -> Page:
        """Replace a report page's markdown source. Its own event, not
        page_changed: the body arrives keystroke by keystroke and the tab
        bar has no interest in any of it."""
        page = self.page(page_id)
        page.body = body or ""
        self.events.page_body_changed.emit(page)
        self._report_changed(page_id, embeds=reportlinks.embed_refs(page.body))
        return page

    def _report_changed(self, page_id: str,
                        embeds: Optional[frozenset] = None) -> None:
        """A report page's content moved: whatever renders it is stale, and
        its embeds may have moved its edges. Nothing to do — and nothing
        scanned beyond the node list — when no node renders a report.

        `embeds` (the body's embed set, from typing) skips re-deriving every
        derived edge in the graph when it is the set the edges were last
        derived from: the text arrives keystroke by keystroke, and only a
        keystroke that adds, drops or retypes an `![[embed]]` can move an
        edge. Renames and new nodes refresh the links on their own paths."""
        readers = reportlinks.readers_of(self, page_id)
        if not readers:
            return
        seen = getattr(self, "_report_embeds_seen", None)
        if seen is None:
            seen = self._report_embeds_seen = {}
        if embeds is None or seen.get(page_id) != embeds:
            self._refresh_links()
            if embeds is not None:
                seen[page_id] = embeds
        for node_id in readers:
            if node_id in self.nodes:
                self.mark_dirty(node_id)

    def set_page_custom_css(self, page_id: str, css: str) -> Page:
        """Replace a report page's browser stylesheet."""
        page = self.page(page_id)
        page.custom_css = css or ""
        self.events.page_changed.emit(page)
        self._report_changed(page_id)
        return page

    def set_page_view_mode(self, page_id: str, view_mode: bool) -> Page:
        """Switch a page between edit and view mode. Separate from
        update_page for the same reason as set_page_color: False has to mean
        "edit mode", not "leave unchanged"."""
        page = self.page(page_id)
        page.view_mode = bool(view_mode)
        self.events.page_changed.emit(page)
        return page

    def set_page_fit_to_window(self, page_id: str, fit: bool) -> Page:
        """Turn the page's scale-to-window on or off. Separate from
        update_page for the same reason as set_page_view_mode: False has to
        mean "don't scale", not "leave unchanged"."""
        page = self.page(page_id)
        page.fit_to_window = bool(fit)
        self.events.page_changed.emit(page)
        return page

    def set_page_setup(self, page_id: str, setup: PageSetup) -> Page:
        """Replace a report page's page geometry.

        A copy is stored, not the object handed in: the dialog edits a
        working copy and the undo stack holds the before and after states,
        and all three sharing one mutable dataclass would make an undo a
        no-op.
        """
        page = self.page(page_id)
        page.setup = setup.copy() if setup is not None else PageSetup()
        self.events.page_changed.emit(page)
        self._report_changed(page_id)
        return page

    def set_page_web(self, page_id: str, web: WebSettings) -> Page:
        """Replace a report page's web settings — a copy, for the reason
        set_page_setup stores one."""
        page = self.page(page_id)
        page.web = web.copy() if web is not None else WebSettings()
        self.events.page_changed.emit(page)
        self._report_changed(page_id)
        return page

    def set_page_preview_mode(self, page_id: str, mode: str) -> Page:
        """Set a report's preview target, with a safe file-format default."""
        page = self.page(page_id)
        page.preview_mode = "web" if mode == "web" else "pages"
        self.events.page_changed.emit(page)
        return page

    def set_page_preview_view(self, page_id: str, *, zoom: Any = _KEEP,
                              flow: Any = _KEEP, live: Any = _KEEP) -> Page:
        """How a report's paper is being looked at: the zoom, and whether
        the sheets lie side by side.

        One setter for both, and `_KEEP` rather than None for "leave it
        alone", because None is itself a zoom — it is what "fit a sheet to
        the pane" is stored as, so it cannot double as the do-nothing
        value (the same reason set_page_look and set_page_color take it).
        """
        page = self.page(page_id)
        if zoom is not _KEEP:
            page.preview_zoom = None if zoom is None else float(zoom)
        if flow is not _KEEP:
            page.preview_flow = bool(flow)
        if live is not _KEEP:
            page.preview_live = bool(live)
        self.events.page_changed.emit(page)
        return page

    def set_page_look(self, page_id: str, *, background: Any = _KEEP,
                      tile_style: Any = _KEEP) -> Page:
        """A dashboard page's background and the look its tiles share.
        Separate from update_page for the same reason as set_page_color:
        None has to mean "the theme's", not "leave unchanged". Copies are
        stored, so the undo stack's before and after never share one."""
        page = self.page(page_id)
        if background is not _KEEP:
            page.background = clean_background(background)
        if tile_style is not _KEEP:
            page.tile_style = (tile_style.copy() if tile_style is not None
                               else TileStyle())
        self.events.page_changed.emit(page)
        return page

    def set_page_maximized_tile(self, page_id: str,
                                tile_id: Optional[str]) -> Page:
        """Maximize `tile_id` over the page, or None for the normal layout.
        Separate from update_page for the same reason as set_page_color:
        None has to mean "nothing maximized", not "leave unchanged"."""
        page = self.page(page_id)
        page.maximized_tile = tile_id or None
        self.events.page_changed.emit(page)
        return page

    def set_open_page(self, page_id: str) -> None:
        """The page others see first, "" for none in particular."""
        if page_id != self.open_page:
            self.open_page = page_id
            self.events.opening_changed.emit()

    def set_opens_as_app(self, on: bool) -> None:
        if bool(on) != self.opens_as_app:
            self.opens_as_app = bool(on)
            self.events.opening_changed.emit()

    def reorder_pages(self, order: Sequence[str]) -> list[str]:
        """Rearrange pages into `order`. Page order is the tab order and is
        what serialization writes out, so this is the whole feature."""
        if set(order) != set(self.pages) or len(order) != len(self.pages):
            raise GraphError("reorder_pages needs every page id exactly once")
        self.pages = {page_id: self.pages[page_id] for page_id in order}
        result = list(self.pages)
        self.events.pages_reordered.emit(result)
        return result

    def add_tile(self, page_id: str, tile: Tile) -> Tile:
        # no node_id validation: dangling refs are legal (placeholder in UI)
        page = self.page(page_id)
        if tile.id in page.tiles:
            raise GraphError(f"tile id {tile.id!r} already on page {page_id!r}")
        if tile.z is None:
            tile.z = next_z(page.tiles.values())
        page.tiles[tile.id] = tile
        self.events.tile_added.emit(page_id, tile)
        return tile

    def remove_tile(self, page_id: str, tile_id: str) -> Tile:
        page = self.page(page_id)
        tile = page.tiles.pop(tile_id, None)
        if tile is None:
            raise GraphError(f"no tile with id {tile_id!r} on page {page_id!r}")
        self.events.tile_removed.emit(page_id, tile_id)
        return tile

    def update_tile(self, page_id: str, tile_id: str, *,
                    rect: Optional[tuple[float, float, float, float]] = None,
                    aspect: Any = _KEEP,
                    style: Any = _KEEP,
                    port: Any = _KEEP,
                    ) -> Tile:
        page = self.page(page_id)
        tile = page.tiles.get(tile_id)
        if tile is None:
            raise GraphError(f"no tile with id {tile_id!r} on page {page_id!r}")
        if rect is not None:
            tile.rect = tuple(float(v) for v in rect)  # type: ignore[assignment]
        if aspect is not _KEEP:
            tile.aspect = None if aspect is None else float(aspect)
        if style is not _KEEP:
            tile.style = style.copy() if style is not None else TileStyle()
        if port is not _KEEP:
            tile.port = port
        self.events.tile_changed.emit(page_id, tile)
        return tile

    # ------------------------------------------------------- stacking order

    def _stack(self, kind: str, page_id: Optional[str] = None) -> dict:
        if kind == "node":
            return self.nodes
        if kind == "frame":
            return self.frames
        if kind == "shape":
            return self.shapes
        if kind == "tile":
            return self.page(page_id).tiles
        raise GraphError(f"no stacking order for {kind!r} "
                         "(valid: node, frame, shape, tile)")

    def stacking_order(self, kind: str,
                       page_id: Optional[str] = None) -> list[str]:
        """Back-to-front ids of one stackable kind — nodes and frames stack
        on the model canvas, tiles on the page named by `page_id`."""
        return order_of(self._stack(kind, page_id).values())

    def restack(self, kind: str, order: Sequence[str],
                page_id: Optional[str] = None) -> None:
        """Adopt `order` (back-to-front) as the stacking order of that kind.

        z is rewritten as 0..n-1 across the whole kind, not just the items
        that moved — that normalization is what keeps saved files stable and
        stops repeated restacks from growing the numbers without bound. Ids
        missing from `order` keep their relative position at the back, so a
        stale ordering can never silently drop an item.
        """
        items = self._stack(kind, page_id)
        ranked = [i for i in order if i in items]
        ranked = [i for i in items if i not in set(ranked)] + ranked
        for index, item_id in enumerate(ranked):
            items[item_id].z = index
        self.events.restacked.emit(kind, page_id)
