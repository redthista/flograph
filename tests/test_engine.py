"""Engine tests. pytest-qt provides the Qt event loop glue (qtbot); workers
run on the real thread pool, results arrive via queued signals."""
import gc
import threading
import weakref

import pytest
from PySide6.QtCore import QThreadPool, QTimer

from flograph.core import Graph, NodeStatus, parse_spec, NodeInstance
from flograph.engine import ExecutionEngine, build_plan, scheduler, worker
from flograph.engine.context import CancellationToken, leaving

TAGGED = """
NODE = {{
    "label": "{label}",
    "category": "Test",
    "inputs": [("value", "any", {{"optional": True}})],
    "outputs": [("value", "any")],
}}
def run(ctx, value):
    ctx.log("ran")
    return (value or 0) + 1
"""


def tagged_node(label: str) -> NodeInstance:
    return NodeInstance.create(parse_spec(TAGGED.format(label=label), f"test.{label}"))


def make_engine(graph: Graph):
    engine = ExecutionEngine(graph)
    ran: list[str] = []
    engine.node_log.connect(
        lambda nid, line, stream: ran.append(nid) if line == "ran" else None)
    return engine, ran


def wait_run(qtbot, engine, trigger, timeout=5000):
    with qtbot.waitSignal(engine.run_finished, timeout=timeout) as blocker:
        trigger()
    return blocker.args[0]  # ok


@pytest.fixture
def diamond():
    """a -> (b, c) -> d, where d takes only one input port, so: a->b->d and
    a->c (c is a leaf)."""
    graph = Graph()
    a, b, c, d = (tagged_node(x) for x in "abcd")
    for n in (a, b, c, d):
        graph.add_node(n)
    graph.connect(a.id, "value", b.id, "value")
    graph.connect(a.id, "value", c.id, "value")
    graph.connect(b.id, "value", d.id, "value")
    return graph, (a, b, c, d)


def test_build_plan_only_dirty_ancestors(diamond):
    graph, (a, b, c, d) = diamond
    assert build_plan(graph, [d.id]) == [a.id, b.id, d.id]  # c not needed
    graph.mark_clean(a.id)
    graph.mark_clean(b.id)
    assert build_plan(graph, [d.id]) == [d.id]
    assert build_plan(graph, list(graph.nodes)) == [c.id, d.id]


def test_run_all_topological_and_caches(qtbot, diamond):
    graph, (a, b, c, d) = diamond
    engine, ran = make_engine(graph)
    ok = wait_run(qtbot, engine, engine.run_all)
    assert ok
    assert ran.index(a.id) < ran.index(b.id) < ran.index(d.id)
    assert ran.index(a.id) < ran.index(c.id)
    assert len(ran) == 4
    for node in (a, b, c, d):
        assert node.status == NodeStatus.DONE and not node.dirty
    # value flowed: a=1, b=2, d=3
    assert engine.cache.outputs_for(d.id)["value"] == 3


def test_partial_rerun_after_dirty(qtbot, diamond):
    graph, (a, b, c, d) = diamond
    engine, ran = make_engine(graph)
    wait_run(qtbot, engine, engine.run_all)
    ran.clear()
    graph.mark_dirty(b.id)  # like a param change on b
    ok = wait_run(qtbot, engine, engine.run_all)
    assert ok
    assert set(ran) == {b.id, d.id}  # a and c come from cache
    assert engine.cache.outputs_for(d.id)["value"] == 3


def test_error_maps_to_script_line(qtbot):
    graph = Graph()
    node = graph.add_node(NodeInstance.create(parse_spec("""
NODE = {"label": "Boom", "category": "Test",
        "inputs": [], "outputs": [("value", "any")]}
def run(ctx):
    x = 1
    raise ValueError("boom")
""", "test.boom")))
    down = graph.add_node(tagged_node("down"))
    graph.connect(node.id, "value", down.id, "value")

    engine, ran = make_engine(graph)
    failures = []
    engine.node_failed.connect(lambda nid, err: failures.append(err))
    ok = wait_run(qtbot, engine, engine.run_all)
    assert not ok
    assert node.status == NodeStatus.ERROR
    assert "boom" in node.status_message
    assert down.status == NodeStatus.IDLE and down.dirty  # pruned, not run
    assert ran == []
    (error,) = failures
    assert error.script_line == 6
    assert 'raise ValueError("boom")' in error.formatted_tb


def test_output_type_validation(qtbot):
    graph = Graph()
    node = graph.add_node(NodeInstance.create(parse_spec("""
NODE = {"label": "BadType", "category": "Test",
        "inputs": [], "outputs": [("n", "number")]}
def run(ctx):
    return "not a number"
""", "test.badtype")))
    engine, _ = make_engine(graph)
    failures = []
    engine.node_failed.connect(lambda nid, err: failures.append(err))
    ok = wait_run(qtbot, engine, engine.run_all)
    assert not ok
    assert "output 'n'" in failures[0].message


def test_multi_output_dict_contract(qtbot):
    graph = Graph()
    good = graph.add_node(NodeInstance.create(parse_spec("""
NODE = {"label": "Two", "category": "Test",
        "inputs": [], "outputs": [("x", "number"), ("y", "number")]}
def run(ctx):
    return {"x": 1, "y": 2}
""", "test.two")))
    bad = graph.add_node(NodeInstance.create(parse_spec("""
NODE = {"label": "TwoBad", "category": "Test",
        "inputs": [], "outputs": [("x", "number"), ("y", "number")]}
def run(ctx):
    return {"x": 1, "z": 2}
""", "test.twobad")))
    engine, _ = make_engine(graph)
    failures = []
    engine.node_failed.connect(lambda nid, err: failures.append((nid, err)))
    ok = wait_run(qtbot, engine, engine.run_all)
    assert not ok
    assert engine.cache.outputs_for(good.id) == {"x": 1, "y": 2}
    assert failures[0][0] == bad.id
    assert "missing ['y']" in failures[0][1].message


def test_unconfigured_required_input(qtbot):
    graph = Graph()
    node = graph.add_node(NodeInstance.create(parse_spec("""
NODE = {"label": "Needs", "category": "Test",
        "inputs": [("table", "dataframe")], "outputs": [("value", "any")]}
def run(ctx, table):
    return 1
""", "test.needs")))
    engine, ran = make_engine(graph)
    ok = wait_run(qtbot, engine, engine.run_all)
    assert not ok
    assert node.status == NodeStatus.ERROR
    assert "not configured" in node.status_message
    assert ran == []


def test_concatenate_runs_with_only_top_connected(qtbot, registry):
    """Wiring just one table is how a stack is built and checked before
    the other sources exist, so the engine must not hold the node back
    for an empty "bottom"."""
    import pandas as pd
    graph = Graph()
    source = graph.add_node(NodeInstance.create(parse_spec("""
NODE = {"label": "Table", "category": "Test",
        "inputs": [], "outputs": [("table", "dataframe")]}
def run(ctx):
    import pandas as pd
    return pd.DataFrame({"a": [1, 2, 3]})
""", "test.table")))
    concat = graph.add_node(NodeInstance.create(
        registry.get("flograph.transform.concatenate")))
    graph.connect(source.id, "table", concat.id, "top")
    engine, _ = make_engine(graph)
    ok = wait_run(qtbot, engine, engine.run_all)
    assert ok, concat.status_message
    out = engine.cache.outputs_for(concat.id)["combined"]
    pd.testing.assert_frame_equal(out, pd.DataFrame({"a": [1, 2, 3]}))


def test_stdout_capture_per_node(qtbot):
    graph = Graph()
    node = graph.add_node(NodeInstance.create(parse_spec("""
NODE = {"label": "Printer", "category": "Test",
        "inputs": [], "outputs": [("value", "any")]}
def run(ctx):
    print("hello")
    print("world")
    import sys
    print("warn", file=sys.stderr)
    return 1
""", "test.printer")))
    engine = ExecutionEngine(graph)
    lines = []
    engine.node_log.connect(lambda nid, line, stream: lines.append((nid, line, stream)))
    ok = wait_run(qtbot, engine, engine.run_all)
    assert ok
    assert (node.id, "hello", "stdout") in lines
    assert (node.id, "world", "stdout") in lines
    assert (node.id, "warn", "stderr") in lines


def test_cancellation(qtbot):
    graph = Graph()
    slow = graph.add_node(NodeInstance.create(parse_spec("""
NODE = {"label": "Slow", "category": "Test",
        "inputs": [], "outputs": [("value", "any")]}
def run(ctx):
    import time
    for _ in range(2000):
        time.sleep(0.005)
        ctx.check_cancelled()
    return 1
""", "test.slow")))
    queued = graph.add_node(tagged_node("after"))
    graph.connect(slow.id, "value", queued.id, "value")

    engine, ran = make_engine(graph)
    QTimer.singleShot(100, engine.cancel)
    ok = wait_run(qtbot, engine, engine.run_all)
    # the run ends at Stop (AE5); the node stops at its next check
    qtbot.waitUntil(lambda: not engine.abandoned_nodes, timeout=5000)
    assert slow.status == NodeStatus.ERROR
    assert slow.status_message == "cancelled"
    assert slow.dirty
    assert queued.status == NodeStatus.IDLE  # never started
    assert ran == []


def test_dirty_evicts_cache(qtbot, diamond):
    graph, (a, b, c, d) = diamond
    engine, _ = make_engine(graph)
    wait_run(qtbot, engine, engine.run_all)
    assert engine.cache.has(b.id)
    graph.mark_dirty(b.id)
    assert not engine.cache.has(b.id)
    assert not engine.cache.has(d.id)  # downstream evicted too
    assert engine.cache.has(a.id)


def test_run_to_ignores_unrelated(qtbot, diamond):
    graph, (a, b, c, d) = diamond
    engine, ran = make_engine(graph)
    ok = wait_run(qtbot, engine, lambda: engine.run_to(b.id))
    assert ok
    assert set(ran) == {a.id, b.id}
    assert c.status == NodeStatus.IDLE and c.dirty


# ------------------------------------------------- coalesced reactive re-runs


def test_request_run_coalesces_a_burst_into_one_run(qtbot, diamond):
    """Typing across a row asks for a run per cell; only one should happen,
    and it should be the one that covers everything asked for."""
    graph, (a, b, c, d) = diamond
    engine, ran = make_engine(graph)
    runs: list[int] = []
    engine.run_started.connect(lambda: runs.append(1))

    def burst():
        engine.request_run([b.id])
        engine.request_run([b.id])
        engine.request_run([c.id])

    ok = wait_run(qtbot, engine, burst)
    assert ok
    assert len(runs) == 1
    assert set(ran) == {a.id, b.id, c.id}   # both targets, a shared once


def test_request_run_made_during_a_run_still_happens(qtbot):
    """The old behaviour dropped these on the floor: run_targets is a no-op
    while a run is in flight, so an edit made during one left the graph
    dirty with nothing scheduled to clean it."""
    graph = Graph()
    slow = graph.add_node(NodeInstance.create(parse_spec("""
NODE = {"label": "Slow", "category": "Test",
        "inputs": [], "outputs": [("value", "any")]}
def run(ctx):
    import time
    time.sleep(0.3)
    ctx.log("ran")
    return 1
""", "test.slow")))
    other = graph.add_node(tagged_node("other"))
    engine, ran = make_engine(graph)

    def start_and_edit():
        engine.run_to(slow.id)
        assert engine.active
        engine.request_run([other.id])   # arrives while that run is in flight
        assert engine.pending_request

    ok = wait_run(qtbot, engine, start_and_edit)
    assert ok
    assert engine.pending_request        # survived the run it arrived under
    assert other.dirty and ran == [slow.id]

    with qtbot.waitSignal(engine.run_finished, timeout=5000):
        pass                             # the queued request gets its own run
    assert not other.dirty
    assert ran == [slow.id, other.id]
    assert not engine.pending_request


def test_cancel_drops_a_queued_request(qtbot):
    graph = Graph()
    slow = graph.add_node(NodeInstance.create(parse_spec("""
NODE = {"label": "Slow", "category": "Test",
        "inputs": [], "outputs": [("value", "any")]}
def run(ctx):
    import time
    for _ in range(2000):
        time.sleep(0.005)
        ctx.check_cancelled()
    return 1
""", "test.slow")))
    other = graph.add_node(tagged_node("other"))

    engine, ran = make_engine(graph)
    QTimer.singleShot(100, lambda: engine.request_run([other.id]))
    QTimer.singleShot(200, engine.cancel)
    wait_run(qtbot, engine, lambda: engine.run_to(slow.id))
    assert not engine.pending_request
    qtbot.wait(500)
    assert ran == []            # the queued request went with the cancel
    assert other.dirty


class TestAFinishedStepsMessenger:
    """Qt deletes a finished job on the pool thread, and its messenger used to
    go with it. When the engine was deleted at that moment, two threads took
    one object apart and the process ended (flograph issue #168)."""

    @pytest.fixture
    def let_go_on(self, monkeypatch):
        """The thread each messenger was let go on."""
        threads = []

        class Watched(scheduler.WorkerSignals):
            def __init__(self):
                super().__init__()
                weakref.finalize(
                    self, lambda: threads.append(threading.get_ident()))

        monkeypatch.setattr(scheduler, "WorkerSignals", Watched)
        return threads

    def test_it_is_let_go_on_the_windows_own_thread(
            self, qtbot, let_go_on):
        graph = Graph()
        node = tagged_node("a")
        graph.add_node(node)
        engine, _ran = make_engine(graph)
        for _ in range(30):
            graph.mark_dirty(node.id)
            assert wait_run(qtbot, engine, engine.run_all)
            engine.pool.waitForDone()
        assert len(let_go_on) >= 25
        assert set(let_go_on) == {threading.get_ident()}

    def test_none_are_kept_once_their_steps_are_over(self, qtbot, let_go_on):
        graph = Graph()
        node = tagged_node("a")
        graph.add_node(node)
        engine, _ran = make_engine(graph)
        for _ in range(10):
            graph.mark_dirty(node.id)
            assert wait_run(qtbot, engine, engine.run_all)
            engine.pool.waitForDone()
        # the last one stays until the next step starts
        assert len(worker._held.messengers) <= 1

    def test_a_job_slow_to_go_does_not_take_it_along(self, qtbot, let_go_on):
        """Something in the job can take its time to be deleted, and the next
        step may start meanwhile."""
        going, go_on = threading.Event(), threading.Event()

        class Lingers:
            def __del__(self):
                going.set()
                go_on.wait(5)

        pool = QThreadPool()
        start(pool, {"held": Lingers()})
        assert going.wait(5)
        start(pool)                     # lets go of what is over
        go_on.set()
        assert pool.waitForDone(5000)
        start(pool)
        assert pool.waitForDone(5000)
        assert len(let_go_on) >= 2
        assert set(let_go_on) == {threading.get_ident()}

    def test_an_engine_on_another_thread_leaves_them_alone(self, qtbot):
        """A step that runs a flow itself makes an engine on its own thread."""
        def run_one():
            pool = QThreadPool()
            messenger = start(pool)
            assert pool.waitForDone(5000)
            return messenger

        mine = run_one()
        thread = threading.Thread(target=run_one)
        thread.start()
        thread.join()
        assert mine() is not None        # not deleted over there
        run_one()
        assert mine() is None            # the next job here lets it go

    def test_a_job_left_behind_holds_no_table(self, qtbot):
        """PySide never lets go of a few quick jobs in every hundred, and each
        kept its inputs for as long as the engine lived."""
        class Table:
            pass

        table = Table()
        job, _signals = make_job(value=table)
        gone = weakref.ref(table)
        del table
        job.run()
        assert job.signals is None
        assert gone() is None

    def test_a_warm_gives_it_up_too(self, qtbot):
        job = scheduler.CacheWarmRunnable({}, scheduler.CacheWarmSignals())
        job.run()
        assert job.signals is None

    def test_the_log_is_closed_once_the_step_is_over(self, qtbot):
        """It says so, rather than lose the line: Watch Folder goes by that."""
        kept = []
        job, signals = make_job(source=TAGGED.format(label="a").replace(
            "    ctx.log(\"ran\")", "    value.append(ctx)\n    return 1"),
            value=kept)
        heard = []
        signals.logged.connect(lambda *said: heard.append(said))
        job.run()
        with pytest.raises(RuntimeError, match="its log is closed"):
            kept[0].log("late")
        with pytest.raises(RuntimeError, match="its log is closed"):
            kept[0].progress(0.5)
        assert heard == []

    def test_half_a_line_while_leaving_clears_up_all_the_same(self, qtbot):
        """The step is over when that half line is sent, and is refused."""
        job, _signals = make_job(source=TAGGED.format(label="a").replace(
            "    ctx.log(\"ran\")",
            "    from flograph.engine import context\n"
            "    print('half', end='')\n    context.leaving.set()"))
        try:
            job.run()
        finally:
            leaving.clear()
        assert job.signals is None
        assert worker._routers is None      # print() goes where it did before

    def test_jobs_that_wait_survive_the_engine(self, qtbot):
        """PySide hangs them on the pool's Python object. When that went with
        an engine, they ran with nothing in them."""
        class Engine:
            pass

        ran, gate = [], threading.Event()
        engine = Engine()
        engine.itself = engine              # left to the collector, as real ones
        engine.pool = pool = QThreadPool.globalInstance()
        workers = pool.maxThreadCount()
        source = TAGGED.format(label="a").replace(
            "    ctx.log(\"ran\")",
            "    value[1].wait(10); value[0].append(1); return 1")
        pool.setMaxThreadCount(1)
        try:
            for _ in range(4):
                job, signals = make_job(source=source, value=(ran, gate))
                worker.start_job(pool, job, signals)
            del engine, pool, job, signals
            gc.collect()
        finally:
            gate.set()
            QThreadPool.globalInstance().waitForDone(20000)
            QThreadPool.globalInstance().setMaxThreadCount(workers)
        assert ran == [1] * 4


def make_job(params=None, source=None, value=1):
    node = tagged_node("a")
    signals = scheduler.WorkerSignals()
    return worker.NodeRunnable(
        node.id, source or node.source, params or {}, {"value": value},
        list(node.spec.outputs), CancellationToken(), signals), signals


def start(pool, params=None):
    """Start a job, and give a weak reference to its messenger."""
    job, signals = make_job(params)
    worker.start_job(pool, job, signals)
    return weakref.ref(signals)
