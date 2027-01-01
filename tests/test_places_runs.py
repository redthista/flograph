"""Runs of a flow that was moved, copied or handed on: which files its steps
read, when a result is kept, and what is said of it. The rules themselves are
in test_places.py."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pandas as pd
import pytest

from flograph import places, sources
from flograph.core import Graph, NodeInstance, NodeStatus, serialization
from flograph.engine import ExecutionEngine
from flograph.engine.cache import OutputCache
from flograph.engine.cache_persistence import (
    last_reads, plan_project_save, reads_by_name, register_cache, saved_reads,
    write_project)
from flograph.engine.context import CancellationToken
from flograph.engine.scheduler import SourceCheck, _FileCheck
from flograph.engine.worker import NodeRunnable, WorkerSignals
from flograph.places import Found, Place, Start
from tests.headless_runs import Flow
from tests.test_pdf_nodes import build_pdf

CSV = "flograph.io.read_csv"
CSV_FOLDER = "flograph.io.read_csv_folder"
LIST = "flograph.io.list_files"
DUCK = "flograph.connect.duckdb_query"
WRITE = "flograph.io.write_csv"
PICK = "flograph.input.file_pick"
RUN_FLOW = "flograph.scripting.run_flow"

NOW = time.time()
DAY = 86400.0


@pytest.fixture(autouse=True)
def elsewhere(tmp_path, monkeypatch):
    """The working folder of a window: nothing to do with the flow."""
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return cwd


def put(path, sold=1, days_old=0.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"region,sold\nN,{sold}\n")
    os.utime(path, (NOW - days_old * DAY,) * 2)
    return str(path)


# --------------------------------------------- a flow in its own place, before
# --------------------------------------------- and after: every step that reads

#: What each step that reads files is set to, in a folder with one of
#: everything. None for one that isn't run here, as it sends or starts
#: something; what it would get is compared all the same.
FILES = {
    "flograph.automation.shell_command": ("cwd", "in", None),
    "flograph.automation.wait_for_file": ("path", "in/a.csv",
                                          {"poll": 0.01, "stable_for": 0.0}),
    "flograph.connect.dataiku_upload": ("file", "in/a.csv", None),
    "flograph.connect.duckdb_query": (
        "files", "a = in/a.csv\nb = in/*.csv",
        {"query": "SELECT count(*) AS n FROM a, b"}),
    "flograph.input.file_pick": ("value", "in/a.csv", {}),
    "flograph.io.list_files": ("folder", "in", {}),
    "flograph.io.read_csv": ("path", "in/a.csv", {}),
    "flograph.io.read_csv_dict": ("path", "in", {}),
    "flograph.io.read_csv_folder": ("path", "in", {}),
    "flograph.io.read_excel": ("path", "a.xlsx", {}),
    "flograph.io.read_excel_folder": ("path", "xl", {}),
    "flograph.io.read_file": ("path", "in/a.csv", {}),
    "flograph.io.read_html": ("url", "a.html", {}),
    "flograph.io.read_json": ("path", "a.json", {}),
    "flograph.io.read_parquet": ("path", "a.parquet", {}),
    "flograph.io.read_parquet_folder": ("path", "pq", {}),
    "flograph.io.read_pdf": ("path", "a.pdf", {}),
    "flograph.io.read_pdf_folder": ("path", "pdf", {}),
    "flograph.io.read_sqlite": ("path", "a.db", {"query": "SELECT * FROM t"}),
    "flograph.io.upload_managed_file": ("path", "in/a.csv", {}),
    "flograph.io.watch_folder": ("folder", "in", {"remember": False,
                                                  "settle_s": 0.0}),
    "flograph.io.write_icon": ("path", "a.svg", None),
    "flograph.scripting.node_template": ("ref_file_open", "in/a.csv", None),
    "flograph.scripting.run_flow": ("project", "a.flograph", None),
    "flograph.viz.image": ("path", "a.svg", {}),
    "flograph.viz.markdown_wiki": ("folder", "in", None),
    "flograph.viz.pdf_viewer": ("path", "a.pdf", {}),
    "flograph.viz.svg_template": ("svg_file", "a.svg", {}),
}
#: These need a library that may not be there.
NEEDS = {"duckdb_query": "duckdb", "read_parquet": "pyarrow",
         "read_parquet_folder": "pyarrow",
         "read_excel": "openpyxl", "read_excel_folder": "openpyxl",
         "read_html": "lxml"}

_opened: "list | None" = None


def _note(event, args):
    # by its number is a file that is open already, and another thread's
    if (_opened is not None and event in ("open", "sqlite3.connect")
            and not isinstance(args[0], int)):
        _opened.append((event, str(args[0])))


sys.addaudithook(_note)


@pytest.fixture(scope="module")
def one_of_each(tmp_path_factory):
    folder = tmp_path_factory.mktemp("flow")
    table = pd.DataFrame({"region": ["N", "S"], "sold": [1, 2]})
    for name in ("in/a.csv", "in/b.csv"):
        put(folder / name)
    (folder / "a.html").write_text(table.to_html())
    (folder / "a.json").write_text(table.to_json(orient="records"))
    (folder / "a.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"/>')
    for name, suffix, write in (
            ("xl", "xlsx", lambda to: table.to_excel(to, index=False)),
            ("pq", "parquet", lambda to: table.to_parquet(to)),
            ("pdf", "pdf", lambda to: to.write_bytes(build_pdf(["one"])))):
        (folder / name).mkdir()
        try:
            write(folder / f"a.{suffix}")
        except ImportError:
            continue                    # its tests are skipped
        shutil.copy2(folder / f"a.{suffix}", folder / name)
    db = sqlite3.connect(folder / "a.db")
    table.to_sql("t", db)
    db.close()
    return folder


def readers(registry):
    return [spec.type_id for spec in registry.all()
            if spec.type_id.startswith("flograph.")
            and sources.takes_paths(NodeInstance.create(spec))]


def test_every_step_that_reads_files_is_in_the_list(registry):
    assert set(readers(registry)) <= set(FILES)
    assert "flograph.io.read_csv" in readers(registry)


def as_run(node, place, folder):
    """`(what it opened in the folder, what it gave, its record)`"""
    global _opened
    given = {port.name: None for port in node.spec.inputs}
    reading = sources.reading_for(node, node.params, given)
    came = {}
    signals = WorkerSignals()
    signals.finished.connect(lambda _n, outputs, _s: came.update(outputs))
    signals.failed.connect(lambda _n, error: came.update(error=error))
    _opened = []
    try:
        NodeRunnable(
            node.id, node.source, dict(node.params), given,
            list(node.spec.outputs), CancellationToken(), signals,
            reading=reading,
            settle=lambda *a: places.settle(node, *a, place)).run()
        # a folder's files are read side by side
        opened = sorted(each for each in _opened
                        if os.path.abspath(each[1]).startswith(str(folder)))
    finally:
        _opened = None
    record = reading.record()
    return opened, came, record and record["reads"]


@pytest.mark.parametrize("home", [True, False])
@pytest.mark.parametrize("type_id", FILES)
def test_a_flow_in_its_own_place_reads_what_it_read(
        type_id, home, one_of_each, registry, monkeypatch):
    """The same files, and by the same path: that is in what List Files and
    others give, and so in what is saved. `home`: named from the working
    folder, as `flograph run` and every schedule do."""
    setting, value, more = FILES[type_id]
    if home:
        monkeypatch.chdir(one_of_each)
    elif setting == "files":
        value = f"a = {one_of_each}/in/a.csv\nb = {one_of_each}/in/*.csv"
    else:
        value = str(one_of_each / value)
    node = NodeInstance.create(registry.get(type_id))
    node.params.update({setting: value, **(more or {})})
    for place in (Place(str(one_of_each / "f.flograph"), (str(one_of_each),)),
                  Place(str(one_of_each / "x" / "f.flograph"),
                        start=Start(str(one_of_each)))):
        params, inputs, led = places.settle(node, node.params, {}, place)
        assert params is node.params and led
        assert not any(found.speaks for found in led.values())
        if more is None:
            continue
        pytest.importorskip(NEEDS.get(type_id.rpartition(".")[2], "pandas"))
        opened, came, reads = as_run(node, None, one_of_each)
        assert "error" not in came, came
        again = as_run(node, place, one_of_each)
        assert again[0] == opened
        assert _bare(again[1]) == _bare(came)
        # and the record has the same signatures, so nothing is out of date
        assert [{**read, "as": ""} for read in again[2] or ()] \
            == [{**read, "as": ""} for read in reads or ()]


def _bare(came):
    """What a step gave, for `==`."""
    def plain(value):
        if isinstance(value, pd.DataFrame):
            return value.to_csv()
        if isinstance(value, dict):
            return {key: plain(each) for key, each in value.items()}
        if hasattr(value, "entries"):       # and when it was put in there
            return value.entries
        return value
    return plain(came)


# ---------------------------------------------------------- moved and pressed

class Bench:
    """A flow in a window, with Run to press."""

    def __init__(self, qtbot, registry, folder):
        self.qtbot, self.registry = qtbot, registry
        self.graph = Graph()
        self.engine = ExecutionEngine(self.graph)
        self.ran, self.said, self.found = [], [], []
        self.nothing, self.looks, self.closed = [], [], []
        self.engine.node_closed.connect(self.closed.append)
        self.engine.files_found.connect(lambda *each: self.found.append(each))
        self.engine.node_started.connect(lambda n, *_: self.ran.append(n))
        self.engine.node_lines.connect(
            lambda _n, lines: self.said.extend(line for line, _ in lines))
        self.engine.nothing_to_run.connect(self.nothing.append)
        self.engine.sources_checked.connect(self.looks.append)
        self.stands(folder)

    def stands(self, folder, *was):
        folder.mkdir(parents=True, exist_ok=True)
        self.graph.place = Place(str(folder / "f.flograph"),
                                 tuple(map(str, was)))

    def opened(self, folder, starts_from=None):
        """The same for a file that says this of where names start from. The
        release before said nothing, and read all in the working folder."""
        self.graph.starts_from = starts_from
        self.graph.place = places.place_of(
            self.graph, str(folder / "f.flograph"))

    def add(self, type_id, above=None, **params):
        node = self.graph.add_node(self.registry.instantiate(type_id))
        for name, value in params.items():
            self.graph.set_param(node.id, name, value)
        if above is not None:
            self.graph.connect(above.id, above.spec.outputs[0].name,
                               node.id, node.spec.inputs[0].name)
        return node

    def press(self):
        for each in (self.ran, self.said, self.found, self.nothing,
                     self.looks, self.closed):
            each.clear()
        self.engine.run_all()
        self.qtbot.waitUntil(lambda: not self.engine.active
                             and not self.engine.pending_request,
                             timeout=60000)
        return list(self.ran)

    def sold(self, node):
        assert node.status is NodeStatus.DONE, node.status_message
        [table] = self.engine.cache.get(node.id).outputs.values()
        return int(table["sold"].sum())

    @property
    def where(self):
        """What the Log said of the places its files were found at."""
        return [line for line in self.said if line.startswith("Read from")]

    def read(self, node):
        [read] = sources.files(self.engine.cache.reads[node.id])
        return read


@pytest.fixture
def bench(qtbot, registry, tmp_path):
    return Bench(qtbot, registry, tmp_path / "maker")


@pytest.fixture
def handed_on(bench, tmp_path):
    """Read at the maker's, by the whole path. Then the folder is moved."""
    path = put(tmp_path / "maker" / "data" / "sales.csv", 5, days_old=10)
    node = bench.add(CSV, path=path)
    bench.press()
    assert bench.sold(node) == 5 and "as" not in bench.read(node)
    (tmp_path / "maker").rename(tmp_path / "mine")
    bench.stands(tmp_path / "mine", tmp_path / "maker")
    return bench, node, tmp_path / "mine" / "data" / "sales.csv"


def test_the_same_file_at_another_place_is_not_read_again(handed_on):
    bench, node, path = handed_on
    before = node.params["path"]
    assert bench.press() == [] and bench.nothing[0].up_to_date
    [(which, named, found)] = bench.looks[0].found
    assert (which, named, found.path) == (node.id, before, str(path))
    # from now on the record has the place it is at, and the name it had
    assert bench.read(node)["path"] == str(path)
    assert bench.read(node)["as"] == before == node.params["path"]
    # that is known now, and whoever said it hears that there is no more
    assert bench.press() == [] and bench.looks == [
        SourceCheck(looked=[node.id])]


def test_a_newer_file_there_is_read_and_it_is_said_where(handed_on):
    bench, node, path = handed_on
    put(path, 77, days_old=1)
    assert bench.press() == [node.id]
    assert bench.sold(node) == 77
    assert bench.where[0].startswith(f"Read from {path}. ")
    [(which, found)] = bench.found
    assert which == node.id and found[node.params["path"]].path == str(path)
    assert bench.press() == []
    put(path, 78)
    assert bench.press() == [node.id]
    assert bench.where and not bench.found      # the Log has it each time


def test_an_older_file_there_is_no_file(handed_on):
    """Last month's download, say. The figures would go back a month, and
    nobody would know why."""
    bench, node, path = handed_on
    put(path, 123456, days_old=40)
    named = node.params["path"]
    for _ in range(2):
        assert bench.press() == [] and bench.sold(node) == 5
        assert bench.nothing[0].missing == [(node.id, named)]
        [(which, _named, found)] = bench.looks[0].found
        assert (which, _named, found.path) == (node.id, named, named)
        assert found.offered == (str(path),) and not found.there
        assert found.older == pytest.approx(NOW - 40 * DAY, abs=2)
        assert places.an_older_one(found.older) in bench.said[0]
    # whoever wants it chooses it, like any other file
    bench.graph.set_param(node.id, "path", str(path))
    assert bench.press() == [node.id] and bench.sold(node) == 123456
    assert bench.press() == [] and bench.nothing[0].up_to_date


def test_that_is_known_after_the_flow_was_saved(handed_on, tmp_path, registry):
    """Of a step that is out of date as well: the file says what it read."""
    bench, node, path = handed_on
    put(path, 123456, days_old=40)
    bench.graph.set_param(node.id, "sep", "auto")
    file = tmp_path / "mine" / "saved.flograph"
    write_project(file, plan_project_save(bench.graph, bench.engine.cache))
    graph = serialization.load(file, registry)
    cache = OutputCache()
    register_cache(graph, cache, file)
    assert cache.reads[node.id] == bench.engine.cache.reads[node.id]
    assert graph.nodes[node.id].dirty
    assert last_reads(graph, file) == cache.reads
    # while nothing says that its result is as new as that
    assert node.id not in saved_reads(file)


@pytest.fixture
def older_there(bench, tmp_path):
    """Read and sorted at the maker's. Here is only an older file."""
    named = put(tmp_path / "maker" / "sales.csv", 5, days_old=10)
    node = bench.add(CSV, path=named)
    top = bench.add("flograph.transform.sort", node, by="sold")

    def hand_on():
        bench.press()
        os.remove(named)
        bench.stands(tmp_path / "mine", tmp_path / "maker")
        return put(tmp_path / "mine" / "sales.csv", 123456, days_old=40)
    return bench, node, top, hand_on


def test_nor_when_something_else_has_the_step_run(older_there):
    """Another setting is no word on which file is meant."""
    bench, node, top, hand_on = older_there
    hand_on()
    bench.graph.set_param(node.id, "sep", "auto")
    for _ in range(2):
        assert bench.press() == [node.id]
        assert node.status is NodeStatus.ERROR
        about = node.error.about
        assert (about["kind"], about["name"]) == ("file", node.params["path"])
        assert top.dirty and bench.engine.cache.get(top.id) is None


def test_nor_when_its_output_was_let_go_of(older_there):
    """A slicer below asks for the table again, and gets no older one."""
    bench, node, top, hand_on = older_there
    other = bench.add("flograph.transform.sort", node, by="sold")
    bench.graph.set_drop_output(node.id, True)
    hand_on()
    assert node.released
    bench.graph.set_param(top.id, "descending", True)
    assert bench.press() == [node.id]
    assert node.error.about["kind"] == "file"
    assert top.dirty and bench.engine.cache.get(top.id) is None
    assert bench.sold(other) == 5


def test_another_file_is_a_choice_however_old(handed_on, tmp_path):
    bench, node, _path = handed_on
    bench.graph.set_param(
        node.id, "path", put(tmp_path / "may.csv", 9, days_old=200))
    assert bench.press() == [node.id] and bench.sold(node) == 9


def test_a_step_below_keeps_its_figures_as_well(bench, tmp_path):
    path = put(tmp_path / "maker" / "sales.csv", 5, days_old=10)
    node = bench.add(CSV, path=path)
    top = bench.add("flograph.transform.sort", node, by="sold")
    bench.press()
    os.remove(path)
    put(tmp_path / "mine" / "sales.csv", 123456, days_old=40)
    bench.stands(tmp_path / "mine", tmp_path / "maker")
    assert bench.press() == [] and bench.nothing[0].missing
    assert not top.dirty and bench.sold(top) == 5


def test_a_file_unpacked_where_the_clock_is_another(handed_on):
    """A zip keeps a file's time by the clock on the wall, to two seconds."""
    bench, node, path = handed_on
    os.utime(path, (NOW - 10 * DAY - 7200 - 1,) * 2)
    assert bench.press() == [] and bench.nothing[0].up_to_date


def test_yesterdays_file_of_the_same_size_is_older_all_the_same(handed_on):
    bench, node, path = handed_on
    put(path, 6, days_old=11)
    assert bench.press() == [] and bench.nothing[0].missing


def test_one_that_is_nowhere_is_missing_by_the_name_it_has(handed_on):
    bench, node, path = handed_on
    path.unlink()
    assert bench.press() == []
    assert bench.nothing[0].missing == [(node.id, node.params["path"])]
    assert bench.sold(node) == 5


def test_a_relative_path_goes_with_its_flow(bench, tmp_path):
    put(tmp_path / "maker" / "data" / "sales.csv", 5, days_old=10)
    node = bench.add(CSV, path="data/sales.csv")
    bench.press()
    assert bench.sold(node) == 5 and not bench.where
    assert bench.read(node)["as"] == "data/sales.csv"
    (tmp_path / "maker").rename(tmp_path / "mine")
    bench.stands(tmp_path / "mine")
    assert bench.press() == []
    assert bench.read(node)["path"] == str(
        tmp_path / "mine" / "data" / "sales.csv")
    put(tmp_path / "mine" / "data" / "sales.csv", 8)
    assert bench.press() == [node.id] and bench.sold(node) == 8


def test_a_relative_file_that_turns_up_beside_the_flow(bench, tmp_path):
    node = bench.add(CSV, path="sales.csv")
    bench.press()
    assert node.status is NodeStatus.ERROR
    assert node.error.about["name"] == "sales.csv"
    assert node.error.about["path"] == str(tmp_path / "maker" / "sales.csv")
    put(tmp_path / "maker" / "sales.csv", 3)
    bench.press()
    assert bench.sold(node) == 3


# --------------------------------------------- a flow from the release before

def _from_before(bench, node):
    """Its record as the release before this one wrote it, opened by this."""
    reads = bench.engine.cache.reads
    for read in reads[node.id]["reads"]:
        read.pop("as", None)
    reads.update(reads_by_name(bench.graph, reads))


@pytest.fixture
def two_files(bench, elsewhere, tmp_path):
    """A flow whose relative path has always led to the working folder. There
    is a file of that name beside it as well."""
    working = put(elsewhere / "sales.csv", 500, days_old=10)
    node = bench.add(CSV, path="sales.csv")
    bench.opened(tmp_path / "maker")
    bench.press()
    _from_before(bench, node)
    beside = put(tmp_path / "maker" / "sales.csv", 7, days_old=5)
    return bench, node, working, beside


def test_a_flow_goes_on_reading_the_file_it_read(two_files):
    bench, node, working, beside = two_files
    assert bench.press() == [] and bench.sold(node) == 500
    [(_node, named, found)] = bench.looks[0].found
    assert (named, found.path, found.other) == (
        "sales.csv", "sales.csv", beside)
    put(tmp := Path(beside), 8)         # not the one the figures are from
    assert bench.press() == [] and bench.sold(node) == 500
    put(Path(working), 501)
    assert bench.press() == [node.id] and bench.sold(node) == 501
    put(tmp, 9)
    bench.graph.set_param(node.id, "sep", "auto")
    assert bench.press() == [node.id] and bench.sold(node) == 501


def test_until_somebody_has_it_start_beside_the_flow(two_files):
    bench, node, _working, beside = two_files
    bench.graph.set_starts_from("")
    assert bench.press() == [node.id] and bench.sold(node) == 7
    assert bench.read(node)["path"] == beside
    assert bench.press() == [] and bench.nothing[0].up_to_date
    put(Path(beside), 8)
    assert bench.press() == [node.id] and bench.sold(node) == 8


def test_a_file_that_comes_after_the_flow_was_opened(bench, elsewhere,
                                                     tmp_path):
    """In the working folder, where the release before read all of them. With
    nothing there as it was opened, nobody could know that yet."""
    node = bench.add(CSV, path="inbox/orders.csv")
    bench.opened(tmp_path / "maker")
    bench.press()
    assert node.status is NodeStatus.ERROR
    assert places.start_to_note(bench.graph) is None
    put(elsewhere / "inbox" / "orders.csv", 200)
    assert bench.press() == [node.id] and bench.sold(node) == 200
    assert places.start_to_note(bench.graph) == str(elsewhere)


def test_a_result_from_before_there_were_records(two_files):
    """Everything was read in the working folder then."""
    bench, node, working, _beside = two_files
    del bench.engine.cache.reads[node.id]
    assert bench.press() == []
    assert bench.read(node)["path"] == working
    assert bench.read(node)["as"] == "sales.csv"


def test_flograph_started_from_another_folder(two_files, tmp_path,
                                              monkeypatch):
    """The file says by then where its names start from."""
    bench, node, working, _beside = two_files
    bench.press()
    noted = places.start_to_note(bench.graph)
    assert noted == os.path.dirname(working)
    (tmp_path / "third").mkdir()
    monkeypatch.chdir(tmp_path / "third")
    bench.opened(tmp_path / "maker", noted)
    assert bench.press() == [] and bench.nothing[0].up_to_date
    put(Path(working), 6)
    assert bench.press() == [node.id] and bench.sold(node) == 6
    os.remove(working)
    assert bench.press() == []
    assert bench.nothing[0].missing == [(node.id, "sales.csv")]


def test_an_older_file_by_name_is_read_and_said(two_files, tmp_path):
    """A name means the file in its folder. If the flow was moved, that can be
    an older one, and nobody would know why the figures went back."""
    bench, node, _working, beside = two_files
    put(Path(beside), 7, days_old=30)
    bench.opened(tmp_path / "maker", "")
    assert bench.press() == [node.id] and bench.sold(node) == 7
    [(which, found)] = bench.found
    assert which == node.id and found["sales.csv"].older == pytest.approx(
        NOW - 30 * DAY, abs=2)
    assert "is older than the one the figures came from" in bench.where[0]
    assert bench.press() == [] and not bench.looks[0].found


def test_a_flow_that_came_with_its_files(bench, tmp_path, monkeypatch):
    """Made by the release before, in the folder it was started in, and handed
    on: the relative path is enough to find them."""
    put(tmp_path / "maker" / "data" / "sales.csv", 5, days_old=10)
    monkeypatch.chdir(tmp_path / "maker")
    node = bench.add(CSV, path="data/sales.csv")
    bench.press()
    _from_before(bench, node)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "maker").rename(tmp_path / "mine")
    bench.opened(tmp_path / "mine")
    assert bench.press() == [] and not bench.nothing[0].missing
    path = tmp_path / "mine" / "data" / "sales.csv"
    assert bench.read(node)["path"] == str(path)
    put(path, 6)
    assert bench.press() == [node.id] and bench.sold(node) == 6


def test_a_flow_folder_copied_from_last_year(bench, tmp_path):
    """Nothing is out of date, and still it has to be said."""
    path = put(tmp_path / "2025" / "sales.csv", 5, days_old=300)
    bench.stands(tmp_path / "2025", tmp_path / "2025")
    node = bench.add(CSV, path=path)
    bench.press()
    assert not bench.where
    other = put(tmp_path / "2026" / "sales.csv", 9)
    bench.stands(tmp_path / "2026", tmp_path / "2025")
    assert bench.press() == [] and bench.sold(node) == 5
    [(which, named, found)] = bench.looks[0].found
    assert (which, named, found.path, found.other) == (
        node.id, path, path, other)
    put(tmp_path / "2025" / "sales.csv", 6)
    assert bench.press() == [node.id] and bench.sold(node) == 6
    assert "There is also a sales.csv beside" in bench.where[0]


# ------------------------------------------------------- folders and patterns

def _handed_on_with_files(bench, tmp_path, type_id, **params):
    for name in ("a", "b"):
        put(tmp_path / "maker" / "in" / f"{name}.csv", 1, days_old=10)
    node = bench.add(type_id, **params)
    bench.press()
    assert node.status is NodeStatus.DONE, node.status_message
    (tmp_path / "maker").rename(tmp_path / "mine")
    bench.stands(tmp_path / "mine", tmp_path / "maker")
    return node, tmp_path / "mine" / "in"


@pytest.mark.parametrize("type_id, setting", [
    (CSV_FOLDER, "path"), (LIST, "folder")])
def test_a_folder_that_was_moved(bench, tmp_path, type_id, setting):
    node, folder = _handed_on_with_files(
        bench, tmp_path, type_id,
        **{setting: str(tmp_path / "maker" / "in")})
    shutil.copytree(folder, tmp_path / "kept")
    # empty here: the last result stands, and it isn't called up to date
    for file in list(folder.iterdir()):
        file.unlink()
    assert bench.press() == [] and bench.nothing[0].missing
    put(folder / "a.csv", 1, days_old=40)
    assert bench.press() == [] and bench.nothing[0].missing
    [(_which, _named, found)] = bench.looks[0].found
    assert found.older and found.offered == (str(folder),)
    shutil.rmtree(folder)
    (tmp_path / "kept").rename(folder)
    # the same files: only a list of them has to say where they are now
    assert bench.press() == [node.id] * (type_id == LIST)
    assert bench.press() == [] and bench.nothing[0].up_to_date
    put(folder / "c.csv", 7)
    assert bench.press() == [node.id]


def test_a_pattern_in_a_text(bench, tmp_path):
    pytest.importorskip("duckdb")
    node, folder = _handed_on_with_files(
        bench, tmp_path, DUCK, query="SELECT sum(sold) AS sold FROM s",
        files=f"s = {tmp_path / 'maker' / 'in' / '*.csv'}")
    assert bench.press() == []          # the same files, and the same names
    put(folder / "c.csv", 7)
    assert bench.press() == [node.id] and bench.sold(node) == 9
    assert bench.press() == []


def test_a_path_that_arrives_by_wire(bench, tmp_path):
    put(tmp_path / "mine" / "in" / "a.csv", 4)
    bench.stands(tmp_path / "mine", tmp_path / "maker")
    text = bench.add("flograph.input.text",
                     value=str(tmp_path / "maker" / "in"))
    node = bench.add(CSV_FOLDER, text)
    bench.press()
    assert bench.sold(node) == 4
    named = [read["as"] for read in sources.files(
        bench.engine.cache.reads[node.id])]
    assert set(named) == {str(tmp_path / "maker" / "in")}


@pytest.mark.parametrize("gone", [True, False])
@pytest.mark.parametrize("by", ["wire", "name"])
def test_a_path_that_another_step_hands_on(bench, tmp_path, gone, by):
    """A File control gives the path of now, though its file is the same.
    What is below would go on reading in the folder of last year."""
    path = Path(put(tmp_path / "maker" / "in" / "a.csv", 5, days_old=10))
    if by == "wire":
        pick = bench.add(PICK, mode="folder", value="in")
        node = bench.add(CSV_FOLDER, pick)
    else:
        pick = bench.add(PICK, value="in/a.csv", variable="sales")
        node = bench.add(CSV, path="${sales}")
    bench.press()
    assert bench.sold(node) == 5
    shutil.copytree(tmp_path / "maker", tmp_path / "mine")
    bench.stands(tmp_path / "mine")
    if gone:
        shutil.rmtree(tmp_path / "maker")
    else:
        put(path, 77)
    assert bench.press() == [pick.id, node.id] and bench.sold(node) == 5
    assert bench.looks[0].elsewhere == [pick.id]
    assert pick.id in bench.looks[0].changed
    # it runs, and so does not go without its file, as it did until then
    assert not bench.looks[0].missing
    assert not bench.looks[0].dated
    assert bench.press() == []
    put(tmp_path / "mine" / "in" / "a.csv", 6)
    assert node.id in bench.press() and bench.sold(node) == 6


def test_a_control_whose_files_here_are_older(bench, tmp_path):
    """It names the folder beside the flow all the same: what is below would
    otherwise take in whatever is done in the old one."""
    path = Path(put(tmp_path / "maker" / "in" / "a.csv", 5, days_old=10))
    pick = bench.add(PICK, mode="folder", value="in")
    node = bench.add(CSV_FOLDER, pick)
    bench.press()
    here = put(tmp_path / "mine" / "in" / "a.csv", 4, days_old=40)
    bench.stands(tmp_path / "mine")
    assert bench.press() == [pick.id, node.id] and bench.sold(node) == 4
    assert bench.engine.cache.outputs_for(pick.id)["value"] \
        == os.path.dirname(here)
    assert any(found["in"].older for _node, found in bench.found)
    put(path, 77)
    assert bench.press() == [] and bench.sold(node) == 4


# -------------------------------------------------------------- what is written

def test_a_relative_file_is_written_beside_the_flow(bench, tmp_path,
                                                    elsewhere):
    path = put(tmp_path / "maker" / "sales.csv", 5)
    out = bench.add(WRITE, bench.add(CSV, path=path), path="out.csv")
    bench.press()
    assert out.status is NodeStatus.DONE, out.status_message
    assert (tmp_path / "maker" / "out.csv").is_file()
    assert not list(elsewhere.iterdir())
    assert out.params["path"] == "out.csv"


def test_own_code_reads_what_was_just_written(bench, tmp_path, elsewhere):
    """It opens the file by the same relative path, in the working folder. A
    flow from before this release goes on writing it there."""
    path = Path(put(tmp_path / "maker" / "sales.csv", 5))
    put(elsewhere / "out.csv", 1, days_old=1)
    write = bench.add(WRITE, bench.add(CSV, path=str(path)), path="out.csv")
    bench.opened(tmp_path / "maker")
    own = bench.add("flograph.scripting.python_script")
    bench.graph.set_code(own.id, """
NODE = {"label": "Own", "category": "Test", "version": "1.0", "inputs": [],
        "outputs": [("table", "dataframe")]}
def run(ctx):
    import pandas as pd
    return {"table": pd.read_csv("out.csv")}
""")
    bench.graph.connect(write.id, "flow", own.id, "flow")
    bench.press()
    assert bench.sold(own) == 5
    assert not (tmp_path / "maker" / "out.csv").exists()
    [wrote] = [run.wrote for run in bench.closed if run.node_id == write.id]
    assert wrote == [str(elsewhere / "out.csv")]


def test_a_list_that_is_read_and_written_back_in_the_working_folder(
        bench, elsewhere, tmp_path):
    put(elsewhere / "list.csv", 5, days_old=10)
    read = bench.add(CSV, path="list.csv")
    write = bench.add(WRITE, read, path="list.csv")
    bench.opened(tmp_path / "maker")
    assert set(bench.press()) == {read.id, write.id}
    assert bench.press() == [] and bench.sold(read) == 5


def test_a_list_that_is_read_and_written_back(bench, tmp_path):
    """The step above has seen what the one below wrote. Otherwise each Run
    would write it again. Also where both have just moved, and nothing had to
    be read there."""
    put(tmp_path / "maker" / "list.csv", 5, days_old=10)
    read = bench.add(CSV, path="list.csv")
    write = bench.add(WRITE, read, path="list.csv")
    assert set(bench.press()) == {read.id, write.id}
    assert bench.press() == []
    (tmp_path / "maker").rename(tmp_path / "mine")
    bench.stands(tmp_path / "mine")
    bench.graph.set_param(write.id, "sep", ";")
    assert bench.press() == [write.id]
    assert bench.press() == []


# ------------------------------------------------------------------ Run Flow

def test_a_file_that_a_child_flow_read(registry, tmp_path):
    """The child names it from its own folder, and that is where the flow
    above looks for it."""
    child = tmp_path / "maker" / "sub" / "child.flograph"
    read = {"kind": "file", "path": str(child.parent / "sales.csv"),
            "sig": [1, 2]}
    named = {**read, "as": "sales.csv"}
    for project, now in (("sub/child.flograph", "sub/sales.csv"),
                         ("child.flograph", "sales.csv"),
                         ("C:/x/child.flograph", "C:/x/sales.csv")):
        reading = sources.Reading([{"kind": "file", "path": project}])
        reading.go_by({project: Found(project)})
        with reading:
            sources.note_reads({"when": 1.0, "reads": [named, read],
                                "was": []})
        record = reading.record()
        assert sources.is_record(record)
        _project, first, second = record["reads"]
        assert sources.of_a_child(first) and sources.called(first) == now
        assert first["as"] == "sales.csv" and second == read


@pytest.fixture
def family(bench, registry, tmp_path):
    """A flow that runs another, which names its file `named`."""
    def make(named, *saved_in):
        child = Graph()
        read = child.add_node(registry.instantiate(CSV))
        child.set_param(read.id, "path", named)
        out = child.add_node(registry.instantiate(
            "flograph.scripting.flow_output"))
        child.set_param(out.id, "name", "result")
        child.connect(read.id, "table", out.id, "value")
        child.set_date_order("day")
        child.saved_in = [str(each) for each in saved_in]
        (tmp_path / "maker" / "sub").mkdir(parents=True, exist_ok=True)
        serialization.save(child, tmp_path / "maker" / "sub" / "c.flograph")
        return bench.add(RUN_FLOW, project="sub/c.flograph", output="result")
    return make


@pytest.mark.parametrize("whole", [True, False])
def test_a_child_flow_that_was_moved_with_its_file(bench, family, tmp_path,
                                                   whole):
    """It finds the file again, and so does the flow that runs it: that sees
    when there is a newer one, and doesn't say that there is none."""
    folder = tmp_path / "maker" / "sub"
    path = put(folder / "data" / "sales.csv", 5, days_old=10)
    node = family(path, folder) if whole else family("data/sales.csv")
    bench.press()
    assert bench.sold(node) == 5
    (tmp_path / "maker").rename(tmp_path / "mine")
    bench.stands(tmp_path / "mine")
    assert bench.press() == []
    assert not bench.nothing[0].missing
    moved = tmp_path / "mine" / "sub" / "data" / "sales.csv"
    put(moved, 9, days_old=1)
    assert bench.press() == [node.id] and bench.sold(node) == 9
    assert bench.press() == [] and not bench.nothing[0].missing


def test_a_path_that_a_child_flow_hands_on(bench, qtbot, registry, tmp_path):
    """Its saved answer is one from the folder it stood in before. The same
    files are where it stands now, and those are to be read."""
    before = tmp_path / "maker" / "in" / "a.csv"
    put(before, 5, days_old=10)
    child = Bench(qtbot, registry, tmp_path / "maker")
    child.graph.set_date_order("day")
    out = child.add("flograph.scripting.flow_output", child.add(
        PICK, mode="folder", value="in"), name="result")
    child.press()
    write_project(tmp_path / "maker" / "c.flograph",
                  plan_project_save(child.graph, child.engine.cache))
    assert out.status is NodeStatus.DONE, out.status_message
    shutil.copytree(tmp_path / "maker", tmp_path / "mine")
    put(before, 77)
    bench.stands(tmp_path / "mine")
    node = bench.add(CSV_FOLDER, bench.add(
        RUN_FLOW, project="c.flograph", output="result"))
    bench.press()
    assert bench.sold(node) == 5


def test_a_child_flow_in_a_copied_folder(bench, family, tmp_path):
    """Last year's file is still there, and is read as the child names it.
    That there is this year's as well is said here."""
    folder = tmp_path / "maker" / "sub"
    named = put(folder / "sales.csv", 5, days_old=10)
    node = family(named, folder)
    bench.press()
    shutil.copytree(tmp_path / "maker", tmp_path / "mine")
    here = put(tmp_path / "mine" / "sub" / "sales.csv", 9)
    bench.stands(tmp_path / "mine")
    for _ in range(2):
        assert bench.press() == [] and bench.sold(node) == 5
        [(which, _named, found)] = bench.looks[0].found
        assert (which, found.path, found.other) == (node.id, named, here)


def test_a_child_flow_and_an_older_file(bench, family, tmp_path):
    """Neither the child nor the flow above takes it without being asked."""
    folder = tmp_path / "maker" / "sub"
    node = family(put(folder / "sales.csv", 5, days_old=10), folder)
    bench.press()
    (tmp_path / "maker").rename(tmp_path / "mine")
    bench.stands(tmp_path / "mine")
    path = tmp_path / "mine" / "sub" / "sales.csv"
    put(path, 123456, days_old=40)
    assert bench.press() == [] and bench.sold(node) == 5
    assert bench.nothing[0].missing
    [(_node, _named, found)] = bench.looks[0].found
    assert found.older and found.offered == (str(path),)


def test_a_child_flow_and_an_older_file_by_name(bench, family, tmp_path):
    """The child reads it, as it does by itself, and it is said here."""
    folder = tmp_path / "maker" / "sub"
    put(folder / "sales.csv", 5, days_old=10)
    node = family("sales.csv")
    bench.press()
    (tmp_path / "maker").rename(tmp_path / "mine")
    bench.stands(tmp_path / "mine")
    put(tmp_path / "mine" / "sub" / "sales.csv", 4, days_old=40)
    assert bench.press() == [node.id] and bench.sold(node) == 4
    [(_node, _named, found)] = bench.looks[0].found
    assert found.older


# --------------------------------------------------------------- how it looks

def test_the_look_asks_for_each_file_once_and_for_several_at_a_time(
        bench, tmp_path, monkeypatch):
    """All of it is known when the steps are gone through, one by one. A
    drive that takes a second to answer would take it for each of them."""
    names = [f"data/{at}.csv" for at in range(12)]
    maker, mine = tmp_path / "maker", tmp_path / "mine"
    for name in names:
        put(maker / name, 5, days_old=10)
    for at, name in enumerate(names):       # a relative one is looked for too
        for _twice in range(2):
            bench.add(CSV, path=str(maker / name) if at % 2 else name)
    bench.press()
    shutil.copytree(maker, mine)
    bench.stands(mine, maker)
    asked, ahead = [], _FileCheck._look_ahead
    late = threading.Event()
    real = os.stat

    def stat(path, *args, **kwargs):
        if threading.current_thread().name == "flograph-source-check":
            asked.append((str(path), late.is_set()))
        return real(path, *args, **kwargs)

    def look_ahead(self, memo):
        ahead(self, memo)
        late.set()
    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(_FileCheck, "_look_ahead", look_ahead)
    bench.press()
    of_ours = [(path, was_late) for path, was_late in asked
               if path.endswith(".csv")]
    assert of_ours and not any(was_late for _path, was_late in of_ours)


def test_a_name_asks_no_more_of_a_drive_than_a_whole_path(
        bench, tmp_path, monkeypatch):
    folder = tmp_path / "maker"
    nodes = [bench.add(CSV, path=put(folder / "data" / f"{at}.csv"))
             for at in range(12)]
    bench.opened(folder, "")
    asked, real = [], os.stat

    def stat(path, *args, **kwargs):
        if str(path).endswith(".csv"):
            asked.append(str(path))
        return real(path, *args, **kwargs)
    counts = []
    for by_name in (False, True):
        for at, node in enumerate(nodes if by_name else ()):
            bench.graph.set_param(node.id, "path", f"data/{at}.csv")
        assert len(bench.press()) == 12
        asked.clear()
        with monkeypatch.context() as patched:
            patched.setattr(os, "stat", stat)
            assert bench.press() == []
        counts.append(len(asked))
    assert counts[1] <= counts[0]


def test_a_drive_that_does_not_answer_is_asked_once_for_each_file(
        bench, tmp_path, monkeypatch):
    """Not for a file of that name beside the flow as well, which is on it
    too: each question can take as long as the first."""
    folder = tmp_path / "maker"
    nodes = [bench.add(CSV, path=put(folder / "data" / f"{at}.csv"))
             for at in range(5)]
    bench.press()
    asked, real = [], os.stat

    def stat(path, *args, **kwargs):
        if str(path).startswith(str(folder)):
            asked.append(str(path))
            raise OSError("no answer")
        return real(path, *args, **kwargs)
    monkeypatch.setattr(os, "stat", stat)
    assert bench.press() == []
    monkeypatch.setattr(os, "stat", real)
    assert len(bench.nothing[0].missing) == 5
    assert sorted(p for p in asked if p.endswith(".csv")) == sorted(
        node.params["path"] for node in nodes)


# -------------------------------------------------------------- flograph run

@pytest.fixture
def flow(registry, tmp_path):
    folder = tmp_path / "flow"
    folder.mkdir()
    return Flow(registry, folder)


@pytest.fixture
def report(flow):
    """Reads sales.csv and writes out.csv, both by a relative path."""
    flow.add(WRITE, "Out", flow.add(CSV, "Sales", path="sales.csv"),
             path="out.csv")
    return flow


def test_flograph_run_reads_and_writes_where_it_did(report, elsewhere):
    put(report.folder / "sales.csv", 5)
    put(elsewhere / "sales.csv", 7)
    done = report.run(cwd=elsewhere)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "N,7" in (elsewhere / "out.csv").read_text()
    assert not (report.folder / "out.csv").exists()
    assert "There is also a sales.csv beside this flow" in done.stdout

    # with nothing to read there, all of it is beside the flow
    (elsewhere / "sales.csv").unlink()
    (elsewhere / "out.csv").unlink()
    done = report.run(cwd=elsewhere)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "N,5" in (report.folder / "out.csv").read_text()
    assert not list(elsewhere.iterdir())
    assert "ead from" not in done.stdout


def test_flograph_run_goes_by_what_the_file_says(
        bench, registry, tmp_path, elsewhere):
    """Started in a folder with nothing the flow names, it is as a window."""
    flow, third = Flow(registry, tmp_path / "maker"), tmp_path / "third"
    out = tmp_path / "out.csv"
    third.mkdir()
    bench.graph.set_date_order("day")
    put(elsewhere / "sales.csv", 5, days_old=10)
    bench.add(WRITE, bench.add(CSV, path="sales.csv"), path=str(out))
    bench.opened(tmp_path / "maker")
    bench.press()
    out.unlink()
    bench.graph.starts_from = places.start_to_note(bench.graph)
    write_project(flow.path, plan_project_save(bench.graph,
                                               bench.engine.cache))
    put(flow.folder / "sales.csv", 123456, days_old=40)
    done = flow.run(save=False, cwd=third)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "N,5" in out.read_text()
    # the one in the working folder is what the command always read
    put(third / "sales.csv", 44, days_old=50)
    done = flow.run(save=False, cwd=third)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "N,44" in out.read_text()


def test_flograph_run_of_a_flow_that_was_handed_on(report):
    [read] = [n for n in report.graph.nodes.values() if n.type_id == CSV]
    maker = report.folder.parent / "maker"
    report.graph.set_param(read.id, "path", str(maker / "sales.csv"))
    report.graph.saved_in = [str(maker)]
    put(report.folder / "sales.csv", 5)
    done = report.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert "N,5" in (report.folder / "out.csv").read_text()
    assert f"Read from {report.folder / 'sales.csv'}" in done.stdout
    assert json.dumps(str(maker))[1:-1] in report.path.read_text("utf-8")
