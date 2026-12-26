"""Finding something in a flow that has outgrown one screen (Ctrl+F).

Find looks in what a person typed or chose, and in the columns and files that
the results have a record of: names, settings changed from their default,
columns where they first appear, files read, the user's own code, notes and
report text. An `Index` holds all of it, one `Entry` for each piece, and `find`
looks through that. It is made afresh each time Find is opened and thrown away
afterwards, so it can't fall behind the flow.

**No password goes into it.** A hit would confirm one even if the row never
showed it, so each text has its secrets replaced before it goes in
(`flograph.secrets`), and nothing but names can be searched until that is done.

A node is matched on its own name first and on its type second: "filter"
should still find the Filter Rows node somebody renamed to "drop cancelled
orders", but it must not outrank a node actually called "Filter".

Kept here rather than in the search bar because the ranking is the part worth
testing, and it needs no Qt to be right.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Iterator, Optional

from . import headings
from .datatypes import PortType
from .page_nav import CANVAS_KIND, split_page_ids
from .registry import fuzzy_score
from .usage import BODY_PARAM, REPORT, REPORT_CARD

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .graph import Graph
    from .node import NodeInstance

#: How much a hit on the node's *type* is worth against a hit on its name.
TYPE_WEIGHT = 0.5

#: What a piece of text is, in the order the results are listed.
NAME, SETTING, COLUMN, FILE, CODE, TEXT = range(6)
#: Names that only have the typed letters somewhere in them, in order: "net"
#: in Convert Types. After everything that really says it.
_LAST = TEXT + 1

#: A text at least this long is a piece of work by itself, and not together
#: with the rest of its step.
_LONG = 2_000

_PICTURE = re.compile(r"data:[\w/+.;=-]*,[A-Za-z0-9+/=%_-]{64,}",
                      re.IGNORECASE)
_CARDS_WITH_TEXT = ("note", REPORT_CARD)
_PAGE_KINDS = {REPORT: "Report page", CANVAS_KIND: "Canvas tab"}


# -------------------------------------------------------------- names alone

def search_nodes(graph: "Graph", query: str) -> list["NodeInstance"]:
    """Nodes matching `query` by name or type, best first.

    An empty query is not "no matches" but "no filter": the whole graph in
    alphabetical order, which is what a search box with nothing typed in it
    should be offering. Ties break on name then id so the list is stable
    while typing rather than reshuffling equal-scoring rows.
    """
    nodes = list(graph.nodes.values())
    if not query.strip():
        return sorted(nodes, key=lambda node: (node.label.casefold(), node.id))
    scored = []
    for node in nodes:
        score = max(fuzzy_score(query, node.label),
                    fuzzy_score(query, node.spec.label) * TYPE_WEIGHT)
        if score > 0:
            scored.append((score, node))
    scored.sort(key=lambda pair: (-pair[0], pair[1].label.casefold(),
                                  pair[1].id))
    return [node for _, node in scored]


# --------------------------------------------------------- what is looked in

@dataclass(slots=True)
class Entry:
    """One piece of text, and where it stands."""
    kind: int
    place: tuple[str, str]      # ("node"|"frame"|"shape"|"page", its id)
    label: str                  # the setting it is in, or what it is
    text: str                   # as shown: secrets masked, pictures cut out
    low: str                    # as searched: letter for letter as long
    param: str = ""             # the setting's name, for Properties
    shown: bool = True          # whether Properties shows that setting now


@dataclass(slots=True)
class Hit:
    """One row of the list: a place, and what matched there, best first."""
    place: tuple[str, str]
    entries: list[Entry]
    asked: str = ""             # what was looked for, as in `Entry.low`


def folded(text: str) -> str:
    """How text is compared: capitals don't count, and a path is the same
    with `\\` and `/`. As long as `text`, so that a position in the one is a
    position in the other."""
    return (text.replace("\u0130", "i").lower().replace("\u03c2", "\u03c3")
            .replace("\\", "/"))


def asked_for(typed: str) -> str:
    """What was typed, as it is looked for. Copy as Path in Explorer puts a
    path in quotes."""
    query = folded(typed.strip())
    if "/" in query and len(query) > 2 and query[0] == query[-1] == '"':
        query = query[1:-1]
    return query


def line_at(text: str, at: int) -> tuple[int, int, str]:
    """`(number, beginning, line)` for the line of `text` that `at` is in."""
    begins = text.rfind("\n", 0, at) + 1
    ends = text.find("\n", at)
    return (text.count("\n", 0, begins) + 1, begins,
            text[begins:ends if ends >= 0 else len(text)])


#: what is put where a pasted picture was
_CUT = "\u2026picture\u2026"


def place_in(original: str, entry: Entry, at: int) -> int:
    """Where position `at` of an entry is in the text it was made from, which
    still has its secrets and pictures. -1 if it is no longer there."""
    from .. import secrets
    since = found = 0
    for piece in re.split(f"{secrets.MARK.pattern}|{_CUT}", entry.text):
        begins = entry.text.index(piece, since)
        found = original.find(piece, found)
        if found < 0 or at < begins + len(piece):
            return found + at - begins if found >= 0 else -1
        since, found = begins + len(piece), found + len(piece)
    return -1


def new_columns(graph: "Graph", results, node_id: str
                ) -> Optional[tuple[list[str], bool]]:
    """The columns a step's result has and none of the tables coming in, and
    whether the columns of all of those are known. None without a result.

    Asks only what the results have on record: nothing is read from disk.
    """
    entry = results.get(node_id)
    given = [entry.columns(port.name) if entry is not None else None
             for port in graph.nodes[node_id].spec.outputs]
    if None in given:           # or it was saved before columns were noted
        return None
    coming: set[str] = set()
    known = True
    for conn in graph.in_connections(node_id):
        if not conn.dst_port:
            continue            # it reads a variable from there
        above = graph.nodes.get(conn.src_node)
        port = above.spec.output(conn.src_port) if above else None
        if port is not None and not _may_be_table(port):
            continue
        result = results.get(conn.src_node)
        columns = result.columns(conn.src_port) if result else None
        if columns is None:
            known = False
        else:
            coming.update(columns)
    # By spelling first: hardly a step changes more than a few headings
    own = {column: None for columns in given for column in columns
           if column not in coming}
    if own:
        coming = {headings.reads(column) for column in coming}
    return ([column for column in dict.fromkeys(map(headings.reads, own))
             if column not in coming], known)


def _may_be_table(port) -> bool:
    return port.type in (PortType.DATAFRAME, PortType.ANY)


class Index:
    """Everything Find looks in, read a small piece at a time so that a big
    flow does not hold the window: call `read_on` until it says it is done.

    `results` is the window's OutputCache. Without one there are no columns
    and no files in it.
    """

    def __init__(self, graph: "Graph", results=None) -> None:
        self.entries: list[Entry] = []
        #: the same, by where they stand
        self.at: dict[tuple[str, str], list[Entry]] = defaultdict(list)
        #: how many steps have a table to give but no result to say which
        #: columns are in it
        self.no_result = 0
        self.done = False
        self._pieces = self._read(graph, results)

    def read_on(self, enough: Callable[[], bool] = lambda: False) -> bool:
        """Read the next piece, and more until `enough()`. True once there is
        nothing left to read."""
        for _ in self._pieces:
            if enough():
                return False
        self.done = True
        return True

    def _add(self, kind: int, place: tuple[str, str], label: str, text: str,
             **more) -> None:
        entry = Entry(kind, place, label, text, _searched(text), **more)
        self.entries.append(entry)
        self.at[place].append(entry)

    def _read(self, graph: "Graph", results) -> Iterator[None]:
        """Yields after each small piece of work. The flow may be edited in
        between, so nothing here goes on from a list of the graph's own."""
        from .. import secrets, sources

        order = graph.topo_order()      # so that stepping goes downstream
        for node_id in order:
            node = graph.nodes[node_id]
            self._add(NAME, ("node", node_id), node.spec.label
                      if node.label_override else "", node.label)
        for frame in graph.frames.values():
            self._add(NAME, ("frame", frame.id), "Frame", frame.title)
        for page in graph.pages.values():
            self._add(NAME, ("page", page.id),
                      _PAGE_KINDS.get(page.kind, "Dashboard page"), page.title)
        named = len(self.entries)
        yield

        # What there is to read. Looking for secrets is the slow part, and
        # `secrets.typed` below does it for the whole flow at once. It
        # remembers what it found in a text, so each step's are looked
        # through here first, a step at a time.
        waiting: list[tuple[tuple, dict, dict]] = []
        for node_id in order:
            node = graph.nodes.get(node_id)
            if node is None:
                continue
            for text, how in _all_texts(node):
                secrets.found_in(text, **how)
                if len(text) >= _LONG:
                    yield
            pieces = list(_typed_into(graph, node))
            said = {folded(piece[0][3]) for piece in pieces}
            pieces += [((FILE, ("node", node_id), "Read", path), {}, {})
                       for path in _files_read(sources, results, node_id)
                       if folded(path) not in said]
            if results is not None:
                columns = new_columns(graph, results, node_id)
                if columns is None:
                    self.no_result += any(
                        map(_may_be_table, node.spec.outputs))
                else:
                    label = ("New column" if columns[1]
                             else "Column in its result")
                    pieces += [((COLUMN, ("node", node_id), label, column),
                                {}, {}) for column in columns[0]]
            waiting += pieces
            yield
        waiting += [((TEXT, ("shape", shape.id), "Text", shape.text), {}, {})
                    for shape in graph.shapes.values() if shape.text]
        waiting += [((TEXT, ("page", page.id), "Report text", page.body),
                     {}, {})
                    for page in graph.pages.values()
                    if page.kind == REPORT and page.body]
        yield

        known = secrets.typed(graph) | secrets.values(graph)
        yield
        # Names are not looked through, only cleared of what is known by now
        for entry in self.entries[:named]:
            if any(value in entry.text for value in known):
                entry.text = secrets.hide(entry.text, known)
                entry.low = _searched(entry.text)
        yield
        for what, how, more in waiting:
            text = secrets.hide(_PICTURE.sub(_CUT, what[3]), known, **how)
            self._add(*what[:3], text, **more)
            yield


def _searched(text: str) -> str:
    """A text as it is searched. What stands for a secret is shown, and can't
    be typed."""
    from .. import secrets
    return folded(secrets.MARK.sub(lambda mark: "\0" * len(mark[0]), text))


def _all_texts(node) -> Iterator[tuple[str, dict]]:
    """Every text `secrets.typed` looks through in a step, a Table's cells and
    settings at their default among them, and how it reads each."""
    from .. import secrets
    for spec in node.spec.params:
        value = node.params.get(spec.name, spec.default)
        if isinstance(value, str) and value:
            yield value, {"strict": secrets.about_headers(spec.name)}
    if node.forked or not node.type_id.startswith("flograph."):
        yield node.source or "", {"code": True}


def _typed_into(graph: "Graph", node) -> Iterator[tuple[tuple, dict, dict]]:
    """What a person typed or chose in one step: `(kind, place, label, text)`,
    how `secrets.hide` is to read it, and what else its Entry says."""
    from .. import secrets
    place = ("node", node.id)
    for spec in node.spec.params:
        value = node.params.get(spec.name, spec.default)
        # A hidden one is edited elsewhere, like the cells of a Table, and
        # may be megabytes; `yes` and `no` are not worth looking for.
        if (spec.hidden or value == spec.default or value is None
                or isinstance(value, bool)):
            continue
        text = _as_shown(graph, spec, value)
        if not text.strip():
            continue
        text = secrets.without_dotted(node, spec, text)
        # Nothing is left to show of one that is hidden as a whole
        if (spec.type == "password" or secrets.is_secret_name(spec.name)
                or secrets.MARK.fullmatch(text)) \
                and not secrets.only_refers(text):
            continue
        note = (node.spec.card in _CARDS_WITH_TEXT and spec.name == BODY_PARAM)
        yield ((TEXT if note else SETTING, place, spec.label or spec.name,
                text), {"strict": secrets.about_headers(spec.name)},
               {"param": spec.name, "shown": spec.visible_for(node.params)})
    if node.description.strip():
        yield (TEXT, place, "Description", node.description), {}, {}
    if node.forked or not node.type_id.startswith(("flograph.", "pack.")):
        yield (CODE, place, "Code", node.source or ""), {"code": True}, {}


def _as_shown(graph: "Graph", spec, value) -> str:
    """A setting as Properties shows it: a step or page it names is stored by
    its id."""
    if spec.type == "node_ref":
        node = graph.nodes.get(value)
        return node.label if node is not None else ""
    if spec.type == "page_ref":
        return ", ".join(graph.pages[page_id].title
                         for page_id in split_page_ids(value)
                         if page_id in graph.pages)
    return str(value)


def _files_read(sources, results, node_id: str) -> list[str]:
    record = results.reads.get(node_id) if results is not None else None
    return list(dict.fromkeys(read["path"] for read in sources.files(record)))


# ------------------------------------------------------------- looking in it

def find(entries: list[Entry], typed: str, kind: Optional[int] = None
         ) -> tuple[list[Hit], Counter]:
    """`(places that match, best first; how many there are of each kind)`.

    One row for each place, however much of it matches. Names come first,
    then the other kinds in their order. Within a kind, a whole word comes
    before part of one ("id" before "width"), a setting that Properties is
    showing before one it isn't, and then it goes by the order of the flow.
    With a `kind`, only what matches of that kind is listed; the count under
    None is of all places. With nothing typed: every step, by name.
    """
    query = asked_for(typed)
    counts: Counter = Counter()
    if not query:
        steps = [e for e in entries if e.kind == NAME and e.place[0] == "node"]
        steps.sort(key=lambda entry: (entry.low, entry.place[1]))
        return [Hit(entry.place, [entry]) for entry in steps], counts

    whole = re.compile(rf"(?<!\w){re.escape(query)}(?!\w)")
    scores: dict[str, tuple[bool, float]] = {}

    def score(name: str) -> tuple[bool, float]:
        """Once for each name: many steps have the same one."""
        found = scores.get(name)
        if found is None:
            low = folded(name)
            found = scores[name] = (query in low or _begins(query, low),
                                    fuzzy_score(query, low))
        return found

    found: dict[tuple[str, str], list] = {}
    for at, entry in enumerate(entries):
        if entry.kind == NAME:
            good, points = score(entry.text)
            if entry.label and entry.place[0] == "node":
                by_type, less = score(entry.label)
                good, points = max(
                    (good, points), (by_type, less * TYPE_WEIGHT))
            if not points:
                continue
            rank = (NAME if good else _LAST, -points, entry.low, at)
        elif query in entry.low:
            rank = (entry.kind, not entry.shown,
                    whole.search(entry.low) is None, at)
        else:
            continue
        found.setdefault(entry.place, []).append((rank, entry))
    rows = []
    for place, matches in found.items():
        counts.update({entry.kind for _, entry in matches})
        if kind is not None:
            matches = [match for match in matches if match[1].kind == kind]
        if matches:
            matches.sort(key=lambda match: match[0])
            rows.append((matches[0][0],
                         Hit(place, [entry for _, entry in matches], query)))
    counts[None] = len(found)
    rows.sort(key=lambda row: row[0])
    return [hit for _, hit in rows], counts


def _begins(query: str, name: str) -> bool:
    """Whether `query` is made of the beginnings of words of `name`, in their
    order: "fr" and "filro" for Filter Rows."""
    query = "".join(query.split())
    reached = {0}
    for word in re.findall(r"[^\W_]+", name):
        for used in tuple(reached):
            for letter in word:
                if query[used:used + 1] != letter:
                    break
                used += 1
                reached.add(used)
    return len(query) in reached
