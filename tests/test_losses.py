"""What a step says it left out (`ctx.lost`): the line itself, that it stays
with the result, and where it goes from there.

The flow is four orders of which two dates can't be read. By hand February is
100 + 200 + 300 = 600, and the card shows 100.
"""
import decimal
import json
import subprocess
import sys
import threading

import pandas as pd
import pytest

from flograph.core import Graph, NodeInstance, NodeRegistry, NodeStatus
from flograph.core import losses, parse_spec, serialization
from flograph.core.losses import KEPT, LONGEST, Lost, blanked, unread
from flograph.engine import ExecutionEngine, cache_persistence
from flograph.engine.context import CancellationToken, RunContext
from flograph.engine.errors import build_node_error
from tests.conftest import FakeContext

SAID = ("2 of 4 values in 'when' can't be read as dates and were left blank, "
        "such as '11/02/2025', '12 Feb 2025'. Write them as 2025-02-11.")

ORDERS = '''
NODE = {"label": "Orders", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("table", "dataframe")]}
PARAMS = [{"name": "good", "type": "bool", "default": False}]
def run(ctx):
    import pandas as pd
    when = ["2025-02-10", "11/02/2025", "12 Feb 2025", "2025-03-01"]
    if ctx.params["good"]:
        when = ["2025-02-10", "2025-02-11", "2025-02-12", "2025-03-01"]
    return pd.DataFrame({"when": when, "amount": [100, 200, 300, 400]})
'''

MONTH = '''
NODE = {"label": "Month", "category": "Test", "version": "1.0",
        "inputs": [("table", "dataframe")], "outputs": [("table", "dataframe")]}
PARAMS = [{"name": "fail", "type": "bool", "default": False}]
def run(ctx, table):
    import pandas as pd
    from flograph.core.losses import unread
    read = pd.to_datetime(table["when"], format="%Y-%m-%d", errors="coerce")
    unread(ctx, "when", table["when"], read, "dates",
           "Write them as 2025-02-11.")
    if ctx.params["fail"]:
        raise ValueError("no")
    return table.assign(month=read.dt.month)
'''

FEBRUARY = '''
NODE = {"label": "February", "category": "Test", "version": "1.0",
        "inputs": [("table", "dataframe")], "outputs": [("value", "number")]}
PARAMS = [{"name": "times", "type": "int", "default": 1}]
def run(ctx, table):
    return int(table["amount"][table["month"] == 2].sum()) * ctx.params["times"]
'''


@pytest.fixture(scope="module")
def registry():
    registry = NodeRegistry()
    registry.load_builtins()
    for name, source in (("orders", ORDERS), ("month", MONTH),
                         ("february", FEBRUARY)):
        registry.register(parse_spec(source, f"flograph.test.{name}",
                                     builtin=True))
    return registry


class Flow:
    """Orders, Month, February, each known by its first letter."""

    def __init__(self, qtbot, registry, graph=None):
        self.qtbot, self.registry = qtbot, registry
        self.graph = graph or Graph()
        self.engine = ExecutionEngine(self.graph)
        self.said = []
        self.engine.node_log.connect(
            lambda n, line, stream: stream == "lost" and self.said.append(line))
        if graph is None:
            for name in ("orders", "month", "february"):
                node = NodeInstance.create(registry.get(f"flograph.test.{name}"))
                node.id = name[0]
                self.graph.add_node(node)
            self.graph.connect("o", "table", "m", "table")
            self.graph.connect("m", "table", "f", "table")

    def run(self, *targets):
        self.engine.run_targets(list(targets or self.graph.nodes))
        self.qtbot.waitUntil(lambda: not self.engine.active, timeout=20000)

    def value(self, node_id="f"):
        return self.engine.cache.outputs_for(node_id)["value"]

    def lost(self):
        return {n: node.lost for n, node in self.graph.nodes.items()
                if node.lost}

    def save(self, path):
        cache_persistence.write_project(
            path, cache_persistence.plan_project_save(self.graph,
                                                      self.engine.cache))
        return path

    def opened(self, path, registry=None):
        other = Flow(self.qtbot, registry or self.registry,
                     serialization.load(path, registry or self.registry))
        cache_persistence.register_cache(
            other.graph, other.engine.cache, path, before_update=True)
        return other


@pytest.fixture
def flow(qtbot, registry):
    return Flow(qtbot, registry)


# ------------------------------------------------------------ the line itself

def test_the_same_line_is_kept_once_and_there_is_an_end_to_them():
    lost = Lost()
    assert lost.add(" two\n lines ") == "two lines"
    assert [lost.add("two lines") for _ in range(39)] == [""] * 39
    assert lost.add("") == "" and lost.lines() == ("two lines (40 times)",)
    assert len(lost.add("x" * 1000)) == LONGEST
    for i in range(KEPT + 5):
        lost.add(f"line {i}")
    assert len(lost.lines()) == KEPT + 1
    assert lost.lines()[-1] == "and 7 more"


ARROW = pd.ArrowDtype(__import__("pyarrow").string())


@pytest.mark.parametrize("before, after, said", [
    (["2025-02-10", "11/02/2025", "12 Feb 2025", "2025-03-01"],
     ["2025-02-10", None, None, "2025-03-01"], SAID),
    # blank before is no loss, however it was blank
    (["a", None, "", "  ", float("nan")], [1, None, None, None, None], None),
    (["a", "tbc", ""], [1, None, None], "1 of 3 values in 'when' can't be read "
     "as dates and was left blank, such as 'tbc'."),
    ([], [], None),
    ([None, None], [None, None], None),
    (pd.Categorical(["S", "XL", "S"]), ["S", None, "S"],
     "1 of 3 values in 'when' can't be read as dates and was left blank, such "
     "as 'XL'."),
    ([decimal.Decimal("1.50"), 2], [None, 2], "such as '1.50'."),
    (pd.array([1, None, 3], "Int64"), [None, None, 3], "such as '1'."),
    (pd.array(["x", " ", None], ARROW), [None] * 3, "1 of 3"),
    (pd.to_datetime(["2025-01-05"]), [None], "such as '2025-01-05 00:00:00'."),
    (["x" * 60, "a\nb", "a b", "c", "d"], [None] * 5,
     f"such as '{'x' * 39}…', 'a b', 'c'."),
])
def test_what_is_said_of_cells_that_came_out_blank(before, after, said):
    ctx = FakeContext()
    # rows that share a number, as after Concatenate
    before = pd.Series(before, index=[0] * len(before))
    after = pd.Series(after, index=before.index, dtype=object)
    unread(ctx, "when", before, after, "dates",
           "Write them as 2025-02-11." if said == SAID else "")
    if said is None:
        assert ctx.losses == []
    else:
        assert said in ctx.losses[0] and len(ctx.losses) == 1
    unread(None, 2025, before, after, "dates")      # nobody to tell


def test_a_million_plain_numbers_are_not_looked_at_twice():
    before = pd.Series(range(1_000_000))
    assert blanked(before, before).empty


@pytest.mark.parametrize("line, left", [
    (SAID, "2 of 4 values in 'when' can't be read as dates and were left "
           "blank. Write them as 2025-02-11."),
    ("1 was left blank, such as 'O'Neil', 'b'. Fix it.",
     "1 was left blank. Fix it."),
    ("Left out: 'price' (such as '1,000'). Fix it.",
     "Left out: 'price'. Fix it."),
    # nor the numbers that one can be read as
    ("2 were left blank, such as '19,917', 'x'. '19,917' can be read two "
     "ways: with Thousands mark \",\" it is 19917, with Decimal mark \",\" "
     "it is 19.917.",
     "2 were left blank. They can be read two ways, with Thousands mark "
     "\",\" or with Decimal mark \",\"."),
    # cut short in a cell
    ("1 was left blank, such as 'Mr Tom Re…", "1 was left blank"),
    ("2 were left blank, such as 'a b', 'Mr Tom Re… (3 times)",
     "2 were left blank"),
])
def test_without_the_cells_it_shows(line, left):
    assert losses.no_examples(line) == left


def test_a_long_heading_costs_the_cells_and_not_the_advice():
    """And no cell is cut, after which nothing could tell it from the rest."""
    lost, before = Lost(), pd.Series(["Mr Tom Reilly", "1"])
    heading = "How did you like it? " * 7
    ctx = RunContext("n", {}, CancellationToken(), lambda *said: None,
                     lost=lost)
    unread(ctx, heading, before, pd.Series([None, 1]), "numbers",
           "Type a number there, or leave the cell empty: that is read as "
           "no answer.")
    [line] = lost.lines()
    assert "Reilly" not in line and "'Mr" not in line
    assert line.endswith("left blank. Type a number there, or leave the cell "
                         "empty: that is read as no answer.")


# -------------------------------------------------------- with the result

def test_the_note_stays_with_the_result(flow):
    flow.run()
    assert flow.value() == 100
    assert flow.lost() == {"m": (SAID,)} and flow.said == [SAID]
    assert all(node.status is NodeStatus.DONE and not node.dirty
               for node in flow.graph.nodes.values())
    assert losses.above(flow.graph) == {"m": ["m"], "f": ["m"]}

    # an ordinary edit below leaves it, one above takes it with the result
    flow.graph.set_param("f", "times", 2)
    assert flow.lost()
    told = []
    flow.graph.events.lost_changed.connect(lambda *said: told.append(said))
    flow.graph.set_param("o", "good", True)
    assert flow.lost() == {} and told == [("m", ())]
    flow.run()
    assert flow.value() == 1200 and flow.lost() == {}
    assert told == [("m", ())], "nothing new to say"


def test_only_what_is_made_from_it_is_told(flow):
    """By a wire that hands over data, a Goto's too, and not by one that
    only says what runs first."""
    for name, kind in (("goto", "goto"), ("from", "goto_from")):
        node = NodeInstance.create(flow.registry.get(f"flograph.util.{kind}"))
        node.id = name
        flow.graph.add_node(node)
    flow.graph.set_param("from", "source", "goto")
    later = NodeInstance.create(flow.registry.get("flograph.test.orders"))
    later.id = "later"
    flow.graph.add_node(later)
    flow.graph.connect("m", "flow", "later", "flow")
    flow.graph.connect("m", "table", "goto", "value")
    flow.run()
    assert losses.above(flow.graph) == {
        n: ["m"] for n in ("m", "f", "goto", "from")}


def test_a_frozen_result_keeps_its_note_and_hands_on_no_other(flow):
    flow.run()
    flow.graph.set_frozen("m", True)
    flow.graph.set_param("o", "good", True)
    flow.run()
    assert flow.value() == 100 and flow.lost() == {"m": (SAID,)}
    flow.graph.set_frozen("f", True)
    assert losses.above(flow.graph) == {"m": ["m"]}


def test_a_bypassed_step_has_nothing_to_say(flow):
    flow.graph.set_bypassed("m", True)
    flow.run("m")
    assert flow.lost() == {} and flow.said == []


def test_drop_output_lets_go_of_the_value_and_not_of_the_note(flow):
    flow.graph.set_drop_output("m", True)
    flow.run("f")
    assert flow.graph.nodes["m"].released
    assert flow.lost() == {"m": (SAID,)}


def test_a_failed_run_leaves_no_note_of_its_own(flow):
    flow.graph.set_param("m", "fail", True)
    flow.run()
    assert flow.graph.nodes["m"].status is NodeStatus.ERROR
    assert flow.said == [SAID] and flow.lost() == {}


def test_a_result_that_could_not_be_replaced_keeps_its_note(flow):
    flow.run()
    flow.engine.refresh(["m"])
    assert flow.graph.nodes["m"].dirty and flow.lost()


def test_a_step_that_was_deleted_comes_back_without_its_note(flow):
    from flograph.ui.commands import RemoveSelectionCommand
    flow.run()
    flow.engine.refresh(["m"])          # out of date, with its result on show
    command = RemoveSelectionCommand(flow.graph, ["m"])
    command.redo()
    command.undo()
    assert "m" in flow.graph.nodes and flow.lost() == {}


def test_a_step_may_say_it_from_threads_of_its_own():
    lost, heard = Lost(), []
    ctx = RunContext("n", {}, CancellationToken(),
                     lambda *said: heard.append(said), lost=lost)
    threads = [threading.Thread(target=ctx.lost, args=("no answer",))
               for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert lost.lines() == ("no answer (8 times)",)
    assert heard == [("n", "no answer", "lost")]
    RunContext("n", {}, CancellationToken(), lambda *said: None).lost("alone")


# ------------------------------------------------------------- in the file

def test_an_opened_flow_says_it_as_well(flow, tmp_path):
    flow.run()
    path = flow.save(tmp_path / "f.flograph")
    assert cache_persistence.saved_lost(path) == {"m": (SAID,)}
    again = flow.opened(path)
    assert again.lost() == {"m": (SAID,)}
    # and once more from there, with nothing run
    assert cache_persistence.saved_lost(again.save(path)) == {"m": (SAID,)}


def test_the_folder_beside_a_file_has_it_too(flow, tmp_path):
    flow.run()
    path = tmp_path / "f.flograph"
    cache_persistence.save_cache(flow.graph, flow.engine.cache, path)
    assert cache_persistence.saved_lost(path) == {"m": (SAID,)}


def test_no_note_without_a_result(flow, tmp_path):
    flow.run()
    path = flow.save(tmp_path / "f.flograph")
    other = flow.registry.instantiate("flograph.test.month")
    graph = serialization.load(path, flow.registry)
    graph.set_param("m", "fail", True)      # its result is not current now
    cache = ExecutionEngine(graph).cache
    cache_persistence.register_cache(graph, cache, path)
    assert not cache.has("m") and graph.nodes["m"].lost == ()
    assert other.lost == ()


def test_a_step_that_keeps_its_data_out_of_the_file_shows_no_cells(
        flow, tmp_path):
    flow.graph.set_drop_output("m", True)
    flow.run("f")
    path = flow.save(tmp_path / "f.flograph")
    line, = cache_persistence.saved_lost(path)["m"]
    assert line == losses.no_examples(SAID)
    assert flow.opened(path).lost() == {"m": (line,)}


def test_nor_does_one_that_reads_from_it(flow, tmp_path):
    """The cells are those of the step above."""
    flow.graph.set_drop_output("o", True)
    flow.run("f")
    line, = cache_persistence.saved_lost(
        flow.save(tmp_path / "f.flograph"))["m"]
    assert line == losses.no_examples(SAID)


def test_a_step_with_own_code_may_show_them_anywhere(flow, tmp_path):
    flow.graph.set_code("m", MONTH)
    flow.graph.set_drop_output("m", True)
    flow.run("f")
    flow.graph.set_lost("m", ["Mr Tom Reilly has no date.", "Nor has Jane."])
    path = flow.save(tmp_path / "f.flograph")
    assert cache_persistence.saved_lost(path)["m"] == (losses.UNSAID,)


KEY = "Zq7Lw2Xv9Bn4Tk8Rm1Yc5Hd3Jf6Gp0As" + "QwErTyUiOpLkJhGfDsAzXcVb"


OTHER = "Ab\\cd" + KEY[::-1]


@pytest.mark.parametrize("cell", [
    KEY, KEY[:39] + "…", KEY[:5] + "…", KEY[:12], KEY[:8] + "...",
    repr(OTHER)[1:-1], repr(OTHER)[1:20] + "…"])
def test_no_part_of_a_known_key_goes_into_the_file(flow, tmp_path, cell):
    """However little of it the line has kept, and however it is written."""
    flow.run()
    flow.graph.env = {"API_KEY": KEY, "OTHER_TOKEN": OTHER}
    flow.graph.set_lost("m", [f"1 of 2 values is no date, such as '{cell}'."])
    line, = cache_persistence.saved_lost(
        flow.save(tmp_path / "f.flograph"))["m"]
    assert line.startswith("1 of 2 values is no date, such as '<hidden ")
    assert line.removesuffix("'.").rstrip(".…").endswith(">")


def test_a_word_that_begins_like_a_password_is_left(flow, tmp_path):
    flow.run()
    flow.graph.env = {"DB_PASSWORD": "London2024!"}
    flow.graph.set_lost("m", ["such as 'London', 'Lo…', 'London Bridge'."])
    assert cache_persistence.saved_lost(flow.save(tmp_path / "f.flograph")) \
        == {"m": ("such as 'London', 'Lo…', 'London Bridge'.",)}


def test_a_key_in_a_note_does_not_go_into_the_file(flow, tmp_path):
    flow.run()
    key = "sk-ant-api03-" + "Ab1" * 30
    flow.graph.set_lost("m", [f"1 of 2 values can't be read, such as '{key}'."])
    path = flow.save(tmp_path / "f.flograph")
    line, = cache_persistence.saved_lost(path)["m"]
    assert key not in line and line.startswith("1 of 2 values can't be read")


def test_a_step_with_a_secret_in_its_settings_is_not_in_the_file(
        flow, tmp_path, monkeypatch):
    flow.run()
    monkeypatch.setattr(cache_persistence, "uses_env",
                        lambda node: node.id == "m")
    assert cache_persistence.saved_lost(
        flow.save(tmp_path / "f.flograph")) == {}


@pytest.mark.parametrize("said", [None, 7, {"m": "x"}, {"m": [1]}, ["m"]])
def test_a_damaged_note_is_none(said):
    assert cache_persistence._said_lost({"lost": said}) == {}


# ------------------------------------------------------- the check of an update

def editions(registry, *speaks):
    """Two libraries, before and after an update of Month. It `speaks` of
    what it leaves out, or doesn't."""
    for version, says in zip(("1.0", "1.1"), speaks):
        library = NodeRegistry()
        for spec in registry.all():
            library.register(spec)
        library.register(parse_spec(
            MONTH.replace('"1.0"', f'"{version}"').replace(
                "unread(ctx,", f"unread({'ctx' if says else None},"),
            "flograph.test.month", builtin=True))
        yield library


@pytest.fixture
def they_may_run(monkeypatch):
    from flograph.engine import check_steps
    monkeypatch.setattr(check_steps, "RUNS", check_steps.RUNS | {
        f"flograph.test.{name}" for name in ("orders", "month", "february")})


@pytest.mark.parametrize("dropped", [False, True])
def test_a_note_found_by_the_check_is_kept(qtbot, registry, tmp_path, dropped,
                                           they_may_run, monkeypatch):
    """Declared "no difference", it would stay green for another year."""
    from flograph.engine.check import Finding, check
    before, after = editions(registry, False, True)
    silent = Flow(qtbot, before)
    if dropped:
        silent.graph.set_drop_output("m", True)
    silent.run("o", "f")
    assert silent.value() == 100 and silent.lost() == {}
    with monkeypatch.context() as patch:
        for module in (cache_persistence, serialization):
            patch.setattr(module, "FLOGRAPH_VERSION", "0.1.31")
        path = silent.save(tmp_path / "f.flograph")
    report = check(path, after, quick=True)
    assert report.complete and report.exit_code() == 0
    line = losses.no_examples(SAID) if dropped else SAID
    if not dropped:
        assert report.findings["m"].lost == [SAID]
        assert report.findings["f"].lost == []
    # as the window has it from the other process
    found = {n: Finding(**json.loads(json.dumps(vars(f))))
             for n, f in report.same().items()}
    now = silent.opened(path, after)
    assert now.lost() == {}
    now.graph.mark_clean("o")           # as the window does on opening it
    assert now.engine.adopt(found) == (["f"] if dropped else ["m", "f"])
    assert now.lost() == {"m": (line,)}
    assert not any(node.dirty for node in now.graph.nodes.values())


def test_a_note_that_an_update_has_made_untrue_goes(qtbot, registry, tmp_path,
                                                    they_may_run):
    from flograph.engine.check import check
    before, after = editions(registry, True, False)
    flow = Flow(qtbot, before)
    flow.run()
    path = flow.save(tmp_path / "f.flograph")
    report = check(path, after)
    now = flow.opened(path, after)
    assert now.lost() == {"m": (SAID,)}
    now.graph.mark_clean("o")
    assert now.engine.adopt(report.same()) == ["m", "f"]
    assert now.lost() == {}


# -------------------------------------------------------------- flograph run

def headless(*argv):
    done = subprocess.run(
        [sys.executable, "-m", "flograph", "run", *map(str, argv)],
        capture_output=True, text=True, encoding="utf-8", timeout=120)
    return done.returncode, done.stderr


@pytest.fixture
def child(qtbot, registry, tmp_path):
    """The same flow of ordinary steps with code in them, and a Flow Output."""
    flow = Flow(qtbot, registry, Graph())
    above = None
    for name, source in (("Orders", ORDERS), ("Month", MONTH),
                         ("February", FEBRUARY)):
        node = NodeInstance.create(
            registry.get("flograph.scripting.python_script"))
        node.id = name[0].lower()
        flow.graph.add_node(node)
        flow.graph.set_code(node.id, source)
        flow.graph.set_label(node.id, name)
        if above:
            flow.graph.connect(above, "table", node.id, "table")
        above = node.id
    answer = NodeInstance.create(registry.get("flograph.scripting.flow_output"))
    answer.id = "answer"
    flow.graph.add_node(answer)
    flow.graph.set_param("answer", "name", "answer")
    flow.graph.connect("f", "value", "answer", "value")
    flow.graph.set_date_order("day")
    flow.path = tmp_path / "child.flograph"
    return flow


def test_a_run_from_the_command_line_says_it_and_is_no_failure(child,
                                                               tmp_path):
    child.save(child.path)
    out = tmp_path / "answer.pickle"
    code, err = headless(child.path, "--capture-output", "answer",
                         "--capture-file", out)
    assert code == 0
    assert f"[Month] left something out: {SAID}" in err.splitlines()
    assert err.strip().splitlines()[-1] == (
        "4/4 nodes completed, 1 step left something out")
    assert json.loads((tmp_path / "answer.pickle.lost").read_text(
        encoding="utf-8")) == [f"Month: {SAID}"]


@pytest.mark.parametrize("dropped", [None, "o", "m"])
def test_a_parent_flow_is_given_no_more_than_the_file(child, tmp_path,
                                                      dropped):
    """Its own file is where that would end up."""
    (tmp_path / "child.env").write_text(f"SERVICE_TOKEN={KEY}\n")
    child.graph.set_env_path(str(tmp_path / "child.env"))
    child.graph.set_code("o", ORDERS.replace("12 Feb 2025", KEY))
    if dropped:
        child.graph.set_drop_output(dropped, True)
    child.save(child.path)
    out = tmp_path / "answer.pickle"
    code, err = headless(child.path, "--capture-output", "answer",
                         "--capture-file", out)
    assert code == 0, err
    [line] = json.loads((tmp_path / "answer.pickle.lost").read_text(
        encoding="utf-8"))
    assert KEY[:6] not in line
    if dropped:
        assert line == f"Month: {losses.UNSAID}"
    else:
        assert line.startswith("Month: 2 of 4 values in 'when' can't")
        assert "11/02/2025" in line


def test_a_saved_value_says_it_too(child, tmp_path):
    child.run()
    child.save(child.path)
    out = tmp_path / "answer.pickle"
    code, err = headless(child.path, "--capture-output", "answer",
                         "--capture-file", out)
    assert code == 0 and "using saved output 'answer'" in err
    assert f"[Month] left something out: {SAID}" in err
    assert json.loads((tmp_path / "answer.pickle.lost").read_text(
        encoding="utf-8")) == [f"Month: {SAID}"]

    child.graph.set_frozen("m", True)       # served, and the rest runs
    child.save(child.path)
    code, err = headless(child.path)
    assert code == 0 and f"[Month] left something out: {SAID}" in err
    assert err.strip().splitlines()[-1].endswith("1 step left something out")


# -------------------------------------------------- what an error can carry

class NotNumbers(ValueError):
    plain = True


@pytest.mark.parametrize("inputs, port, given", [
    ({"table": pd.DataFrame(), "k": 3}, None, "table"),
    ({"left": pd.DataFrame(), "right": pd.DataFrame()}, "right", "right"),
    ({"left": pd.DataFrame(), "right": pd.DataFrame()}, None, None),
    ({}, None, None),
])
def test_an_error_carries_what_would_put_it_right(inputs, port, given):
    exc = NotNumbers("revenue is text, not numbers")
    exc.fix = {"port": port, "type_id": "flograph.transform.convert_types",
               "params": {"columns": "revenue"},
               "label": "Put Convert Types in front"}
    error = build_node_error("n", "", exc, inputs)
    assert error.message == "revenue is text, not numbers"
    assert error.exc_type == "NotNumbers"
    assert error.fix == (None if given is None else {**exc.fix, "port": given})
    assert exc.fix["port"] == port, "the step's own is left as it was"


@pytest.mark.parametrize("change", [
    {"params": None}, {"params": "revenue"}, {"params": {"columns": ["a"]}},
    {"label": None}, {"label": " "}, {"label": 7},
    {"type_id": None}, {"type_id": ["x"]}, {"port": ["table"]}])
def test_a_fix_that_is_not_whole_is_dropped(change):
    """Anybody may put one on an error. What is wrong with theirs is not to
    hide why the step stopped."""
    exc = ValueError("mine")
    exc.fix = {"port": "table", "type_id": "x", "params": {"columns": "a"},
               "label": "Put it right", **change}
    exc.fix = {k: v for k, v in exc.fix.items() if v is not None}
    error = build_node_error("n", "", exc, {"table": pd.DataFrame()})
    assert error.fix is None and error.message == "ValueError: mine"


@pytest.mark.parametrize("inputs, says", [
    ({"table": pd.DataFrame()}, "There is a button for each"),
    ({"left": pd.DataFrame(), "right": pd.DataFrame()}, "set the way that is"),
])
def test_two_ways_without_buttons_say_what_to_set(inputs, says):
    from flograph.core.amounts import NotNumbers as Ours, amounts

    with pytest.raises(Ours) as stopped:
        amounts(pd.Series(["19,910", "978"]), "Revenue", "sum")
    error = build_node_error("n", "", stopped.value, inputs)
    assert says in error.message and says in error.formatted_tb
    assert "button" not in error.by_hand and "Convert Types" in error.by_hand


def test_a_run_without_a_window_speaks_of_no_button(registry, tmp_path):
    from flograph.core.serialization import save

    path = tmp_path / "in.csv"
    path.write_text('Revenue\n"19,910"\n978\n', encoding="utf-8")
    graph = Graph()
    read, card = (graph.add_node(registry.instantiate(type_id)) for type_id in
                  ("flograph.io.read_csv", "flograph.viz.card"))
    read.params["path"], card.params["column"] = str(path), "Revenue"
    graph.connect(read.id, "table", card.id, "table")
    save(graph, tmp_path / "f.flograph")
    code, err = headless(tmp_path / "f.flograph")
    assert code and "can be read two ways" in err and "button" not in err


def test_other_errors_are_shown_as_ever():
    error = build_node_error("n", "", ValueError("no"))
    assert error.message == "ValueError: no" and error.fix is None
    assert build_node_error("n", "", NotNumbers()).message == "NotNumbers"
