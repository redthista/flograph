"""Report edges — what makes a node that renders a report page depend on
everything that page shows.

A report *page* names its embeds by label (`![[Sales Chart]]`), which is fine
for a page: it is a view outside the flow, rendered when someone looks. A node
that renders one — Save Report — is *inside* the flow, and there the label
lookup is a dependency the scheduler cannot see. It would run before the chart
it saves was drawn, and never again when the chart changed.

So, exactly as `core.varlinks` does for `${name}`, every embed on the chosen
page becomes a derived, portless edge from the embedded node to the reader.
Unioned into `Graph._iter_edges()`, the reader is then ordered after, dirtied
by and fingerprinted against what its report shows, by machinery that already
exists. A reader declares itself with NODE["reads_report"], naming its
`page_ref` param.

Rebuilt whole on every change that can move it — a node added, removed or
renamed, the reader's page param, the page's text or a report card's — and
cheap when there are no readers, which is almost every project.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from .report import app_only_lines, find_embeds

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .graph import Connection, Graph

REPORT_KIND = "report"

#: A reader whose `if_errors` param says this saves a report even when
#: something it embeds failed or could not be found — the gaps are marked in
#: the file instead. Every other value, and a reader without the param,
#: refuses: a report with a silent hole in it is worse than no report.
ERRORS_PARAM = "if_errors"
SAVE_ANYWAY = "Save anyway"
REFUSE = "Don't save"


def link_id(reader_id: str, source_id: str) -> str:
    return f"report:{reader_id}:{source_id}"


def is_reader(node) -> bool:
    return bool(getattr(node.spec, "reads_report", ""))


def saves_anyway(node) -> bool:
    """Whether this reader is set to save a report that has errors in it."""
    return is_reader(node) and node.params.get(ERRORS_PARAM) == SAVE_ANYWAY


def readers(graph: "Graph") -> list:
    return [n for n in graph.nodes.values() if is_reader(n)]


def page_of(graph: "Graph", node):
    """The report page a reader is set to, or None."""
    page_id = str(node.params.get(node.spec.reads_report) or "")
    page = graph.pages.get(page_id)
    return page if page is not None and page.kind == REPORT_KIND else None


def readers_of(graph: "Graph", page_id: str) -> list[str]:
    """The ids of the readers set to this page."""
    return [n.id for n in readers(graph)
            if str(n.params.get(n.spec.reads_report) or "") == page_id]


def _embeds(text) -> list[tuple[str, str]]:
    """The (name, port) of each embed in what is saved of a text."""
    saved = app_only_lines(str(text or ""), in_app=False)
    return [(e.ref.strip(), e.port.strip()) for e in find_embeds(saved)]


def embed_refs(body: str) -> frozenset:
    """What a page's text can make edges from: the labels its saved form
    embeds. Two bodies with the same set give the same report edges, so a
    keystroke that leaves it alone — almost every one — need not re-derive
    them across the whole graph."""
    return frozenset(ref.casefold() for ref, _port in _embeds(body))


def card_text(node) -> Optional[str]:
    """A report card's own text, which is set as part of any page that
    embeds the card — or None for any other node."""
    if getattr(node.spec, "card", None) != "report":
        return None
    return str(node.params.get("text", "") or "")


def moves_edges(graph: "Graph", node, before) -> bool:
    """Whether a report card's text, which was `before`, now embeds something
    else, and there is a reader for that to matter to."""
    text = card_text(node)
    return (text is not None and _embeds(text) != _embeds(before)
            and bool(readers(graph)))


def nodes_by_label(graph: "Graph") -> dict[str, list]:
    """Every node, filed under its label as an embed is matched to it."""
    filed: dict[str, list] = {}
    for node in graph.nodes.values():
        filed.setdefault(node.label.casefold(), []).append(node)
    return filed


def embedded_nodes(graph: "Graph", body: str, card=None,
                   labels: Optional[dict] = None) -> list[str]:
    """Every node a page's text embeds, by label. A label two nodes share
    names both: the page shows a warning for it, and depending on both is the
    answer that can never be stale.

    A report card among them is set on the page as its text, so what that
    embeds is on the page as well, and so on down. `card` is given when
    `body` is itself the text of one: there, a name that is one of the
    card's inputs is whatever is wired to it. `labels` (nodes_by_label)
    saves going through the whole flow again for each of many texts.

    What a saved report shows, that is: an `apponly::` line never reaches
    the file, and an Action Button is drawn only in the app's preview, so
    neither is something a saver has to wait for or be dirtied by."""
    found: dict[str, None] = {}
    waiting = [(body, card)]
    while waiting:
        body, card = waiting.pop()
        inputs = {port.name for port in card.spec.inputs} if card else ()
        for ref, port in _embeds(body):
            if (port or ref) in inputs:
                wire = graph.input_connection(card.id, port or ref)
                named = [graph.nodes[wire.src_node]] if wire else []
            else:
                if labels is None:
                    labels = nodes_by_label(graph)
                named = labels.get(ref.casefold(), [])
            for node in named:
                if (node.id in found
                        or getattr(node.spec, "card", None) == "button"):
                    continue
                found[node.id] = None
                if card_text(node):
                    waiting.append((card_text(node), node))
    return list(found)


def resolve_report_links(graph: "Graph") -> dict[str, "Connection"]:
    """The full report-edge set for a graph, keyed by edge id.

    Tested against every other edge, as `resolve_var_links` is, so a page
    that embeds its own saver — or something downstream of it — is left
    without that edge instead of closing a loop.
    """
    from .graph import Connection  # local import: graph imports this module

    found = readers(graph)
    if not found:
        return {}
    adjacency: dict[str, set[str]] = {}
    for conn in (*graph.connections.values(), *graph.links.values(),
                 *graph.var_links.values()):
        adjacency.setdefault(conn.src_node, set()).add(conn.dst_node)

    edges: dict[str, "Connection"] = {}
    for node in found:
        page = page_of(graph, node)
        if page is None:
            continue
        for src in embedded_nodes(graph, page.body):
            if src == node.id or _reaches(adjacency, node.id, src):
                continue
            key = link_id(node.id, src)
            edges[key] = Connection(id=key, src_node=src, src_port="",
                                    dst_node=node.id, dst_port="")
            adjacency.setdefault(src, set()).add(node.id)
    return edges


def report_problem(graph: "Graph", node_id: str) -> Optional[str]:
    """Why this reader cannot run, phrased for the user — or None."""
    node = graph.nodes.get(node_id)
    if node is None or not is_reader(node):
        return None
    page_id = str(node.params.get(node.spec.reads_report) or "")
    if not page_id:
        return "not configured: choose the report page to save"
    page = graph.pages.get(page_id)
    if page is None:
        return "not configured: the chosen report page has been deleted"
    if page.kind != REPORT_KIND:
        return f"not configured: {page.title!r} is not a report page"
    looped = [src for src in embedded_nodes(graph, page.body)
              if link_id(node_id, src) not in graph.report_links]
    if looped:
        label = graph.nodes[looped[0]].label
        return (f"not configured: the report embeds {label!r}, which runs "
                f"after this node — saving it here would create a loop")
    return None


def _reaches(adjacency: dict[str, set[str]], start: str, target: str) -> bool:
    seen: set[str] = set()
    stack = [start]
    while stack:
        for nxt in adjacency.get(stack.pop(), ()):
            if nxt == target:
                return True
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return False
