"""Which steps a page is made of: what it shows, and all that this comes from.
No Qt."""
from __future__ import annotations

from itertools import chain
from typing import TYPE_CHECKING, Iterable

from .reportlinks import card_text, embedded_nodes

if TYPE_CHECKING:
    from .graph import Graph, Page


def shown(graph: "Graph", page: "Page") -> list[str]:
    """The steps whose results are on this page, each once and in the page's
    order. A canvas tab shows the steps themselves, and so none of their
    results."""
    return list(dict.fromkeys(chain.from_iterable(parts(graph, page))))


def parts(graph: "Graph", page: "Page") -> list[list[str]]:
    """The same for each tile of a dashboard, or each step a report embeds. A
    report card on a dashboard is there, and so is what it embeds."""
    if page.kind == "report":
        return [[node_id] for node_id in embedded_nodes(graph, page.body)]
    found = []
    for tile in page.tiles.values():
        node = graph.nodes.get(tile.node_id)
        if node is None:
            continue            # deleted: the tile says so itself
        text = card_text(node)
        found.append([node.id] if text is None else
                     [node.id, *embedded_nodes(graph, text, node)])
    return found


def shown_and_above(graph: "Graph", page_ids: Iterable[str]) -> set[str]:
    """What these pages show, and every step that any of it comes from."""
    return graph.with_upstream(
        node_id for page_id in page_ids if page_id in graph.pages
        for node_id in shown(graph, graph.pages[page_id]))
