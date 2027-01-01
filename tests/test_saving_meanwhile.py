"""Two who save one file: a colleague on a shared drive, or a second window.
What is on the disk afterwards is always one of the two as a whole, and
nothing anybody typed goes without a question (engine.meanwhile)."""
import errno
import os
import threading
import time
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from flograph.core import Frame, Graph, NodeRegistry, Page, container
from flograph.core import serialization
from flograph.core.container import (
    FileInUse, NotThere, ReadOnly, SavedMeanwhile, stamp)
from flograph.core.managed_folder import FILES_PARAM
from flograph.engine import cache_persistence as cp
from flograph.engine import meanwhile, take_over
from flograph.engine.cache import OutputCache
from flograph.engine.meanwhile import AlreadyThere, OtherSettings, TheirResults
from flograph.engine.scheduler import RunFlags

from .reader_flow import opened

CONSTANT = "flograph.util.constant"


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


class Writer:
    """Somebody with the file open: the flow, its results, and the state the
    file was in at that moment."""

    def __init__(self, path, registry):
        self.path = str(path)
        self.graph, self.cache = opened(self.path, registry)
        self.stamp = stamp(self.path)
        self.skipped = []

    def type(self, name, value):
        self.graph.set_param(self.step(name), "value", value)

    def step(self, name):
        return next(node.id for node in self.graph.nodes.values()
                    if node.label == name)

    def run(self, name, value, at=None):
        self.cache.set(self.step(name), {"value": value}, 0.1)
        if at is not None:
            self.cache.get(self.step(name)).timestamp = at

    def plan(self):
        return cp.plan_project_save(self.graph, self.cache)

    def save(self, **options):
        saved = meanwhile.save(self.path, self.plan(), expected=self.stamp,
                               skipped=self.skipped, **options)
        self.stamp = saved.stamp
        return saved

    def take_over(self, problem):
        """What the window does then, before it saves once more."""
        flags = RunFlags(self.graph)
        flow = take_over.merged(
            self.graph, self.cache, take_over.in_file(
                self.graph, problem.file, flags, problem.gone), flags)
        self.graph, self.cache = flow.graph, flow.cache
        self.stamp = problem.stamp or self.stamp


@pytest.fixture
def path(tmp_path, registry):
    graph, cache = Graph(), OutputCache()
    for name in ("Prices", "Targets"):
        node = graph.add_node(registry.instantiate(CONSTANT))
        graph.set_label(node.id, name)
        graph.set_param(node.id, "value", "1")
        cache.set(node.id, {"value": f"{name} at first"}, 0.1)
        cache.get(node.id).timestamp = 1000.0
        node.dirty = False
    file = tmp_path / "flow.flograph"
    cp.write_project(file, cp.plan_project_save(graph, cache))
    return file


@pytest.fixture
def two(path, registry):
    return Writer(path, registry), Writer(path, registry)


def _inside(path, registry):
    """What the settings are, and the results, by the name of the step. Fails
    if the file isn't whole."""
    with zipfile.ZipFile(path) as bundle:
        assert bundle.testzip() is None
    graph, cache = serialization.load(path, registry), OutputCache()
    return ({node.label: node.params["value"]
             for node in graph.nodes.values() if "value" in node.params},
            {graph.nodes[n].label: cache.outputs_for(n)["value"]
             for n in cp.register_cache(graph, cache, path)})


def _inside_of(path, registry):
    """The results of steps of any kind, by name."""
    graph, cache = opened(path, registry)
    return {node.label: cache.outputs_for(step)
            for step, node in graph.nodes.items()}


def _helpers(path):
    return [p.name for p in path.parent.iterdir() if p.name != path.name]


# ----------------------------------------------- what counts as somebody's work

def test_looking_around_is_nobody_s_work(path, registry):
    graph = serialization.load(path, registry)
    before = stamp(path)
    graph.canvas_views = {"": [1.5, 20.0, 30.0]}
    node = next(iter(graph.nodes.values()))
    node.pos = (float(int(node.pos[0])), float(int(node.pos[1])))
    cp.write_project(path, cp.plan_project_save(graph, OutputCache()))
    assert stamp(path).content != before.content
    assert stamp(path).settings == before.settings != ""


@pytest.mark.parametrize("change", [
    lambda graph, node: graph.set_param(node.id, "value", "2"),
    lambda graph, node: graph.set_label(node.id, "Other"),
    lambda graph, node: graph.remove_node(node.id),
    lambda graph, node: graph.add_page(Page(id="p")),
    lambda graph, node: graph.add_frame(Frame(id="f")),
    lambda graph, node: graph.set_frozen(node.id, True),
], ids=["a setting", "a name", "a step gone", "a page", "a frame", "frozen"])
def test_what_somebody_did_is(path, registry, change):
    graph = serialization.load(path, registry)
    before = stamp(path).settings
    change(graph, next(iter(graph.nodes.values())))
    cp.write_project(path, cp.plan_project_save(graph, OutputCache()))
    assert stamp(path).settings not in (before, "")


def test_a_wire_pulled_out_and_put_back_is_the_same_wire(registry):
    graph = Graph()
    one = graph.add_node(registry.instantiate("flograph.io.table"))
    other = graph.add_node(registry.instantiate("flograph.transform.sort"))

    def written():
        return container.settings_of(
            container.as_written(serialization.graph_to_dict(graph)))
    wire, _ = graph.connect(one.id, one.spec.outputs[0].name,
                            other.id, other.spec.inputs[0].name)
    before = written()
    graph.disconnect(wire.id)
    assert written() != before
    graph.connect(one.id, one.spec.outputs[0].name,
                  other.id, other.spec.inputs[0].name)
    assert written() == before


def test_a_file_kept_inside_the_flow_counts(registry):
    graph = Graph()
    node = graph.add_node(registry.instantiate("flograph.io.table"))

    def written(encoded):
        node.params[FILES_PARAM] = {"a.csv": encoded}
        return container.settings_of(
            container.as_written(serialization.graph_to_dict(graph)))
    assert written("QQ==") == written("QQ==") != written("Qg==")


def test_a_save_knows_the_settings_it_wrote(two):
    mine, _ = two
    mine.type("Prices", "7")
    assert mine.save().stamp == stamp(mine.path)
    assert mine.stamp.settings


# --------------------------------------------------------------- the first look

def test_nobody_else_was_there(two, path, registry):
    mine, _ = two
    for value in ("2", "3"):
        mine.type("Prices", value)
        saved = mine.save()
        assert saved.stamp == stamp(path)
    assert _inside(path, registry)[0]["Prices"] == "3"
    assert _helpers(path) == []


def test_they_typed_something_else(two, path, registry):
    mine, theirs = two
    mine.type("Prices", "mine")
    theirs.type("Targets", "theirs")
    theirs.save()
    with pytest.raises(OtherSettings) as asked:
        mine.save()
    assert asked.value.stamp == theirs.stamp
    assert asked.value.differs.steps == (mine.step("Prices"),
                                         mine.step("Targets"))
    assert _inside(path, registry)[0] == {"Prices": "1", "Targets": "theirs"}
    assert _helpers(path) == []
    # the answer holds for the file that was asked about
    mine.stamp = asked.value.stamp
    mine.save()
    assert _inside(path, registry)[0] == {"Prices": "mine", "Targets": "1"}


def test_an_answer_does_not_hold_for_a_third_save(two, path, registry):
    mine, theirs = two
    mine.type("Prices", "mine")
    theirs.type("Targets", "theirs")
    theirs.save()
    with pytest.raises(OtherSettings) as asked:
        mine.save()
    theirs.type("Targets", "theirs again")
    theirs.save()
    mine.stamp = asked.value.stamp
    with pytest.raises(OtherSettings):
        mine.save()
    assert _inside(path, registry)[0]["Targets"] == "theirs again"


def test_they_only_ran_it_and_i_typed(two, path, registry):
    """No question, and nothing is written yet: the file gets both."""
    mine, theirs = two
    mine.cache.materialize(mine.step("Targets"))
    theirs.run("Targets", "newer", at=2000.0)
    theirs.save()
    mine.type("Prices", "mine")
    with pytest.raises(TheirResults) as told:
        mine.save()
    assert not isinstance(told.value, OtherSettings)
    assert told.value.stamp == theirs.stamp == stamp(path)
    mine.take_over(told.value)
    mine.save(taken_over=True)
    settings, results = _inside(path, registry)
    assert settings == {"Prices": "mine", "Targets": "1"}
    assert results["Targets"] == "newer"


def test_they_only_ran_it_and_i_did_nothing(two, path, registry):
    mine, theirs = two
    theirs.run("Targets", "newer", at=2000.0)
    theirs.save()
    before = path.read_bytes()
    with pytest.raises(TheirResults) as told:
        mine.save()
    mine.take_over(told.value)
    with pytest.raises(AlreadyThere) as told:
        mine.save(taken_over=True)
    assert told.value.stamp == theirs.stamp
    assert path.read_bytes() == before


def test_my_figures_are_the_newer_ones(two, path, registry):
    mine, theirs = two
    theirs.run("Targets", "newer", at=2000.0)
    theirs.run("Prices", "newer", at=2000.0)
    theirs.save()
    mine.run("Targets", "newest", at=3000.0)
    _save_after_theirs(mine)
    assert _inside(path, registry)[1] == {"Targets": "newest",
                                          "Prices": "newer"}


def test_an_older_flograph_puts_its_results_back(two, path, registry):
    """It never looks at the file, so what it had from before goes over mine.
    That my result is still the one I saved, and theirs is another one, is no
    sign that theirs is newer."""
    mine, theirs = two
    for name in ("Prices", "Targets"):
        assert theirs.cache.materialize(theirs.step(name))
        mine.run(name, "newer", at=2000.0)
    mine.save()
    cp.write_project(path, theirs.plan())
    assert _inside(path, registry)[1]["Targets"] == "Targets at first"
    assert _save_after_theirs(mine)
    assert _inside(path, registry)[1] == {"Prices": "newer",
                                          "Targets": "newer"}


def _save_after_theirs(mine):
    """The whole way. Whether there was anything to write."""
    with pytest.raises(TheirResults) as told:
        mine.save()
    mine.take_over(told.value)
    try:
        mine.save(taken_over=True)
    except AlreadyThere:
        return False
    return True


def test_both_typed_the_same(two, path, registry):
    mine, theirs = two
    for each in two:
        each.type("Prices", "both")
    theirs.save()
    assert not _save_after_theirs(mine)
    mine.run("Prices", "worked out here", at=3000.0)
    mine.save()
    assert _inside(path, registry)[0]["Prices"] == "both"


@pytest.mark.parametrize("left", [(), ("Prices",)], ids=["none", "one"])
def test_they_saved_it_without_the_results(two, path, registry, left):
    """After Reset Caches, or a change that was taken back. The settings are
    the same, and the figures are only here now."""
    mine, theirs = two
    for name in ("Prices", "Targets"):
        assert mine.cache.materialize(mine.step(name))
        if name not in left:
            theirs.cache.evict(theirs.step(name))
    theirs.save()
    assert set(_inside(path, registry)[1]) == set(left)
    assert _save_after_theirs(mine)
    assert _inside(path, registry)[1] == {
        "Prices": "Prices at first", "Targets": "Targets at first"}


@pytest.mark.parametrize("last_year", ["2025", "", None])
def test_results_that_names_in_another_folder_led_to(tmp_path, registry,
                                                     last_year):
    """The names without a folder start beside the flow here since today. What
    they have was read in last year's: that is another file, and what was made
    from it goes with it. The rest of theirs is as good as ever. With the same
    folder, or if their file doesn't say, all of it is."""
    graph = Graph()
    sales, order, prices, targets = (
        graph.add_node(registry.instantiate(type_id)) for type_id in (
            "flograph.io.read_csv", "flograph.transform.sort", CONSTANT,
            CONSTANT))
    for node, name in ((sales, "Sales"), (order, "Sorted"),
                       (prices, "Prices"), (targets, "Targets")):
        graph.set_label(node.id, name)
    graph.set_param(sales.id, "path", "data/sales.csv")
    graph.connect(sales.id, "table", order.id, "table")
    graph.starts_from = last_year and str(tmp_path / last_year)
    # one that a wire or a variable brought: only the record has its name
    read = {"when": 1.0, "reads": [{
        "kind": "file", "sig": [1, 2], "as": "prices.csv",
        "path": str(tmp_path / "2025" / "prices.csv")}]}

    def ran(writer, value, at):
        for node_id in writer.graph.nodes:
            writer.cache.set(node_id, {"table": value}, 0.1)
            writer.cache.get(node_id).timestamp = at
            writer.graph.mark_clean(node_id)
        writer.cache.reads[prices.id] = read
    path = tmp_path / "2026" / "flow.flograph"
    path.parent.mkdir()
    cp.write_project(path, cp.plan_project_save(graph, OutputCache()))
    mine, theirs = Writer(path, registry), Writer(path, registry)
    mine.graph.set_starts_from("")
    ran(mine, "mine", 2000.0)
    ran(theirs, "theirs", 3000.0)
    theirs.save()
    if last_year is None:       # as an earlier flograph has it
        assert stamp(path).flow.get("starts_from") is None
    _save_after_theirs(mine)
    results = {name: value["table"] for name, value in _inside_of(
        path, registry).items()}
    old = "mine" if last_year else "theirs"
    assert results == {"Sales": old, "Sorted": old, "Prices": old,
                       "Targets": "theirs"}
    assert not any(node.dirty for node in mine.graph.nodes.values())


def test_a_result_that_is_nowhere_any_more(two, path):
    """It was only in the file, and there it isn't any more."""
    mine, theirs = two
    step = mine.step("Targets")
    assert mine.cache.materialize(mine.step("Prices"))
    theirs.cache.evict(step)
    theirs.save()
    with pytest.raises(TheirResults) as told:
        mine.save()
    assert [each for each, _where in told.value.gone] == [step]
    mine.take_over(told.value)
    assert not mine.cache.has(step) and mine.graph.nodes[step].dirty


def test_a_step_that_reads_a_file_and_keeps_no_result(two, path):
    """When it was read is all there is to go by."""
    mine, theirs = two
    step = mine.step("Targets")
    for each in two:
        each.cache.evict(step)
        each.graph.set_drop_output(step, True)
        each.graph.mark_clean(step)
        each.cache.reads[step] = {"when": 1000.0, "reads": []}
    theirs.save()
    assert not _save_after_theirs(mine)
    mine.cache.reads[step] = {"when": 3000.0, "reads": []}
    mine.save(taken_over=True)


def test_a_wrong_clock_changes_nothing(two, path, registry):
    mine, theirs = two
    theirs.type("Targets", "theirs")
    theirs.save()
    for when in (1.0, time.time() + 90000):
        os.utime(path, (when, when))
        mine.type("Prices", "mine")
        with pytest.raises(OtherSettings):
            mine.save()
    assert _inside(path, registry)[0]["Targets"] == "theirs"


def test_only_the_time_of_the_file_is_another(two, path):
    """A sync program does that, and a virus scanner."""
    mine, _ = two
    os.utime(path, (1.0, 1.0))
    mine.type("Prices", "mine")
    mine.save()


# ------------------------------------- the same flow, from two editions of it

GROUP = "flograph.transform.group_by"


@pytest.fixture
def older(path, registry):
    """The file as an earlier flograph wrote it: with a step that has more
    settings by now than it knew of, and nothing of an order of dates."""
    graph = serialization.load(path, registry)
    node = graph.add_node(registry.instantiate(GROUP))
    graph.set_label(node.id, "Sales by region")
    graph.set_param(node.id, "by", "region")
    _write_as_older(path, graph)
    return path


def _write_as_older(path, graph, without=("results",), **params):
    data = serialization.graph_to_dict(graph)
    data["graph"].pop("date_order", None)
    for node in data["graph"]["nodes"]:
        if node["type"] == GROUP:
            node["params"].update(params)
            for name in without:
                node["params"].pop(name, None)
    plan = cp.plan_project_save(graph, OutputCache())
    plan.project = data
    cp.write_project(path, plan)


def _opened(path, registry, order="day"):
    """In a window, which chooses an order for a flow that has none."""
    writer = Writer(path, registry)
    if not writer.graph.date_order:
        writer.graph.set_date_order(order)
        writer.stamp = replace(writer.stamp, flow={
            **writer.stamp.flow, "date_order": order})
    return writer


def test_they_only_opened_and_saved_an_older_file(older, registry):
    """That writes down what an edition has added, and nobody changed it."""
    mine, theirs = _opened(older, registry), _opened(older, registry)
    theirs.save()
    assert stamp(older).settings != mine.stamp.settings
    mine.type("Prices", "mine")
    _save_after_theirs(mine)
    assert _inside(older, registry)[0]["Prices"] == "mine"


def test_an_older_flograph_only_opened_and_saved_it(older, registry):
    """And that one leaves out what it doesn't know."""
    theirs = _opened(older, registry)
    theirs.save()
    mine = _opened(older, registry)
    _write_as_older(older, theirs.graph)
    assert not _save_after_theirs(mine)
    mine.type("Prices", "mine")
    mine.save()


@pytest.mark.parametrize("change", [
    {"results": "something else"}, {"by": "town"}],
    ids=["what has a new setting", "another"])
def test_only_what_they_changed_is_named(older, registry, change):
    mine, theirs = _opened(older, registry), _opened(older, registry)
    theirs.type("Prices", "theirs")
    theirs.save()
    with pytest.raises(OtherSettings) as asked:
        mine.save()
    assert asked.value.differs.steps == (mine.step("Prices"),)
    for name, value in change.items():
        theirs.graph.set_param(theirs.step("Sales by region"), name, value)
    theirs.save()
    with pytest.raises(OtherSettings) as asked:
        mine.save()
    assert asked.value.differs.steps == (mine.step("Prices"),
                                         mine.step("Sales by region"))


def test_a_step_i_deleted_has_its_defaults_still(older, registry):
    mine, theirs = _opened(older, registry), _opened(older, registry)
    gone = mine.step("Sales by region")
    defaults = mine.plan().defaults
    mine.graph.remove_node(gone)
    theirs.save()
    plan = mine.plan
    mine.plan = lambda: replace(plan(), defaults={**defaults,
                                                  **plan().defaults})
    _save_after_theirs(mine)
    assert "Sales by region" not in _inside(older, registry)[0]


def test_their_pc_writes_dates_the_other_way(older, registry):
    """That is no setting that opening put in here: 03/04 is another day."""
    mine = _opened(older, registry, "day")
    _opened(older, registry, "month").save()
    mine.type("Prices", "mine")
    with pytest.raises(OtherSettings) as asked:
        mine.save()
    assert asked.value.differs == meanwhile.Differences(
        (mine.step("Prices"),), dates=True)


def test_their_names_start_from_another_folder(older, registry, tmp_path):
    """It is said from which, "" for the one the flow is in."""
    mine, theirs = _opened(older, registry), _opened(older, registry)
    theirs.graph.starts_from = ""
    theirs.save()
    mine.graph.starts_from = str(tmp_path)
    mine.stamp = replace(mine.stamp, flow={
        **mine.stamp.flow, "starts_from": str(tmp_path)})
    with pytest.raises(OtherSettings) as asked:
        mine.save()
    assert asked.value.differs == meanwhile.Differences(
        starts=("", str(tmp_path)))


def test_nothing_of_theirs_is_run_to_compare_it(older, registry, tmp_path):
    """Nobody has allowed that file to run anything here."""
    mine = _opened(older, registry)
    ran = tmp_path / "ran"
    theirs = _opened(older, registry)
    node = theirs.graph.nodes[theirs.step("Sales by region")]
    node.code_override = f"open({str(ran)!r}, 'w').close()\n{node.source}"
    theirs.save()
    with pytest.raises(OtherSettings) as asked:
        mine.save()
    assert asked.value.differs.steps == (mine.step("Sales by region"),)
    assert not ran.exists()


def test_a_picture_that_was_pasted_is_compared_and_not_kept(path, registry):
    graph = serialization.load(path, registry)
    step = next(iter(graph.nodes))
    sums = []
    for picture in ("a" * 50_000, "a" * 49_999 + "b"):
        graph.set_param(step, "value", picture)
        cp.write_project(path, cp.plan_project_save(graph, OutputCache()))
        now = stamp(path)
        sums.append(now.settings)
        assert len(repr(now.flow)) < 10_000
    assert sums[0] != sums[1]


def test_a_file_that_has_not_arrived_yet(two, path):
    mine, _ = two
    whole = path.read_bytes()
    path.write_bytes(whole[:len(whole) // 2])
    mine.type("Prices", "mine")
    with pytest.raises(OtherSettings) as asked:
        mine.save()
    assert asked.value.differs is None
    assert path.read_bytes() == whole[:len(whole) // 2]


# ------------------------------------------------- while mine is being written

def _come_in(monkeypatch, name, theirs, owner=container, times=1):
    """`theirs` saves each time `name` is about to be called, `times` times."""
    real, left = getattr(owner, name), [times]

    def first_they(*args, **options):
        if left[0]:
            left[0] -= 1
            theirs()
        return real(*args, **options)
    monkeypatch.setattr(owner, name, first_they)


@pytest.mark.parametrize("owner, name", [
    (cp, "write_project"),              # between my two looks
    (cp, "_write_planned_blobs"),       # while mine is being written
    (container, "replace_file"),        # mine is written, not yet in place
])
def test_they_save_during_mine(two, path, registry, monkeypatch, owner, name):
    mine, theirs = two
    mine.type("Prices", "mine")
    theirs.type("Targets", "theirs")

    def save_theirs():
        cp_write(path, theirs.plan())
    cp_write = cp.write_project
    _come_in(monkeypatch, name, save_theirs, owner)
    with pytest.raises(OtherSettings):
        mine.save()
    assert _inside(path, registry)[0] == {"Prices": "1", "Targets": "theirs"}
    assert _helpers(path) == []


def test_they_only_ran_it_during_mine(two, path, registry, monkeypatch):
    """Then it is as if they had done so before it."""
    mine, theirs = two
    mine.cache.materialize(mine.step("Targets"))
    mine.type("Prices", "mine")
    theirs.run("Targets", "newer", at=2000.0)
    write = cp.write_project
    _come_in(monkeypatch, "replace_file",
             lambda: write(path, theirs.plan()))
    assert _save_after_theirs(mine)
    settings, results = _inside(path, registry)
    assert settings["Prices"] == "mine" and results["Targets"] == "newer"
    assert _helpers(path) == []


def test_somebody_who_never_stops_saving(two, path, registry, monkeypatch):
    """It is given up only where nothing of theirs is to be seen: a program
    that puts back the file as it was."""
    mine, _theirs = two
    mine.type("Prices", "mine")
    writer = cp.write_project

    def never(*_args, **_options):
        raise SavedMeanwhile(mine.stamp)
    monkeypatch.setattr(cp, "write_project", never)
    before = path.read_bytes()
    with pytest.raises(FileInUse):
        mine.save()
    monkeypatch.setattr(cp, "write_project", writer)
    assert path.read_bytes() == before
    mine.save()


def test_they_save_while_mine_waits_for_a_reader(two, path, registry,
                                                 monkeypatch):
    """The file is in use, by the one who is about to save it."""
    mine, theirs = two
    mine.type("Prices", "mine")
    theirs.type("Targets", "theirs")
    replace, sleep, tries = os.replace, time.sleep, []

    def busy(tmp, target):
        tries.append(tmp)
        raise PermissionError(errno.EACCES, "in use", str(target))

    def they_save(seconds):
        if tries:                       # and not at an earlier wait
            monkeypatch.setattr(os, "replace", replace)
            monkeypatch.setattr(time, "sleep", sleep)
            theirs.save()
    monkeypatch.setattr(os, "replace", busy)
    monkeypatch.setattr(time, "sleep", they_save)
    monkeypatch.setattr(container, "_READERS_BLOCK_SWAP", True)
    with pytest.raises(OtherSettings):
        mine.save()
    assert len(tries) == 1
    assert _inside(path, registry)[0]["Targets"] == "theirs"


def test_they_come_between_my_last_look_and_the_swap(two, path, registry,
                                                     monkeypatch):
    """That is a millisecond, and they have to wait for it."""
    mine, theirs = two
    mine.type("Prices", "mine")
    theirs.type("Targets", "theirs")
    real, ends = os.replace, []

    def save():
        try:
            ends.append(theirs.save())
        except Exception as exc:
            ends.append(exc)
    thread = threading.Thread(target=save)

    def swap(tmp, target):
        monkeypatch.setattr(os, "replace", real)
        thread.start()
        thread.join(1.0)                # time enough, if nothing held them
        real(tmp, target)
    monkeypatch.setattr(os, "replace", swap)
    monkeypatch.setattr(container, "TURN_S", 60.0)
    mine.save()
    thread.join()
    assert isinstance(ends[0], OtherSettings)
    assert _inside(path, registry)[0] == {"Prices": "mine", "Targets": "1"}
    assert _helpers(path) == []


def test_a_turn_that_a_crash_left_taken(two, path, registry, monkeypatch):
    """It is waited for, and not for long. On Windows it goes by itself."""
    mine, _ = two
    left = path.with_name(f"{path.name}.~{0:010}.tmp")
    left.touch()
    monkeypatch.setattr(container, "TURN_S", 0.05)
    mine.type("Prices", "mine")
    with pytest.raises(FileInUse):
        mine.save(patience=0)           # the window doesn't wait at all
    mine.save()
    assert _inside(path, registry)[0]["Prices"] == "mine"
    assert _helpers(path) == []


def test_two_at_the_very_same_time(two, path, registry):
    """Whoever is second is asked, and the file is one of the two."""
    start = threading.Barrier(2)
    ends = {}
    for each, name in zip(two, ("Prices", "Targets")):
        each.type(name, "changed")

    def save(each):
        start.wait()
        try:
            ends[each] = each.save()
        except Exception as exc:
            ends[each] = exc
    threads = [threading.Thread(target=save, args=(each,)) for each in two]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    settings = _inside(path, registry)[0]
    assert sorted(settings.values()) == ["1", "changed"]
    first = [each for each in two if isinstance(ends[each], meanwhile.Saved)]
    assert len(first) == 1 and stamp(path) == first[0].stamp
    assert _helpers(path) == []


# ------------------------------------------------ a file that can't be written

def test_the_file_is_gone(two, path):
    mine, _ = two
    path.unlink()
    with pytest.raises(NotThere) as told:
        mine.save()
    assert told.value.folder
    assert not path.exists()            # it isn't put back without a word


def test_the_folder_is_gone(two, path, tmp_path):
    mine, _ = two
    tmp_path.rename(tmp_path.with_name(f"{tmp_path.name} away"))
    with pytest.raises(NotThere) as told:
        mine.save()
    assert not told.value.folder


@pytest.mark.parametrize("where", ["write_project", "_write_planned_blobs",
                                   "stored_stamps"])
def test_the_folder_goes_during_the_save(two, path, tmp_path, monkeypatch,
                                         where):
    mine, _ = two
    mine.type("Prices", "mine")

    def goes(*_args, **_options):
        monkeypatch.setattr(container, "folder_is_there", lambda _: False)
        raise OSError(errno.EIO, "the network name is gone")
    monkeypatch.setattr(cp, where, goes)
    with pytest.raises((NotThere, TheirResults)):
        mine.save()


#: what Windows says of a drive on the network that is no longer there
AWAY = (59, 64, 121, 1231)


def _away(path, code):
    problem = OSError(errno.EINVAL, "as Windows puts it", str(path))
    problem.winerror = code         # there is no such thing on another system
    return problem


@pytest.mark.parametrize("where", ["open_to_read", "replace_file"])
@pytest.mark.parametrize("code", AWAY)
def test_the_drive_is_back_a_moment_later(two, path, monkeypatch, code, where):
    """Windows says it once, and connects again for whoever looks next."""
    mine, _ = two
    mine.type("Prices", "mine")
    real, said = getattr(container, where), []

    def away(*args, **options):
        if said:
            return real(*args, **options)
        said.append(code)
        raise _away(path, code)
    monkeypatch.setattr(container, where, away)
    with pytest.raises(NotThere) as told:
        mine.save()
    assert not told.value.folder        # not that the file has gone from it
    mine.save()


def test_a_folder_of_results_beside_it_can_t_be_looked_at(two, path, registry,
                                                          monkeypatch):
    """The file is in place by then, and that is what counts."""
    mine, _ = two
    mine.type("Prices", "mine")
    is_dir = Path.is_dir

    def away(folder, **options):
        if folder.name.endswith(".cache"):
            raise _away(folder, 64)
        return is_dir(folder, **options)
    monkeypatch.setattr(Path, "is_dir", away)
    mine.save()
    assert _inside(path, registry)[0]["Prices"] == "mine"


def test_a_folder_of_results_beside_it_goes_into_the_file(two, path):
    mine, _ = two
    mine.type("Prices", "mine")
    assert not mine.save().folded
    beside = path.with_name(f"{path.name}.cache")
    beside.mkdir()
    mine.type("Prices", "mine again")
    assert mine.save().folded
    assert not beside.exists()


def test_a_file_that_can_only_be_read(two, path, monkeypatch):
    mine, _ = two
    before = path.read_bytes()
    path.chmod(0o444)
    # root may write to it all the same
    monkeypatch.setattr(os, "access", lambda *_: False)
    try:
        with pytest.raises(ReadOnly):
            mine.save()
    finally:
        path.chmod(0o644)
    assert path.read_bytes() == before and _helpers(path) == []


def test_a_folder_nothing_can_be_put_in(two, path, monkeypatch):
    mine, _ = two

    def refuse(*_args, **_options):
        raise PermissionError(errno.EACCES, "no", str(path))
    monkeypatch.setattr(container.zipfile, "ZipFile", _only_reading(refuse))
    with pytest.raises(ReadOnly):
        mine.save()


def _only_reading(refuse):
    real = zipfile.ZipFile

    class Reading(real):
        def __init__(self, file, mode="r", *args, **options):
            if mode != "r":
                refuse()
            super().__init__(file, mode, *args, **options)
    return Reading


def test_a_full_disk(two, path, registry, monkeypatch):
    mine, _ = two
    before = path.read_bytes()
    mine.type("Prices", "mine")

    def full(*_args, **_options):
        raise OSError(errno.ENOSPC, "no space left on device")
    monkeypatch.setattr(cp, "_write_planned_blobs", full)
    with pytest.raises(OSError) as told:
        mine.save()
    assert told.value.errno == errno.ENOSPC
    assert not isinstance(told.value, (NotThere, ReadOnly))
    assert path.read_bytes() == before and _helpers(path) == []


def _held(monkeypatch, path, times):
    """The next `times` times somebody opens the file, another program has
    it. How often that is still to come."""
    left = [times]

    def opened(file, *args, **options):
        if left[0] and os.fspath(file) == str(path):
            left[0] -= 1
            raise PermissionError(errno.EACCES, "in use", str(file))
        return open(file, *args, **options)
    monkeypatch.setattr(container, "open", opened, raising=False)
    monkeypatch.setattr(container, "_READERS_BLOCK_SWAP", True)
    return left


def test_a_file_held_for_a_moment(two, path, registry, monkeypatch):
    """A virus scanner or a sync program: it is waited for."""
    mine, theirs = two
    theirs.type("Targets", "theirs")
    theirs.save()
    mine.type("Prices", "mine")
    left = _held(monkeypatch, path, 20)
    with pytest.raises(OtherSettings):
        mine.save()
    assert left == [0]


def test_a_file_held_for_good(two, path, monkeypatch):
    """Never taken for one that is as it was."""
    mine, _ = two
    before = path.read_bytes()
    mine.type("Prices", "mine")
    _held(monkeypatch, path, 10**9)
    with pytest.raises(FileInUse):
        mine.save(patience=0.1)
    monkeypatch.undo()
    assert path.read_bytes() == before


def test_a_conflict_copy_beside_it_is_left_alone(two, path):
    mine, _ = two
    copy = path.with_name("flow (Anna's conflicted copy).flograph")
    copy.write_bytes(b"somebody else's")
    mine.type("Prices", "mine")
    mine.save()
    assert copy.read_bytes() == b"somebody else's"


# ------------------------------------------ results that were in the old file

def test_what_became_of_a_result_nobody_had_read(two, path, registry):
    """It was only in the file, and there it is another one now."""
    mine, theirs = two
    theirs.run("Targets", "newer", at=2000.0)
    theirs.graph.add_frame(Frame(id="theirs"))
    theirs.save()
    with pytest.raises(OtherSettings) as told:
        mine.save()
    assert [step for step, _where in told.value.gone] == [mine.step("Targets")]
    mine.take_over(told.value)          # Replace Theirs with Mine
    mine.save(taken_over=True)
    assert _inside(path, registry)[1] == {"Prices": "Prices at first",
                                          "Targets": "newer"}
    assert not serialization.load(path, registry).frames


def test_a_result_in_memory_is_kept(two, path, registry):
    mine, theirs = two
    assert mine.cache.materialize(mine.step("Targets"))
    theirs.run("Targets", "newer", at=2000.0)
    theirs.graph.add_frame(Frame(id="theirs"))
    theirs.save()
    mine.stamp = stamp(path)
    mine.save()
    assert _inside(path, registry)[1] == {
        "Prices": "Prices at first", "Targets": "Targets at first"}


@pytest.mark.parametrize("gone", ["file", "folder"])
def test_a_copy_after_the_file_has_gone(two, path, tmp_path, registry, gone,
                                        tmp_path_factory):
    mine, _ = two
    assert mine.cache.materialize(mine.step("Prices"))
    if gone == "file":
        path.unlink()
    else:
        tmp_path.rename(tmp_path.with_name(f"{tmp_path.name} away"))
    copy = tmp_path_factory.mktemp("here") / "copy.flograph"
    with pytest.raises(TheirResults) as told:
        meanwhile.save(str(copy), mine.plan())
    assert told.value.file is None and told.value.stamp is None
    mine.take_over(told.value)
    meanwhile.save(str(copy), mine.plan())
    assert _inside(copy, registry)[1] == {"Prices": "Prices at first"}


# --------------------------------------------------------- what is different

def test_what_a_difference_is_called():
    def flow(steps, pages=()):
        return {"nodes": dict(steps), "pages": dict(pages)}
    mine = flow({"a": {"params": {"x": 1}, "pos": [0, 0]},
                 "b": {"params": {}}, "c": {"label": "Mine only"}},
                {"p": {"title": "Sales", "tiles": {}}})
    theirs = flow({"a": {"params": {"x": 2}, "pos": [0, 0]},
                   "b": {"params": {}, "pos": [5, 5]},
                   "d": {"label": "Budget"}, "e": {"type": "some.step"}},
                  {"p": {"title": "Sales", "tiles": {"t": {}}},
                   "q": {"title": "New"}})
    assert meanwhile.differences(mine, theirs, {}) == meanwhile.Differences(
        ("a",), ("c",), ("Budget", "some.step"), ("Sales", "New"))


def test_the_worker_hands_on_what_was_in_the_way(two, path):
    """On its thread it can't ask: `problem` is for whoever can."""
    from flograph.engine.cache_worker import CacheSaveRunnable, CacheSaveSignals
    mine, theirs = two
    theirs.type("Targets", "theirs")
    theirs.save()
    mine.type("Prices", "mine")
    signals, said = CacheSaveSignals(), []
    signals.finished.connect(said.append)
    CacheSaveRunnable(str(path), mine.plan(), signals,
                      expected=mine.stamp).run()
    assert said and said[0]
    assert isinstance(signals.problem, OtherSettings)
    assert signals.saved is None
