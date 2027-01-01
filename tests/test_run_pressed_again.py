"""Run pressed while a run is going, and steps switched off, frozen or edited
under it: every step ends with the answer to the question as it stands, or is
marked out of date. And what a run leaves alone costs nothing."""
import datetime
import time

import pytest

from flograph import sources
from flograph.core import Graph, NodeInstance, NodeRegistry, NodeStatus, parse_spec
from flograph.core.graph import Frame
from flograph.engine import ExecutionEngine

# Reads a number and then holds until the gate file is there.
READ = """
NODE = {"label": "Read", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "path", "type": "file_open", "default": ""},
          {"name": "gate", "type": "string", "default": ""}]
def run(ctx):
    import os, time
    with open(ctx.params["path"]) as fh:
        value = fh.read()
    end = time.monotonic() + 10
    while not os.path.exists(ctx.params["gate"]) and time.monotonic() < end:
        time.sleep(0.005)
    return int(value)
"""

# Holds, then multiplies by its setting. `look` is only how it is drawn.
WORK = """
NODE = {"label": "Work", "category": "Test",
        "inputs": [("value", "any"), ("b", "any", {"optional": True})],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "k", "type": "int", "default": 1},
          {"name": "gate", "type": "string", "default": ""},
          {"name": "look", "type": "string", "default": "", "cosmetic": True}]
def run(ctx, value, b=None):
    import os, time
    k = ctx.params["k"]
    end = time.monotonic() + 10
    while not os.path.exists(ctx.params["gate"]) and time.monotonic() < end:
        time.sleep(0.005)
    return value * k + (b or 0)
"""


class Flow:
    """A flow of steps that each wait for a gate file of their own, open to
    begin with, and what ran in it."""

    def __init__(self, qtbot, folder):
        self.qtbot, self.folder = qtbot, folder
        self.graph = Graph()
        self.engine = ExecutionEngine(self.graph)
        self.engine.max_workers = 4
        self.ran, self.nothing, self.ends = [], [], []
        self.engine.node_started.connect(lambda nid, *_: self.ran.append(nid))
        self.engine.nothing_to_run.connect(self.nothing.append)
        self.engine.run_finished.connect(self.ends.append)

    def read(self, name, text="1"):
        self.write(name, text)
        return self._add(name, READ, f"test.{name}",
                         path=str(self.folder / f"{name}.txt"))

    def write(self, name, text):
        # sizes differ in these tests, so a coarse clock cannot hide a change
        (self.folder / f"{name}.txt").write_text(text)

    def work(self, name, above, k=1, b=None, type_id=None):
        node = self._add(name, WORK, type_id or f"test.{name}", k=k)
        self.graph.connect(above, "value", name, "value")
        if b:
            self.graph.connect(b, "value", name, "b")
        return node

    def _add(self, name, script, type_id, **params):
        node = NodeInstance.create(parse_spec(script, type_id))
        node.id = name
        node.params.update(params, gate=str(self.folder / f"{name}.gate"))
        self.graph.add_node(node)
        self.open(name)
        return node

    def open(self, name):
        (self.folder / f"{name}.gate").write_text("")

    def shut(self, name):
        (self.folder / f"{name}.gate").unlink()

    def __getitem__(self, name):
        entry = self.engine.cache.get(name)
        return None if entry is None else entry.outputs["value"]

    def until_running(self, name):
        node = self.graph.nodes[name]
        self.qtbot.waitUntil(lambda: node.status is NodeStatus.RUNNING,
                             timeout=15000)

    def settle(self):
        engine = self.engine
        self.qtbot.waitUntil(
            lambda: not engine.active and not engine.pending_request,
            timeout=20000)

    def run(self, *names):
        """Press Run, or Run This Node, and wait. What ran."""
        self.ran.clear()
        if names:
            self.engine.run_targets(list(names))
        else:
            self.engine.run_all()
        self.settle()
        return list(self.ran)

    def move(self, name, k):
        """A slider: its setting changes, and it and what is below re-run."""
        self.graph.set_param(name, "k", k)
        self.engine.request_run([name, *self.graph.downstream(name)])

    def out_of_date(self):
        return {nid for nid, node in self.graph.nodes.items() if node.dirty}


@pytest.fixture
def flow(qtbot, tmp_path):
    return Flow(qtbot, tmp_path)


class TestTheStepBetween:
    """It is at work on an old answer from above when that is asked again."""

    def test_after_an_edit(self, flow):
        flow.read("file")
        flow.work("rate", "file", 10)
        flow.work("total", "rate")
        flow.work("chart", "total")
        flow.shut("rate"), flow.shut("total")
        flow.engine.run_all()
        flow.until_running("rate")
        flow.graph.set_param("rate", "k", 20)
        flow.open("rate")
        flow.until_running("total")             # on the answer for 10
        flow.engine.run_to("chart")
        flow.qtbot.waitUntil(lambda: flow["rate"] == 20, timeout=15000)
        flow.open("total")
        flow.settle()
        assert flow["total"] == flow["chart"] == 20
        assert not flow.out_of_date()

    def test_after_a_step_that_waits_to_be_asked_is_asked(self, flow):
        flow.read("file")
        flow.work("held", "file", 10)
        flow.work("total", "held")
        flow.graph.set_manual("held", True)
        flow.run("held", "total")
        flow.write("file", "77")
        flow.shut("total")
        flow.graph.set_param("total", "k", 2)
        flow.engine.run_all()
        flow.until_running("total")             # on held's last result
        flow.engine.run_to("held")
        flow.qtbot.waitUntil(lambda: flow["held"] == 770, timeout=15000)
        flow.open("total")
        flow.settle()
        assert flow["total"] == 1540 and not flow.out_of_date()


class TestAFileReplacedWhileItIsRead:
    def _busy(self, flow, text="1"):
        flow.read("file", text)
        flow.work("total", "file", 10)
        flow.shut("file")
        flow.engine.run_all()
        flow.until_running("file")
        flow.qtbot.wait(60)                     # it has read by now
        flow.write("file", "222")

    def test_run_pressed_after_that_reads_it_again(self, flow):
        self._busy(flow)
        flow.engine.run_to("total")
        flow.open("file")
        flow.settle()
        assert flow["total"] == 2220 and not flow.out_of_date()

    def test_also_when_the_first_one_was_no_good(self, flow):
        self._busy(flow, "not a number")
        flow.engine.run_to("total")
        flow.open("file")
        flow.settle()
        assert flow["total"] == 2220 and not flow.out_of_date()

    def test_a_file_nobody_touched_is_read_once(self, flow):
        flow.read("file")
        flow.shut("file")
        flow.engine.run_all()
        flow.until_running("file")
        flow.engine.run_all()
        flow.open("file")
        flow.settle()
        assert flow.ran == ["file"]


class TestAStepThatWaitsToBeAsked:
    def test_asked_again_with_another_setting(self, flow):
        flow.read("file")
        flow.work("held", "file", 10)
        flow.graph.set_manual("held", True)
        flow.shut("held")
        flow.engine.run_to("held")
        flow.until_running("held")
        flow.graph.set_param("held", "k", 20)
        flow.engine.run_to("held")
        flow.open("held")
        flow.settle()
        assert flow["held"] == 20 and not flow.out_of_date()

    @pytest.mark.parametrize("how", ["set_manual", "set_frozen"])
    def test_what_is_below_it_is_not_run_on_the_same_result(self, flow, how):
        """It may be paid for by the call, and the file change every day."""
        flow.read("file")
        flow.work("held", "file", 10)
        flow.work("paid", "held")
        flow.run()
        getattr(flow.graph, how)("held", True)
        for text in ("22", "333"):
            flow.write("file", text)
            assert flow.run() == ["file"]
        assert flow["paid"] == 10 and flow.out_of_date() == {"held"}
        # and it follows as soon as there is something for it to work on
        getattr(flow.graph, how)("held", False)
        flow.run()
        assert flow["paid"] == 3330 and not flow.out_of_date()

    def test_what_is_below_an_up_to_date_step_can_do_without_it(self, flow):
        """A paid query whose result is never saved, reopened: the totals are
        there, and all that the chart needs."""
        flow.read("file")
        flow.work("query", "file")
        flow.work("totals", "query", 10)
        flow.work("chart", "totals")
        flow.run()
        flow.graph.set_manual("query", True)
        flow.engine.cache.evict("query")
        flow.graph.mark_behind("query")
        flow.graph.set_param("chart", "k", 2)
        assert flow.run() == ["chart"]
        assert flow["chart"] == 20

    def test_asked_during_a_run_it_takes_the_rest_along(self, flow):
        flow.read("file")
        flow.read("slow")
        flow.work("held", "file", 10)
        flow.work("total", "held", 10)
        flow.work("report", "total", b="slow")
        flow.graph.set_manual("held", True)
        flow.run("report", "held")
        flow.write("file", "77"), flow.write("slow", "55")
        flow.shut("slow")
        flow.engine.run_all()
        flow.until_running("slow")
        flow.engine.run_to("held")
        flow.qtbot.waitUntil(lambda: flow["held"] == 770, timeout=15000)
        flow.open("slow")
        flow.settle()
        assert flow["report"] == 7755 and not flow.out_of_date()


def test_a_run_on_another_branch_does_not_stop_one_that_waits(flow):
    """The second press finds a changed file, which is also above the step
    that the first press is still waiting to start."""
    flow.read("file")
    flow.read("slow")
    flow.work("clean", "file", 10)
    flow.work("report", "clean", b="slow")
    flow.work("other", "file")
    flow.run()
    flow.shut("slow")
    flow.write("slow", "55")
    flow.engine.run_to("report")
    flow.until_running("slow")
    flow.write("file", "77")
    flow.engine.run_to("other")
    flow.qtbot.waitUntil(lambda: flow["other"] == 77, timeout=15000)
    flow.open("slow")
    flow.settle()
    assert flow["report"] == 825 and not flow.out_of_date()


def test_asked_for_and_overtaken_it_runs_once_the_dust_has_settled(flow):
    """Run This Node on a step that waits to be asked, and a slider moved
    before its turn came."""
    flow.read("file")
    flow.work("slider", "file")
    flow.work("query", "slider")
    flow.work("paid", "query", 10)
    flow.graph.set_manual("paid", True)
    flow.run()
    flow.shut("query")
    flow.graph.set_param("slider", "k", 2)
    flow.ran.clear()
    flow.engine.run_targets(["paid"])
    flow.until_running("query")
    flow.move("slider", 3)
    flow.qtbot.wait(30)
    flow.open("query")
    flow.settle()
    assert flow.ran.count("paid") == 1 and flow["paid"] == 30
    assert not flow.out_of_date()


def test_asked_for_once_it_runs_once(flow):
    """And then somebody presses Run All, twice, while a long step keeps the
    run going."""
    flow.read("file")
    flow.work("paid", "file", 10)
    flow.graph.set_manual("paid", True)
    flow.read("long")
    flow.run()
    flow.graph.mark_dirty("long")
    flow.shut("long")
    flow.ran.clear()
    flow.engine.run_all()
    flow.until_running("long")
    flow.engine.run_targets(["paid"])
    flow.qtbot.waitUntil(lambda: flow["paid"] == 10, timeout=15000)
    for text in ("222", "33333"):
        flow.write("file", text)
        flow.engine.run_all()
        flow.qtbot.waitUntil(lambda: flow["file"] == int(text), timeout=15000)
    flow.open("long")
    flow.settle()
    assert flow.ran.count("paid") == 1 and flow["paid"] == 10
    assert flow.out_of_date() == {"paid"}


def test_run_pressed_as_a_step_that_reads_nothing_ends(flow):
    """The press comes between the end of the step and the window hearing of
    it. Nothing on disk can have overtaken that one."""
    flow.read("file")
    flow.work("paid", "file", 10)
    flow.run()
    flow.graph.mark_dirty("paid")
    flow.shut("paid")
    flow.ran.clear()
    flow.engine.run_all()
    flow.until_running("paid")
    reading = flow.engine._running["paid"].reading
    flow.open("paid")
    end = time.monotonic() + 15
    while not reading.looked and time.monotonic() < end:
        time.sleep(0.005)           # and the window does not get to hear
    flow.engine.run_all()
    flow.settle()
    assert flow.ran == ["paid"]


def test_a_button_that_names_a_frozen_step_leaves_what_is_below(flow):
    flow.read("file")
    flow.work("frozen", "file", 10)
    flow.work("paid", "frozen")
    flow.run()
    flow.graph.set_frozen("frozen", True)
    flow.engine.refresh(["file", "frozen"])
    assert flow.out_of_date() == {"file", "frozen"}
    assert flow.run() == ["file"]


@pytest.mark.parametrize("setting, follows", [
    ({"look": "${env:REGION}"}, True), ({"key": "${env:KEY}"}, False)])
def test_a_step_that_reads_the_env_file_and_what_is_below(flow, setting,
                                                          follows):
    """After opening a project: such a step is never saved, and what is below
    it is. A region is part of the answer. A password is a way to get one."""
    script = WORK.replace('''"cosmetic": True}''', '''"cosmetic": True},
          {"name": "key", "type": "password", "default": ""}''')
    flow.read("file")
    flow._add("text", script, "flograph.input.text", **setting)
    flow.graph.connect("file", "value", "text", "value")
    flow.work("total", "text")
    flow.graph.set_env({"REGION": "North", "KEY": "FAKEkey1"},
                       file_keys={"REGION", "KEY"})
    flow.run()
    flow.engine.cache.evict("text")
    flow.graph.nodes["text"].dirty = True
    assert flow.run() == (["text", "total"] if follows else ["text"])


class TestSetAsideWhileItWaitsItsTurn:
    def _waiting(self, flow):
        """File > Paid > Chart; the file changed, Paid still to start."""
        flow.read("file")
        flow.work("paid", "file", 10)
        flow.work("chart", "paid")
        flow.run()
        flow.write("file", "77")
        flow.shut("file")
        flow.ran.clear()
        flow.engine.run_all()
        flow.until_running("file")

    def _over(self, flow):
        flow.open("file")
        flow.settle()
        assert flow["file"] == 77 and flow["paid"] == 10
        assert "paid" not in flow.ran
        return flow

    @pytest.mark.parametrize("how", ["set_manual", "set_frozen"])
    def test_frozen_or_held_it_hands_on_what_it_has(self, flow, how):
        self._waiting(flow)
        getattr(flow.graph, how)("paid", True)
        assert self._over(flow)["chart"] == 10
        assert not flow.graph.nodes["chart"].dirty
        assert flow.run() == []

    def test_switched_off_it_takes_the_rest_with_it(self, flow):
        self._waiting(flow)
        flow.graph.set_active("paid", False)
        self._over(flow)
        assert flow.ran == ["file"] and flow.ends[-1]

    @pytest.mark.parametrize("flag", ["active", "manual"])
    def test_by_the_frame_around_it(self, flow, flag):
        frame = flow.graph.add_frame(Frame(id="f", title="f",
                                           rect=(0, 0, 10, 10)))
        flow.engine.frame_membership = lambda: {"f": {"paid"}}
        self._waiting(flow)
        setattr(frame, flag, flag == "manual")
        flow.graph.events.frame_changed.emit(frame)
        self._over(flow)

    def test_held_with_nothing_to_hand_on(self, flow):
        flow.read("file")
        flow.work("paid", "file")
        flow.shut("file")
        flow.engine.run_all()
        flow.until_running("file")
        flow.graph.set_manual("paid", True)
        flow.open("file")
        flow.settle()
        assert flow.ran == ["file"] and flow.ends == [True]


class TestASliderMovedUnderARun:
    def test_a_step_that_is_paid_for_runs_once(self, flow):
        flow.read("file")
        flow.work("slider", "file", 2)
        flow.work("query", "slider")
        flow.work("paid", "query", 10)
        flow.shut("query")
        flow.engine.run_all()
        flow.until_running("query")
        flow.move("slider", 5)
        flow.open("query")
        flow.settle()
        assert flow["paid"] == 50 and not flow.out_of_date()
        assert flow.ran.count("paid") == 1

    def test_how_a_step_looks_is_not_part_of_its_answer(self, flow):
        flow.read("file")
        flow.work("table", "file")
        flow.shut("table")
        flow.engine.run_all()
        flow.until_running("table")
        flow.graph.set_param("table", "look", "wide")
        flow.open("table")
        flow.settle()
        assert not flow.out_of_date()


class TestAFileThatCannotBeRead:
    """The dashboard shows the last good numbers, and goes on working."""

    @pytest.fixture
    def broken(self, flow):
        flow.read("file", "3")
        flow.work("clean", "file")
        flow.work("slicer", "clean", 10)
        flow.work("chart", "slicer")
        flow.run()
        flow.write("file", "no number")
        assert flow.run() == ["file"]
        assert flow["chart"] == 30
        return flow

    def test_a_slicer_works_on_them(self, broken):
        for k in (20, 40):              # and again, once it is out of date
            broken.ran.clear()
            broken.move("slicer", k)
            broken.settle()
            assert broken.ran == ["slicer", "chart"]
            assert broken["chart"] == 3 * k
        assert broken.out_of_date() == {"file", "clean", "slicer", "chart"}
        broken.write("file", "7")
        broken.run()
        assert broken["chart"] == 280 and not broken.out_of_date()

    def test_what_was_paid_for_between_two_slicers_is_not_paid_for_again(
            self, broken):
        broken.work("second", "chart")
        broken.move("slicer", 20)
        broken.settle()
        broken.ran.clear()
        broken.move("second", 2)
        broken.settle()
        assert broken.ran == ["second"] and broken["second"] == 120

    def test_the_new_ones_can_be_saved_as_out_of_date(self, broken):
        from flograph.engine import cache_persistence
        broken.move("slicer", 20)
        broken.settle()
        saved = {nid: print_ for nid, _entry, print_, _frozen in
                 cache_persistence.plan_cache_save(broken.graph,
                                                   broken.engine.cache)}
        assert saved["chart"].startswith("behind:")

    def test_an_edit_above_the_slicer_is_not_papered_over(self, broken):
        """`clean` was asked something new, so its last result is no good."""
        broken.graph.set_param("clean", "k", 2)
        broken.ran.clear()
        broken.move("slicer", 20)
        broken.settle()
        assert broken.ran == ["clean", "slicer", "chart"]
        assert broken["chart"] == 120

    def test_the_light_says_there_is_something_to_see(self, broken):
        """Drawn hollow for a node out of date; grey says it has nothing."""
        nodes = broken.graph.nodes
        assert nodes["chart"].status is NodeStatus.DONE and nodes["chart"].dirty
        broken.graph.set_param("clean", "k", 2)
        broken.run()
        assert nodes["clean"].status is NodeStatus.IDLE


class TestDropOutput:
    def test_a_database_asked_again_brings_everything_with_it(self, flow):
        """For a new chart. The total beside it was drawn from what the
        database said before."""
        query = flow.read("query")
        for param in query.spec.params:
            param.type = "string"               # nothing can say it changed
        flow.graph.set_drop_output("query", True)
        flow.work("total", "query", 10)
        flow.run()
        flow.write("query", "99")
        flow.work("chart", "query", 10)
        assert set(flow.run()) == {"query", "total", "chart"}
        assert flow["total"] == flow["chart"] == 990

    def test_a_file_that_is_the_same_does_not(self, flow):
        flow.read("file")
        flow.graph.set_drop_output("file", True)
        flow.work("total", "file", 10)
        flow.run()
        flow.work("chart", "file", 10)
        assert flow.run() == ["file", "chart"]

    def test_a_file_replaced_just_after_it_was_looked_at(self, flow,
                                                         monkeypatch):
        """The new reader gets the new one, so the old reader is behind."""
        flow.read("file")
        flow.graph.set_drop_output("file", True)
        flow.work("total", "file", 10)
        flow.run()
        flow.work("chart", "file", 10)
        real = sources.compare

        def then_replaced(*args):
            state = real(*args)
            flow.write("file", "222")
            return state
        with monkeypatch.context() as patch:
            patch.setattr(sources, "compare", then_replaced)
            assert flow.run() == ["file", "chart"]
        assert flow["chart"] == 2220 and flow["total"] == 10
        assert flow.out_of_date() == {"total"}
        flow.run()
        assert flow["total"] == 2220 and not flow.out_of_date()

    def test_ticked_during_a_run_it_waits_for_the_last_reader(self, flow):
        flow.read("file")
        flow.read("slow")
        flow.work("both", "file", 10, b="slow")
        flow.shut("slow")
        flow.engine.run_all()
        flow.qtbot.waitUntil(lambda: flow["file"] == 1, timeout=15000)
        flow.graph.set_drop_output("file", True)
        assert flow["file"] == 1
        flow.open("slow")
        flow.settle()
        assert flow["both"] == 11 and flow.graph.nodes["file"].released

    def test_ticked_after_a_run_it_goes_at_once(self, flow):
        flow.read("file")
        flow.run("file")
        flow.graph.set_drop_output("file", True)
        assert flow.graph.nodes["file"].released


    def test_ticked_on_one_that_is_out_of_date(self, flow):
        """It sat out the Run that brought the new file in. With its last
        result gone, what is below it still has to hear of the new one."""
        flow.read("file")
        flow.work("sort", "file", type_id="flograph.transform.sort")
        flow.work("total", "sort", 10, type_id="flograph.transform.total")
        flow.run()
        flow.graph.set_manual("sort", True)
        flow.write("file", "222")
        assert flow.run() == ["file"] and flow["total"] == 10
        flow.graph.set_manual("sort", False)
        flow.graph.set_drop_output("sort", True)
        assert flow.run() == ["sort", "total"] and flow["total"] == 2220

    @pytest.mark.parametrize("how", ["not wired", "fails"])
    def test_asked_again_for_a_step_that_never_works(self, flow, how):
        """Every press asks the database again for the chart that can't be
        drawn. What is paid for has nothing to do with that."""
        flow._add("database", COUNT, "test.database")
        flow.graph.set_drop_output("database", True)
        flow.work("paid", "database")
        flow._add("broken", WORK, "test.broken")
        if how == "fails":
            flow.read("words", "not a number")
            flow.graph.connect("words", "value", "broken", "value")
        flow.work("chart", "database", b="broken")
        flow.run()
        assert flow["paid"] == 1
        for _press in range(2):
            assert "paid" not in flow.run()
        assert flow["paid"] == 1 and "paid" not in flow.out_of_date()
        # mended, and both are drawn from what the database says now
        if how == "fails":
            flow.write("words", "5000")
        else:
            flow.read("words", "5000")
            flow.graph.connect("words", "value", "broken", "value")
        ran = flow.run()
        assert ran.count("paid") == 1 and ran.count("database") == 1
        assert flow["chart"] == flow["paid"] + 5000
        assert flow["paid"] == 4 and not flow.out_of_date()
        assert flow.run() == []

    def test_what_is_below_a_frozen_reader_is_left_alone(self, flow,
                                                         monkeypatch):
        """The dropped file came back with something newer. The frozen step
        goes on handing out what it has."""
        flow.read("file")
        flow.graph.set_drop_output("file", True)
        flow.work("total", "file")
        flow.work("frozen", "file")
        flow.work("paid", "frozen")
        flow.run()
        flow.graph.set_frozen("frozen", True)
        flow.work("chart", "file")
        real = flow.engine._begin

        def begin(request, check):
            flow.write("file", "222")       # just after it was looked at
            real(request, check)
        with monkeypatch.context() as m:
            m.setattr(flow.engine, "_begin", begin)
            flow.run("chart")
        assert flow["chart"] == 222
        assert flow.out_of_date() == {"total", "frozen"}


# A database: another answer each time it is asked.
COUNT = """
NODE = {"label": "Count", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "gate", "type": "string", "default": ""}]
def run(ctx):
    path = ctx.params["gate"]
    with open(path, "a") as f:
        f.write("x")
    with open(path) as f:
        return len(f.read())
"""


class TestAResultThatHasGone:
    """The project file was moved, or another window saved over it."""

    @pytest.fixture
    def on_disk(self, flow):
        def lost(*_):
            raise OSError("gone")
        flow.read("file")
        flow.work("total", "file", 10)
        flow.run()
        flow.engine.cache.set_loader(lost)
        flow.engine.cache.register_spilled(
            "file", "p.flograph", 0.0, memory_bytes=8, port_names=("value",))
        return flow

    def test_the_step_runs_again_and_what_was_made_from_it_stands(
            self, on_disk):
        assert on_disk.engine.cache.outputs_for("file") == {}
        assert on_disk.out_of_date() == {"file"} and on_disk["total"] == 10
        on_disk.run()
        assert on_disk["file"] == 1 and not on_disk.out_of_date()

    def test_so_does_one_that_handed_the_same_result_on(self, flow):
        """A Reroute has no copy of its own. Its reader still stands."""
        flow.read("file")
        flow.work("on", "file")
        flow.work("total", "on", 10)
        flow.run()
        cache = flow.engine.cache
        cache.register_spilled("file", "p.flograph", 0.0, memory_bytes=8,
                               port_names=("value",))
        cache.register_spilled("on", None, 0.0, memory_bytes=8,
                               port_names=("value",), alias_of="file",
                               alias_port="value")
        cache.set_loader(lambda *_: None)
        assert cache.outputs_for("on") == {}
        assert flow.out_of_date() == {"file", "on"}
        flow.run()
        assert flow["on"] == 1 and flow["total"] == 10
        assert not flow.out_of_date()

    def test_a_run_that_finds_out_puts_it_right_itself(self, on_disk):
        on_disk.graph.set_param("total", "k", 20)
        on_disk.run()
        assert on_disk["total"] == 20 and not on_disk.out_of_date()

    def test_nothing_is_worked_out_from_a_result_that_is_not_there(self, flow):
        """Down as having one, whatever became of it. A total without half
        its rows is worse than none."""
        flow.read("file")
        flow.work("total", "file", 10)
        flow.run()
        flow.engine.cache.get("file").outputs = {}
        flow.graph.set_param("total", "k", 20)
        flow.ran.clear()
        flow.run()
        assert "total" not in flow.ran and flow.graph.nodes["total"].dirty

    def test_one_that_arrives_late_is_not_put_in_another_flow(self, on_disk):
        """Two projects made from each other have the same node ids."""
        engine = on_disk.engine
        engine._warm_for[9] = {"file": engine.cache.get("file")}
        engine.cache.clear()
        engine.cache.set("file", {"value": 5}, 0.0)
        engine._on_entry_warmed("file", {"value": 1}, 9)
        assert on_disk["file"] == 5


def test_a_deleted_step_comes_back_from_undo_at_rest(flow):
    from flograph.ui.commands import RemoveSelectionCommand
    flow.read("file")
    last = flow.work("last", "file")
    flow.shut("file")
    flow.engine.run_all()
    flow.until_running("file")
    assert last.status is NodeStatus.QUEUED
    command = RemoveSelectionCommand(flow.graph, ["last"])
    command.redo()
    command.undo()
    assert last.status is NodeStatus.IDLE
    flow.open("file")
    flow.settle()


def test_a_pasted_step_comes_back_from_redo_at_rest(flow):
    """Taken back while they ran and put there again after the run, the two
    said "running" and "queued" until the next one."""
    from flograph.ui.commands import AddNodeCommand
    steps = [flow.read("file"), flow.work("last", "file")]
    paste = [AddNodeCommand(flow.graph, node) for node in steps]
    flow.shut("file")
    flow.engine.run_all()
    flow.until_running("file")
    assert steps[1].status is NodeStatus.QUEUED
    for command in reversed(paste):
        command.undo()
    flow.open("file")
    flow.settle()
    for command in paste:
        command.redo()
    assert [node.status for node in steps] == [NodeStatus.IDLE] * 2


class TestAnotherStepInItsPlace:
    """An update of a component puts a new step where the old one was, under
    the same id, and the old one may still be running."""

    REPORTS = READ.replace("    return int",
                           "    ctx.progress(0.5)\n    return int")

    @pytest.fixture
    def swapped(self, flow):
        """Has "file" read `text`, puts another "file" there while it is at
        it, and returns that and the step below."""
        from flograph.ui.commands import AddNodeCommand, RemoveSelectionCommand

        def swap(text):
            flow.write("old", text)
            old = flow._add("file", self.REPORTS, "test.file",
                            path=str(flow.folder / "old.txt"))
            last = flow.work("last", "file")
            flow.shut("file")
            flow.engine.run_all()
            flow.until_running("file")
            RemoveSelectionCommand(flow.graph, ["file"]).redo()
            flow.write("new", "20")
            new = NodeInstance.create(old.spec)
            new.id = "file"
            new.params.update(old.params, path=str(flow.folder / "new.txt"))
            AddNodeCommand(flow.graph, new).redo()
            flow.graph.connect("file", "value", "last", "value")
            return new, last
        return swap

    def at_rest(self, node):
        return (node.status is NodeStatus.IDLE and node.dirty
                and not node.error and not node.progress)

    @pytest.mark.parametrize("text", ["1", "not a number"])
    def test_how_the_old_one_ended_is_not_its_own(self, flow, swapped, text):
        new, last = swapped(text)
        flow.open("file")
        flow.settle()
        assert self.at_rest(new) and flow["file"] is None
        assert self.at_rest(last) and flow["last"] is None
        assert flow.ends == [True]
        flow.run()
        assert flow["last"] == 20 and not flow.out_of_date()

    def test_nor_is_stop(self, flow, swapped):
        new, last = swapped("1")
        flow.engine.cancel()
        assert self.at_rest(new) and self.at_rest(last)
        flow.open("file")
        flow.qtbot.waitUntil(lambda: not flow.engine.abandoned_nodes,
                             timeout=15000)
        assert self.at_rest(new) and flow["file"] is None


# What anybody's own step does that goes by the date.
DATED = """
NODE = {"label": "Dated", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "gate", "type": "string", "default": ""}]
def run(ctx):
    import os, time
    from flograph.core.clock import note_day
    note_day()
    end = time.monotonic() + 10
    while not os.path.exists(ctx.params["gate"]) and time.monotonic() < end:
        time.sleep(0.005)
    return 1
"""


class TestTheDate:
    """A step that goes by today's date gives another answer tomorrow."""

    @pytest.fixture
    def shelf(self):
        registry = NodeRegistry()
        registry.load_builtins()
        return registry

    @pytest.fixture
    def tomorrow(self, monkeypatch):
        """From the 15th of a month, a Tuesday, to the day after."""
        from flograph.core import clock
        monkeypatch.setattr(sources, "_tick", lambda what: [
            clock.tick(what, datetime.date(2026, 12, 15))])
        return lambda: monkeypatch.setattr(sources, "_tick", lambda what: [
            clock.tick(what, datetime.date(2026, 12, 16))])

    ROWS = """
NODE = {"label": "Rows", "category": "Test", "inputs": [],
        "outputs": [("table", "dataframe")]}
def run(ctx):
    import pandas as pd
    return pd.DataFrame({"due": pd.date_range("2026-12-01", periods=9),
                         "end": pd.date_range("2026-12-03", periods=9),
                         "typed": ["2026-12-01"] * 9, "days": range(1, 10),
                         "when": ["Now", "now", "Later"] * 3})
"""

    @pytest.mark.parametrize("type_id, params, dated", [
        ("transform.filter_rows",
         dict(column="due", match="equals", value="last 30 days"), True),
        ("transform.filter_rows",
         dict(column="due", match="equals", value="2026-12-02"), False),
        ("transform.filter_rows",
         dict(column="typed", match="> greater than", value="today - 7"), True),
        # the same answer until the month is out
        ("transform.filter_rows",
         dict(column="due", match="equals", value="this month"), False),
        # the word itself, in a column that holds no dates
        ("transform.filter_rows",
         dict(column="when", match="equals", value="Now"), False),
        ("transform.filter_rows",
         dict(conditions="days > 2 and due <= today"), True),
        ("transform.filter_rows", dict(query="due <= 'today'"), True),
        ("transform.filter_rows", dict(query="when == 'now'"), False),
        ("transform.expression", dict(expressions="late = due < 'today'"),
         True),
        ("transform.complete_date_range",
         dict(date_column="due", span="explicit", start="2026-12-01",
              end="today"), True),
        ("transform.complete_date_range", dict(date_column="due"), False),
        ("transform.date_arithmetic", dict(start_column="due"), True),
        ("transform.date_arithmetic",
         dict(start_column="due", end_date="2026-12-31"), False),
        ("transform.date_arithmetic",
         dict(start_column="due", end_date="today"), True),
        ("transform.date_arithmetic",
         dict(start_column="due", mode="shift", amount=30), False),
        ("transform.date_part", dict(column="due", part="age in days"), True),
        ("transform.date_part", dict(column="due", part="year"), False),
        ("viz.gantt", dict(task="due", start="due", finish="end",
                           show_today=True), True),
        ("viz.gantt", dict(task="due", start="due", finish="end",
                           show_today=False), False),
        # with no start anywhere, it starts today
        ("viz.gantt", dict(task="due", duration="days", show_today=False),
         True),
        ("input.date", dict(preset="yesterday"), True),
        ("input.date", dict(preset="start of month"), False),
        ("input.date", dict(allow_blank=True), False),
        ("input.date_range", dict(value="last month"), False),
        ("input.date_range",
         dict(value="whole range", minimum="2026-01-01",
              maximum="2026-12-31"), False),
        ("input.input_panel", dict(fields="Due = date range due"), False),
        ("input.input_panel", dict(fields="Due = date range due",
                                   value='{"due": "last 7 days"}'), True),
        ("input.date", dict(value="2026-12-02"), False),
        ("input.date_range", dict(value="last 7 days"), True),
        ("input.date_range", dict(value='["2026-12-01", "2026-12-02"]'),
         False),
        ("input.date_time", {}, True),
        ("input.date_time", dict(value="2026-12-02T09:00"), False),
        ("io.table", dict(data='{"columns": [{"name": "A", "type": "auto"}], '
                               '"rows": [["=TODAY()"]]}'), True),
        ("io.table", dict(data='{"columns": [{"name": "A", "type": "auto"}], '
                               '"rows": [["3"]]}'), False),
        ("io.table", dict(data='{"columns": [{"name": "A", "type": "date"}], '
                               '"rows": [["today"]]}'), True),
        ("io.table", dict(data='{"columns": [{"name": "A", "type": "text"}], '
                               '"rows": [["today"]]}'), False),
        ("connect.duckdb_query", dict(query="select current_date as d"), True),
        ("connect.duckdb_query", dict(query="select 'now' as d"), False),
    ])
    def test_a_step_runs_again_the_next_day(self, flow, shelf, tomorrow,
                                            type_id, params, dated):
        node = NodeInstance.create(shelf.get(f"flograph.{type_id}"))
        node.id = "step"
        node.params.update(params)
        flow.graph.add_node(node)
        if node.spec.inputs and not type_id.startswith("io"):
            rows = NodeInstance.create(parse_spec(self.ROWS, "test.rows"))
            rows.id = "rows"
            flow.graph.add_node(rows)
            port = node.spec.inputs[0].name
            flow.graph.connect("rows", "table", "step", port)
        flow.run()
        assert node.status is NodeStatus.DONE, node.status_message
        assert flow.run() == []                 # the same day
        tomorrow()
        checks = []
        flow.engine.sources_checked.connect(checks.append)
        assert flow.run() == (["step"] if dated else [])
        assert [c.dated for c in checks if c.dated] == (
            [["step"]] if dated else [])

    def test_it_is_not_a_source_that_was_read(self, flow, shelf):
        node = NodeInstance.create(shelf.get("flograph.input.date"))
        flow.graph.add_node(node)
        flow.run()
        flow.run()
        assert flow.nothing[-1].last_read is None

    def test_the_minute_counts_where_the_time_does(self, flow, monkeypatch):
        flow._add("now", """
NODE = {"label": "Now", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "gate", "type": "string", "default": ""}]
def run(ctx):
    from flograph.core.clock import note_minute
    note_minute()
    return 1
""", "test.now")
        ticks = {"day": 1, "minute": 1}
        monkeypatch.setattr(sources, "_tick",
                            lambda what: [ticks.get(what, 0)])
        flow.run()
        assert flow.run() == []
        ticks["minute"] = 2
        assert flow.run() == ["now"]

    def test_a_result_saved_before_that_was_noted(self, shelf):
        """With no telling when it ran, once more is right; ran today, not."""
        node = NodeInstance.create(shelf.get("flograph.transform.filter_rows"))
        node.params.update(column="due", match="equals", value="this month")
        now = datetime.datetime.now().timestamp()
        assert sources.from_before(node, None)[0] == sources.UNSURE
        assert sources.from_before(node, now - 90000)[0] == sources.UNSURE
        state, record = sources.from_before(node, now)
        assert state == sources.SAME and sources.is_record(record)
        node.params.update(value="last name", column="Last Modified")
        assert sources.from_before(node, None)[0] == sources.SAME
        # somebody else's word for it, come by a wire or from a variable
        assert sources.from_before(node, None, wired=["table", "value"])[0] \
            == sources.UNSURE
        node.params.update(value="${period}")
        assert sources.from_before(node, None)[0] == sources.UNSURE

    def test_a_file_is_not_forgotten_for_the_date(self, shelf, tmp_path):
        """Read SQLite goes by both."""
        import sqlite3
        with sqlite3.connect(tmp_path / "a.db") as con:
            con.execute("create table t (x)")
        con.close()
        node = NodeInstance.create(shelf.get("flograph.io.read_sqlite"))
        node.params.update(path=str(tmp_path / "a.db"),
                           query="select * from t where x > date('now')")
        now = datetime.datetime.now().timestamp()
        state, record = sources.from_before(node, now + 60)
        assert state == sources.SAME
        assert {r["kind"] for r in record["reads"]} == {"file", "clock"}

    def test_a_flow_run_by_another_is_run_once_to_be_sure(self, shelf,
                                                          tmp_path):
        """What it read was written down nowhere."""
        node = NodeInstance.create(shelf.get("flograph.scripting.run_flow"))
        node.params.update(project=str(tmp_path / "child.flograph"))
        assert sources.from_before(node, None)[0] == sources.MISSING
        (tmp_path / "child.flograph").write_text("{}")
        later = datetime.datetime.now().timestamp() + 60
        assert sources.from_before(node, later)[0] == sources.UNSURE

    def test_a_step_that_writes_leaves_the_date_alone(self, flow, tomorrow):
        """The word is in its code, as the name of a column."""
        flow._add("last30", DATED, "test.last30")
        flow._add("writer", """
NODE = {"label": "Writer", "category": "Test", "inputs": [("value", "any")],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "gate", "type": "string", "default": ""}]
def run(ctx, value):
    with open(ctx.params["gate"], "w") as f:
        f.write("day")
    return "day"
""", "user.writer")
        flow.graph.connect("last30", "value", "writer", "value")
        assert flow.run() == ["last30", "writer"]
        assert flow.run() == []
        # it is midnight between the two
        flow.graph.mark_dirty("writer")
        tomorrow()
        flow.run()
        assert flow.run() == []
        assert flow.engine.cache.reads["last30"]["reads"] == [
            {"kind": "clock", "path": "day", "sig": sources._tick("day")}]

    def test_run_pressed_after_midnight(self, flow, tomorrow):
        flow._add("long", DATED, "test.long")
        flow.shut("long")
        flow.engine.run_all()
        flow.until_running("long")
        reading = flow.engine._running["long"].reading
        flow.qtbot.waitUntil(lambda: bool(reading._clock), timeout=15000)
        tomorrow()
        flow.engine.run_all()
        flow.open("long")
        flow.settle()
        assert flow.ran == ["long", "long"] and not flow.out_of_date()

    def test_a_slider_is_no_reason_to_pay_for_a_new_day(self, flow, tomorrow):
        """A filter that lets its value go comes back for the chart, with
        today's rows. What else reads it is told, and runs when asked."""
        flow._add("recent", DATED, "test.recent")
        flow.work("chart", "recent")
        flow.work("paid", "recent")
        flow.graph.set_drop_output("recent", True)
        flow.run()
        tomorrow()
        flow.ran.clear()
        flow.move("chart", 2)
        flow.settle()
        assert flow.ran == ["recent", "chart"]
        assert flow.out_of_date() == {"paid"}
        assert "paid" in flow.run() and not flow.out_of_date()


def test_a_typed_table_is_not_a_source(flow):
    registry = NodeRegistry()
    registry.load_builtins()
    table = NodeInstance.create(registry.get("flograph.io.table"))
    flow.graph.add_node(table)
    flow.run()
    flow.run()
    assert flow.nothing[-1].up_to_date and flow.nothing[-1].last_read is None


def test_a_step_that_ends_while_the_files_are_looked_at(flow, monkeypatch):
    """Too busy to be asked about when Run was pressed, and done by the time
    the answer about the others came."""
    import threading

    from flograph.engine import scheduler
    flow.read("file")
    flow.read("other")
    flow.work("total", "file", 10)
    flow.shut("file")
    flow.engine.run_all()
    flow.until_running("file")
    flow.qtbot.waitUntil(lambda: flow["other"] == 1, timeout=15000)
    flow.qtbot.wait(60)
    flow.write("file", "222")
    go = threading.Event()
    monkeypatch.setattr(scheduler, "CHECK_PATIENCE_S", 0.0)
    monkeypatch.setattr(sources, "compare", lambda *a, _real=sources.compare:
                        (go.wait(10), _real(*a))[1])
    flow.engine.run_all()
    assert flow.engine.checking
    flow.open("file")
    flow.qtbot.waitUntil(lambda: flow["file"] == 1, timeout=15000)
    go.set()
    flow.settle()
    assert flow["total"] == 2220 and not flow.out_of_date()


def test_a_frozen_report_with_a_gap_is_marked_when_the_chart_comes(flow):
    """It goes on showing what it has, and says that it is behind."""
    flow.read("file", "no number")
    flow.work("total", "file")
    flow.run()
    from flograph.core.graph import Page
    flow.graph.add_page(Page(id="p", title="p", kind="report"))
    flow.graph.set_page_body("p", "![[total]]")
    report = NodeInstance.create(parse_spec('''
NODE = {"label": "Save", "category": "Test", "inputs": [],
        "outputs": [("value", "any")], "reads_report": "page"}
PARAMS = [{"name": "page", "type": "page_ref", "default": ""},
          {"name": "if_errors", "type": "choice", "default": "Save anyway",
           "options": ["Don't save", "Save anyway"]}]
def run(ctx):
    return 1
''', "test.save"))
    report.id = "report"
    flow.graph.nodes["total"].label_override = "total"
    flow.graph.add_node(report)
    flow.graph.set_param("report", "page", "p")
    flow.run()
    assert not report.dirty
    flow.graph.set_frozen("report", True)
    flow.write("file", "7")
    flow.run()
    assert flow["total"] == 7 and report.dirty and flow["report"] == 1


def test_a_press_walks_a_long_flow_once(flow, monkeypatch):
    """Not once for each step in it, which is a second on a big one."""
    flow.read("s0")
    for i in range(1, 120):
        flow.work(f"s{i}", f"s{i - 1}")
    flow.run()
    asked = []
    real = Graph.predecessors
    monkeypatch.setattr(Graph, "predecessors",
                        lambda self, nid: (asked.append(nid),
                                           real(self, nid))[1])
    assert flow.run() == []
    assert len(asked) <= 10 * 120
