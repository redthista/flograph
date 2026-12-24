"""One date order for a flow (`Graph.date_order`): which results a change of
it makes out of date, and that every way to run a flow goes by it.

03/04/2026 is 3 April day first and 4 March month first.
"""
import json
import pickle
import subprocess
import sys
import zipfile

import pytest
from PySide6.QtCore import QLocale
from PySide6.QtGui import QUndoStack

from flograph import sources
from flograph.core import (
    Graph, NodeInstance, NodeRegistry, dates, parse_spec, serialization)
from flograph.core.drop_output import settled_on_open
from flograph.engine import (
    ExecutionEngine, cache_persistence, check_steps, date_order)
from flograph.engine.check import check
from flograph.engine.headless import _saved_output, _Stored
from flograph.engine.introspect import control_upstream
from flograph.engine.scheduler import RunFlags
from flograph.ui.commands import SetDateOrderCommand

ROWS = '''
NODE = {"label": "Rows", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("table", "dataframe")]}
def run(ctx):
    import pandas as pd
    return pd.DataFrame({"due": ["03/04/2026", None], "iso": ["2026-04-03"] * 2})
'''

MONTH = '''
NODE = {"label": "Month", "category": "Test", "version": "1.0",
        "inputs": [("table", "dataframe"), ("after", "any", {"optional": True})],
        "outputs": [("value", "number")], "bypass": {"value": "after"}}
PARAMS = [{"name": "column", "type": "string", "default": "due"},
          {"name": "gate", "type": "string", "default": ""}]
def run(ctx, table, after=None):
    import os, time
    from flograph.core.dates import to_dates
    found = int(to_dates(table[ctx.params["column"]], "due", ctx).dt.month[0])
    while ctx.params["gate"] and not os.path.exists(ctx.params["gate"]):
        ctx.check_cancelled()
        time.sleep(0.01)
    return found
'''

TIMES = '''
NODE = {"label": "Times", "category": "Test", "version": "1.0",
        "inputs": [("value", "number")], "outputs": [("value", "number")]}
def run(ctx, value):
    return value * 10
'''

STEPS = {"rows": ROWS, "month": MONTH, "times": TIMES}


def library(version="1.0"):
    registry = NodeRegistry()
    registry.load_builtins()
    for name, source in STEPS.items():
        registry.register(parse_spec(
            source.replace('"1.0"', f'"{version}"') if name == "month"
            else source, f"flograph.test.{name}", builtin=True))
    return registry


@pytest.fixture(scope="module")
def registry():
    return library()


class Flow:
    """rows > month > times, and rows > iso, whose dates are never in doubt."""

    def __init__(self, qtbot, registry, graph=None):
        self.qtbot, self.registry = qtbot, registry
        self.graph = graph or Graph()
        self.engine = ExecutionEngine(self.graph)
        self.ran = []
        self.engine.node_succeeded.connect(self.ran.append)
        if graph is None:
            for name, kind in (("rows", "rows"), ("month", "month"),
                               ("times", "times"), ("iso", "month")):
                node = NodeInstance.create(registry.get(f"flograph.test.{kind}"))
                node.id = name
                self.graph.add_node(node)
            self.graph.set_param("iso", "column", "iso")
            for above, below in (("rows", "month"), ("month", "times"),
                                 ("rows", "iso")):
                self.graph.connect(
                    above, "table" if above == "rows" else "value", below,
                    "value" if below == "times" else "table")

    def finish(self):
        self.qtbot.waitUntil(lambda: not self.engine.active
                             and not self.engine.pending_request,
                             timeout=20000)

    def run(self):
        self.ran.clear()
        self.engine.run_all()
        self.finish()
        return self.ran

    def values(self):
        return {n: self.engine.cache.outputs_for(n)["value"]
                for n in ("month", "times", "iso")}

    def behind(self):
        return [n for n, node in self.graph.nodes.items() if node.dirty]

    def save(self, path):
        cache_persistence.write_project(
            path, cache_persistence.plan_project_save(self.graph,
                                                      self.engine.cache))
        return path

    def opened(self, path, order=None, registry=None):
        """As the window opens a file."""
        registry = registry or self.registry
        graph = serialization.load(path, registry)
        if order:
            graph.set_date_order(order)
        other = Flow(self.qtbot, registry, graph)
        cache = other.engine.cache
        for n in cache_persistence.register_cache(graph, cache, path,
                                                  before_update=True):
            if n not in cache.behind and n not in cache.before:
                graph.mark_clean(n)
        return other


@pytest.fixture
def flow(qtbot, registry):
    flow = Flow(qtbot, registry)
    flow.graph.set_date_order("day")
    flow.run()
    assert flow.values() == {"month": 4, "times": 40, "iso": 4}
    return flow


AMERICAN = {"month": 3, "times": 30, "iso": 4}


# ------------------------------------------------- what a change of it reaches

def test_a_change_reaches_what_went_by_it_and_what_is_below(flow):
    stack = QUndoStack()
    stack.push(SetDateOrderCommand(flow.graph, "month"))
    assert flow.behind() == ["month", "times"]
    assert flow.values()["month"] == 4, "on show until there is a new one"
    assert flow.run() == ["month", "times"] and flow.values() == AMERICAN
    assert flow.run() == []

    stack.undo()
    assert flow.graph.date_order == "day" and flow.behind() == ["month", "times"]
    flow.run()
    assert flow.values() == {"month": 4, "times": 40, "iso": 4}


def test_a_plan_notices_it_without_having_been_told(flow):
    flow.graph.date_order = "month"
    assert flow.run() == ["month", "times"] and flow.values() == AMERICAN


def test_a_flow_that_does_not_say_is_read_day_first(flow):
    flow.graph.set_date_order("")
    assert flow.behind() == []
    flow.graph.set_date_order("nonsense")
    assert flow.graph.date_order == ""


def test_a_date_that_cannot_be_in_the_order_stops_with_its_fix(flow):
    errors = []
    flow.engine.node_failed.connect(lambda _n, error: errors.append(error))
    flow.graph.set_code("rows", ROWS.replace("03/04/2026", "04/25/2026"))
    flow.run()
    error, = errors
    assert "04/25/2026" in error.message and error.fix["port"] == "table"
    assert error.fix["type_id"] == "flograph.transform.convert_types"
    flow.graph.set_date_order("month")
    flow.run()
    assert flow.values()["month"] == 4


@pytest.mark.parametrize("hold", ["set_frozen", "set_manual"])
def test_one_that_keeps_its_result_is_marked_and_what_is_below_is_not(
        flow, hold):
    getattr(flow.graph, hold)("month", True)
    flow.graph.set_date_order("month")
    assert flow.behind() == ["month"]
    assert flow.run() == [] and flow.values()["times"] == 40


def test_one_that_dropped_its_output(flow):
    flow.graph.set_drop_output("month", True)
    assert flow.graph.nodes["month"].released
    flow.graph.set_date_order("month")
    assert flow.behind() == ["month", "times"]
    assert flow.run() == ["month", "times"]
    assert flow.engine.cache.outputs_for("times")["value"] == 30


def test_changed_while_the_step_runs(flow, tmp_path):
    gate = tmp_path / "go"
    flow.graph.set_param("month", "gate", str(gate))
    flow.engine.run_all()
    flow.qtbot.waitUntil(
        lambda: "month" in flow.engine.running_nodes, timeout=20000)
    flow.graph.set_date_order("month")
    gate.write_text("")
    flow.finish()
    assert flow.behind() == [] and flow.values() == AMERICAN


def test_changed_after_the_step_and_before_the_end_of_the_run(flow, tmp_path):
    """The last step is still to come: what it makes of the old answer must
    not pass for up to date."""
    gate = tmp_path / "go"
    last = NodeInstance.create(flow.registry.get("flograph.test.times"))
    last.id = "last"
    flow.graph.add_node(last)
    flow.graph.connect("times", "value", "last", "value")
    flow.graph.connect("iso", "flow", "last", "flow")
    flow.graph.set_param("iso", "gate", str(gate))
    flow.engine.refresh(["month"])
    flow.ran.clear()
    flow.engine.run_all()
    flow.qtbot.waitUntil(
        lambda: "times" in flow.ran and "iso" in flow.engine.running_nodes,
        timeout=20000)
    flow.graph.set_date_order("month")
    gate.write_text("")
    flow.finish()
    assert flow.behind() == [] and flow.values() == AMERICAN
    assert flow.engine.cache.outputs_for("last")["value"] == 300


WAITS = TIMES.replace("    return", """    import os, time
    while not os.path.exists(GATE):
        ctx.check_cancelled()
        time.sleep(0.01)
    return""")


@pytest.mark.parametrize("busy, hold, ran, behind", [
    # Running on the old answer of a step an earlier run finished: that one
    # goes first, and what is slow runs once more and not twice.
    ("times", None, ["times", "month", "times", "last"], []),
    ("last", None, ["last", "month", "times", "last"], []),
    # Waiting its turn: it is not started on the old one at all.
    ("beside", None, ["beside", "month", "times", "last"], []),
    # It hands on what it has, so nothing below it has moved.
    ("last", "set_frozen", ["last"], ["month"]),
    ("last", "set_manual", ["last"], ["month"]),
])
def test_changed_while_only_what_is_below_the_step_runs(
        flow, tmp_path, busy, hold, ran, behind):
    gate, failed = tmp_path / "go", []
    for name, above in (("last", "times"), ("beside", None)):
        node = NodeInstance.create(flow.registry.get("flograph.test.times"))
        node.id = name
        flow.graph.add_node(node)
        flow.graph.connect(above or "iso", "value", name, "value")
    flow.graph.connect("beside", "flow", "last", "flow")
    if hold:
        getattr(flow.graph, hold)("month", True)
    flow.run()
    flow.graph.set_code(busy, WAITS.replace("GATE", repr(str(gate))))
    assert "month" not in flow.behind()
    flow.engine.node_failed.connect(lambda n, _e: failed.append(n))
    flow.ran.clear()
    flow.engine.run_all()
    flow.qtbot.waitUntil(lambda: busy in flow.engine.running_nodes,
                         timeout=20000)
    flow.graph.set_date_order("month")
    gate.write_text("")
    flow.finish()
    assert (flow.ran, flow.behind(), failed) == (ran, behind, [])
    assert flow.engine.cache.outputs_for("last")["value"] == (
        400 if hold else 300)


def test_changed_while_nothing_of_it_runs(flow, tmp_path):
    """It is marked, and waits for Run like after any other change."""
    gate = tmp_path / "go"
    flow.graph.set_param("iso", "gate", str(gate))
    flow.ran.clear()
    flow.engine.run_all()
    flow.qtbot.waitUntil(
        lambda: "iso" in flow.engine.running_nodes, timeout=20000)
    flow.graph.set_date_order("month")
    gate.write_text("")
    flow.finish()
    assert flow.ran == ["iso"] and flow.behind() == ["month", "times"]


def test_changed_and_changed_back_is_as_it_was(flow):
    flow.graph.set_date_order("month")
    assert flow.behind() == ["month", "times"]
    flow.graph.set_date_order("day")
    assert flow.behind() == [] and flow.run() == []


def saved_by_one_that_knows_no_order(path):
    """What an unreleased 0.1.32 made of a file: it left out the order, and
    each record with one in it, and kept the results."""
    with zipfile.ZipFile(path) as file:
        members = {name: file.read(name) for name in file.namelist()}
    for name, text in members.items():
        if name.endswith(".json"):
            data = json.loads(text)
            data.get("graph", data).pop("date_order", None)
            for nid, record in list(data.get("reads", {}).items()):
                if any(read["kind"] == "order" for read in record["reads"]):
                    del data["reads"][nid]
            members[name] = json.dumps(data).encode()
    with zipfile.ZipFile(path, "w") as file:
        for name, text in members.items():
            file.writestr(name, text)
    return path


@pytest.mark.parametrize("drop", [False, True])
def test_an_order_that_was_lost_is_not_guessed(flow, tmp_path, drop):
    flow.graph.set_drop_output("month", drop)
    flow.run()
    path = saved_by_one_that_knows_no_order(flow.save(tmp_path / "f.flograph"))
    assert serialization.load(path, flow.registry).date_order == ""
    for _ in range(2):          # and saved again before it has run
        other = flow.opened(path, "month")
        assert other.behind() == ["month", "times"]
        other.save(path)
    assert other.run() == ["month", "times"]
    assert other.engine.cache.outputs_for("times")["value"] == 30
    # (that a dropped output was there is for the window to work out)
    assert flow.opened(other.save(path)).behind() == ["month"] * drop


def test_a_lost_order_and_a_child_flow(flow, tmp_path):
    path = tmp_path / "f.flograph"
    flow.graph.set_date_order("month")
    flow.run()
    graph = serialization.load(flow.save(path), flow.registry)
    stored = _Stored(cache_persistence.resolve_entries(graph, path))
    assert _saved_output(graph, str(path), stored, RunFlags(graph, None),
                         "times", "x", True)
    saved_by_one_that_knows_no_order(path)
    graph = serialization.load(path, flow.registry)
    graph.set_date_order("month")
    assert _saved_output(graph, str(path), stored, RunFlags(graph, None),
                         "times", "x", True) is None


@pytest.mark.parametrize("meanwhile, behind", [
    (lambda flow: flow.graph.set_param("month", "gate", "."),
     ["month", "times"]),
    (lambda flow: flow.graph.mark_behind("times"), ["times"]),
    (lambda flow: flow.engine.run_to("month"), ["month", "times"]),
    # Its own answer is out of date again, and what it was given is not.
    (lambda flow: flow.run(), ["month", "times"]),
    (lambda flow: flow.graph.set_frozen("times", True), []),
])
def test_changed_back_after_something_else_moved(flow, meanwhile, behind):
    for _ in range(2):          # and the same once more
        flow.graph.set_date_order("month")
        meanwhile(flow)
        flow.finish()
        flow.graph.set_date_order("day")
        assert flow.behind() == behind
        flow.run()
        assert flow.values() == {"month": 4, "times": 40, "iso": 4}
        assert flow.behind() == []


@pytest.mark.parametrize("hold", ["set_frozen", "set_manual"])
def test_changed_back_one_that_keeps_its_result_is_current(flow, hold):
    getattr(flow.graph, hold)("month", True)
    flow.graph.set_date_order("month")
    assert flow.behind() == ["month"]
    flow.graph.set_date_order("day")
    assert flow.behind() == []
    # and not if it was out of date for another reason already
    flow.graph.set_param("month", "gate", ".")
    stands = flow.behind()
    flow.graph.set_date_order("month")
    flow.graph.set_date_order("day")
    assert "month" in stands and flow.behind() == stands


def test_a_bypassed_step_has_read_no_dates(flow, tmp_path):
    old = flow.engine.cache.reads["month"]
    flow.graph.set_code("rows", ROWS.replace('"dataframe"', '"any"').replace(
        "return pd.", "return 7\n    pd."))
    flow.graph.connect("rows", "table", "month", "after")
    flow.graph.remove_node("iso")
    flow.graph.set_bypassed("month", True)
    flow.run()
    assert flow.engine.cache.outputs_for("times")["value"] == 70
    assert "month" not in flow.engine.cache.reads
    # nor where a file saved before says that it has
    flow.engine.cache.reads["month"] = old
    path = flow.save(tmp_path / "f.flograph")
    assert flow.opened(path, "month").behind() == []
    flow.graph.set_date_order("month")
    assert flow.behind() == []


@pytest.mark.parametrize("order, day", [
    ("day", "2026-04-03"), ("month", "2026-03-04")])
def test_a_card_shows_the_bound_its_flow_carries(flow, order, day):
    """A calendar with a column of dates wired into its Earliest."""
    node = NodeInstance.create(flow.registry.get("flograph.input.date"))
    node.id = "pick"
    flow.graph.add_node(node)
    flow.graph.connect("rows", "table", "pick", "minimum")
    flow.graph.set_date_order(order)
    flow.run()
    assert control_upstream(flow.graph, flow.engine.cache, "pick") == {
        "minimum": day}


def test_it_is_no_file_to_look_at(flow, monkeypatch):
    """A flow without files asks the disk nothing, as before."""
    asked = []
    monkeypatch.setattr(sources, "compare",
                        lambda *a: asked.append(a) or (sources.SAME, []))
    assert flow.engine.cache.reads["month"]["reads"] == [
        {"kind": "order", "path": "dates", "sig": ["day"]}]
    assert flow.engine._files_to_look_at(list(flow.graph.nodes), None,
                                         False) == []
    flow.run()
    assert asked == []


# ------------------------------------------------------------- in the file

def test_it_is_saved_with_the_flow(flow, tmp_path):
    data = serialization.graph_to_dict(flow.graph)
    assert data["graph"]["date_order"] == "day"
    for said, order in (("month", "month"), ("", ""), ("ydm", ""), (3, ""),
                        (None, "")):
        data["graph"]["date_order"] = said
        assert serialization.graph_from_dict(
            data, flow.registry).date_order == order
    assert "date_order" not in serialization.graph_to_dict(Graph())["graph"]


@pytest.mark.parametrize("order, behind", [
    (None, []), ("month", ["month", "times"])])
def test_opened_in_an_order(flow, tmp_path, order, behind):
    again = flow.opened(flow.save(tmp_path / "f.flograph"), order)
    assert again.behind() == behind
    assert again.run() == behind
    assert again.values() == (AMERICAN if behind else flow.values())


def test_opened_in_another_order_with_the_step_frozen(flow, tmp_path):
    flow.graph.set_frozen("month", True)
    again = flow.opened(flow.save(tmp_path / "f.flograph"), "month")
    assert again.behind() == ["month"]


def test_saved_while_out_of_date_it_is_opened_so(flow, tmp_path):
    flow.graph.set_date_order("month")
    again = flow.opened(flow.save(tmp_path / "f.flograph"))
    assert again.graph.date_order == "month"
    assert again.behind() == ["month", "times"]


class TestDroppedWithoutAReaderToVouchForIt:
    """month has Drop Output on, and of its two readers only times has a
    result in the file: month is opened out of date, and times isn't."""

    @pytest.fixture(params=["stopped", "asked", "off"])
    def opened(self, flow, tmp_path, request):
        other = NodeInstance.create(flow.registry.get("flograph.test.month"))
        other.id = "other"
        flow.graph.add_node(other)
        flow.graph.connect("rows", "table", "other", "table")
        flow.graph.connect("month", "value", "other", "after")
        flow.graph.set_param("other", "column", {"stopped": "no such"}.get(
            request.param, "iso"))
        if request.param == "asked":
            flow.graph.set_manual("other", True)
        if request.param == "off":
            flow.graph.set_active("other", False)
        flow.graph.set_drop_output("month", True)
        flow.run()
        assert flow.engine.cache.outputs_for("times")["value"] == 40

        def _opened(of=flow, order=None):
            again = of.opened(of.save(tmp_path / "f.flograph"), order)
            # as the window does after it
            current = [n for n, node in again.graph.nodes.items()
                       if not node.dirty]
            for n in settled_on_open(again.graph, current):
                again.graph.mark_clean(n)
            return again
        return _opened

    def of_the_two(self, flow):
        return [n for n in flow.behind() if n in ("month", "times")]

    def is_right(self, flow, tens):
        flow.run()
        assert flow.engine.cache.outputs_for("times")["value"] == tens
        assert not flow.graph.nodes["times"].dirty
        flow.run()
        assert flow.engine.cache.outputs_for("times")["value"] == tens
        assert "times" not in flow.ran

    def test_the_order_is_changed(self, opened):
        again = opened()
        assert self.of_the_two(again) == ["month"]
        again.graph.set_date_order("month")
        assert self.of_the_two(again) == ["month", "times"]
        self.is_right(again, 30)

    def test_after_saving_it_once_more(self, opened):
        again = opened(opened())
        assert self.of_the_two(again) == ["month"]
        again.graph.set_date_order("month")
        assert self.of_the_two(again) == ["month", "times"]
        self.is_right(again, 30)

    def test_it_is_opened_in_the_other_order(self, opened):
        self.is_right(opened(order="month"), 30)

    def test_the_order_is_changed_and_changed_back(self, opened):
        again = opened()
        again.graph.set_date_order("month")
        again.graph.set_date_order("day")
        self.is_right(again, 40)

    def test_what_is_marked_already_is_not_marked_again(self, opened):
        again = opened()
        again.graph.set_date_order("month")
        changes = again.graph.nodes["times"].changes
        again.engine._read_dates_as_the_flow_does(again.engine.run_flags())
        assert again.graph.nodes["times"].changes == changes

    @pytest.mark.parametrize("hold", ["set_frozen", "set_manual"])
    def test_a_reader_that_keeps_its_result(self, opened, hold):
        again = opened()
        getattr(again.graph, hold)("times", True)
        again.graph.set_date_order("month")
        again.run()
        assert again.engine.cache.outputs_for("times")["value"] == 40
        assert again.graph.nodes["times"].dirty

    def test_an_order_it_says_nothing_of(self, opened):
        again = opened()
        again.graph.set_param("month", "column", "iso")
        self.is_right(again, 40)
        again.graph.set_date_order("month")
        assert "times" not in again.behind()


# ----------------------------------------------- another flow, another process

def test_a_child_flow_that_went_by_the_order_it_was_given_says_so():
    """It speaks of its order only then. So it was this flow's, whatever it
    says it is, or this step would be out of date for ever."""
    reading = sources.Reading([], order="day")
    with reading:
        sources.note_reads({"when": 1.0, "reads": [
            {"kind": "order", "path": "dates", "sig": ["month"]},
            {"kind": "file", "path": __file__, "sig": [1, 2]}]})
    assert [r["kind"] for r in reading.record()["reads"]] == ["file", "order"]
    assert not sources.other_order(reading.record(), "day")
    assert dates.order() == "day", "and the thread is left as it was"


def headless(*argv):
    done = subprocess.run(
        [sys.executable, "-m", "flograph", "run", *map(str, argv)],
        capture_output=True, text=True, encoding="utf-8", timeout=120)
    return done.returncode, done.stderr


def test_from_the_command_line(qtbot, registry, tmp_path):
    """By the file's order; by this PC's, said once, where it has none. And a
    saved value read in another order is not handed out."""
    flow = Flow(qtbot, registry, Graph())
    for name, source, above in (("rows", ROWS, None), ("month", MONTH, "rows")):
        node = NodeInstance.create(
            registry.get("flograph.scripting.python_script"))
        node.id = name
        flow.graph.add_node(node)
        flow.graph.set_code(name, source)
        if above:
            flow.graph.connect(above, "table", name, "table")
    answer = NodeInstance.create(registry.get("flograph.scripting.flow_output"))
    answer.id = "answer"
    flow.graph.add_node(answer)
    flow.graph.set_param("answer", "name", "answer")
    flow.graph.connect("month", "value", "answer", "value")
    flow.graph.set_date_order("day")
    flow.run()
    path, out = tmp_path / "f.flograph", tmp_path / "answer"

    def answered(order):
        plan = cache_persistence.plan_project_save(flow.graph,
                                                   flow.engine.cache)
        plan.project["graph"]["date_order"] = order
        cache_persistence.write_project(path, plan)
        code, err = headless(path, "--capture-output", "answer",
                             "--capture-file", out)
        assert code == 0
        with open(out, "rb") as stream:
            return (pickle.load(stream), "using saved output" in err,
                    [line for line in err.splitlines() if "03/04/2026" in line],
                    json.loads((tmp_path / "answer.reads").read_text()))

    value, saved, said, reads = answered("day")
    assert (value, saved, said) == (4, True, [])
    assert not sources.other_order(reads, "month"), "not the parent's business"
    assert answered("month")[:3] == (3, False, [])
    here = date_order.for_this_pc()
    value, saved, said, _reads = answered("")
    assert (value, saved, len(said)) == (
        (4, True, 1) if here == "day" else (3, False, 1))
    assert f"{here} first" in said[0]


def test_this_pc():
    short = QLocale.system().dateFormat(QLocale.FormatType.ShortFormat)
    assert date_order.for_this_pc() == dates.region_order(short)


# ------------------------------------------------ the check after an update

@pytest.fixture
def they_may_run(monkeypatch):
    monkeypatch.setattr(check_steps, "RUNS", check_steps.RUNS | {
        f"flograph.test.{name}" for name in STEPS})


@pytest.mark.parametrize("here, month, below", [
    ("day", "same", "same"), ("month", "moved", "moved")])
def test_a_file_that_does_not_say_is_checked_as_this_pc_reads(
        qtbot, registry, tmp_path, monkeypatch, they_may_run, here, month,
        below):
    flow = Flow(qtbot, registry)            # "" is day first
    flow.run()
    path = flow.save(tmp_path / "f.flograph")
    assert serialization.load(path, registry).date_order == ""
    monkeypatch.setattr(date_order, "for_this_pc", lambda: here)
    report = check(path, library("1.1"))
    assert {n: f.state for n, f in report.findings.items()} == {
        "rows": "same", "iso": "same", "month": month, "times": below}
    assert report.findings["month"].ran["month"]["order"] == here
    assert report.findings["iso"].ran["iso"]["order"] == ""


def test_what_the_check_found_counts_only_in_the_order_it_went_by(
        flow, registry, tmp_path, they_may_run):
    path, after = flow.save(tmp_path / "f.flograph"), library("1.1")
    same = check(path, after).same()
    assert set(same) == {"rows", "month", "iso", "times"}

    now = flow.opened(path, registry=after)
    assert now.behind() == ["month", "times", "iso"]
    # the owner has changed it by the time the check is done
    now.graph.set_date_order("month")
    assert now.engine.adopt(same) == ["iso"]

    now = flow.opened(path, registry=after)
    now.engine.cache.reads.clear()          # as a file from before has none
    assert sorted(now.engine.adopt(same)) == ["iso", "month", "times"]
    now.graph.set_date_order("month")
    assert now.behind() == ["month", "times"]
