"""Cards, previews and report pages read dates written as text the way their
flow does (Graph.date_order), and what the window says of a table fits it.

    04/03/2026   4 March, or 3 April     with the month first the three come
    03/04/2026   3 April, or 4 March     the other way round
    02/05/2026   2 May, or 5 February
"""
import json
import re

import pandas as pd
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QUndoStack
from PySide6.QtWidgets import (
    QApplication, QDialog, QGraphicsScene, QPlainTextEdit, QTableView,
    QWidget)

from flograph.core import Graph, Page, dates
from flograph.core.script import compile_run
from flograph.core.table_format import style_payload
from flograph.core.text_assist import assist_for
from flograph.engine import ExecutionEngine
from flograph.engine.cache import OutputCache
from flograph.engine.introspect import slicer_options
from flograph.ui import controls, data_table
from flograph.ui.canvas import NodeGraphScene
from flograph.ui.inspector.pandas_model import PandasModel, styled_model
from flograph.ui.inspector.view_for import view_for
from flograph.ui.properties.params_panel import ParamsPanel
from flograph.ui.properties.text_popout import TextPopOut
from flograph.ui.report import ReportPage
from flograph.ui.report.layout_job import wait_idle
from flograph.ui.report.render import render_report
from flograph.ui.slicer_list import SlicerPanel
from flograph.ui.spreadsheet import SheetModel, SpreadsheetView
from tests.conftest import FakeContext
from tests.test_what_changed_ui import (  # noqa: F401  (window: a fixture)
    feed, finding, moved, rows, window)

DUE = ["03/04/2026", "02/05/2026", "04/03/2026"]
DAY_FIRST = ["04/03/2026", "03/04/2026", "02/05/2026"]
MONTH_FIRST = DAY_FIRST[::-1]
TABLE = pd.DataFrame({"due": DUE, "qty": [1, 2, 3]})
LATE = "due > 2026-03-15 => "


def flow(order: str = "") -> Graph:
    graph = Graph()
    graph.set_date_order(order)
    return graph


@pytest.fixture
def within(qtbot):
    """What a card or a preview is found in: a window with a flow."""
    kept = []

    def one(graph):
        widget = QWidget()
        widget.graph = graph
        qtbot.addWidget(widget)
        kept.append(widget)
        return widget
    return one


def shown(model, col: int = 0) -> list:
    return [model.data(model.index(r, col)) for r in range(model.rowCount())]


def red(model) -> list:
    """The dates of the rows that a rule fills."""
    return [text for r, text in enumerate(shown(model))
            if model.data(model.index(r, 0), Qt.BackgroundRole) is not None]


# ----------------------------------------------------------------- a table

@pytest.mark.parametrize("order, want", [
    ("", DAY_FIRST), ("day", DAY_FIRST), ("month", MONTH_FIRST)])
def test_a_header_sorts_in_the_flows_order(within, order, want):
    model = PandasModel(TABLE, parent=QTableView(within(flow(order))))
    model.sort(0, Qt.AscendingOrder)
    assert shown(model) == want
    model.sort(0, Qt.DescendingOrder)
    assert shown(model) == want[::-1]
    assert dates.order() == "day"       # that of the thread is as it was


@pytest.mark.parametrize("rules, day, month", [
    ("due sort asc", (DAY_FIRST, []), (MONTH_FIRST, [])),
    (f"{LATE}row red", (DUE, DUE[:2]), (DUE, DUE[2:])),
    (f"{LATE}bg red", (DUE, DUE[:2]), (DUE, DUE[2:])),
])
def test_another_order_is_seen_at_once(within, rules, day, month):
    graph = flow()
    model = styled_model(TABLE, style_payload({"format_rules": rules}),
                         parent=QTableView(within(graph)))
    for order, want in ("day", day), ("month", month), ("day", day):
        graph.set_date_order(order)
        assert (shown(model), red(model)) == want
        QApplication.processEvents()


@pytest.mark.parametrize("order, last, first", [
    ("day", "02/05/2026", "04/03/2026"), ("month", "04/03/2026", "02/05/2026")])
def test_a_total_row_has_the_latest_day_of_the_flow(within, order, last, first):
    graph = flow(order)
    for how, want in ("max", last), ("min", first):
        model = styled_model(
            TABLE.assign(who="Ann"),
            style_payload({"format_rules": f"group who\ndue total {how}"}),
            parent=QTableView(within(graph)))
        name = [model.headerData(c, Qt.Horizontal)
                for c in range(model.columnCount())].index("due")

        def totals():
            return {model.data(model.index(r, name))
                    for r in range(model.rowCount()) if not model.is_data_row(r)}
        assert totals() == {want}
        model.toggle_group(0)
        assert totals() == {want}
        for folded in True, False:
            model.set_all_groups(folded)
            assert totals() == {want}


def test_a_header_sort_is_kept_when_the_order_changes(within):
    graph = flow()
    model = styled_model(TABLE, style_payload({"format_rules": "qty sort asc"}),
                         parent=QTableView(within(graph)))
    model.sort(0, Qt.DescendingOrder)
    QApplication.processEvents()
    graph.set_date_order("month")
    assert shown(model) == MONTH_FIRST[::-1]
    model.sort(0, None)                 # as the table came
    graph.set_date_order("day")
    assert shown(model) == DUE


@pytest.mark.parametrize("column, cells", [
    ("qty", DUE),
    ("due", ["2026-04-03", "2026-05-02", "2026-03-04"]),
    ("due", list(pd.to_datetime(["2026-04-03", "2026-05-02", "2026-03-04"]))),
    ("due", ["Bath", "York", "Ely"]),
])
def test_a_table_that_the_order_says_nothing_of(within, qtbot, column, cells):
    graph = flow()
    table = TABLE.assign(due=cells)
    model = PandasModel(table, parent=QTableView(within(graph)))
    model.sort(list(table).index(column), Qt.AscendingOrder)
    before = shown(model)
    QApplication.processEvents()
    with qtbot.assertNotEmitted(model.modelReset):
        graph.set_date_order("month")
    assert shown(model) == before


def test_a_preview_is_filled_before_it_is_in_its_window(within, qtbot):
    view = view_for(TABLE, style=style_payload({"format_rules": "due sort asc"}))
    table = view if isinstance(view, QTableView) else view.findChild(
        QTableView)
    graph = flow("month")
    dialog = QDialog(within(graph))
    view.setParent(dialog)
    qtbot.waitUntil(lambda: shown(table.model()) == MONTH_FIRST)
    graph.set_date_order("day")
    assert shown(table.model()) == DAY_FIRST


def test_whose_flow_it_is(qtbot, registry):
    graph = flow()
    scene, nobodys = (NodeGraphScene(graph, QUndoStack(), registry=registry),
                      QGraphicsScene())
    card, stray = QWidget(), QWidget()
    view = QTableView(card)
    assert controls.flow_of(view) is None
    scene.addWidget(card)
    nobodys.addWidget(stray)
    assert controls.flow_of(view) is graph
    assert controls.flow_of(QDialog(view)) is graph     # opened from the card
    assert controls.flow_of(stray) is None


def test_a_table_that_is_gone_is_not_asked(within):
    """And a flow does not collect them: a card has a new one every run."""
    graph = flow()
    view = QTableView(within(graph))
    models = [PandasModel(TABLE, parent=view) for _ in range(3)]
    for model in models:
        model.sort(0, Qt.AscendingOrder)
    QApplication.processEvents()
    assert len(graph.events.date_order_changed._subscribers) == 1
    models[0].deleteLater()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    graph.set_date_order("month")
    assert [shown(model) for model in models[1:]] == [MONTH_FIRST] * 2


# ---------------------------------------------------------------- a report

@pytest.mark.parametrize("order, want, late", [
    ("", DAY_FIRST, DAY_FIRST[1:]), ("month", MONTH_FIRST, MONTH_FIRST[2:])])
def test_a_reports_table_goes_by_the_flows_order(registry, order, want, late):
    graph, cache = flow(order), OutputCache()
    node = graph.add_node(registry.instantiate("flograph.viz.show_table"))
    graph.set_label(node.id, "Dues")
    cache.set(node.id, {"table": TABLE, "style": style_payload(
        {"format_rules": f"due sort asc\n{LATE}bg red"})}, 0.0)
    page = render_report("![[Dues|live]]", graph, cache, live=True)
    (_marker, build, *_), = page.live_tables    # built later, when it is saved
    for html in page.document.toHtml(), build():
        cells = [cell for cell in re.findall(r"<td.*?</td>", html, re.S)
                 if "/2026" in cell]
        dues = [re.search(r"\d\d/\d\d/2026", cell)[0] for cell in cells]
        assert dues == want
        assert [due for due, cell in zip(dues, cells)
                if re.search("background|bgcolor", cell)] == late


def test_an_open_report_follows_the_order(qtbot, registry):
    graph, engine = flow("day"), None
    node = graph.add_node(registry.instantiate("flograph.viz.show_table"))
    graph.set_label(node.id, "Dues")
    graph.add_page(Page(id="p", title="R", kind="report", body="![[Dues]]"))
    engine = ExecutionEngine(graph)
    engine.cache.set(node.id, {"table": TABLE, "style": style_payload(
        {"format_rules": "due sort asc"})}, 0.0)
    page = ReportPage(graph, engine, QUndoStack(), "p")
    qtbot.addWidget(page)
    page.show()

    def dues():
        return re.findall(r"\d\d/\d\d/2026",
                          page.preview.document().toPlainText())
    try:
        qtbot.waitUntil(lambda: dues() == DAY_FIRST, timeout=20_000)
        graph.set_date_order("month")
        qtbot.waitUntil(lambda: dues() == MONTH_FIRST, timeout=20_000)
    finally:
        page.dispose()
        wait_idle()


# --------------------------------------------------- the cards that filter

def panel(within, registry, fields: str, frame, order: str = ""):
    graph = flow(order)
    node = graph.add_node(registry.instantiate("flograph.input.input_panel"))
    graph.set_param(node.id, "fields", fields)
    widget = controls.host_control(node, within(graph))
    widget.set_upstream({"data": frame})
    return graph, widget


def test_a_panels_dates_span_what_the_flow_reads(within, registry):
    graph, widget = panel(within, registry, "When = date range due", TABLE,
                          "month")
    span = widget._subs["when"]._params
    assert (span["minimum"], span["maximum"]) == ("2026-02-05", "2026-04-03")
    graph.set_date_order("day")
    span = widget._subs["when"]._params
    assert (span["minimum"], span["maximum"]) == ("2026-03-04", "2026-05-02")


def test_a_panel_says_why_in_words(within, registry):
    due = pd.DataFrame({"due": ["03/04/2026", "04/25/2026"]})
    _graph, widget = panel(within, registry, "When = date range due", due)
    said = widget._problem.text()
    assert "04/25/2026" in said and "Error" not in said.split(":")[0]


def test_an_old_tick_is_on_the_row_that_says_2026(registry):
    """A year was listed as 2026.0 while the column had a blank in it."""
    graph, cache = flow(), OutputCache()
    source = graph.add_node(registry.instantiate("flograph.io.table"))
    slicer = graph.add_node(registry.instantiate("flograph.viz.slicer"))
    graph.connect(source.id, "table", slicer.id, "table")
    graph.set_param(slicer.id, "column", "year")
    cache.set(source.id, {"table": pd.DataFrame(
        {"year": [2025.0, 2026.0, None]})}, 0.0)
    old = {**slicer.params, "selected": json.dumps([["2026.0"]])}
    card = SlicerPanel()
    card.set_options(slicer_options(graph, cache, slicer.id), old)
    assert card.model.paths == [("2026",)]
    card.sync_params({**old, "selected": "[]"})
    assert card.model.paths == []
    card.sync_params(old)
    assert card.model.paths == [("2026",)]


@pytest.mark.parametrize("old, new", [
    ("2026.0", "2026"), ("2026-01-01 00:00:00", "2026-01-01")])
@pytest.mark.parametrize("step, style", [
    ("choice", "dropdown"), ("choice", "buttons"), ("multi_choice", ""),
    ("checklist", "")])
def test_an_old_pick_is_in_the_list(within, registry, step, style, old, new):
    graph = flow()
    node = graph.add_node(registry.instantiate(f"flograph.input.{step}"))
    graph.set_param(node.id, "value",
                    old if step == "choice" else json.dumps([old]))
    if style:
        graph.set_param(node.id, "style", style)
    widget = controls.host_control(node, within(graph))
    told = []
    widget.value_committed.connect(told.append)
    widget.set_upstream({"options": ["2025", new]})
    if step == "choice":
        assert [value for _label, value in widget._entries(node.params)] == [
            "2025", new]
        ticked = widget._read()
    else:
        ticked, = json.loads(widget._read())
        boxes = widget._buttons if step == "multi_choice" else [
            widget._list.item(row) for row in range(widget._list.count())]
        assert [box.text() for box in boxes] == ["2025", new]
    assert ticked == new and not told
    # and what it hands on is what it shows
    out = compile_run(node.spec.source, step)(
        FakeContext(node.params), options=["2025", new])
    assert out == {"value": new if step == "choice" else [new]}


# ---------------------------------------------------- what is typed in a box

DATED = pd.DataFrame({"due": ["03/04/2026", "25/04/2026"]})
ONLY_DAY_FIRST = "due > 2026-01-01 => late"


def test_a_box_is_checked_in_the_flows_order(qtbot, registry):
    graph, cache = flow("day"), OutputCache()
    source = graph.add_node(registry.instantiate("flograph.io.table"))
    node = graph.add_node(registry.instantiate(
        "flograph.transform.conditional_column"))
    graph.connect(source.id, "table", node.id, "table")
    graph.set_param(node.id, "rules", ONLY_DAY_FIRST)
    cache.set(source.id, {"table": DATED}, 0.0)
    panel = ParamsPanel(graph, QUndoStack(), cache=cache)
    qtbot.addWidget(panel)
    panel.set_node(node.id)
    text = panel.findChild(QPlainTextEdit, "param_rules")
    assert text.diagnostics == []
    graph.set_date_order("month")
    said, = text.diagnostics
    assert "25/04/2026" in said.message
    panel.set_node(None)
    panel.set_node(node.id)             # and made while it is month first
    text = panel.findChild(QPlainTextEdit, "param_rules")
    assert len(text.diagnostics) == 1
    graph.set_date_order("day")
    assert text.diagnostics == []


def test_so_is_the_window_a_box_opens_in(within, qtbot):
    graph = flow("month")
    dialog = TextPopOut(
        "Rules", ONLY_DAY_FIRST, sample=DATED, parent=within(graph),
        assist=assist_for("flograph.transform.conditional_column", "rules"))
    qtbot.addWidget(dialog)
    assert "25/04/2026" in dialog.status.text()
    graph.set_date_order("day")
    assert "No problems found" in dialog.status.text()


# --------------------------------------------------------------- the grid

@pytest.mark.parametrize("order, last", [
    ("day", "2026-03-14"), ("month", "2026-12-05")])
def test_the_fill_handle_shows_what_it_will_fill(
        qtbot, monkeypatch, order, last):
    """12/03/2026 is 12 March, or 3 December."""
    model = SheetModel({"version": 2, "columns": [{"name": "due"}],
                        "rows": [["12/03/2026"], [""], [""]]})
    view = SpreadsheetView()
    qtbot.addWidget(view)
    model.setParent(view)
    view.setModel(model)
    model.set_date_order(order)
    view.resize(400, 300)
    view.show()
    said = []
    monkeypatch.setattr(data_table, "show_tooltip",
                        lambda _pos, text, *_args: said.append(text))

    def mouse(kind, pos, button):
        QApplication.sendEvent(view.viewport(), QMouseEvent(
            kind, QPointF(pos), QPointF(view.viewport().mapToGlobal(pos)),
            button, Qt.LeftButton, Qt.NoModifier))
    view._select_block(0, 0, 0, 0)
    end = view.visualRect(model.index(2, 0)).center()
    mouse(QEvent.MouseButtonPress, view.fill_handle_rect().center(),
          Qt.LeftButton)
    mouse(QEvent.MouseMove, QPoint(end), Qt.NoButton)
    assert said[-1] == last
    mouse(QEvent.MouseButtonRelease, QPoint(end), Qt.LeftButton)
    assert model.cell_source(2, 0) == last


# ----------------------------------------------------------- What Changed

def test_what_a_step_left_out_is_in_the_list(window):
    line = "2 rows of amount could not be read as numbers."
    total = moved("Total", "Total", ran={"Total": {"lost": [line],
                                                   "order": ""}})
    dialog = feed(window, total, finding("Rates", ran={
        "Rates": {"lost": [], "order": "day"}}))
    assert rows(dialog)[-2:] == ["Left out by a step (1)", f"Total: {line}"]


def test_what_is_the_same_is_taken_over_with_its_notes(window, monkeypatch):
    taken = []
    monkeypatch.setattr(window, "adopt_checked", taken.append)
    rates = finding("Rates", ran={"Rates": {"lost": ["One."],
                                            "order": "month"}})
    feed(window, rates, moved("Total", "Total"))
    assert taken == [{"Rates": rates}]
