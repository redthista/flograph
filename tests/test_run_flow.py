"""The Run Flow node uses the headless runner and returns a named output."""
import json
import os
import pickle
import subprocess
import sys

import pytest

from flograph.core import Graph, NodeRegistry, compile_run, serialization
from flograph.engine import ExecutionEngine
from flograph.engine.cache import OutputCache
from flograph.engine.cache_persistence import save_cache
from flograph.sources import Reading
from tests.conftest import FakeContext


@pytest.fixture(scope="module")
def registry():
    value = NodeRegistry()
    value.load_builtins()
    return value


def _child_project(tmp_path, registry, value=42):
    graph = Graph()
    producer = graph.add_node(
        registry.instantiate("flograph.scripting.python_script"))
    graph.set_code(producer.id, '''
NODE = {"label": "Make value", "category": "Scripting", "version": "1.0",
        "inputs": [], "outputs": [("result", "number")]}
def run(ctx):
    return {"result": %d}
''' % value)
    output = graph.add_node(
        registry.instantiate("flograph.scripting.flow_output"))
    graph.set_param(output.id, "name", "answer")
    graph.connect(producer.id, "result", output.id, "value")
    project = tmp_path / "child.flograph"
    serialization.save(graph, project)
    return project, graph, producer, output


def _save_cached_output(project, graph, producer, output, value):
    cache = OutputCache()
    cache.set(producer.id, {"result": value}, 0.0)
    cache.set(output.id, {"value": value}, 0.0,
              alias_of=producer.id, alias_port="result")
    graph.mark_clean(producer.id)
    graph.mark_clean(output.id)
    save_cache(graph, cache, project)


def _run_node(registry, ctx):
    spec = registry.get("flograph.scripting.run_flow")
    return compile_run(spec.source, "test-run-flow")(ctx)


def test_headless_runner_captures_a_named_flow_output(tmp_path, registry):
    project, _, _, _ = _child_project(tmp_path, registry)
    captured = tmp_path / "answer.pkl"
    result = subprocess.run(
        [sys.executable, "-m", "flograph", "run", str(project),
         "--capture-output", "answer", "--capture-file", str(captured)],
        capture_output=True, text=True, timeout=30)

    assert result.returncode == 0, result.stderr
    with captured.open("rb") as stream:
        assert pickle.load(stream) == 42


def test_run_flow_returns_the_named_child_output(tmp_path, registry):
    project, _, _, _ = _child_project(tmp_path, registry)
    params = registry.get("flograph.scripting.run_flow").default_params()
    params.update(project=str(project), output="answer")
    ctx = FakeContext(params=params)

    result = _run_node(registry, ctx)

    assert result == {"value": 42}
    assert any("2/2 nodes completed" in line for line in ctx.logs)


def test_run_flow_reports_a_missing_child_output(tmp_path, registry):
    project, _, _, _ = _child_project(tmp_path, registry)
    params = registry.get("flograph.scripting.run_flow").default_params()
    params.update(project=str(project), output="missing")

    with pytest.raises(RuntimeError, match="status 1"):
        _run_node(registry, FakeContext(params=params))


def test_run_flow_uses_current_saved_output_unless_always_run_is_set(
        tmp_path, registry):
    project, graph, producer, output = _child_project(tmp_path, registry)
    _save_cached_output(project, graph, producer, output, 41)
    params = registry.get("flograph.scripting.run_flow").default_params()
    params.update(project=str(project), output="answer")

    cached_context = FakeContext(params=params)
    assert _run_node(registry, cached_context) == {"value": 41}
    assert any("using saved output" in line for line in cached_context.logs)

    params["always_run"] = True
    fresh_context = FakeContext(params=params)
    assert _run_node(registry, fresh_context) == {"value": 42}
    assert any("2/2 nodes completed" in line for line in fresh_context.logs)


def test_run_flow_recomputes_when_the_saved_output_is_stale(tmp_path, registry):
    project, graph, producer, output = _child_project(tmp_path, registry)
    _save_cached_output(project, graph, producer, output, 41)
    graph.set_code(producer.id, '''
NODE = {"label": "Make value", "category": "Scripting", "version": "1.0",
        "inputs": [], "outputs": [("result", "number")]}
def run(ctx):
    return {"result": 43}
''')
    serialization.save(graph, project)
    params = registry.get("flograph.scripting.run_flow").default_params()
    params.update(project=str(project), output="answer")
    ctx = FakeContext(params=params)

    assert _run_node(registry, ctx) == {"value": 43}
    assert any("2/2 nodes completed" in line for line in ctx.logs)


def test_run_flow_stops_a_child_that_exceeds_its_timeout(tmp_path, registry):
    graph = Graph()
    producer = graph.add_node(
        registry.instantiate("flograph.scripting.python_script"))
    graph.set_code(producer.id, '''
import time
NODE = {"label": "Slow", "category": "Scripting", "version": "1.0",
        "inputs": [], "outputs": [("result", "number")]}
def run(ctx):
    time.sleep(10)
    return {"result": 42}
''')
    output = graph.add_node(
        registry.instantiate("flograph.scripting.flow_output"))
    graph.set_param(output.id, "name", "answer")
    graph.connect(producer.id, "result", output.id, "value")
    project = tmp_path / "slow-child.flograph"
    serialization.save(graph, project)
    params = registry.get("flograph.scripting.run_flow").default_params()
    params.update(project=str(project), output="answer", timeout=1)

    with pytest.raises(TimeoutError, match="exceeded its 1s timeout"):
        _run_node(registry, FakeContext(params=params))


def test_run_flow_reads_only_the_tail_of_a_verbose_child_log(tmp_path, registry):
    graph = Graph()
    producer = graph.add_node(
        registry.instantiate("flograph.scripting.python_script"))
    graph.set_code(producer.id, '''
NODE = {"label": "Make value", "category": "Scripting", "version": "1.0",
        "inputs": [], "outputs": [("result", "number")]}
def run(ctx):
    for _ in range(8000):
        ctx.log("x" * 100)
    return {"result": 42}
''')
    output = graph.add_node(
        registry.instantiate("flograph.scripting.flow_output"))
    graph.set_param(output.id, "name", "answer")
    graph.connect(producer.id, "result", output.id, "value")
    project = tmp_path / "verbose-child.flograph"
    serialization.save(graph, project)
    params = registry.get("flograph.scripting.run_flow").default_params()
    params.update(project=str(project), output="answer")
    ctx = FakeContext(params=params)

    assert _run_node(registry, ctx) == {"value": 42}
    assert len(ctx.logs) < 800


def test_flow_output_requires_a_name(registry):
    spec = registry.get("flograph.scripting.flow_output")
    run = compile_run(spec.source, "test-flow-output")

    with pytest.raises(ValueError, match="set a name"):
        run(FakeContext(params={"name": ""}), value=42)

    assert run(FakeContext(params={"name": "answer"}), value=42) == {
        "value": 42}


# -- when the child runs again (flograph issue #144) ------------------------

def _child_that_answers(monkeypatch, said):
    """Stand in for the child process: it captures 7 and leaves `said` (text,
    or None for nothing) as its account of what it read."""
    class Child:
        returncode = 0

        def __init__(self, command, **_options):
            captured = command[command.index("--capture-file") + 1]
            with open(captured, "wb") as stream:
                pickle.dump(7, stream)
            if said is not None:
                with open(captured + ".reads", "w", encoding="utf-8") as out:
                    out.write(said)

        def poll(self):
            return self.returncode
    monkeypatch.setattr(subprocess, "Popen", Child)


READ = {"kind": "file", "path": os.path.abspath("prices.csv"), "sig": [3, 4]}


@pytest.mark.parametrize("said, noted", [
    (json.dumps({"when": 1.0, "reads": [READ]}), [READ]),
    (None, []),
    ("{half a fi", []),
    (json.dumps({"when": 1.0, "reads": "none"}), []),
    (json.dumps([1, 2]), []),
], ids=["said", "nothing", "cut short", "not reads", "not a record"])
def test_what_the_child_read_counts_as_read_here(
        tmp_path, registry, monkeypatch, said, noted):
    project, _, _, _ = _child_project(tmp_path, registry)
    params = registry.get("flograph.scripting.run_flow").default_params()
    params.update(project=str(project), output="answer")
    _child_that_answers(monkeypatch, said)

    with Reading([]) as reading:
        assert _run_node(registry, FakeContext(params=params)) == {"value": 7}

    record = reading.record()
    assert (record["reads"] if record else []) == noted


class Parent:
    """A parent flow whose one step runs a child that adds up a CSV."""

    def __init__(self, qtbot, tmp_path, registry):
        self.qtbot = qtbot
        self.csv = tmp_path / "numbers.csv"
        self.csv.write_text("n\n1\n2\n")
        self.child = Graph()
        read = self.child.add_node(
            registry.instantiate("flograph.io.read_csv"))
        self.child.set_param(read.id, "path", str(self.csv))
        self.total = self.child.add_node(
            registry.instantiate("flograph.scripting.python_script"))
        self.add_up(1)
        output = self.child.add_node(
            registry.instantiate("flograph.scripting.flow_output"))
        self.child.set_param(output.id, "name", "answer")
        self.child.connect(read.id, read.spec.outputs[0].name,
                           self.total.id, "df")
        self.child.connect(self.total.id, "result", output.id, "value")
        self.project = tmp_path / "child.flograph"
        serialization.save(self.child, self.project)

        self.graph = Graph()
        self.node = self.graph.add_node(
            registry.instantiate("flograph.scripting.run_flow"))
        self.graph.set_param(self.node.id, "project", str(self.project))
        self.graph.set_param(self.node.id, "output", "answer")
        self.engine = ExecutionEngine(self.graph)
        self.started = []
        self.over = []
        self.engine.node_started.connect(
            lambda node_id, *_: self.started.append(node_id))
        self.engine.run_finished.connect(self.over.append)
        self.engine.nothing_to_run.connect(lambda _info: self.over.append(None))

    def add_up(self, times):
        self.child.set_code(self.total.id, '''
NODE = {"label": "Add up", "category": "Scripting", "version": "1.0",
        "inputs": [("df", "dataframe")], "outputs": [("result", "number")]}
def run(ctx, df):
    return {"result": int(df["n"].sum()) * %d}
''' % times)

    def run(self):
        """`(the value now, how many times the child was started)`."""
        self.started.clear()
        self.over.clear()
        self.engine.run_all()
        self.qtbot.waitUntil(lambda: bool(self.over), timeout=60000)
        assert self.over != [False]
        entry = self.engine.cache.get(self.node.id)
        return entry.outputs["value"], len(self.started)


@pytest.fixture
def parent(qtbot, tmp_path, registry, monkeypatch):
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    return Parent(qtbot, tmp_path, registry)


def test_a_file_that_changes_behind_the_child_gives_the_new_number(parent):
    assert parent.run() == (3, 1)
    assert parent.run() == (3, 0)
    parent.csv.write_text("n\n10\n20\n30\n")
    assert parent.run() == (60, 1)
    assert parent.run() == (60, 0)


def test_a_child_flow_that_changes_gives_the_new_number(parent):
    assert parent.run() == (3, 1)
    parent.add_up(100)
    serialization.save(parent.child, parent.project)
    assert parent.run() == (300, 1)
    assert parent.run() == (300, 0)


# -- which way round its dates are ------------------------------------------

def reads_dates(parent, order="", date="03/04/2026"):
    """The child gives the month of a date: 4 day first, 3 month first."""
    parent.csv.write_text(f"when\n{date}\n")
    parent.child.set_code(parent.total.id, '''
NODE = {"label": "Month", "category": "Scripting", "version": "1.0",
        "inputs": [("df", "dataframe")], "outputs": [("result", "number")]}
def run(ctx, df):
    from flograph.core.dates import to_dates
    return {"result": int(to_dates(df["when"], "when", ctx).dt.month[0])}
''')
    parent.child.set_date_order(order)
    serialization.save(parent.child, parent.project)
    parent.said = []
    parent.engine.node_log.connect(
        lambda _n, line, _s: parent.said.append(line))
    parent.graph.set_date_order("day")


@pytest.mark.parametrize("order, date, then", [
    ("", "03/04/2026", (3, 1)),     # it names none: as in this flow
    ("day", "03/04/2026", (4, 0)),  # it names its own, whatever this one has
    ("", "2026-04-03", (4, 0)),     # nothing hangs on it
])
def test_a_child_that_names_no_order_goes_by_its_parents(parent, order, date,
                                                         then):
    reads_dates(parent, order, date)
    assert parent.run() == (4, 1) and parent.run() == (4, 0)
    said = [line for line in parent.said if "which way round" in line]
    assert len(said) == (not order)
    assert all("day first, as in the flow that runs it" in s for s in said)
    parent.graph.set_date_order("month")
    assert parent.graph.nodes[parent.node.id].dirty == bool(then[1])
    assert parent.run() == then
    assert parent.run() == (then[0], 0)


def test_so_does_one_that_hands_back_a_saved_result(parent):
    reads_dates(parent)
    engine, over = ExecutionEngine(parent.child), []
    engine.run_finished.connect(over.append)
    engine.run_all()
    parent.qtbot.waitUntil(lambda: bool(over), timeout=60000)
    save_cache(parent.child, engine.cache, parent.project)
    assert parent.run() == (4, 1)
    assert any("using saved output" in line for line in parent.said)
    parent.graph.set_date_order("month")
    assert parent.run() == (3, 1)


def test_and_a_child_of_a_child(parent, registry, tmp_path):
    reads_dates(parent)
    middle = Graph()
    inner = middle.add_node(registry.instantiate("flograph.scripting.run_flow"))
    middle.set_param(inner.id, "project", str(parent.project))
    middle.set_param(inner.id, "output", "answer")
    output = middle.add_node(
        registry.instantiate("flograph.scripting.flow_output"))
    middle.set_param(output.id, "name", "answer")
    middle.connect(inner.id, "value", output.id, "value")
    serialization.save(middle, tmp_path / "middle.flograph")
    parent.graph.set_param(parent.node.id, "project",
                           str(tmp_path / "middle.flograph"))
    parent.graph.set_date_order("month")
    assert parent.run() == (3, 1)
    parent.graph.set_date_order("day")
    assert parent.run() == (4, 1)


def test_always_run_child_means_every_run(parent):
    parent.graph.set_param(parent.node.id, "always_run", True)
    assert parent.run() == (3, 1)
    assert parent.run() == (3, 1)


def test_a_saved_child_answer_still_brings_its_files_along(parent, tmp_path):
    """The child hands back its saved result without running, and what that
    result was made from counts all the same."""
    engine = ExecutionEngine(parent.child)
    over = []
    engine.run_finished.connect(over.append)
    engine.run_all()
    parent.qtbot.waitUntil(lambda: bool(over), timeout=60000)
    save_cache(parent.child, engine.cache, parent.project)

    lines = []
    parent.engine.node_log.connect(lambda _n, line, _s: lines.append(line))
    assert parent.run() == (3, 1)
    assert any("using saved output" in line for line in lines)
    assert parent.run() == (3, 0)
    parent.csv.write_text("n\n10\n20\n30\n")
    assert parent.run() == (60, 1)
