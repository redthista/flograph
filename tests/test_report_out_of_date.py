"""A report never prints an out-of-date figure as if it were current: the
page says so beside it, in every format, and an export of one warns."""
import re
import threading
import time

import pandas as pd
import pytest

from flograph import sources
from flograph.core import Graph, NodeInstance, app_facts, parse_spec
from flograph.core.graph import Page, Tile
from flograph.core.node import NodeStatus
from flograph.core.page_setup import PageSetup
from flograph.engine import ExecutionEngine, scheduler
from flograph.engine.cache import OutputCache
from flograph.ui.report.html import report_html
from flograph.ui.report.render import render_card, render_report

pytestmark = pytest.mark.usefixtures("plain_chart_pictures")

SAVE = "flograph.io.save_report"

#: the 5th of March 2026, at ten past nine in the morning, by the PC's clock
WHEN = time.mktime((2026, 3, 5, 9, 10, 0, 0, 0, -1))
NOTE = "out of date, from 5 Mar 09:10"

SOURCE = """
NODE = {"label": "Source", "category": "Test", "inputs": [],
        "outputs": [("value", "object")]}
PARAMS = [{"name": "away", "type": "string", "default": ""}]
def run(ctx):
    import os
    if os.path.exists(ctx.params["away"]):
        raise RuntimeError("the database is away")
    return {"value": 42}
"""


def drawn():
    from matplotlib.figure import Figure
    figure = Figure(figsize=(4, 2))
    figure.add_subplot().plot([1, 2, 3])
    return figure


def plotly():
    import plotly.graph_objects as go
    return go.Figure(go.Bar(x=["a"], y=[1]))


VALUES = {
    "number": lambda: 3500,
    "table": lambda: pd.DataFrame({"region": ["North"], "n": [3500]}),
    "figure": drawn,
    "web chart": plotly,
    "markdown": lambda: "Sales rose.\n\nCosts did not.",
}


def holding(value):
    """A graph with one node, Sales, that made `value`."""
    graph, cache = Graph(), OutputCache()
    node = graph.add_node(NodeInstance.create(parse_spec(SOURCE, "test.src")))
    graph.set_label(node.id, "Sales")
    cache.set(node.id, {"value": value}, 0.0)
    cache.get(node.id).timestamp = WHEN
    graph.mark_clean(node.id)
    graph.set_status(node.id, NodeStatus.DONE)
    return graph, cache, node


def printed(rendered):
    return rendered.document.toPlainText().replace("\xa0", " ")


def saved(rendered):
    page = re.sub(r"<(style|script).*?</\1>", "",
                  report_html(rendered, "R"), flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>|&nbsp;", " ", page))


@pytest.mark.parametrize("kind", VALUES)
@pytest.mark.parametrize("live", [False, True])
def test_every_kind_of_embed_says_it_is_out_of_date(qapp, kind, live):
    graph, cache, node = holding(VALUES[kind]())
    body = "# Report\n\nSo: ![[Sales]]\n" if kind == "number" \
        else "# Report\n\n![[Sales]]\n"

    now = render_report(body, graph, cache, live=live)
    assert "out of date" not in (printed(now) + saved(now)).lower()
    assert now.out_of_date == []

    graph.mark_dirty(node.id)
    behind = render_report(body, graph, cache, live=live)
    for page in (printed(behind), saved(behind)):
        assert page.lower().count(NOTE.lower()) == 1
    assert behind.out_of_date == ["“Sales” is out of date"]
    # what it last was is still there, and nothing on the page is broken
    assert behind.problems == []
    if kind == "number":
        assert f"So: 3,500  ({NOTE})" in printed(behind)


@pytest.mark.parametrize("trim", ["height=200", "fit"])
def test_a_table_cut_to_size_in_a_column_leaves_the_rest(qapp, trim):
    """The columns are a table themselves, and all of it was replaced: the
    note went, and so did the words on either side."""
    graph, cache, node = holding(pd.DataFrame({"n": range(60)}))
    graph.mark_dirty(node.id)
    page = printed(render_report(
        "```columns 1 1\nBefore\n\n![[Sales|" + trim + "]]\n\nAfter\n---\n"
        "Beside\n```\n\nBelow", graph, cache, setup=PageSetup()))
    places = [page.find(words) for words in (
        "Before", NOTE[1:], "of 60 rows", "After", "Beside", "Below")]
    assert -1 not in places and places == sorted(places)


def test_who_is_marked_and_who_is_a_problem(qapp):
    graph, cache, node = holding(3500)
    body = "![[Sales]] ![[flograph.status]]"

    def page():
        rendered = render_report(body, graph, cache)
        return NOTE in printed(rendered), rendered.out_of_date

    assert page() == (False, [])
    graph.set_status(node.id, NodeStatus.ERROR)
    assert page() == (True, ["“Sales” failed"])
    graph.set_status(node.id, NodeStatus.DONE)
    graph.mark_dirty(node.id)
    assert page() == (True, ["“Sales” is out of date"])
    # waiting to be asked is somebody's choice: said, but nothing is wrong
    graph.set_manual(node.id, True)
    assert page() == (True, [])
    # by its frame, which only the engine's own flags know about
    graph.set_manual(node.id, False)
    app_facts.set_provider(graph, lambda: app_facts.AppState(
        held=lambda node_id: node_id == node.id))
    assert page() == (True, [])
    app_facts.set_provider(graph, None)
    # frozen: the result somebody chose to keep
    graph.set_frozen(node.id, True)
    graph.mark_dirty(node.id)
    assert page() == (False, [])


def test_a_card_reads_it_off_its_wire(qapp, registry):
    graph, cache, node = holding(3500)
    card = graph.add_node(registry.instantiate("flograph.viz.report_card"))
    graph.connect(node.id, "value", card.id, "a")
    graph.mark_dirty(node.id)
    rendered = render_card("Total ![[a]]", graph, cache, card.id)
    assert NOTE in printed(rendered)
    assert rendered.out_of_date == ["“Sales” is out of date"]


@pytest.fixture
def saving(qapp, qtbot, registry, tmp_path):
    """Save Report over a page with one figure, saved once; then the source
    goes away and somebody asks for newer data."""
    from flograph.ui.report.node_export import ReportNodeExporter
    graph = Graph()
    node = graph.add_node(NodeInstance.create(parse_spec(SOURCE, "test.src")))
    graph.set_label(node.id, "Sales")
    graph.set_param(node.id, "away", str(tmp_path / "away"))
    graph.add_page(Page(id="r1", title="Weekly", kind="report",
                        body="Total ![[Sales]]"))
    saver = graph.add_node(registry.instantiate(SAVE))
    graph.set_param(saver.id, "page", "r1")
    target = tmp_path / "r.html"
    graph.set_param(saver.id, "path", str(target))
    engine = ExecutionEngine(graph)
    exporter = ReportNodeExporter(engine)

    def run():
        with qtbot.waitSignal(engine.run_finished, timeout=15000) as said:
            engine.run_all()
        return said.args[0]

    assert run()
    assert "out of date" not in target.read_text(encoding="utf-8")
    target.unlink()
    yield graph, engine, node, saver, target, run, tmp_path / "away"
    exporter.close()


@pytest.mark.parametrize("anyway", [False, True])
def test_save_report_after_a_refresh_that_failed(saving, anyway):
    graph, engine, node, saver, target, run, away = saving
    if anyway:
        graph.set_param(saver.id, "if_errors", "Save anyway")
    away.write_text("")
    engine.refresh([node.id])
    assert not run()
    assert target.exists() == anyway
    if anyway:
        page = target.read_text(encoding="utf-8")
        assert "42" in page and "out of date, from " in page


def test_save_report_with_a_figure_that_waits_to_be_asked(saving):
    graph, engine, node, saver, target, run, _away = saving
    graph.set_manual(node.id, True)
    engine.refresh([node.id])
    graph.mark_dirty(saver.id)
    assert run() and saver.status == NodeStatus.DONE
    page = target.read_text(encoding="utf-8")
    assert "42" in page and "out of date, from " in page


def test_the_window_says_so_and_so_does_an_export(
        qtbot, registry, tmp_path, monkeypatch):
    """A report card and a page, once newer data was asked for and did not
    come: nothing that shows them has run, so nothing else redraws them."""
    from flograph.ui import mainwindow
    win = mainwindow.MainWindow(registry)
    qtbot.addWidget(win)
    node = win.graph.add_node(
        NodeInstance.create(parse_spec(SOURCE, "test.src")))
    win.graph.set_label(node.id, "Sales")
    win.graph.set_param(node.id, "away", str(tmp_path / "away"))
    card = win.graph.add_node(registry.instantiate("flograph.viz.report_card"))
    win.graph.set_param(card.id, "text", "Total ![[Sales]]")
    win.graph.add_page(Page(id="r1", title="Weekly", kind="report",
                            body="Total ![[Sales]]"))

    def run():
        win.action_run.trigger()
        qtbot.waitUntil(lambda: not win.engine.active, timeout=15000)

    def shown():
        return win.scene.node_items[card.id]._report_view.toPlainText()

    run()
    qtbot.waitUntil(lambda: "42" in shown(), timeout=5000)
    assert "out of date" not in shown()
    win.engine.refresh([node.id])
    qtbot.waitUntil(lambda: "out of date" in shown(), timeout=5000)
    (tmp_path / "away").write_text("")
    run()
    qtbot.waitUntil(lambda: "out of date" in shown(), timeout=5000)

    said = []
    monkeypatch.setattr(mainwindow.QMessageBox, "warning",
                        lambda _win, title, text: said.append((title, text)))
    target = tmp_path / "weekly.html"
    monkeypatch.setattr(win, "_save_path_for", lambda *a, **k: str(target))
    win._export_report_html("r1")
    assert said == [("Saved with problems",
                     f"Saved to {target}, but some figures are out of date:"
                     "\n\n• “Sales” failed")]
    assert "out of date, from " in target.read_text(encoding="utf-8")


READ = """
NODE = {"label": "Read", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "path", "type": "file_open", "default": ""}]
def run(ctx):
    with open(ctx.params["path"]) as file:
        return {"value": file.read()}
"""

ADD = """
NODE = {"label": "Add", "category": "Test", "inputs": [("value", "any")],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "more", "type": "int", "default": 1},
          {"name": "gate", "type": "string", "default": ""}]
def run(ctx, value):
    import os, time
    while os.path.exists(ctx.params["gate"]):
        ctx.check_cancelled()
        time.sleep(0.01)
    return {"value": int(value) + ctx.params["more"]}
"""


class Weekly:
    """A window over Read -> Sales, which makes 31, and what reports it."""

    def __init__(self, qtbot, registry, folder):
        from flograph.ui.mainwindow import MainWindow
        self.qtbot, self.win = qtbot, MainWindow(registry)
        qtbot.addWidget(self.win)
        self.graph, self.engine = self.win.graph, self.win.engine
        self.gate = folder / "gate"
        (folder / "read.txt").write_text("30")
        self.read = self.graph.add_node(
            NodeInstance.create(parse_spec(READ, "test.read")))
        self.graph.set_param(self.read.id, "path", str(folder / "read.txt"))
        self.sales = self.graph.add_node(
            NodeInstance.create(parse_spec(ADD, "test.add")))
        self.graph.set_label(self.sales.id, "Sales")
        self.graph.set_param(self.sales.id, "gate", str(self.gate))
        self.graph.connect(self.read.id, "value", self.sales.id, "value")

    def card(self, text, label="Card"):
        card = self.graph.add_node(
            self.win.registry.instantiate("flograph.viz.report_card"))
        self.graph.set_label(card.id, label)
        self.graph.set_param(card.id, "text", text)
        return card

    def run(self):
        self.win.action_run.trigger()
        self.ends()

    def ends(self):
        self.qtbot.waitUntil(lambda: not self.engine.active, timeout=15000)

    def looked(self):
        """The cards have been gone over for whatever was last changed."""
        self.qtbot.waitUntil(
            lambda: not self.win._report_refresh.isActive(), timeout=5000)

    def on_canvas(self, card):
        return self.win.scene.node_items[card.id]._report_view \
            .toPlainText().replace("\xa0", " ")


@pytest.fixture
def weekly(qtbot, registry, tmp_path):
    return Weekly(qtbot, registry, tmp_path)


@pytest.fixture
def slow_drive(monkeypatch):
    """Every look at a source file waits for this event."""
    release = threading.Event()
    real = sources.compare

    def hold():
        monkeypatch.setattr(scheduler, "CHECK_PATIENCE_S", 0.01)
        monkeypatch.setattr(sources, "compare", lambda record, memo=None: (
            release.wait(10), real(record, memo))[1])
        return release
    yield hold
    release.set()


@pytest.mark.parametrize("looking", [False, True])
@pytest.mark.parametrize("text", ["Total ![[a]]", "Total ![[Sales]]"])
def test_a_card_keeps_its_figure_while_a_slider_runs(
        weekly, slow_drive, text, looking):
    """On the canvas and on a dashboard: it said that nothing had run yet
    until the run was over. Also with Run still looking at the files."""
    card = weekly.card(text)
    if "[[a]]" in text:
        weekly.graph.connect(weekly.sales.id, "value", card.id, "a")
    weekly.graph.add_page(Page(id="d1", title="Board"))
    weekly.graph.add_tile("d1", Tile(id="t1", node_id=card.id,
                                     rect=(0, 0, 400, 300)))
    weekly.run()
    weekly.looked()
    tile = weekly.win._dashboard_pages["d1"].scene.tile_items["t1"]

    def shown():
        return (weekly.on_canvas(card), tile._report_view.toPlainText())

    assert shown() == ("Total 31", "Total 31")
    if looking:
        slow_drive()
        weekly.win.action_run.trigger()
        assert weekly.engine.checking
    weekly.gate.write_text("")
    weekly.graph.set_param(weekly.sales.id, "more", 5)
    weekly.engine.run_targets([weekly.sales.id, card.id], reactive=True)
    weekly.looked()
    assert weekly.engine.running
    assert shown() == ("Total 31", "Total 31")
    weekly.gate.unlink()
    weekly.qtbot.waitUntil(lambda: not weekly.engine.running, timeout=15000)
    weekly.qtbot.waitUntil(lambda: shown() == ("Total 35", "Total 35"),
                           timeout=5000)


@pytest.mark.parametrize("where", ["page", "card"])
def test_a_reset_while_the_files_are_looked_at(weekly, slow_drive, where):
    """Stop ended the look with no run to follow, and the note never came,
    nor any for a later Reset."""
    fee = weekly.graph.add_node(NodeInstance.create(
        parse_spec(SOURCE, "test.src")))
    weekly.graph.set_label(fee.id, "Fee")
    card = weekly.card("![[Sales]] ![[Fee]]")
    weekly.graph.add_page(Page(id="r1", title="Weekly", kind="report",
                               body="![[Sales]] ![[Fee]]"))
    weekly.run()
    if where == "page":
        weekly.win.show()
        weekly.win.page_bar.select_page("r1")

    def notes():
        text = weekly.on_canvas(card) if where == "card" else \
            weekly.win._dashboard_pages["r1"].preview.document().toPlainText()
        return text.count("out of date") if "31" in text else None

    weekly.qtbot.waitUntil(lambda: notes() == 0, timeout=5000)
    release = slow_drive()
    weekly.win.action_run.trigger()
    assert weekly.engine.checking
    weekly.engine.refresh([weekly.sales.id])
    weekly.qtbot.waitUntil(lambda: notes() == 1, timeout=5000)
    weekly.win.action_cancel.trigger()
    release.set()
    assert not weekly.engine.active
    weekly.engine.refresh([fee.id])
    weekly.qtbot.waitUntil(lambda: notes() == 2, timeout=5000)


def test_a_card_follows_every_way_of_naming_a_node(weekly):
    """As the page finds it: whatever the capitals, with a space, or in
    another card shown in this one."""
    first = weekly.card("![[Sales]]", "First")
    cards = [first, weekly.card("![[sales]]"), weekly.card("![[ Sales ]]"),
             weekly.card("![[First]]")]
    wired = weekly.card("![[a]]")
    weekly.graph.connect(first.id, "text", wired.id, "a")
    cards.append(wired)

    def shown():
        return {weekly.on_canvas(card) for card in cards}

    weekly.run()
    weekly.qtbot.waitUntil(lambda: shown() == {"31"}, timeout=5000)
    weekly.graph.set_param(weekly.sales.id, "more", 5)
    weekly.run()
    weekly.qtbot.waitUntil(lambda: shown() == {"35"}, timeout=5000)
    weekly.engine.refresh([weekly.sales.id])
    weekly.qtbot.waitUntil(
        lambda: all("out of date" in text for text in shown()), timeout=5000)
