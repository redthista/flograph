"""`flograph run` holds back what the app holds back (flograph issue #145):
frames and nodes that are switched off, and what is frozen or runs only when
asked, which is served from its saved result. And what a captured Flow Output
says about the files behind it (#144).

The runs are subprocesses, as in test_cli.py. The app's side is an engine set
up the way the window sets one up when it opens a file.
"""
import json
import pickle
import re
import subprocess
import sys
import time
import zipfile

import pytest
from PySide6.QtCore import QSettings

from flograph.core import Frame, Graph, NodeRegistry, serialization
from flograph.core.drop_output import settled_on_open
from flograph.engine import ExecutionEngine, cache_persistence, headless
from flograph.engine.headless import frame_members

# Every node here says what it made, so a run shows which ones ran.
SOURCE = """
NODE = {"label": "Source", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("out", "any")]}
PARAMS = [{"name": "n", "type": "int", "default": 1},
          {"name": "path", "type": "file_open", "default": ""},
          {"name": "text", "type": "string", "default": ""},
          {"name": "always_run", "type": "bool", "default": False}]
def run(ctx):
    made = ctx.params["n"]
    if ctx.params["path"]:
        with open(ctx.params["path"]) as stream:
            made = int(stream.read())
    if ctx.params["text"]:
        made = int(ctx.params["text"])
    ctx.log(f"made {made}")
    return {"out": made}
"""

STEP = """
NODE = {"label": "Step", "category": "Test", "version": "1.0",
        "inputs": [("value", "any")], "outputs": [("out", "any")]}
PARAMS = [{"name": "n", "type": "int", "default": 1}]
def run(ctx, value):
    made = value * 10 + ctx.params["n"]
    ctx.log(f"made {made}")
    return {"out": made}
"""

BOOM = """
NODE = {"label": "Boom", "category": "Test", "version": "1.0",
        "inputs": [("value", "any")], "outputs": [("out", "any")]}
def run(ctx, value):
    raise RuntimeError("deliberate failure")
"""


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


class Outcome:
    """What one `flograph run` did."""

    def __init__(self, process):
        self.code = process.returncode
        self.err = process.stderr
        #: {label: what it made}, for the steps that ran
        self.made = {label: int(value) for label, value in
                     re.findall(r"^\[(.+?)\] made (\d+)$", process.stdout, re.M)}
        self.summary = self.err.strip().splitlines()[-1]


class Flow:
    def __init__(self, qtbot, registry, tmp_path):
        self.qtbot, self.registry = qtbot, registry
        self.graph = Graph()
        self.path = tmp_path / "flow.flograph"
        self.captured = tmp_path / "answer.pickle"

    def add(self, label, above=None, script=None, **params):
        node = self.graph.add_node(
            self.registry.instantiate("flograph.scripting.python_script"))
        self.graph.set_code(node.id, script or (STEP if above else SOURCE))
        self.graph.set_label(node.id, label)
        for name, value in params.items():
            self.graph.set_param(node.id, name, value)
        if above is not None:
            self.graph.connect(above.id, "out", node.id, "value")
        return node

    def frame(self, title, *nodes, **flags):
        frame = self.graph.add_frame(Frame(id=title, title=title, **flags))
        self.graph.frame_holds[frame.id] = [node.id for node in nodes]
        return frame

    def answer(self, above):
        node = self.graph.add_node(
            self.registry.instantiate("flograph.scripting.flow_output"))
        self.graph.set_param(node.id, "name", "answer")
        self.graph.connect(above.id, "out", node.id, "value")
        return node

    def _finish(self, engine):
        engine.run_all()
        self.qtbot.waitUntil(lambda: not engine.active, timeout=20000)

    def run(self):
        """Run it here, and keep the results for the save."""
        self.engine = ExecutionEngine(self.graph)
        self._finish(self.engine)

    def save(self, change=lambda plan: None, without=None):
        """`without` is a step whose result doesn't go into the file."""
        plan = cache_persistence.plan_project_save(
            self.graph, self.engine.cache, self.engine.history)
        change(plan)
        if without is not None:
            plan.blobs[:] = [b for b in plan.blobs if b[0] != without.id]
        cache_persistence.write_project(self.path, plan)

    def app(self):
        """Open the file as the window does and press Run: `({label: value},
        the labels that ran)`."""
        graph = serialization.load(self.path, self.registry)
        engine = ExecutionEngine(graph)
        engine.frame_membership = lambda: graph.frame_holds
        registered = cache_persistence.register_cache(
            graph, engine.cache, self.path)
        for node_id in registered:
            if node_id not in engine.cache.behind:
                graph.mark_clean(node_id)
        for node_id in settled_on_open(graph, registered):
            graph.mark_clean(node_id)
            graph.set_released(node_id, True)
        for record in cache_persistence.load_run_history(self.path):
            engine.history.add(record)
        ran = []
        engine.node_started.connect(lambda n, *_: ran.append(graph.nodes[n].label))
        self._finish(engine)
        return ({node.label: engine.cache.outputs_for(n)["out"]
                 for n, node in graph.nodes.items() if engine.cache.has(n)
                 and "out" in engine.cache.outputs_for(n)}, set(ran))

    def headless(self, *args):
        return Outcome(subprocess.run(
            [sys.executable, "-m", "flograph", "run", str(self.path), *args],
            capture_output=True, text=True, timeout=120))

    def capture(self, *args):
        self.captured.unlink(missing_ok=True)
        outcome = self.headless("--capture-output", "answer", "--capture-file",
                                str(self.captured), *args)
        outcome.value = (pickle.loads(self.captured.read_bytes())
                         if self.captured.exists() else None)
        reads = self.captured.with_name(self.captured.name + ".reads")
        outcome.reads = (json.loads(reads.read_text(encoding="utf-8"))["reads"]
                         if reads.is_file() else None)
        return outcome


@pytest.fixture
def flow(qtbot, registry, tmp_path, monkeypatch):
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    return Flow(qtbot, registry, tmp_path)


def rewrite(path, text):
    """Replace a source file, a moment later than it was."""
    time.sleep(0.02)
    path.write_text(text)


def edit(path, change):
    """Change a saved project the way a script would: `change(graph)`."""
    with zipfile.ZipFile(path) as archive:
        members = {info.filename: archive.read(info)
                   for info in archive.infolist()}
    data = json.loads(members["project.json"])
    change(data["graph"])
    members["project.json"] = json.dumps(data).encode("utf-8")
    with zipfile.ZipFile(path, "w") as archive:
        for name, blob in members.items():
            archive.writestr(name, blob)


def spoil(path, node_id):
    """Damage the one saved result of `node_id` inside the project."""
    with zipfile.ZipFile(path) as archive:
        members = {info.filename: archive.read(info)
                   for info in archive.infolist()}
    manifest = json.loads(members["cache/manifest.json"])
    member = next(name for name in members if name.startswith("cache/")
                  and node_id in name)
    assert node_id in json.dumps(manifest)
    members[member] = b"not a saved result"
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)


class TestTheSameStepsAsTheApp:
    def test_one_flow_with_every_kind_of_hold(self, qtbot, registry, flow,
                                              monkeypatch, tmp_path):
        """Saved by the window, then run by the app and by `flograph run`."""
        from flograph.ui import mainwindow
        from flograph.ui.commands import SetFrameFlagCommand

        monkeypatch.setattr(
            mainwindow, "QSettings",
            lambda *a, **k: QSettings(str(tmp_path / "s.ini"),
                                      QSettings.IniFormat))
        window = mainwindow.MainWindow(registry)
        window.confirm_close = False
        qtbot.addWidget(window)
        flow.graph, flow.engine = window.graph, window.engine
        kinds = ["free", "frame off", "frame held", "off", "held",
                 "held unsaved", "frozen"]
        tops, belows = {}, {}
        for column, kind in enumerate(kinds):
            tops[kind] = flow.add(kind)
            belows[kind] = flow.add(kind + " below", tops[kind])
            window.graph.move_node(tops[kind].id, (column * 600, 0))
            window.graph.move_node(belows[kind].id, (column * 600, 900))
        for kind in ("frame off", "frame held"):
            x, y = tops[kind].pos
            window.graph.add_frame(
                Frame(id=kind, title=kind, rect=(x - 60, y - 80, 440, 440)))
        flow._finish(window.engine)
        window.undo_stack.push(SetFrameFlagCommand(
            window.graph, "frame off", "active", False, "off"))
        window.undo_stack.push(SetFrameFlagCommand(
            window.graph, "frame held", "manual", True, "held"))
        window.graph.set_active(tops["off"].id, False)
        window.graph.set_manual(tops["held"].id, True)
        window.graph.set_manual(tops["held unsaved"].id, True)
        window.graph.set_param(tops["held unsaved"].id, "n", 2)
        window.graph.set_frozen(tops["frozen"].id, True)
        window.graph.set_param(tops["free"].id, "n", 5)
        for node in belows.values():
            window.graph.set_param(node.id, "n", 7)
        window._project_path = str(flow.path)
        assert window._save()
        qtbot.waitUntil(lambda: window._cache_save_signals is None,
                        timeout=20000)

        frames = {entry["id"]: entry for entry in json.loads(
            zipfile.ZipFile(flow.path).read("project.json"))["graph"]["frames"]}
        assert frames["frame off"]["holds"] == [tops["frame off"].id]
        assert frames["frame held"]["holds"] == [tops["frame held"].id]

        values, ran = flow.app()
        outcome = flow.headless()
        assert outcome.code == 0, outcome.err
        assert set(outcome.made) == ran == {
            "free", "free below", "frame held below", "held below",
            "frozen below"}
        assert outcome.made == {label: values[label] for label in ran}
        assert outcome.made["free below"] == 57
        assert outcome.made["frozen below"] == 17
        assert ("[held unsaved] runs only when asked, and it has no saved "
                "result to use, so it and the 1 node below it are left out"
                ) in outcome.err
        assert outcome.summary == (
            "5/14 nodes completed, 3 served from their saved results, "
            "6 left out")

    def test_a_frame_that_waits_is_named(self, flow):
        first = flow.add("first")
        second = flow.add("second", first)
        flow.add("third", second)
        flow.frame("Slow part", first, second, manual=True)
        flow.engine = ExecutionEngine(flow.graph)
        flow.save()
        outcome = flow.headless()
        assert outcome.code == 0 and outcome.made == {}
        assert ('[first] is in the frame "Slow part", which runs only when '
                "asked, and it has no saved result to use, so it and the 2 "
                "nodes below it are left out") in outcome.err
        assert "[second]" not in outcome.err
        assert outcome.summary == "0/3 nodes completed, 3 left out"

    @pytest.mark.parametrize("pinned", ["frame", "frozen"])
    def test_a_result_further_down_is_enough(self, flow, pinned):
        """The first step of a held frame reads a password, say, so its
        result is never saved. The last one's is, and the report needs no
        more."""
        query = flow.add("query", n=3)
        tidy = flow.add("tidy", query)
        report = flow.add("report", tidy)
        flow.add("aside", query)
        flow.run()
        if pinned == "frame":
            flow.frame("Load", query, tidy, manual=True)
        else:
            flow.graph.set_manual(query.id, True)
            flow.graph.set_frozen(tidy.id, True)
        flow.graph.set_param(report.id, "n", 9)
        flow.save(without=query)
        values, ran = flow.app()
        outcome = flow.headless()
        assert outcome.made == {"report": 319} and ran == {"report"}
        assert values["report"] == 319
        assert ("so it and 1 of the 3 nodes below it are left out"
                in outcome.err)
        assert outcome.summary == (
            "1/4 nodes completed, 1 served from its saved result, 2 left out")

    def test_a_frozen_step_with_no_saved_result_runs_once(self, flow):
        flow.add("below", flow.add("frozen"))
        flow.graph.set_frozen(next(iter(flow.graph.nodes)), True)
        flow.engine = ExecutionEngine(flow.graph)
        flow.save()
        outcome = flow.headless()
        assert outcome.made == {"frozen": 1, "below": 11}
        assert outcome.summary == "2/2 nodes completed"

    def test_a_frozen_step_keeps_its_answer_when_something_above_moves(
            self, flow):
        source = flow.add("source")
        frozen = flow.add("frozen", source)
        flow.add("below", frozen)
        flow.run()
        flow.graph.set_frozen(frozen.id, True, cache_persistence
                              .freeze_fingerprint(flow.graph, frozen.id))
        flow.graph.set_param(source.id, "n", 4)
        flow.save()
        values, _ran = flow.app()
        outcome = flow.headless()
        assert outcome.made == {"source": 4, "below": 111}
        assert values["below"] == 111
        assert "[frozen] is frozen, so its saved result is used" in outcome.err

    def test_everything_waits(self, flow):
        held = flow.add("held")
        flow.run()
        flow.graph.set_manual(held.id, True)
        flow.save()
        outcome = flow.headless()
        assert outcome.code == 0
        assert outcome.summary == (
            "0/1 nodes completed, 1 served from its saved result")

    def test_a_bypassed_step_counts_as_run(self, flow):
        middle = flow.add("middle", flow.add("source"))
        flow.add("below", middle)
        middle.bypassed = True
        flow.engine = ExecutionEngine(flow.graph)
        flow.save()
        outcome = flow.headless()
        assert outcome.made == {"source": 1, "below": 11}
        assert outcome.summary == "3/3 nodes completed"

    def test_a_failure_accounts_for_what_it_stopped(self, flow):
        boom = flow.add("boom", flow.add("source"), BOOM)
        flow.add("last", flow.add("next", boom))
        flow.graph.set_active(flow.add("off").id, False)
        flow.engine = ExecutionEngine(flow.graph)
        flow.save()
        outcome = flow.headless()
        assert outcome.code == 1
        assert outcome.summary == (
            "1/5 nodes completed, 1 left out, 1 failed, 2 not reached")


class TestAStepThatRunsOnlyWhenAsked:
    """Its last result is used for as long as the flow above it is as it was,
    newer data or not. Every case is held against what the app does."""

    def _chain(self, flow, **params):
        source = flow.add("source", **params)
        held = flow.add("held", source)
        flow.add("below", held)
        return source, held

    def _both(self, flow, *args):
        outcome = flow.headless(*args)
        assert outcome.code == 0, outcome.err
        return outcome

    def test_a_changed_variable(self, flow):
        variables = flow.graph.add_node(
            flow.registry.instantiate("flograph.util.variables"))
        flow.graph.set_param(variables.id, "assignments", "size = 3")
        _source, held = self._chain(flow, text="${size}")
        flow.run()
        flow.graph.set_manual(held.id, True)
        flow.save()
        # as saved: the held result stands
        outcome = self._both(flow)
        assert outcome.made == {"source": 3, "below": 311}
        assert flow.app()[0]["below"] == 311
        # and with another value it is not the answer any more
        outcome = self._both(flow, "--var", "size=8")
        assert outcome.made == {"source": 8}
        assert ("[held] runs only when asked, and its settings, or something "
                "above it, have changed since its result was saved, so it and "
                "the 1 node below it are left out") in outcome.err
        assert outcome.summary == "2/4 nodes completed, 2 left out"

    def test_a_variable_given_the_value_it_has(self, flow):
        """Nothing has changed, so nothing saved is out of date: comments and
        spacing in the Variables text are not touched."""
        variables = flow.graph.add_node(
            flow.registry.instantiate("flograph.util.variables"))
        flow.graph.set_param(variables.id, "assignments",
                             "# tonight\nsize=3\n\nyear = 2026")
        slider = flow.graph.add_node(
            flow.registry.instantiate("flograph.input.slider"))
        flow.graph.set_param(slider.id, "variable", "level")
        source, held = self._chain(flow, text="${size}")
        flow.run()
        flow.graph.set_manual(held.id, True)
        flow.save()
        level = slider.params["value"]
        for args in (("size=3",), ("year=2026",), (f"level={level}",)):
            outcome = self._both(flow, *(f"--var={arg}" for arg in args))
            assert outcome.made == {"source": 3, "below": 311}, args

    def test_a_result_that_was_out_of_date_when_it_was_saved(self, flow,
                                                             tmp_path):
        numbers = tmp_path / "n.txt"
        numbers.write_text("3")
        _source, held = self._chain(flow, path=str(numbers))
        flow.run()
        flow.graph.set_manual(held.id, True)
        rewrite(numbers, "300")
        flow._finish(flow.engine)
        assert held.dirty
        flow.save()
        values, _ran = flow.app()
        outcome = self._both(flow)
        assert outcome.made == {"source": 300, "below": 311}
        assert values["below"] == 311
        assert ("[held] runs only when asked, so its saved result is used "
                "although its settings, or something above it, have changed "
                "since") in outcome.err

    @pytest.mark.parametrize("between", [None, "frozen"])
    def test_a_file_that_changed_above_it(self, flow, tmp_path, between):
        numbers = tmp_path / "n.txt"
        numbers.write_text("3")
        above = flow.add("source", path=str(numbers))
        if between:
            above = flow.add(between, above)
        held = flow.add("held", above)
        flow.add("below", held)
        flow.run()
        if between:
            flow.graph.set_frozen(above.id, True)
        flow.graph.set_manual(held.id, True)
        flow.save()
        rewrite(numbers, "300")
        values, _ran = flow.app()
        outcome = self._both(flow)
        assert values["source"] == 300
        assert outcome.made == {"source": 300, "below": values["below"]}
        assert values["below"] == (3111 if between else 311)

    def test_a_step_above_that_runs_every_time(self, flow):
        _source, held = self._chain(flow, always_run=True)
        flow.run()
        flow.graph.set_manual(held.id, True)
        flow.save()
        values, _ran = flow.app()
        outcome = self._both(flow)
        assert outcome.made == {"source": 1, "below": 111}
        assert values["below"] == 111

    @pytest.mark.parametrize("off", [False, True])
    def test_a_step_above_whose_result_was_never_saved(self, flow, off):
        source, held = self._chain(flow)
        flow.run()
        flow.graph.set_manual(held.id, True)
        flow.graph.set_active(source.id, not off)
        flow.save(without=source)
        values, ran = flow.app()
        outcome = self._both(flow)
        assert outcome.made == ({} if off else {"source": 1, "below": 111})
        assert ran <= set(outcome.made)
        assert values["held"] == 11

    @pytest.mark.parametrize("frozen", [False, True])
    def test_a_damaged_result(self, flow, frozen):
        _source, kept = self._chain(flow)
        flow.run()
        if frozen:
            flow.graph.set_frozen(kept.id, True)
        else:
            flow.graph.set_manual(kept.id, True)
        flow.save()
        spoil(flow.path, kept.id)
        outcome = self._both(flow)
        if frozen:
            assert outcome.made == {"source": 1, "held": 11, "below": 111}
        else:
            assert outcome.made == {"source": 1}
            assert "its saved result can't be read" in outcome.err

    def test_a_result_that_is_another_steps_own(self, flow):
        """A step that hands on what it was given shares one saved result
        with the step above. Serving it must not serve that one as well."""
        source = flow.add("source")
        passed = flow.add("passed", source, STEP.replace(
            'value * 10 + ctx.params["n"]', "value"))
        flow.add("below", passed)
        flow.run()
        flow.graph.set_manual(passed.id, True)
        flow.save()
        outcome = self._both(flow)
        assert outcome.made == {"source": 1, "below": 11}
        assert outcome.summary == (
            "2/3 nodes completed, 1 served from its saved result")


class TestAVariableItCannotSet:
    """--var on a step that will not run changes nothing, so the run would
    answer for the old value and look as if it had worked."""

    def _flow(self, flow):
        variables = flow.graph.add_node(
            flow.registry.instantiate("flograph.util.variables"))
        flow.graph.set_param(variables.id, "assignments", "size = 3")
        flow.answer(flow.add("source", text="${size}"))
        return variables

    @pytest.mark.parametrize("state, why", [
        ("frozen", "is frozen"),
        ("held", "runs only when asked"),
        ("off", "is switched off"),
        ("frame held", 'is in the frame "Settings", which runs only when '
                       "asked"),
        ("frame off", 'is in the frame "Settings", which is switched off'),
        ("after", "comes after [gate], which is switched off"),
    ])
    def test_it_says_which_and_stops(self, flow, state, why):
        variables = self._flow(flow)
        flow.run()
        if state == "frozen":
            flow.graph.set_frozen(variables.id, True)
        elif state == "held":
            flow.graph.set_manual(variables.id, True)
        elif state == "off":
            flow.graph.set_active(variables.id, False)
        elif state == "after":
            gate = flow.add("gate")
            flow.graph.connect(gate.id, "flow", variables.id, "flow")
            flow.graph.set_active(gate.id, False)
        else:
            flow.frame("Settings", variables, manual=state == "frame held",
                       active=state != "frame off")
        flow.save()
        for run in (flow.headless, flow.capture):
            outcome = run("--var", "size=8")
            assert outcome.code == 2 and outcome.made == {}
            assert (f"The variable size can't be set: [Variables] {why}."
                    ) in outcome.err
            assert outcome.summary == "Nothing was run."

    def test_a_frozen_step_with_nothing_to_serve_takes_it(self, flow):
        variables = self._flow(flow)
        flow.graph.set_frozen(variables.id, True)
        flow.engine = ExecutionEngine(flow.graph)
        flow.save()
        outcome = flow.headless("--var", "size=8")
        assert outcome.code == 0 and outcome.made == {"source": 8}

    def test_the_value_a_pinned_step_answers_with_is_fine(self, flow):
        variables = self._flow(flow)
        flow.run()
        flow.graph.set_frozen(variables.id, True, cache_persistence
                              .freeze_fingerprint(flow.graph, variables.id))
        flow.save()
        assert flow.headless("--var", "size=3").made == {"source": 3}
        # its text says 5 now, and its answer is still 3
        flow.graph.set_param(variables.id, "assignments", "size = 5")
        flow.save()
        outcome = flow.headless("--var", "size=5")
        assert outcome.code == 2 and "[Variables] is frozen" in outcome.err

    def test_a_value_that_does_not_fit_is_refused(self, flow, capsys):
        slider = flow.graph.add_node(
            flow.registry.instantiate("flograph.input.slider"))
        flow.graph.set_param(slider.id, "variable", "level")
        serialization.save(flow.graph, flow.path)
        assert headless.main([str(flow.path), "--var", "level=high"]) == 2
        assert "the variable level can't be set" in capsys.readouterr().err


class TestAFileThatCannotBeOpened:
    @pytest.mark.parametrize("content, why", [
        (None, "There is no such file."),
        (b"junk", "Not a flograph project: invalid JSON"),
        (b"\xff\xfe\x00junk", "It is not a flograph project"),
        (b"PK\x03\x04 cut short", "The project file is damaged"),
        (b'{"schema": 1, "graph": {"nodes": [{}]}}', "It is not a flograph"),
        (b'{"schema": 99, "flograph_version": "9.9", "graph": {}}',
         "This project was saved by a newer flograph (9.9)"),
    ])
    def test_it_is_one_plain_line_and_nothing_started(
            self, flow, capsys, content, why):
        if content is not None:
            flow.path.write_bytes(content)
        assert headless.main([str(flow.path)]) == 2
        told = capsys.readouterr().err.strip()
        assert told.startswith(f"Can't open {flow.path}. {why}")
        assert len(told.splitlines()) == 1

    def test_a_folder(self, tmp_path, capsys):
        assert headless.main([str(tmp_path)]) == 2
        assert capsys.readouterr().err.startswith(f"Can't open {tmp_path}. ")


def test_a_run_waits_for_what_it_used_to_be_noted_down(flow, tmp_path,
                                                       monkeypatch):
    """Watch Folder writes its seen list once the run is over, on a thread of
    its own. Gone before that, and the next run gets the same files again."""
    # the engine itself waits no longer than it does for a user
    monkeypatch.setenv("FLOGRAPH_CHECK_PATIENCE", "0.05")
    noted = tmp_path / "seen.txt"
    flow.add("source", script=SOURCE.replace("def run(ctx):", f"""
def note():
    import time
    time.sleep(1.0)
    open({str(noted)!r}, "w").close()
    raise OSError("the list is on a full disk")

def run(ctx):
    from flograph.sources import when_finished
    when_finished(note)"""))
    serialization.save(flow.graph, flow.path)
    outcome = flow.headless()
    assert outcome.made == {"source": 1}
    assert noted.exists()
    assert "[source] the list is on a full disk" in outcome.err
    assert outcome.summary == "1/1 nodes completed"


class TestFrames:
    def _forget_holds(self, path):
        """The file as a flograph from before `holds` would have saved it."""
        def forget(graph):
            for frame in graph["frames"]:
                frame.pop("holds", None)
        edit(path, forget)

    @pytest.mark.parametrize("flags, state", [
        ({"active": False}, "is switched off"),
        ({"manual": True}, "runs only when asked")])
    def test_an_older_file_is_not_guessed_at(self, flow, flags, state):
        inside = flow.add("inside")
        flow.frame("Nightly load", inside, **flags)
        flow.add("outside")
        flow.engine = ExecutionEngine(flow.graph)
        flow.save()
        self._forget_holds(flow.path)
        outcome = flow.headless()
        assert outcome.code == 2 and outcome.made == {}
        assert f'The frame "Nightly load" {state}' in outcome.err
        assert "in flograph and save it once" in outcome.err

    def test_a_workflow_is_to_be_exported_again(self, flow, capsys):
        """Save makes a project of an opened .flowf and leaves the .flowf as
        it was, so a scheduled run of it would stay stopped."""
        flow.graph.add_frame(Frame(id="f", title="Slow", manual=True))
        path = flow.path.with_suffix(".flowf")
        serialization.save(flow.graph, path)
        assert headless.main([str(path)]) == 2
        told = capsys.readouterr().err
        assert "save it once" not in told
        assert ("export it over the same file (File > Export Workflow), then "
                "run it again.") in told

    def test_a_script_that_puts_a_step_in_one_is_noticed(self, flow):
        inside = flow.add("inside")
        flow.frame("Not yet", inside, active=False)
        flow.add("outside")
        flow.engine = ExecutionEngine(flow.graph)
        flow.save()
        assert flow.headless().made == {"outside": 1}
        edit(flow.path, lambda graph: graph["nodes"].append(
            {**graph["nodes"][0], "id": "added", "pos": [0, 100]}))
        outcome = flow.headless()
        assert outcome.code == 2 and outcome.made == {}
        assert 'The frame "Not yet" is switched off' in outcome.err

    @pytest.mark.parametrize("flags, state", [
        ({"active": False}, "is switched off"),
        ({"manual": True}, "runs only when asked")])
    def test_a_locked_step_the_release_before_lost(
            self, qtbot, registry, flow, monkeypatch, tmp_path, flags, state):
        """Once it had opened and saved the file, that said the frame holds
        nothing, and the step ran."""
        from flograph.ui import mainwindow

        def as_the_release_before(graph):
            for frame in graph["frames"]:
                mark, _, seen = frame["holds_layout"].partition("+")
                assert seen
                frame["holds_layout"] = mark
        inside = flow.add("inside")
        flow.graph.move_node(inside.id, (900, 300))
        flow.graph.set_locked(inside.id, True)
        flow.add("outside")
        flow.frame("Not yet", inside, rect=(400, 150, 900, 500), **flags)
        flow.engine = ExecutionEngine(flow.graph)
        flow.save()
        edit(flow.path, as_the_release_before)
        assert flow.headless().made == {"outside": 1}       # saved just once

        edit(flow.path, lambda graph: graph["frames"][0].update(holds=[]))
        outcome = flow.headless()
        assert outcome.code == 2 and outcome.made == {}
        assert f'The frame "Not yet" {state}' in outcome.err
        assert "in flograph and save it once" in outcome.err

        monkeypatch.setattr(
            mainwindow, "QSettings",
            lambda *a, **k: QSettings(str(tmp_path / "s.ini"),
                                      QSettings.IniFormat))
        window = mainwindow.MainWindow(registry)
        window.confirm_close = False
        qtbot.addWidget(window)
        assert window.open_path(str(flow.path), confirm=False)
        assert window.undo_stack.isClean() and not window.isWindowModified()
        assert window._save()
        qtbot.waitUntil(lambda: window._cache_save_signals is None,
                        timeout=20000)
        outcome = flow.headless()
        assert outcome.code == 0 and outcome.made == {"outside": 1}

    def test_a_folded_one_already_says(self, flow):
        outer, inner, outside = map(flow.add, ("outer", "inner", "outside"))
        flow.frame("Outer", active=False, collapsed=True, members=[outer.id],
                   member_frames=["Inner"])
        flow.frame("Inner", collapsed=True, members=[inner.id])
        flow.engine = ExecutionEngine(flow.graph)
        flow.save()
        self._forget_holds(flow.path)
        outcome = flow.headless()
        assert outcome.code == 0 and outcome.made == {"outside": 1}
        assert outcome.summary == "1/3 nodes completed, 2 left out"

    def test_a_frame_with_no_flag_is_not_asked_about(self):
        graph = Graph()
        graph.add_frame(Frame(id="f", title="Notes"))
        assert frame_members(graph) == ({}, [])

    def test_folded_frames_that_name_each_other(self):
        graph = Graph()
        graph.add_frame(Frame(id="a", title="A", active=False, collapsed=True,
                              members=["gone"], member_frames=["b"]))
        graph.add_frame(Frame(id="b", title="B", collapsed=True,
                              member_frames=["a"]))
        assert frame_members(graph) == ({"a": []}, [])


class TestCapture:
    """--capture-output: what Run Flow is handed, and what it is told about
    where that came from."""

    @pytest.fixture
    def numbers(self, tmp_path):
        path = tmp_path / "n.txt"
        path.write_text("3")
        return path

    @pytest.fixture
    def saved(self, flow, numbers):
        flow.answer(flow.add("step", flow.add("source", path=str(numbers))))
        flow.run()
        flow.save()
        return flow

    def _paths(self, outcome):
        return [read["path"] for read in outcome.reads]

    def test_the_saved_answer_says_what_it_was_read_from(self, saved, numbers):
        outcome = saved.capture()
        assert outcome.value == 31 and outcome.made == {}
        assert "using saved output 'answer'" in outcome.err
        assert self._paths(outcome) == [str(numbers)]

    def test_a_changed_file_runs_the_flow(self, saved, numbers):
        rewrite(numbers, "300")
        outcome = saved.capture()
        assert outcome.value == 3001
        assert outcome.made == {"source": 300, "step": 3001}
        assert "have changed since it was saved" in outcome.err
        assert self._paths(outcome) == [str(numbers)]
        assert outcome.reads[0]["sig"][0] == numbers.stat().st_size

    def test_a_missing_file_keeps_the_answer_and_says_so(self, saved, numbers):
        numbers.unlink()
        outcome = saved.capture()
        assert outcome.code == 0 and outcome.value == 31
        assert outcome.made == {}
        assert str(numbers) in outcome.err
        assert "its saved value stands" in outcome.err

    def test_a_file_from_before_reads_were_kept_runs(self, saved):
        saved.save(change=lambda plan: plan.reads.clear())
        outcome = saved.capture()
        assert outcome.value == 31
        assert outcome.made == {"source": 3, "step": 31}

    @pytest.mark.parametrize("off", ["off", "held, not saved", "frame off"])
    def test_an_answer_no_run_could_make_again_stands(self, flow, numbers,
                                                      off):
        """Whatever happens to the file: the step that reads it is not going
        to, and the app goes on showing this value."""
        source = flow.add("source", path=str(numbers))
        flow.answer(flow.add("step", source))
        flow.run()
        if off == "off":
            flow.graph.set_active(source.id, False)
        elif off == "frame off":
            flow.frame("Load", source, active=False)
        else:
            flow.graph.set_manual(source.id, True)
        flow.save(without=source)
        rewrite(numbers, "300")
        outcome = flow.capture()
        assert outcome.code == 0 and outcome.value == 31
        assert outcome.made == {}
        # so a parent has no reason to ask again when the file changes
        assert outcome.reads == []

    @pytest.mark.parametrize("held", [False, True])
    def test_an_answer_out_of_date_when_it_was_saved(self, saved, numbers,
                                                     held):
        """It is not what the flow gives now, so the flow runs, unless its own
        step waits to be asked: that goes on answering, as in the app."""
        answer = next(n for n in saved.graph.nodes.values()
                      if n.type_id == "flograph.scripting.flow_output")
        source = next(n for n in saved.graph.nodes.values()
                      if n.label == "source")
        saved.graph.set_manual(answer.id, held)
        rewrite(numbers, "300")
        saved.engine.run_to(source.id)
        saved.qtbot.waitUntil(lambda: not saved.engine.active, timeout=20000)
        assert answer.dirty and saved.engine.cache.has(answer.id)
        saved.save()
        outcome = saved.capture()
        assert outcome.value == (31 if held else 3001)
        assert outcome.made == ({} if held else
                                {"source": 300, "step": 3001})

    def test_always_run_runs(self, saved):
        assert saved.capture("--always-run").made == {"source": 3, "step": 31}

    def test_a_step_that_runs_every_time_runs(self, flow):
        flow.answer(flow.add("source", always_run=True))
        flow.run()
        flow.save()
        outcome = flow.capture()
        assert outcome.value == 1 and outcome.made == {"source": 1}

    def test_reads_that_cannot_be_written_do_not_fail_the_run(self, saved):
        blocked = saved.captured.with_name(saved.captured.name + ".reads")
        blocked.mkdir()
        for args in ((), ("--always-run",)):
            outcome = saved.capture(*args)
            assert outcome.code == 0 and outcome.value == 31
            assert "couldn't note which files" in outcome.err

    def test_what_a_frozen_step_once_read_is_not_asked_about(
            self, flow, numbers):
        """Its answer stands whatever its file says, so a parent told about
        that file would run the child on every Run for nothing."""
        frozen = flow.add("frozen", path=str(numbers))
        flow.answer(frozen)
        flow.run()
        flow.graph.set_frozen(frozen.id, True)
        flow.save()
        rewrite(numbers, "300")
        for args in ((), ("--always-run",)):
            outcome = flow.capture(*args)
            assert outcome.value == 3 and outcome.reads == []

    def test_an_answer_that_was_left_out(self, flow):
        held = flow.add("held")
        flow.answer(held)
        flow.graph.set_manual(held.id, True)
        flow.engine = ExecutionEngine(flow.graph)
        flow.save()
        outcome = flow.capture()
        assert outcome.code == 1 and outcome.value is None
        assert "flow output 'answer' was left out of the run" in outcome.err
