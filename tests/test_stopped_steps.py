"""Where there is nothing to show because a step stopped, a dashboard tile and
a report say which one. They asked for a run, of a flow that had just run."""
from __future__ import annotations

import pytest

from flograph.core import NodeStatus, Page, Tile
from flograph.ui import mainwindow as mw
from flograph.ui.dashboard.tile_item import _stale_badge
from flograph.ui.report import render_report
from flograph.ui.stopped import WHERE, stopped_step
from tests.conftest import make_node

SOURCE = '''
NODE = {"label": "Sales", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("table", "dataframe")]}
PARAMS = [{"name": "stop", "type": "bool", "default": True}]
def run(ctx):
    import pandas as pd
    if ctx.params["stop"]:
        raise ValueError("no such file")
    return {"table": pd.DataFrame({"region": ["N", "S"], "sold": [3, 4]})}
'''

#: a step to show: its type, the port on the page and what it needs
TABLE = ("flograph.viz.show_table", "table", {})
SORT = ("flograph.transform.sort", "table", {"by": "sold"})
BARS = {"kind": "bar", "x": "region", "y": "sold"}
SHOWN = [TABLE, SORT,
         ("flograph.viz.card", "value", {"column": "sold", "aggregation": "Sum"}),
         ("flograph.viz.show_plotly", "figure", BARS),
         ("flograph.viz.show_plot", "figure", BARS)]


@pytest.fixture
def flow(qtbot, registry):
    """A window with Sales, which stops, and a dashboard."""
    window = mw.MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    window.graph.add_page(Page(id="page", title="Page", kind="dashboard"))
    sales = make_node(SOURCE, "test.sales")
    sales.id = "sales"
    window.graph.add_node(sales)
    window.page_bar.select_page("page")
    return window


def show(window, type_id, port, params):
    """A step that reads Sales, on the dashboard."""
    node = window.registry.instantiate(type_id)
    window.graph.add_node(node)
    for name, value in params.items():
        window.graph.set_param(node.id, name, value)
    window.graph.set_label(node.id, "Sold")
    window.graph.connect("sales", "table", node.id, "table")
    add_tile(window, node, port)
    return node


def add_tile(window, node, port):
    window.graph.add_tile("page", Tile(id=node.id, node_id=node.id, port=port,
                                       rect=(0, 0, 300, 200)))


def tile(window, node):
    return window._dashboard_pages["page"].scene.tile_items[node.id]


def said(window, node):
    waits = tile(window, node)._waits
    return waits.text() if waits is not None else None


def run(qtbot, window):
    with qtbot.waitSignal(window.engine.run_finished, timeout=20_000):
        window.engine.run_all()


def in_report(window, node):
    page = render_report(f"![[{node.label}]]", window.graph,
                         window.engine.cache)
    return page.document.toPlainText()


@pytest.mark.parametrize("kind", SHOWN, ids=[k[0].split(".")[-1]
                                             for k in SHOWN])
def test_a_page_names_the_step_that_stopped(qtbot, flow, kind):
    node = show(flow, *kind)
    assert "Run the " in said(flow, node)       # there is one to be had
    run(qtbot, flow)
    assert said(flow, node) == (
        f"“Sales” stopped, so there is nothing to show here. {WHERE}")
    text = in_report(flow, node)
    assert "waits for “Sales”, which stopped" in text and WHERE in text

    flow.graph.set_param("sales", "stop", False)
    run(qtbot, flow)
    assert said(flow, node) is None
    assert "stopped" not in in_report(flow, node)


def test_a_step_that_stops_itself(qtbot, flow):
    flow.graph.set_param("sales", "stop", False)
    fine = show(flow, *TABLE)
    flow.graph.set_label(fine.id, "Fine")
    broken = make_node(SOURCE.replace("Sales", "Bought"), "test.bought")
    flow.graph.add_node(broken)
    add_tile(flow, broken, "table")
    run(qtbot, flow)
    assert said(flow, broken).startswith("“Bought” stopped, so")
    assert said(flow, fine) is None
    assert "“Bought” stopped, so there is nothing to show here" \
        in in_report(flow, broken)


def test_one_that_is_switched_off_does_not_blame_another(qtbot, flow):
    """Mending Sales would bring this one nothing."""
    node = show(flow, *TABLE)
    flow.graph.set_active(node.id, False)
    run(qtbot, flow)
    says = "“Sold” is switched off"
    assert said(flow, node) == f"{says}, so there is nothing to show here."
    assert f"{says}, so there is nothing to show here." in in_report(flow, node)
    flow.graph.set_active(node.id, True)
    flow.graph.set_active("sales", False)
    tile(flow, node).refresh_reason()
    says = "“Sales” is switched off, so there is nothing to show here."
    assert said(flow, node) == says
    text = in_report(flow, node)
    assert "it waits for “Sales”, which is switched off." in text
    assert WHERE not in text


def test_an_earlier_result_is_not_called_nothing(qtbot, flow):
    flow.graph.set_param("sales", "stop", False)
    node = show(flow, *TABLE)
    run(qtbot, flow)
    flow.graph.set_param("sales", "stop", True)
    run(qtbot, flow)
    assert said(flow, node) is None
    assert tile(flow, node)._is_stale() and not tile(flow, node)._has_stopped()


def test_the_nearest_and_only_what_it_waits_for(flow):
    graph = flow.graph
    first, second = show(flow, *SORT), show(flow, *TABLE)
    graph.disconnect(graph.input_connection(second.id, "table").id)
    graph.connect(first.id, "table", second.id, "table")
    assert stopped_step(graph, second) is None
    graph.set_status("sales", NodeStatus.ERROR, "no")
    assert stopped_step(graph, second) is graph.nodes["sales"]
    graph.set_status(first.id, NodeStatus.ERROR, "no")
    assert stopped_step(graph, second) is stopped_step(graph, first) is first
    graph.set_status(first.id, NodeStatus.IDLE)
    graph.set_frozen(first.id, True)    # has its result, whatever is above it
    assert stopped_step(graph, second) is None
    assert stopped_step(graph, None) is None


def test_the_word_on_a_tile():
    words = [_stale_badge(updating, stopped)[0] for updating, stopped in (
        (False, False), (False, True), (True, False), (True, True))]
    assert words == ["STALE", "STOPPED", "UPDATING", "UPDATING"]


def test_a_dashboard_that_is_gone_no_longer_listens(qtbot, flow):
    show(flow, *TABLE)
    flow.page_bar.select_page(None)
    flow.graph.remove_page("page")
    run(qtbot, flow)
