"""Graph <-> JSON (.flograph project files).

Versioned via an integer `schema` and a MIGRATIONS chain (see
`SCHEMA_VERSION` for which one a file gets). Builtin nodes
serialize by type_id only; a non-null "code" means the instance carries a
script — a fork the user edited, or (see `_portable_code`) the library
text of a `user.*` node, embedded so a project that uses custom nodes is
one self-contained file. On load that script is re-parsed, except when
the type_id resolves to a user node this machine already has and the
embedded text matches it exactly: then the instance relinks to the
library and is not treated as a fork. A builtin type_id the registry no
longer knows (missing plugin, renamed/removed stdlib node) becomes a
broken placeholder node instead of failing the whole load — see
`_broken_spec`. So does a forked node whose script
won't load here at all: a top-level `import` of a package this machine
lacks must not cost you the rest of the project, so the node keeps its code
and its params and carries the reason, and re-saving writes it back
untouched.

Cached outputs are never embedded in this JSON. A node loads dirty here
unless flograph.engine.cache_persistence restores its output — from the
``cache/`` tree inside the .flograph bundle, or from a legacy sidecar
directory next to a plain-JSON project file. See that module for the
save/load flow and its independent versioning, and `core.container` for
the bundle format. `load` here reads the graph half whichever way the file
is stored — a ``.flograph`` bundle, an older plain-JSON ``.flograph``, or a
``.flowf`` workflow export. `save` writes plain JSON only: it backs the
``.flowf`` export and the pre-bundle era; the bundle writer, which needs
the cache too, lives in cache_persistence.
"""
from __future__ import annotations

import hashlib
import json
import math
import zipfile
import zlib
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from ..version import running_version as _running_version
from . import boxes, dotenv, packs
from .datatypes import PortType
from .graph import (Connection, Frame, FramePort, Graph, GraphError, Page,
                    Shape, Tile)
from .managed_folder import FILES_PARAM
from .node import NodeInstance, NodeSpec, NodeStatus
from .page_setup import PageSetup
from .web_layout import WebSettings
from .tile_style import TileStyle, clean_background
from .ports import PortDirection, PortSpec
from .ports import PortDirection, PortSpec, is_flow
from .registry import NodeRegistry
from .script import NodeScriptError, parse_spec
from .user_nodes import USER_PREFIX

# stamp saved files with the version of the code doing the saving — which
# for a single-file bundle is the bundle's, not that of any pip install that
# happens to share the interpreter (see flograph.version)
FLOGRAPH_VERSION = _running_version("0.0.0+unknown")

#: The newest schema this flograph reads. A file is *written* with the oldest
#: one that holds everything in it (`_schema_for`), so what an older flograph
#: can still open and save in full, it still opens.
#:
#: 2 is a flow with files stored in it. The versions before 0.1.31 know
#: nothing of those: they open the flow without a word and drop the files at
#: the next save (flograph issue #148). They do refuse a schema they have not
#: heard of, so that is how the file says it is not for them.
SCHEMA_VERSION = 2
_PLAIN, _WITH_FILES = 1, 2

#: What a file can say of a flow and of a page. Anything else in it is from a
#: newer flograph, and is kept in `unknown` to be written back.
FLOW_KEYS = frozenset({
    "nodes", "connections", "frames", "shapes", "pages", "env_path",
    "date_order", "ai_privacy", "page_group_colors", "folded_page_groups",
    "canvases_folded", "canvas_views", "open_page", "opens_as_app",
    "folders", "starts_from"})
PAGE_KEYS = frozenset({
    "id", "title", "kind", "body", "custom_css", "frame", "color", "group",
    "maximized_tile", "view_mode", "fit_to_window", "setup", "preview_mode",
    "web", "preview_zoom", "preview_flow", "preview_on_submit", "background",
    "tile_style", "tiles"})


def _unknown(entry: dict, known: frozenset) -> dict:
    return {key: value for key, value in entry.items() if key not in known}


def _preview_zoom(value) -> "Optional[float]":
    """A report page's saved zoom, or None for "fit a sheet to the pane".

    Anything that is not a positive, finite number reads as None rather
    than raising: a truncated or hand-edited file should open at the
    default, the way every other page setting here does. How far a zoom is
    allowed to go is the preview's business, not this file's — it clamps
    whatever it is handed to its own limits.
    """
    import math

    try:
        zoom = float(value)
    except (TypeError, ValueError):
        return None
    return zoom if math.isfinite(zoom) and zoom > 0 else None

MIGRATIONS: dict[int, Callable[[dict], dict]] = {
    # nothing was laid out differently: 2 only says that there are files
    _PLAIN: lambda data: {**data, "schema": _WITH_FILES},
}


def _schema_for(graph: Graph) -> int:
    stored = any(n.params.get(FILES_PARAM) for n in graph.nodes.values())
    return _WITH_FILES if stored else _PLAIN


def _portable_code(node: NodeInstance) -> "str | None":
    """What goes in a node's serialized ``code`` slot.

    A forked instance emits its override, exactly as before. An unforked
    instance of a ``user.*`` node emits the library script's text as well,
    so a project that uses custom nodes travels as one self-contained
    file: open it on a machine that has never seen that user node and it
    still loads and runs. It rides the same ``code`` mechanism a fork uses
    — only filled in from the library rather than from a hand edit — so
    ``load`` needs almost no new logic: it relinks the instance to the
    real user node when this machine has it (``code`` equal to the
    registry's source) and otherwise keeps the embedded copy as a local
    fork, the way any code-carrying node with no matching type already
    behaves.

    Builtin and plugin nodes still emit ``None``: the type_id is enough,
    a builtin ships with every install and a plugin is distributed as its
    own package rather than pasted into each project file. A broken
    placeholder emits ``None`` too — there is no real source to carry.
    """
    if node.code_override is not None:
        return node.code_override
    if (node.type_id.startswith(USER_PREFIX + ".")
            and not node.spec.builtin and not node.spec.broken):
        return node.spec.source
    return None


def graph_to_dict(graph: Graph) -> dict[str, Any]:
    # only a flow that uses a node pack says so: every other file is as it was
    used_packs = packs.used_by(n.type_id for n in graph.nodes.values())
    data = {
        "flograph_version": FLOGRAPH_VERSION,
        "schema": _schema_for(graph),
        **({"packs": used_packs} if used_packs else {}),
        "graph": {
            **graph.unknown,        # first, so that what is known wins
            "nodes": [
                {
                    "id": n.id,
                    "type": n.type_id,
                    # which edition of the node type this was saved with, for
                    # whoever reads the file. Loading takes no notice of it:
                    # the node here is whatever the library has.
                    **({"version": n.spec.version} if n.spec.version else {}),
                    "pos": [n.pos[0], n.pos[1]],
                    "params": dict(n.params),
                    "code": _portable_code(n),
                    "label": n.label_override,
                    "description": n.description,
                    # only a node on a canvas of its own says so (G12)
                    **({"canvas": n.canvas} if n.canvas else {}),
                    "active": n.active,
                    "locked": n.locked,
                    "frozen": n.frozen,
                    "manual": n.manual,
                    # only a bypassed node says so, as `canvas` does
                    **({"bypassed": True} if n.bypassed else {}),
                    **({"drop_output": True} if n.drop_output else {}),
                    "frozen_fingerprint": n.frozen_fingerprint,
                    "exclusive": n.exclusive_override,
                    "preview": n.canvas_preview_enabled,
                    "port_labels": n.port_labels,
                    "flow_pins": n.flow_pins,
                    "ports_collapsed": n.ports_collapsed,
                    "color": n.color,
                    "compact_view": n.compact_view,
                    "mark": n.mark,
                    "mark_text": n.mark_text,
                    "mark_image": n.mark_image,
                    "z": n.z,
                    # ports grown past the script (spare promotions); absent
                    # in older files, which never grew any
                    "extra_inputs": [
                        {"name": p.name, "type": p.type.value}
                        for p in n.extra_inputs
                    ],
                }
                for n in graph.nodes.values()
            ],
            "connections": [
                {
                    "id": c.id,
                    "src": [c.src_node, c.src_port],
                    "dst": [c.dst_node, c.dst_port],
                }
                for c in graph.connections.values()
            ],
            "frames": [
                {
                    "id": f.id,
                    "title": f.title,
                    "rect": list(f.rect),
                    "color": f.color,
                    **({"canvas": f.canvas} if f.canvas else {}),
                    # a frame that has become a model canvas (G13): the
                    # canvas its contents live on, and the ports its box
                    # shows for the wires that reach them
                    **({"own_canvas": f.own_canvas} if f.own_canvas else {}),
                    **({"ports": [{"name": p.name, "node": p.node_id,
                                   "port": p.port, "side": p.side}
                                  for p in f.ports]} if f.ports else {}),
                    "z": f.z,
                    "active": f.active,
                    "manual": f.manual,
                    **_holds_entry(graph, f),
                    "collapsed": f.collapsed,
                    "expanded_size": (list(f.expanded_size)
                                      if f.expanded_size else None),
                    "members": list(f.members),
                    "member_frames": list(f.member_frames),
                    "source": f.source,
                    "source_fingerprint": f.source_fingerprint,
                    **({"source_id": f.source_id} if f.source_id else {}),
                    **({"source_mark": f.source_mark}
                       if f.source_mark else {}),
                }
                for f in graph.frames.values()
            ],
            "shapes": [
                {
                    "id": s.id,
                    "kind": s.kind,
                    "rect": list(s.rect),
                    **({"canvas": s.canvas} if s.canvas else {}),
                    "z": s.z,
                    "hidden": s.hidden,
                    "stroke": s.stroke,
                    "fill": s.fill,
                    "stroke_width": s.stroke_width,
                    "dashed": s.dashed,
                    "text": s.text,
                    "text_color": s.text_color,
                    "font_size": s.font_size,
                    "flip": s.flip,
                }
                for s in graph.shapes.values()
            ],
            "pages": [
                {
                    **p.unknown,
                    "id": p.id,
                    "title": p.title,
                    "kind": p.kind,
                    "body": p.body,
                    **({"custom_css": p.custom_css} if p.custom_css else {}),
                    # only a canvas tab fenced to a frame names one
                    **({"frame": p.frame} if p.frame else {}),
                    "color": p.color,
                    # only a page in a group says so, like a tile's aspect
                    **({"group": p.group} if p.group else {}),
                    "maximized_tile": p.maximized_tile,
                    "view_mode": p.view_mode,
                    "fit_to_window": p.fit_to_window,
                    # only what the user changed — see PageSetup.to_dict
                    "setup": p.setup.to_dict(),
                    "preview_mode": p.preview_mode,
                    # only what the user changed, like setup — and only
                    # once they have changed something
                    **({"web": p.web.to_dict()}
                       if not p.web.is_default() else {}),
                    # only a page somebody has set up to be read a
                    # particular way says so, like a tile's aspect: a
                    # zoom of None is "fit to the pane", which is the
                    # default and needs no line in the file
                    **({"preview_zoom": p.preview_zoom}
                       if p.preview_zoom is not None else {}),
                    **({"preview_flow": True} if p.preview_flow else {}),
                    # only when off, so a file nobody switched stays as it was
                    **({"preview_on_submit": True}
                       if not p.preview_live else {}),
                    # a dashboard's look, only once someone has set one
                    **({"background": p.background} if p.background else {}),
                    **({"tile_style": p.tile_style.to_dict()}
                       if not p.tile_style.is_empty() else {}),
                    "tiles": [
                        {
                            "id": t.id,
                            "node": t.node_id,
                            "port": t.port,
                            "rect": list(t.rect),
                            "z": t.z,
                            # only a tile given a shape says so, the way
                            # `setup` only says what was changed
                            **({"aspect": t.aspect} if t.aspect else {}),
                            # and only a tile formatted apart from its page
                            **({"style": t.style.to_dict()}
                               if not t.style.is_empty() else {}),
                        }
                        for t in p.tiles.values()
                    ],
                }
                for p in graph.pages.values()
            ],
            # Where `${env:NAME}` reads its secrets from — the path only.
            # The values stay in that file and never enter this one.
            "env_path": graph.env_path,
            # "day" or "month": what 03/04/2026 is in this flow
            **({"date_order": graph.date_order} if graph.date_order else {}),
            # what the Flo Assistant may see, only when it isn't the default
            **({"ai_privacy": graph.ai_privacy} if graph.ai_privacy else {}),
            # the tab bar's group colours, only when there are any
            **_group_colors_entry(graph),
            # and how it was left: folded sections, folded canvases, and
            # where each canvas tab was looking (0.1.15 #3, #4)
            **_view_state_entry(graph),
            # which page others see first, and whether they see only those
            **({"open_page": graph.open_page} if graph.open_page else {}),
            **({"opens_as_app": True} if graph.opens_as_app else {}),
            # where it stood when paths in it were written
            **({"folders": list(graph.saved_in)} if graph.saved_in else {}),
            # and where names without a folder start from, also if none is in
            # it yet. A file that doesn't say so is one from before.
            **({"starts_from": graph.starts_from}
               if graph.starts_from is not None else {}),
        },
    }
    _date_holds(graph, data["graph"])
    return data


def _holds_entry(graph: Graph, frame: Frame) -> dict[str, Any]:
    """`{"holds": [node ids]}` for a frame that is switched off or runs only
    when asked: the nodes that reaches, as the canvas last worked it out.

    For `flograph run`, which has no canvas to ask (flograph issue #145). An
    empty list is an answer, "nothing", and is written; a frame the canvas
    has not been asked about has none, and says nothing.
    """
    if (frame.active and not frame.manual) or frame.id not in graph.frame_holds:
        return {}
    return {"holds": [node_id for node_id in graph.frame_holds[frame.id]
                      if node_id in graph.nodes]}


class _SavedHolds(dict):
    """`Graph.frame_holds` as a file had it. A script that loads a project,
    moves something and saves it has no canvas to ask again, so the answer
    keeps the layout it was given for."""

    layout = ""


#: Ends the layout mark of a flow that has a locked step. Without it the file
#: is from a release that drew such a step in the corner of the canvas once the
#: flow had been opened, and asked what the frames hold with it standing there.
_LOCKED_IN_PLACE = "+locked"


def _layout_mark(payload: dict[str, Any]) -> str:
    """A short mark of what decides which nodes a frame reaches: where every
    node and every frame is. "" if there is no telling."""
    def numbers(values) -> list[float]:
        return [float(value) for value in values]
    try:
        placed = [
            sorted([str(n["id"]), numbers(n.get("pos") or ()),
                    n.get("canvas") or ""] for n in payload.get("nodes", ())),
            sorted([str(f["id"]), numbers(f.get("rect") or ()),
                    f.get("canvas") or "", f.get("own_canvas") or "",
                    bool(f.get("collapsed")), sorted(f.get("members") or ()),
                    sorted(f.get("member_frames") or ())]
                   for f in payload.get("frames", ()))]
        text = json.dumps(placed)
    except (AttributeError, KeyError, TypeError, ValueError):
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _date_holds(graph: Graph, payload: dict[str, Any]) -> None:
    """Write beside each `holds` the layout it is the answer for, so that a
    file whose nodes were moved or added by a script does not go on giving
    the old one."""
    told = [entry for entry in payload["frames"] if "holds" in entry]
    if told:
        layout = getattr(graph.frame_holds, "layout", "")
        if not layout:
            layout = _layout_mark(payload)
            if any(node["locked"] for node in payload["nodes"]):
                layout += _LOCKED_IN_PLACE
        for entry in told:
            entry["holds_layout"] = layout


def _doubtful(payload: dict[str, Any], frame: dict[str, Any]) -> bool:
    """Whether an answer without `_LOCKED_IN_PLACE` can't be right: a locked
    step stands in the frame and is missing from `holds`, or the other way
    round. Only to be asked where nothing has moved since the answer.

    What a folded frame or a box holds was written down, not read off the
    canvas, so that was right all along.
    """
    if frame.get("collapsed") or frame.get("own_canvas"):
        return False
    x, y, width, height = frame["rect"]
    folded = [other for other in payload["frames"] if other.get("collapsed")]
    for node in payload["nodes"]:
        if (not node.get("locked")
                or (node.get("canvas") or "") != (frame.get("canvas") or "")
                # only one of the two is folded away
                or any((node["id"] in lid.get("members", ()))
                       != (frame["id"] in lid.get("member_frames", ()))
                       for lid in folded)):
            continue
        # A step counts by its middle, and this is where that is for a small
        # one. The file doesn't say whether a card was drawn at full size, so
        # one over the edge of a frame may be doubted for nothing. One save
        # ends that.
        left, top = node["pos"]
        inside = (x <= left + 30 <= x + width and y <= top + 25 <= y + height)
        if inside != (node["id"] in frame["holds"]):
            return True
    return False


def _saved_holds(payload: dict[str, Any]) -> "_SavedHolds":
    """What each frame holds back, by the file: only the answers that are for
    the layout the file has now, and that can be right. A frame without one is
    not known about, which is not the same as holding nothing."""
    holds = _SavedHolds()
    told = [entry for entry in payload.get("frames", ())
            if isinstance(entry.get("holds"), list)]
    layout = _layout_mark(payload) if told else ""
    for entry in told:
        mark = entry.get("holds_layout")
        if layout and (mark == layout + _LOCKED_IN_PLACE or mark == layout
                       and not _doubtful(payload, entry)):
            holds[entry["id"]] = [str(n) for n in entry["holds"]]
            holds.layout = mark
    return holds


def _view_state_entry(graph: Graph) -> dict[str, Any]:
    """How the tab bar was left, for the keys that have anything to say.

    Each is left out when it is the default, so a project nobody has folded
    or panned is written exactly as it was before this existed. A fold on a
    group no page is in any more goes the same way its colour does — it
    would otherwise come back, unasked, on the next group given that name.
    """
    out: dict[str, Any] = {}
    in_use = {page.group for page in graph.pages.values() if page.group}
    folded = sorted(graph.folded_page_groups & in_use)
    if folded:
        out["folded_page_groups"] = folded
    if graph.canvases_folded:
        out["canvases_folded"] = True
    # "" is the model canvas; every other key must still be a page
    views = {page_id: [round(float(v), 4) for v in state]
             for page_id, state in graph.canvas_views.items()
             if page_id == "" or page_id in graph.pages}
    if views:
        out["canvas_views"] = views
    return out


def _group_colors_entry(graph: Graph) -> dict[str, Any]:
    """`{"page_group_colors": {...}}` for the groups a page is still in, or
    nothing — a colour left behind by a group that has gone would come
    back, unasked, on the next group given the same name."""
    in_use = {page.group for page in graph.pages.values() if page.group}
    colors = {group: color for group, color in graph.page_group_colors.items()
              if group in in_use and color}
    return {"page_group_colors": colors} if colors else {}


def _end_name(graph: Graph, node_id: str, port: str) -> str:
    """One end of a wire as a person would name it: `Summary Stats.table`."""
    node = graph.nodes.get(node_id)
    return f"{node.label if node is not None else node_id}.{port}"


def graph_from_dict(data: dict[str, Any], registry: NodeRegistry) -> Graph:
    data = migrate(data)
    payload = data.get("graph")
    if not isinstance(payload, dict):
        raise GraphError("not a flograph project: missing 'graph' object")

    node_entries = payload.get("nodes", [])
    conn_entries = payload.get("connections", [])
    input_ports_needed: dict[str, set[str]] = {}
    output_ports_needed: dict[str, set[str]] = {}
    for entry in conn_entries:
        src_node, src_port = entry["src"]
        dst_node, dst_port = entry["dst"]
        # the flow port is implicit on every spec, broken placeholders
        # included, so it must not be synthesized as a data port here
        if not is_flow(src_port):
            output_ports_needed.setdefault(src_node, set()).add(src_port)
        if not is_flow(dst_port):
            input_ports_needed.setdefault(dst_node, set()).add(dst_port)

    graph = Graph()
    # Absent in files written before variables existed, which is what the
    # empty default means anyway: use the per-user secrets file.
    graph.env_path = str(payload.get("env_path", "") or "")
    # Absent in files from before there was a choice, and it stays so here:
    # which order this PC writes is not for the file to say.
    graph.set_date_order(payload.get("date_order"))
    # absent before the Flo Assistant, and whenever it is the default
    raw_privacy = payload.get("ai_privacy")
    if isinstance(raw_privacy, dict):
        from .ai_disclosure import Privacy
        graph.ai_privacy = Privacy.from_dict(raw_privacy).to_dict()
    graph.open_page = str(payload.get("open_page") or "")
    graph.opens_as_app = bool(payload.get("opens_as_app"))
    folders = payload.get("folders")
    if isinstance(folders, list):
        graph.saved_in = [f for f in folders if f and isinstance(f, str)]
    start = payload.get("starts_from")
    graph.starts_from = start if isinstance(start, str) else None
    graph.made_with = str(data.get("flograph_version") or "").strip()
    graph.unknown = _unknown(payload, FLOW_KEYS)
    # absent before groups had colours, and when none has one
    raw_colors = payload.get("page_group_colors") or {}
    if isinstance(raw_colors, dict):
        graph.page_group_colors = {str(g): str(c)
                                   for g, c in raw_colors.items() if g and c}
    # absent in anything written before 0.1.15, where the defaults are what
    # the bar did anyway: nothing folded, every canvas tab framing itself
    raw_folded = payload.get("folded_page_groups") or ()
    if isinstance(raw_folded, (list, tuple)):
        graph.folded_page_groups = {str(g) for g in raw_folded if g}
    graph.canvases_folded = bool(payload.get("canvases_folded", False))
    raw_views = payload.get("canvas_views") or {}
    if isinstance(raw_views, dict):
        for page_id, state in raw_views.items():
            try:
                zoom, x, y = (float(v) for v in state)
            except (TypeError, ValueError):
                continue        # hand-edited into something unreadable
            graph.canvas_views[str(page_id)] = (zoom, x, y)
    for entry in node_entries:
        type_id = entry["type"]
        code = entry.get("code")
        broken_reason = None
        if code is not None:
            reg_spec = registry.maybe_get(type_id)
            if (type_id.startswith(USER_PREFIX + ".") and reg_spec is not None
                    and not reg_spec.builtin and code == reg_spec.source):
                # A user node whose script the file carried a copy of (see
                # `_portable_code`), and this machine has the real one: use
                # it and drop `code`, so the instance stays linked to the
                # library rather than becoming a fork of an identical
                # script. A genuine fork's `code` differs from the source,
                # so it falls through to the parse below.
                spec = reg_spec
                code = None
            else:
                try:
                    spec = parse_spec(code, type_id, builtin=False)
                except NodeScriptError as exc:
                    # the file is still worth opening: one node that can't
                    # load here (a missing package, most often) must not
                    # take the other fifty with it
                    broken_reason = str(exc)
                    spec = None
        else:
            # left with no reason on purpose: an unresolvable type_id keeps
            # its own long-standing wording below
            spec = registry.maybe_get(type_id)
        if spec is None and broken_reason is None and packs.pack_id_of(type_id):
            broken_reason = packs.missing_reason(type_id, data.get("packs"))
        if spec is None:
            spec = _broken_spec(
                type_id,
                inputs=input_ports_needed.get(entry["id"], ()),
                outputs=output_ports_needed.get(entry["id"], ()),
                reason=broken_reason,
                # nothing here can say which edition it is, so what the file
                # says is kept for whoever has the node
                version=str(entry.get("version") or ""),
            )
        node = NodeInstance(
            id=entry["id"],
            spec=spec,
            code_override=code,
            params={**spec.default_params(), **entry.get("params", {})},
            pos=tuple(entry.get("pos", (0.0, 0.0))),
            label_override=entry.get("label"),
            description=entry.get("description", ""),
            # absent in anything written before these existed, and the
            # absent meaning is the harmless one in both cases
            active=entry.get("active", True),
            locked=entry.get("locked", False),
            frozen=entry.get("frozen", False),
            manual=entry.get("manual", False),
            bypassed=entry.get("bypassed", False),
            drop_output=entry.get("drop_output", False),
            frozen_fingerprint=entry.get("frozen_fingerprint"),
            # absent = follow the script's NODE['exclusive'], which is what
            # every node written before concurrent execution existed wants
            exclusive_override=entry.get("exclusive"),
            canvas_preview_enabled=entry.get("preview", True),
            # absent = follow the canvas preference, which is
            # what every node written before this existed wants
            port_labels=entry.get("port_labels"),
            flow_pins=entry.get("flow_pins"),
            ports_collapsed=entry.get("ports_collapsed", False),
            color=entry.get("color"),
            # absent = follow the canvas preference, which is what every node
            # written before the compact square existed wants
            compact_view=entry.get("compact_view"),
            # absent = no override, so the node draws its category's mark —
            # which is what every node written before marks existed wants
            mark=entry.get("mark", "") or "",
            mark_text=entry.get("mark_text", "") or "",
            mark_image=entry.get("mark_image", "") or "",
            # absent before layering existed: add_node then assigns z in
            # load order, which is exactly the old stacking
            z=entry.get("z"),
        )
        # regrow ports this instance had grown past its script, before any
        # wire references them (connections are applied just below). A
        # missing type or junk entry is skipped rather than fatal — a grown
        # port lost to a bad edit costs a dropped wire, not a project.
        extras = []
        for p in entry.get("extra_inputs") or []:
            try:
                extras.append(PortSpec(
                    p["name"], PortType(p["type"]),
                    PortDirection.INPUT, optional=True))
            except (KeyError, ValueError, TypeError):
                continue
        # absent in every file written before canvas tabs, and in every node
        # on the model canvas — both mean the model canvas (G12)
        node.canvas = str(entry.get("canvas") or "")
        if extras:
            node.adopt_extra_inputs(extras)
        if spec.broken:
            node.status = NodeStatus.ERROR
            node.status_message = broken_reason or (
                f"Unknown node type {type_id!r} — the node script may have "
                f"been removed, renamed, or belong to a missing plugin."
            )
        graph.add_node(node)

    for entry in conn_entries:
        src_node, src_port = entry["src"]
        dst_node, dst_port = entry["dst"]
        try:
            graph.connect(src_node, src_port, dst_node, dst_port,
                          conn_id=entry.get("id"))
        except GraphError as exc:
            # A builtin whose port was renamed since the file was saved
            # (`Summary Stats` lost `table`) once made the whole project
            # unopenable (issues 10). An unknown *type* already loads as a
            # placeholder with its ports regrown; a vanished port on a known
            # type, or an end the file does not contain, costs the wire.
            graph.dropped_connections.append(
                f"{_end_name(graph, src_node, src_port)} → "
                f"{_end_name(graph, dst_node, dst_port)} ({exc})")

    for entry in payload.get("frames", []):
        graph.add_frame(Frame(
            id=entry["id"],
            title=entry.get("title", "Frame"),
            rect=tuple(entry.get("rect", (0, 0, 300, 200))),
            color=entry.get("color", "#33415c"),
            # absent before layering existed: add_frame then assigns z in
            # load order, which is exactly the old stacking
            z=entry.get("z"),
            # absent before a frame carried run flags: a frame that says
            # nothing holds nothing back, which is how they all behaved
            active=bool(entry.get("active", True)),
            manual=bool(entry.get("manual", False)),
            # absent before frames could collapse, which is the old meaning.
            # A model canvas folds nothing: one made from a folded frame
            # used to stay folded, and hid its own steps for good
            collapsed=bool(entry.get("collapsed", False)
                           and not entry.get("own_canvas")),
            expanded_size=(tuple(entry["expanded_size"])
                           if entry.get("expanded_size") else None),
            members=tuple(entry.get("members", ())),
            member_frames=tuple(entry.get("member_frames", ())),
            # a "nudged" key in a file written before 0.1.15 is read past:
            # it recorded what expanding this frame shoved aside so that
            # folding could put it back, and nothing is shoved aside now
            source=entry.get("source", ""),
            source_fingerprint=entry.get("source_fingerprint", ""),
            source_id=entry.get("source_id", ""),
            source_mark=entry.get("source_mark", ""),
            # absent before canvas tabs, and on the model canvas (G12)
            canvas=str(entry.get("canvas") or ""),
            # absent in every frame but one turned into a model canvas (G13)
            own_canvas=str(entry.get("own_canvas") or ""),
            ports=tuple(
                FramePort(name=str(p.get("name") or ""),
                          node_id=str(p.get("node") or ""),
                          port=str(p.get("port") or ""),
                          side=("output" if p.get("side") == "output"
                                else "input"))
                for p in (entry.get("ports") or [])),
        ))
    graph.frame_holds = _saved_holds(payload)

    for entry in payload.get("shapes", []):
        graph.add_shape(Shape(
            id=entry["id"],
            kind=entry.get("kind", "rect"),
            rect=tuple(entry.get("rect", (0, 0, 160, 110))),
            z=entry.get("z"),
            hidden=bool(entry.get("hidden", False)),
            stroke=entry.get("stroke", ""),
            fill=entry.get("fill", ""),
            stroke_width=float(entry.get("stroke_width", 2.0)),
            dashed=bool(entry.get("dashed", False)),
            text=entry.get("text", ""),
            text_color=entry.get("text_color", ""),
            font_size=float(entry.get("font_size", 0.0)),
            flip=bool(entry.get("flip", False)),
            canvas=str(entry.get("canvas") or ""),
        ))

    for entry in payload.get("pages", []):
        page = graph.add_page(Page(
            id=entry["id"],
            title=entry.get("title", "Page"),
            # absent before report pages existed — every old page is a
            # dashboard, which is exactly what those files meant
            kind=entry.get("kind") or "dashboard",
            body=entry.get("body", ""),
            custom_css=str(entry.get("custom_css") or ""),
            # absent in every page but a canvas tab fenced to a frame
            frame=str(entry.get("frame") or ""),
            color=entry.get("color"),
            # absent before the tab bar had sections, and in any page not in
            # one — both mean "no group"
            group=str(entry.get("group") or ""),
            # absent in files written before dashboards could maximize a tile
            maximized_tile=entry.get("maximized_tile"),
            # absent in files written before view mode existed — they were
            # all being edited, so that is the right default
            view_mode=bool(entry.get("view_mode", False)),
            # absent before pages could scale themselves; those pages sat at
            # whatever zoom the reader left them at, which is False
            fit_to_window=bool(entry.get("fit_to_window", False)),
            # absent in files written before page setup existed, and absent
            # in any page left at the defaults — both mean "the defaults"
            setup=PageSetup.from_dict(entry.get("setup")),
            preview_mode=("web" if entry.get("preview_mode") == "web"
                          else "pages"),
            # absent before web settings existed and on any page left at
            # the defaults — both mean the page as it always was
            web=WebSettings.from_dict(entry.get("web")),
            # absent before a report remembered how it was being read, and
            # absent on any page nobody has set up — both mean "fit a
            # sheet to the pane, one under the next"
            preview_zoom=_preview_zoom(entry.get("preview_zoom")),
            preview_flow=bool(entry.get("preview_flow", False)),
            preview_live=not bool(entry.get("preview_on_submit", False)),
            # absent before dashboards could be formatted, and on any page
            # nobody has — both mean the theme's look
            background=clean_background(entry.get("background")),
            tile_style=TileStyle.from_dict(entry.get("tile_style")),
            unknown=_unknown(entry, PAGE_KEYS),
        ))
        # tiles referencing missing nodes load as-is: the dashboard shows a
        # placeholder for them, mirroring the _broken_spec philosophy
        for tile_entry in entry.get("tiles", []):
            graph.add_tile(page.id, Tile(
                id=tile_entry["id"],
                node_id=tile_entry["node"],
                port=tile_entry.get("port"),
                rect=tuple(tile_entry.get("rect", (0, 0, 420, 320))),
                z=tile_entry.get("z"),
                # absent before tiles had a shape, and on any tile left free
                aspect=_tile_aspect(tile_entry.get("aspect")),
                style=TileStyle.from_dict(tile_entry.get("style")),
            ))
    graph.recovered_canvases = boxes.give_tabs_back(graph)
    return graph


def _tile_aspect(value) -> Optional[float]:
    """A saved tile shape, or None for anything that is not one. A hand
    edit that wrote nonsense costs the tile its shape, not the project."""
    try:
        aspect = float(value)
    except (TypeError, ValueError):
        return None
    return aspect if aspect > 0 and math.isfinite(aspect) else None


def _broken_spec(type_id: str, inputs: Iterable[str],
                 outputs: Iterable[str],
                 reason: "str | None" = None,
                 version: str = "") -> NodeSpec:
    """A placeholder spec for a node whose real spec isn't available here —
    an unresolvable type_id, or a forked script that won't load on this
    machine.

    Ports are synthesized as PortType.ANY from the connections that touched
    this node in the file, so its wiring survives the round trip even though
    the real port types are unknown; the node still won't run. `reason` is
    what the node shows and what the status bar reports, so it has to say
    what would fix it.
    """
    return NodeSpec(
        type_id=type_id,
        label=type_id.rsplit(".", 1)[-1],
        category="Broken",
        inputs=[PortSpec(name=n, type=PortType.ANY, direction=PortDirection.INPUT,
                         optional=True) for n in sorted(inputs)],
        outputs=[PortSpec(name=n, type=PortType.ANY, direction=PortDirection.OUTPUT)
                for n in sorted(outputs)],
        params=[],
        source="",
        doc=reason or (f"Node type {type_id!r} is not available in this "
                       "build of flograph."),
        broken=True,
        version=version,
    )


def migrate(data: dict[str, Any]) -> dict[str, Any]:
    version = data.get("schema")
    if not isinstance(version, int):
        raise GraphError("not a flograph project: missing integer 'schema'")
    if version > SCHEMA_VERSION:
        saved_by = str(data.get("flograph_version") or "").strip()
        raise GraphError(
            f"This project was saved by a newer flograph"
            f"{f' ({saved_by})' if saved_by else ''}. Update flograph to "
            f"open it. Its project schema {version} is newer than this "
            f"flograph reads ({SCHEMA_VERSION})."
        )
    while version < SCHEMA_VERSION:
        data = MIGRATIONS[version](data)
        version = data["schema"]
    return data


def save(graph: Graph, path: str | Path) -> None:
    """Write the graph alone, as plain JSON. By way of a helper file, as a
    bundle is, so that a full disk leaves the file that was there whole."""
    from . import container
    text = json.dumps(graph_to_dict(graph), indent=2)
    helper = container._helper_file(Path(path))
    try:
        helper.write_text(text, encoding="utf-8")
        container.flush_to_disk(helper)
        # the GUI thread waits here, so not for long
        container.replace_file(helper, path, patience=1.0)
    finally:
        helper.unlink(missing_ok=True)


class DamagedProject(GraphError):
    """A project bundle that will not open because the file is damaged, as
    opposed to one this flograph does not understand. `salvage` may still
    get the graph out of it."""


def _project_text(read: "Callable[[str], bytes | None]",
                  lost: "list[tuple[str, str]] | None" = None) -> "str | None":
    """A bundle's ``project.json`` with its managed files put back in, given
    something that reads a member by name. None if there is no such member.
    A file that can't be put back is left out and named in `lost`, with the
    step it was in. Without that list it is an error."""
    from . import container
    raw_project = read(container.PROJECT_MEMBER)
    if raw_project is None:
        return None
    import base64
    try:
        payload = json.loads(raw_project.decode("utf-8"))
    except (ValueError, RecursionError) as exc:     # not JSON, or not even text
        raise GraphError(f"not a flograph project: invalid JSON ({exc})") from exc
    for entry in payload.get("graph", {}).get("nodes", []):
        refs = entry.pop("managed_assets", {})
        if refs:
            files = {}
            for name, member in refs.items():
                if not member.startswith(container.ASSET_PREFIX):
                    raise GraphError("Invalid managed file asset reference")
                raw = read(member)
                if raw is None or member != container.asset_member(raw):
                    if lost is None:
                        raise DamagedProject(
                            f"The file {name} that is kept in it "
                            + ("is missing." if raw is None else
                               "isn't the one it was saved with."))
                    lost.append((name, str(entry.get("label") or "")))
                    continue
                files[name] = base64.b64encode(raw).decode("ascii")
            entry.setdefault("params", {})[FILES_PARAM] = files
    return json.dumps(payload)


def _graph_from_text(text: str, path: str | Path,
                     registry: NodeRegistry) -> Graph:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise GraphError(f"not a flograph project: invalid JSON ({exc})") from exc
    return bind_loaded(graph_from_dict(data, registry), path)


def bind_loaded(graph: Graph, path: "str | Path | None") -> Graph:
    """Give a graph just built from a project's data the secrets its
    ``.env`` holds, and say where it stands.

    Done where a graph is loaded because that is the only place that knows
    where the project file sits, and `env_path` is stored relative to it. A
    project with no file reads the per-user one, as a new one does. The place
    is the one for a run without a window, which is often started in the folder
    with the files; the window puts in its own."""
    from flograph.places import been_in, by_name, place_of
    dotenv.bind(graph, dotenv.default_path() if path is None
                else dotenv.resolve_path(graph.env_path, str(path)))
    been = ""
    if path and graph.starts_from is None and by_name(graph):
        from flograph.engine.cache_persistence import last_reads
        been = been_in(graph, last_reads(graph, path), str(path))
    graph.place = place_of(graph, path and str(path), run=True, been=been)
    return graph


def load(path: "str | Path | container.ProjectFile",
         registry: NodeRegistry) -> Graph:
    """The flow in a project's file. Whoever wants more of the file after it
    gives a `container.ProjectFile`, and everything is read once."""
    from . import container
    if container.is_bundle(path):
        try:
            with container.reader_of(path) as reader:
                text = _project_text(reader.read_bytes)
        except container.TwoOfOneName as exc:
            raise GraphError(
                "There are two parts of the same name in it, so flograph "
                "can't tell which of them is meant. Ask whoever sent it to "
                "send it again.") from exc
        except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
            raise DamagedProject(
                f"the project file is damaged ({exc})") from exc
        if text is None:
            if container.PROJECT_MEMBER in _held(path).left():
                raise DamagedProject("the project file is damaged (its list "
                                     "of what is in it is wrong)")
            raise GraphError(
                "not a flograph project: the bundle has no project.json")
    else:
        # never the locale's encoding: on Windows that is cp1252, which
        # garbles or refuses a file holding anything beyond ASCII
        try:
            text = container.plain_bytes(path).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GraphError("It is not a flograph project, or its beginning "
                             "is damaged.") from exc
    return _graph_from_text(text, path, registry)


def _held(path: "str | Path | container.ProjectFile"
          ) -> "container.ProjectFile":
    from . import container
    return (path if isinstance(path, container.ProjectFile)
            else container.ProjectFile(path))


def what_is_lost(path: "str | Path | container.ProjectFile"
                 ) -> "list[tuple[str, str]] | None":
    """The files kept in a damaged bundle that `salvage` has to leave out, each
    with the step it was in. None if the flow is gone as well. Runs nothing of
    the flow."""
    lost: list[tuple[str, str]] = []
    try:
        text = _project_text(_held(path).left().get, lost)
    except GraphError:
        return None
    return None if text is None else lost


def salvage(path: "str | Path | container.ProjectFile",
            registry: NodeRegistry) -> "Graph | None":
    """The graph out of a bundle `load` called damaged, or None if that part
    of the file is gone too. Reads the file and never writes to it."""
    try:
        text = _project_text(_held(path).left().get, [])
        return None if text is None else _graph_from_text(text, path, registry)
    except (GraphError, KeyError, OSError):
        return None
