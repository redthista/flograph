"""What an update changes in a flow's saved results, said without running the
flow (flograph issue #156).

The update is played: a flow is run and saved with one library of steps, and
checked with another in which some of them are corrected.
"""
import contextlib
import http.server
import json
import os
import re
import sqlite3
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from flograph.core import Frame, Graph, NodeInstance, NodeRegistry, parse_spec
from flograph.core import corrections, dotenv, serialization
from flograph.core.drop_output import settled_on_open
from flograph.engine import (
    ExecutionEngine, cache_persistence, check as check_module, check_steps)
from flograph.engine.check import check
from flograph.engine.context import CancellationToken
from flograph.engine.worker import NodeRunnable, WorkerSignals
from tests.conftest import FakeContext

OLD = "0.1.31"

STEP = """
NODE = {"label": "Step", "category": "Test", "version": "1.0",
        "inputs": [("a", "any", {"optional": True}),
                   ("b", "any", {"optional": True})],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "k", "type": "string", "default": "1"}]
def run(ctx, a=None, b=None):
    made = 2 * (a or 0) + 3 * (b or 0) + int(ctx.params["k"])
    return made
"""

TWO = """
NODE = {"label": "Two", "category": "Test", "version": "1.0",
        "inputs": [("a", "any")],
        "outputs": [("left", "any"), ("right", "any")]}
def run(ctx, a):
    right = 7
    return {"left": a + 1, "right": right}
"""

TABLE = """
NODE = {"label": "Table", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("table", "dataframe")]}
def run(ctx):
    import pandas as pd
    return pd.DataFrame({"n": [1, 2, 3]})
"""

NAMES = """
NODE = {"label": "Names", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("names", "any")]}
def run(ctx):
    return {"names": {"k": "5", "j": "1"}}
"""

SAYS = """
NODE = {"label": "Says", "category": "Test", "version": "1.0",
        "inputs": [("table", "any")], "outputs": [("text", "any")]}
def run(ctx, table):
    return table.to_csv(index=False)
"""

CARD = """
NODE = {"label": "Card", "category": "Test", "version": "1.0",
        "inputs": [("a", "any")],
        "outputs": [("html", "string"), ("value", "number")]}
def run(ctx, a):
    return {"html": f"<html><b>{a}</b></html>", "value": a}
"""

STEPS = {"step": STEP, "other": STEP, "third": STEP, "two": TWO,
         "table": TABLE, "names": NAMES, "says": SAYS, "card": CARD}
WRITE, READ, VARIABLES, FLOW = (
    "flograph.io.write_text", "flograph.io.read_file",
    "flograph.util.variables", "flograph.scripting.run_flow")
OWN = "flograph.scripting.python_script"


@pytest.fixture(scope="module")
def library():
    """The steps as they were before the update."""
    registry = NodeRegistry()
    registry.load_builtins()
    for name, source in STEPS.items():
        registry.register(parse_spec(source, f"flograph.test.{name}",
                                     builtin=True))
    return registry


@pytest.fixture(autouse=True)
def these_may_run(monkeypatch):
    monkeypatch.setattr(check_steps, "RUNS", check_steps.RUNS | {
        f"flograph.test.{name}" for name in STEPS})


#: What an update makes of a step, and what of one that then stops.
MORE = ("return made", "return made + 1000")
STOPS = ("return made", "raise ValueError(f'{a!r} is not a number')")


class Flow:
    """A flow whose steps are known by their names."""

    def __init__(self, qtbot, library, path, monkeypatch):
        self.qtbot, self.library, self.path = qtbot, library, path
        self.monkeypatch = monkeypatch
        self.graph = Graph()
        self.engine = ExecutionEngine(self.graph)
        self.engine.frame_membership = lambda: self.graph.frame_holds
        self.told = []

    def add(self, name, kind="step", /, *above, code=None, **params):
        """`above` goes into the inputs in order: a step's name, or
        "name.output"."""
        node = NodeInstance.create(self.library.get(
            kind if "." in kind else f"flograph.test.{kind}"))
        node.id = name
        self.graph.add_node(node)
        if code:
            self.graph.set_code(name, code)
        self.graph.set_label(name, name)
        for param, value in params.items():
            self.graph.set_param(name, param, value)
        for port, source in zip(node.spec.inputs, above):
            source, _, output = source.partition(".")
            self.graph.connect(
                source, output or self.graph.nodes[source].spec.outputs[0].name,
                name, port.name)
        return name

    def save(self, by=OLD, run=True):
        """Run it and save it, as the flograph `by` would have."""
        if run:
            self.engine.run_all()
            self.qtbot.waitUntil(lambda: not self.engine.active, timeout=20000)
        with self.as_flograph(by):
            for entry in (self.engine.cache.get(n) for n in self.graph.nodes
                          if self.engine.cache.has(n)):
                if entry.made:
                    entry.made["flograph"] = by
            cache_persistence.write_project(
                self.path, cache_persistence.plan_project_save(
                    self.graph, self.engine.cache, self.engine.history))

    def edit(self, change):
        """Change the saved file: `change(project, manifest)`."""
        with zipfile.ZipFile(self.path) as archive:
            members = {i.filename: archive.read(i) for i in archive.infolist()}
        project, manifest = (json.loads(members[name]) for name in (
            "project.json", "cache/manifest.json"))
        change({n["id"]: n for n in project["graph"]["nodes"]}, manifest)
        members["project.json"] = json.dumps(project).encode()
        members["cache/manifest.json"] = json.dumps(manifest).encode()
        with zipfile.ZipFile(self.path, "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)

    def without_editions(self):
        """As files were before 0.1.32: nothing says which edition of a step
        made a result."""
        def change(nodes, manifest):
            for node in nodes.values():
                node.pop("version", None)
            for meta in manifest["nodes"].values():
                meta.pop("made", None)
        self.edit(change)

    def updated(self, *updated, version='"1.1"'):
        registry = NodeRegistry()
        for spec in self.library.all():
            registry.register(spec)
        for kind in updated:
            kind, was, now = kind if isinstance(kind, tuple) else (kind, *MORE)
            if "." not in kind:
                kind = f"flograph.test.{kind}"
            source = self.library.get(kind).source
            assert was in source
            registry.register(parse_spec(
                re.sub('"version": "[^"]*"', f'"version": {version}',
                       source.replace(was, now)) + "\n#",
                kind, builtin=True))
        return registry

    def on_record(self, release="0.1.32"):
        """What the update put right is written down, for a Step."""
        self.monkeypatch.setattr(corrections, "CORRECTIONS", (
            corrections.Correction("flograph.test.step", "1.1", release,
                                   "It was a thousand short."),))

    def save_again(self, *updated, adopt=(), version='"1.1"'):
        """Open it after the update, as the window does, and save it with
        nothing run. `adopt` what the check found to be the same."""
        graph = serialization.load(
            self.path, self.updated(*updated, version=version))
        engine = ExecutionEngine(graph)
        cache = engine.cache
        kept = cache_persistence.register_cache(
            graph, cache, self.path, before_update=True)
        behind = cache.behind | cache.before.keys()
        current = [n for n in kept if n not in behind]
        for n in [*current, *settled_on_open(graph, current, behind)]:
            graph.mark_clean(n)
        assert engine.adopt(adopt) == list(adopt)
        cache_persistence.write_project(
            self.path, cache_persistence.plan_project_save(graph, cache))

    @contextlib.contextmanager
    def as_flograph(self, version):
        """This flograph is that one for a while."""
        with self.monkeypatch.context() as patch:
            for module in (cache_persistence, serialization):
                patch.setattr(module, "FLOGRAPH_VERSION", version)
            yield

    def check(self, *updated, version='"1.1"', tell=None, **options):
        """Check it after an update: a kind of step, or (kind, what was put
        right, how) each."""
        registry = self.updated(*updated, version=version)
        self.told = []

        def note(event):
            self.told.append(event)
            if tell is not None:
                tell(event)
        self.report = check(self.path, registry, tell=note, **options)
        return self.report

    def states(self):
        return {n: f.state for n, f in self.report.findings.items()}

    def __getitem__(self, name):
        return self.report.findings[name]


@pytest.fixture
def flow(qtbot, library, tmp_path, monkeypatch):
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    monkeypatch.chdir(tmp_path)
    return Flow(qtbot, library, tmp_path / "flow.flograph", monkeypatch)


# ----------------------------------------------------- where a change begins

class TestWhereItBegins:
    def test_nothing_was_updated(self, flow):
        flow.add("A")
        flow.add("B", "other", "A")
        flow.save()
        report = flow.check()
        assert flow.states() == {"A": "same", "B": "same"}
        assert report.same_ids() == ["A", "B"] and report.updated == []
        assert report.complete and report.exit_code() == 0
        assert [e["event"] for e in flow.told] == ["start", "step", "step",
                                                   "end"]
        assert flow.told[0]["steps"] == 2 and flow.told[0]["saved_by"] == OLD
        assert flow.told[-1] == {"event": "end", "complete": True,
                                 "stopped": ""}

    def test_an_update_that_changes_no_figure(self, flow):
        flow.add("A")
        flow.add("B", "other", "A")
        flow.save()
        report = flow.check(("step", "2 * (a", "2* (a"))
        assert flow.states() == {"A": "same", "B": "same"}
        assert report.exit_code() == 0
        [update] = report.updated
        assert (update["from"], update["to"]) == ("1.0", "1.1")
        assert update["label"] == "Step" and update["steps"] == ["A"]

    def test_a_change_and_what_is_below_it(self, flow):
        flow.add("A")
        flow.add("B", "step", "A")
        flow.add("C", "other", "B")
        flow.add("Beside", "other", "A", k="5")
        flow.save()
        report = flow.check("step")
        assert flow["A"].began and flow["A"].because == ["A"]
        assert (flow["A"].old, flow["A"].new) == ("1", "1001") or flow["A"].words
        assert flow["C"].state == "moved" and not flow["C"].began
        assert report.exit_code() == 1
        assert {f.id for f in report.moved()} == {"A", "B", "C", "Beside"}

    def test_two_in_a_row_each_change_something(self, flow):
        flow.add("A")
        flow.add("B", "third", "A")
        flow.add("C", "other", "B")
        flow.save()
        flow.check("step", "third")
        assert flow["B"].began and flow["B"].because == ["B", "A"]
        assert flow["C"].because == ["B", "A"]

    def test_two_in_a_row_and_only_the_first_changes_anything(self, flow):
        """The second was corrected too, but not for figures like these."""
        flow.add("A")
        flow.add("B", "third", "A")
        flow.add("C", "other", "B")
        flow.save()
        flow.check("step", ("third", "return made",
                            "return -1 if made < 0 else made"))
        assert not flow["B"].began and flow["B"].because == ["A"]
        assert flow["C"].because == ["A"]

    def test_two_in_a_row_and_only_the_second(self, flow):
        flow.add("A")
        flow.add("B", "third", "A")
        flow.save()
        flow.check(("step", "2 * (a", "2* (a"), "third")
        assert flow.states() == {"A": "same", "B": "moved"}
        assert flow["B"].began and flow["B"].because == ["B"]

    def test_the_second_no_longer_goes_by_the_first(self, flow):
        flow.add("A")
        flow.add("B", "third", "A")
        flow.save()
        flow.check("step", ("third", "return made", "return 42"))
        assert flow["B"].because == ["B"]

    def test_the_second_makes_up_for_the_first(self, flow):
        flow.add("A")
        flow.add("B", "third", "A")
        flow.add("C", "other", "B")
        flow.save()
        report = flow.check("step", ("third", "return made",
                                     "return made - 2000"))
        assert flow.states() == {"A": "moved", "B": "same", "C": "same"}
        assert report.exit_code() == 1

    def test_only_what_reads_the_output_that_changed(self, flow):
        flow.add("A")
        flow.add("Both", "two", "A")
        flow.add("L", "other", "Both.left")
        # own code, so if this one had to be run it could not be answered for
        flow.add("R", OWN, "Both.right", code=STEP)
        flow.save()
        flow.check(("two", "a + 1", "a + 2"))
        assert flow.states() == {"A": "same", "Both": "moved", "L": "moved",
                                 "R": "same"}

    def test_through_a_variable(self, flow):
        """No wire says that a step reads one. And of the two names set in
        one place, only one has another value now."""
        flow.add("A", "names")
        flow.add("Names", VARIABLES, "A", assignments="k = 0\nj = 0")
        flow.add("Reads k", "other", k="${k}")
        flow.add("Reads j", OWN, code=STEP, k="${j}")
        flow.save()
        flow.check(("names", '"5"', '"6"'))
        assert flow.states() == {"A": "moved", "Names": "moved",
                                 "Reads k": "moved", "Reads j": "same"}
        assert flow["Reads k"].because == ["A"]

    def test_a_result_that_only_differs_in_how_it_is_held(self, flow):
        """Whole numbers that are now decimals read the same in the table,
        but not in the text the next step makes of it."""
        flow.add("A", "table")
        flow.add("B", "says", "A")
        flow.save()
        report = flow.check(("table", "[1, 2, 3]", "[1.0, 2.0, 3.0]"))
        assert flow["A"].state == "moved" and flow["A"].held
        assert flow["A"].began
        assert flow["B"].state == "moved" and not flow["B"].held
        assert flow["B"].because == ["A"]
        assert [f.id for f in report.moved()] == ["B"]
        assert report.exit_code() == 1

    def test_held_another_way_and_nothing_more_is_no_change(self, flow):
        flow.add("A", "table")
        flow.save()
        report = flow.check(("table", "[1, 2, 3]", "[1.0, 2.0, 3.0]"))
        assert flow["A"].held and report.moved() == []
        assert report.exit_code() == 0

    def test_a_figure_says_more_than_the_page_it_is_on(self, flow):
        flow.add("A")
        flow.add("Total", "card", "A")
        flow.save()
        flow.check("step")
        assert (flow["Total"].old, flow["Total"].new) == ("1", "1,001")

    def test_what_the_engine_notes_on_a_table_is_no_change(self, flow):
        """It marks the result of a Table that has a wire into it. Neither a
        run for the check nor a file from before 0.1.32 has the mark."""
        flow.add("A", "table")
        flow.add("Sheet", "flograph.io.table", "A")
        flow.save()
        registry = flow.updated()
        sheet = registry.get("flograph.io.table")
        registry.register(parse_spec(
            sheet.source.replace(f'"version": "{sheet.version}"',
                                 '"version": "99.0"'),
            sheet.type_id, builtin=True))
        saved = cache_persistence.saved_results(flow.path)["Sheet"]
        assert saved["made"]["step"] == sheet.version
        report = check(flow.path, registry)
        assert report.updated[0]["steps"] == ["Sheet"]
        assert not report.findings["Sheet"].held
        assert report.findings["Sheet"].state == "same"

    def test_each_result_is_compared_once(self, flow, monkeypatch):
        flow.add("A")
        flow.add("B", "other", "A")
        flow.save()
        compared = []
        real = check_module.compare_outputs
        monkeypatch.setattr(check_module, "compare_outputs", lambda *a: (
            compared.append(1) or real(*a)))
        flow.check("step")
        assert flow["B"].state == "moved" and len(compared) == 2

    def test_hundreds_in_a_row(self, flow):
        last = flow.add("0")
        for i in range(1, 400):
            last = flow.add(str(i), "other", last)
            flow.graph.set_param(last, "k", "0")
        flow.save()
        # each of them doubles: numbers with a hundred digits and more
        flow.check("step")
        assert flow["399"].state == "moved" and flow["399"].because == ["0"]


# --------------------------------------------------- how a step is set to run

class TestHowAStepIsSetToRun:
    def test_frozen(self, flow):
        """Its result stands, whatever the update did, and so does what is
        made from it."""
        flow.add("A")
        flow.add("B", "third", "A")
        flow.add("C", "other", "B")
        flow.save()
        flow.graph.set_frozen("B", True)
        flow.save(run=False)
        report = flow.check("step", "third")
        assert flow.states() == {"A": "moved", "B": "frozen", "C": "same"}
        assert flow["B"].reason == ("is frozen, so it keeps the result that "
                                    "Step 1.0 gave")
        assert [u["steps"] for u in report.updated] == [["A"]]

    def test_frozen_and_saved_again(self, flow):
        """In a file that does not say the edition, only the flograph is left
        to go by: the one that made the result, not the last to save it."""
        flow.add("A")
        flow.add("B", "other", "A")
        flow.graph.set_frozen("A", True)
        flow.save()
        flow.without_editions()
        flow.on_record()
        for _ in range(2):
            flow.check("step")
            assert flow["A"].state == "frozen"
            assert flow["A"].kind == "corrected"
            assert flow["A"].reason == (
                f"is frozen, so it keeps the result that flograph {OLD} gave. "
                "To get the corrected one, unfreeze it and run it. What was "
                "corrected: It was a thousand short")
            flow.save_again("step")

    def test_frozen_and_not_updated(self, flow):
        flow.add("A")
        flow.add("B", "third", "A")
        flow.save()
        flow.graph.set_frozen("B", True)
        flow.save(run=False)
        flow.check("step")
        assert flow.states() == {"A": "moved", "B": "same"}
        # another edition, but nobody wrote down that it was wrong before
        flow.check("third")
        assert flow["B"].state == "frozen" and not flow["B"].kind
        assert flow["B"].reason.endswith(" gave")

    def test_bypassed(self, flow):
        """Its script does not run, so an update of it changes nothing."""
        flow.add("A")
        flow.add("B", "third", "A")
        flow.add("C", "other", "B")
        flow.graph.set_bypassed("B", True)
        flow.save()
        report = flow.check("third")
        assert set(flow.states().values()) == {"same"}
        assert report.updated == [] and report.exit_code() == 0
        flow.check("step", "third")
        assert flow["B"].because == ["A"] and not flow["B"].began
        assert flow["C"].because == ["A"]

    @pytest.mark.parametrize("by_frame", [False, True])
    def test_switched_off(self, flow, by_frame):
        flow.add("A")
        flow.add("B", "step", "A")
        flow.add("C", "other", "B")
        flow.save()
        if by_frame:
            frame = flow.graph.add_frame(Frame("F", "Old", active=False))
            flow.graph.frame_holds[frame.id] = ["B"]
        else:
            flow.graph.set_active("B", False)
        flow.save(run=False)
        report = flow.check(("step", "2 * (a", "2* (a"))
        assert flow.states() == {"A": "same", "B": "off", "C": "off"}
        # what is switched off is not a reason to say it can't be known
        assert report.exit_code() == 0
        assert [u["steps"] for u in report.updated] == [["A"]]

    def test_a_frame_that_does_not_say_what_is_in_it(self, flow):
        flow.add("A")
        flow.save()
        flow.graph.add_frame(Frame("F", "Old", active=False))
        flow.save(run=False)
        report = flow.check()
        assert flow.states() == {"A": "same"}
        assert len(report.notes) == 1 and '"Old"' in report.notes[0]

    @pytest.mark.parametrize("by_frame", [False, True])
    def test_waiting_to_be_asked(self, flow, by_frame):
        flow.add("A")
        flow.add("B", "other", "A")
        flow.add("C", "other", "B")
        flow.save()
        if by_frame:
            frame = flow.graph.add_frame(Frame("F", "Slow", manual=True))
            flow.graph.frame_holds[frame.id] = ["B"]
        else:
            flow.graph.set_manual("B", True)
        flow.save(run=False)
        flow.check("step")
        assert flow["A"].waits_for == ""
        assert flow["B"].state == flow["C"].state == "moved"
        assert flow["B"].waits_for == flow["C"].waits_for == "B"


# ------------------------------------------ steps that keep no result

class TestNoSavedResult:
    def flow_with_a_gap(self, flow):
        flow.add("A")
        flow.add("Gap", "third", "A")
        flow.add("C", "other", "Gap")
        flow.graph.set_drop_output("Gap", True)
        flow.save()
        assert "Gap" not in cache_persistence.saved_results(flow.path)

    def test_it_is_worked_out_again_for_what_is_below(self, flow):
        self.flow_with_a_gap(flow)
        flow.check("step")
        assert flow.states() == {"A": "moved", "C": "moved"}
        assert flow["C"].because == ["A"]

    def test_the_change_may_have_begun_in_it(self, flow):
        self.flow_with_a_gap(flow)
        report = flow.check("third")
        assert flow.states() == {"A": "same", "C": "moved"}
        assert flow["C"].began
        assert "begins here or in Gap, which keeps no result" in flow["C"].words
        assert [u["steps"] for u in report.updated] == [["Gap"]]

    def test_an_update_of_it_that_changes_nothing(self, flow):
        self.flow_with_a_gap(flow)
        report = flow.check(("third", "2 * (a", "2* (a"))
        assert flow.states() == {"A": "same", "C": "same"}
        assert report.exit_code() == 0

    def test_nothing_runs_when_nothing_changed(self, flow, monkeypatch):
        self.flow_with_a_gap(flow)
        monkeypatch.setattr(check_module, "NodeRunnable", None)
        assert flow.check().exit_code() == 0

    def test_its_own_values_stay_out_of_the_answer(self, flow):
        """It keeps none in the file. An error in a step that reads it says
        what was wrong with one."""
        self.flow_with_a_gap(flow)
        flow.check("step", ("other", *STOPS))
        assert flow["C"].state == "stops"
        assert flow["C"].reason == "now stops with an error"

    def test_one_that_may_not_run(self, flow):
        flow.add("A")
        flow.add("Mine", OWN, "A", code=STEP)
        flow.add("C", "other", "Mine")
        flow.graph.set_drop_output("Mine", True)
        flow.save()
        report = flow.check("step")
        assert flow["Mine"].kind == "own-code"
        assert flow["C"].kind == "below" and flow["C"].because == ["Mine"]
        assert report.exit_code() == 1

    def test_several_in_a_row(self, flow):
        """The one below them needs them all, and so may the next."""
        flow.add("A")
        flow.add("Gap 1", "other", "A")
        flow.add("Gap 2", "other", "Gap 1")
        flow.add("B", "other", "Gap 2")
        flow.add("C", "third", "Gap 1", "B")
        for gap in ("Gap 1", "Gap 2"):
            flow.graph.set_drop_output(gap, True)
        flow.save()
        flow.check("step")
        assert flow.states() == {"A": "moved", "B": "moved", "C": "moved"}
        # and with the last of them corrected as well: on what it was given
        # then, and on what it is given now
        flow.check("step", "third")
        assert flow["C"].because == ["C", "A"]

    def test_the_last_step_of_all_has_nothing_to_compare(self, flow):
        flow.add("A")
        flow.add("Gap", "third", "A")
        flow.graph.set_drop_output("Gap", True)
        flow.save()
        report = flow.check("third")
        assert flow["Gap"].state == "unchecked"
        assert flow["Gap"].reason == "keeps no result to compare with"
        assert report.exit_code() == 2

    def test_it_is_not_forgotten_when_saved_again(self, flow):
        """The file says of every step which edition last ran, and of one
        that keeps no result as well."""
        flow.add("A", "names")
        flow.add("Gap", "step")
        flow.add("C", "other", "Gap")
        flow.graph.set_drop_output("Gap", True)
        flow.save()
        flow.on_record()
        first = flow.check("step")
        assert first.updated[0]["says"] == ["It was a thousand short."]
        flow.save_again("step")
        again = flow.check("step")
        assert again.updated == first.updated
        assert again.findings == first.findings
        assert again.saved_by != first.saved_by == again.made_by == OLD

    def test_what_was_put_right_in_it_goes_on_being_said(self, flow):
        """Its edition is not known, and the other Step no longer says that
        such steps have been updated: that one was found the same."""
        flow.add("Same", k="-5")
        flow.add("A", "names")
        flow.add("Gap", "step", "Same")
        flow.add("C", "other", "Gap")
        flow.graph.set_drop_output("Gap", True)
        flow.save()
        flow.without_editions()
        flow.on_record()
        update = ("step", "return made", "return made if a is None else 8")
        assert flow.check(update).updated[0]["steps"] == ["Same", "Gap"]
        flow.save_again(update, adopt=["Same"])
        report = flow.check(update)
        assert flow["C"].state == "moved"
        assert report.updated[0]["steps"] == ["Gap"]
        assert report.updated[0]["says"] == ["It was a thousand short."]

    @pytest.mark.parametrize("editions", [False, True])
    def test_one_that_reads_it_was_found_the_same(self, flow, editions):
        """And saved so. The step above it is still the updated one, for the
        other that reads it."""
        flow.add("A")
        flow.add("Gap", "two", "A")
        flow.add("L", "other", "Gap.left")
        flow.add("R", OWN, "Gap.right", code=STEP)
        flow.graph.set_drop_output("Gap", True)
        flow.save()
        if not editions:
            flow.without_editions()
        update = ("two", "a + 1", "a + 2")
        flow.check(update, own_code=True)
        assert flow.states() == {"A": "same", "L": "moved", "R": "same"}
        flow.save_again(update, adopt=["R"])
        # it was run for the check once, and that will do
        assert flow.check(update).made_by == OLD
        assert flow.states() == {"A": "same", "L": "moved", "R": "same"}

    def test_it_runs_once_for_all_that_read_it(self, flow, monkeypatch):
        """On what there was then, and on what there is now."""
        flow.add("A")
        flow.add("Gap", "other", "A")
        for i in range(5):
            flow.add(f"Reads {i}", "third", "Gap")
        flow.graph.set_drop_output("Gap", True)
        flow.save()
        ran = []
        real = check_module._Walk._outputs
        monkeypatch.setattr(
            check_module._Walk, "_outputs",
            lambda self, n, now: ran.append(n) or real(self, n, now))
        flow.check("step", "third")
        assert flow["Reads 4"].because == ["Reads 4", "A"]
        assert ran.count("Gap") == 2

    @pytest.mark.parametrize("name, state", [
        ("nobody", None), ("k", "stops")])
    def test_one_that_can_not_be_given_its_settings(self, flow, name, state):
        """If it could not then either, that is not the update's doing."""
        flow.add("A", "names")
        flow.add("Names", VARIABLES, "A", assignments="k = 0\nnobody = 0")
        flow.add("Gap", "step", k="${%s}" % name)
        # so it hands on what A gives, and sets none of its own
        flow.graph.set_bypassed("Names", True)
        flow.graph.set_drop_output("Gap", True)
        flow.save()
        report = flow.check("step", ("names", '"k"', '"other"'))
        assert flow.states().get("Gap") == state
        assert bool(report.stops()) == bool(state)

    def test_one_that_never_ran_is_nothing_to_speak_of(self, flow):
        """It has an input that is not connected."""
        flow.add("A")
        flow.add("Unfinished", WRITE)
        flow.save()
        assert flow.check("other").exit_code() == 0
        assert flow.states() == {"A": "same"}


# --------------------------------------------------- what has to be left alone

class TestLeftAlone:
    def test_a_secret(self, flow, tmp_path):
        env = tmp_path / ".env"
        env.write_text("AMOUNT=5\n")
        dotenv.bind(flow.graph, env)
        flow.add("A", "step", k="${env:AMOUNT}")
        flow.add("B", "other", "A")
        flow.save()
        report = flow.check("step")
        assert flow["A"].kind == "secret"
        assert flow["B"].kind == "below" and flow["B"].because == ["A"]
        assert flow["B"].reason == "comes after A, which could not be checked"
        assert report.exit_code() == 2

    def test_a_step_that_writes(self, flow, tmp_path):
        """It does not run. What it would write is known all the same, and
        what comes after it, or reads the file, is not."""
        out, other = tmp_path / "out.csv", tmp_path / "other.csv"
        other.write_text("n\n1\n")
        flow.add("A", "table")
        flow.add("Text", "says", "A")
        flow.add("Write", WRITE, "Text", path=str(out))
        flow.add("After", "other")
        flow.graph.connect("Write", "flow", "After", "flow")
        flow.add("Below", "other", "After")
        flow.add("Read", READ, path=str(out), format="csv")
        flow.add("Read another", READ, path=str(other), format="csv")
        flow.save()
        # the first time, the file was not there yet for the one that reads it
        flow.save()
        out.write_text("as it was")
        flow.check(("table", "[1, 2, 3]", "[1, 2, 4]"))
        assert out.read_text() == "as it was"
        assert flow["Write"].state == "moved"
        assert flow["Write"].not_written == str(out)
        assert flow["After"].state == flow["Below"].state == "unchecked"
        assert flow["After"].reason == ("runs after Write, which was not run "
                                        "for this check")
        assert flow["Read"].state == "unchecked"
        assert flow["Read"].because == ["Write"]
        assert flow["Read another"].state == "same"

    def test_a_file_named_from_where_the_flow_is_run(
            self, flow, tmp_path, monkeypatch):
        """And the check is run somewhere else."""
        flow.add("Text", "says", flow.add("A", "table"))
        flow.add("Write", WRITE, "Text", path="out.csv")
        Path("out.csv").write_text("n\n1\n")
        flow.add("Read", READ, path="out.csv", format="csv")
        flow.save()
        (tmp_path / "elsewhere").mkdir()
        monkeypatch.chdir(tmp_path / "elsewhere")
        flow.check(("table", "[1, 2, 3]", "[1, 2, 4]"))
        assert flow["Write"].not_written == "out.csv"
        assert flow["Read"].because == ["Write"]

    def test_two_files_of_one_name(self, flow, tmp_path, monkeypatch):
        """The result is from the one in the folder flograph was started in,
        and so that one is read again, wherever flograph is started by now.
        With that folder gone it is the one beside the flow, and that has to
        be said."""
        for folder in ("start", "other"):
            (tmp_path / folder).mkdir()
        monkeypatch.chdir(tmp_path / "start")
        Path("in.csv").write_text("n\n1\n")
        beside = tmp_path / "in.csv"
        beside.write_text("n\n2\n")
        flow.graph.starts_from = None       # a file that says nothing of it
        flow.add("A", READ, path="in.csv", format="csv")
        flow.save()
        update = (READ, "import", "import")
        flow.check(update, version='"99.0"')
        assert flow.states() == {"A": "same"}
        monkeypatch.chdir(tmp_path / "other")
        flow.check(update, version='"99.0"')
        assert flow.states() == {"A": "same"}
        (tmp_path / "start").rename(tmp_path / "put away")
        flow.check(update, version='"99.0"')
        assert flow["A"].state == "unchecked" and flow["A"].kind == "file"
        assert flow["A"].reason == (
            "reads another file now than the one its result is from: "
            f"{beside}")

    def test_a_file_that_was_read_in_another_folder(self, flow, tmp_path,
                                                    monkeypatch):
        """The file says where its names start from."""
        for folder in ("start", "other"):
            (tmp_path / folder).mkdir()
        monkeypatch.chdir(tmp_path / "start")
        Path("in.csv").write_text("n\n1\n")
        flow.graph.starts_from = str(tmp_path / "start")
        flow.add("A", READ, path="in.csv", format="csv")
        flow.save()
        monkeypatch.chdir(tmp_path / "other")
        flow.check((READ, "import", "import"), version='"99.0"')
        assert flow.states() == {"A": "same"}

    def test_a_file_named_by_a_wire(self, flow, tmp_path):
        """A file from before 0.1.32 does not say what each step read. Then
        what goes into the step has to."""
        out = tmp_path / "out.svg"
        out.write_text("<svg/>")
        flow.add("Text", "says", flow.add("A", "table"))
        flow.add("Write", WRITE, "Text", path=str(out))
        flow.add("Where", "flograph.util.constant", value=str(out))
        flow.add("Reads", "flograph.viz.image", "Where")
        flow.save()
        flow.edit(lambda _, manifest: manifest.pop("reads", None))
        flow.check(("table", "[1, 2, 3]", "[1, 2, 4]"))
        assert flow["Reads"].state == "unchecked"
        assert flow["Reads"].because == ["Write"]

    def test_a_writer_that_is_told_where_by_the_env_file(self, flow, tmp_path):
        """It keeps no result, but what it is given says what it would have
        written, and that takes no reading of the file."""
        env = tmp_path / ".env"
        env.write_text(f"FOLDER={tmp_path.as_posix()}\n")
        dotenv.bind(flow.graph, env)
        flow.add("Text", "says", flow.add("A", "table"))
        flow.add("Write", WRITE, "Text", path="${env:FOLDER}/out.csv")
        flow.save()
        assert "Write" not in cache_persistence.saved_results(flow.path)
        flow.check(("table", "[1, 2, 3]", "[1, 2, 4]"))
        assert flow["Write"].state == "moved"
        assert flow["Write"].not_written == "${env:FOLDER}/out.csv"

    def test_a_step_that_writes_the_same(self, flow, tmp_path):
        out = tmp_path / "out.csv"
        flow.add("Text", "says", flow.add("A", "table"))
        flow.add("Write", WRITE, "Text", path=str(out))
        flow.add("After", "other")
        flow.graph.connect("Write", "flow", "After", "flow")
        flow.save()
        report = flow.check(("says", "index=False", "index= False"))
        assert set(flow.states().values()) == {"same"}
        assert report.exit_code() == 0

    @pytest.mark.parametrize("more, mode, state", [
        (False, "append", "same"),
        # what is given to it is another table by now: that is to be added
        (True, "append", "moved"),
        # the file is as the step before the update wrote it
        (False, "overwrite", "unchecked"),
    ])
    def test_an_updated_step_that_adds_to_a_file(self, flow, tmp_path, more,
                                                 mode, state):
        """That it was updated is no reason to have the rows there twice."""
        log = tmp_path / "log.csv"
        flow.add("Text", "says", flow.add("A", "table"))
        flow.add("Write", WRITE, "Text", path=str(log), mode=mode)
        flow.save()
        report = flow.check((WRITE, 'verb = "appended"', 'verb = "added"'),
                            *[("table", "[1, 2, 3]", "[1, 2, 4]")] * more,
                            version='"99.0"')
        assert flow["Write"].state == state
        assert ("Write" in report.same()) is (state == "same")

    def test_a_log_that_is_read_and_added_to(self, flow, tmp_path):
        """Round in a circle by way of a file, which must not be the end."""
        log = tmp_path / "log.csv"
        log.write_text("n\n1\n")
        flow.add("Read", READ, path=str(log), format="csv")
        flow.add("Text", "says", "Read")
        flow.add("Write", WRITE, "Text", path=str(log), mode="append")
        flow.save()
        flow.check(("says", "return table", "return 'x' + table"))
        assert flow.states() == {"Read": "same", "Text": "moved",
                                 "Write": "moved"}

    def test_own_code(self, flow):
        flow.add("A")
        flow.add("Mine", OWN, "A", code=STEP)
        flow.add("Edited", "other", "A", code=STEP + "\n# mine")
        flow.add("Below", "other", "Mine")
        flow.save()
        report = flow.check("step")
        assert flow["Mine"].kind == flow["Edited"].kind == "own-code"
        assert flow["Mine"].reason == "runs your own code"
        assert flow["Below"].kind == "below"
        flow.check("step", own_code=True)
        assert flow["Mine"].state == flow["Below"].state == "moved"
        assert flow["Mine"].because == ["A"] and not flow["Mine"].began
        assert report.exit_code() == 1

    @pytest.mark.parametrize("line, kind, why", [
        ("import random; made = random.random()", "random",
         "gives a different answer each time"),
        ("open('mine.txt', 'w').write('x'); made = 1", "own-code",
         "runs your own code, which may write files"),
    ])
    def test_own_code_that_can_not_be_checked(self, flow, line, kind, why):
        flow.add("A")
        flow.add("Mine", OWN, "A", code=STEP.replace(
            "    made = ", f"    {line}\n    _ = "))
        flow.save()
        Path("mine.txt").unlink(missing_ok=True)
        flow.check("step", own_code=True)
        assert (flow["Mine"].kind, flow["Mine"].reason) == (kind, why)
        assert not Path("mine.txt").exists()

    @pytest.mark.parametrize("module", [
        "smtplib.SMTP('mail').sendmail('me', 'you', 'x')",
        "requests.post('https://example.com')",
        "db.execute('delete from sales')"])
    def test_own_code_that_sends_something(self, flow, module):
        """It would send it a second time."""
        flow.add("A")
        flow.add("Mine", OWN, "A", code=STEP.replace(
            "    made = ", f"    if a and a > 9:\n        {module}\n    made = "))
        flow.save()
        flow.check("step", own_code=True)
        assert flow["Mine"].reason == (
            "runs your own code, which may send something or change a "
            "database")
        assert flow["Mine"].kind == "own-code"

    @pytest.mark.parametrize("dropped", [False, True])
    def test_an_own_copy_of_a_corrected_step(self, flow, dropped):
        """The correction may be in what its code calls, so its result can't
        be taken to be as it was. Nor may that be forgotten."""
        flow.add("A")
        flow.add("Mine", "step", code=STEP.replace(
            "return made", "from flograph.core import corrections\n    "
            "return made + len(corrections.CORRECTIONS[0].says)"))
        flow.add("Below", "two", "Mine")
        flow.graph.set_drop_output("Mine", dropped)
        flow.save()
        flow.on_record()
        for _ in range(2):
            report = flow.check("step")
            assert report.own_copies == ["Mine"]
            assert flow["Mine"].reason == "runs your own code"
            assert flow["Below"].kind == "below"
            assert [u["steps"] for u in report.updated] == [["A"]]
            assert report.updated[0]["says"] == ["It was a thousand short."]
            flow.save_again("step")
        flow.check("step", own_code=True)
        assert flow["Below"].state == "moved"

    def test_todays_date(self, flow):
        flow.add("A")
        flow.add("Stamp", "flograph.util.as_of_stamp", "A")
        flow.save()
        # a step may go by it, and nothing in its settings says so
        flow.add("Day", "names")
        flow.graph.set_code("Day", NAMES.replace(
            '{"names": {"k": "5", "j": "1"}}', '{"names": "today"}'))
        flow.add("Dates", "table", code=TABLE.replace(
            "[1, 2, 3]", 'pd.to_datetime(["2020-01-01", "2024-01-01"])'))
        flow.add("Late", "flograph.transform.filter_rows", "Dates", "Day",
                 column="n", match="< less than")
        flow.graph.set_drop_output("Late", True)
        flow.add("Text", "says", "Late")
        flow.add("Text 2", "other", "A")
        flow.save()
        report = flow.check("step", ("says", "index=False", "index= False"))
        assert flow["Stamp"].kind == "date"
        assert flow["Late"].reason == "goes by today's date"
        assert flow["Text"].because == ["Late"]
        assert report.complete

    def test_a_flow_that_runs_another(self, qtbot, library, tmp_path, flow):
        child = Flow(qtbot, library, tmp_path / "child.flograph",
                     flow.monkeypatch)
        child.add("Answer", "flograph.scripting.flow_output",
                  child.add("Value", "flograph.util.constant", value="5"),
                  name="result")
        child.save()
        flow.add("Child", FLOW, project="child.flograph")
        flow.add("Below", "flograph.util.reroute", "Child")
        flow.save()
        report = flow.check()
        assert flow["Child"].kind == "flow"
        assert "check child.flograph by itself" in flow["Child"].reason
        assert flow["Below"].kind == "below"
        assert report.exit_code() == 2
        # made by the flograph that is here: nothing can have changed since
        flow.save(by=serialization.FLOGRAPH_VERSION, run=False)
        assert flow.check().exit_code() == 0

    def test_a_step_that_can_not_be_loaded(self, flow):
        flow.add("A")
        flow.add("B", "third", "A")
        flow.save()
        registry = NodeRegistry()
        for spec in flow.library.all():
            if spec.type_id != "flograph.test.third":
                registry.register(spec)
        report = check(flow.path, registry)
        assert report.findings["B"].state == "unchecked"
        assert report.exit_code() == 2


# ------------------------------------------------- the files behind a result

#: {the steps that only read files: what they are given}
READERS = {
    "read_csv": "one.csv", "read_file": "one.csv", "read_csv_dict": "folder",
    "read_csv_folder": "folder", "read_excel": "one.xlsx",
    "read_excel_folder": "books", "read_html": "page.html",
    "read_json": "one.json", "read_parquet": "one.parquet",
    "read_parquet_folder": "parquet"}

#: An update of a reader that gives twice what is in the file.
TWICE = ("def run(ctx):", "def run(ctx):\n    import pandas as pd\n"
         "    return {'table': pd.read_csv(ctx.params['path']) * 2}\n\n"
         "def before(ctx):")


@pytest.fixture
def web():
    """A server on this computer that writes down what it is asked for."""
    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<table><tr><th>n</th></tr>"
                             b"<tr><td>9000</td></tr></table>")

        def log_message(self, *_args):
            pass

    asked = []
    with http.server.HTTPServer(("127.0.0.1", 0), Page) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield SimpleNamespace(
            address=f"http://127.0.0.1:{server.server_port}/prices",
            asked=asked)
        server.shutdown()


@pytest.fixture
def files(tmp_path):
    table = pd.DataFrame({"n": [1, 2, 3]})
    for folder in ("folder", "books", "parquet"):
        (tmp_path / folder).mkdir()
    for name in ("one.csv", "folder/a.csv"):
        table.to_csv(tmp_path / name, index=False)
    for name in ("one.xlsx", "books/a.xlsx"):
        table.to_excel(tmp_path / name, index=False)
    for name in ("one.parquet", "parquet/a.parquet"):
        table.to_parquet(tmp_path / name)
    table.to_json(tmp_path / "one.json", orient="records")
    table.to_html(tmp_path / "page.html", index=False)
    return tmp_path


def touch(path):
    """Give a file, or what is in a folder, another time."""
    for each in path.iterdir() if path.is_dir() else [path]:
        os.utime(each, ns=(1, 1))


class TestFiles:
    def read(self, flow, kind="read_csv", path="one.csv", **params):
        flow.add("A", f"flograph.io.{kind}", **{
            "url" if kind == "read_html" else "path": str(path), **params})
        flow.add("B", "says", "A")

    @pytest.mark.parametrize("kind", READERS)
    def test_the_same_file_is_read_again(self, flow, files, kind):
        """And with that, what is below it counts as checked."""
        path = files / READERS[kind]
        flow.add("A", f"flograph.io.{kind}", **{
            "url" if kind == "read_html" else "path": str(path)})
        flow.add("B", "flograph.scripting.flow_output", "A")
        flow.save()
        update = f"flograph.io.{kind}", "def run(", "def run("
        report = flow.check(update, version='"99.0"', quick=True)
        assert flow.states() == {"A": "same", "B": "same"}
        assert report.exit_code() == 0 and "A" in flow["A"].ran
        touch(path)
        flow.check(update, version='"99.0"', quick=True)
        assert flow.states() == {"A": "unchecked", "B": "unchecked"}
        assert flow["A"].kind == "file"
        assert flow["A"].reason == "reads a file that has changed since"

    def test_a_reader_that_was_put_right(self, flow, files):
        self.read(flow, path=files / "one.csv")
        flow.save()
        update = "flograph.io.read_csv", *TWICE
        report = flow.check(update, version='"99.0"', quick=True)
        assert (flow["A"].state, flow["B"].state) == ("moved", "moved")
        assert flow["A"].began and flow["B"].because == ["A"]
        assert report.exit_code() == 1
        # and one that keeps no result, by what is below it
        flow.graph.set_drop_output("A", True)
        flow.save()
        flow.check(update, version='"99.0"')
        assert flow.states() == {"B": "moved"} and flow["B"].began

    @pytest.mark.parametrize("change, reason", [
        (lambda files, manifest: manifest.pop("reads"),
         "reads a file, and it isn't known whether that is still as it was"),
        (lambda files, manifest: (files / "one.csv").unlink(),
         "reads a file that isn't there now"),
        (lambda files, manifest: manifest["reads"]["A"]["reads"].append(
            {"kind": "clock", "path": "day", "sig": ["2020-01-01"]}),
         "goes by today's date"),
        (lambda files, manifest: manifest["reads"]["A"]["reads"][0].update(
            path=str(files / "other.csv")),
         "reads another file now than the one its result is from: {}"),
    ])
    def test_a_file_that_may_be_another(self, flow, files, change, reason):
        self.read(flow, path=files / "one.csv")
        flow.save()
        flow.edit(lambda _, manifest: change(files, manifest))
        report = flow.check(("flograph.io.read_csv", *TWICE),
                            version='"99.0"')
        assert flow["A"].reason == reason.format(files / "one.csv")
        assert flow["B"].state == "unchecked" and report.exit_code() == 2

    def test_a_network_drive_only_when_somebody_asks(self, flow, files,
                                                     monkeypatch):
        self.read(flow, path=files / "one.csv")
        flow.save()
        monkeypatch.setattr(check_module, "far_away", lambda path: True)
        update = "flograph.io.read_csv", *TWICE
        flow.check(update, version='"99.0"', quick=True)
        assert "network drive" in flow["A"].reason
        flow.check(update, version='"99.0"')
        assert flow["A"].state == "moved"

    @pytest.mark.skipif(os.name != "nt", reason="names of drives")
    def test_what_is_on_a_network_drive(self, files):
        assert check_module.far_away(r"\\server\share\one.csv")
        assert not check_module.far_away(str(files / "one.csv"))
        assert not check_module.far_away(str(files / "folder"))
        assert not check_module.far_away(str(files / "gone.csv"))

    def test_a_big_file_only_when_somebody_asks(self, flow, files,
                                                monkeypatch):
        self.read(flow, path=files / "one.csv")
        flow.graph.set_drop_output("A", True)       # nothing says how big
        flow.save()
        size = (files / "one.csv").stat().st_size
        monkeypatch.setattr(check_module, "QUICK_READ", size - 1)
        flow.check(("flograph.io.read_csv", *TWICE), version='"99.0"',
                   quick=True)
        assert flow["A"].kind == "size"

    def test_a_file_another_program_holds(self, flow, files):
        """That it can't be read this minute is not the update's doing."""
        self.read(flow, path=files / "one.csv")
        flow.save()
        flow.check(("flograph.io.read_csv", TWICE[0], "def run(ctx):\n    "
                    "raise PermissionError('in use')\n\ndef before(ctx):"),
                   version='"99.0"')
        assert flow["A"].state == "unchecked"
        assert flow["A"].reason == "reads a file that can't be opened just now"

    def test_a_database_and_the_web_are_never_asked(self, flow, files):
        base = files / "one.db"
        with contextlib.closing(sqlite3.connect(base)) as db:
            db.execute("create table t (n)")
            db.commit()
        for name, kind, params in (
                ("auto", "read_file", {"path": str(base), "source": "table",
                                       "table": "t"}),
                ("said", "read_file", {"path": str(base), "format": "sqlite",
                                       "source": "table", "table": "t"}),
                ("own", "read_sqlite", {"path": str(base),
                                        "query": "select * from t"})):
            flow.add(name, f"flograph.io.{kind}", **params)
        flow.save()
        flow.check(*((f"flograph.io.{kind}", "def run(", "def run(")
                     for kind in ("read_file", "read_sqlite")),
                   version='"99.0"')
        assert {f.reason for f in flow.report.findings.values()} == {
            "reads a file"}

    @pytest.mark.parametrize("quick", [True, False])
    def test_an_address_by_wire_is_not_asked_either(self, flow, web, quick):
        """It is only there once the step above it has given it. The page has
        moved on since, and that is no doing of the update."""
        flow.add("Address", "flograph.util.constant", value=web.address)
        flow.add("A", "flograph.io.read_html", "Address")
        flow.add("B", "says", "A")
        flow.save()
        web.asked.clear()
        flow.check(("flograph.io.read_html", "def run(", "def run("),
                   version='"99.0"', quick=quick)
        assert web.asked == []
        assert flow["A"].kind == "file"
        assert flow["A"].reason == "reads an address on the web"
        assert flow["B"].reason == "comes after A, which could not be checked"

    def test_a_page_by_wire_is_not_the_address_beside_it(self, flow, files,
                                                         web):
        page = (files / "page.html").read_text()
        flow.add("Page", "flograph.util.constant", value=page)
        flow.add("A", "flograph.io.read_html", "Page", url=web.address)
        flow.save()
        flow.check(("flograph.io.read_html", "def run(", "def run("),
                   version='"99.0"')
        assert flow["A"].state == "same" and web.asked == []

    @pytest.mark.parametrize("dropped", [False, True])
    def test_a_file_that_is_replaced_during_the_check(self, flow, files,
                                                      dropped):
        """The first reader still had the old one."""
        path = files / "one.csv"
        for name in "AB":
            flow.add(name, "flograph.io.read_csv", path=str(path))
            flow.add(f"Below {name}", "says", name)
            flow.graph.set_drop_output(name, dropped)
        flow.save()

        def tell(event):
            if event["event"] == "step":
                path.write_text("n\n1\n2\n3\n4000\n")
        flow.check(("flograph.io.read_csv", "def run(", "def run("),
                   version='"99.0"', tell=tell)
        assert flow["Below A"].state == "same"
        assert flow["B"].reason == "reads a file that has changed since"
        assert flow["Below B"].kind == "below"

    @pytest.mark.parametrize("meanwhile, reason", [
        ("Path(path).write_text('n\\n4000\\n')", "reads a file that has "
                                               "changed since"),
        # half of it was there, or none of it
        ("Path(path).write_text('n\\n'); raise ValueError('no rows')",
         "reads a file that has changed since"),
        ("Path(path).unlink(); raise FileNotFoundError(path)",
         "reads a file that isn't there now"),
    ])
    def test_a_file_that_is_replaced_while_it_is_read(self, flow, files,
                                                      meanwhile, reason):
        self.read(flow, path=files / "one.csv")
        flow.save()
        flow.check(("flograph.io.read_csv", TWICE[0], f"""\
def run(ctx):
    from pathlib import Path
    path = ctx.params["path"]
    {meanwhile}
    return before(ctx)

def before(ctx):"""), version='"99.0"')
        assert flow["A"].state == flow["B"].state == "unchecked"
        assert flow["A"].reason == reason

    @pytest.mark.parametrize("kind, params, inputs, named", [
        ("read_csv", {"path": " a.csv "}, {}, ["a.csv"]),
        ("read_csv", {"path": "https://example.com/a.csv"}, {}, None),
        ("read_csv", {"path": "s3://bucket/a.csv"}, {}, None),
        ("read_csv_folder", {"path": "a"}, {"path_input": "b"}, ["a", "b"]),
        ("read_csv_folder", {"path": "a"}, {"path_input": "http://b"}, None),
        ("read_html", {"url": "a.html"}, {}, ["a.html"]),
        ("read_html", {"url": "http://b"}, {}, None),
        ("read_html", {"url": "http://b"}, {"html": "<table></table>"}, []),
        ("read_html", {"url": "a.html"}, {"html": "http://b"}, None),
        ("read_html", {"url": ""}, {"html": "http://b?under=<5"}, None),
        ("read_html", {"url": ""}, {"html": b"http://b/<n>"}, None),
        ("read_file", {"path": "a.db.gz", "format": "auto"}, {}, None),
        ("read_file", {"path": "a.txt", "format": "sqlite"}, {}, None),
        ("read_file", {"path": "a.csv", "format": "auto"}, {}, ["a.csv"]),
        ("read_sqlite", {"path": "a.db"}, {}, None),
        ("read_pdf", {"path": "a.pdf"}, {}, None),
        ("table", {}, {}, None),
    ])
    def test_what_a_step_reads(self, library, kind, params, inputs, named):
        node = NodeInstance.create(library.get(f"flograph.io.{kind}"))
        assert check_steps.files_of(node, params, inputs) == named
        node.code_override = "#"
        assert check_steps.files_of(node, params, inputs) is None


# ------------------------------------------------------- a step that stops

class TestStops:
    def test_a_step_that_now_stops_with_an_error(self, flow):
        flow.add("A")
        flow.add("B", "third", "A")
        flow.add("C", "other", "B")
        flow.add("Beside", "other", "A")
        flow.save()
        report = flow.check(("third", *STOPS))
        assert flow.states() == {"A": "same", "B": "stops", "C": "unchecked",
                                 "Beside": "same"}
        assert flow["B"].began
        assert flow["B"].reason == ("now stops with an error: 1 is not a "
                                    "number")
        assert flow["C"].reason == "comes after B, which now stops with an error"
        assert flow["C"].because == ["B"]
        assert report.exit_code() == 1

    def test_it_speaks_of_no_button(self, flow):
        """The message of the step does, where one of two readings is to be
        picked, but there is none in a list of what changes."""
        flow.add("A", "table")
        flow.add("B", "says", "A")
        flow.save()
        flow.check(("says", "return table", """import pandas as pd
    from flograph.core.amounts import amounts
    amounts(pd.Series(["19,910", "978"]), "vat", "sum")
    return table"""))
        assert flow["B"].reason == (
            "now stops with an error: 'vat' is text, not numbers. '19,910' "
            'can be read two ways: with Thousands mark "," it is 19910, with '
            'Decimal mark "," it is 19.91. Put a Convert Types step in front '
            "of this one, set the way that is right.")

    def test_only_on_what_it_is_given_now(self, flow):
        flow.add("A")
        flow.add("B", "third", "A")
        flow.save()
        flow.check("step", ("third", "return made",
                            "assert made < 1000, 'too big'\n    return made"))
        assert flow["B"].state == "stops"
        assert "too big" in flow["B"].reason and flow["B"].because == ["A"]


# ------------------------------------------- what is not the update's doing

class TestNotTheUpdate:
    def test_out_of_date_when_it_was_saved(self, flow):
        Path("in.csv").write_text("n\n1\n")
        flow.add("A", READ, path="in.csv", format="csv")
        flow.add("B", "says", "A")
        flow.save()
        Path("in.csv").write_text("n\n1\n2\n")
        flow.engine.run_to("A")
        flow.qtbot.waitUntil(lambda: not flow.engine.active, timeout=20000)
        flow.save(run=False)
        report = flow.check()
        assert flow.states() == {"A": "same", "B": "unchecked"}
        assert flow["B"].kind == "earlier"
        assert flow["B"].reason == ("was already out of date when the file "
                                    "was saved")
        assert report.exit_code() == 2

    @pytest.mark.parametrize("editions", [False, True])
    def test_a_part_that_was_out_of_date(self, flow, editions):
        """It says nothing about the rest, which is compared. And that its
        steps have been corrected is still to be said."""
        Path("in.csv").write_text("n\n1\n")
        flow.add("File", READ, path="in.csv", format="csv")
        flow.add("Late", "says", "File")
        flow.add("A", "table")
        flow.add("Says", "says", "A")
        flow.save()
        if not editions:
            flow.without_editions()
        update = ("says", "return table", "return 'n: ' + table")
        assert flow.check(update).updated[0]["steps"] == ["Late", "Says"]
        assert flow.states()["Late"] == flow.states()["Says"] == "moved"
        # the file is read again, what is below it does not run, and this
        # flograph saves it
        now = cache_persistence.node_fingerprint(serialization.load(
            flow.path, flow.updated(update)), "Late", {})
        flow.edit(lambda _, manifest: manifest["nodes"]["Late"].update(
            fingerprint=f"behind:{now}"))
        report = flow.check(update)
        assert flow.states() == {
            "File": "same", "Late": "unchecked", "A": "same",
            "Says": "moved"}
        assert flow["Late"].kind == "earlier"
        assert report.updated[0]["steps"] == ["Late", "Says"]

    def test_a_setting_changed_outside_flograph(self, flow):
        flow.add("A")
        flow.add("B", "other", "A")
        flow.add("C", "other", "B")
        flow.save()
        flow.edit(lambda nodes, _: nodes["B"]["params"].update(k="99"))
        report = flow.check("step")
        assert report.updated[0]["steps"] == ["A"]
        assert flow["B"].kind == "earlier" and flow["B"].state == "unchecked"
        assert flow["C"].kind == "below"
        flow.check()
        assert flow["A"].state == "same" and flow["B"].kind == "earlier"

    def test_saved_again_after_the_update_and_not_run(self, flow):
        """What the old one made is still in the file, and still says so."""
        flow.add("A")
        flow.add("B", "other", "A")
        flow.save()
        flow.save_again("step")
        report = flow.check("step")
        assert report.saved_by == serialization.FLOGRAPH_VERSION != OLD
        assert report.made_by == OLD and flow.told[0]["made_by"] == OLD
        assert [f.state for f in report.findings.values()] == ["moved"] * 2
        assert report.updated[0]["from"] == "1.0"

    def test_found_the_same_and_saved_again(self, flow):
        """A Step that this flograph has vouched for says nothing about what
        an older one gave: the other one may still be another now."""
        flow.add("A", k="-5")
        flow.add("B", k="7")
        flow.add("C", "other", "B")
        flow.save()
        flow.without_editions()
        update = ("step", "return made", "return made if made < 0 else 8")
        for _ in range(2):
            report = flow.check(update)
            assert flow.states() == {"A": "same", "B": "moved", "C": "moved"}
            assert report.updated[0]["steps"][-1] == "B"
            flow.save_again(update, adopt=["A"] if _ == 0 else [])

    def test_what_a_later_flograph_vouched_for(self, flow):
        """That a Step was the same in 0.1.31 as it is now does not make it
        the same as it was in 0.1.30."""
        flow.add("A", k="-5")
        flow.add("B", k="7")
        flow.save(by="0.1.30")
        flow.without_editions()
        flow.on_record(release="0.1.31")
        update = ("step", "return made", "return made if made < 0 else 8")
        with flow.as_flograph("0.1.31"):
            first = flow.check(update)
            assert flow.states() == {"A": "same", "B": "moved"}
            flow.save_again(update, adopt=["A"])
        for _ in range(2):
            report = flow.check(update)
            assert flow.states() == {"A": "same", "B": "moved"}
            assert report.updated[0]["steps"] == ["B"]
            assert report.updated[0]["says"] == first.updated[0]["says"]
            flow.save_again(update)

    def test_what_waits_goes_on_being_out_of_date(self, flow):
        """The last answer of a step that waits to be asked is not kept any
        more once an update has reached it. New data came in above it, and is
        not to be taken for the doing of the update."""
        flow.add("A")
        flow.add("Waits", "other", "A")
        flow.add("B", "third", "Waits")
        flow.add("C", "other", "B")
        flow.save()

        def late(_, manifest):
            for n, mark in (("Waits", "behind:"), ("B", "from-behind:"),
                            ("C", "from-behind:")):
                meta = manifest["nodes"][n]
                meta["fingerprint"] = mark + meta["fingerprint"]
        flow.edit(late)
        update = ("step", "return made", "return +made"), "third"
        for turn in range(3):
            flow.check(*update)
            assert flow["A"].state == "same"
            assert flow["B"].state == flow["C"].state == "unchecked"
            flow.save_again(*update, adopt=[] if turn else ["A"])

    def test_what_waits_is_the_reason_every_time(self, flow):
        """Its result is gone with the first save. What is below it has none
        from before its settings changed, all the same."""
        flow.add("Waits")
        flow.add("B", "other", "Waits")
        flow.save()
        flow.edit(lambda _, manifest: [
            manifest["nodes"][n].update(
                fingerprint=mark + manifest["nodes"][n]["fingerprint"])
            for n, mark in (("Waits", "behind:"), ("B", "from-behind:"))])
        for _ in range(3):
            flow.check("step")
            assert flow["B"].because == ["Waits"]
            assert flow["B"].kind == "below"
            flow.save_again("step")

    def test_what_was_vouched_for_still_speaks_for_its_kind(self, flow):
        """A step that keeps no result, and that nothing reads, is known to be
        as it was only by another one of its kind. That one counts as made
        here once it has been found the same, and saved."""
        flow.add("First", "other")
        flow.add("Top", "step", "First")
        flow.add("A", "third", "Top")
        flow.graph.set_drop_output(flow.add("Last", "third", "A"), True)
        flow.save()
        flow.without_editions()
        update = ("step", "return made", "return +made")
        for turn in range(3):
            report = flow.check(update)
            assert set(flow.states().values()) == {"same"}
            assert report.exit_code() == 0
            flow.save_again(update, adopt=[] if turn else ["Top", "A"])

    @pytest.mark.parametrize("behind", [7, True, "A", {"A": 1}, [["A"], {}]])
    def test_a_damaged_list_of_what_was_out_of_date(self, flow, behind):
        flow.add("A")
        flow.save()
        flow.edit(lambda _, manifest: manifest.update(behind=behind))
        flow.check("step")
        assert flow.states() == {"A": "moved"}
        flow.save_again("step")

    def test_a_damaged_file_in_which_a_result_is_itself(self, flow):
        flow.add("A")
        flow.add("B", "other", "A")
        flow.save()
        flow.edit(lambda _, manifest: manifest["nodes"]["A"].update(
            alias={"node": "A", "port": "value", "as": "value"}))
        flow.check("step")      # and it comes to an end
        assert flow.states() == {"A": "moved", "B": "moved"}

    def test_one_that_was_out_of_date_and_has_no_result(self, flow):
        """The file says so in another place."""
        flow.add("A")
        flow.add("Waits", "other", "A")
        flow.add("B", "third", "Waits")
        flow.save()

        def gone(_, manifest):
            del manifest["nodes"]["Waits"]
            manifest["behind"] = ["Waits"]
        flow.edit(gone)
        flow.check("third")
        assert flow["B"].state == "unchecked"

    def test_what_the_update_does_not_reach_is_not_named(self, flow):
        """Not even if it was out of date as well: a bypassed step does not
        run, and the text of an edited copy is what it was."""
        flow.add("A")
        flow.add("Passes", "step", "A")
        flow.graph.set_bypassed("Passes", True)
        flow.add("Mine", "step", "A", code=STEP + "\n# mine")
        flow.save()
        flow.edit(lambda _, manifest: [
            manifest["nodes"][n].update(fingerprint="behind:"
                                        + manifest["nodes"][n]["fingerprint"])
            for n in ("Passes", "Mine")])
        flow.on_record()
        report = flow.check("step")
        assert flow["Passes"].kind == flow["Mine"].kind == "earlier"
        assert [u["steps"] for u in report.updated] == [["A"]]

    def test_two_editions_with_one_number(self, flow):
        """As whoever runs flograph from its source has them."""
        flow.add("A")
        flow.add("B", "third")
        flow.add("C", "other", "A", "B")
        flow.save(by=serialization.FLOGRAPH_VERSION)
        update = ("step", "return made", "return +made"), "third"
        for turn in range(3):
            flow.check(*update)
            assert flow.states() == {"A": "same", "B": "moved", "C": "moved"}
            flow.save_again(*update, adopt=[] if turn else ["A"])

    def test_two_updates_of_one_step(self, flow):
        """Both without another result: what is below it goes by the first of
        the three hashes it has had."""
        flow.add("Top")
        flow.add("A", "third", "Top")
        flow.add("B", "two", "Top")
        flow.add("C", "other", "A", "B")
        flow.save(by="0.1.30")
        states = {"Top": "same", "A": "moved", "B": "same", "C": "moved"}
        first = ("third", *MORE), ("two", "a + 1", "1 + a")
        with flow.as_flograph("0.1.31"):
            flow.check(*first)
            assert flow.states() == states
            flow.save_again(*first, adopt=["B"])
        second = dict(version='"1.2"')
        for turn in range(3):
            flow.check(first[0], ("two", "a + 1", "1 + (a)"), **second)
            assert flow.states() == states
            flow.save_again(first[0], ("two", "a + 1", "1 + (a)"), **second,
                            adopt=[] if turn else ["B"])

    @pytest.mark.parametrize("dropped", [False, True])
    def test_two_updates_and_two_branches(self, flow, dropped):
        """Of the two steps C reads, only one was vouched for after C was. One
        that keeps no result may lie in between."""
        flow.add("Top")
        flow.add("A", "third", "Top")
        flow.add("B", "two", "Top")
        if dropped:
            flow.graph.set_drop_output(flow.add("D", "other", "B"), True)
        flow.add("C", "other", "A", "D" if dropped else "B")
        flow.save(by="0.1.30")
        first = ("step", "return made", "return +made"),
        with flow.as_flograph("0.1.31"):
            flow.check(*first)
            assert set(flow.states().values()) == {"same"}
            flow.save_again(*first, adopt=["Top", "A", "B", "C"])
        second = (*first, ("third", *MORE), ("two", "a + 1", "1 + a"))
        for turn in range(3):
            flow.check(*second)
            assert flow.states() == {
                "Top": "same", "A": "moved", "B": "same", "C": "moved"}
            assert flow["C"].because == ["A"]
            flow.save_again(*second, adopt=["B"] if turn == 0 else [])

    def test_every_result_is_from_this_flograph(self, flow):
        """Then there is nothing to compare, and no difference to speak of."""
        flow.add("A")
        flow.save(by=serialization.FLOGRAPH_VERSION)
        report = flow.check()
        assert report.current and not report.complete
        assert report.findings == {} and report.exit_code() == 0
        assert report.stopped == ("Every result in this file is from this "
                                  "flograph already, so there is nothing to "
                                  "compare.")
        assert flow.told[0]["current"] is True
        assert flow.told[-1]["stopped"] == report.stopped
        # but not when the step itself is another one, as in a node pack
        assert not flow.check("step").current
        assert flow["A"].state == "moved"

    def test_a_file_that_does_not_say_which_edition(self, flow):
        """Then it goes by the flograph that saved it, and by whether the
        rest of the same kind is as it was."""
        flow.add("A")
        flow.add("B", "other", "A")
        flow.add("B2", "other", "A", k="2")
        flow.save()
        flow.without_editions()
        flow.edit(lambda nodes, _: nodes["B"]["params"].update(k="99"))
        report = flow.check(("step", "2 * (a", "2* (a"))
        assert flow["B"].kind == "earlier"
        assert flow["B2"].state == "same"
        assert report.updated[0]["steps"] == ["A"]
        assert report.updated[0]["from"] == ""
        assert flow["A"].state == "same"

    def test_a_file_from_before_0_1_31(self, flow):
        """Its results are matched by a hash that left out which input a wire
        goes to. Saved by the real 0.1.30; all of its code is in it."""
        saved = Path(__file__).parent / "data" / "saved_by_0_1_30.flograph"
        report = check(saved, flow.library)
        assert report.saved_by == "0.1.30"
        assert [f.state for f in report.findings.values()] == ["same"] * 4
        assert report.exit_code() == 0

    @pytest.mark.parametrize("how", ["the file", "a step"])
    def test_a_file_saved_by_a_newer_flograph(self, flow, how):
        flow.add("A")
        flow.save(by="99.1.0" if how == "the file" else OLD)
        if how == "a step":
            flow.edit(lambda _, manifest: manifest["nodes"]["A"]["made"]
                      .update(step="1.7"))
        report = flow.check()
        assert report.newer and not report.complete
        assert report.findings == {} and report.exit_code() == 2
        assert report.stopped == (
            f"This flow was saved by a newer flograph"
            f"{' (99.1.0)' if how == 'the file' else ''} than this one "
            f"({serialization.FLOGRAPH_VERSION}), so it can't be checked here.")
        assert flow.told[0]["newer"] is True
        assert flow.told[-1]["complete"] is False

    def test_a_file_without_results(self, flow):
        flow.add("A")
        serialization.save(flow.graph, flow.path)
        report = flow.check()
        assert not report.complete and report.exit_code() == 2
        assert "no results saved" in report.stopped


# --------------------------------------------- the file, while it is looked at

class TestTheFileMeanwhile:
    def three(self, flow):
        flow.add("A")
        flow.add("B", "other", "A")
        flow.add("C", "third", "A")
        flow.save()

    def test_saved_again_as_it_is(self, flow):
        self.three(flow)

        def again(event):
            if event["event"] == "start":
                flow.graph.set_label("A", "Another name")
                flow.save(run=False)
        report = flow.check("step", tell=again)
        assert report.complete and len(report.moved()) == 3

    def test_saved_again_with_other_results(self, flow):
        self.three(flow)

        def again(event):
            if event["event"] == "start":
                flow.graph.set_param("A", "k", "7")
                flow.save()
        report = flow.check("step", tell=again)
        assert not report.complete and "saved again" in report.stopped
        assert report.exit_code() == 2
        assert flow.told[-1] == {"event": "end", "complete": False,
                                 "stopped": report.stopped}

    def test_gone(self, flow):
        self.three(flow)
        report = flow.check("step", tell=lambda event: (
            event["event"] == "start" and flow.path.unlink()))
        assert not report.complete
        assert report.stopped == "The file can't be read any more."

    def test_even_if_nothing_had_to_be_read(self, flow):
        self.three(flow)

        def again(event):
            if event.get("id") == "C":
                flow.graph.set_param("A", "k", "7")
                flow.save()
        assert not flow.check(tell=again).complete

    def test_a_result_that_can_not_be_read(self, flow):
        self.three(flow)
        with zipfile.ZipFile(flow.path) as archive:
            members = {i.filename: archive.read(i) for i in archive.infolist()}
        members["cache/B.pkl"] = b"nothing of the kind"
        with zipfile.ZipFile(flow.path, "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)
        report = flow.check("step")
        assert flow["B"].kind == "unreadable" and flow["C"].state == "moved"
        assert report.complete


# ----------------------------------------------------------------- the limits

class TestLimits:
    def test_quick_leaves_a_slow_step(self, flow):
        flow.add("A")
        flow.add("B", "other", "A")
        flow.save()
        flow.edit(lambda _, manifest: manifest["nodes"]["B"].update(
            wall_time=11))
        flow.check("step", quick=True)
        assert flow["A"].state == "moved"
        assert flow["B"].reason == "is too big to check by itself"
        assert flow["B"].kind == "size"
        flow.check("step")
        assert flow["B"].state == "moved"

    def test_quick_reads_only_so_much(self, flow, monkeypatch):
        flow.add("A")
        flow.save()
        monkeypatch.setattr(check_module, "QUICK_READ", 0)
        flow.check("step", quick=True)
        assert flow["A"].kind == "size"

    def test_quick_ends(self, flow, monkeypatch):
        flow.add("A")
        flow.save()
        # not 0: Windows' clock can stand still for as long as this takes
        monkeypatch.setattr(check_module, "QUICK_S", -1)
        report = flow.check(quick=True)
        assert not report.complete
        assert report.stopped == "It took longer than -1 seconds."
        assert flow.check().complete

    def test_a_step_that_needs_too_much_memory(self, flow, monkeypatch):
        """What is read, what it gives now, and as much for comparing."""
        flow.add("A")
        flow.add("B", "other", "A")
        flow.save()
        flow.edit(lambda _, manifest: manifest["nodes"]["A"].update(
            bytes=2 * 2 ** 30))
        monkeypatch.setattr(check_module, "read_memory",
                            lambda: (0, 0, 8 * 2 ** 30))
        flow.check("step")
        assert flow["A"].kind == "size"
        assert flow["A"].reason.startswith("needs about 6 GB of memory")
        assert flow["B"].kind == "below"


# ------------------------------------------------------- what leaves the check

def test_no_secret_gets_out(flow, tmp_path):
    """Not in a name, a value, an error, or the path of what is written."""
    secret = "sk-live-9Fq2LmZ7xWv4Rt8"
    fails = STEP.replace("return made", f"return '{secret}' if a > 9 else str(made)")
    flow.add("Key", "flograph.connect.http_request",
             auth_pass=secret)
    flow.graph.set_active("Key", False)
    flow.add("A")
    flow.add("B", "third", "A")
    flow.graph.set_label("B", f"uses {secret}")
    flow.add("C", "other", "A")
    flow.add("Text", OWN, "A", code=fails)
    flow.add("Write", WRITE, "Text", path=str(tmp_path / f"{secret}.txt"))
    flow.save()
    flow.check("step", ("third", "return made",
                        f"raise ValueError('{secret} was refused')"),
               ("other", "return made", f"return '{secret}'"), own_code=True)
    told = json.dumps([{k: v for k, v in e.items() if k not in ("id", "because")}
                       for e in flow.told])
    assert flow["C"].state == "moved" and flow["Write"].state != "same"
    assert "was refused" in told and secret not in told
    # and not the half of it that is left when a long text is cut short
    long = f"return '{'x' * 25} {secret} {'y' * 90}'"
    flow.check(("step", "return made", long))
    assert flow["A"].state == "moved"
    assert secret[:8] not in json.dumps([
        {k: v for k, v in e.items() if k != "id"} for e in flow.told])


@pytest.mark.parametrize("secret", ["ab\\cd9Zk2QpRt", "pw9Zq\nLmZ7xWv4Rt8k"])
def test_a_secret_that_is_spelt_another_way(flow, secret):
    """In a list and in an error message Python writes a backslash twice, and
    a text on one line has no line break in it."""
    flow.add("Key", "flograph.connect.http_request", auth_pass=secret)
    flow.graph.set_active("Key", False)
    flow.add("A")
    flow.add("B", "third")
    flow.add("C", "other")
    flow.save()
    flow.check(("step", "return made", f"return [{secret!r}]"),
               ("third", "return made", f"return {secret + '_'!r}"),
               ("other", "return made", f"raise ValueError([{secret!r}])"))
    assert [flow[n].state for n in "ABC"] == ["moved", "moved", "stops"]
    told = json.dumps([{k: v for k, v in e.items() if k != "id"}
                       for e in flow.told])
    assert "<hidden" in told
    assert "9Zk2QpRt" not in told and "LmZ7xWv4Rt8k" not in told


@pytest.mark.parametrize("dropped", [False, True])
def test_what_a_step_reads_is_not_left_behind_in_memory(
        flow, monkeypatch, dropped):
    """A new value goes as soon as there is nothing left to read it."""
    flow.add("0")
    for i in range(1, 30):
        flow.add(str(i), "other", str(i - 1), k="0")
        flow.graph.set_drop_output(str(i), dropped and i % 5 != 4)
    flow.save()
    most = 0
    real = check_module._Walk._outputs

    def watched(self, n, now):
        nonlocal most
        most = max(most, len(self.new))
        return real(self, n, now)
    monkeypatch.setattr(check_module._Walk, "_outputs", watched)
    flow.check("step")
    assert flow["29"].state == "moved" and most <= 2


# --------------------------------------------------- which steps may run at all

def awkward():
    """Ties, gaps, numbers held as text, row numbers that repeat, and cells
    of every kind in one column."""
    return pd.DataFrame({
        "who": ["b", "a", "b", None, "a", "c", "c", "a"],
        "where": ["Wales", "London", "London", "Wales", "Scotland",
                  "Scotland", "Wales", "London"],
        "period": ["1", "1", "2", "2", "2", "1", "2", "1"],
        "when": pd.to_datetime([
            "2024-01-31", "2024-01-31", None, "2024-02-29", "2023-12-31",
            "2024-03-01", "2024-03-01", "2024-02-01"]),
        "amount": [1.1, 2.2, 2.2, float("nan"), -0.0, 1e17, 3.3, 0.1],
        "count": [3, 1, 1, 2, 2, 5, 4, 1],
        "text": ["1,000", "2", " 3", "", "x", "4", None, "5"],
        "mixed": [1, "1", 2.5, None, "a", True, 3, "z"],
    }, index=[0, 1, 1, 2, 3, 4, 5, 5])


def tidy():
    """For the steps that will not have any of that."""
    return pd.DataFrame({
        "who": list("bacdef"), "period": [1, 1, 1, 2, 2, 2],
        "where": ["London", "Scotland", "Wales", "North East", "South West",
                  "Yorkshire"],
        "when": pd.date_range("2024-01-31", periods=6, freq="17D"),
        "amount": [1.1, 2.2, 2.2, 0.1, -3.0, 7.7], "count": [3, 1, 1, 2, 2, 5]})


def no_period():
    """For the one that has a column of that name itself."""
    return tidy().drop(columns="period")


#: What to fill into a setting that wants a column, going by its name.
COLUMN_FOR = [("date", "when"), ("start", "when"), ("finish", "when"),
              ("order", "when"), ("period", "period"), ("value", "amount"),
              ("measure", "amount"), ("feature", "amount"),
              ("target", "count"), ("columns", "amount, count")]
MODEL = {"target_column": "count", "feature_columns": "amount"}
SETTINGS = {
    "ml.cross_validation": MODEL,
    "ml.train_model": MODEL,
    "transform.asof_join": {"left_on": "when", "right_on": "when"},
    "transform.complete_date_range": {"date_column": "when",
                                      "group_by": "who"},
    "transform.conditional_column": {"rules": "amount > 2 => big"},
    "transform.crosstab": {"rows": "who", "cols": "where"},
    "transform.data_quality_gate": {"rules": "amount not_null"},
    "transform.date_arithmetic": {"start_column": "when",
                                  "end_date": "2024-06-01"},
    "transform.date_part": {"column": "when"},
    "transform.diff_tables": {"keys": "who"},
    "transform.expression": {"expressions": "twice = amount * 2"},
    "transform.numeric_binning": {"column": "amount"},
    "transform.period_comparison": {"date_column": "when",
                                    "measure": "amount"},
    "transform.pivot": {"index": "who", "columns": "where",
                        "values": "amount"},
    "transform.rename_columns": {"mapping": "who = name"},
    "transform.replace_values": {"columns": "who", "pairs": "a = z"},
    "viz.card": {"column": "amount"},
    "viz.chart_per_value": {"split_by": "where", "x": "who", "y": "amount"},
    "viz.chart_per_value_plotly": {"split_by": "where", "x": "who",
                                   "y": "amount"},
    "viz.gantt": {"task": "who", "start": "when", "duration": "count"},
    "viz.sparkline_card": {"column": "amount"},
    "viz.tile_map": {"region_column": "where", "value_column": "amount"},
}


def a_model():
    pytest.importorskip("sklearn")
    from sklearn.linear_model import LinearRegression
    return LinearRegression().fit(tidy()[["amount"]], tidy()["count"])


#: What an input takes that is no table.
WIRED = {
    "ml.predict": {"model": a_model},
    "transform.apply_filters": {"filters": list},
    "viz.goal_card": {"value": lambda: 0.1 + 0.2},
    "viz.status_light": {"value": lambda: 0.1 + 0.2},
}


class TestWhichStepsRun:
    @pytest.fixture(scope="class")
    def builtins(self):
        registry = NodeRegistry()
        registry.load_builtins()
        return {spec.type_id: spec for spec in registry.all()}

    def test_every_built_in_step_has_been_looked_at(self, builtins):
        """A new one fails here until its script has been read, and it is put
        in one of the lists in engine/check_steps.py. In RUNS only if it works
        on what it is given and nothing else, gives the same answer each time,
        and leaves nothing behind."""
        unknown = [
            type_id for type_id, spec in builtins.items()
            if "does not know" in str(check_steps.left_out(
                NodeInstance.create(spec), {}))]
        assert unknown == []

    def test_the_lists_name_real_steps_once(self, builtins):
        lists = [check_steps.RUNS, check_steps.HANDS_ON, check_steps._WRITES,
                 check_steps._ASKS, check_steps._READS,
                 check_steps._WEB_LIBRARY, check_steps._OWN_CODE]
        named = [n for some in lists for n in some if ".test." not in n]
        assert len(named) == len(set(named))
        assert set(named) <= set(builtins)

    def test_what_runs_has_no_file_to_open_or_write(self, builtins):
        """Whatever else is wrong with the list, not that."""
        for type_id in check_steps.RUNS & set(builtins):
            if type_id == "flograph.viz.markdown_wiki":
                continue        # its card reads the folder, its run() nothing
            spec = builtins[type_id]
            kinds = {p.type for p in spec.params}
            assert not kinds & {"file_open", "folder_open", "file_save"}, type_id
            assert not spec.always_run, type_id
            assert "import subprocess" not in spec.source
            assert "requests" not in spec.source, type_id

    @pytest.mark.parametrize("type_id", sorted(check_steps.RUNS))
    def test_the_same_answer_twice(self, builtins, type_id):
        """What a list of names can't promise: the same input, the same
        answer. If not, every update would seem to change its result."""
        spec = builtins[type_id]
        name = type_id.split(".", 1)[1]
        node = NodeInstance.create(spec)
        guessed = {p.name: next(
            (column for word, column in COLUMN_FOR if word in p.name), "who")
            for p in spec.params if p.type == "columns"}
        settings = ([SETTINGS[name]] if name in SETTINGS else [{}, guessed])

        def once(table, some):
            given = {}
            for port in spec.inputs:
                wanted = port.type.name == "DATAFRAME" or (
                    port.type.name == "ANY" and not port.optional)
                given[port.name] = table() if wanted else None
            given.update({port: make() for port, make
                          in WIRED.get(name, {}).items()})
            got = {}
            signals = WorkerSignals()
            signals.finished.connect(lambda _n, out, _s: got.update(out=out))
            signals.failed.connect(lambda _n, err: got.update(err=err.message))
            NodeRunnable("n", spec.source, {**node.params, **some}, given,
                         list(spec.outputs), CancellationToken(),
                         signals).run()
            return got

        for table in (awkward, tidy, no_period):
            for some in settings:
                first = once(table, some)
                if "out" in first:
                    second = once(table, some)
                    found = check_module._compare(first["out"], second["out"])
                    assert {port: d.words for port, d in found.items()
                            if not d.strict} == {}
                    return
        if "ModuleNotFoundError" in first["err"]:
            pytest.skip(first["err"])
        # stored files, which only the window can put into a flow
        assert name in ("io.read_managed_file", "transform.lookup_chooser"), (
            f"nothing here makes it run: {first['err']}")

    @pytest.mark.parametrize("kind, params, why", [
        ("transform.row_sampling", {"mode": "random", "seed": 0},
         "takes other rows at random each time"),
        ("transform.row_sampling", {"mode": "random", "seed": 4}, None),
        ("transform.row_sampling", {"mode": "head"}, None),
        ("transform.filter_rows", {"query": "price > 3"}, None),
        ("transform.filter_rows", {"query": "price > @limit"},
         "runs your own code"),
        ("transform.filter_rows", {"query": "a > 1\nb > 2"},
         "runs your own code"),
        ("transform.filter_rows", {"query": "email == 'ann@example.com'"},
         None),
        ("transform.expression", {"expressions": "a = b.to_csv('x.csv')"},
         "runs your own code"),
        ("transform.expression", {
            "expressions": "# to_csv is not for here\na = b * 1.5\nc = a"},
         None),
        ("transform.expression", {"expressions": "b.to_csv = 1"}, None),
        ("viz.image", {"path": "data:image/png;base64,AAAA"}, None),
        ("viz.image", {"path": "C:/pictures/logo.png"}, "reads a file"),
        ("io.read_csv", {}, "reads a file"),
        ("io.save_report", {}, "writes or sends something outside flograph"),
        ("automation.notify", {}, "writes or sends something outside flograph"),
        ("connect.sql_query", {}, "asks a service or a database"),
        ("scripting.python_script", {}, "runs your own code"),
        ("viz.mermaid", {}, "needs a web library to draw"),
        ("util.as_of_stamp", {}, "gives the time it ran"),
        ("transform.missing_values", {"strategy": "median"}, None),
        # it calls what that says, in a file somebody has altered
        ("transform.missing_values", {"strategy": "to_clipboard"},
         "has a setting that is none of its choices"),
    ])
    def test_why_a_step_does_not_run(self, builtins, kind, params, why):
        node = NodeInstance.create(builtins[f"flograph.{kind}"])
        reason = check_steps.left_out(node, {**node.params, **params})
        assert (reason and reason[1]) == why

    @pytest.mark.parametrize("formula", [
        "amount * 2", "price * (1 + `VAT rate`) - 0.5", 'a == "it\'s"',
        "(amount - amount.mean()) / amount.std()", "round(amount, 2)",
        "name.str.upper().str.strip()", "`first name` + ' ' + `last name`",
        "when.dt.year == 2024 and region in ['North', 'South']",
        "amount.fillna(0).clip(0, 100)", "price.astype('int')",
        "mail.str.contains('@example.com')", "price >= 1.5e3 or price < .5",
        "note != 'see C:/data.to_csv(x)'", "sku.str[0] == 'A'",
        "amount.cumsum() / amount.sum()", "amount.shift(1).isna()",
    ])
    def test_a_formula_like_any_other_runs(self, formula):
        assert not check_steps._is_code(formula)

    @pytest.mark.parametrize("formula", [
        "amount.to_csv('x.csv')", "amount . to_csv('x.csv')",
        "amount.\tto_csv('x.csv')", "amount.`to_csv`('x.csv')",
        "amount.to_`csv`('x.csv')", "amount.to_\uff43sv('x.csv')",
        "amount.map(print)", "amount.apply('sum')", "amount.pipe(len)",
        "amount.agg('to_csv')", "amount.transform('to_csv')",
        "amount.values.tofile('x')", "amount.array.tolist()",
        "@pd.read_csv('x.csv')", "__pd_eval_local_x",
        "`__pd_eval_local_x`", "amount.__class__",
        "when.dt.tz_localize('dateutil///server/share')",
        "amount.astype('datetime64[ns, dateutil///server/share]')",
        "amount.astype(kind)", "f'{amount.to_csv()}'", "amount[0:1]",
        "'''a'b''' + amount",
        # what pandas makes of a backtick within a text is no longer the text
        """x[y("a", "`", '`', amount)]""", "'\\x60'", "'\\140'",
        "'\\u0060'", "'\\N{GRAVE ACCENT}'",
    ])
    def test_a_formula_that_may_get_out_is_own_code(self, formula):
        """pandas runs what a formula names on a column, by whatever name."""
        assert check_steps._is_code(formula)

    def test_a_formula_that_may_write_is_never_run(self, builtins):
        node = NodeInstance.create(builtins["flograph.transform.expression"])
        for text, writes in (("a = b.to_csv('x.csv')", True),
                             ("a = b.`to_`csv('x.csv')", True),
                             ("a = b.map({1: 2})", False)):
            assert check_steps.may_write(node, {"expressions": text}) is writes

    def test_what_built_in_steps_send_is_seen_in_a_copy_of_them(self, builtins):
        """And no other step's code looks like it."""
        sends = {type_id.removeprefix("flograph.") for type_id, spec
                 in builtins.items()
                 if check_steps.may_send(NodeInstance.create(spec))}
        assert {"automation.notify", "connect.sql_write",
                "io.write_sqlite"} <= sends
        assert not sends & {name.removeprefix("flograph.")
                            for name in check_steps.RUNS}

    @pytest.mark.parametrize("newline", [False, True])
    @pytest.mark.parametrize("type_id", sorted(check_steps.HANDS_ON))
    def test_what_a_writer_hands_on_is_what_it_gives(
            self, builtins, tmp_path, type_id, newline):
        """Their answer is taken to be their input. So it had better be."""
        if type_id == "flograph.connect.dataiku_upload":
            assert "return table" in builtins[type_id].source
            return              # there is no server here to give it to
        node = NodeInstance.create(builtins[type_id])
        value = ("two lines\nof text\n\n" if type_id.endswith("write_text")
                 else tidy())
        ending = "xlsx" if type_id.endswith("excel") else "out"
        params = {**node.params, "path": str(tmp_path / f"file.{ending}"),
                  "table": "sales", "newline_at_end": newline,
                  "url": f"sqlite:///{(tmp_path / 'db').as_posix()}"}
        space = {"__name__": "step"}
        exec(node.source, space)
        try:
            gave = space["run"](FakeContext(params), value)
        except ImportError as exc:
            pytest.skip(str(exc))
        if isinstance(gave, dict):
            [gave] = gave.values()
        expected = check_steps.handed_on(node, params, value)
        assert gave.equals(expected) if type(gave) is pd.DataFrame else (
            gave == expected)
        assert list(tmp_path.iterdir())     # it did write
