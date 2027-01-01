"""Pressing Run gives the answer to the question as it stands now: a control
moved while the run was going (flograph issue #143), a source file replaced
under the same name (#144), and what follows from both on reopening."""
import json
import os
import subprocess
import sys
import textwrap
import threading
import time
import zipfile

import pytest

from flograph import sources
from flograph.core import Graph, NodeInstance, NodeRegistry, NodeStatus, parse_spec
from flograph.engine import (
    ExecutionEngine, OutputCache, cache_persistence, scheduler)

NUMBER = """
NODE = {"label": "Number", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "n", "type": "int", "default": 1}]
def run(ctx):
    return ctx.params["n"]
"""

PASS = """
NODE = {"label": "Pass", "category": "Test", "inputs": [("value", "any")],
        "outputs": [("value", "any")]}
def run(ctx, value):
    return value
"""

# Holds until the gate file exists, then multiplies.
GATED = """
NODE = {"label": "Gated", "category": "Test", "inputs": [("value", "any")],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "gate", "type": "string", "default": ""}]
def run(ctx, value):
    import os, time
    end = time.monotonic() + 10
    while not os.path.exists(ctx.params["gate"]) and time.monotonic() < end:
        time.sleep(0.005)
    return value * 10
"""

READ = """
NODE = {"label": "Read", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "path", "type": "file_open", "default": ""}]
def run(ctx):
    with open(ctx.params["path"]) as fh:
        return int(fh.read())
"""

TIMES_TEN = """
NODE = {"label": "Times ten", "category": "Test", "inputs": [("value", "any")],
        "outputs": [("value", "any")]}
def run(ctx, value):
    return value * 10
"""

WRITE = """
NODE = {"label": "Write", "category": "Test", "inputs": [("value", "any")],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "path", "type": "file_save", "default": ""}]
def run(ctx, value):
    with open(ctx.params["path"], "w") as fh:
        fh.write(str(value + 1))
    return value
"""

SECRET_QUERY = """
NODE = {"label": "Query", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "password", "type": "password", "default": "${env:PW}"},
          {"name": "source", "type": "string", "default": ""}]
def run(ctx):
    with open(ctx.params["source"]) as fh:
        return int(fh.read())
"""


def add(graph, script, type_id, node_id=None, **params):
    node = NodeInstance.create(parse_spec(script, type_id))
    if node_id:
        node.id = node_id
    node.params.update(params)
    graph.add_node(node)
    return node


def wire(graph, src, dst):
    graph.connect(src.id, "value", dst.id, "value")


def settle(qtbot, engine):
    qtbot.waitUntil(lambda: not engine.active and not engine.pending_request,
                    timeout=20000)


def value(engine, node, port="value"):
    return engine.cache.outputs_for(node.id).get(port)


class Heard:
    """What the engine had to say about one press of Run."""

    def __init__(self, engine):
        self.ran, self.nothing, self.checks = [], [], []
        engine.node_started.connect(lambda nid, *_: self.ran.append(nid))
        engine.nothing_to_run.connect(self.nothing.append)
        engine.sources_checked.connect(self.checks.append)

    def clear(self):
        self.ran.clear(), self.nothing.clear(), self.checks.clear()


class TestAChangeAboveARunningNode:
    """The slicer has finished and the step under it is busy when it moves."""

    def _busy(self, qtbot, tmp_path, between=0):
        gate = tmp_path / "go"
        graph = Graph()
        slicer = add(graph, NUMBER, "test.number", n=1)
        chain = [slicer]
        for _ in range(between):
            chain.append(add(graph, PASS, "test.pass"))
        chain.append(add(graph, GATED, "test.gated", gate=str(gate)))
        chain.append(add(graph, PASS, "test.pass"))
        for above, below in zip(chain, chain[1:]):
            wire(graph, above, below)
        engine = ExecutionEngine(graph)
        engine.max_workers = 4
        engine.run_all()
        qtbot.waitUntil(lambda: chain[-2].status is NodeStatus.RUNNING,
                        timeout=15000)
        return graph, engine, slicer, chain[-2], chain[-1], gate

    @pytest.mark.parametrize("between", [0, 2])
    def test_the_steps_below_get_the_new_answer(self, qtbot, tmp_path, between):
        graph, engine, slicer, busy, last, gate = self._busy(
            qtbot, tmp_path, between)
        graph.set_param(slicer.id, "n", 2)
        engine.request_run([slicer.id, *graph.downstream(slicer.id)])
        gate.write_text("go")
        settle(qtbot, engine)
        assert value(engine, busy) == value(engine, last) == 20
        assert not busy.dirty and not last.dirty

    def test_without_a_re_run_the_old_answer_is_not_called_current(
            self, qtbot, tmp_path):
        """An edit nobody asked to run: the lights must say so, and a save
        must not file the old number under the new setting."""
        graph, engine, slicer, busy, last, gate = self._busy(qtbot, tmp_path)
        graph.set_param(slicer.id, "n", 2)
        gate.write_text("go")
        settle(qtbot, engine)
        assert busy.dirty and last.dirty
        assert value(engine, busy) == 10        # still there to look at
        saved = {nid for nid, *_ in
                 cache_persistence.plan_cache_save(graph, engine.cache)}
        assert busy.id not in saved and last.id not in saved

    def test_a_bypassed_step_below_does_not_wash_it_clean(self, qtbot, tmp_path):
        graph, engine, slicer, busy, last, gate = self._busy(qtbot, tmp_path)
        graph.set_bypassed(last.id, True)
        graph.set_param(slicer.id, "n", 2)
        gate.write_text("go")
        settle(qtbot, engine)
        assert last.dirty

    def test_run_pressed_again_over_a_changed_step_runs_it_again(
            self, qtbot, tmp_path):
        """An Action Button clears and runs its targets. Pressed twice, the
        step in flight was overtaken, and has to go round again."""
        graph, engine, slicer, busy, last, gate = self._busy(qtbot, tmp_path)
        graph.set_param(slicer.id, "n", 2)
        engine.run_targets([last.id])
        gate.write_text("go")
        settle(qtbot, engine)
        assert value(engine, last) == 20
        assert not last.dirty


# Reads a file; while the gate file is missing it waits, having read it.
SLOW_READ = """
NODE = {"label": "Slow read", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "path", "type": "file_open", "default": ""},
          {"name": "gate", "type": "string", "default": ""}]
def run(ctx):
    import os, time
    with open(ctx.params["path"]) as fh:
        value = int(fh.read())
    end = time.monotonic() + 10
    while not os.path.exists(ctx.params["gate"]) and time.monotonic() < end:
        time.sleep(0.005)
    return value
"""

PAIR = """
NODE = {"label": "Pair", "category": "Test",
        "inputs": [("a", "any"), ("b", "any", {"optional": True})],
        "outputs": [("value", "any")]}
def run(ctx, a, b=None):
    return (a, b)
"""


class TestTheFlowChangesUnderARun:
    @pytest.fixture
    def two_files(self, qtbot, tmp_path):
        """Two slow reads feeding one step, run once."""
        graph = Graph()
        engine = ExecutionEngine(graph)
        engine.max_workers = 4
        reads, gates, paths = [], [], []
        for name in "ab":
            path, gate = tmp_path / name, tmp_path / f"{name}.gate"
            path.write_text("1")
            gate.write_text("")
            reads.append(add(graph, SLOW_READ, f"test.{name}", name,
                             path=str(path), gate=str(gate)))
            gates.append(gate)
            paths.append(path)
        pair = add(graph, PAIR, "test.pair", "pair")
        for read, port in zip(reads, "ab"):
            graph.connect(read.id, "value", pair.id, port)
        engine.run_all()
        settle(qtbot, engine)
        assert value(engine, pair) == (1, 1)
        return graph, engine, reads, pair, gates, paths

    def test_a_second_run_waits_for_both_changes(self, qtbot, two_files):
        """The other file changed while the first was being read, and Run was
        pressed again. The step below used to take one new and one old."""
        _graph, engine, (first, other), pair, gates, paths = two_files
        gates[0].unlink()
        paths[0].write_text("22")
        engine.run_all()
        qtbot.waitUntil(lambda: first.status is NodeStatus.RUNNING,
                        timeout=15000)
        paths[1].write_text("333")
        engine.run_to(pair.id)
        qtbot.waitUntil(lambda: value(engine, other) == 333, timeout=15000)
        gates[0].write_text("")
        settle(qtbot, engine)
        assert value(engine, pair) == (22, 333)
        assert not pair.dirty

    def test_a_queued_node_that_is_deleted_does_not_hold_the_run(
            self, qtbot, two_files):
        graph, engine, (first, _other), pair, gates, paths = two_files
        gates[0].unlink()
        paths[0].write_text("22")
        engine.run_all()
        qtbot.waitUntil(lambda: first.status is NodeStatus.RUNNING,
                        timeout=15000)
        graph.remove_node(pair.id)
        gates[0].write_text("")
        settle(qtbot, engine)
        assert value(engine, first) == 22

    def test_deleting_the_last_reader_lets_go_of_a_dropped_output(
            self, qtbot, two_files):
        """At once, and not when the rest of the run is over: with Drop
        Output on, it may be the biggest thing in memory."""
        graph, engine, (first, other), pair, gates, paths = two_files
        graph.set_drop_output(first.id, True)
        gates[1].unlink()
        paths[0].write_text("22")
        paths[1].write_text("333")
        engine.run_all()
        qtbot.waitUntil(lambda: value(engine, first) == 22, timeout=15000)
        assert other.status is NodeStatus.RUNNING
        graph.remove_node(pair.id)
        assert not engine.cache.has(first.id) and first.released
        assert engine.active
        gates[1].write_text("")
        settle(qtbot, engine)

    def test_a_wire_taken_away_does_not_strand_the_node(
            self, qtbot, two_files):
        """It was waiting for the slow one, and no longer has to."""
        graph, engine, (first, other), pair, gates, paths = two_files
        gates[1].unlink()
        paths[1].write_text("333")
        engine.run_all()
        qtbot.waitUntil(lambda: other.status is NodeStatus.RUNNING,
                        timeout=15000)
        graph.disconnect(graph.input_connection(pair.id, "b").id)
        gates[1].write_text("")
        settle(qtbot, engine)
        assert value(engine, pair) == (1, None)
        assert not pair.dirty


@pytest.fixture
def file_flow(qtbot, tmp_path):
    """Read a number from a file, times ten; already run once."""
    path = tmp_path / "n.txt"
    path.write_text("3")
    graph = Graph()
    read = add(graph, READ, "test.read", "read", path=str(path))
    total = add(graph, TIMES_TEN, "test.ten", "total")
    wire(graph, read, total)
    engine = ExecutionEngine(graph)
    engine.run_all()
    settle(qtbot, engine)
    assert value(engine, total) == 30
    return graph, engine, read, total, path


class TestAChangedFile:
    @pytest.mark.parametrize("press", [
        lambda e, n: e.run_all(), lambda e, n: e.run_to(n.id),
        lambda e, n: e.run_targets([n.id])])
    def test_every_way_of_running_reads_it_again(self, qtbot, file_flow, press):
        _graph, engine, read, total, path = file_flow
        path.write_text("300")
        heard = Heard(engine)
        press(engine, total)
        settle(qtbot, engine)
        assert value(engine, total) == 3000
        assert heard.checks[0].changed == [read.id]

    def test_nothing_changed_says_so_and_runs_nothing(self, qtbot, file_flow):
        _graph, engine, _read, _total, _path = file_flow
        heard = Heard(engine)
        engine.run_all()
        settle(qtbot, engine)
        assert heard.ran == []
        (why,) = heard.nothing
        assert why.up_to_date and not why.missing
        assert abs(why.last_read - time.time()) < 60

    def test_a_missing_file_keeps_the_last_result_and_is_named(
            self, qtbot, file_flow):
        _graph, engine, read, total, path = file_flow
        path.unlink()
        heard = Heard(engine)
        engine.run_all()
        settle(qtbot, engine)
        assert value(engine, total) == 30 and not total.dirty
        assert heard.nothing[0].missing == [(read.id, str(path))]
        path.write_text("7")            # back, with something else in it
        engine.run_all()
        settle(qtbot, engine)
        assert value(engine, total) == 70

    @pytest.mark.parametrize("held", ["frozen", "manual", "off"])
    def test_a_step_the_run_leaves_alone_is_left_alone(
            self, qtbot, file_flow, held):
        graph, engine, read, total, path = file_flow
        {"frozen": lambda: graph.set_frozen(read.id, True),
         "manual": lambda: graph.set_manual(read.id, True),
         "off": lambda: graph.set_active(read.id, False)}[held]()
        path.write_text("300")
        engine.run_all()
        settle(qtbot, engine)
        assert value(engine, total) == 30
        assert not read.dirty

    def test_a_moved_control_does_not_re_read_files(self, qtbot, file_flow):
        """A slider answers from what the last Run read: it must not wait for
        a network folder, or change numbers it has nothing to do with."""
        _graph, engine, read, total, path = file_flow
        path.write_text("300")
        heard = Heard(engine)
        engine.request_run([total.id])
        settle(qtbot, engine)
        assert heard.ran == [] and heard.checks == []
        assert heard.nothing == []

    def test_a_flow_that_updates_its_own_source_settles(self, qtbot, tmp_path):
        """Read, add one, write back: the write must not make the next Run
        add one more. Somebody else's change to the file still counts."""
        path = tmp_path / "n.txt"
        path.write_text("3")
        graph = Graph()
        read = add(graph, READ, "test.read", path=str(path))
        write = add(graph, WRITE, "test.write", path=str(path))
        wire(graph, read, write)
        engine = ExecutionEngine(graph)
        for _ in range(3):
            engine.run_all()
            settle(qtbot, engine)
        assert path.read_text() == "4"
        path.write_text("50")
        engine.run_all()
        settle(qtbot, engine)
        assert path.read_text() == "51"

    def test_replaced_while_it_was_being_read(self, qtbot, tmp_path):
        """Signed before the read, so the next Run notices."""
        path, gate = tmp_path / "n.txt", tmp_path / "go"
        path.write_text("3")
        graph = Graph()
        slow = add(graph, READ.replace(
            "        return int(fh.read())",
            "        n = int(fh.read())\n"
            "    import os, time\n"
            "    while not os.path.exists(ctx.params['path'] + '.go'):\n"
            "        time.sleep(0.005)\n"
            "    return n"), "test.read", path=str(path))
        engine = ExecutionEngine(graph)
        engine.run_all()
        qtbot.waitUntil(lambda: slow.status is NodeStatus.RUNNING)
        qtbot.wait(100)
        path.write_text("300")
        (tmp_path / "n.txt.go").write_text("")
        settle(qtbot, engine)
        assert value(engine, slow) == 3
        engine.run_all()
        settle(qtbot, engine)
        assert value(engine, slow) == 300


class TestASlowDrive:
    """The look at the files must never hold the window."""

    @pytest.fixture
    def stuck(self, file_flow, monkeypatch):
        _graph, engine, read, total, path = file_flow
        monkeypatch.setattr(scheduler, "CHECK_PATIENCE_S", 0.01)
        release = threading.Event()
        real = sources.compare

        def slow(record, memo=None):
            release.wait(10)
            return real(record, memo)
        monkeypatch.setattr(sources, "compare", slow)
        yield engine, total, path, release
        release.set()

    def test_run_returns_at_once_and_finishes_later(self, qtbot, stuck):
        engine, total, path, release = stuck
        path.write_text("300")
        looking = []
        engine.sources_checking.connect(looking.append)
        started = time.perf_counter()
        engine.run_all()
        assert time.perf_counter() - started < 1
        assert engine.active and looking == [True]
        release.set()
        settle(qtbot, engine)
        assert looking == [True, False]
        assert value(engine, total) == 3000

    def test_stop_calls_it_off(self, qtbot, stuck):
        engine, total, path, release = stuck
        path.write_text("300")
        heard = Heard(engine)
        engine.run_all()
        engine.cancel()
        assert not engine.active
        release.set()
        qtbot.wait(200)
        assert heard.ran == [] and value(engine, total) == 30

    def test_a_control_moved_meanwhile_still_gets_its_run(self, qtbot, stuck):
        engine, total, _path, release = stuck
        engine.run_all()
        engine.graph.mark_dirty(total.id)
        engine.request_run([total.id])
        # it needs no file, so it does not wait for one either
        qtbot.waitUntil(lambda: not total.dirty, timeout=5000)
        assert engine.checking
        release.set()
        settle(qtbot, engine)
        assert not total.dirty


class TestFolders:
    @pytest.fixture
    def folder(self, qtbot, tmp_path):
        inbox = tmp_path / "in"
        inbox.mkdir()
        (inbox / "a.csv").write_text("n\n1\n")
        registry = NodeRegistry()
        registry.load_builtins()
        graph = Graph()
        engine = ExecutionEngine(graph)

        def make(type_id, **params):
            node = graph.add_node(registry.instantiate(type_id))
            node.params.update(params)
            engine.run_all()
            settle(qtbot, engine)
            return node
        return inbox, engine, make

    def test_a_new_file_is_read_and_a_stranger_is_not(self, qtbot, folder):
        inbox, engine, make = folder
        node = make("flograph.io.read_csv_folder", path=str(inbox))
        heard = Heard(engine)
        (inbox / "report.pdf").write_text("not a table")
        engine.run_all()
        settle(qtbot, engine)
        assert heard.ran == []
        (inbox / "b.csv").write_text("n\n2\n")
        engine.run_all()
        settle(qtbot, engine)
        assert list(value(engine, node, "table")["n"]) == [1, 2]

    def test_list_files_goes_by_its_pattern(self, qtbot, folder):
        inbox, engine, make = folder
        node = make("flograph.io.list_files", folder=str(inbox),
                    pattern="*.csv")
        heard = Heard(engine)
        (inbox / "notes.txt").write_text("x")
        engine.run_all()
        settle(qtbot, engine)
        assert heard.ran == []
        (inbox / "a.csv").unlink()      # an empty folder is a real answer
        engine.run_all()
        settle(qtbot, engine)
        assert value(engine, node, "count") == 0

    def test_a_folder_emptied_since_keeps_the_last_table(self, qtbot, folder):
        inbox, engine, make = folder
        node = make("flograph.io.read_csv_folder", path=str(inbox))
        (inbox / "a.csv").unlink()
        heard = Heard(engine)
        engine.run_all()
        settle(qtbot, engine)
        assert len(value(engine, node, "table")) == 1
        assert heard.nothing[0].missing

    def test_a_folder_somebodys_node_writes_to_is_not_a_source(
            self, qtbot, tmp_path):
        out = tmp_path / "out"
        out.mkdir()
        graph = Graph()
        node = add(graph, """
NODE = {"label": "Export", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "folder", "type": "folder_open", "default": ""}]
def run(ctx):
    import os
    n = len(os.listdir(ctx.params["folder"]))
    open(os.path.join(ctx.params["folder"], f"{n}.txt"), "w").close()
    return n
""", "user.export", folder=str(out))
        engine = ExecutionEngine(graph)
        for _ in range(3):
            engine.run_all()
            settle(qtbot, engine)
        assert len(os.listdir(out)) == 1
        assert node.status is NodeStatus.DONE


class TestAFolderPickedToWriteInto:
    """A File control set to pick a folder, whose variable is where the steps
    below it save. What they write there is no news to it."""

    @pytest.fixture
    def flow(self, qtbot, tmp_path):
        out = tmp_path / "out"
        out.mkdir()
        (tmp_path / "in.csv").write_text("n\n1\n2\n")
        registry = NodeRegistry()
        registry.load_builtins()

        def build(writers=1):
            graph = Graph()

            def make(type_id, node_id, **params):
                node = registry.instantiate(type_id)
                node.id = node_id
                node.params.update(params)
                return graph.add_node(node)
            read = make("flograph.io.read_csv", "read",
                        path=str(tmp_path / "in.csv"))
            make("flograph.input.file_pick", "pick", mode="folder",
                 value=str(out))
            graph.set_param("pick", "variable", "outdir")
            for i in range(writers):
                write = make("flograph.io.write_csv", f"write{i}",
                             mode="append", header=False)
                graph.set_param(write.id, "path", f"${{outdir}}/{i}.csv")
                graph.connect(read.id, "table", write.id, "table")
            return graph
        return build, out

    @staticmethod
    def _press(qtbot, engine, times=1):
        for _ in range(times):
            engine.run_all()
            settle(qtbot, engine)

    def test_an_append_is_done_once(self, qtbot, flow):
        build, out = flow
        engine = ExecutionEngine(build())
        self._press(qtbot, engine, 3)
        assert (out / "0.csv").read_text().split() == ["1", "2"]

    def test_with_several_side_by_side(self, qtbot, flow):
        """One is half way through when the next one starts."""
        build, out = flow
        engine = ExecutionEngine(build(6))
        engine.max_workers = 6
        self._press(qtbot, engine, 3)
        assert {f.name: f.read_text().split() for f in out.iterdir()} == {
            f"{i}.csv": ["1", "2"] for i in range(6)}

    def test_nor_again_on_opening_a_project_from_before(self, qtbot, flow,
                                                        tmp_path):
        """Which says nothing about what its steps read."""
        build, out = flow
        graph = build()
        engine = ExecutionEngine(graph)
        self._press(qtbot, engine)
        graph, engine = TestAfterReopening()._reopen(
            graph, engine, tmp_path, build, legacy=True)
        self._press(qtbot, engine, 2)
        assert (out / "0.csv").read_text().split() == ["1", "2"]

    def test_a_new_file_in_one_nothing_writes_to_is_news(self, qtbot, flow):
        build, out = flow
        engine = ExecutionEngine(build(0))
        self._press(qtbot, engine)
        (out / "new.txt").write_text("x")
        heard = Heard(engine)
        self._press(qtbot, engine)
        assert heard.ran == ["pick"]


def test_a_dataset_in_subfolders(qtbot, tmp_path):
    """What Write Parquet makes of "Partition by"."""
    pytest.importorskip("pyarrow")
    import pandas as pd

    def part(year, n):
        folder = tmp_path / "ds" / f"year={year}"
        folder.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"n": [n]}).to_parquet(folder / "part-0.parquet")
    part(2024, 1)
    part(2025, 2)
    registry = NodeRegistry()
    registry.load_builtins()
    graph = Graph()
    read = graph.add_node(registry.instantiate("flograph.io.read_parquet"))
    read.params["path"] = str(tmp_path / "ds")
    engine = ExecutionEngine(graph)
    seen = []
    for change in (lambda: None, lambda: part(2025, 99), lambda: part(2026, 7)):
        change()
        engine.run_all()
        settle(qtbot, engine)
        seen.append(sorted(value(engine, read, "table")["n"]))
    assert seen == [[1, 2], [1, 99], [1, 7, 99]]


def test_a_record_that_cannot_be_read_does_not_hold_the_run(qtbot, tmp_path):
    """From a flograph that searches folders in a way this one can't."""
    (tmp_path / "a.csv").write_text("n\n1\n")
    registry = NodeRegistry()
    registry.load_builtins()
    graph = Graph()
    read = graph.add_node(registry.instantiate("flograph.io.read_csv_folder"))
    read.params["path"] = str(tmp_path)
    engine = ExecutionEngine(graph)
    engine.run_all()
    settle(qtbot, engine)
    (found,) = [r for r in engine.cache.reads[read.id]["reads"]
                if r["kind"] == sources.FOUND]
    found["args"]["max_depth"] = 3
    heard = Heard(engine)
    engine.run_all()
    settle(qtbot, engine)
    assert heard.ran == [read.id]


class TestAfterReopening:
    def _reopen(self, graph, engine, tmp_path, build, legacy=False,
                history=True):
        project = tmp_path / "p.flograph"
        plan = cache_persistence.plan_project_save(graph, engine.cache,
                                                   engine.history)
        if legacy:
            plan.reads = {}
        cache_persistence.write_project(project, plan)
        again = build()
        opened = ExecutionEngine(again)
        for node_id in cache_persistence.register_cache(
                again, opened.cache, project):
            if node_id not in opened.cache.behind:
                again.mark_clean(node_id)
        if history:
            for record in cache_persistence.load_run_history(project):
                opened.history.add(record)
        return again, opened

    @staticmethod
    def _build(path):
        graph = Graph()
        read = add(graph, READ, "test.read", "read", path=str(path))
        wire(graph, read, add(graph, TIMES_TEN, "test.ten", "total"))
        return graph

    @pytest.mark.parametrize("legacy", [False, True])
    def test_a_file_changed_while_it_was_closed(self, qtbot, file_flow,
                                                tmp_path, legacy):
        graph, engine, _read, _total, path = file_flow
        again, opened = self._reopen(graph, engine, tmp_path,
                                     lambda: self._build(path), legacy)
        heard = Heard(opened)
        opened.run_all()
        settle(qtbot, opened)
        assert heard.ran == [], "nothing had changed"
        time.sleep(0.02)
        path.write_text("300")
        opened.run_all()
        settle(qtbot, opened)
        assert value(opened, again.nodes["total"]) == 3000

    def test_a_file_that_is_not_on_this_pc_keeps_what_came_with_it(
            self, qtbot, file_flow, tmp_path):
        graph, engine, _read, _total, path = file_flow
        again, opened = self._reopen(graph, engine, tmp_path,
                                     lambda: self._build(path), legacy=True)
        path.unlink()
        opened.run_all()
        settle(qtbot, opened)
        assert value(opened, again.nodes["total"]) == 30
        path.write_text("300")          # and it turns up later
        opened.run_all()
        settle(qtbot, opened)
        assert value(opened, again.nodes["total"]) == 3000

    def test_the_time_a_result_was_read_survives(self, qtbot, file_flow,
                                                 tmp_path):
        graph, engine, _read, _total, path = file_flow
        engine.cache.get("total").timestamp = 1000.0
        _again, opened = self._reopen(graph, engine, tmp_path,
                                      lambda: self._build(path))
        assert opened.cache.get("total").timestamp == 1000.0

    def test_what_hangs_below_a_query_with_a_password_follows_it(
            self, qtbot, tmp_path):
        """The query is never saved, because of its password; the total under
        it is. The first Run asked the database again and left the total."""
        rows = tmp_path / "rows.txt"
        rows.write_text("3")

        def build():
            graph = Graph()
            graph.env = {"PW": "not-a-real-password"}
            query = add(graph, SECRET_QUERY, "test.query", "query",
                        source=str(rows))
            wire(graph, query, add(graph, TIMES_TEN, "test.ten", "total"))
            return graph
        graph = build()
        engine = ExecutionEngine(graph)
        engine.run_all()
        settle(qtbot, engine)
        again, opened = self._reopen(graph, engine, tmp_path, build)
        assert again.nodes["query"].dirty and not again.nodes["total"].dirty
        rows.write_text("300")
        opened.run_all()
        settle(qtbot, opened)
        assert value(opened, again.nodes["total"]) == 3000

    def test_it_carries_on_through_a_step_that_was_waiting_to_run_anyway(
            self, qtbot, tmp_path):
        """Query, a step whose result could not be read back, the total."""
        rows = tmp_path / "rows.txt"
        rows.write_text("3")

        def build():
            graph = Graph()
            graph.env = {"PW": "not-a-real-password"}
            query = add(graph, SECRET_QUERY, "test.query", "query",
                        source=str(rows))
            middle = add(graph, PASS, "flograph.transform.middle", "middle")
            wire(graph, query, middle)
            wire(graph, middle, add(graph, TIMES_TEN, "test.ten", "total"))
            return graph
        graph = build()
        engine = ExecutionEngine(graph)
        engine.run_all()
        settle(qtbot, engine)
        again, opened = self._reopen(graph, engine, tmp_path, build)
        again.nodes["middle"].dirty = True
        opened.cache.evict("middle")
        rows.write_text("300")
        opened.run_all()
        settle(qtbot, opened)
        assert value(opened, again.nodes["total"]) == 3000

    def test_a_config_with_a_key_does_not_re_run_what_was_paid_for(
            self, qtbot, tmp_path):
        """LLM Config is not saved either when its key is in the .env, but it
        gives the same answer every time: no reason to call the model again."""
        def build():
            graph = Graph()
            graph.env = {"PW": "not-a-real-password"}
            config = add(graph, NUMBER.replace(
                'PARAMS = [', 'PARAMS = [{"name": "key", "type": "password", '
                '"default": "${env:PW}"}, '), "flograph.ai.llm_config", "config")
            wire(graph, config, add(graph, TIMES_TEN, "test.ten", "call"))
            return graph
        graph = build()
        engine = ExecutionEngine(graph)
        engine.run_all()
        settle(qtbot, engine)
        again, opened = self._reopen(graph, engine, tmp_path, build)
        heard = Heard(opened)
        opened.run_all()
        settle(qtbot, opened)
        assert heard.ran == ["config"]

    def test_a_step_that_dropped_its_output_still_knows_its_file(
            self, qtbot, tmp_path):
        from flograph.core.drop_output import settled_on_open
        path = tmp_path / "n.txt"
        path.write_text("3")

        def build():
            graph = self._build(path)
            graph.nodes["read"].drop_output = True
            return graph
        graph = build()
        engine = ExecutionEngine(graph)
        engine.run_all()
        settle(qtbot, engine)
        assert graph.nodes["read"].released
        again, opened = self._reopen(graph, engine, tmp_path, build)
        for node_id in settled_on_open(again, ["total"]):
            again.mark_clean(node_id)
            again.set_released(node_id, True)
        heard = Heard(opened)
        opened.run_all()
        settle(qtbot, opened)
        assert heard.ran == []
        path.write_text("300")
        opened.run_all()
        settle(qtbot, opened)
        assert value(opened, again.nodes["total"]) == 3000


class TestARefreshThatFails:
    """The last good numbers stay, marked out of date, until there are
    newer ones."""

    def _broken(self, qtbot, file_flow):
        graph, engine, read, total, path = file_flow
        path.write_text("not a number")
        engine.run_all()
        settle(qtbot, engine)
        assert read.status is NodeStatus.ERROR
        return graph, engine, read, total, path

    def test_the_last_result_is_kept_and_not_called_current(
            self, qtbot, file_flow):
        _graph, engine, _read, total, path = self._broken(qtbot, file_flow)
        assert total.dirty and value(engine, total) == 30
        path.write_text("7")
        engine.run_all()
        settle(qtbot, engine)
        assert value(engine, total) == 70 and not total.dirty

    def test_it_can_still_be_saved_as_it_was(self, qtbot, file_flow):
        graph, engine, read, total, _path = self._broken(qtbot, file_flow)
        saved = {nid for nid, *_ in
                 cache_persistence.plan_cache_save(graph, engine.cache)}
        assert saved == {read.id, total.id}
        reads, _before = cache_persistence.plan_reads(graph, engine.cache)
        assert read.id in reads

    def test_an_old_total_beside_new_data_is_saved_as_an_old_one(
            self, qtbot, file_flow, tmp_path):
        """The read worked and the step below it did not."""
        graph, engine, read, total, path = file_flow
        path.write_text("300")
        engine.run_to(read.id)
        settle(qtbot, engine)
        assert value(engine, read) == 300
        assert total.dirty and value(engine, total) == 30
        project = tmp_path / "saved.flograph"
        cache_persistence.write_project(
            project, cache_persistence.plan_project_save(graph, engine.cache))
        cache = OutputCache()
        assert set(cache_persistence.register_cache(
            graph, cache, project)) == {read.id, total.id}
        assert cache.behind == {total.id}
        # and a flograph from before this would run it again
        older = json.loads(zipfile.ZipFile(project).read("cache/manifest.json"))
        assert older["nodes"][total.id]["fingerprint"] != (
            cache_persistence.node_fingerprint(graph, total.id, {}))

    def test_an_edit_still_throws_away_what_it_made_wrong(
            self, qtbot, file_flow):
        graph, engine, read, total, path = file_flow
        graph.set_param(read.id, "path", str(path) + ".other")
        assert not engine.cache.has(total.id)

    def test_what_waits_to_be_asked_goes_on_serving_its_last_result(
            self, qtbot, tmp_path):
        """A paid-for step below a file that changes on every Run."""
        path = tmp_path / "n.txt"
        path.write_text("3")
        graph = Graph()
        read = add(graph, READ, "test.read", path=str(path))
        asked = add(graph, TIMES_TEN, "test.ten")
        below = add(graph, PASS, "test.pass")
        wire(graph, read, asked)
        wire(graph, asked, below)
        engine = ExecutionEngine(graph)
        engine.run_all()
        settle(qtbot, engine)
        graph.set_manual(asked.id, True)
        path.write_text("300")
        engine.run_all()
        settle(qtbot, engine)
        assert value(engine, read) == 300
        assert value(engine, asked) == 30 and asked.dirty
        assert value(engine, below) == 30
        engine.run_to(asked.id)
        settle(qtbot, engine)
        engine.run_all()
        settle(qtbot, engine)
        assert value(engine, below) == 3000

    @pytest.mark.parametrize("reopened, secret", [
        (False, False), (True, False), (True, True)])
    def test_what_it_held_back_follows_it_when_somebody_asks(
            self, qtbot, tmp_path, reopened, secret):
        """The same with a built-in that only works on what it is given, and
        with the project saved, closed and opened in between. One that uses a
        password isn't saved, and is no less out of date for that."""
        path = tmp_path / "n.txt"
        path.write_text("3")
        script = TIMES_TEN.replace("def run", (
            'PARAMS = [{"name": "password", "type": "password", "default": '
            '"${env:PW}"}]\ndef run')) if secret else TIMES_TEN

        def build():
            graph = Graph()
            graph.env = {"PW": "made-up-password"}
            read = add(graph, READ, "test.read", "read", path=str(path))
            asked = add(graph, script, "flograph.transform.sort", "asked")
            wire(graph, read, asked)
            wire(graph, asked, add(graph, PASS, "test.pass", "below"))
            return graph
        graph = build()
        engine = ExecutionEngine(graph)
        engine.run_all()
        settle(qtbot, engine)
        graph.set_manual("asked", True)
        path.write_text("300")
        engine.run_all()
        settle(qtbot, engine)
        if reopened:
            graph, engine = TestAfterReopening()._reopen(
                graph, engine, tmp_path, build)
            graph.set_manual("asked", True)
        below, asked = graph.nodes["below"], graph.nodes["asked"]
        assert value(engine, below) == 30 and not below.dirty
        assert asked.dirty
        engine.run_to("asked")
        settle(qtbot, engine)
        engine.run_all()
        settle(qtbot, engine)
        assert value(engine, below) == 3000

    def test_an_edit_after_it_throws_the_kept_result_away(
            self, qtbot, file_flow):
        """It answered the settings as they were. Kept, it would be saved as
        the answer to the new ones."""
        graph, engine, read, total, path = self._broken(qtbot, file_flow)
        graph.set_param(read.id, "path", str(path) + ".other")
        assert not engine.cache.has(read.id)
        assert not engine.cache.has(total.id)

    def test_asking_again_keeps_what_is_below(self, qtbot, file_flow):
        """Reset Selected Caches and an Action Button: how a database is asked
        again, and it may not answer."""
        _graph, engine, read, total, _path = file_flow
        engine.refresh([read.id])
        assert read.dirty and total.dirty
        assert value(engine, total) == 30


class TestNothingToRun:
    def test_it_says_what_sat_the_run_out(self, qtbot, file_flow):
        graph, engine, read, total, _path = file_flow
        graph.set_active(total.id, False)
        graph.mark_dirty(total.id)
        heard = Heard(engine)
        engine.run_all()
        assert not heard.nothing[0].up_to_date
        assert heard.nothing[0].switched_off == 1
        assert heard.nothing[0].below == 0
        graph.set_active(total.id, True)
        graph.set_manual(total.id, True)
        engine.run_all()
        assert heard.nothing[1].waiting_to_be_asked == 1

    def test_only_what_is_switched_off_is_called_that(self, qtbot, file_flow):
        graph, engine, read, _total, _path = file_flow
        graph.set_active(read.id, False)
        graph.mark_dirty(read.id)
        heard = Heard(engine)
        engine.run_all()
        why = heard.nothing[0]
        assert (why.switched_off, why.below) == (1, 1)

    def test_a_frozen_step_on_an_older_result_is_counted(
            self, qtbot, file_flow):
        graph, engine, _read, total, path = file_flow
        graph.set_frozen(total.id, True)
        path.write_text("300")
        engine.run_all()
        settle(qtbot, engine)
        heard = Heard(engine)
        engine.run_all()
        assert heard.nothing[0].up_to_date
        assert heard.nothing[0].frozen_behind == 1
        engine.run_to(total.id)
        assert heard.nothing[1].aimed == [total.id]


class TestConfirmations:
    """sources.when_finished: Watch Folder's "counted as seen"."""

    USES_UP = """
NODE = {"label": "Uses up", "category": "Test", "always_run": True,
        "inputs": [], "outputs": [("value", "any")]}
PARAMS = [{"name": "log", "type": "string", "default": ""}]
def run(ctx):
    from flograph.sources import when_finished
    path = ctx.params["log"]
    def confirm():
        with open(path, "a") as fh:
            fh.write("x")
    when_finished(confirm)
    return 1
"""
    PICKY = """
NODE = {"label": "Picky", "category": "Test", "inputs": [("value", "any")],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "ok", "type": "bool", "default": True}]
def run(ctx, value):
    if not ctx.params["ok"]:
        raise ValueError("no")
    return value
"""

    @pytest.fixture
    def flow(self, tmp_path):
        log = tmp_path / "log"
        log.write_text("")
        graph = Graph()
        top = add(graph, self.USES_UP, "test.uses", log=str(log))
        picky = add(graph, self.PICKY, "test.picky", ok=False)
        wire(graph, top, picky)
        return graph, ExecutionEngine(graph), top, picky, log

    def test_only_once_everything_below_has_finished(self, qtbot, flow):
        graph, engine, top, picky, log = flow
        engine.run_all()
        settle(qtbot, engine)
        assert log.read_text() == ""            # the step below failed
        graph.set_param(picky.id, "ok", True)
        engine.run_to(top.id)
        settle(qtbot, engine)
        assert log.read_text() == ""            # it has not run yet
        engine.run_all()
        settle(qtbot, engine)
        assert log.read_text() == "x"

    def test_the_run_that_finishes_the_job_need_not_be_the_same(
            self, qtbot, flow):
        """The step below was put right and ran by itself, as it does under a
        slider. Watch Folder handed the same file over again on the next Run."""
        graph, engine, top, picky, log = flow
        engine.run_all()
        settle(qtbot, engine)
        assert log.read_text() == ""
        graph.set_param(picky.id, "ok", True)
        engine.request_run([picky.id])
        settle(qtbot, engine)
        assert log.read_text() == "x"
        assert not top.dirty

    def test_what_goes_wrong_is_said_before_the_run_is_over(
            self, qtbot, flow, tmp_path):
        graph, engine, top, picky, _log = flow
        graph.set_param(picky.id, "ok", True)
        graph.set_param(top.id, "log", str(tmp_path / "gone" / "log"))
        said = []
        engine.node_log.connect(lambda nid, line, _s: said.append(nid))
        engine.run_finished.connect(lambda _ok: said.append("over"))
        engine.run_all()
        settle(qtbot, engine)
        assert said == [top.id, "over"]

    def test_a_step_that_is_switched_off_does_not_hold_it_up(self, qtbot, flow):
        graph, engine, _top, picky, log = flow
        graph.set_active(picky.id, False)
        engine.run_all()
        settle(qtbot, engine)
        assert log.read_text() == "x"


def test_two_excel_steps_can_be_the_first_to_load_excel(tmp_path):
    """Each in a new process, as a scheduled run is: it used to fail there
    every time and in the window only once (flograph issue #146)."""
    script = tmp_path / "race.py"
    script.write_text(textwrap.dedent("""
        import sys
        from pathlib import Path
        from flograph.core import Graph, NodeRegistry, serialization
        from flograph.engine import headless
        out = Path(sys.argv[1])
        (out / "in.csv").write_text("a,b\\n1,2\\n")
        registry = NodeRegistry(); registry.load_builtins()
        graph = Graph()
        def add(type_id, **params):
            node = graph.add_node(registry.instantiate(type_id))
            node.params.update(params)
            return node
        read = add("flograph.io.read_csv", path=str(out / "in.csv"))
        one = add("flograph.io.write_excel", path=str(out / "1.xlsx"))
        two = add("flograph.io.write_excel_sheets", path=str(out / "2.xlsx"))
        graph.connect(read.id, "table", one.id, "table")
        graph.connect(read.id, "table", two.id, "sheet1")
        serialization.save(graph, out / "p.flowf")
        raise SystemExit(headless.main([str(out / "p.flowf")]))
    """), encoding="utf-8")
    runs = []
    for i in range(3):
        out = tmp_path / str(i)
        out.mkdir()
        runs.append(subprocess.Popen(
            [sys.executable, str(script), str(out)], stderr=subprocess.PIPE,
            stdout=subprocess.PIPE, text=True))
    for run in runs:
        _stdout, stderr = run.communicate(timeout=120)
        assert run.returncode == 0, stderr


def test_the_record_goes_into_the_project_file(qtbot, file_flow, tmp_path):
    graph, engine, read, _total, path = file_flow
    project = tmp_path / "p.flograph"
    cache_persistence.write_project(
        project, cache_persistence.plan_project_save(graph, engine.cache))
    record = cache_persistence.saved_reads(project)[read.id]
    assert record["reads"][0]["path"] == str(path)
    json.dumps(record)
    merged, complete = cache_persistence.reads_behind(
        graph, {read.id: record}, "total")
    assert complete and merged["reads"] == record["reads"]
    assert cache_persistence.reads_behind(graph, {}, "total")[1] is False
