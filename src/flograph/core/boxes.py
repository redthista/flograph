"""What a box stands for: a frame turned into a model canvas (G13). Qt-free.

A box's steps are not inside it on the canvas. They are on a canvas of their
own, which only the box and the tab onto it lead to, so whatever copies or
deletes a box asks here what belongs to it.
"""
from __future__ import annotations

from typing import Iterable

from .graph import Graph, Page
from .page_nav import CANVAS_KIND


def _drawn(graph: Graph) -> tuple:
    return (graph.nodes, graph.frames, graph.shapes)


def contents(graph: Graph, frame_ids: Iterable[str]) -> tuple:
    """(nodes, frames, shapes) on the canvases these frames stand for, and on
    those of the boxes in there. An ordinary frame adds nothing: what sits
    inside it is for the canvas to say."""
    canvases: set = set()
    waiting = [graph.frames[fid] for fid in frame_ids if fid in graph.frames]
    while waiting:
        canvas = waiting.pop().own_canvas
        if canvas and canvas not in canvases:
            canvases.add(canvas)
            waiting += [f for f in graph.frames.values() if f.canvas == canvas]
    return tuple([item for item in items.values() if item.canvas in canvases]
                 for items in _drawn(graph))


def give_tabs_back(graph: Graph) -> list[str]:
    """Add a tab for every canvas that something is on and nothing leads to,
    and return their ids.

    Deleting a box whose tab was closed used to leave its steps in the flow,
    where Run All went on running them and nobody could get at them.
    """
    reached = {"", *graph.pages,
               *(frame.own_canvas for frame in graph.frames.values())}
    lost = list(dict.fromkeys(
        item.canvas for items in _drawn(graph) for item in items.values()
        if item.canvas not in reached))
    others = list(graph.pages)
    for canvas_id in lost:
        titles = {page.title for page in graph.pages.values()}
        title, n = "Recovered", 1
        while title in titles:
            n += 1
            title = f"Recovered {n}"
        graph.add_page(Page(id=canvas_id, title=title, kind=CANVAS_KIND))
    if lost:
        # beside the Model tab, which is where canvas tabs belong
        graph.reorder_pages(lost + others)
    return lost
