"""After an update of flograph a saved result may not be what its step would
give now. It used to be dropped on opening; now it is on show, marked out of
date, and nothing works from it (flograph issue #156)."""
import json
import os
import random
import re
import zipfile
from dataclasses import asdict

import pytest
from PySide6 import QtGui
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QMenu

from flograph.core import (
    Graph, NodeInstance, NodeRegistry, NodeStatus, Page, parse_spec,
    serialization)
from flograph.core.drop_output import settled_on_open
from flograph.core.graph import Frame, Tile
from flograph.engine import (
    ExecutionEngine, cache_persistence, check_steps, scheduler)
from flograph.engine.check import check
from flograph.ui import commands, mainwindow
from flograph.ui.stats_window import GraphTab

OLD, NOW = "0.1.31", "0.1.32"

STEP = """
NODE = {"label": "Step", "category": "Test", "version": "1.0",
        "inputs": [("a", "any", {"optional": True}),
                   ("b", "any", {"optional": True})],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "k", "type": "string", "default": "1"}]
def run(ctx, a=None, b=None):
    return [sum(a or [0]) + 2 * sum(b or [0]) + int(ctx.params["k"])]
"""

READ = """
NODE = {"label": "Read", "category": "IO", "version": "1.0", "inputs": [],
        "outputs": [("value", "any")]}
PARAMS = [{"name": "path", "type": "file_open", "default": ""}]
def run(ctx):
    with open(ctx.params["path"]) as fh:
        return [int(fh.read())]
"""

WRITE = """
NODE = {"label": "Write", "category": "IO", "version": "1.0",
        "inputs": [("value", "any")], "outputs": [("value", "any")]}
PARAMS = [{"name": "path", "type": "file_save", "default": ""}]
def run(ctx, value):
    with open(ctx.params["path"], "a") as fh:
        fh.write(f"{value}\\n")
    return value
"""

GOTO, FROM, REROUTE, VARIABLES = (
    "flograph.util.goto", "flograph.util.goto_from", "flograph.util.reroute",
    "flograph.util.variables")
STEPS = [f"flograph.test.step{n}" for n in range(4)]
READER, WRITER = "flograph.test.read", "flograph.test.write"


@pytest.fixture(scope="module")
def library():
    """The steps as they are before the update."""
    registry = NodeRegistry()
    registry.load_builtins()
    for type_id in STEPS:
        registry.register(parse_spec(STEP, type_id, builtin=True))
    registry.register(parse_spec(READ, READER, builtin=True))
    registry.register(parse_spec(WRITE, WRITER, builtin=True))
    return registry


def updated(library, *type_ids, answers=1000):
    """The library after an update that corrected these steps: each gives a
    figure that is so much higher, if it has one of its own."""
    registry = NodeRegistry()
    for spec in library.all():
        registry.register(spec)
    for type_id in type_ids:
        source = re.sub(r'"version": "[\d.]+"', '"version": "9.0"',
                        library.get(type_id).source, count=1)
        registry.register(parse_spec(
            source.replace('int(ctx.params["k"])',
                           f'int(ctx.params["k"]) + {answers}')
            + "\n# corrected\n", type_id, builtin=True))
        assert registry.get(type_id).version == "9.0"
    return registry


@pytest.fixture
def old_flograph(monkeypatch):
    """Call it with True, and what is saved after that was saved, and worked
    out, by the flograph from before the update."""
    def saving(on):
        for module in (cache_persistence, serialization):
            monkeypatch.setattr(module, "FLOGRAPH_VERSION",
                                OLD if on else NOW)
    saving(False)
    monkeypatch.setattr(scheduler, "REACTIVE_DELAY_MS", 1)
    monkeypatch.setattr(check_steps, "RUNS", check_steps.RUNS.union(STEPS))
    return saving


def add(graph, registry, type_id, node_id, *above, **params):
    node = NodeInstance.create(registry.get(type_id))
    node.id = node_id
    node.params.update(params)
    graph.add_node(node)
    ports = [port.name for port in node.spec.inputs]
    for port, src in zip(ports, above):
        source = graph.nodes[src]
        graph.connect(src, source.spec.outputs[0].name, node_id, port)
    return node


def settle(qtbot, engine):
    qtbot.waitUntil(lambda: not engine.active and not engine.pending_request,
                    timeout=20000)


def save(path, graph, engine):
    cache_persistence.write_project(path, cache_persistence.plan_project_save(
        graph, engine.cache, engine.history))


def reopen(path, registry, before_update=True):
    """Open a project as MainWindow._restore_cache does."""
    graph = serialization.load(path, registry)
    engine = ExecutionEngine(graph)
    back = cache_persistence.register_cache(graph, engine.cache, path,
                                            before_update=before_update)
    behind = engine.cache.behind.union(
        engine.cache.before, cache_persistence.stale_frozen(graph))
    for node_id in back:
        if node_id not in behind:
            graph.mark_clean(node_id)
        graph.set_status(node_id, NodeStatus.DONE)
    for node_id in settled_on_open(
            graph, [n for n in back if n not in behind], behind):
        graph.mark_clean(node_id)
        graph.set_status(node_id, NodeStatus.DONE)
        graph.set_released(node_id, True)
    return graph, engine


def in_file(path):
    """{node id: its manifest entry}"""
    with zipfile.ZipFile(path) as bundle:
        return json.loads(bundle.read("cache/manifest.json"))["nodes"]


def value(engine, node_id, port="value"):
    return engine.cache.outputs_for(node_id).get(port)


def from_scratch(qtbot, path, registry):
    """{node id: what a run of the whole project gives}, for those that give
    anything. Nothing waits to be asked, and nothing is let go of."""
    graph = serialization.load(path, registry)
    for node in graph.nodes.values():
        node.drop_output = False
    engine = ExecutionEngine(graph)
    engine.max_workers = 1
    engine.run_targets(list(graph.nodes))
    settle(qtbot, engine)
    return {n: engine.cache.outputs_for(n) for n in graph.nodes
            if engine.cache.has(n)}


# ------------------------------------- the same runs, with and without them

class Played:
    """One flow, opened after an update and used. Notes down everything a run
    can be told apart by, after each thing that is done."""

    def __init__(self, qtbot, path, registry, before_update, seed):
        self.qtbot, self.registry = qtbot, registry
        self.before_update = before_update
        self.rng = random.Random(seed)
        self.folder = path.parent
        self.saved, self.when = 0, 1_700_000_000
        self.seen, self.left_behind = [], 0
        #: how much of `seen` is the same without the old results
        self.alike = None
        self.originals = in_file(path)
        self._open(path)

    def _parts_here(self):
        """From the next note on it need not be as it is without them."""
        if self.alike is None:
            self.alike = len(self.seen)

    def _open(self, path):
        self.path = path
        self.graph, self.engine = reopen(path, self.registry,
                                         self.before_update)
        # one at a time, or the order is a matter of luck
        self.engine.max_workers = 1
        self.undo = QtGui.QUndoStack()
        self.ran, self.failed, self.nothing = [], [], []
        self.engine.node_started.connect(lambda n, *_: self.ran.append(n))
        self.engine.node_failed.connect(lambda n, *_: self.failed.append(n))
        self.engine.nothing_to_run.connect(self.nothing.append)
        self._note("open")

    def _note(self, what):
        graph, cache = self.graph, self.engine.cache
        runs = [(run.ok, run.skipped_clean, run.skipped_frozen,
                 run.skipped_inactive, run.skipped_manual,
                 [(n.node_id, n.outcome, n.output_bytes, n.summary)
                  for n in run.nodes]) for run in self.engine.history.all()]
        self.seen.append((what, {
            "ran": self.ran, "failed": self.failed,
            "nothing": [{**asdict(why), "last_read": why.last_read is None}
                        for why in self.nothing],
            "runs": runs, "behind": sorted(cache.behind),
            "written": {log.name: log.read_text()
                        for log in self.folder.glob("written-*")},
            "nodes": {n: (node.dirty, node.released, cache.has(n),
                          node.status is NodeStatus.ERROR,
                          cache.outputs_for(n) if cache.has(n) else None)
                      for n, node in graph.nodes.items()}}))
        self.ran, self.failed, self.nothing = [], [], []
        self.left_behind += len(cache.before)
        for node_id, fingerprint in cache.before.items():
            # still there, still the old one, and never called up to date
            assert graph.nodes[node_id].dirty and cache.get(node_id)
            assert (self.originals[node_id]["fingerprint"] == fingerprint
                    or fingerprint.startswith("behind:before:"))
            assert (cache.get(node_id).timestamp
                    == self.originals[node_id]["timestamp"])
            assert not graph.nodes[node_id].released
        for node_id, node in graph.nodes.items():
            assert (node.status is NodeStatus.DONE or node_id not in
                    cache.before or node.status is NodeStatus.ERROR)

    # what a person can do

    def _some(self, most=1):
        ids = list(self.graph.nodes)
        return self.rng.sample(ids, min(len(ids), self.rng.randint(1, most)))

    def _of_type(self, *type_ids):
        found = [n for n, node in self.graph.nodes.items()
                 if node.type_id in type_ids]
        return self.rng.choice(found) if found else None

    def run_all(self):
        self.engine.run_all()

    def run_selected(self):
        self.engine.run_targets(self._some(4))

    def run_one(self):
        self.engine.run_to(self._some()[0])

    def move_a_control(self):
        node_id = self._of_type(*STEPS)
        if node_id is not None:
            self.undo.push(commands.SetParamCommand(
                self.graph, node_id, "k", str(self.rng.randint(1, 9))))
            self.engine.request_run(
                [node_id, *self.graph.downstream(node_id)])

    def edit(self):
        node_id = self._of_type(*STEPS)
        if node_id is not None:
            self.undo.push(commands.SetParamCommand(
                self.graph, node_id, "k", str(self.rng.randint(1, 9))))

    def edit_a_variable(self):
        node_id = self._of_type(VARIABLES)
        if node_id is not None:
            self.undo.push(commands.SetParamCommand(
                self.graph, node_id, "assignments",
                f"x = {self.rng.randint(1, 9)}"))

    def refresh(self):
        self.engine.refresh(self._some(2))
        self.engine.run_all()

    def reset_selected(self):
        ids = self._some(2)
        self.engine.refresh(ids)
        for node_id in ids:
            self.engine.cache.evict(node_id)

    def reset_all(self):
        for node_id in self.graph.nodes:
            self.graph.mark_behind(node_id)
        self.engine.cache.clear()

    def undo_it(self):
        self.undo.undo()

    def redo_it(self):
        self.undo.redo()

    def switch(self):
        node_id, = self._some()
        kind, attr = self.rng.choice([
            (commands.SetFrozenCommand, "frozen"),
            (commands.SetManualCommand, "manual"),
            (commands.SetActiveCommand, "active"),
            (commands.SetBypassCommand, "bypassed"),
            (commands.SetDropOutputCommand, "drop_output")])
        if attr == "frozen" and node_id in self.engine.cache.before:
            self._parts_here()      # it keeps the figure, and that is used
        self.undo.push(kind(self.graph, node_id, not getattr(
            self.graph.nodes[node_id], attr)))

    def check(self):
        """What the window does after opening, or when it is asked to."""
        same = check(self.path, self.registry).same_ids()
        if self.engine.adopt(same):
            self._parts_here()

    def delete(self):
        if len(self.graph.nodes) > 3:
            self.undo.push(commands.RemoveSelectionCommand(
                self.graph, self._some()))

    def another_file(self):
        source = self.folder / "source.txt"
        self.when += 10     # never the time of an earlier one
        source.write_text(str(self.rng.randint(1, 9999)))
        os.utime(source, (self.when, self.when))

    def read_another_file(self):
        """And nothing that is made from it, but for what runs with it."""
        self.another_file()
        node_id = self._of_type(READER)
        if node_id is not None:
            self.engine.run_to(node_id)

    def no_file(self):
        (self.folder / "source.txt").unlink(missing_ok=True)

    def save_and_reopen(self):
        self.saved += 1
        path = self.folder / f"{self.before_update}-{self.saved}.flograph"
        before = dict(self.engine.cache.before)
        save(path, self.graph, self.engine)
        saved = in_file(path)
        for node_id in before:
            assert (saved[node_id]["made"]["flograph"]
                    == self.originals[node_id]["made"]["flograph"])
        self.seen.append(("save", {
            n: meta["fingerprint"] for n, meta in saved.items()
            if n not in before}))
        for node_id, fingerprint in before.items():
            # another one only below what has moved since
            assert (saved[node_id]["fingerprint"] == fingerprint or
                    saved[node_id]["fingerprint"].startswith("behind:before:"))
        self._open(path)
        assert self.engine.cache.before.keys() == before.keys()
        self.nothing_is_wrong(path)

    def nothing_is_wrong(self, path):
        """Nothing in the file counts as current that a run of all of it
        would give differently, and Run All leaves nothing like it behind.
        But for what somebody has chosen to hold, and what is below that."""
        logs = {log: log.read_text() for log in self.folder.glob("written-*")}
        fresh = from_scratch(self.qtbot, path, self.registry)
        graph, engine = reopen(path, self.registry, self.before_update)
        engine.max_workers = 1
        engine.adopt(check(path, self.registry).same_ids())
        held, unread = set(), set()
        for node_id, node in graph.nodes.items():
            if node.frozen or node.manual or not node.active:
                held |= {node_id} | graph.downstream(node_id)
            elif (node.type_id == READER and node_id in fresh
                    and engine.cache.outputs_for(node_id) != fresh[node_id]):
                # its file has changed, which the next Run looks at first
                unread |= {node_id} | graph.downstream(node_id)
        for run, but in ((False, held | unread), (True, held)):
            if run:
                engine.run_all()
                settle(self.qtbot, engine)
            for node_id in fresh.keys() - but:
                node = graph.nodes[node_id]
                assert not (run and node.dirty), node_id
                if not node.dirty and engine.cache.has(node_id):
                    assert (engine.cache.outputs_for(node_id)
                            == fresh[node_id]), node_id
        for log in self.folder.glob("written-*"):
            log.unlink()
        for log, text in logs.items():
            log.write_text(text)

    ACTIONS = ("run_all", "run_all", "run_selected", "run_selected", "run_one",
               "run_one", "move_a_control", "move_a_control", "edit",
               "edit_a_variable", "refresh", "reset_selected", "reset_all",
               "undo_it", "redo_it", "switch", "switch", "switch", "delete",
               "another_file", "read_another_file", "read_another_file",
               "no_file", "save_and_reopen", "save_and_reopen", "check")

    def play(self, actions):
        for action in actions:
            getattr(self, action)()
            settle(self.qtbot, self.engine)
            self._note(action)
        return self.seen


def some_flow(rng, library, folder, flags=1.0):
    """A flow with a bit of everything in it. With fewer `flags`, less of it
    is held back."""
    graph = Graph()
    ids = []
    if rng.random() < 0.5:
        add(graph, library, VARIABLES, "vars", assignments="x = 5")
    for n in range(rng.randint(5, 12)):
        node_id = f"n{n:02}"
        above = [rng.choice(ids[-5:]) for _ in range(rng.choice((1, 1, 2)))
                 ] if ids and rng.random() < 0.85 else []
        kind = rng.choice([*STEPS, *STEPS, REROUTE, GOTO, WRITER, READER])
        if kind == READER or not above and kind not in STEPS:
            add(graph, library, READER, node_id, path=str(folder / "source.txt"))
        elif kind == WRITER:
            # one each: two at a time in one file would lose lines
            add(graph, library, WRITER, node_id, above[0],
                path=str(folder / f"written-{node_id}.txt"))
        elif kind == GOTO:
            add(graph, library, GOTO, node_id, above[0])
            ids.append(node_id)
            node_id = f"{node_id}-from"
            add(graph, library, FROM, node_id)
            graph.set_param(node_id, "source", node_id[:-5])
        elif kind == REROUTE:
            add(graph, library, REROUTE, node_id, above[0])
        else:
            uses = "vars" in graph.nodes and rng.random() < 0.3
            add(graph, library, kind, node_id, *above,
                k="${x}" if uses else str(rng.randint(1, 9)))
        if ids and rng.random() < 0.15:
            first = rng.choice(ids)
            if not graph.would_cycle(first, node_id):
                graph.connect(first, "flow", node_id, "flow")
        ids.append(node_id)
    for node_id in ids:
        flag = rng.random() / flags
        node = graph.nodes[node_id]
        if flag < 0.10:
            node.manual = True
        elif flag < 0.20:
            node.drop_output = True
        elif flag < 0.25:
            node.active = False
        elif flag < 0.30:
            graph.set_bypassed(node_id, True)
    return graph


def files_as_they_were(folder):
    source = folder / "source.txt"
    source.write_text("7")
    os.utime(source, (1_700_000_000, 1_700_000_000))
    for log in folder.glob("written-*"):
        log.unlink()


def saved_before(qtbot, folder, library, old_flograph, rng, refreshed=0.3,
                 frozen=0.08, flags=1.0):
    """Some flow, run and saved before the update."""
    folder.mkdir()
    files_as_they_were(folder)
    graph = some_flow(rng, library, folder, flags)
    engine = ExecutionEngine(graph)
    engine.run_all()
    settle(qtbot, engine)
    for node_id in [n for n, node in graph.nodes.items() if node.manual]:
        if rng.random() < 0.7:
            engine.run_to(node_id)
            settle(qtbot, engine)
    for node_id, node in graph.nodes.items():
        if rng.random() < frozen and engine.cache.has(node_id):
            commands.SetFrozenCommand(graph, node_id, True).redo()
    if rng.random() < refreshed:    # some of it out of date by then
        engine.refresh([rng.choice(list(graph.nodes))])
    path = folder / "flow.flograph"
    old_flograph(True)
    save(path, graph, engine)
    old_flograph(False)
    return path


def some_steps(rng):
    return rng.sample([*STEPS, REROUTE, GOTO, FROM, VARIABLES, READER,
                       WRITER], rng.randint(1, 3))


def play_both(qtbot, tmp_path, library, old_flograph, seed, length=7):
    """One flow made and saved before an update, used twice after it: once
    with its old results on show, once with them dropped as they used to be."""
    rng = random.Random(seed)
    folder = tmp_path / str(seed)
    path = saved_before(qtbot, folder, library, old_flograph, rng)
    # most updates correct nothing, and then what is old can be kept
    now = updated(library, *some_steps(rng), answers=rng.choice((0, 0, 1000)))
    actions = [rng.choice(Played.ACTIONS) for _ in range(length)]
    played = []
    for before_update in (False, True):
        files_as_they_were(folder)
        played.append(Played(qtbot, path, now, before_update, seed))
        played[-1].play(actions)
    without, with_them = played
    assert not without.left_behind and without.alike is None
    for today, now_too in list(zip(without.seen,
                                   with_them.seen))[:with_them.alike]:
        assert now_too == today, f"seed {seed}: {actions}"
    return with_them.left_behind


@pytest.mark.parametrize("seed", range(40))
def test_a_run_does_what_it_does_without_them(qtbot, tmp_path, library,
                                              old_flograph, seed):
    play_both(qtbot, tmp_path, library, old_flograph, seed)


def use_for_long(qtbot, tmp_path, library, old_flograph, seed, length=12):
    """One flow from before an update, run in part, saved and opened again,
    over and over. Each time `nothing_is_wrong` has a look."""
    rng = random.Random(seed)
    folder = tmp_path / str(seed)
    # what is held back is not compared, and nor is what hangs below it
    path = saved_before(qtbot, folder, library, old_flograph, rng,
                        refreshed=0.1, frozen=0.03, flags=0.3)
    now = updated(library, *some_steps(rng), answers=rng.choice((0, 0, 1000)))
    played = Played(qtbot, path, now, True, seed)
    played.play([rng.choice((
        "read_another_file", "read_another_file", "read_another_file",
        "run_one", "run_selected", "edit", "undo_it", "redo_it", "switch",
        "check", "save_and_reopen", "save_and_reopen", "save_and_reopen"))
        for _ in range(length)])
    return played.left_behind


@pytest.mark.parametrize("seed", range(40))
def test_nothing_old_is_ever_called_current(qtbot, tmp_path, library,
                                            old_flograph, seed):
    use_for_long(qtbot, tmp_path, library, old_flograph, seed)


def adopt_both(qtbot, tmp_path, library, old_flograph, seed, length=5):
    """An update that changed no answer, and a check that found so. From then
    on it is as if there had been no update at all. (But for a frozen step
    below it, which goes on saying that something above it was changed.)"""
    rng = random.Random(seed)
    folder = tmp_path / str(seed)
    path = saved_before(qtbot, folder, library, old_flograph, rng,
                        refreshed=0, frozen=0)
    if any(meta["fingerprint"].startswith("behind:")
           for meta in in_file(path).values()):
        return 0        # that one is gone after an update, as it always was
    now = updated(library, *some_steps(rng), answers=0)
    actions = [rng.choice(Played.ACTIONS) for _ in range(length)]
    played = []
    for registry in (library, now):
        files_as_they_were(folder)
        played.append(Played(qtbot, path, registry, True, seed))
        before = list(played[-1].engine.cache.before)
        adopted = played[-1].engine.adopt(before)
        assert sorted(adopted) == sorted(before)
        assert not played[-1].engine.cache.before
        played[-1].seen.clear()
        played[-1]._note("adopted")
        played[-1].run_all()
        settle(qtbot, played[-1].engine)
        played[-1]._note("run_all")
        actions = [a for a in actions if a not in ("save_and_reopen", "check")]
        played[-1].play(actions)
    never, adopting = played
    for today, now_too in zip(never.seen, adopting.seen):
        assert now_too == today, f"seed {seed}: {actions}"
    return len(before)


@pytest.mark.parametrize("seed", range(20))
def test_found_the_same_they_are_as_good_as_ever(qtbot, tmp_path, library,
                                                 old_flograph, seed):
    adopt_both(qtbot, tmp_path, library, old_flograph, seed)


# --------------------------------------------------- opening, saving, editing

@pytest.fixture
def chain(qtbot, tmp_path, library, old_flograph):
    """first -> second -> third -> Reroute -> Goto ..> From, run and saved
    before an update that corrected the second."""
    graph = Graph()
    add(graph, library, STEPS[0], "first")
    add(graph, library, STEPS[1], "second", "first")
    add(graph, library, STEPS[2], "third", "second")
    add(graph, library, REROUTE, "dot", "third")
    add(graph, library, GOTO, "goto", "dot")
    add(graph, library, FROM, "from")
    graph.set_param("from", "source", "goto")
    engine = ExecutionEngine(graph)
    engine.run_all()
    settle(qtbot, engine)
    path = tmp_path / "chain.flograph"
    old_flograph(True)
    save(path, graph, engine)
    old_flograph(False)
    return path, updated(library, STEPS[1])


BELOW = ["second", "third", "dot", "goto", "from"]


def rewrite(path, change):
    """Hand the project and the manifest in a file to `change`."""
    with zipfile.ZipFile(path) as bundle:
        members = {name: bundle.read(name) for name in bundle.namelist()}
    project = json.loads(members["project.json"])
    manifest = json.loads(members["cache/manifest.json"])
    change(project, manifest)
    members["project.json"] = json.dumps(project).encode()
    members["cache/manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(path, "w") as bundle:
        for name, data in members.items():
            bundle.writestr(name, data)


def from_before_that_was_said(project, manifest):
    """The file as 0.1.31 really wrote it: neither the results nor the steps
    say which edition they are."""
    project["flograph_version"] = OLD
    for node in project["graph"]["nodes"]:
        node.pop("version", None)
    for meta in manifest["nodes"].values():
        del meta["made"]


def test_an_old_result_is_on_show_and_runs_like_any_other(qtbot, chain):
    path, now = chain
    graph, engine = reopen(path, now)
    cache = engine.cache
    assert list(cache.before) == BELOW
    assert not graph.nodes["first"].dirty and cache.has("first")
    for node_id in BELOW:
        assert graph.nodes[node_id].dirty and not cache.has(node_id)
        assert graph.nodes[node_id].status is NodeStatus.DONE
        assert cache.get(node_id).made == {"flograph": OLD, "step": "1.0"}
    assert value(engine, "second") == [2]
    # what only hands a value on comes back with it, and is no second copy
    assert value(engine, "from") == value(engine, "third") == [3]
    assert cache.get("from").alias_of == "goto"
    ran = []
    engine.node_started.connect(lambda node_id, *_: ran.append(node_id))
    engine.run_all()
    settle(qtbot, engine)
    assert ran == BELOW
    assert not cache.before and cache.get("from").made is None
    assert value(engine, "from") == [1003]


@pytest.mark.parametrize("said", [True, False])
def test_opening_and_saving_does_not_wear_it_down(chain, library, tmp_path,
                                                  old_flograph, said):
    path, now = chain
    made = {"flograph": OLD, "step": "1.0"}
    if not said:
        rewrite(path, from_before_that_was_said)
        made = {"flograph": OLD}
    first = in_file(path)
    for name in ("chain", "chain", "renamed", "renamed again"):
        graph, engine = reopen(path, now)
        path = tmp_path / f"{name}.flograph"
        save(path, graph, engine)
        for node_id, meta in in_file(path).items():
            assert meta["fingerprint"] == first[node_id]["fingerprint"]
            assert meta["timestamp"] == first[node_id]["timestamp"]
            assert meta["made"] == made
        assert in_file(path)["from"]["alias"] == first["from"]["alias"]
        assert reopen(path, now)[1].cache.before == {
            node_id: first[node_id]["fingerprint"] for node_id in BELOW}
    # and whoever still has the older flograph is where they were
    old_flograph(True)
    graph, engine = reopen(path, library)
    assert not engine.cache.before
    assert not any(node.dirty for node in graph.nodes.values())
    assert value(engine, "from") == [3]


def test_a_flow_run_in_part_says_which_results_are_whose(qtbot, chain):
    path, now = chain
    graph, engine = reopen(path, now)
    engine.run_to("second")
    settle(qtbot, engine)
    save(path, graph, engine)
    made = {node_id: meta["made"] for node_id, meta in in_file(path).items()}
    assert made["first"] == made["third"] == {"flograph": OLD, "step": "1.0"}
    assert made["second"] == {"flograph": NOW, "step": "9.0"}
    graph, engine = reopen(path, now)
    # what is below it is still from before the update
    assert list(engine.cache.before) == BELOW[1:]
    assert not engine.cache.behind
    assert not graph.nodes["second"].dirty
    assert all(graph.nodes[node_id].dirty for node_id in BELOW[1:])
    assert value(engine, "second") == [1002] and value(engine, "third") == [3]
    engine.run_all()
    settle(qtbot, engine)
    assert value(engine, "from") == [1003]


@pytest.mark.parametrize("how", ["run to it", "dropped", "waiting"])
def test_one_below_newer_data_is_like_any_that_is_out_of_date(
        qtbot, tmp_path, library, old_flograph, how):
    """The file it was made from is another one now, and has been read. The
    old total next to the new data must not pass for the total of that."""
    files_as_they_were(tmp_path)
    graph = Graph()
    add(graph, library, READER, "read", path=str(tmp_path / "source.txt"))
    add(graph, library, STEPS[1], "beside", "read")
    add(graph, library, STEPS[0], "total", "read")
    add(graph, library, STEPS[2], "below", "total")
    graph.set_drop_output("read", how == "dropped")
    graph.nodes["total"].manual = how == "waiting"
    engine = ExecutionEngine(graph)
    engine.run_to("total")
    settle(qtbot, engine)
    engine.run_all()
    settle(qtbot, engine)
    path = tmp_path / "newer.flograph"
    old_flograph(True)
    save(path, graph, engine)
    old_flograph(False)

    # an update that changes no answer, so a check finds the total the same
    now = updated(library, STEPS[0], answers=0)
    (tmp_path / "source.txt").write_text("100")
    graph, engine = reopen(path, now)
    assert list(engine.cache.before) == ["total", "below"]
    if how == "waiting":
        engine.run_all()
    else:
        engine.run_to("beside")
    settle(qtbot, engine)
    assert value(engine, "beside") == [101] and value(engine, "total") == [8]
    assert engine.cache.has("read") == (how != "dropped")
    save(path, graph, engine)
    for node_id in ("total", "below"):
        meta = in_file(path)[node_id]
        assert meta["fingerprint"].startswith("behind:")
        assert meta["made"] == {"flograph": OLD, "step": "1.0"}

    graph, engine = reopen(path, now)
    assert engine.adopt(["total", "below"]) == []
    assert value(engine, "total") == [8] and graph.nodes["total"].dirty
    engine.run_to("total")
    settle(qtbot, engine)
    engine.run_all()
    settle(qtbot, engine)
    assert value(engine, "total") == [101] and value(engine, "below") == [102]
    # nor for whoever still has the older flograph
    old_flograph(True)
    graph, engine = reopen(path, library)
    assert graph.nodes["total"].dirty and graph.nodes["below"].dirty


def test_newer_data_goes_past_a_step_that_keeps_nothing(
        qtbot, tmp_path, library, old_flograph):
    """One that reads it is from before the update, so it has to run, and the
    step above it for that one. The other reader is current, until a newer
    file is read, and nobody but the step between them knows of it."""
    files_as_they_were(tmp_path)
    graph = Graph()
    add(graph, library, READER, "read", path=str(tmp_path / "source.txt"))
    add(graph, library, STEPS[0], "between", "read")
    add(graph, library, STEPS[1], "current", "between")
    add(graph, library, STEPS[2], "older", "between")
    for node_id in ("read", "between"):
        graph.set_drop_output(node_id, True)
    engine = ExecutionEngine(graph)
    engine.run_all()
    settle(qtbot, engine)
    path = tmp_path / "past.flograph"
    old_flograph(True)
    save(path, graph, engine)
    old_flograph(False)
    graph, engine = reopen(path, updated(library, STEPS[2]))
    assert not graph.nodes["current"].dirty and graph.nodes["between"].dirty
    (tmp_path / "source.txt").write_text("100")
    engine.run_to("read")
    settle(qtbot, engine)
    assert graph.nodes["current"].dirty
    engine.run_all()
    settle(qtbot, engine)
    assert value(engine, "current") == [102]


def test_a_step_with_no_result_says_who_ran_it_last(qtbot, tmp_path, library,
                                                    old_flograph):
    graph = Graph()
    add(graph, library, STEPS[0], "first")
    add(graph, library, STEPS[1], "dropped", "first").drop_output = True
    add(graph, library, STEPS[2], "last", "dropped")
    engine = ExecutionEngine(graph)
    engine.run_all()
    settle(qtbot, engine)
    path = tmp_path / "drops.flograph"
    old_flograph(True)
    save(path, graph, engine)
    old_flograph(False)
    old = {"flograph": OLD, "step": "1.0"}
    assert cache_persistence.saved_made(path) == dict.fromkeys(graph.nodes, old)

    now = updated(library, STEPS[1])
    for _ in range(2):      # opened and saved, and nothing has run
        graph, engine = reopen(path, now)
        assert engine.cache.unkept == {"dropped": old}
        save(path, graph, engine)
        assert "dropped" not in in_file(path)
        assert cache_persistence.saved_made(path) == dict.fromkeys(
            graph.nodes, old)
    engine.run_all()
    settle(qtbot, engine)
    assert not engine.cache.unkept and not engine.cache.has("dropped")
    save(path, graph, engine)
    made = cache_persistence.saved_made(path)
    assert made == {"first": old,
                    "dropped": {"flograph": NOW, "step": "9.0"},
                    "last": {"flograph": NOW, "step": "1.0"}}


@pytest.mark.parametrize("odd", [
    5, 0.131, None, [], ["0.1.31"], "0.1.31", True,
    {"flograph": 0.131, "step": 1.0}, {"flograph": ["0.1.31"], "step": {}}])
def test_a_file_that_somebody_has_edited(chain, window, odd):
    """What is no text says nothing of who made a result, and stops nobody
    from opening the file."""
    path, now = chain

    def edited(project, manifest):
        project["flograph_version"] = 0.131
        for node in project["graph"]["nodes"]:
            node["version"] = 1.0
        for meta in manifest["nodes"].values():
            meta["made"] = odd
        manifest["made"] = {"third": odd, "gone since": odd}
    rewrite(path, edited)
    made = cache_persistence.saved_made(path)
    assert {n: made[n] for n in ("first", *BELOW)} == dict.fromkeys(
        ("first", *BELOW), {})
    assert all(meta["made"] == {} for meta in
               cache_persistence.saved_results(path).values())
    win = window(path, now)
    assert list(win.engine.cache.before) == BELOW
    assert win.status_message().startswith(
        "Opened chain: 5 results are from before the update")
    save(path, win.graph, win.engine)
    assert list(reopen(path, now)[1].cache.before) == BELOW

    rewrite(path, lambda _project, manifest: manifest.update(made=odd))
    assert cache_persistence.saved_made(path)["third"] == {}


def test_a_folder_of_results_from_long_ago(chain, library, tmp_path):
    """The results used to be in a folder beside the project."""
    path, now = chain
    graph, engine = reopen(path, library)
    assert [value(engine, node_id) for node_id in graph.nodes]
    old = tmp_path / "old.flograph"
    serialization.save(graph, old)
    cache_persistence.save_cache(graph, engine.cache, old)
    manifest = tmp_path / "old.flograph.cache" / "manifest.json"
    project = json.loads(old.read_text(encoding="utf-8"))
    kept = json.loads(manifest.read_text(encoding="utf-8"))
    from_before_that_was_said(project, kept)
    old.write_text(json.dumps(project), encoding="utf-8")
    manifest.write_text(json.dumps(kept), encoding="utf-8")

    graph, engine = reopen(old, now)
    assert list(engine.cache.before) == BELOW
    assert engine.cache.get("third").made == {"flograph": OLD}
    save(old, graph, engine)
    assert not manifest.exists()
    graph, engine = reopen(old, now)
    assert list(engine.cache.before) == BELOW
    assert value(engine, "from") == [3]


@pytest.mark.parametrize("how", ["edit", "undo", "edit above", "reset one",
                                 "reset all", "delete", "bypass", "code"])
def test_it_goes_when_any_other_result_would(chain, how):
    path, now = chain
    graph, engine = reopen(path, now)
    cache = engine.cache
    gone, node_id = BELOW[1:], "third"
    if how in ("edit", "undo"):
        graph.set_param("third", "k", "8")
        if how == "undo":
            graph.set_param("third", "k", "1")
    elif how == "edit above":
        graph.set_param("first", "k", "8")
        gone, node_id = BELOW, "second"
    elif how == "reset one":
        engine.refresh(["third"])
        assert "third" in cache.before
        cache.evict("third")
        gone = ["third"]
    elif how == "reset all":
        cache.clear()
        gone = BELOW
    elif how == "delete":
        undo = commands.RemoveSelectionCommand(graph, ["third"])
        undo.redo()
        undo.undo()
    elif how == "bypass":
        graph.set_bypassed("third", True)
    else:
        graph.set_code("third", STEP + "# mine\n")
    assert cache.get(node_id) is None
    assert not cache.before.keys() & set(gone)
    save(path, graph, engine)
    assert not in_file(path).keys() & set(gone)


def test_only_an_update_is_called_one(qtbot, chain, library, old_flograph):
    """A result this very flograph made, and that does not match its step any
    more, is dropped as before: something else was changed."""
    path, now = chain
    graph, engine = reopen(path, library)
    engine.refresh(["first"])
    engine.run_all()
    settle(qtbot, engine)
    save(path, graph, engine)

    def edited(project, manifest):
        for node in project["graph"]["nodes"]:
            if node["id"] == "second":
                node["params"]["k"] = "5"
    rewrite(path, edited)
    graph, engine = reopen(path, library)
    assert not engine.cache.before
    assert engine.cache.get("second") is None
    assert not graph.nodes["first"].dirty


def test_nor_is_one_that_was_out_of_date_already(chain, library, old_flograph):
    path, now = chain
    graph, engine = reopen(path, library)
    engine.refresh(["third"])
    old_flograph(True)
    save(path, graph, engine)
    old_flograph(False)
    _graph, engine = reopen(path, now)
    assert list(engine.cache.before) == ["second"]
    assert engine.cache.get("third") is None


def test_a_new_edition_from_a_node_pack(qtbot, tmp_path, library,
                                        old_flograph):
    """flograph is the same, so only the step that is new says so. What is
    below it is as old, with or without a step between that keeps nothing."""
    graph = Graph()
    add(graph, library, STEPS[0], "first")
    add(graph, library, STEPS[1], "second", "first").drop_output = True
    add(graph, library, STEPS[2], "third", "second")
    add(graph, library, STEPS[2], "other")
    engine = ExecutionEngine(graph)
    engine.run_all()
    settle(qtbot, engine)
    path = tmp_path / "pack.flograph"
    save(path, graph, engine)
    _graph, engine = reopen(path, updated(library, STEPS[0]))
    assert list(engine.cache.before) == ["first", "third"]
    assert engine.cache.has("other")


def test_a_step_that_is_not_there(chain, library, old_flograph):
    """Its node pack is on another PC. The last result is all there is of it,
    and it is a current one there. So is what hangs below it, here as well."""
    path, _now = chain
    registry = updated(library)
    del registry._specs[STEPS[1]]
    graph, engine = reopen(path, registry)
    assert graph.nodes["second"].spec.broken
    assert not engine.cache.before
    assert not any(node.dirty for node in graph.nodes.values())
    assert value(engine, "second") == [2]
    save(path, graph, engine)
    old_flograph(True)
    graph, engine = reopen(path, library)
    assert not any(node.dirty for node in graph.nodes.values())


GATED = STEP.replace("    return", """    import os, time
    end = time.monotonic() + 10
    while not os.path.exists(ctx.params["gate"]) and time.monotonic() < end:
        time.sleep(0.005)
    return""").replace("PARAMS = [", """PARAMS = [
    {"name": "gate", "type": "string", "default": ""},""")


def test_a_save_in_the_middle_of_a_run(qtbot, tmp_path, library,
                                       old_flograph):
    gate = tmp_path / "open"
    gate.write_text("")
    library = updated(library)
    library.register(parse_spec(GATED, STEPS[3], builtin=True))
    graph = Graph()
    add(graph, library, STEPS[0], "first")
    add(graph, library, STEPS[3], "gated", "first", gate=str(gate))
    add(graph, library, STEPS[2], "last", "gated")
    engine = ExecutionEngine(graph)
    engine.run_all()
    settle(qtbot, engine)
    path = tmp_path / "gated.flograph"
    old_flograph(True)
    save(path, graph, engine)
    old_flograph(False)
    gate.unlink()

    now = updated(library, STEPS[0])
    graph, engine = reopen(path, now)
    assert list(engine.cache.before) == ["first", "gated", "last"]
    engine.run_all()
    qtbot.waitUntil(
        lambda: graph.nodes["gated"].status is NodeStatus.RUNNING,
        timeout=15000)
    save(path, graph, engine)
    gate.write_text("")
    settle(qtbot, engine)
    assert value(engine, "last") == [1003]

    saved = in_file(path)
    assert saved["first"]["made"]["flograph"] == NOW
    for node_id in ("gated", "last"):
        assert saved[node_id]["fingerprint"].startswith("behind:")
        assert saved[node_id]["made"]["flograph"] == OLD
    graph, engine = reopen(path, now)
    assert list(engine.cache.before) == ["gated", "last"]
    assert not engine.cache.behind and value(engine, "last") == [3]
    engine.run_all()
    settle(qtbot, engine)
    assert value(engine, "last") == [1003]


@pytest.mark.parametrize("how", ["manual", "frame", "inactive"])
def test_a_step_that_is_held_never_hands_on_a_corrected_figure(
        qtbot, chain, library, old_flograph, how):
    """What is above it has run since the update, and the flow is saved and
    opened: its last result is still the one the update has put right."""
    path, _now = chain
    now = updated(library, STEPS[0], STEPS[1])

    def opened(registry=now):
        graph, engine = reopen(path, registry)
        engine.frame_membership = lambda: {"F": ["second"]}
        ran = []
        engine.node_started.connect(lambda node_id, *_: ran.append(node_id))
        return graph, engine, ran

    graph, engine, ran = opened()
    if how == "frame":
        graph.add_frame(Frame("F", "Slow", manual=True))
    elif how == "manual":
        graph.set_manual("second", True)
    else:
        graph.set_active("second", False)
    for turn in range(3):
        engine.run_all()
        settle(qtbot, engine)
        assert ran == ([] if turn else ["first"])
        assert list(engine.cache.before) == BELOW
        assert not engine.cache.behind
        assert all(graph.nodes[node_id].dirty for node_id in BELOW)
        assert value(engine, "first") == [1001]
        assert value(engine, "second") == [2] and value(engine, "from") == [3]
        save(path, graph, engine)
        assert [n for n, meta in in_file(path).items() if meta[
            "fingerprint"].startswith("behind:before:")] == BELOW
        assert [n for n, _meta in cache_persistence.resolve_entries(
            graph, path)] == ["first"], "nor does flograph run work from it"
        graph, engine, ran = opened()

    # nor whoever still has the older flograph, or has a newer one by now
    old_flograph(True)
    graph, engine, _ran = opened(library)
    assert all(graph.nodes[node_id].dirty for node_id in BELOW)
    old_flograph(False)
    graph, engine, ran = opened(updated(library, *STEPS[:2], answers=5000))
    engine.run_all()
    settle(qtbot, engine)
    assert ran == ["first"] and list(engine.cache.before) == BELOW

    graph, engine, ran = opened()
    graph.set_active("second", True)
    engine.run_to("second")
    settle(qtbot, engine)
    engine.run_all()
    settle(qtbot, engine)
    assert value(engine, "second") == [2002] and value(engine, "from") == [2003]
    assert not engine.cache.before


def test_a_slider_does_not_make_do_with_it(qtbot, tmp_path, library,
                                           old_flograph):
    """A file that cannot be read is not read at every step of a slider: what
    is there serves. But not what is there from before the update."""
    files_as_they_were(tmp_path)
    graph = Graph()
    add(graph, library, READER, "read", path=str(tmp_path / "source.txt"))
    add(graph, library, STEPS[0], "slider")
    add(graph, library, STEPS[1], "total", "read", "slider")
    engine = ExecutionEngine(graph)
    engine.run_all()
    settle(qtbot, engine)
    path = tmp_path / "slider.flograph"
    old_flograph(True)
    save(path, graph, engine)
    old_flograph(False)
    (tmp_path / "source.txt").unlink()
    graph, engine = reopen(path, updated(library, READER))
    assert list(engine.cache.before) == ["read", "total"]
    graph.set_param("slider", "k", "3")
    engine.request_run(["slider", "total"])
    settle(qtbot, engine)
    assert value(engine, "slider") == [3]
    assert graph.nodes["read"].status is NodeStatus.ERROR
    assert engine.cache.get("total") is None
    # the failed step is in the history as one that made nothing
    failed, = [run for run in engine.history.all()[-1].nodes
               if run.outcome == "failed"]
    assert (failed.node_id, failed.output_bytes, failed.summary) == (
        "read", 0, "")
    assert value(engine, "read") == [7], "and the card still has it"


def test_freezing_one_keeps_the_figure_it_shows(qtbot, chain):
    """That is what Freeze is for, whatever has become of the figure."""
    path, now = chain
    graph, engine = reopen(path, now)
    commands.SetFrozenCommand(graph, "third", True).redo()
    assert engine.cache.has("third") and "third" not in engine.cache.before
    assert value(engine, "third") == [3]
    # the check gave what is below it the new figure
    assert engine.adopt(BELOW) == ["second"]
    ran = []
    engine.node_started.connect(lambda node_id, *_: ran.append(node_id))
    engine.run_all()
    settle(qtbot, engine)
    assert ran == ["dot", "goto", "from"] and value(engine, "from") == [3]
    graph.set_param("first", "k", "2")
    graph.set_param("third", "k", "5")
    engine.run_all()
    settle(qtbot, engine)
    assert value(engine, "second") == [1003] and value(engine, "third") == [3]

    # and it goes on saying whose figure it is
    for _ in range(2):
        save(path, graph, engine)
        assert in_file(path)["third"]["made"] == {"flograph": OLD,
                                                  "step": "1.0"}
        graph, engine = reopen(path, now)
        assert graph.nodes["third"].dirty and engine.cache.has("third")
        assert value(engine, "third") == value(engine, "from") == [3]


@pytest.mark.parametrize("how", [
    "undo", "undo redo", "undo redo undo", "reopen push",
    "reopen push undo", "reopen push undo redo"])
def test_unfreezing_it_does_not_make_it_current(qtbot, chain, how):
    path, now = chain
    graph, engine = reopen(path, now)
    undo = QtGui.QUndoStack()
    undo.push(commands.SetFrozenCommand(graph, "third", True))
    for step in how.split():
        if step == "reopen":
            save(path, graph, engine)
            graph, engine = reopen(path, now)
            undo.clear()
        elif step == "push":
            undo.push(commands.SetFrozenCommand(graph, "third", False))
        else:
            getattr(undo, step)()
        assert graph.nodes["third"].dirty
        assert engine.adopt(["third", "dot"]) == []
    engine.run_all()
    settle(qtbot, engine)
    assert value(engine, "third") == value(engine, "from") == [1003]
    assert engine.cache.get("third").made is None


def test_drop_output_lets_go_of_it_at_once(chain):
    path, now = chain
    graph, engine = reopen(path, now)
    let_go = []
    engine.output_released.connect(let_go.append)
    graph.set_drop_output("second", True)
    node = graph.nodes["second"]
    assert engine.cache.get("second") is None and let_go == ["second"]
    assert node.dirty and not node.released
    assert node.status is NodeStatus.IDLE
    assert value(engine, "third") == [3]


def test_stopping_a_run_leaves_the_rest_on_show(qtbot, chain):
    path, now = chain
    graph, engine = reopen(path, now)
    engine.run_all()
    engine.cancel()
    settle(qtbot, engine)
    assert list(engine.cache.before) == BELOW
    for node_id in BELOW:
        assert graph.nodes[node_id].status is NodeStatus.DONE


def test_one_that_cannot_be_read_back_is_only_gone(qtbot, chain):
    path, now = chain
    graph, engine = reopen(path, now)
    changes = {node_id: node.changes for node_id, node in graph.nodes.items()}
    lost = []
    engine.cache_load_failed.connect(lost.append)
    path.unlink()
    assert engine.warm_entries(["from"])
    qtbot.waitUntil(lambda: bool(lost), timeout=10000)
    # it, and what went by the same copy
    assert sorted(lost) == ["dot", "from", "goto", "third"]
    assert list(engine.cache.before) == ["second"]
    assert graph.nodes["third"].status is NodeStatus.IDLE
    assert not engine.cache.behind and not engine.active
    assert changes == {n: node.changes for n, node in graph.nodes.items()}


def test_it_is_not_when_the_sources_were_read(qtbot, tmp_path, library,
                                              old_flograph):
    ask = STEP.replace('"category": "Test"', '"category": "Connect"').replace(
        """[("a", "any", {"optional": True}),
                   ("b", "any", {"optional": True})]""", "[]")
    assert '"inputs": []' in ask
    library = updated(library)
    library.register(parse_spec(ask, STEPS[3], builtin=True))
    graph = Graph()
    add(graph, library, STEPS[3], "query").active = False
    add(graph, library, STEPS[0], "first")
    engine = ExecutionEngine(graph)
    engine.cache.set("query", {"value": [1]}, 0.1)
    graph.mark_clean("query")
    engine.run_all()
    settle(qtbot, engine)
    path = tmp_path / "query.flograph"
    save(path, graph, engine)
    _graph, engine = reopen(path, updated(library, STEPS[3]))
    assert list(engine.cache.before) == ["query"]
    said = []
    engine.nothing_to_run.connect(said.append)
    engine.run_all()
    settle(qtbot, engine)
    assert said[0].switched_off == 1 and said[0].last_read is None


def test_one_with_a_key_in_it_is_not_written_again(chain, library, tmp_path):
    path, now = chain
    key = "made-up-key-0123456789"
    graph, engine = reopen(path, library)
    engine.cache.set("third", {"value": [key]}, 0.1)
    graph.mark_clean("third")
    save(path, graph, engine)
    rewrite(path, from_before_that_was_said)

    graph, engine = reopen(path, now)
    assert value(engine, "third") == [key]
    graph.env = {"MY_API_KEY": key}
    save(tmp_path / "again.flograph", graph, engine)
    assert "third" not in in_file(tmp_path / "again.flograph")
    assert "second" in in_file(tmp_path / "again.flograph")


def test_flograph_run_leaves_them_where_they_are(chain):
    path, now = chain
    graph, engine = reopen(path, now, before_update=False)
    assert not engine.cache.before
    assert engine.cache.get("second") is None and engine.cache.has("first")


# ------------------------------------------------ what a check found the same

class TestAdopting:
    def test_they_are_current_again_and_say_who_made_them(self, qtbot, chain):
        path, now = chain
        graph, engine = reopen(path, now)
        assert engine.adopt(["first", *BELOW, "gone since"]) == BELOW
        ran = []
        engine.node_started.connect(lambda node_id, *_: ran.append(node_id))
        engine.run_all()
        settle(qtbot, engine)
        assert ran == []
        was = in_file(path)
        save(path, graph, engine)
        made = cache_persistence.saved_made(path)
        assert made.pop("first") == {"flograph": OLD, "step": "1.0"}
        assert made == {node_id: {
            "flograph": NOW, "step": "9.0" if node_id == "second" else "1.0",
            "was": [[OLD, was[node_id]["fingerprint"]]]} for node_id in made}
        graph, engine = reopen(path, now)
        assert not engine.cache.before
        assert not any(node.dirty for node in graph.nodes.values())

    def test_not_below_one_that_is_not(self, chain):
        path, now = chain
        graph, engine = reopen(path, now)
        assert engine.adopt(["third", "from"]) == []
        assert engine.adopt(["second", "dot"]) == ["second"]
        assert list(engine.cache.before) == BELOW[1:]
        assert graph.nodes["dot"].dirty and not graph.nodes["second"].dirty
        # what is not the same stays as the file had it, for the next check
        was = in_file(path)["third"]
        save(path, graph, engine)
        assert in_file(path)["third"]["fingerprint"] == was["fingerprint"]
        assert in_file(path)["third"]["made"] == was["made"]
        graph, engine = reopen(path, now)
        assert list(engine.cache.before) == BELOW[1:]
        assert engine.adopt(BELOW[1:]) == BELOW[1:]

    def test_not_one_that_lacks_an_output_it_has_now(self, qtbot, chain):
        """Whatever is wired to that would wait for it for good."""
        path, now = chain
        source = now.get(STEPS[1]).source
        for was, by_now in (
                ('[("value", "any")]', '[("value", "any"), ("rows", "any")]'),
                ("return [", 'return {"rows": [100], "value": ['),
                ("+ 1000]", "]}")):
            assert was in source
            source = source.replace(was, by_now)
        now.register(parse_spec(source, STEPS[1], builtin=True))
        graph, engine = reopen(path, now)
        assert engine.adopt(BELOW) == []
        add(graph, now, STEPS[3], "count")
        graph.connect("second", "rows", "count", "a")
        engine.run_all()
        settle(qtbot, engine)
        assert value(engine, "count") == [101]
        assert not any(node.dirty for node in graph.nodes.values())

    def test_not_below_one_that_has_run_since(self, qtbot, chain):
        """What was compared was made from what the file has."""
        path, now = chain
        graph, engine = reopen(path, now)
        engine.run_to("second")
        assert engine.active and "second" in engine.cache.before
        assert engine.adopt(BELOW) == [], "not while it is running"
        settle(qtbot, engine)
        assert not graph.nodes["second"].dirty
        assert engine.adopt(BELOW) == []

    def test_not_one_that_has_failed_since(self, chain):
        path, now = chain
        graph, engine = reopen(path, now)
        graph.set_status("third", NodeStatus.ERROR, "out of reach")
        assert engine.adopt(BELOW) == ["second"]

    def test_through_a_step_that_dropped_its_output(self, qtbot, tmp_path,
                                                    library, old_flograph):
        graph = Graph()
        add(graph, library, STEPS[0], "first")
        add(graph, library, STEPS[1], "dropped", "first").drop_output = True
        add(graph, library, STEPS[2], "one", "dropped")
        add(graph, library, STEPS[2], "two", "dropped")
        engine = ExecutionEngine(graph)
        engine.run_all()
        settle(qtbot, engine)
        path = tmp_path / "drops.flograph"
        old_flograph(True)
        save(path, graph, engine)
        old_flograph(False)
        now = updated(library, STEPS[1])

        graph, engine = reopen(path, now)
        dropped = graph.nodes["dropped"]
        assert list(engine.cache.before) == ["one", "two"] and dropped.dirty
        # one of its readers has to run, and it for that one
        assert engine.adopt(["one"]) == ["one"]
        assert dropped.dirty and not dropped.released
        assert engine.adopt(["two"]) == ["two"]
        assert not dropped.dirty and dropped.released
        assert dropped.status is NodeStatus.DONE

    @pytest.mark.parametrize("update", [[STEPS[0]], [STEPS[0], WRITER]])
    def test_an_updated_step_that_writes_does_so_again(
            self, qtbot, tmp_path, library, old_flograph, monkeypatch, update):
        """What it hands on is known without a run, and what it writes is
        not. That it keeps no result makes no difference."""
        monkeypatch.setattr(check_steps, "HANDS_ON", frozenset({WRITER}))
        file = tmp_path / "written"
        graph = Graph()
        add(graph, library, STEPS[0], "first")
        add(graph, library, WRITER, "write", "first",
            path=str(file)).drop_output = True
        add(graph, library, STEPS[1], "last", "write")
        engine = ExecutionEngine(graph)
        engine.run_all()
        settle(qtbot, engine)
        path = tmp_path / "writes.flograph"
        old_flograph(True)
        save(path, graph, engine)
        old_flograph(False)

        now = updated(library, *update, answers=0)
        graph, engine = reopen(path, now)
        same = check(path, now).same_ids()
        assert same == ["first", "last"]
        again = WRITER in update
        assert engine.adopt(same) == ["first", "last"][:1 if again else 2]
        engine.run_all()
        settle(qtbot, engine)
        assert file.read_text() == "[1]\n" * (2 if again else 1)

    def test_a_dropped_output_is_no_better_known_than_it_was(
            self, qtbot, tmp_path, library, old_flograph):
        graph = Graph()
        add(graph, library, STEPS[0], "one drop").drop_output = True
        add(graph, library, STEPS[3], "reader", "one drop")
        add(graph, library, STEPS[1], "later")
        graph.connect("one drop", "flow", "later", "flow")
        add(graph, library, STEPS[2], "another drop").drop_output = True
        add(graph, library, STEPS[3], "frozen", "another drop")
        engine = ExecutionEngine(graph)
        engine.run_all()
        settle(qtbot, engine)
        graph.nodes["frozen"].frozen = True
        path = tmp_path / "drops.flograph"
        old_flograph(True)
        save(path, graph, engine)
        old_flograph(False)
        # the frozen one speaks for what is above it, until that is edited
        graph, engine = reopen(path, updated(library, STEPS[1]))
        assert list(engine.cache.before) == ["later"]
        assert not graph.nodes["another drop"].dirty
        graph.set_param("another drop", "k", "5")
        assert engine.adopt(["later"]) == ["later"]
        assert graph.nodes["another drop"].dirty
        assert graph.nodes["frozen"].dirty


# --------------------------------------------------------------- in the window

@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    # what a window remembers goes in a file of its own
    monkeypatch.setattr(mainwindow, "QSettings", lambda *_args: QSettings(
        str(tmp_path / "settings.ini"), QSettings.IniFormat))

    def opened(path, registry):
        win = mainwindow.MainWindow(registry)
        win.confirm_close = False
        qtbot.addWidget(win)
        assert win.open_path(str(path), confirm=False)
        qtbot.waitUntil(lambda: not win._warm_watch_active, timeout=20000)
        return win
    return opened


def test_the_opening_line_says_so_first(chain, window, library, monkeypatch):
    path, now = chain
    win = window(path, now)
    said = ("Opened chain: 5 results are from before the update, checking "
            "what changes")
    assert win.status_message() == f"{said} · 1 node(s) restored from cache"
    rewrite(path, lambda _project, manifest: manifest["nodes"]["second"][
        "made"].update(flograph="0.2"))
    assert win.open_path(str(path), confirm=False)
    assert win.status_message().startswith(
        "Opened chain: 5 results are from a newer flograph · ")


def test_no_check_starts_for_what_it_can_not_compare(qtbot, chain, window):
    """What is left from before the update no longer stands next to what it
    was made from. A flow with a held step would be checked for nothing each
    time it is opened."""
    path, now = chain
    graph, engine = reopen(path, now)
    engine.run_to("second")
    settle(qtbot, engine)
    save(path, graph, engine)
    win = window(path, now)
    assert list(win.engine.cache.before) == BELOW[1:]
    assert win.status_message().startswith(
        "Opened chain: 4 results are from before the update · ")
    assert not win.what_changed.wanted(str(path))


def test_the_window_shows_them_as_out_of_date(qtbot, chain, window):
    path, now = chain
    win = window(path, now)
    assert list(win.engine.cache.before) == BELOW
    node = win.graph.nodes["third"]
    assert node.dirty and node.status is NodeStatus.DONE
    win.inspector_panel.show_node("third")
    assert not win.inspector_panel._stale.isHidden()
    assert "computed in" in win.inspector_panel._header.text()
    win.engine.refresh(["third"])
    assert not win.inspector_panel._stale.isHidden()
    win.resource_monitor._refresh()
    assert "(6 nodes)" in win.resource_monitor.toolTip()
    counts = GraphTab(win.engine)
    qtbot.addWidget(counts)
    counts.refresh()
    assert "6 cached  ·  5 stale" in counts.counts.text()
    # a source that fails is said to have kept what was made from it
    assert win._kept_without("first", False)
    win.graph.set_param("third", "k", "7")
    assert win.inspector_panel._stale.isHidden(), "an edit let go of it"
    assert win.open_path(str(path), confirm=False)
    win.inspector_panel.show_node("second")
    assert win.adopt_checked(["second"]) == ["second"]
    assert win.inspector_panel._stale.isHidden()
    assert not win.graph.nodes["second"].dirty


def test_nothing_is_adopted_from_what_another_window_saved(qtbot, chain,
                                                           window):
    """The check reads the file, and that has other figures in it by now."""
    path, now = chain
    win = window(path, now)
    graph, engine = reopen(path, now)
    graph.set_param("first", "k", "50")
    engine.run_all()
    settle(qtbot, engine)
    save(path, graph, engine)
    assert win.adopt_checked(BELOW) == []
    assert list(win.engine.cache.before) == BELOW
    path.unlink()
    assert win.adopt_checked(BELOW) == []


def test_a_save_from_this_window_is_no_other_file(qtbot, chain, window):
    path, now = chain
    win = window(path, now)
    had = path.stat().st_mtime_ns
    assert win._save()
    qtbot.waitUntil(lambda: win._cache_save_signals is None, timeout=20000)
    assert path.stat().st_mtime_ns != had
    assert win.adopt_checked(BELOW) == BELOW


def test_nothing_is_adopted_into_unsaved_work(chain, window, library):
    """What was recovered is not what the file has, and the check read the
    file."""
    path, now = chain
    win = window(path, now)
    edited = serialization.load(path, now)
    edited.set_param("third", "k", "7")
    win.show_unsaved_graph(edited, str(path), "", "Recovered")
    assert win.adopt_checked(BELOW) == []


def test_an_edit_that_was_recovered_is_not_the_update(chain, window, library):
    """No step was updated here. What the file has no result for in the
    recovered flow is missing because of the edit."""
    path, _now = chain
    win = window(path, library)
    edited = serialization.load(path, library)
    edited.set_param("third", "k", "7")
    win.show_unsaved_graph(edited, str(path), "", "Recovered")
    assert win.engine.cache.has("second")
    assert not win.engine.cache.before


def cards(qtbot, tmp_path, library, old_flograph, outputs=lambda had: had):
    """A flow with cards on the canvas and on a page, from before an update
    of all of its steps. `outputs`: what each result is to hold instead."""
    graph = Graph()
    cells = {"columns": ["region", "amount"],
             "rows": [["north", 1], ["south", 2], ["north", 3]]}
    add(graph, library, "flograph.io.table", "data", data=json.dumps(cells))
    shown = {
        "slicer": add(graph, library, "flograph.viz.slicer", "slicer", "data",
                      column="region"),
        "table": add(graph, library, "flograph.viz.show_table", "table",
                     "slicer"),
        "card": add(graph, library, "flograph.viz.card", "card", "slicer",
                    column="amount"),
        "choice": add(graph, library, "flograph.input.choice", "choice",
                      "data"),
        "slider": add(graph, library, "flograph.input.slider", "slider"),
        "linked": add(graph, library, "flograph.io.table", "linked",
                      "slicer"),
        "web": add(graph, library, "flograph.viz.show_web", "web", "card"),
        "report": add(graph, library, "flograph.viz.report_card", "report",
                      "table", "card", text="![[a]] and ![[b]]"),
    }
    page = graph.add_page(Page(id="page", title="Page"))
    for node_id, node in shown.items():
        graph.add_tile(page.id, Tile(id=f"tile-{node_id}", node_id=node_id,
                                     port=node.spec.outputs[0].name))
    engine = ExecutionEngine(graph)
    engine.run_all()
    settle(qtbot, engine)
    for node_id in graph.nodes:
        engine.cache.set(
            node_id, outputs(engine.cache.outputs_for(node_id)), 0.1)
    path = tmp_path / "cards.flograph"
    old_flograph(True)
    save(path, graph, engine)
    old_flograph(False)
    return path, updated(library, *{node.type_id
                                    for node in graph.nodes.values()})


@pytest.mark.parametrize("ports", ["first only", "another name", "none"])
def test_no_card_minds_what_an_old_result_lacks(qtbot, tmp_path, library,
                                                old_flograph, window, ports):
    """The new edition of a step can have an output the old one had not."""
    def outputs(had):
        first = next(iter(had))
        return {"first only": {first: had[first]},
                "another name": {"old_name": had[first]}, "none": {}}[ports]

    win = window(*cards(qtbot, tmp_path, library, old_flograph, outputs))
    graph = win.graph
    assert win.engine.cache.before.keys() == graph.nodes.keys()
    win.page_bar.select_page("page")
    for node_id in graph.nodes:
        win.inspector_panel.show_node(node_id)
        win._add_view_actions(QMenu(), node_id)
        win._refresh_node_card(node_id)
    qtbot.wait(50)      # what cards put off until they are in sight
    win.engine.run_all()
    settle(qtbot, win.engine)
    assert not win.engine.cache.before
    assert win.engine.cache.outputs_for("card") == {"value": 6}


def test_a_card_that_is_used_does_what_it_does_without_them(
        qtbot, tmp_path, library, old_flograph, window, monkeypatch):
    """A slicer and a slider moved in the window, before anything has run."""
    path, now = cards(qtbot, tmp_path, library, old_flograph)
    register = cache_persistence.register_cache
    seen = []
    for with_them in (False, True):
        monkeypatch.setattr(
            cache_persistence, "register_cache",
            lambda *args, before_update, on=with_them: register(
                *args, before_update=on))
        win = window(path, now)
        engine, graph = win.engine, win.graph
        assert bool(engine.cache.before) == with_them
        ran, steps = [], []
        engine.node_started.connect(lambda node_id, *_: ran.append(node_id))

        def note():
            settle(qtbot, engine)
            steps.append((sorted(ran), {
                node_id: (dict(node.params), node.dirty,
                          {name: str(what) for name, what in
                           engine.cache.outputs_for(node_id).items()}
                          if engine.cache.has(node_id) else None)
                for node_id, node in graph.nodes.items()}))
            ran.clear()

        note()
        for node_id, param, to in (("slider", "value", 7.0),
                                   ("slicer", "selected", '["north"]'),
                                   ("choice", "value", "south")):
            win.undo_stack.push(commands.SetParamCommand(
                graph, node_id, param, to))
            (win._on_slicer_changed if node_id == "slicer"
             else win._on_control_changed)(node_id)
            note()
        win.engine.run_all()
        note()
        assert engine.cache.outputs_for("card") == {"value": 4}
        seen.append(steps)
    for without, with_too in zip(*seen):
        assert with_too == without
