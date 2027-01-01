"""A source file that isn't there when Run looks for it. The last result stands,
green and clean, and it is old: so a tile says STALE, a report "Out of date,
from ...", and so does everything that was made from it."""
from __future__ import annotations

import sys
import time

import pytest

from flograph.core import Graph, NodeStatus, Page, Tile, app_facts
from flograph.engine import ExecutionEngine, page_run
from flograph.engine.scheduler import SourceCheck
from flograph.ui import mainwindow as mw
from flograph.ui.report import render_report

CSV, SORT, TABLE = ("flograph.io.read_csv", "flograph.transform.sort",
                    "flograph.viz.show_table")
YESTERDAY = 86400


class Flow:
    """Sales.csv, read, put in order and shown."""

    def __init__(self, qtbot, registry, tmp_path, graph=None, engine=None):
        self.qtbot, self.registry = qtbot, registry
        self.graph = graph if graph is not None else Graph()
        self.engine = engine or ExecutionEngine(self.graph)
        self.file = tmp_path / "sales.csv"
        self.file.write_text("region,sold\nN,3\nS,4\n")
        self.read = self.add(CSV, "Sales", path=str(self.file))
        self.sort = self.add(SORT, "Sorted", by="sold")
        self.table = self.add(TABLE, "Shown")
        self.graph.connect(self.read, "table", self.sort, "table")
        self.graph.connect(self.sort, "table", self.table, "table")

    def add(self, type_id, label, **params):
        node = self.graph.add_node(self.registry.instantiate(type_id))
        self.graph.set_label(node.id, label)
        for name, value in params.items():
            self.graph.set_param(node.id, name, value)
        return node.id

    def run(self):
        """Run, and the steps that ran for it."""
        ran, over = [], []
        heard = [(self.engine.node_started, lambda n, *_: ran.append(n)),
                 (self.engine.run_finished, over.append),
                 (self.engine.nothing_to_run, over.append)]
        for signal, slot in heard:
            signal.connect(slot)
        self.engine.run_all()
        self.qtbot.waitUntil(lambda: bool(over) and not self.engine.active,
                             timeout=20_000)
        for signal, slot in heard:
            signal.disconnect(slot)
        return ran

    def lose(self):
        kept = self.file.with_suffix(".kept")
        self.file.rename(kept)
        return lambda: kept.rename(self.file)

    @property
    def gone(self):
        return self.engine.missing_files.now()

    @property
    def old(self):
        return self.engine.missing_files.old()


@pytest.fixture
def flow(qtbot, registry, tmp_path):
    flow = Flow(qtbot, registry, tmp_path)
    flow.run()
    return flow


# ----------------------------------------------------------- which are old

def test_all_that_was_made_from_a_file_that_is_gone(flow):
    assert flow.gone == {} and flow.old == frozenset()
    flow.lose()
    assert flow.gone == {}                      # nobody has looked yet
    assert flow.run() == []
    path = str(flow.file)
    assert flow.gone == {flow.read: {"kind": "file", "name": path,
                                     "path": path}}
    assert flow.old == {flow.read, flow.sort, flow.table}
    assert flow.graph.nodes[flow.read].status is NodeStatus.DONE


def test_the_file_is_back_as_it_was(flow):
    """Nothing has to run for that, so no step says it."""
    back = flow.lose()
    flow.run()
    back()
    assert flow.run() == []
    assert flow.gone == {} and flow.old == frozenset()


def test_the_step_reads_another_file(flow, tmp_path):
    flow.lose()
    flow.run()
    other = tmp_path / "other.csv"
    other.write_text("region,sold\nN,5\n")
    flow.graph.set_param(flow.read, "path", str(other))
    assert flow.gone == {}                      # it has to run, and says so
    flow.run()
    assert flow.gone == {} and flow.old == frozenset()


def test_one_that_was_told_to_keep_its_result_is_not_old(flow):
    flow.lose()
    flow.graph.set_frozen(flow.sort, True)
    flow.run()
    assert flow.old == {flow.read}
    flow.graph.set_frozen(flow.sort, False)
    flow.graph.set_manual(flow.table, True)
    assert flow.old == {flow.read, flow.sort}
    flow.graph.set_frozen(flow.read, True)
    assert flow.gone == {} and flow.old == frozenset()


def test_running_after_a_step_takes_nothing_from_it(flow):
    after = flow.add(TABLE, "After")
    typed = flow.add("flograph.io.table", "Typed")
    flow.graph.connect(typed, "table", after, "table")
    flow.graph.connect(flow.sort, "flow", after, "flow")
    flow.run()
    flow.lose()
    flow.run()
    assert flow.old == {flow.read, flow.sort, flow.table}


def test_a_folder_with_nothing_in_it_any_more(flow, tmp_path):
    folder = tmp_path / "months"
    folder.mkdir()
    january = folder / "january.csv"
    january.write_text("a\n1\n")
    several = flow.add("flograph.io.read_csv_folder", "Months",
                       path=str(folder))
    flow.run()
    january.unlink()
    flow.run()
    assert flow.gone[several]["why"] == "empty"
    assert flow.gone[several]["path"] == str(folder)


# --------------------------------------------- one the flow has put away

MOVE = "flograph.automation.file_operations"


def _put_away(flow, tmp_path, **how):
    """Move the file once it was read, as a flow does that empties an inbox."""
    step = flow.add(MOVE, "Put away", **{
        "operation": "move", "source": str(flow.file),
        "destination": str(tmp_path / "done"), "overwrite": True, **how})
    flow.graph.connect(flow.read, "flow", step, "flow")
    return step


@pytest.mark.parametrize("how", [
    {}, {"operation": "delete"},
    {"operation": "rename", "destination": "read.csv"}, {"source": "*.csv"}])
def test_a_file_the_flow_has_put_away_is_not_missing(flow, tmp_path, how):
    if "source" in how:
        how = {"source": str(tmp_path / how["source"])}
    _put_away(flow, tmp_path, **how)
    flow.run()
    assert not flow.file.exists()
    flow.run()
    assert flow.gone == {} and flow.old == frozenset()
    flow.file.write_text("region,sold\nN,9\n")      # the next one comes in
    flow.run()
    assert flow.engine.cache.outputs_for(flow.read)["table"]["sold"][0] == 9
    flow.run()
    assert flow.gone == {}


def test_nor_if_the_step_that_did_it_keeps_no_result(flow, tmp_path):
    step = _put_away(flow, tmp_path)
    flow.graph.set_drop_output(step, True)
    flow.run()
    assert not flow.file.exists() and not flow.engine.cache.has(step)
    flow.run()
    assert flow.gone == {} and flow.old == frozenset()


def test_nor_one_whose_name_comes_by_wire(flow, tmp_path):
    """The one that tells the two of them which it is."""
    pick = flow.add("flograph.input.file_pick", "Pick", value=str(flow.file))
    step = _put_away(flow, tmp_path, source="")
    flow.graph.connect(pick, "value", step, "source")
    flow.graph.set_param(flow.read, "path", "${file}")
    flow.graph.set_param(pick, "variable", "file")
    flow.run()
    assert not flow.file.exists()
    flow.run()
    assert flow.gone == {}


@pytest.mark.parametrize("how", [
    {"dry_run": True}, {"operation": "copy"}, {"source": "other.csv"}])
def test_one_that_went_some_other_way_is(flow, tmp_path, how):
    if "source" in how:
        (tmp_path / "other.csv").write_text("a\n1\n")
        how = {"source": str(tmp_path / "other.csv")}
    _put_away(flow, tmp_path, **how)
    flow.run()
    flow.lose()
    flow.run()
    assert set(flow.gone) == {flow.read}


# --------------------------------------------------- how much work it takes

def _calls(do):
    """How many functions are called for it: the same on every machine."""
    n = 0

    def count(_frame, event, _arg):
        nonlocal n
        n += event == "call"
    before = sys.getprofile()
    sys.setprofile(count)
    try:
        do()
    finally:
        sys.setprofile(before)
    return n


def _many(registry, n):
    """`n` files that are gone, brought together step by step, and `n` steps
    more, each for a tile."""
    graph = Graph()
    engine = ExecutionEngine(graph)

    def add(type_id):
        return graph.add_node(registry.instantiate(type_id)).id
    reads = [add(CSV) for _ in range(n)]
    last = reads[0]
    for read in reads[1:]:
        both = add("flograph.transform.concatenate")
        for source, port in ((last, "top"), (read, "bottom")):
            graph.connect(source, graph.nodes[source].spec.outputs[0].name,
                          both, port)
        last = both
    tiles = [add(TABLE) for _ in range(n)]
    for tile in tiles:
        graph.connect(last, graph.nodes[last].spec.outputs[0].name,
                      tile, "table")
    for node in graph.nodes:
        graph.mark_clean(node)
    engine.missing_files.note(SourceCheck(
        looked=reads, missing=[(read, f"/{read}.csv") for read in reads]))
    return graph, engine.missing_files, tiles


def test_every_tile_can_ask_as_often_as_it_likes(registry):
    """Each does whenever some step is done. With many files, many steps and
    many tiles that must not come to all of them times each other."""
    work = []
    for n in (20, 40):
        graph, files, tiles = _many(registry, n)
        work.append(_calls(files.old))
        assert files.old() == graph.nodes.keys()

        def one_is_done():
            graph.set_status(tiles[0], NodeStatus.RUNNING)
            graph.set_status(tiles[0], NodeStatus.DONE)
            for _tile in tiles:
                files.old()
                files.now()
        assert _calls(one_is_done) < 10 * n
    assert work[1] < 3 * work[0]            # twice as many of everything


def test_who_writes_what_a_page_reads(registry):
    """Not every step that reads held against every one that writes."""
    work = []
    for n in (20, 40):
        graph = Graph()
        for at in range(n):
            for type_id in ("flograph.io.write_csv", CSV):
                step = graph.add_node(registry.instantiate(type_id))
                graph.set_param(step.id, "path", f"out/{at}.csv")
        writes, reads = [
            [node.id for node in graph.nodes.values()
             if (node.type_id == CSV) == reading] for reading in (False, True)]
        flow = page_run.Flow(graph, ExecutionEngine(graph).run_flags(), {})
        assert flow.writers_of(reads, writes) == {
            read: {write} for read, write in zip(reads, writes)}
        work.append(_calls(lambda: flow.writers_of(reads, writes)))
    assert work[1] < 3 * work[0]            # twice as many of both


def test_nothing_is_known_of_the_next_flow(flow):
    flow.lose()
    flow.run()
    flow.engine.missing_files.forget()
    assert flow.gone == {} and flow.old == frozenset()


# ------------------------------------------------------- what a report says

def _report(flow, body="![[Shown]]"):
    return render_report(body, flow.graph, flow.engine.cache)


@pytest.fixture
def known(flow):
    """The facts of the flow come from its engine, as in a window and in a
    run without one."""
    app_facts.set_provider(flow.graph,
                           lambda: app_facts.of_engine(flow.engine))
    return flow


def test_a_report_says_since_when(known):
    flow = known
    assert _report(flow).out_of_date == []
    read_at = flow.engine.cache.get(flow.read).timestamp - YESTERDAY
    flow.engine.cache.get(flow.read).timestamp = read_at
    back = flow.lose()
    flow.run()
    page = _report(flow, "Sold: ![[Sorted]]\n\n![[Shown]]")
    assert page.out_of_date == ["“Sorted” is out of date",
                                "“Shown” is out of date"]
    # put in order today, and still yesterday's figures
    since = f"Out of date, from {app_facts.dated(read_at)}"
    assert since in page.document.toPlainText()
    back()
    flow.run()
    assert _report(flow).out_of_date == []


def test_what_is_missing_from_a_sentence_reads_as_one(known):
    """What there is to say of it is a quote where it has a line to itself."""
    known.engine.cache.evict(known.table)
    known.graph.set_status(known.table, NodeStatus.ERROR, "no")
    said = "⚠ “Shown” stopped, so there is nothing to show here."
    page = _report(known, "Sold: ![[Shown]] So far.\n\n![[Shown]]")
    text = page.document.toPlainText()
    assert text.startswith(f"Sold: {said} So far.") and ">" not in text
    assert text.count(said) == 2


@pytest.mark.parametrize("anyway", [False, True])
def test_save_report_takes_it_for_a_failure(known, tmp_path, anyway):
    """It wrote last month's figures without a word."""
    from flograph.ui.report.node_export import ReportNodeExporter
    known.graph.add_page(Page(id="r", title="June", kind="report",
                              body="![[Shown]]"))
    target = tmp_path / "june.html"
    saver = known.add("flograph.io.save_report", "Save", page="r",
                      path=str(target))
    exporter = ReportNodeExporter(known.engine)
    try:
        known.run()
        assert "Out of date" not in target.read_text(encoding="utf-8")
        target.unlink()
        if anyway:
            known.graph.set_param(saver, "if_errors", "Save anyway")
        known.lose()
        known.graph.mark_dirty(saver)
        known.run()
        assert target.exists() == anyway
        assert not anyway or "Out of date, from " in target.read_text(
            encoding="utf-8")
        assert known.graph.nodes[saver].status is (
            NodeStatus.DONE if anyway else NodeStatus.ERROR)
    finally:
        exporter.close()


def test_the_facts_about_the_flow_count_them(known):
    flow = known
    flow.lose()
    flow.run()
    state = app_facts.state_for(flow.graph)
    assert app_facts.value("out_of_date", flow.graph, state) == "3"
    assert app_facts.status(flow.graph, state).kind == "stale"


def test_a_table_that_is_taken_along_says_so(known):
    from flograph.ui.table_save import _out_of_date
    flow = known
    node = flow.graph.nodes[flow.table]
    assert _out_of_date(flow.graph, flow.engine.cache, node) == ""
    flow.lose()
    flow.run()
    assert _out_of_date(flow.graph, flow.engine.cache, node).startswith(
        "Out of date: a file it was made from wasn't there any more. From ")


# ---------------------------------------------------------- what a tile says

@pytest.fixture
def window(qtbot, registry, tmp_path):
    win = mw.MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    win.flow = Flow(qtbot, registry, tmp_path, win.graph, win.engine)
    win.graph.add_page(Page(id="d", title="Sales"))
    win.graph.add_tile("d", Tile(id="t", node_id=win.flow.table, port="table",
                                 rect=(0, 0, 400, 300)))
    win.page_bar.select_page("d")
    win.flow.run()
    return win


def test_a_tile_is_stale_until_the_file_is_back(qtbot, window):
    flow, page = window.flow, window._dashboard_pages["d"]
    tile = page.scene.tile_items["t"]
    assert not tile._is_stale()
    back = flow.lose()
    flow.run()
    qtbot.waitUntil(tile._is_stale, timeout=20_000)
    assert not tile._has_stopped() and not tile._is_updating()
    back()
    flow.run()
    qtbot.waitUntil(lambda: not tile._is_stale(), timeout=20_000)


def test_a_page_opened_later_says_it_too(qtbot, window):
    window.flow.lose()
    window.flow.run()
    window.graph.add_page(Page(id="e", title="Later"))
    window.graph.add_tile("e", Tile(id="u", node_id=window.flow.table,
                                    port="table", rect=(0, 0, 400, 300)))
    window.page_bar.select_page("e")
    tile = window._dashboard_pages["e"].scene.tile_items["u"]
    qtbot.waitUntil(tile._is_stale, timeout=20_000)


def test_a_report_page_is_drawn_again(qtbot, window):
    window.graph.add_page(Page(id="r", kind="report", title="June",
                               body="![[Shown]]"))
    window.page_bar.select_page("r")
    page = window._dashboard_pages["r"]
    page.refresh_preview()
    assert page.out_of_date == []
    back = window.flow.lose()
    window.flow.run()
    page._preview_stale = False         # it is on show, for a real window
    window.stopped_steps.look()
    qtbot.waitUntil(lambda: page._preview_stale or page._timer.isActive(),
                    timeout=20_000)
    page.refresh_preview()
    assert page.out_of_date == ["“Shown” is out of date"]
    back()


def test_a_copied_figure_goes_with_a_word_of_it(window):
    assert window._if_out_of_date(window.flow.table) == ""
    window.flow.lose()
    window.flow.run()
    assert "out of date" in window._if_out_of_date(window.flow.table)


def test_time_is_told_by_the_reading_and_not_by_the_look(flow):
    """A look that comes to the same again doesn't make it another reading."""
    flow.lose()
    flow.run()
    before = dict(flow.engine.missing_files._gone)
    time.sleep(0.01)
    flow.run()
    assert flow.engine.missing_files._gone == before
