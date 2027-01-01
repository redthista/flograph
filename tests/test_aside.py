"""Results that a pick or an entry replaces are set aside, and put back when it
is taken back (flograph.engine.aside)."""
import os
import random
from dataclasses import replace

import pytest

from flograph.core import (
    Graph, NodeInstance, NodeStatus, Page, Tile, parse_spec)
from flograph.engine import (
    ExecutionEngine, aside, cache_persistence, pressure)
from flograph.engine.aside import Aside

#: `flograph.` steps count as giving the same answer whenever they are asked,
#: others as code of somebody's own, which may not.
OURS, OWN = "flograph.util.for_a_test", "test.own"

NUMBER = """
NODE = {"label": "Number", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "n", "type": "int", "default": 1000}]
def run(ctx):
    return ctx.params["n"] + 0
"""

SUM = """
NODE = {"label": "Sum", "category": "Test",
        "inputs": [("a", "any"), ("b", "any", {"optional": True})],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "n", "type": "int", "default": 1000}]
def run(ctx, a, b=None):
    if ctx.params["n"] < 0:
        raise ValueError("no negative numbers")
    if ctx.params["n"] == 7000:
        ctx.lost("1 row left out")
    return (a * 3 + (b or 0) * 7 + ctx.params["n"]) % 1_000_000_007
"""

# One setting that is for the eye alone, and one that is so in part.
SHOWN = """
NODE = {"label": "Shown", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "n", "type": "int", "default": 1000},
          {"name": "colour", "type": "string", "default": "",
           "cosmetic": True},
          {"name": "sheet", "type": "string", "default": '{"n": 1}',
           "presentation": ["wide"]}]
def run(ctx):
    return ctx.params["n"] + 0
"""

TEXT = """
NODE = {"label": "Text", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "text", "type": "string", "default": ""}]
def run(ctx):
    return ctx.params["text"]
"""

PASS = """
NODE = {"label": "Pass", "category": "Test", "inputs": [("a", "any")],
        "outputs": [("value", "any")]}
def run(ctx, a):
    return a
"""

READ = """
NODE = {"label": "Read", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "path", "type": "file_open", "default": ""}]
def run(ctx):
    with open(ctx.params["path"]) as fh:
        return int(fh.read())
"""

WRITE = """
NODE = {"label": "Write", "category": "Test", "inputs": [("a", "any")],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "path", "type": "file_save", "default": ""}]
def run(ctx, a):
    with open(ctx.params["path"], "w") as fh:
        fh.write(str(a))
    return a
"""

# Asks something that flograph can't look at by itself, as a database is.
QUERY = """
NODE = {"label": "Query", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "source", "type": "string", "default": ""}]
def run(ctx):
    with open(ctx.params["source"]) as fh:
        return int(fh.read())
"""

# Holds until the gate file is there, if it has a gate.
GATED = """
NODE = {"label": "Gated", "category": "Test", "inputs": [("a", "any")],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "gate", "type": "string", "default": ""}]
def run(ctx, a):
    import os, time
    end = time.monotonic() + 60
    gate = ctx.params["gate"]
    while gate and not os.path.exists(gate) and time.monotonic() < end:
        ctx.check_cancelled()
        time.sleep(0.005)
    return a * 10
"""

TABLE = """
NODE = {"label": "Table", "category": "Test", "inputs": [("a", "any")],
        "outputs": [("value", "any")]}
def run(ctx, a):
    import pandas as pd
    return pd.DataFrame({"n": range(a, a + 200)})
"""

DATES = """
NODE = {"label": "Dates", "category": "Test", "inputs": [("a", "any")],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "n", "type": "int", "default": 1000}]
def run(ctx, a):
    import pandas as pd
    from flograph.core.dates import to_dates
    table = pd.DataFrame({"day": ["03/04/2026"]})
    return str(to_dates(table["day"], "day", ctx).iloc[0].date())
"""


class Flow:
    """A flow, its engine, and what it had to say."""

    def __init__(self, qtbot, graph=None):
        self.qtbot, self.graph = qtbot, graph or Graph()
        self.engine = ExecutionEngine(self.graph)
        self.engine.max_workers = 4
        self.ran, self.back, self.failed = [], [], []
        self.engine.node_started.connect(lambda nid, *_: self.ran.append(nid))
        self.engine.node_succeeded.connect(self.back.append)
        self.engine.cache_load_failed.connect(self.failed.append)

    def add(self, script, name, *above, kind=OURS, **params):
        node = NodeInstance.create(parse_spec(script, kind))
        node.id = name
        node.params.update(params)
        self.graph.add_node(node)
        for src, port in zip(above, "ab"):
            self.graph.connect(src.id, "value", node.id, port)
        return node

    def settle(self):
        engine = self.engine
        self.qtbot.waitUntil(
            lambda: not engine.active and not engine.pending_request
            and not engine.abandoned_nodes, timeout=60000)
        self.ran, ran = [], self.ran
        self.back.clear()
        return sorted(ran)

    def run(self):
        self.engine.run_all()
        return self.settle()

    def ask(self, node_ids):
        """As a page does after a pick."""
        self.engine.request_run(node_ids)
        return self.settle()

    def pick(self, node, name, value):
        self.graph.set_param(node.id, name, value)
        return self.ask(self.engine.aside.put_back())

    def value(self, node):
        return self.engine.cache.outputs_for(node.id).get("value")

    def clean(self):
        return [n for n, node in self.graph.nodes.items() if not node.dirty]


@pytest.fixture
def flow(qtbot):
    return Flow(qtbot)


def chain(flow, **params):
    """number > first > second, and one beside them that nothing reaches."""
    number = flow.add(NUMBER, "number", n=1000)
    first = flow.add(SUM, "first", number, n=2000)
    second = flow.add(SUM, "second", first, n=3000, **params)
    beside = flow.add(SUM, "beside", number, n=4000)
    flow.run()
    return number, first, second, beside


def write(path, value):
    """Another number in a file, that shows from outside."""
    stamp = path.stat().st_mtime_ns if path.exists() else 10 ** 18
    path.write_text(str(value))
    os.utime(path, ns=(stamp + 10 ** 9, stamp + 10 ** 9))


class TestOffByDefault:
    def test_an_edit_lets_go_of_what_it_puts_out_of_date(self, flow):
        number, first, second, beside = chain(flow)
        assert flow.engine.aside is None
        flow.graph.set_param("first", "n", 2001)
        flow.graph.set_param("first", "n", 2000)
        assert flow.engine.cache.get("first") is None
        assert flow.ask(["first", "second"]) == ["first", "second"]

    def test_switched_off_it_is_as_it_was(self, flow):
        chain(flow)
        kept = Aside(flow.engine)
        flow.graph.set_param("first", "n", 2001)
        kept.end()
        assert flow.engine.aside is None
        flow.graph.set_param("first", "n", 2000)
        assert flow.ask(["first", "second"]) == ["first", "second"]
        assert flow.clean() == ["number", "first", "second", "beside"]


class TestTakenBack:
    def test_nothing_runs(self, flow):
        _number, first, second, _beside = chain(flow)
        before = flow.value(first), flow.value(second)
        kept = Aside(flow.engine)
        assert flow.pick(first, "n", 2001) == ["first", "second"]
        assert flow.value(second) == before[1] + 3
        flow.graph.set_param("first", "n", 2000)
        assert kept.put_back() == []
        assert flow.clean() == ["number", "first", "second", "beside"]
        assert flow.value(first) is before[0]
        assert flow.value(second) is before[1]
        assert flow.settle() == []

    def test_the_engine_puts_back_by_itself_before_a_run(self, flow):
        _number, first, second, _beside = chain(flow)
        Aside(flow.engine)
        flow.pick(first, "n", 2001)
        flow.graph.set_param("first", "n", 2000)
        assert flow.ask(["first", "second"]) == []
        assert not first.dirty and not second.dirty

    def test_so_does_what_was_picked_before(self, flow):
        """From one pick to the next and back again, as Ctrl+Z does."""
        _number, first, second, _beside = chain(flow)
        Aside(flow.engine)
        flow.pick(first, "n", 2001)
        flow.pick(first, "n", 2002)
        assert flow.pick(first, "n", 2001) == []
        assert flow.pick(first, "n", 2002) == []
        assert flow.pick(first, "n", 2000) == []
        assert not second.dirty

    def test_a_pick_changed_before_it_ran(self, flow):
        _number, first, second, _beside = chain(flow)
        kept = Aside(flow.engine)
        flow.graph.set_param("first", "n", 2001)
        flow.graph.set_param("first", "n", 2002)
        flow.graph.set_param("first", "n", 2000)
        assert kept.put_back() == []
        assert not first.dirty and not second.dirty

    def test_one_of_two_picks(self, flow):
        _number, first, second, _beside = chain(flow)
        kept = Aside(flow.engine)
        flow.pick(second, "n", 3001)
        flow.pick(first, "n", 2001)
        flow.graph.set_param("first", "n", 2000)
        assert kept.put_back() == []
        assert flow.value(second) == (1000 * 3 + 2000) * 3 + 3001

    def test_views_are_told_as_after_a_run(self, flow):
        """And not before all of it is in its place."""
        _number, first, second, _beside = chain(flow)
        kept = Aside(flow.engine)
        flow.pick(first, "n", 2001)
        flow.graph.set_param("first", "n", 2000)
        there, lights = [], []
        flow.engine.node_succeeded.connect(lambda nid: there.append(
            (nid, flow.engine.cache.get("second") is not None, second.dirty)))
        flow.graph.events.dirty_changed.connect(
            lambda nid, dirty: lights.append((nid, dirty)))
        kept.put_back()
        assert there == [("first", True, False), ("second", True, False)]
        assert lights == [("first", False), ("second", False)]
        assert first.status is second.status is NodeStatus.DONE

    def test_a_wire_moved_there_and_back(self, flow):
        number, first, second, beside = chain(flow)
        kept = Aside(flow.engine)
        wire = flow.graph.input_connection("second", "a")
        flow.graph.disconnect(wire.id)
        flow.graph.connect("beside", "value", "second", "a")
        assert kept.put_back() == ["second"]
        flow.settle()
        flow.graph.disconnect(flow.graph.input_connection("second", "a").id)
        flow.graph.connect("first", "value", "second", "a")
        assert kept.put_back() == []

    def test_during_a_run(self, flow, tmp_path):
        """What is running reads the cache, so it waits for the end of it."""
        gate = tmp_path / "go"
        number = flow.add(NUMBER, "number")
        busy = flow.add(GATED, "busy", number)
        last = flow.add(SUM, "last", busy)
        gate.write_text("")
        flow.run()
        before = flow.value(last)
        flow.graph.set_param("busy", "gate", str(gate))
        flow.run()
        gate.unlink()
        kept = Aside(flow.engine)
        flow.graph.set_param("number", "n", 1001)
        flow.engine.request_run(kept.put_back())
        flow.qtbot.waitUntil(lambda: busy.status is NodeStatus.RUNNING,
                             timeout=60000)
        flow.graph.set_param("number", "n", 1000)
        still = kept.put_back()
        assert still == ["number", "busy", "last"]
        assert flow.engine.cache.get("last") is None
        flow.engine.request_run(still)
        gate.write_text("")
        ran = flow.settle()
        assert ran.count("number") == ran.count("busy") == 1
        assert flow.clean() == ["number", "busy", "last"]
        assert flow.value(last) == before

    def test_a_run_that_was_stopped(self, flow, tmp_path):
        gate = tmp_path / "go"
        gate.write_text("")
        number = flow.add(NUMBER, "number")
        busy = flow.add(GATED, "busy", number, gate=str(gate))
        last = flow.add(SUM, "last", busy)
        flow.run()
        gate.unlink()
        before = flow.value(last)
        kept = Aside(flow.engine)
        flow.graph.set_param("number", "n", 1001)
        flow.engine.request_run(kept.put_back())
        flow.qtbot.waitUntil(lambda: busy.status is NodeStatus.RUNNING,
                             timeout=60000)
        flow.engine.cancel()
        flow.graph.set_param("number", "n", 1000)
        assert kept.put_back() == []
        flow.settle()
        assert flow.clean() == ["number", "busy", "last"]
        assert flow.value(last) == before
        assert {n.status for n in (number, busy, last)} == {NodeStatus.DONE}

    def test_a_pick_that_made_a_step_fail(self, flow):
        _number, first, second, _beside = chain(flow)
        kept = Aside(flow.engine)
        flow.pick(first, "n", -1)
        assert first.status is NodeStatus.ERROR and first.error is not None
        flow.graph.set_param("first", "n", 2000)
        assert kept.put_back() == []
        assert first.status is second.status is NodeStatus.DONE
        assert first.error is None and not first.status_message


class TestSomethingWasReadAgain:
    def _flow(self, flow, tmp_path, kind="flograph.io.for_a_test"):
        """data > picked > below, and data > beside."""
        write(tmp_path / "data", 1000)
        data = flow.add(READ, "data", kind=kind, path=str(tmp_path / "data"))
        picked = flow.add(SUM, "picked", data, n=2000)
        below = flow.add(SUM, "below", picked, n=3000)
        flow.add(SUM, "beside", data, n=4000)
        flow.run()
        return tmp_path / "data", picked, below

    def test_what_was_set_aside_below_it_is_old(self, flow, tmp_path):
        path, picked, below = self._flow(flow, tmp_path)
        before = flow.value(below)
        kept = Aside(flow.engine)
        flow.pick(picked, "n", 2001)
        write(path, 1100)
        assert flow.run() == ["below", "beside", "data", "picked"]
        flow.graph.set_param("picked", "n", 2000)
        assert kept.put_back() == ["picked", "below"]
        assert flow.clean() == ["data", "beside"]
        assert flow.value(below) == before      # the last good one, on show
        assert below.status is NodeStatus.DONE
        assert flow.ask(["picked", "below"]) == ["below", "picked"]
        assert flow.value(below) == (1100 * 3 + 2000) * 3 + 3000

    def test_the_same_file_is_not_newer(self, flow, tmp_path):
        _path, picked, _below = self._flow(flow, tmp_path)
        kept = Aside(flow.engine)
        flow.pick(picked, "n", 2001)
        flow.graph.mark_dirty("data")
        flow.run()
        flow.graph.set_param("picked", "n", 2000)
        assert kept.put_back() == []

    def test_a_query_may_be(self, flow, tmp_path):
        write(tmp_path / "data", 1000)
        flow.add(QUERY, "data", kind=OWN, source=str(tmp_path / "data"))
        picked = flow.add(SUM, "picked", flow.graph.nodes["data"])
        flow.run()
        kept = Aside(flow.engine)
        flow.pick(picked, "n", 2001)
        flow.engine.refresh(["data"])
        flow.run()
        flow.graph.set_param("picked", "n", 1000)
        assert kept.put_back() == ["picked"]

    def test_a_step_below_the_pick_has_only_run_because_of_it(
            self, flow, tmp_path):
        number = flow.add(NUMBER, "number")
        custom = flow.add(PASS, "custom", number, kind=OWN)
        flow.add(SUM, "last", custom)
        flow.run()
        kept = Aside(flow.engine)
        assert flow.pick(number, "n", 2) == ["custom", "last", "number"]
        flow.graph.set_param("number", "n", 1000)
        assert kept.put_back() == []

    def test_a_step_that_has_written_over_its_file(self, flow, tmp_path):
        """The file has what was picked, and goes on having it."""
        number = flow.add(NUMBER, "number")
        keep = flow.add(WRITE, "keep", number, path=str(tmp_path / "out"))
        flow.add(SUM, "last", keep)
        flow.run()
        kept = Aside(flow.engine)
        flow.graph.set_param("number", "n", 2)
        flow.graph.set_param("number", "n", 1000)
        assert kept.put_back() == []            # it hasn't been written yet
        flow.pick(number, "n", 2)
        flow.graph.set_param("number", "n", 1000)
        assert kept.put_back() == ["keep", "last"]
        assert (tmp_path / "out").read_text() == "2"
        flow.run()
        assert (tmp_path / "out").read_text() == "1000"

    def test_a_wrongly_chosen_file(self, flow, tmp_path):
        path, picked, below = self._flow(flow, tmp_path)
        write(tmp_path / "wrong", 5)
        kept = Aside(flow.engine)
        data = flow.graph.nodes["data"]
        flow.pick(data, "path", str(tmp_path / "wrong"))
        flow.graph.set_param("data", "path", str(path))
        assert kept.put_back() == []
        assert flow.value(below) == (1000 * 3 + 2000) * 3 + 3000
        reads = flow.engine.cache.reads["data"]["reads"]
        assert [read["path"] for read in reads] == [str(path)]

    def test_run_was_pressed_meanwhile(self, flow, tmp_path):
        """Nobody has looked at the first file then."""
        path, picked, below = self._flow(flow, tmp_path)
        write(tmp_path / "wrong", 5)
        kept = Aside(flow.engine)
        data = flow.graph.nodes["data"]
        flow.pick(data, "path", str(tmp_path / "wrong"))
        write(path, 1100)
        flow.run()
        assert kept.put_back() == []
        flow.graph.set_param("data", "path", str(path))
        still = kept.put_back()
        assert sorted(still) == ["below", "beside", "data", "picked"]
        flow.ask(still)
        assert flow.value(below) == (1100 * 3 + 2000) * 3 + 3000

    def test_a_refresh_that_failed(self, flow, tmp_path):
        """The step says what went wrong, and has its last result; so do the
        steps below. That is how they come back, and nothing is tried again
        for it."""
        path, picked, below = self._flow(flow, tmp_path, kind=OWN)
        flow.graph.nodes["data"].params["path"] = str(path)
        path.write_text("not a number")
        flow.engine.refresh(["data"])
        flow.run()
        data = flow.graph.nodes["data"]
        assert data.status is NodeStatus.ERROR
        assert flow.clean() == []
        kept = Aside(flow.engine)
        flow.graph.set_param("picked", "n", 2001)
        assert kept.put_back() == ["picked", "below"]
        flow.graph.set_param("picked", "n", 2000)
        assert kept.put_back() == []
        assert picked.dirty and below.dirty
        assert flow.value(below) == (1000 * 3 + 2000) * 3 + 3000

    def test_a_refresh_that_failed_meanwhile(self, flow, tmp_path):
        """Nothing newer has been read, but somebody has asked for it: all
        that goes by the file is marked, what comes back as well."""
        path, picked, below = self._flow(flow, tmp_path, kind=OWN)
        kept = Aside(flow.engine)
        flow.pick(picked, "n", 2001)
        path.write_text("not a number")
        flow.engine.refresh(["data"])
        flow.run()
        flow.graph.set_param("picked", "n", 2000)
        assert kept.put_back() == []
        assert flow.clean() == []
        assert flow.value(below) == (1000 * 3 + 2000) * 3 + 3000
        write(path, 1100)
        flow.run()
        assert flow.value(below) == (1100 * 3 + 2000) * 3 + 3000
        assert flow.clean() == ["data", "picked", "below", "beside"]

    def test_a_failed_step_keeps_its_message(self, flow, tmp_path):
        path, picked, _below = self._flow(flow, tmp_path, kind=OWN)
        path.write_text("not a number")
        flow.engine.refresh(["data"])
        flow.run()
        data = flow.graph.nodes["data"]
        said = data.status_message
        kept = Aside(flow.engine)
        flow.graph.set_param("data", "path", str(tmp_path / "other"))
        flow.graph.set_param("data", "path", str(path))
        assert kept.put_back() == []
        assert data.status is NodeStatus.ERROR and data.dirty
        assert data.status_message == said and data.error is not None
        assert flow.value(data) == 1000

    def test_dates_read_the_other_way_round(self, flow):
        number = flow.add(NUMBER, "number")
        dates = flow.add(DATES, "dates", number)
        flow.graph.set_date_order("day")
        flow.run()
        assert flow.value(dates) == "2026-04-03"
        kept = Aside(flow.engine)
        flow.pick(dates, "n", 5)
        flow.graph.set_date_order("month")
        flow.run()
        flow.graph.set_param("dates", "n", 1000)
        assert kept.put_back() == ["dates"]
        flow.ask(["dates"])
        assert flow.value(dates) == "2026-03-04"


class TestWhatGoesWithAResult:
    def test_what_it_left_out(self, flow):
        _number, first, _second, _beside = chain(flow)
        kept = Aside(flow.engine)
        flow.pick(first, "n", 7000)
        assert first.lost == ("1 row left out",)
        flow.pick(first, "n", 2000)
        assert first.lost == ()
        flow.graph.set_param("first", "n", 7000)
        assert kept.put_back() == []
        assert first.lost == ("1 row left out",)

    def test_drop_output(self, flow):
        _number, first, second, _beside = chain(flow)
        flow.graph.set_drop_output("first", True)
        assert first.released
        kept = Aside(flow.engine)
        flow.pick(first, "n", 2001)
        flow.graph.set_param("first", "n", 2000)
        assert not first.released
        assert kept.put_back() == []
        assert first.released and not first.dirty
        assert flow.engine.cache.get("first") is None
        assert not second.dirty
        # and it runs for a new reader, as it does anyway
        assert flow.pick(second, "n", 3001) == ["first", "second"]
        flow.graph.set_param("second", "n", 3000)
        assert kept.put_back() == []

    def test_a_value_handed_on_by_a_step_that_let_go_of_it(self, flow):
        number = flow.add(NUMBER, "number")
        table = flow.add(TABLE, "table", number)
        on = flow.add(PASS, "on", table)
        flow.graph.set_drop_output("table", True)
        flow.run()
        kept = Aside(flow.engine)
        flow.pick(number, "n", 5)
        flow.pick(number, "n", 6)
        flow.graph.set_param("number", "n", 5)
        assert kept.put_back() == []
        cache = flow.engine.cache
        assert table.released and cache.get("on").alias_of is None
        assert cache.total_bytes() > cache.get("on").memory_bytes
        assert list(flow.value(on)["n"])[0] == 5

    def test_a_frozen_step(self, flow):
        _number, first, second, _beside = chain(flow)
        flow.graph.set_frozen("second", True)
        value = flow.value(second)
        kept = Aside(flow.engine)
        flow.pick(first, "n", 2001)
        assert second.dirty and flow.value(second) == value
        flow.graph.set_param("first", "n", 2000)
        assert kept.put_back() == []
        assert not second.dirty and flow.value(second) == value

    def test_a_step_that_waits_to_be_asked(self, flow):
        _number, first, second, _beside = chain(flow)
        last = flow.add(SUM, "last", second)
        flow.run()
        flow.graph.set_manual("second", True)
        value = flow.value(last)
        kept = Aside(flow.engine)
        flow.pick(first, "n", 2001)
        assert second.dirty and last.dirty
        flow.graph.set_param("first", "n", 2000)
        assert kept.put_back() == []
        assert not second.dirty and not last.dirty
        assert flow.value(last) == value

    def test_a_result_from_before_an_update(self, flow):
        """It is there to be looked at, and still that when it comes back."""
        _number, _first, second, _beside = chain(flow)
        cache = flow.engine.cache
        flow.graph.mark_behind("second")        # and gone with that
        cache.register_spilled("second", "old.flograph", 0.1,
                               made={"flograph": "0.1.1"}, before="earlier",
                               port_names=("value",))
        kept = Aside(flow.engine)
        flow.graph.set_param("first", "n", 2001)
        assert cache.get("second") is None
        flow.graph.set_param("first", "n", 2000)
        assert kept.put_back() == []
        assert cache.before == {"second": "earlier"} and second.dirty

    def test_a_setting_that_only_says_how_it_looks(self, flow):
        """It put nothing out of date, so it is no reason to run either."""
        number = flow.add(SHOWN, "number")
        last = flow.add(SUM, "last", number)
        flow.run()
        kept = Aside(flow.engine)
        flow.pick(number, "n", 5)
        flow.graph.set_param("number", "colour", "red")
        flow.graph.set_param("number", "sheet", '{"n": 1, "wide": 2}')
        flow.graph.set_param("number", "n", 1000)
        assert kept.put_back() == [] and not last.dirty
        flow.graph.set_param("number", "sheet", '{"n": 2, "wide": 2}')
        assert kept.put_back() == ["number", "last"]

    def test_what_an_env_file_says(self, flow):
        graph = flow.graph
        graph.set_env({"PLACE": "north"})
        named = flow.add(TEXT, "named", text="${env:PLACE}")
        flow.run()
        kept = Aside(flow.engine)
        graph.set_env({"PLACE": "north", "OTHER": "1"})
        assert kept.put_back() == []
        graph.set_env({"PLACE": "south"})
        assert kept.put_back() == ["named"]
        flow.ask(["named"])
        assert flow.value(named) == "south"
        graph.set_env({"PLACE": "north"})
        assert kept.put_back() == [] and flow.value(named) == "north"

    def test_a_step_whose_node_pack_is_not_here(self, flow):
        """It can't run, and what is below it is as the file has it. That has
        gone out of date with a pick above it, and comes back."""
        _number, first, second, _beside = chain(flow)
        first.spec = replace(first.spec, broken=True, source="")
        first.saved_mark = "from the file"
        value = flow.value(second)
        kept = Aside(flow.engine)
        flow.graph.set_param("number", "n", 5)
        assert len(kept.put_back()) == 4
        assert flow.engine.cache.get("second") is None
        flow.graph.set_param("number", "n", 1000)
        assert kept.put_back() == []
        assert not first.dirty and not second.dirty
        assert flow.value(second) == value

    def test_a_step_that_is_deleted(self, flow):
        _number, first, second, _beside = chain(flow)
        kept = Aside(flow.engine)
        flow.pick(first, "n", 2001)
        flow.graph.remove_node("second")
        flow.graph.set_param("first", "n", 2000)
        assert kept.put_back() == []
        assert sorted(kept.at_home().graph.nodes) == [
            "beside", "first", "number"]
        flow.graph.add_node(second)
        flow.graph.connect("first", "value", "second", "a")
        assert kept.put_back() == ["second"]

    def test_steps_that_hand_a_value_on_hold_it_once(self, flow):
        number = flow.add(NUMBER, "number")
        table = flow.add(TABLE, "table", number)
        flow.add(PASS, "again", flow.add(PASS, "on", table))
        flow.run()
        cache = flow.engine.cache
        size = cache.total_bytes()
        links = {n: cache.get(n).alias_of for n in ("on", "again")}
        assert links == {"on": "table", "again": "on"}
        kept = Aside(flow.engine)
        flow.pick(number, "n", 2)
        assert cache.total_bytes() == size
        flow.graph.set_param("number", "n", 1000)
        assert kept.put_back() == []
        assert cache.total_bytes() == size
        assert {n: cache.get(n).alias_of for n in links} == links
        flow.graph.mark_dirty("table")
        flow.run()
        assert cache.total_bytes() == size


def saved(flow, path):
    """The flow saved, as it stands, and opened again as the window does."""
    plan = cache_persistence.plan_project_save(flow.graph, flow.engine.cache)
    cache_persistence.write_project(path, plan)
    return opened(flow, plan, path)


def opened(flow, plan, path):
    graph = Graph()
    for node in flow.graph.nodes.values():
        copied = NodeInstance.create(node.spec)
        copied.id = node.id
        graph.add_node(copied)
    for entry in plan.project["graph"]["nodes"]:
        node = graph.nodes[entry["id"]]
        node.params.update(entry["params"])
        node.frozen, node.manual = entry["frozen"], entry["manual"]
    for wire in flow.graph.connections.values():
        graph.connect(wire.src_node, wire.src_port, wire.dst_node,
                      wire.dst_port)
    other = Flow(flow.qtbot, graph)
    cache = other.engine.cache
    for node_id in cache_persistence.register_cache(graph, cache, path):
        if node_id not in cache.behind:
            graph.mark_clean(node_id)
        graph.set_status(node_id, NodeStatus.DONE)
    return other


class TestACopyInTheProjectFile:
    @pytest.fixture(autouse=True)
    def _everything_is_big(self, monkeypatch):
        monkeypatch.setattr(aside, "SMALL", 0)

    def _opened(self, flow, tmp_path):
        """number > table > on, opened from a file, the table looked at."""
        number = flow.add(NUMBER, "number")
        flow.add(PASS, "on", flow.add(TABLE, "table", number))
        flow.run()
        other = saved(flow, tmp_path / "flow.flograph")
        for name in ("table", "on"):
            assert len(other.value(other.graph.nodes[name])) == 200
        return other

    def test_that_is_what_is_set_aside(self, flow, tmp_path):
        """And not the table beside it, in memory."""
        flow = self._opened(flow, tmp_path)
        kept = Aside(flow.engine)
        flow.pick(flow.graph.nodes["number"], "n", 5)
        set_aside = [each for name in ("table", "on")
                     for each in kept._kept[name]]
        assert len(set_aside) == 2
        for each in set_aside:
            assert not each.entry.resident and not each.entry.outputs
            assert each.entry.stored.node_id == "table"

    def test_also_for_a_step_that_has_run_since(self, flow, tmp_path):
        """What it hands on is the table from the file."""
        flow = self._opened(flow, tmp_path)
        flow.graph.mark_dirty("on")
        assert flow.run() == ["on"]
        assert flow.engine.cache.get("on").stored is None
        kept = Aside(flow.engine)
        flow.pick(flow.graph.nodes["number"], "n", 5)
        assert not any(kept._kept[name][0].entry.resident
                       for name in ("table", "on"))
        flow.graph.set_param("number", "n", 1000)
        assert kept.put_back() == []
        assert list(flow.value(flow.graph.nodes["on"])["n"])[0] == 1000

    def test_it_is_read_back_before_anybody_is_told(self, flow, tmp_path):
        flow = self._opened(flow, tmp_path)
        cache = flow.engine.cache
        kept = Aside(flow.engine)
        flow.pick(flow.graph.nodes["number"], "n", 5)
        flow.graph.set_param("number", "n", 1000)
        told = []
        flow.engine.node_succeeded.connect(
            lambda nid: told.append((nid, cache.is_resident(nid))))
        assert kept.put_back() == []
        assert flow.clean() == ["number", "table", "on"]
        flow.qtbot.waitUntil(lambda: len(told) == 3, timeout=60000)
        # nobody had looked at the number, so it is left where it is
        assert sorted(told) == [("number", False), ("on", True),
                                ("table", True)]
        assert cache.get("on").alias_of == "table"
        assert (cache.get("on").outputs["value"]
                is cache.get("table").outputs["value"])
        assert list(cache.get("on").outputs["value"]["n"])[:2] == [1000, 1001]

    def test_what_nobody_had_looked_at_is_left_there(self, flow, tmp_path):
        number = flow.add(NUMBER, "number")
        flow.add(TABLE, "table", number)
        flow.run()
        flow = saved(flow, tmp_path / "flow.flograph")
        kept = Aside(flow.engine)
        flow.pick(flow.graph.nodes["number"], "n", 5)
        flow.graph.set_param("number", "n", 1000)
        assert kept.put_back() == []
        assert not flow.engine.cache.is_resident("table")
        assert len(flow.value(flow.graph.nodes["table"])) == 200

    def test_another_window_saved_over_the_file(self, flow, tmp_path):
        """The step is out of date after all, as it would be without a pick,
        and says so."""
        path = tmp_path / "flow.flograph"
        flow = self._opened(flow, tmp_path)
        kept = Aside(flow.engine)
        flow.pick(flow.graph.nodes["number"], "n", 5)
        other = Flow(flow.qtbot)
        number = other.add(NUMBER, "number", n=77)
        other.add(PASS, "on", other.add(TABLE, "table", number))
        other.run()
        saved(other, path)
        flow.graph.set_param("number", "n", 1000)
        kept.put_back()
        flow.qtbot.waitUntil(lambda: "table" in flow.failed, timeout=60000)
        table = flow.graph.nodes["table"]
        flow.qtbot.waitUntil(lambda: table.dirty, timeout=60000)
        assert flow.engine.cache.get("table") is None
        flow.ask(kept.put_back())
        assert list(flow.value(table)["n"])[0] == 1000
        assert flow.clean() == ["number", "table", "on"]

    def test_a_small_one_stays_in_memory(self, flow, tmp_path, monkeypatch):
        """The drive may be gone when the pick is taken back."""
        flow = self._opened(flow, tmp_path)
        monkeypatch.setattr(aside, "SMALL", 1 << 20)
        kept = Aside(flow.engine)
        flow.pick(flow.graph.nodes["number"], "n", 5)
        (tmp_path / "flow.flograph").unlink()
        flow.graph.set_param("number", "n", 1000)
        assert kept.put_back() == []
        assert list(flow.value(flow.graph.nodes["on"])["n"])[0] == 1000


class TestRoom:
    def test_the_last_one_without_a_pick_stays(self, flow, monkeypatch):
        monkeypatch.setattr(aside, "ROOM", 0)
        _number, first, second, _beside = chain(flow)
        picks = {}
        Aside(flow.engine, picks)
        for n in (2001, 2002, 2003):
            picks["first"] = {"n": 2000}
            flow.pick(first, "n", n)
        assert flow.pick(first, "n", 2002) == ["first", "second"]
        picks.clear()
        assert flow.pick(first, "n", 2000) == []
        assert not second.dirty

    def test_the_newest_of_the_others_do_as_long_as_there_is_room(
            self, flow, monkeypatch):
        _number, first, _second, _beside = chain(flow)
        picks = {"first": {"n": 2000}}
        kept = Aside(flow.engine, picks)
        flow.pick(first, "n", 2001)
        size = sum(flow.engine.cache.get(n).memory_bytes
                   for n in ("first", "second"))
        monkeypatch.setattr(aside, "ROOM", size)
        flow.pick(first, "n", 2002)
        flow.pick(first, "n", 2003)
        flow.pick(first, "n", 2004)
        assert flow.pick(first, "n", 2003) == []
        assert flow.pick(first, "n", 2001) == ["first", "second"]
        assert kept.end() is None

    def test_with_memory_short_only_what_the_picks_need(self, flow):
        _number, first, second, beside = chain(flow)
        picks = {}
        kept = Aside(flow.engine, picks)
        flow.pick(beside, "n", 4001)        # an entry, and no pick
        picks["second"] = {"n": 3000}
        flow.pick(second, "n", 3001)
        flow.pick(second, "n", 3002)
        flow.engine._pressure_level = pressure.TIGHT
        kept._make_room()
        assert {n: len(each) for n, each in kept._kept.items() if each} == {
            "second": 1}
        flow.engine._pressure_level = pressure.CALM
        assert flow.pick(second, "n", 3000) == []


class TestPassedOver:
    def test_the_last_figures_stay_on_show(self, flow):
        _number, first, second, _beside = chain(flow)
        value = flow.value(second)
        kept = Aside(flow.engine)
        flow.graph.set_param("first", "n", 2001)
        flow.ask(["first"])
        assert flow.engine.cache.get("second") is None
        assert kept.show_last(["second", "beside"]) == ["second"]
        assert second.dirty and flow.value(second) == value
        assert second.status is NodeStatus.DONE
        # it is not taken for the new pick's
        assert kept.put_back() == ["second"]
        flow.graph.set_param("first", "n", 2000)
        assert kept.put_back() == []
        assert not second.dirty and flow.value(second) == value

    def test_a_run_makes_a_new_one(self, flow):
        """And what was on show is kept for when the pick is taken back."""
        _number, _first, second, _beside = chain(flow)
        kept = Aside(flow.engine)
        flow.graph.set_param("first", "n", 2001)
        kept.show_last(["first", "second"])
        assert flow.run() == ["first", "second"]
        assert flow.value(second) == (1000 * 3 + 2001) * 3 + 3000
        assert not second.dirty
        flow.graph.set_param("first", "n", 2000)
        assert kept.put_back() == []
        assert not second.dirty

    def test_from_one_pick_to_the_next(self, flow):
        _number, _first, second, _beside = chain(flow)
        value = flow.value(second)
        kept = Aside(flow.engine)
        for n in (2001, 2002, 2003):
            flow.graph.set_param("first", "n", n)
            assert kept.put_back() == ["first", "second"]
            assert kept.show_last(["first", "second"]) == ["first", "second"]
            assert flow.value(second) == value and second.dirty
            assert len(kept._kept["second"]) == 1
        # nor may a page that runs the step above take it for an answer
        flow.ask(["first"])
        assert second.dirty and flow.value(second) == value

    def test_not_a_step_that_waits_to_be_asked(self, flow):
        """What is below it would take the old figure for the answer."""
        _number, _first, second, _beside = chain(flow)
        flow.graph.set_manual("second", True)
        kept = Aside(flow.engine)
        flow.graph.set_param("first", "n", 2001)
        assert kept.show_last(["second"]) == []


class TestSavingWithoutThePicks:
    def _keep(self, flow, home, path):
        plan = cache_persistence.plan_project_save(
            home.graph, home.cache, flow.engine.history)
        cache_persistence.write_project(path, plan)
        return opened(flow, plan, path)

    def test_the_file_is_as_if_nothing_was_picked(self, flow, tmp_path):
        _number, first, second, _beside = chain(flow)
        before = {n: flow.value(node) for n, node in flow.graph.nodes.items()}
        picks = {"first": {"n": 2000}}
        kept = Aside(flow.engine, picks)
        flow.pick(first, "n", 2001)
        now = {n: flow.engine.cache.get(n) for n in flow.graph.nodes}
        home = kept.at_home()
        assert home.behind == home.missing == []
        # the live one is as it was
        assert first.params["n"] == 2001 and not second.dirty
        assert now == {n: flow.engine.cache.get(n) for n in flow.graph.nodes}
        other = self._keep(flow, home, tmp_path / "kept.flograph")
        assert other.graph.nodes["first"].params["n"] == 2000
        assert other.clean() == ["number", "first", "second", "beside"]
        assert before == {n: other.value(node)
                          for n, node in other.graph.nodes.items()}
        # and still does what it did
        assert flow.value(second) == (1000 * 3 + 2001) * 3 + 3000
        assert flow.pick(first, "n", 2000) == []

    def test_a_pick_that_has_not_run_yet(self, flow, tmp_path):
        chain(flow)
        kept = Aside(flow.engine, {"first": {"n": 2000}})
        flow.graph.set_param("first", "n", 2001)
        home = kept.at_home()
        assert home.behind == home.missing == []
        other = self._keep(flow, home, tmp_path / "kept.flograph")
        assert other.clean() == ["number", "first", "second", "beside"]

    def test_what_could_not_be_worked_out_goes_in_out_of_date(
            self, flow, tmp_path):
        """An entry above, typed while something was picked below."""
        number, _first, second, _beside = chain(flow)
        last = flow.value(second)
        kept = Aside(flow.engine, {"second": {"n": 3000}})
        flow.pick(second, "n", 3001)
        flow.pick(number, "n", 1001)
        home = kept.at_home()
        assert (home.behind, home.missing) == (["second"], [])
        other = self._keep(flow, home, tmp_path / "kept.flograph")
        assert other.graph.nodes["number"].params["n"] == 1001
        assert other.clean() == ["number", "first", "beside"]
        again = other.graph.nodes["second"]
        assert other.value(again) == last       # not a hole in the page
        assert other.run() == ["second"]
        assert other.value(again) == (1001 * 3 + 2000) * 3 + 3000

    def test_what_never_had_one_is_named(self, flow):
        number = flow.add(NUMBER, "number")
        flow.add(SUM, "never", number, n=-1)
        flow.run()
        picks = {}
        kept = Aside(flow.engine, picks)
        picks["never"] = {"n": -1}
        flow.pick(flow.graph.nodes["never"], "n", 5)
        home = kept.at_home()
        assert (home.behind, home.missing) == ([], ["never"])
        assert home.cache.get("never") is None

    def test_a_step_that_waits_to_be_asked_has_none_that_is_not_its_own(
            self, flow):
        number, _first, second, _beside = chain(flow)
        flow.graph.set_manual("second", True)
        kept = Aside(flow.engine, {"second": {"n": 3000}})
        flow.graph.set_param("second", "n", 3001)
        flow.pick(number, "n", 1001)
        assert kept.at_home().missing == ["second"]

    def test_pages_are_a_copy_too(self, flow):
        chain(flow)
        page = Page(id="page", title="Page", tiles={
            "tile": Tile(id="tile", node_id="second")})
        flow.graph.add_page(page)
        home = Aside(flow.engine).at_home()
        home.graph.pages["page"].maximized_tile = "tile"
        home.graph.pages["page"].tiles["tile"].node_id = "first"
        assert page.maximized_tile is None
        assert page.tiles["tile"].node_id == "second"

    def test_a_value_handed_on_is_stored_once(self, flow, tmp_path):
        number = flow.add(NUMBER, "number")
        flow.add(PASS, "on", flow.add(TABLE, "table", number))
        flow.run()
        kept = Aside(flow.engine, {"number": {"n": 1000}})
        flow.pick(number, "n", 5)
        home = kept.at_home()
        plan = cache_persistence.plan_project_save(home.graph, home.cache)
        assert {node_id: link for node_id, _e, _f, link in plan.blobs} == {
            "number": None, "table": None, "on": ("table", "value")}

    def test_afterwards_the_stored_copy_will_do(
            self, flow, tmp_path, monkeypatch):
        """And a result that was only in the old file is in the new one."""
        monkeypatch.setattr(aside, "SMALL", 0)
        path = tmp_path / "flow.flograph"
        number = flow.add(NUMBER, "number")
        flow.add(PASS, "on", flow.add(TABLE, "table", number))
        flow.run()
        flow = saved(flow, path)
        kept = Aside(flow.engine, {"number": {"n": 1000}})
        number = flow.graph.nodes["number"]
        for n in (5, 6):
            flow.pick(number, "n", n)
            self._keep(flow, kept.at_home(), path)
        flow.graph.set_param("number", "n", 1000)
        assert kept.put_back() == []
        table = flow.value(flow.graph.nodes["on"])
        assert list(table["n"])[0] == 1000 and flow.failed == []


# ------------------------------------------------------------------ at random

class Dice:
    """A flow made at random, and what somebody might do to it."""

    def __init__(self, flow, seed, folder):
        self.rng = rng = random.Random(seed)
        self.flow, self.folder = flow, folder
        self.files = [folder / name for name in ("one", "two", "three")]
        for path in self.files:
            write(path, rng.randrange(1000, 9000))
        for i in range(rng.randint(5, 12)):
            nodes = list(flow.graph.nodes.values())
            above = rng.sample(nodes, min(len(nodes), rng.randint(1, 2)))
            kind = rng.choice([OURS, OURS, OURS, OWN])
            what = rng.random()
            if not nodes or what < 0.2:
                script, name = rng.choice([
                    (NUMBER, "number"), (READ, "read"), (QUERY, "query")])
                node = flow.add(script, f"{name}{i}", kind={
                    "read": "flograph.io.for_a_test", "query": OWN}.get(
                        name, OURS))
                for param in ("path", "source"):
                    if param in node.params:
                        node.params[param] = str(rng.choice(self.files))
            elif what < 0.4:
                node = flow.add(PASS, f"pass{i}", above[0], kind=kind)
            else:
                node = flow.add(SUM, f"sum{i}", *above, kind=kind,
                                n=rng.randrange(1000, 9000))
            node.drop_output = rng.random() < 0.2
        self.home = {}      # {step: {setting: value with nothing picked}}
        self.undo = []
        #: something may have been read anew since the start
        self.read_again = any(
            node.drop_output and (node.type_id == OWN)
            for node in flow.graph.nodes.values())
        flow.run()
        assert len(flow.clean()) == len(flow.graph.nodes)
        if not seed % 2:
            self._hold_some_back()
        self.at_first = self.state()
        self.aside = Aside(flow.engine, self.home)

    def _hold_some_back(self):
        """Such a step hands on what it has, so what is below it need not be
        what a run from scratch gives while something is picked."""
        graph = self.flow.graph
        for node_id, node in graph.nodes.items():
            if self.rng.random() < 0.1 and node.spec.inputs:
                graph.set_bypassed(node_id, True)
        self.flow.run()
        for node_id, node in graph.nodes.items():
            what = self.rng.random()
            if what < 0.1 and not node.bypassed:
                graph.set_manual(node_id, True)
            elif what < 0.2 and not (node.bypassed or node.released):
                graph.set_frozen(node_id, True)
        assert len(self.flow.clean()) == len(graph.nodes)

    def state(self):
        """What there is to see of every step."""
        cache = self.flow.engine.cache
        return {n: (node.dirty, node.released, node.status, node.lost,
                    node.status_message, cache.peek(n),
                    cache.reads.get(n, {}).get("reads"))
                for n, node in self.flow.graph.nodes.items()}

    def pick(self):
        node = self.rng.choice([n for n in self.flow.graph.nodes.values()
                                if n.params])
        (name, value), = node.params.items()
        new = (str(self.rng.choice(self.files)) if isinstance(value, str)
               else self.rng.choice([1, 2, 3]) * 1000 + 9000)
        if new != value:
            self.undo.append((node.id, name, value))
            self._set(node.id, name, new)

    def take_back(self):
        if self.undo:
            self._set(*self.undo.pop())

    def _set(self, node_id, name, value):
        node = self.flow.graph.nodes[node_id]
        home = self.home.setdefault(node_id, {}).setdefault(
            name, node.params[name])
        self.flow.graph.set_param(node_id, name, value)
        if value == home:
            del self.home[node_id]

    def run_what_is_left(self):
        still = self.aside.put_back()
        self.flow.ask(still)

    def leave_it(self):
        self.aside.put_back()

    def press_run(self):
        # nobody looks at a file that is not chosen at the moment
        self.read_again |= any(n.startswith("read") for n in self.home)
        self.flow.run()

    def stop_at_once(self):
        self.flow.engine.request_run(self.aside.put_back())
        self.flow.engine._fire_request()
        self.flow.engine.cancel()
        self.flow.settle()

    def replace_a_file(self):
        """And have everything that reads it look."""
        self.read_again = True
        write(self.rng.choice(self.files), self.rng.randrange(1000, 9000))
        self.flow.engine.refresh([n for n in self.flow.graph.nodes
                                  if n.startswith("query")])
        self.flow.engine.run_all()
        if self.rng.random() < 0.3:
            self.flow.engine.cancel()
        self.flow.settle()

    def take_all_back(self):
        for node_id, settings in list(self.home.items()):
            for name, value in list(settings.items()):
                self._set(node_id, name, value)
        self.undo.clear()

    def from_scratch(self, graph):
        """{step: what it gives}, worked out by an engine that has nothing."""
        other = Flow(self.flow.qtbot)
        for node in graph.nodes.values():
            copied = NodeInstance.create(node.spec)
            copied.id = node.id
            copied.params = dict(node.params)
            copied.bypassed = node.bypassed
            other.graph.add_node(copied)
        for wire in graph.connections.values():
            other.graph.connect(wire.src_node, wire.src_port, wire.dst_node,
                                wire.dst_port)
        other.run()
        assert len(other.clean()) == len(graph.nodes)
        return {n: other.value(node) for n, node in other.graph.nodes.items()}

    def check(self, graph, cache, done=True):
        """Every step with a green light has what a run from scratch gives."""
        right = self.from_scratch(graph)
        for node_id, node in graph.nodes.items():
            entry = cache.get(node_id)
            if node.dirty:
                continue
            if entry is None:
                assert node.released, node_id
            else:
                assert not node.released
                assert cache.outputs_for(node_id)["value"] == right[node_id]
            if done and not node.released:
                assert node.status is NodeStatus.DONE

    def check_links(self):
        """What re-serves a value names one that is there and has it."""
        cache = self.flow.engine.cache
        for node_id, entry in cache._entries.items():
            if entry.alias_of is not None:
                source = cache.get(entry.alias_of)
                assert source.outputs[entry.alias_port] \
                    is entry.outputs["value"]
                assert node_id in cache._aliases[entry.alias_of]


@pytest.mark.parametrize("seed", range(40))
def test_anything_in_any_order(flow, tmp_path, seed):
    dice = Dice(flow, seed, tmp_path)
    does = [dice.pick] * 5 + [dice.take_back] * 3 + [
        dice.run_what_is_left] * 4 + [
        dice.leave_it, dice.stop_at_once, dice.press_run] + (
        [dice.replace_a_file] * 2 if seed % 2 else [])
    for _ in range(14):
        dice.rng.choice(does)()
        dice.check_links()
    home = dice.aside.at_home()
    dice.check(home.graph, home.cache, done=False)
    assert {n for n, node in home.graph.nodes.items() if node.dirty
            } <= {*home.behind, *home.missing} or dice.read_again
    dice.take_all_back()
    assert dice.home == {}
    still = dice.aside.put_back()
    dice.check(flow.graph, flow.engine.cache)
    dice.check_links()
    if not dice.read_again:
        assert still == [] and home.behind == home.missing == []
        now = dice.state()
        assert {n: (now[n], was) for n, was in dice.at_first.items()
                if now[n] != was} == {}
    if not seed % 2:
        return      # a step that waits to be asked is not run by the rest
    flow.ask(still)
    flow.run()
    assert len(flow.clean()) == len(flow.graph.nodes)
    dice.check(flow.graph, flow.engine.cache)
