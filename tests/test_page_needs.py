"""Which steps a page shows, and which it needs (core.page_needs)."""
import pytest

from flograph.core import Graph, NodeRegistry, Page, Tile
from flograph.core.page_needs import shown, shown_and_above


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def flow(registry):
    """Two tables that each feed a view, and a report card that is wired to
    the second view and names the first in its text."""
    graph = Graph()

    def step(type_id, label):
        node = graph.add_node(registry.instantiate(type_id))
        graph.set_label(node.id, label)
        return node

    for name in ("Sales", "Costs"):
        table = step("flograph.io.table", name)
        view = step("flograph.viz.show_table", f"{name} view")
        graph.connect(table.id, "table", view.id, "table")
    card = step("flograph.viz.report_card", "Card")
    card.params["text"] = "![[Sales view]]"
    graph.by_name = {n.label: n.id for n in graph.nodes.values()}
    return graph


def _names(graph, ids):
    return [graph.nodes[i].label for i in ids]


def _dashboard(graph, *labels):
    page = graph.add_page(Page(id="d", title="Dashboard"))
    for i, label in enumerate(labels):
        graph.add_tile("d", Tile(id=f"t{i}", node_id=graph.by_name.get(
            label, label), rect=(0, 0, 400, 300)))
    return page


def test_a_dashboard_shows_its_tiles_once_and_in_order(flow):
    page = _dashboard(flow, "Costs view", "Sales", "Costs view")
    assert _names(flow, shown(flow, page)) == ["Costs view", "Sales"]


def test_a_report_card_brings_what_its_text_shows(flow):
    page = _dashboard(flow, "Card")
    assert _names(flow, shown(flow, page)) == ["Card", "Sales view"]


def test_a_tile_whose_step_is_deleted_shows_nothing(flow):
    page = _dashboard(flow, "gone", "Sales")
    assert _names(flow, shown(flow, page)) == ["Sales"]


def test_a_report_shows_what_it_names(flow):
    page = flow.add_page(Page(id="r", kind="report",
                              body="# June\n\n![[Costs view]]\n\n![[Card]]"))
    assert set(_names(flow, shown(flow, page))) == {
        "Costs view", "Card", "Sales view"}


def test_a_canvas_tab_shows_no_results(flow):
    assert shown(flow, flow.add_page(Page(id="c", kind="canvas"))) == []


def test_what_is_above_comes_along(flow):
    _dashboard(flow, "Sales view")
    flow.add_page(Page(id="r", kind="report", body="![[Costs]]"))
    assert set(_names(flow, shown_and_above(flow, ["d"]))) == {
        "Sales view", "Sales"}
    assert set(_names(flow, shown_and_above(flow, ["d", "r", "gone"]))) == {
        "Sales view", "Sales", "Costs"}
    assert shown_and_above(flow, []) == set()
