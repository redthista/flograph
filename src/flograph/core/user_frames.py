"""Save a frame and its contents to the user library, and read it back (Qt-free).

A saved frame — a *component* — is a fragment of a flow: one frame, the nodes
inside it, and the wires between them. They live as .floframe files under a
user-writable directory (see `flograph.paths.user_frames_dir`), one file per
component, optionally nested one level deep in a group subdirectory, exactly
as user nodes do:

    <frames_dir>/<stem>.floframe          -> "frame.<stem>"          (ungrouped)
    <frames_dir>/<group>/<stem>.floframe  -> "frame.<group>.<stem>"  (grouped)

Deliberately *not* a node type. A user node is a definition the registry
instantiates; a component is a lump of graph that gets copied in, so it has no
spec, no ports of its own and nothing for `NodeRegistry` to load. It rides the
same shape as the clipboard payload instead, which already knows how to carry
a frame plus its nodes plus their wires.

Inserting one is a copy — every id is freshly minted, and editing the copy
never touches the file. But the copy is stamped with where it came from
(`Frame.source` / `Frame.source_id`) and with two marks. One is the hash of
the file it was made from, which says whether the library has moved on since
(`content_hash`). The other is a hash of the copy as it was put in, which says
whether anybody has changed it (`copy_mark`).
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter
from itertools import combinations
from pathlib import Path
from typing import Iterator, NamedTuple, Optional

FRAME_PREFIX = "frame"
SUFFIX = ".floframe"
#: Bumped only if the payload shape changes incompatibly. Readers accept
#: anything they understand and fall back to defaults, as the project format
#: does — an unknown key is not an error.
FORMAT_VERSION = 1


class UserFrameError(Exception):
    """A user-frame file operation could not be completed."""


# --------------------------------------------------------------- naming utils

def slugify(name: str) -> str:
    """A filesystem/id-safe stem derived from a display name."""
    slug = re.sub(r"[^0-9a-zA-Z]+", "_", name).strip("_").lower()
    return slug or "frame"


def frame_id_for(group: Optional[str], stem: str) -> str:
    if group:
        return f"{FRAME_PREFIX}.{group}.{stem}"
    return f"{FRAME_PREFIX}.{stem}"


def split_frame_id(frame_id: str) -> tuple[Optional[str], str]:
    """(group, stem) for a component id. group is None when ungrouped."""
    parts = frame_id.split(".")
    if len(parts) < 2 or parts[0] != FRAME_PREFIX:
        raise UserFrameError(f"not a user frame id: {frame_id!r}")
    if len(parts) == 2:
        return None, parts[1]
    return parts[1], parts[2]


def path_for(frames_dir: Path, frame_id: str) -> Path:
    group, stem = split_frame_id(frame_id)
    base = frames_dir / group if group else frames_dir
    return base / f"{stem}{SUFFIX}"


# ------------------------------------------------------------- fingerprinting

def _text(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      default=str)


def _hash(value) -> str:
    return hashlib.sha256(_text(value).encode("utf-8")).hexdigest()[:32]


def content_hash(payload: dict, *, ids_as_written: bool = False) -> str:
    """A stable hash of what a component *is*, ignoring where it sits.

    Ids and positions are normalised out: pasting a component moves it and
    regenerates every id, and neither of those means the user changed
    anything. What survives is the shape — node types, their params and code
    overrides, and the wires between them, keyed by the node labels the wires
    join rather than by ids that differ in every copy.

    So a freshly inserted component hashes equal to its library file, and any
    real edit inside it — a param, a code override, a node added or rewired —
    does not. What else can be set on a step is not in it, and cannot be put
    in: this hash is stamped on copies in people's flows, and must not move.
    `copy_mark` covers the rest.

    A From holds the id of its Goto, which is another in every copy, so the
    name of that step stands in for it. `ids_as_written` gives the hash as it
    was before that.
    """
    by_id = {n.get("id"): str(n.get("label") or "")
             for n in payload.get("nodes", [])}

    def params(node: dict) -> dict:
        given = node.get("params") or {}
        return given if ids_as_written else {
            key: ["step", by_id[value]]
            if isinstance(value, str) and value in by_id else value
            for key, value in given.items()}

    nodes = sorted(
        (
            str(n.get("label") or ""),
            str(n.get("type") or ""),
            _text(params(n)),
            str(n.get("code") or ""),
        )
        for n in payload.get("nodes", [])
    )
    wires = sorted(
        (by_id.get(c.get("src", [None])[0], ""), str(c.get("src", [None, ""])[1]),
         by_id.get(c.get("dst", [None])[0], ""), str(c.get("dst", [None, ""])[1]))
        for c in payload.get("connections", [])
    )
    frames = sorted(
        (str(f.get("title") or ""), str(f.get("color") or ""))
        for f in payload.get("frames", [])
    )
    parts = {"nodes": nodes, "wires": wires, "frames": frames}
    # What a model canvas's box calls its inputs and outputs, in the order it
    # shows them. Only where there is a box: the hash of a component without
    # one is stamped on copies in people's flows, and must not move.
    boxes = sorted(
        [str(f.get("title") or ""),
         [[str(p.get("name") or ""), str(p.get("side") or ""),
           by_id.get(p.get("node"), ""), str(p.get("port") or "")]
          for p in f.get("ports") or []]]
        for f in payload.get("frames", []) if f.get("own_canvas")
    )
    if boxes:
        parts["boxes"] = boxes
    return _hash(parts)


#: Settings that steps have got since copies were last stamped with nothing
#: but a `content_hash`, and how they come.
_NEWER = {
    "flograph.connect.rest_paginate": {"first_offset": 0},
    "flograph.transform.conditional_column": {"case_sensitive": False},
    "flograph.transform.group_by": {"results": ""},
    "flograph.transform.join": {"match_blanks": False},
    "flograph.transform.missing_values": {"blank_as_missing": False},
    "flograph.transform.sort": {"text_numbers": "stop and say so"},
}


def stamps(payload: dict) -> Iterator[str]:
    """Every `content_hash` this may have been stamped with, the likeliest
    first. A flow gives a step the settings it lacks when it is opened, and a
    From was once hashed with the id in it: neither is a change that anybody
    made. The settings came one after another, so a copy may have been
    stamped with some of them and without the others.
    """
    nodes = [(n, _NEWER.get(n.get("type"), {}), n.get("params") or {})
             for n in payload.get("nodes", [])]
    untouched = sorted({(n["type"], key) for n, newer, params in nodes
                        for key, value in newer.items()
                        if (key, value) in params.items()})
    for count in range(len(untouched) + 1):
        for lacking in combinations(untouched, count):
            older = {**payload, "nodes": [
                {**n, "params": {
                    key: value for key, value in params.items()
                    if (n.get("type"), key) not in lacking
                    or value != newer[key]}}
                for n, newer, params in nodes]}
            for ids in (False, True):
                yield content_hash(older, ids_as_written=ids)


#: What can be set on a step besides its settings and code, and how each is
#: when nobody has touched it. Where a step stands and how it is drawn are not
#: among them: an update puts those as the component has them.
_USUAL = {"active": True, "manual": False, "bypassed": False,
          "drop_output": False, "exclusive": None, "description": "",
          "color": None, "mark": "", "mark_text": "", "mark_image": ""}


def _set_on(entry: dict) -> dict:
    return {key: entry[key] for key, usual in _USUAL.items()
            if entry.get(key, usual) not in (usual, None, "")}


def _name(step: dict) -> str:
    return str(step.get("label") or step.get("type") or "")


def _drawing(shape: dict) -> list:
    """How a drawing looks, wherever it is."""
    return [float(value) if type(value) is int else value for value in (
        *shape.get("rect", ())[2:],
        *(shape.get(key) for key in (
            "kind", "hidden", "stroke", "fill", "stroke_width", "dashed",
            "text", "text_color", "font_size", "flip")))]


def _settings(payload: dict, usual: dict) -> dict:
    """{step id: [name, type, code, settings]}, leaving out settings at their
    `usual` value ({(type, code): defaults}): a step that got a new setting in
    a later flograph has not been changed by anybody."""
    names = {n["id"]: _name(n) for n in payload.get("nodes", [])}
    found = {}
    for n in payload.get("nodes", []):
        kind = (str(n.get("type") or ""), str(n.get("code") or ""))
        defaults = usual.get(kind, {})
        own = {}
        for key, value in (n.get("params") or {}).items():
            if isinstance(value, str) and value in names:
                own[key] = ["step", names[value]]
            elif (key not in defaults
                  or _text(value) != _text(defaults[key])):
                own[key] = value
        found[n["id"]] = [names[n["id"]], *kind, own]
    return found


def _told_apart(mark: dict, links: list) -> dict:
    """{step id: mark}, each made to depend on the marks of the steps it is
    linked to, and so on through all of them, until that tells no more steps
    apart. `links` are (step, output, step, input).

    A wire that was moved from one step to another just like it shows by this:
    otherwise each of the two is what it was, and so are the ends of the wire.
    """
    while True:
        near: dict = {step: [] for step in mark}
        for src, out, dst, into in links:
            near[src].append(_text(["to", out, into, mark[dst]]))
            near[dst].append(_text(["from", out, into, mark[src]]))
        finer = {step: _hash([mark[step], sorted(near[step])])
                 for step in mark}
        if len(set(finer.values())) == len(set(mark.values())):
            return finer
        mark = finer


def copy_mark(payload: dict, root: str, usual: dict) -> str:
    """A hash of everything in a copy that an update would put back as the
    component has it. `payload` is the copy as the clipboard would carry it,
    `root` the id of its outer frame, whose name, colour and two switches are
    the user's own and not in here; for `usual` see `_settings`.
    """
    nodes = payload.get("nodes", [])
    settings = _settings(payload, usual)
    # a step goes by all there is to it, and by the wires and the names (of a
    # Goto in a From) that join it to others
    ids = {n["id"] for n in nodes}
    links = [(*c["src"], *c["dst"]) for c in payload.get("connections", [])]
    links += [(value, None, n["id"], key) for n in nodes
              for key, value in (n.get("params") or {}).items()
              if isinstance(value, str) and value in ids]
    mark = _told_apart(
        {n["id"]: _hash([settings[n["id"]], _set_on(n)]) for n in nodes},
        [link for link in links if link[0] in ids and link[2] in ids])
    frames = [[
        [] if f["id"] == root else
        [f.get("title"), f.get("color"), f.get("active", True),
         f.get("manual", False)],
        bool(f.get("own_canvas")),
        [[p["name"], p["side"], mark.get(p["node"]), p["port"]]
         for p in f.get("ports") or []],
    ] for f in payload.get("frames", [])]
    # those behind a box. One in an ordinary frame only lies there, and stays
    # where it is through an update
    drawings = [_drawing(s) for s in payload.get("shapes", [])
                if s.get("canvas")]
    return _hash([sorted(map(_text, part))
                  for part in (mark.values(), frames, drawings)])


def own_settings(copy: dict, root: str, library: dict) -> list[str]:
    """The ids of what is set in a copy as neither the component has it nor
    as it comes. For a copy without a `copy_mark`, put in by an earlier
    flograph: something of the kind may well be the user's, who would lose it.
    """
    def differ(kind: str, name, of) -> list[str]:
        there: dict = {}
        for entry in library.get(kind, []):
            there.setdefault(name(entry), []).append(of(entry))
        return [entry["id"] for entry in copy.get(kind, [])
                if entry["id"] != root and any(
                    all(value != other.get(key) for other
                        in there.get(name(entry), []))
                    for key, value in of(entry).items())]

    drawn = [_drawing(s) for s in library.get("shapes", [])]
    return [
        *differ("nodes", _name, _set_on),
        *differ("frames", lambda f: f.get("title"),
                lambda f: _set_on({**f, "color": None})),
        *(s["id"] for s in copy.get("shapes", [])
          if s.get("canvas") and _drawing(s) not in drawn)]


# ---------------------------------------------------------------- an update

class _Item(NamedTuple):
    id: str
    name: str
    what: tuple         # what it is, the closest description first
    behind: bool        # on the canvas behind a box
    x: float
    y: float


def _pair(old: list, new: list, corner: tuple) -> tuple[dict, list]:
    """{new id: old id} for the items that are the same one in both, and the
    old ids of those that only their places told apart.

    They go by name. Of several with one name, those that are what they were
    are paired first, and the rest in the order they stand in, if there are as
    many of them. An item that could be either of two is left out: a wire put
    on the wrong one of them gives wrong figures, and nothing would say so.

    `corner` is how far the frame round them stands from where it stood.
    """
    pairs: dict = {}

    def take(olds, news) -> None:
        pairs.update({b.id: a.id for a, b in zip(olds, news)})

    def waiting() -> list:
        """(old ones, new ones) of each name, without those paired by now."""
        names: dict = {}
        taken = set(pairs.values())
        for side, items in enumerate((old, new)):
            for item in items:
                if item.id not in (taken, pairs)[side]:
                    names.setdefault(item.name, ([], []))[side].append(item)
        return list(names.values())

    for closest in range(len(old[0].what) if old else 0):
        for sides in waiting():
            for what in dict.fromkeys(i.what[closest] for i in sides[0]):
                same = [[i for i in items if i.what[closest] == what]
                        for items in sides]
                if len(same[0]) == len(same[1]) == 1:
                    take(*same)
    for olds, news in waiting():
        if len(olds) == len(news) == 1:
            take(olds, news)

    # How far each stands from where it stood. That is mostly the same for all
    # of them, so the more there are of a move, the better it is vouched for.
    by_id = {item.id: item for item in (*old, *new)}

    def move(a, b) -> tuple:
        return a.behind, b.behind, round(b.x - a.x), round(b.y - a.y)

    moves = Counter([(False, False, *corner), (True, True, 0, 0),
                     *(move(by_id[a], by_id[b]) for b, a in pairs.items())])

    # One that is what another was, but stands where a third did: the one it
    # was may be gone, and the third may have become like it.
    doubtful = {
        b.name for b in new if b.id in pairs and any(
            a.name == b.name and a.id != pairs[b.id]
            and moves[move(a, b)] >= moves[move(by_id[pairs[b.id]], b)]
            for a in old)}
    for new_id in [i for i in pairs if by_id[i].name in doubtful]:
        del pairs[new_id]

    # Of several that are alike, one that is where most others say it is.
    certain = set(pairs)
    common, vouched = moves.most_common(1)[0]
    for olds, news in waiting():
        fits = [(a, b) for a in olds for b in news
                if vouched > 1 and a.name not in doubtful
                and a.what[-1] == b.what[-1] and move(a, b) == common]
        for a, b in fits:
            if sum(a in pair or b in pair for pair in fits) == 1:
                take([a], [b])

    # From left to right and from top to bottom can be two different orders,
    # after one step was nudged. Then the places of the others decide.
    for olds, news in waiting():
        if len(olds) != len(news) or olds[0].name in doubtful or any(
                len({(i.x, i.y) for i in items}) < len(items)
                for items in (olds, news)):
            continue
        across, down = (
            list(zip(sorted(olds, key=key), sorted(news, key=key)))
            for key in (lambda i: (i.x, i.y), lambda i: (i.y, i.x)))
        lead = (sum(moves[move(*pair)] for pair in across)
                - sum(moves[move(*pair)] for pair in down))
        if lead or set(across) == set(down):
            take(*zip(*(across if lead >= 0 else down)))
    return pairs, [pairs[i] for i in pairs if i not in certain]


def carry_over(copy: dict, root: str, library: dict, usual: dict) -> dict:
    """Which of the component's steps, frames and canvases are which of the
    copy's: {"nodes": {library id: copy id}, "frames": …, "canvases": …}. Given
    these ids, the new ones keep whatever leads to them from outside. Under
    "by_place" are the copy's steps that only their places told apart."""
    def steps(payload) -> list:
        settings = _settings(payload, usual)
        fed, feeds = ({n["id"]: [] for n in payload.get("nodes", [])}
                      for _ in range(2))
        for c in payload.get("connections", []):
            (src, out), (dst, into) = c["src"], c["dst"]
            if src in settings and dst in settings:
                fed[dst].append([into, settings[src][0], out])
                feeds[src].append([out, settings[dst][0], into])

        def what(step) -> tuple:
            own, before, after = (
                settings[step], sorted(fed[step]), sorted(feeds[step]))
            # that two are both without a wire says nothing
            return (_text([own, before, after]),
                    _text([own, before]) if before else step,
                    _text([before, after]) if before or after else step,
                    _text(own))

        return [_Item(n["id"], _name(n), what(n["id"]),
                      bool(n.get("canvas")), *n.get("pos", (0.0, 0.0))[:2])
                for n in payload.get("nodes", [])]

    def frames(payload, outer) -> list:
        return [_Item(
            f["id"], str(f.get("title") or ""),
            (_text([f.get("color"), bool(f.get("own_canvas"))]),),
            bool(f.get("canvas")), *f.get("rect", (0.0, 0.0))[:2])
            for f in payload.get("frames", []) if f["id"] != outer]

    entry = outer_frame(library)
    here = next(f["rect"] for f in copy["frames"] if f["id"] == root)
    corner = tuple(round(b - a) for a, b in zip(here, entry["rect"][:2]))
    kept = {entry["id"]: root, **_pair(
        frames(copy, root), frames(library, entry["id"]), corner)[0]}
    canvas = {f["id"]: f.get("own_canvas")
              for payload in (copy, library) for f in payload.get("frames", [])}
    nodes, by_place = _pair(steps(copy), steps(library), corner)
    return {
        "nodes": nodes,
        "by_place": by_place,
        "frames": kept,
        "canvases": {canvas[new]: canvas[old] for new, old in kept.items()
                     if canvas[new] and canvas[old]},
    }


def outer_frame(payload: dict) -> dict:
    """The entry of the frame a component was saved from, not of one inside
    it. A file from before components could nest does not say, and has only
    the one."""
    return next((f for f in payload.get("frames", []) if f.get("root", True)),
                {})


# -------------------------------------------------------------------- reading

def scan(frames_dir: Path) -> list[dict]:
    """Every component in the library: [{id, name, group, path}], sorted.

    A file that will not parse is skipped rather than raising — one bad file
    in the library must not take the whole palette section down with it.
    """
    found: list[dict] = []
    if not frames_dir.is_dir():
        return found
    for path in sorted(frames_dir.glob(f"*{SUFFIX}")):
        entry = _entry(path, None)
        if entry is not None:
            found.append(entry)
    for sub in sorted(p for p in frames_dir.iterdir() if p.is_dir()):
        for path in sorted(sub.glob(f"*{SUFFIX}")):
            entry = _entry(path, sub.name)
            if entry is not None:
                found.append(entry)
    return found


def _entry(path: Path, group: Optional[str]) -> Optional[dict]:
    try:
        payload = read(path)
    except UserFrameError:
        return None
    stem = path.stem
    return {
        "id": frame_id_for(group, stem),
        "name": payload.get("name") or stem,
        "group": group,
        "path": path,
        "fingerprint": content_hash(payload.get("payload", {})),
    }


def read(path: Path) -> dict:
    """Load a .floframe file. Raises UserFrameError if it is not one."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UserFrameError(f"cannot read {path}: {exc}") from None
    if not isinstance(data, dict) or "payload" not in data:
        raise UserFrameError(f"{path} is not a flograph component")
    return data


def file_id(data: dict, frame_id: str) -> str:
    """What a component goes by, whatever its file is called or is put. A file
    from before they had one goes by the name it was first found under."""
    return str(data.get("id") or frame_id)


def find(frames_dir: Path, source: str,
         source_id: str = "") -> Optional[tuple[str, dict]]:
    """(id, file) of the component a copy came from, wherever that is by now,
    or None. A copy made before components had an id knows a name only.

    Another component under the old name is not it, so the name decides only
    where no file says more.
    """
    wanted = source_id or source
    try:
        named = read(path_for(frames_dir, source))
    except UserFrameError:
        named = None
    if named is not None and named.get("id") == wanted:
        return source, named
    moved = []
    # as text first: a right-click must not take a whole library apart
    written = json.dumps(wanted)
    for path in sorted((*frames_dir.glob(f"*{SUFFIX}"),
                        *frames_dir.glob(f"*/*{SUFFIX}"))):
        try:
            if written not in path.read_text(encoding="utf-8"):
                continue
            data = read(path)
        except (OSError, ValueError, UserFrameError):
            continue
        if data.get("id") == wanted:
            group = path.parent.name if path.parent != frames_dir else None
            moved.append((frame_id_for(group, path.stem), data))
    if moved:
        return moved[0] if len(moved) == 1 else None
    if named is not None and file_id(named, source) == wanted:
        return source, named
    return None


# ------------------------------------------------------------- file mutations

def write_user_frame(frames_dir: Path, group: Optional[str], name: str,
                     payload: dict, *, overwrite: bool = False) -> str:
    """Save `payload` (a clipboard-shaped fragment) as a component."""
    group = group or None
    stem = slugify(name)
    dest_dir = frames_dir / group if group else frames_dir
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{stem}{SUFFIX}"
    known = uuid.uuid4().hex
    if dest.exists():
        if not overwrite:
            raise UserFrameError(f"a component already exists at {dest}")
        try:
            # its next version, for the copies of it that there are
            known = file_id(read(dest), frame_id_for(group, stem))
        except UserFrameError:
            pass
    dest.write_text(json.dumps({
        "flograph_component": FORMAT_VERSION,
        "id": known,
        "name": name,
        "payload": payload,
    }, indent=2))
    return frame_id_for(group, stem)


def delete_user_frame(frames_dir: Path, frame_id: str) -> None:
    path = path_for(frames_dir, frame_id)
    if not path.exists():
        raise UserFrameError(f"no such component: {frame_id}")
    path.unlink()


def rename_user_frame(frames_dir: Path, frame_id: str, new_name: str) -> str:
    """Rename a component's file and its display name, same group."""
    group, _stem = split_frame_id(frame_id)
    src = path_for(frames_dir, frame_id)
    if not src.exists():
        raise UserFrameError(f"no such component: {frame_id}")
    data = read(src)
    data["id"] = file_id(data, frame_id)
    data["name"] = new_name
    new_stem = slugify(new_name)
    dest = (frames_dir / group if group else frames_dir) / f"{new_stem}{SUFFIX}"
    if dest != src and dest.exists():
        raise UserFrameError(f"a component already exists at {dest}")
    dest.write_text(json.dumps(data, indent=2), encoding="utf-8")
    if dest != src:
        src.unlink()
    return frame_id_for(group, new_stem)


def move_user_frame(frames_dir: Path, frame_id: str,
                    new_group: Optional[str]) -> str:
    """Move a component into `new_group` (None = ungrouped, top level)."""
    new_group = new_group or None
    old_group, stem = split_frame_id(frame_id)
    if new_group == old_group:
        return frame_id
    src = path_for(frames_dir, frame_id)
    if not src.exists():
        raise UserFrameError(f"no such component: {frame_id}")
    dest_dir = frames_dir / new_group if new_group else frames_dir
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{stem}{SUFFIX}"
    if dest.exists():
        raise UserFrameError(f"a component already exists at {dest}")
    data = read(src)
    if not data.get("id"):
        # its copies know it by where it was until now
        src.write_text(json.dumps({**data, "id": frame_id}, indent=2),
                       encoding="utf-8")
    src.rename(dest)
    return frame_id_for(new_group, stem)
