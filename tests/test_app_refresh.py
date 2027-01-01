"""Refresh in the app view (ui.app_refresh, engine.page_run): what it runs and
asks again, what it leaves, and that the words beside its button are true."""
import json
import os
from datetime import datetime
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QLocale, QObject, QTime

from flograph import places
from flograph.core import Graph, NodeInstance, app_facts, parse_spec
from flograph.core.graph import Page, Tile
from flograph.engine import (
    ExecutionEngine, aside, asking, data_read, page_run)
from flograph.ui import app_refresh
from flograph.ui.app_refresh import PageRefresh, _Came, in_words


def at(month, day, hour=7, minute=2, year=2026):
    return datetime(year, month, day, hour, minute).timestamp()


NOW, OLD, OLDER = at(1, 20, 14, 10), at(1, 5), at(1, 3)
WAIT = 30_000

#: Reads what stands in a file it names in its own way, as another step would
#: read a database: no Run sees that there is anything new. It waits while
#: there is a file "wait" beside it, and stops if there is one called "down".
ASKS = '''
NODE = {"label": "Asks", "category": "Test", "inputs": [("a", "any",
        {"optional": True})], "outputs": [("value", "any")]}
PARAMS = [{"name": "where", "type": "string", "default": ""}]
def run(ctx, a=None):
    import time
    from pathlib import Path
    where = Path(ctx.params["where"])
    while where.with_name("wait").exists():
        ctx.check_cancelled()
        time.sleep(0.01)
    if where.with_name("down").exists():
        raise ConnectionError("nobody there")
    return {"value": int(where.read_text())}
'''
#: Only works out what it is given.
ADDS = '''
NODE = {"label": "Adds", "category": "Test", "inputs": [("a", "any",
        {"optional": True}), ("b", "any", {"optional": True})],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "more", "type": "int", "default": 0}]
def run(ctx, a=None, b=None):
    parts = [int(v["n"].sum()) if hasattr(v, "columns") else int(v)
             for v in (a, b) if v is not None]
    return {"value": sum(parts) + int(ctx.params["more"])}
'''
#: Writes what it is given to a file, and hands it on.
WRITES = '''
NODE = {"label": "Writes", "category": "Test", "inputs": [("a", "any")],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "path", "type": "file_save", "default": ""}]
def run(ctx, a):
    from pathlib import Path
    path = Path(ctx.params["path"])
    if path.with_name("full").exists():
        raise OSError("the disk is full")
    path.write_text(f"n\\n{int(a)}\\n")
    return {"value": a}
'''
#: Does something out there that nobody can take back, and keeps a list of how
#: often. While there is a file "refused" it has done it, and stops for all
#: that.
SENDS = '''
NODE = {"label": "Sends", "category": "Test", "inputs": [("a", "any",
        {"optional": True})], "outputs": [("value", "any")]}
PARAMS = [{"name": "sent", "type": "string", "default": ""}]
def run(ctx, a=None):
    from pathlib import Path
    sent = Path(ctx.params["sent"])
    with sent.open("a") as file:
        file.write(f"{a}\\n")
    if sent.with_name("refused").exists():
        raise ConnectionError("taken, and refused")
    return {"value": a}
'''


class Window(QObject):
    """As much of the window as a Refresh knows of."""

    def __init__(self, graph):
        super().__init__()
        self.graph, self.engine = graph, ExecutionEngine(graph)
        self.app_view = SimpleNamespace(
            on=True, pages=lambda: list(graph.pages.values()))
        self.kept = []
        self.looks = []         # at whether somebody has saved the file since
        self.keeping = SimpleNamespace(
            refreshed=self.kept.append, look=lambda: self.looks.append(1))
        self._cache_save_signals = None
        self.said = []

    def _run_completion(self):
        return 0.5

    def show_status(self, words, _ms=0):
        self.said.append(words)


class Flow:
    def __init__(self, qtbot, registry, folder):
        self.qtbot, self.registry, self.folder = qtbot, registry, folder
        self.graph = Graph()
        self.window = Window(self.graph)
        self.engine = self.window.engine
        app_facts.set_provider(self.graph,
                               lambda: app_facts.of_engine(self.engine))
        self.ran = []
        self.engine.node_started.connect(
            lambda nid, *_: self.ran.append(self.graph.nodes[nid].label))
        self.fresh = PageRefresh(self.window)

    # ............................................................ its steps

    def add(self, label, code, *above, **settings):
        node = self.graph.add_node(
            self.registry.instantiate(code) if code.startswith("flograph.")
            else NodeInstance.create(parse_spec(code, "user.test")))
        self.graph.set_label(node.id, label)
        for name, value in settings.items():
            self.graph.set_param(node.id, name, value)
        for source, port in zip(above, node.spec.inputs):
            self.graph.connect(source.id, source.spec.outputs[0].name,
                               node.id, port.name)
        return node

    def orders(self, label="Orders", number=1, **settings):
        folder = self.folder / label
        folder.mkdir()
        (folder / "now").write_text(str(number))
        return self.add(label, ASKS, where=str(folder / "now"), **settings)

    def says(self, label, number):
        (self.folder / label / "now").write_text(str(number))

    def make(self, label, state):
        (self.folder / label / state).write_text("")

    def unmake(self, label, state):
        (self.folder / label / state).unlink()

    def sends(self, label, *above):
        return self.add(label, SENDS, *above,
                        sent=str(self.folder / f"{label}.sent"))

    def sent(self, label):
        """What it has sent since the last time that this was asked."""
        path = self.folder / f"{label}.sent"
        said = path.read_text().split() if path.exists() else []
        path.unlink(missing_ok=True)
        return said

    def csv(self, label="Sales", name="sales.csv", number=1, saved=OLD):
        path = self.folder / name
        self.save(path, number, saved)
        return self.add(label, "flograph.io.read_csv", path=str(path))

    def save(self, path, number, saved=OLD):
        (self.folder / path).write_text(f"n\n{number}\n")
        os.utime(self.folder / path, (saved, saved))

    # ........................................................... its pages

    def page(self, *nodes, id="p", title="Costs"):
        self.graph.add_page(Page(id=id, title=title))
        for n, node in enumerate(nodes):
            self.graph.add_tile(id, Tile(id=f"{id}{n}", node_id=node.id))

    def report(self, body, id="r"):
        self.graph.add_page(Page(id=id, title="Report", kind="report",
                                 body=body))

    # ........................................................... and runs

    def idle(self):
        self.qtbot.waitUntil(
            lambda: not (self.engine.active or self.engine.pending_request
                         or self.fresh.running), timeout=WAIT)
        self.qtbot.wait(20)     # for what is looked at after that

    def once(self, when=OLD):
        """Everything ran long ago, and the app view is on."""
        self.engine.run_all()
        self.qtbot.waitUntil(lambda: not self.engine.active, timeout=WAIT)
        self.age(when)
        self.ran.clear()
        self.fresh.begin()
        self.idle()

    def age(self, when, *nodes):
        for node in nodes or self.graph.nodes.values():
            if entry := self.engine.cache.get(node.id):
                entry.timestamp = when
            if record := self.engine.cache.reads.get(node.id):
                record["when"] = when

    def refresh(self):
        self.fresh.start()
        assert self.fresh.running
        self.idle()
        return self.fresh.words

    def value(self, node):
        entry = self.engine.cache.get(node.id)
        return entry and entry.outputs["value"]

    def wait_for(self, label):
        self.qtbot.waitUntil(lambda: label in self.ran, timeout=WAIT)


@pytest.fixture
def flow(qtbot, registry, tmp_path, monkeypatch):
    monkeypatch.setattr(app_refresh.time, "time", lambda: NOW)
    monkeypatch.setattr(app_refresh, "clock_time", lambda stamp:
                        datetime.fromtimestamp(stamp).strftime("%H:%M"))
    flow = Flow(qtbot, registry, tmp_path)
    yield flow
    for path in tmp_path.rglob("wait"):
        path.unlink()
    flow.engine.cancel()
    flow.fresh.end()
    qtbot.waitUntil(lambda: not flow.engine.abandoned_nodes, timeout=WAIT)


# ----------------------------------------------------------- what it brings

def test_a_database_is_asked_again(flow):
    """Run All leaves it: nothing on this PC says that it has new rows."""
    orders = flow.orders()
    total = flow.add("Total", ADDS, orders)
    flow.page(total)
    flow.once()
    flow.says("Orders", 5)
    flow.engine.run_all()
    flow.idle()
    assert flow.value(total) == 1 and flow.ran == []
    assert flow.refresh() == "Refreshed at 14:10"
    assert flow.value(total) == 5 and flow.ran == ["Orders", "Total"]
    assert not flow.fresh.amber and flow.fresh.percent == 0
    assert not flow.fresh.behind("p")
    assert flow.window.kept == [[orders.id, total.id]]
    assert flow.engine.anew == set()


def test_one_that_gives_the_same_answer_was_asked_all_the_same(flow):
    total = flow.add("Total", ADDS, flow.orders())
    flow.page(total)
    flow.once()
    assert flow.refresh() == "Refreshed at 14:10"
    assert flow.ran == ["Orders", "Total"]
    assert not flow.fresh.behind("p")


def test_a_file_that_is_the_same_is_not_read_and_the_words_say_so(flow):
    """The feed has stopped. Whoever presses Refresh is to know."""
    total = flow.add("Total", ADDS, flow.csv())
    flow.page(total)
    flow.once()
    assert flow.refresh() == ("Looked at 14:10: nothing new, sales.csv is "
                              "still the one of 5 January")
    assert flow.ran == [] and not flow.fresh.amber
    assert flow.window.kept == []


def test_a_file_that_has_changed_is(flow):
    total = flow.add("Total", ADDS, flow.csv())
    flow.page(total)
    flow.once()
    flow.save("sales.csv", 7, NOW)
    assert flow.refresh() == "Refreshed at 14:10"
    assert flow.value(total) == 7


def test_of_several_files_the_newest_is_told_of(flow):
    flow.page(flow.add("Total", ADDS, flow.csv(),
                       flow.csv("Costs", "costs.csv", saved=OLDER)))
    flow.once()
    assert flow.refresh() == ("Looked at 14:10: nothing new, the newest file "
                              "is still the one of 5 January")


def test_what_was_typed_since_is_worked_out_from_the_old_file(flow):
    """The figures are new. The data is not, and the words don't hide it."""
    total = flow.add("Total", ADDS, flow.csv())
    flow.page(total)
    flow.once()
    flow.graph.set_param(total.id, "more", 10)
    assert flow.refresh() == ("Refreshed at 14:10, sales.csv is still the "
                              "one of 5 January")
    assert flow.value(total) == 11


def test_pages_that_read_nothing(flow):
    flow.page(flow.add("Total", ADDS))
    flow.once()
    assert flow.refresh() == ("Nothing to refresh: these pages read no file "
                              "or database")
    assert not flow.fresh.amber


def test_a_flow_that_never_ran_gets_its_figures(flow):
    total = flow.add("Total", ADDS, flow.csv())
    flow.page(total)
    flow.fresh.begin()
    flow.idle()
    assert flow.fresh.behind("p")
    assert flow.refresh() == "Refreshed at 14:10"
    assert not flow.fresh.behind("p")


# ----------------------------------------------------- what it leaves alone

def test_what_no_page_needs_stays_out_of_it(flow):
    """One that asks and isn't on a page, one that writes, one that sends."""
    orders, other = flow.orders(), flow.orders("Other")
    total = flow.add("Total", ADDS, orders)
    flow.add("Keep", WRITES, total, path=str(flow.folder / "out.csv"))
    flow.add("Tell", "flograph.automation.notify", total)
    flow.page(total)
    flow.fresh.begin()
    assert flow.refresh() == "Refreshed at 14:10"
    assert flow.ran == ["Orders", "Total"]
    assert not (flow.folder / "out.csv").exists() and other.dirty


def test_one_that_writes_and_has_something_after_it_on_a_page_runs(flow):
    keep = flow.add("Keep", WRITES, flow.orders(),
                    path=str(flow.folder / "out.csv"))
    flow.page(flow.add("Total", ADDS, keep))
    flow.once()
    flow.says("Orders", 3)
    assert flow.refresh() == "Refreshed at 14:10"
    assert flow.ran == ["Orders", "Keep", "Total"]


def test_what_is_written_for_a_page_to_read_is_written_first(flow):
    """No wire says that Read back needs what Keep writes. In one Refresh, and
    not only at the next, the new number is there."""
    keep = flow.add("Keep", WRITES, flow.orders(),
                    path=str(flow.folder / "between.csv"))
    read = flow.csv("Read back", "between.csv")
    total = flow.add("Total", ADDS, read)
    flow.page(total)
    flow.once()
    flow.says("Orders", 9)
    assert flow.refresh() == "Refreshed at 14:10"
    assert flow.value(total) == 9
    assert flow.ran == ["Orders", "Keep", "Read back", "Total"]
    assert keep.id in flow.window.kept[0]


def test_what_is_read_from_a_file_that_wasn_t_written_is_old(flow):
    """The step that reads it is up to date with the file. The file isn't."""
    flow.add("Keep", WRITES, flow.orders(),
             path=str(flow.folder / "between.csv"))
    total = flow.add("Total", ADDS, flow.csv("Read back", "between.csv"))
    other = flow.add("Other", ADDS, flow.csv())
    flow.page(total, other)
    flow.once()
    flow.save("between.csv", 1, OLD)
    flow.engine.run_all()
    flow.idle()
    flow.age(OLD)
    (flow.folder / "full").write_text("")
    assert flow.refresh() == ("Refreshed at 14:10, but 1 of 2 tiles is still "
                              "from 5 January")
    assert flow.fresh.amber and total.dirty and flow.value(total) == 1
    (flow.folder / "full").unlink()
    flow.says("Orders", 4)
    assert flow.refresh() == "Refreshed at 14:10"
    assert flow.value(total) == 4 and not flow.fresh.behind("p")


@pytest.mark.parametrize("whole", [True, False])
def test_in_a_flow_that_was_moved(flow, whole):
    """What was read is known by its old place, and is named as ever. A whole
    path still says to write it there: that folder is gone, so the page can't
    be brought up to date, at the first Refresh and at every one after it."""
    maker, mine = flow.folder / "maker", flow.folder / "mine"
    maker.mkdir()
    name = str(maker / "between.csv") if whole else "between.csv"
    flow.graph.place = places.Place(str(maker / "f.flograph"))
    keep = flow.add("Keep", WRITES, flow.orders(), path=name)
    (maker / "between.csv").write_text("n\n1\n")
    total = flow.add("Total", ADDS, flow.add(
        "Read back", "flograph.io.read_csv", path=name))
    flow.page(total)
    flow.once()
    maker.rename(mine)
    flow.graph.place = places.Place(str(mine / "f.flograph"), (str(maker),))
    for number in (5, 6):
        flow.says("Orders", number)
        words = flow.refresh()
        assert flow.fresh.amber == whole == total.dirty == bool(keep.error)
        assert words.startswith("Not refreshed" if whole else "Refreshed at")
        assert flow.value(total) == (1 if whole else number)


def test_a_file_that_was_only_just_chosen_is_written_first_too(flow):
    path = str(flow.folder / "between.csv")
    flow.add("Keep", WRITES, flow.orders(), path=path)
    read = flow.csv("Read back", "old.csv")
    total = flow.add("Total", ADDS, read)
    flow.page(total)
    flow.once()
    flow.says("Orders", 9)
    flow.graph.set_param(read.id, "path", path)
    flow.refresh()
    assert flow.value(total) == 9


def _by_a_file(flow, source, name="between.csv", by=WRITES):
    """Keep writes what `source` has, and Total reads it from there."""
    path = str(flow.folder / name)
    keep = flow.add("Keep", by, source, path=path)
    flow.engine.run_targets([keep.id])
    flow.qtbot.waitUntil(lambda: not flow.engine.active, timeout=WAIT)
    return keep, flow.add("Total", ADDS, flow.add(
        "Read back", "flograph.io.read_csv", path=path))


@pytest.fixture
def between(flow):
    """Keep has written what Read back reads for the page. Slow, on the page
    as well, can take its time meanwhile."""
    keep, total = _by_a_file(flow, flow.orders())
    flow.page(total)
    flow.page(flow.add("Other", ADDS, flow.orders("Slow")), id="q")
    flow.once()
    return flow, keep, total


def _wait_until_written(flow, keep, number):
    flow.qtbot.waitUntil(lambda: flow.value(keep) == number, timeout=WAIT)


def test_stopped_when_it_is_written_and_not_yet_read(between):
    """Both steps are as good as their last run. The figure is the old one."""
    flow, keep, total = between
    flow.says("Orders", 5)
    flow.make("Slow", "wait")
    flow.fresh.start()
    _wait_until_written(flow, keep, 5)
    flow.fresh.stop()
    flow.idle()
    assert flow.value(total) == 1 and total.dirty
    assert flow.fresh.words == ("Stopped at 14:10: 2 of 2 tiles are still "
                                "from 5 January")
    assert flow.fresh.behind("p") and flow.fresh.behind("q")
    flow.unmake("Slow", "wait")
    assert flow.refresh() == "Refreshed at 14:10"
    assert flow.value(total) == 5 and not flow.fresh.behind("p")


@pytest.mark.parametrize("waits", ["Orders", "Slow"])
def test_left_before_what_is_written_is_read(between, waits):
    """The run goes on and writes the file, or has written it already. Nobody
    reads it after that, and the page says so when it is on show again."""
    flow, keep, total = between
    flow.says("Orders", 5)
    flow.make(waits, "wait")
    flow.fresh.start()
    flow.wait_for(waits)
    if waits == "Slow":
        _wait_until_written(flow, keep, 5)
    flow.fresh.end()
    flow.unmake(waits, "wait")
    flow.idle()
    assert flow.value(keep) == 5 and flow.value(total) == 1 and total.dirty
    flow.fresh.begin()
    flow.idle()
    assert flow.fresh.behind("p") and not flow.fresh.behind("q")


def test_left_and_back_again_before_it_is_read(between):
    flow, keep, total = between
    flow.says("Orders", 5)
    flow.make("Slow", "wait")
    flow.fresh.start()
    _wait_until_written(flow, keep, 5)
    flow.fresh.end()
    flow.fresh.begin()
    flow.fresh.start()          # waits for the run that goes on
    flow.qtbot.wait(150)
    flow.fresh.stop()
    flow.idle()
    assert total.dirty and flow.fresh.behind("p")


def test_and_what_is_written_from_that_for_the_next_one(flow):
    """Total is two files behind Orders. Stopped at the first, the second
    isn't written again either."""
    keep, total = _by_a_file(flow, flow.orders())
    _keep, last = _by_a_file(flow, total, "last.csv")
    flow.page(last, flow.add("Other", ADDS, flow.orders("Slow")))
    flow.once()
    flow.says("Orders", 5)
    flow.make("Slow", "wait")
    flow.fresh.start()
    _wait_until_written(flow, keep, 5)
    flow.fresh.stop()
    flow.idle()
    assert last.dirty and flow.fresh.words == (
        "Stopped at 14:10: 2 of 2 tiles are still from 5 January")


def test_what_has_been_read_since_is_not_marked(between):
    """Nor what was looked at and found the same as before."""
    flow, _keep, total = between
    for number in (5, 5):
        flow.says("Orders", number)
        assert flow.refresh() == "Refreshed at 14:10"
        assert flow.value(total) == 5 and not total.dirty


def test_left_when_there_was_nothing_to_write(flow):
    # Keep looks at the disk, so it is always asked; Write CSV is not
    _keep, total = _by_a_file(flow, flow.csv(), by="flograph.io.write_csv")
    flow.page(total, flow.add("Other", ADDS, flow.orders("Slow")))
    flow.once()
    flow.make("Slow", "wait")
    flow.fresh.start()
    flow.wait_for("Slow")
    flow.fresh.end()
    flow.unmake("Slow", "wait")
    flow.idle()
    assert (flow.ran, total.dirty) == (["Slow", "Other"], False)


# .................................................. what a button there runs

def _press(flow, *names, asked=None, again=None):
    ids = [node.id for node in flow.graph.nodes.values()
           if not names or node.label in names]
    flow.fresh.run(app_refresh.Press(
        "Go", ids, ids if asked is None else asked,
        ids if again is None else again))


def test_a_button_writes_first_and_reads_then(between):
    """As a Refresh does. All in one run would read the file from before."""
    flow, keep, total = between
    for number in (5, 6):
        flow.says("Orders", number)
        flow.ran.clear()
        _press(flow)
        flow.idle()
        assert flow.value(total) == flow.value(keep) == number
        assert sorted(flow.ran) == ["Keep", "Orders", "Other", "Read back",
                                    "Slow", "Total"]
    assert not total.dirty and not flow.fresh.behind("p")
    assert keep.id in flow.window.kept[-1]      # there is something to save


def test_one_that_writes_and_does_not_read_says_so(between):
    """The page has the figure from before, and has to say that."""
    flow, keep, total = between
    flow.says("Orders", 5)
    _press(flow, "Orders", "Keep")
    flow.idle()
    assert flow.value(keep) == 5 and flow.value(total) == 1
    assert total.dirty and flow.fresh.behind("p")
    assert not flow.fresh.behind("q")
    assert flow.refresh() == "Refreshed at 14:10"
    assert flow.value(total) == 5 and not flow.fresh.behind("p")


def test_it_leaves_the_mark_of_a_refresh_that_was_stopped(between):
    flow, keep, total = between
    flow.says("Orders", 5)
    flow.make("Slow", "wait")
    flow.fresh.start()
    _wait_until_written(flow, keep, 5)
    flow.fresh.stop()
    flow.unmake("Slow", "wait")
    flow.idle()
    assert flow.fresh.behind("p")
    _press(flow, asked=[], again=[])
    flow.idle()
    assert flow.value(total) == 5 and not flow.fresh.behind("p")


def test_one_pressed_meanwhile_waits_its_turn(between):
    """In a Refresh as in what another button runs. Twice is once, and after
    Stop none of them runs."""
    flow, keep, total = between
    flow.make("Slow", "wait")
    flow.fresh.start()
    # not while Orders is reading what is to be written
    flow.qtbot.waitUntil(lambda: "Keep" in flow.ran and not keep.dirty,
                         timeout=WAIT)
    assert flow.fresh.what == "Refresh"
    flow.says("Orders", 5)
    for _ in range(2):
        _press(flow, "Orders", "Keep")
    flow.unmake("Slow", "wait")
    flow.idle()
    assert flow.value(keep) == 5 and flow.ran.count("Orders") == 2
    assert total.dirty and flow.fresh.words == "Refreshed at 14:10"
    flow.make("Orders", "wait")
    flow.ran.clear()
    _press(flow, "Orders")
    _press(flow, "Total")
    flow.wait_for("Orders")
    assert flow.fresh.what == "Go"      # by the name on the button
    flow.fresh.stop()
    flow.unmake("Orders", "wait")
    flow.idle()
    assert flow.ran == ["Orders"]


def test_a_step_that_runs_only_when_asked_and_a_button(between):
    flow, keep, total = between
    flow.graph.set_manual(keep.id, True)
    for number, asked in ((5, []), (6, [keep.id])):
        flow.says("Orders", number)
        _press(flow, asked=asked)
        flow.idle()
        assert flow.value(total) == (number if asked else 1)


def test_what_was_run_in_the_editing_window(between):
    """Nothing says there that a file is newer than what was read from it. The
    page does, as soon as it is on show."""
    flow, keep, total = between
    flow.fresh.end()
    flow.says("Orders", 5)
    flow.engine.refresh([node.id for node in flow.graph.nodes.values()
                         if node.label == "Orders"])
    flow.engine.run_targets([keep.id])
    flow.idle()
    assert flow.value(keep) == 5 and not total.dirty
    flow.fresh.begin()
    flow.idle()
    assert total.dirty and flow.fresh.behind("p")


def test_a_bypassed_step_reads_no_file(between):
    flow, keep, total = between
    read = next(node for node in flow.graph.nodes.values()
                if node.label == "Read back")
    flow.graph.set_bypassed(read.id, True)
    flow.refresh()
    flow.says("Orders", 5)
    flow.refresh()
    assert flow.value(keep) == 5 and not read.dirty


# ....................................................... once from one press

def test_one_that_is_going_is_not_taken_again(between):
    """Neither a button nor Refresh, and not while it waits for something
    else to end either."""
    flow, keep, total = between
    flow.make("Slow", "wait")
    for again in range(3):
        _press(flow)
        if again:
            assert flow.window.said[-1] == "Go is running already"
        else:
            flow.wait_for("Slow")
    flow.fresh.start()
    assert flow.window.said[-1] == "Go is running already"
    _press(flow, "Orders")
    assert "runs too" in flow.window.said[-1]       # that is another one
    flow.unmake("Slow", "wait")
    flow.idle()
    assert (flow.ran.count("Slow"), flow.ran.count("Orders")) == (1, 2)
    flow.window.said.clear()
    flow.fresh.start()
    flow.fresh.start()
    assert flow.window.said == ["Refresh is running already"]
    flow.idle()
    _press(flow)                # it is over, so this is a new one
    flow.idle()
    assert flow.ran.count("Slow") == 3


def test_nor_one_that_was_left_and_goes_on(flow):
    """Whoever leaves the app view and comes back sees the same button."""
    sends = flow.sends("Mail")
    flow.page(sends, flow.add("Other", ADDS, flow.orders("Slow")))
    flow.once()
    flow.sent("Mail")
    flow.make("Slow", "wait")
    _press(flow)
    flow.qtbot.waitUntil(lambda: not sends.dirty and bool(flow.ran),
                         timeout=WAIT)
    flow.fresh.end()
    flow.fresh.begin()
    _press(flow)
    flow.unmake("Slow", "wait")
    flow.idle()
    assert flow.sent("Mail") == ["None"]


@pytest.fixture
def parts(flow):
    """What is run here has three parts: twice a file is written and read.
    Beside that Mail sends what Orders has, and Rest works with that."""
    orders = flow.orders()
    keep, mid = _by_a_file(flow, orders)
    last_keep, total = _by_a_file(flow, mid, "last.csv")
    rest = flow.add("Rest", ADDS, flow.sends("Mail", orders))
    flow.page(total)
    flow.page(rest, id="q")
    flow.once()
    flow.sent("Mail")
    return flow, orders, total, rest


@pytest.mark.parametrize("press", ["button", "Refresh"])
def test_what_has_failed_is_not_tried_again_in_a_later_part(parts, press):
    """It may have done its work before it stopped. And the last part goes
    well, so somebody has to know of the first."""
    flow, _orders, total, rest = parts
    (flow.folder / "refused").write_text("")
    for number in (5, 6):
        flow.says("Orders", number)
        _press(flow) if press == "button" else flow.fresh.start()
        failed = []
        flow.engine.run_started.connect(
            lambda: failed.append(flow.fresh.failed))
        flow.idle()
        assert flow.sent("Mail") == [str(number)]
        assert [len(names) for names in failed[-2:]] == [1, 1]
        assert flow.value(total) == number and not flow.fresh.behind("p")
        assert rest.dirty and flow.fresh.behind("q")
    (flow.folder / "refused").unlink()
    assert flow.refresh() == "Refreshed at 14:10"       # nothing sticks
    assert flow.sent("Mail") == ["6"] and flow.value(rest) == 6


def test_a_source_that_fails_is_asked_once(parts):
    flow, _orders, total, _rest = parts
    flow.make("Orders", "down")
    _press(flow)
    flow.idle()
    assert flow.ran.count("Orders") == 1 and flow.sent("Mail") == []
    assert total.dirty and flow.fresh.behind("p") and flow.fresh.behind("q")


def test_a_pick_meanwhile_sends_nothing_a_second_time(parts):
    """What was sent is from before the pick. The page says that."""
    flow, orders, total, rest = parts
    pick = flow.add("Pick", ADDS, orders)
    mail = next(node for node in flow.graph.nodes.values()
                if node.label == "Mail")
    flow.graph.connect(pick.id, "value", mail.id, "a")
    flow.page(pick, id="s")
    flow.engine.run_all()
    flow.idle()
    flow.sent("Mail")

    def pick_once(node_id):
        if node_id == rest.id and not picked:
            picked.append(1)
            flow.graph.set_param(pick.id, "more", 100)
            flow.engine.request_run(flow.fresh.running_only(
                [pick.id, *flow.graph.downstream(pick.id)]))
    picked = []
    flow.engine.node_succeeded.connect(pick_once)
    _press(flow)
    flow.idle()
    assert picked and flow.sent("Mail") == ["1"]
    assert flow.value(pick) == 101 and rest.dirty and flow.fresh.behind("q")


def test_nor_does_a_file_that_changes_meanwhile(parts):
    flow, _orders, total, _rest = parts
    sales = flow.csv()
    flow.sends("Post", flow.add("Sum", ADDS, sales))
    flow.engine.run_all()
    flow.idle()
    flow.sent("Post")
    saved = []

    def save_once(node_id):
        if flow.graph.nodes[node_id].label == "Post" and not saved:
            saved.append(1)
            flow.save("sales.csv", 7, NOW)
    flow.engine.node_succeeded.connect(save_once)
    _press(flow)
    flow.idle()
    assert saved and flow.sent("Post") == ["1"]


@pytest.mark.parametrize("dropped", ["Orders", "Mail"])
def test_nor_does_drop_output(flow, dropped):
    """Late needs what is dropped, and the file as well: it runs in the second
    part. What it needs is still there then, and goes after it."""
    orders = flow.orders()
    _keep, total = _by_a_file(flow, orders)
    mail = flow.sends("Mail", orders)
    late = flow.add("Late", ADDS, total, {"Orders": orders,
                                          "Mail": mail}[dropped])
    [node] = [n for n in (orders, mail) if n.label == dropped]
    flow.graph.set_drop_output(node.id, True)
    flow.page(late, flow.add("Rest", ADDS, mail))
    flow.once()
    flow.sent("Mail")
    for press in ("button", "Refresh"):
        flow.says("Orders", 5)
        flow.ran.clear()
        # one that is asked for by name keeps what it has
        _press(flow, asked=[]) if press == "button" else flow.fresh.start()
        flow.idle()
        assert flow.ran.count("Orders") == 1 and flow.sent("Mail") == ["5"]
        assert flow.value(late) == 10 and not flow.fresh.behind("p")
        assert node.released and not flow.engine.cache.has(node.id)


def test_a_report_that_is_saved_with_gaps_still_is(flow):
    """It is saved although Mail failed, and that is no reason to try Mail
    once more."""
    _keep, total = _by_a_file(flow, flow.orders())
    rest = flow.add("Rest", ADDS, flow.sends("Mail"))
    flow.report("![[Total]] ![[Rest]]")
    path = flow.folder / "letter.html"
    save = flow.add("Save it", "flograph.io.save_report", page="r",
                    path=str(path), if_errors="Save anyway")
    flow.page(total)
    flow.fresh.begin()
    (flow.folder / "refused").write_text("")
    _press(flow)
    flow.idle()
    assert flow.sent("Mail") == ["None"]
    assert flow.ran.count("Save it") == 1 and "Rest" not in flow.ran


#: Runs every time and hands a number on once, as a watched folder does with
#: a new file.
HANDS_ON = '''
NODE = {"label": "Hands on", "category": "Test", "always_run": True,
        "inputs": [], "outputs": [("value", "any")]}
PARAMS = [{"name": "where", "type": "string", "default": ""}]
def run(ctx):
    from pathlib import Path
    where = Path(ctx.params["where"])
    number = int(where.read_text())
    where.write_text("0")
    return {"value": number}
'''


def test_what_runs_every_time_does_so_once_in_a_refresh(flow):
    """There is nothing new the second time, and Keep would write that over
    what it wrote the first time, while Read back reads it."""
    new = flow.folder / "new"
    new.write_text("1")
    keep, total = _by_a_file(flow, flow.add("Folder", HANDS_ON,
                                            where=str(new)))
    flow.page(total)
    flow.once()
    for number in (5, 6):
        new.write_text(str(number))
        flow.ran.clear()
        assert flow.refresh() == "Refreshed at 14:10"
        assert flow.ran == ["Folder", "Keep", "Read back", "Total"]
        assert flow.value(total) == flow.value(keep) == number
    # and with every run that comes after it
    new.write_text("7")
    flow.engine.run_all()
    flow.idle()
    assert flow.value(keep) == 7


def test_two_that_read_what_the_other_writes_come_to_an_end(flow):
    first = flow.csv("First", "one.csv")
    second = flow.csv("Second", "two.csv")
    flow.add("To two", WRITES, flow.add("A", ADDS, first),
             path=str(flow.folder / "two.csv"))
    flow.add("To one", WRITES, flow.add("B", ADDS, second),
             path=str(flow.folder / "one.csv"))
    flow.page(first, second)
    flow.once()
    assert flow.refresh()


@pytest.mark.parametrize("how, said", [
    ("frozen", "asked"), ("manual", "asked"), ("active", "asked")])
def test_what_is_held_is_not_asked_and_is_named(flow, how, said):
    orders = flow.orders("Prices")
    flow.page(flow.add("Total", ADDS, orders))
    flow.once()
    setattr(orders, how, how != "active")
    flow.says("Prices", 5)
    assert flow.refresh() == ("Not refreshed at 14:10. Prices was not asked "
                              "again, last read on 5 January.")
    assert flow.ran == [] and flow.fresh.amber


def test_a_frozen_step_in_the_middle(flow):
    """Orders would be asked for nothing: what is below the frozen step goes
    on showing what that one has."""
    clean = flow.add("Clean", ADDS, flow.orders())
    flow.page(flow.add("Total", ADDS, clean), flow.add("Live", ADDS,
                                                       flow.orders("Rates")))
    flow.once()
    clean.frozen = True
    flow.says("Orders", 5)
    flow.says("Rates", 6)
    assert flow.refresh() == ("Refreshed at 14:10. Clean was not run again, "
                              "last read on 5 January.")
    assert flow.ran == ["Rates", "Live"]


def test_one_that_sends_is_named_and_not_asked(flow):
    """A page shows its answer. To ask for a new one would send it again."""
    order = flow.add("Quote", ASKS.replace("import time", (
        "import time, requests\n    if ctx.params['where'] == '-':\n"
        "        requests.post('https://a.example')")), where="x")
    (flow.folder / "now").write_text("1")
    flow.graph.set_param(order.id, "where", str(flow.folder / "now"))
    flow.page(flow.add("Total", ADDS, order))
    flow.once()
    assert flow.refresh() == ("Not refreshed at 14:10. Quote was not asked "
                              "again, last read on 5 January.")
    assert flow.ran == []


# ------------------------------------------------ when it doesn't get there

@pytest.fixture
def nine(flow):
    """Nine tiles: three of Orders and six of a file."""
    orders, sales = flow.orders(), flow.csv()
    flow.page(*(flow.add(f"O{n}", ADDS, orders) for n in range(3)),
              *(flow.add(f"S{n}", ADDS, sales) for n in range(6)))
    flow.once()
    return flow


def test_a_step_that_stops_above_three_of_nine_tiles(nine):
    nine.make("Orders", "down")
    nine.save("sales.csv", 2, NOW)
    assert nine.refresh() == ("Refreshed at 14:10, but 3 of 9 tiles are still "
                              "from 5 January")
    assert nine.fresh.amber and nine.fresh.behind("p")
    nine.unmake("Orders", "down")
    assert nine.refresh() == "Refreshed at 14:10"
    assert not nine.fresh.amber and not nine.fresh.behind("p")


def test_nothing_new_at_all(flow):
    flow.page(flow.add("Total", ADDS, flow.orders()))
    flow.once()
    flow.make("Orders", "down")
    assert flow.refresh() == ("Not refreshed at 14:10: the figures are still "
                              "from 5 January")
    assert flow.fresh.amber


def test_stopped_half_way(nine):
    """Six are new and stay. Nobody is told that the other three are."""
    nine.make("Orders", "wait")
    nine.save("sales.csv", 2, NOW)
    nine.fresh.start()
    nine.qtbot.waitUntil(lambda: sum(
        nine.value(n) == 2 for n in nine.graph.nodes.values()
        if n.label.startswith("S")
        and nine.engine.cache.get(n.id).outputs.keys() == {"value"}) == 6,
        timeout=WAIT)
    assert nine.fresh.running and not nine.fresh.behind("p")
    nine.qtbot.waitUntil(lambda: 0 < nine.fresh.percent < 100, timeout=WAIT)
    nine.fresh.stop()
    nine.idle()
    assert nine.fresh.words == ("Stopped at 14:10: 3 of 9 tiles are still "
                                "from 5 January")
    assert nine.fresh.amber and nine.fresh.behind("p")
    assert len(nine.window.kept[0]) == 7


def test_stop_by_the_window_s_own_button_is_the_same(nine):
    nine.make("Orders", "wait")
    nine.fresh.start()
    nine.wait_for("Orders")
    nine.engine.cancel()
    nine.idle()
    assert nine.fresh.words == ("Stopped at 14:10: 3 of 9 tiles are still "
                                "from 5 January")


def test_it_looks_whether_somebody_saved_the_file_since(flow):
    flow.page(flow.add("Total", ADDS, flow.csv()))
    flow.once()
    assert not flow.window.looks
    flow.fresh.start()
    assert flow.window.looks == [1]
    flow.idle()


def test_stopped_before_it_began(flow):
    """There was a run to wait for. Nothing is behind, and nothing was looked
    at either."""
    flow.page(flow.add("Total", ADDS, flow.csv()))
    other = flow.orders("Other")
    flow.once()
    flow.make("Other", "wait")
    flow.engine.refresh([other.id])
    flow.engine.run_targets([other.id])
    flow.fresh.start()
    flow.qtbot.wait(150)
    assert flow.fresh.running and flow.fresh.percent == 0
    flow.fresh.stop()
    flow.idle()
    assert flow.fresh.words == ("Stopped at 14:10, before everything was "
                                "looked at")
    assert flow.fresh.amber


def test_a_source_file_that_is_gone(flow):
    """The step keeps its last result and is as good as up to date. The tile
    is neither."""
    flow.page(flow.add("Total", ADDS, flow.csv()))
    flow.once()
    (flow.folder / "sales.csv").unlink()
    assert flow.refresh() == ("Not refreshed at 14:10: the figures are still "
                              "from 5 January")
    assert flow.fresh.amber and flow.fresh.behind("p")


def test_it_goes_through_the_flow_a_few_times_however_long_that_is(
        flow, monkeypatch):
    """And not once for each step, or for each tile that is out of date."""
    began = []
    real = data_read.made_at
    monkeypatch.setattr(data_read, "made_at", lambda *args: (
        began.append(1), real(*args))[1])
    last, tiles, work = flow.csv(), [], []
    flow.page()
    for n in range(12):
        last = flow.add(f"S{n}", ADDS, last)
        flow.graph.add_tile("p", Tile(id=f"t{n}", node_id=last.id))
        tiles.append(last)
        if n in (3, 11):
            flow.once()
            (flow.folder / "sales.csv").rename(flow.folder / "away.csv")
            began.clear()
            assert flow.refresh().startswith("Not refreshed at 14:10")
            work.append(len(began))
            (flow.folder / "away.csv").rename(flow.folder / "sales.csv")
    assert work[0] == work[1] < 10


def test_an_older_file_is_none(flow):
    """It is not read, so the figures are from the one that isn't here."""
    maker, mine = flow.folder / "maker", flow.folder / "mine"
    maker.mkdir()
    flow.graph.place = places.Place(str(maker / "f.flograph"))
    flow.page(flow.add("Total", ADDS, flow.csv(name="maker/sales.csv")))
    flow.once()
    maker.rename(mine)
    flow.graph.place = places.Place(str(mine / "f.flograph"), (str(maker),))
    flow.save("mine/sales.csv", 7, OLDER)
    assert flow.refresh() == ("Not refreshed at 14:10: the figures are still "
                              "from 5 January")
    assert flow.fresh.amber
    flow.save("mine/sales.csv", 8, NOW)
    assert flow.refresh() == "Refreshed at 14:10" and not flow.fresh.amber


def test_what_was_said_of_a_file_ends_when_another_is_read(flow):
    """Somebody chose one: the words would be of the one from before."""
    read = flow.csv()
    total = flow.add("Total", ADDS, read)
    flow.page(total)
    flow.once()
    assert flow.refresh() == ("Looked at 14:10: nothing new, sales.csv is "
                              "still the one of 5 January")
    flow.graph.set_param(total.id, "more", 1)       # a pick, and no file
    flow.engine.request_run([total.id])
    flow.idle()
    assert flow.fresh.words.startswith("Looked at 14:10")
    flow.save("other.csv", 7)
    flow.graph.set_param(read.id, "path", str(flow.folder / "other.csv"))
    flow.engine.request_run([read.id, total.id])
    flow.idle()
    assert flow.value(total) == 8 and flow.fresh.words == ""


def test_nor_that_a_step_was_not_asked_once_it_was(flow):
    prices = flow.orders("Prices")
    total = flow.add("Total", ADDS, flow.csv(), prices)
    flow.page(total)
    flow.graph.set_frozen(prices.id, True)
    flow.once()
    flow.save("sales.csv", 3, NOW)
    assert flow.refresh().startswith("Refreshed at 14:10. Prices was not "
                                     "asked again")
    flow.graph.set_frozen(prices.id, False)
    flow.engine.refresh([prices.id])
    flow.engine.request_run([prices.id, total.id])
    flow.idle()
    assert flow.fresh.words == "Refreshed at 14:10"


# ------------------------------------------------- with something else going

def test_it_waits_for_the_run_that_is_going(flow):
    orders = flow.orders()
    total = flow.add("Total", ADDS, orders)
    flow.page(total)
    flow.once()
    flow.make("Orders", "wait")
    flow.engine.refresh([orders.id])
    flow.engine.run_all()
    flow.wait_for("Orders")
    flow.fresh.start()
    flow.fresh.start()
    flow.says("Orders", 8)
    flow.unmake("Orders", "wait")
    flow.idle()
    assert flow.fresh.words == "Refreshed at 14:10"
    assert flow.value(total) == 8 and flow.ran.count("Orders") == 2


def test_and_for_a_save(flow):
    flow.page(flow.add("Total", ADDS, flow.orders()))
    flow.once()
    flow.window._cache_save_signals = object()
    flow.fresh.start()
    flow.qtbot.wait(150)
    assert flow.fresh.running and flow.ran == []
    flow.window._cache_save_signals = None
    flow.idle()
    assert flow.ran == ["Orders", "Total"]


def test_a_pick_meanwhile_is_part_of_it(flow):
    """The words come when the figures go with what is picked."""
    total = flow.add("Total", ADDS, flow.orders())
    flow.page(total)
    flow.once()
    flow.make("Orders", "wait")
    flow.fresh.start()
    flow.wait_for("Orders")
    flow.graph.set_param(total.id, "more", 100)
    flow.engine.request_run(flow.fresh.running_only([total.id]))
    flow.says("Orders", 2)
    flow.unmake("Orders", "wait")
    flow.idle()
    assert flow.value(total) == 102 and not total.dirty
    assert flow.fresh.words == "Refreshed at 14:10"


def test_leaving_the_app_view_lets_the_run_go_on(flow):
    total = flow.add("Total", ADDS, flow.orders())
    flow.page(total)
    flow.once()
    flow.make("Orders", "wait")
    flow.says("Orders", 6)
    flow.fresh.start()
    flow.wait_for("Orders")
    flow.fresh.end()
    assert not flow.fresh.running and flow.engine.anew
    flow.unmake("Orders", "wait")
    flow.idle()
    assert flow.value(total) == 6 and flow.fresh.words == ""
    assert flow.engine.anew == set()


# ------------------------------------------------------- the words, later on

def test_what_a_pick_brings_up_to_date_is_no_longer_counted(nine):
    nine.make("Orders", "wait")
    nine.fresh.start()
    nine.wait_for("Orders")
    nine.fresh.stop()
    nine.unmake("Orders", "wait")
    nine.idle()
    nine.engine.run_all()
    nine.idle()
    assert nine.fresh.words == "Stopped at 14:10"
    assert not nine.fresh.amber and not nine.fresh.behind("p")


def test_they_are_true_the_next_day(flow, monkeypatch):
    flow.page(flow.add("Total", ADDS, flow.orders()))
    flow.once()
    flow.refresh()
    monkeypatch.setattr(app_refresh.time, "time", lambda: at(1, 21))
    told = []
    flow.fresh.changed.connect(lambda: told.append(flow.fresh.words))
    flow.fresh._day.timeout.emit()
    assert told == ["Refreshed on 20 January at 14:10"]


def came(**said):
    left = {("p", n): when for n, when in enumerate(said.pop("left", ()))}
    return _Came(NOW, **{"total": 9, "left": left, **said})


@pytest.mark.parametrize("what, words, amber", [
    (dict(ran=True, news=True), "Refreshed at 14:10", False),
    (dict(stopped=True, left=[OLD] * 5),
     "Stopped at 14:10: 5 of 9 tiles are still from 5 January", True),
    # the date is that of none of them being later, and never of the oldest
    (dict(stopped=True, left=[OLD, OLDER]),
     "Stopped at 14:10: 2 of 9 tiles are still from 5 January or earlier",
     True),
    (dict(ran=True, left=[at(1, 20, 9, 30)]),
     "Refreshed at 14:10, but 1 of 9 tiles is still from 09:30", True),
    (dict(ran=True, left=[at(12, 5, year=2025)]),
     "Refreshed at 14:10, but 1 of 9 tiles is still from 5 December 2025",
     True),
    # the one before was a moment ago: "still from 14:10" says nothing
    (dict(ran=True, left=[NOW]),
     "Refreshed at 14:10, but 1 of 9 tiles is not up to date", True),
    # one that never had any figures
    (dict(ran=True, left=[OLD, None]),
     "Refreshed at 14:10, but 2 of 9 tiles are not up to date", True),
    (dict(ran=True, left=[None], what="figure"),
     "Refreshed at 14:10, but 1 of 9 figures is not up to date", True),
    (dict(looked_at=True), "Looked at 14:10: nothing new", False),
    (dict(looked_at=True, files=[("a.csv", at(1, 20, 6, 0))]),
     "Looked at 14:10: nothing new, a.csv is still the one of 06:00", False),
    (dict(looked_at=True, files=[("", OLD)]),
     "Looked at 14:10: nothing new, the newest file is still the one of "
     "5 January", False),
    # when one of them was saved can't be told, so neither can the newest
    (dict(looked_at=True, files=[("a.csv", OLD), ("b.csv", None)]),
     "Looked at 14:10: nothing new", False),
    (dict(ran=True, news=True, unasked=[("Prices", True, at(1, 3))]),
     "Refreshed at 14:10. Prices was not asked again, last read on 3 January.",
     False),
    (dict(ran=True, news=True, unasked=[("Prices", True, None)]),
     "Refreshed at 14:10. Prices was not asked again.", False),
    (dict(ran=True, news=True, unasked=[("Prices", True, OLD),
                                        ("Rates", True, OLDER)]),
     "Refreshed at 14:10. Prices and Rates were not asked again, last read on "
     "5 January or earlier.", False),
    (dict(ran=True, news=True, unasked=[(name, False, at(1, 20, 6, 0))
                                        for name in "ABCDE"]),
     "Refreshed at 14:10. A, B and 3 others were not run again, last read at "
     "06:00.", False),
])
def test_the_words(monkeypatch, what, words, amber):
    monkeypatch.setattr(app_refresh, "clock_time", lambda stamp:
                        datetime.fromtimestamp(stamp).strftime("%H:%M"))
    assert in_words(came(**what), NOW) == (words, amber)


def test_the_time_is_written_the_way_this_pc_writes_it(qapp):
    assert app_refresh.clock_time(at(1, 20, 14, 10)) == \
        QLocale.system().toString(QTime(14, 10), QLocale.ShortFormat)


def test_a_report_among_the_pages_has_no_tiles(flow):
    orders, sales = flow.orders(), flow.csv()
    flow.add("One", ADDS, orders)
    flow.report("![[One]] and ![[Two]]")
    flow.page(flow.add("Two", ADDS, sales))
    flow.once()
    flow.make("Orders", "down")
    assert flow.refresh() == ("Refreshed at 14:10, but 1 of 3 figures is "
                              "still from 5 January")
    assert flow.fresh.behind("r") and not flow.fresh.behind("p")


def test_a_control_and_a_button_are_no_figures(flow):
    pick = flow.add("Pick", "flograph.input.slider")
    button = flow.add("Go", "flograph.util.action_button")
    flow.page(pick, button, flow.add("Total", ADDS, flow.orders()))
    flow.once()
    flow.graph.mark_dirty(pick.id)
    flow.idle()
    assert not flow.fresh.behind("p")
    flow.make("Orders", "down")
    assert flow.refresh().startswith("Not refreshed at 14:10: ")


# ---------------------------------------------------------- a pick on a page

@pytest.fixture
def picked(flow):
    """A step to pick with. What it feeds is on the page before and after a
    step that writes, and another writes for nobody."""
    pick = flow.add("Pick", ADDS, flow.orders())
    before = flow.add("Before", ADDS, pick)
    keep = flow.add("Keep", WRITES, before, path=str(flow.folder / "o.csv"))
    after = flow.add("After", ADDS, keep)
    flow.add("Mail", "flograph.automation.notify", before)
    flow.add("Unseen", ADDS, before)
    flow.page(before, after)
    flow.engine.run_targets([before.id, after.id])
    flow.qtbot.waitUntil(lambda: not flow.engine.active, timeout=WAIT)
    flow.age(OLD)
    flow.ran.clear()
    flow.fresh.begin()
    return flow, pick, before, keep, after


def _pick(flow, node, value):
    flow.graph.set_param(node.id, "more", value)
    run = flow.fresh.running_only([node.id, *flow.graph.downstream(node.id)])
    flow.engine.request_run(run)
    flow.idle()
    return [flow.graph.nodes[nid].label for nid in run]


def test_a_pick_never_writes_or_sends(picked):
    flow, pick, before, keep, after = picked
    out = flow.folder / "o.csv"
    was = out.read_bytes()
    assert _pick(flow, pick, 10) == ["Pick", "Before"]
    assert flow.value(before) == 11 and out.read_bytes() == was
    assert flow.ran == ["Pick", "Before"] and after.dirty
    assert flow.fresh.behind("p")
    # the next Refresh is what does it
    assert flow.refresh() == "Refreshed at 14:10"
    assert flow.value(after) == 11 and out.read_bytes() != was
    assert not flow.fresh.behind("p") and "Mail" not in flow.ran


def test_what_it_passes_over_goes_on_showing_its_last_figures(picked):
    flow, pick, _before, keep, after = picked
    aside.Aside(flow.engine)
    _pick(flow, pick, 10)
    assert flow.value(after) == 1 and after.dirty
    assert flow.value(keep) == 1 and keep.dirty


def test_nor_is_what_is_read_from_a_file_it_did_not_write(flow):
    """It goes with what was picked before. Taken back after a Refresh, the
    file has what was picked."""
    pick = flow.add("Pick", ADDS, flow.orders())
    keep, total = _by_a_file(flow, pick)
    flow.page(total)
    flow.once()
    aside.Aside(flow.engine)
    _pick(flow, pick, 100)
    assert flow.value(total) == 1 and total.dirty and flow.fresh.behind("p")
    assert flow.refresh() == "Refreshed at 14:10"
    assert flow.value(total) == 101 and not flow.fresh.behind("p")
    _pick(flow, pick, 0)
    assert flow.value(total) == 101 and flow.fresh.behind("p")
    assert flow.refresh() == "Refreshed at 14:10"
    assert flow.value(total) == 1 and not flow.fresh.behind("p")


def test_below_a_step_that_failed_a_pick_goes_by_what_there_is(picked):
    """Out of date for another reason: it serves the result it still has."""
    flow, _pick_, _before, _keep, after = picked
    (flow.folder / "full").write_text("")
    flow.says("Orders", 5)
    flow.refresh()
    assert after.dirty and flow.value(after) == 1
    assert _pick(flow, after, 100) == ["After"]
    assert flow.value(after) == 101


def test_a_flow_that_another_one_runs_may_write(flow, monkeypatch):
    """Nobody has looked into its file yet, or it can't be reached."""
    path = str(flow.folder / "child.flograph")
    pick = flow.add("Pick", ADDS)
    run = flow.add("Run it", "flograph.scripting.run_flow", pick,
                   project=path)
    flow.page(run)
    flags = flow.engine.run_flags()

    def passed(children):
        return page_run.of_a_pick(
            page_run.Flow(flow.graph, flags, children),
            [pick.id, run.id], ["p"], lambda _nid: False)

    assert passed({}) == ([pick.id], [run.id])
    where = asking.child_flow(run, run.params)
    assert passed({where: asking.Inside()}) == ([pick.id, run.id], [])
    assert passed({where: asking.Inside(writes=True)})[1] == [run.id]


def test_a_flow_that_reads_a_database_is_asked(flow):
    """Its step says nothing of a database: the file of that flow does."""
    path = flow.folder / "child.flowf"
    path.write_text(json.dumps({"graph": {"nodes": [
        {"id": "a", "type": "flograph.connect.sql_query", "params": {}}]}}))
    run = flow.add("Run it", "flograph.scripting.run_flow", project=str(path))
    flow.page(run)
    flow.fresh.begin()
    flow.qtbot.waitUntil(lambda: bool(flow.fresh._children), timeout=WAIT)
    assert page_run.plan(flow.fresh._flow(), ["p"]).asked == [run.id]


# ------------------------------------------------- for whoever makes the flow

def test_what_each_refresh_asks(flow):
    query = flow.add("Orders", "flograph.connect.sql_query")
    words = flow.add("Summarise", "flograph.ai.llm_enrich", query)
    flow.add("Mail", "flograph.automation.notify", words)
    flow.add("Other", "flograph.connect.sql_query")
    flow.page(words)
    assert app_refresh.each_refresh_asks(flow.graph) == [
        "Orders (a database)", "Summarise"]
    query.frozen = True
    assert app_refresh.each_refresh_asks(flow.graph) == []


def test_what_no_refresh_runs(flow):
    total = flow.add("Total", ADDS, flow.csv())
    flow.graph.move_node(total.id, (0, 0))
    mail = flow.add("Send mail", "flograph.automation.notify", total)
    keep = flow.add("Write totals", WRITES, total, path="t.csv")
    shown = flow.add("Shown", WRITES, total, path="u.csv")
    off = flow.add("Off", WRITES, total, path="v.csv")
    off.active = False
    for node, y in ((mail, 200), (keep, 100), (shown, 50)):
        flow.graph.move_node(node.id, (0, y))
    flow.page(flow.add("Card", ADDS, shown))
    assert app_refresh.not_run_by_refresh(flow.graph) == [
        "Write totals", "Send mail"]
