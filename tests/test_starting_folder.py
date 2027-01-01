"""Where a name without a folder starts from: one folder for the whole flow,
reading and writing alike (`Graph.starts_from`, `places.place_of`). Until flows
had one, every name started from the working folder, and nothing in a file says
so: such a flow goes on where it did."""
from __future__ import annotations

import os
import shutil
import threading
import time

import pytest

from flograph import places
from flograph.core import Graph
from flograph.core.serialization import graph_from_dict, graph_to_dict
from tests.conftest import make_node

CSV = "flograph.io.read_csv"
WRITE = "flograph.io.write_csv"
VARIABLES = "flograph.util.variables"

READ, KEPT = "data/sales.csv", "out/totals.csv"

#: What nobody wrote a node for, reading what the flow wrote just before.
OWN = """
NODE = {"label": "Own", "category": "Test", "version": "1.0",
        "inputs": [("table", "any")], "outputs": [("text", "any")]}
def run(ctx, table):
    with open("out/totals.csv") as file:
        return {"text": file.read()}
"""


class Folders:
    """The flow's own folder, the working folder and the one its file says."""

    def __init__(self, root):
        self.root = root
        self.own, self.cwd, self.said = (
            root / name for name in ("own", "cwd", "said"))
        for folder in (self.own, self.cwd, self.said):
            folder.mkdir()
        self.flow = str(self.own / "f.flograph")

    def put(self, *where):
        """`"own data/sales.csv"` puts that file there, and `"own out/"` that
        folder."""
        for each in where:
            folder, name = each.split(" ")
            path = self.root / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if name.endswith("/"):
                path.mkdir(exist_ok=True)
            else:
                path.write_text(f"region,sold\n{folder},1\n")

    def named(self, folder):
        """The name of one of them, for a table."""
        return None if folder is None else os.path.basename(folder) \
            if folder else "own"


@pytest.fixture
def folders(tmp_path, monkeypatch):
    folders = Folders(tmp_path)
    monkeypatch.chdir(folders.cwd)
    return folders


def flow_of(registry, *steps):
    graph = Graph()
    for type_id, params in steps:
        node = graph.add_node(registry.instantiate(type_id))
        for name, value in params.items():
            graph.set_param(node.id, name, value)
    return graph


READS = [(CSV, {"path": READ})]
WRITES = [(WRITE, {"path": KEPT})]
BACK = [*WRITES, (CSV, {"path": KEPT})]             # writes it and reads it
BOTH = [*READS, *WRITES]
INBOX = [("flograph.io.watch_folder", {"folder": "inbox"}),
         (WRITE, {"path": "out.csv"})]
#: a name with a variable in it, and one that only a run can tell
FILLED = [(VARIABLES, {"assignments": "month = data"}),
          (CSV, {"path": "${month}/sales.csv"})]
UNTOLD = [(WRITE, {"path": "out/${month}.csv"})]


@pytest.mark.parametrize("steps, there, start, noted", [
    # what it reads is in the working folder, where it was read until now
    (READS, "cwd data/sales.csv", "cwd", "cwd"),
    (READS, "cwd data/sales.csv, own data/sales.csv", "cwd", "cwd"),
    (READS, "own data/sales.csv", "own", "own"),
    # nothing is there: the next one to open it may know more
    (READS, "", "own", None),
    # what it writes need not be there yet, and its folder is
    (WRITES, "cwd out/", "cwd", "cwd"),
    (WRITES, "cwd out/, own out/", "cwd", "cwd"),
    (WRITES, "own out/", "own", None),
    (BACK, "cwd out/, own out/totals.csv", "cwd", "cwd"),
    # one folder for all of it, and what is read says which
    (BOTH, "cwd data/sales.csv, own out/", "cwd", "cwd"),
    (BOTH, "own data/sales.csv, cwd out/", "own", "own"),
    (FILLED, "cwd data/sales.csv", "cwd", "cwd"),
    (FILLED, "own data/sales.csv", "own", "own"),
    (UNTOLD, "cwd out/", "cwd", "cwd"),
])
def test_a_file_from_before_goes_on_where_it_did(
        folders, registry, steps, there, start, noted):
    folders.put(*filter(None, there.split(", ")))
    graph = flow_of(registry, *steps)
    graph.starts_from = None
    graph.place = places.place_of(graph, folders.flow)
    assert folders.named(graph.place.base) == start
    assert folders.named(places.start_to_note(graph)) == noted


@pytest.mark.parametrize("said, there, run, start", [
    # a flow of this release: its own folder, whatever lies in another
    ("", "cwd data/sales.csv, own data/sales.csv", False, "own"),
    ("", "cwd data/sales.csv", False, "own"),
    # the one its file says, as long as it is on this PC
    ("said", "said data/sales.csv, own data/sales.csv", False, "said"),
    ("said", "own data/sales.csv", False, "said"),
    ("gone", "own data/sales.csv", False, "own"),
    ("gone", "", False, "own"),
    # `flograph run` is often started where the files are
    ("", "cwd data/sales.csv, own data/sales.csv", True, "cwd"),
    ("", "own data/sales.csv", True, "own"),
    ("", "", True, "own"),
    ("said", "cwd data/sales.csv, said data/sales.csv", True, "cwd"),
    ("said", "said data/sales.csv, own data/sales.csv", True, "said"),
    ("said", "said data/sales.csv, cwd out/", True, "said"),
    ("gone", "own data/sales.csv", True, "own"),
])
def test_a_file_that_says_it(folders, registry, said, there, run, start):
    folders.put(*filter(None, there.split(", ")))
    graph = flow_of(registry, *BOTH)
    graph.starts_from = said and str(folders.root / said)
    graph.place = places.place_of(graph, folders.flow, run=run)
    assert folders.named(graph.place.base) == start
    if not run:                     # that saves nothing
        assert places.start_to_note(graph) == graph.starts_from


@pytest.mark.parametrize("steps, there, start", [
    (READS, "said data/sales.csv", "said"),
    # the files were brought along
    (READS, "said data/sales.csv, own data/sales.csv", "own"),
    # one that reads nothing by such a name writes beside the new file
    (WRITES, "said out/totals.csv", "own"),
    ([], "", "own"),
])
def test_a_flow_saved_in_another_folder(folders, registry, steps, there,
                                        start):
    folders.put(*filter(None, there.split(", ")))
    graph = flow_of(registry, *steps)
    graph.place = places.place_of(graph, folders.flow,
                                  before=str(folders.said))
    assert folders.named(graph.place.base) == start
    assert folders.named(places.start_to_note(graph)) == start


@pytest.mark.parametrize("said, there, start", [
    ("", "cwd data/sales.csv", "own"),
    ("said", "own data/sales.csv, said data/sales.csv", "own"),
    ("said", "said data/sales.csv", "said"),
    ("said", "", "said"),
    ("gone", "", "own"),
])
def test_a_flow_that_another_one_runs(folders, said, there, start):
    """It runs in its own folder, as it always did."""
    folders.put(*filter(None, there.split(", ")))
    place = places.place_of_a_child(
        folders.flow, (), said and str(folders.root / said), READ)
    assert folders.named(place.base) == start


def been_in(graph, folders, **where):
    """What the records of the flow say if each name was read there."""
    named = {path: node.id for node in graph.nodes.values()
             for _setting, path in places.names(node, {
                 "path": str(node.params.get("path")).replace(
                     "${month}", "data")})}
    return places.been_in(graph, {named[name]: {"when": 1.0, "reads": [{
        "kind": "file", "sig": [1, 2], "path": os.path.normpath(
            str(folders.root / folder / name))}]}
        for folder, names in where.items() for name in names}, folders.flow)


@pytest.mark.parametrize("steps, read, there, start, noted", [
    # what the working folder has of that name is another one
    (READS, {"own": [READ]}, "cwd data/sales.csv, own data/sales.csv", "own",
     "own"),
    (READS, {"said": [READ]}, "cwd data/sales.csv, said data/sales.csv",
     "said", "said"),
    (FILLED, {"said": [READ]}, "cwd data/sales.csv, said data/sales.csv",
     "said", "said"),
    (BOTH, {"said": [READ]}, "own data/sales.csv, said data/sales.csv, "
     "cwd out/", "said", "said"),
    # also while its file is away
    (READS, {"own": [READ]}, "cwd data/sales.csv", "own", "own"),
    # that folder isn't there any more, or it was more than one
    (READS, {"gone": [READ]}, "cwd data/sales.csv", "cwd", "cwd"),
    (READS, {"gone": [READ]}, "", "own", None),
    # or nothing of what was read there is
    (READS, {"said": [READ]}, "said data/, own data/sales.csv", "own", "own"),
    (READS, {"said": [READ]}, "said data/, cwd data/sales.csv, "
     "own data/sales.csv", "own", "own"),
    (READS, {"said": [READ]}, "said data/, cwd data/sales.csv", "cwd", "cwd"),
    (READS, {"said": [READ]}, "said data/", "own", None),
    ([*READS, (CSV, {"path": "b.csv"})], {"said": [READ], "own": ["b.csv"]},
     "cwd data/sales.csv, own data/sales.csv", "cwd", "cwd"),
])
def test_its_own_records_come_first(folders, registry, steps, read, there,
                                    start, noted):
    folders.put(*filter(None, there.split(", ")))
    graph = flow_of(registry, *steps)
    graph.starts_from = None
    been = been_in(graph, folders, **read)
    graph.place = places.place_of(graph, folders.flow, run=True, been=been)
    # the command looks where it was started first
    assert folders.named(graph.place.base) == (
        "cwd" if "cwd data/" in there else start)
    graph.place = places.place_of(graph, folders.flow)
    assert folders.named(graph.place.base) == start
    assert folders.named(places.start_to_note(graph)) == noted


@pytest.mark.parametrize("run", [False, True])
@pytest.mark.parametrize("steps, there, start, noted", [
    (READS, "own data/sales.csv, said data/sales.csv", "own", "own"),
    (BOTH, "own data/sales.csv, said data/sales.csv, said out/", "own",
     "own"),
    (FILLED, "own data/sales.csv, said data/sales.csv", "own", "own"),
    # what it reads is only what it wrote
    (BACK, "own out/, said out/totals.csv", "own", "own"),
    # the flow alone was copied, and then its files there are gone as well
    (READS, "said data/sales.csv", "said", "said"),
    (BACK, "said out/totals.csv", "said", "said"),
    (READS, "said data/", "own", None),
    (READS, "", "own", None),
    # nothing has come yet this month, or the flow has put it all away
    (INBOX, "own inbox/, said inbox/a.csv", "own", "own"),
    (INBOX, "said inbox/", "said", "said"),
])
def test_a_copied_folder_with_flograph_started_in_it(
        folders, registry, monkeypatch, steps, there, start, noted, run):
    """A folder for each month. The records lead to last month's, and this
    month's files are beside the flow. The window and the command agree."""
    folders.put(*filter(None, there.split(", ")))
    monkeypatch.chdir(folders.own)
    graph = flow_of(registry, *steps)
    graph.starts_from = None
    graph.place = places.place_of(graph, folders.flow, run=run,
                                  been=str(folders.said))
    assert folders.named(graph.place.base) == start
    assert folders.named(places.start_to_note(graph)) == noted


def test_a_folder_that_was_emptied(folders, registry):
    """Its files were moved together with the flow, or used up by it."""
    folders.put("said inbox/", "own inbox/a.csv")
    graph = flow_of(registry, *INBOX)
    graph.starts_from = None
    for start in ("own", "said"):
        graph.place = places.place_of(graph, folders.flow,
                                      been=str(folders.said))
        assert folders.named(graph.place.base) == start
        shutil.rmtree(folders.own / "inbox", ignore_errors=True)


def test_where_it_was_read_is_gone_and_there_is_room_to_write(folders,
                                                              registry):
    """There is in any folder. That doesn't make it the one of this flow."""
    folders.put("cwd out/")
    graph = flow_of(registry, *BOTH)
    graph.starts_from = None
    graph.place = places.place_of(
        graph, folders.flow, been=been_in(graph, folders, gone=[READ]))
    assert folders.named(graph.place.base) == "own"
    assert places.start_to_note(graph) is None


def test_a_name_through_the_folder_above(folders, registry, monkeypatch):
    """It can't be told which folder it left, but whether it was this one."""
    (folders.cwd / "deep").mkdir()
    monkeypatch.chdir(folders.cwd / "deep")
    above = [(CSV, {"path": "../sales.csv"})]
    for folder, start in (("own", "own"), ("cwd/deep", "deep"),
                          ("said/deep", "")):
        assert os.path.basename(been_in(flow_of(registry, *above), folders,
                                        **{folder: ["../sales.csv"]})) == start


def test_a_flow_goes_on_where_its_file_was_read(folders, registry, qtbot):
    """From the file as it is saved: it was read beside the flow, and flograph
    was started in a folder with another of that name."""
    from flograph.core import serialization
    from flograph.engine import ExecutionEngine
    from flograph.engine.cache_persistence import (
        plan_project_save, write_project)
    folders.put("own data/sales.csv")
    graph = flow_of(registry, *READS)
    graph.place = places.place_of(graph, folders.flow)
    engine = ExecutionEngine(graph)
    with qtbot.waitSignal(engine.run_finished, timeout=30_000):
        engine.run_all()
    graph.starts_from = None                # as the release before wrote it
    write_project(folders.flow, plan_project_save(graph, engine.cache))
    folders.put("cwd data/sales.csv")
    loaded = serialization.load(folders.flow, registry)
    assert loaded.starts_from is None
    loaded.place = places.place_of(loaded, folders.flow)
    assert folders.named(loaded.place.base) == "own"
    assert places.start_to_note(loaded) == ""


#: Each has a name of the flow in it, and none starts where those do.
IN_CODE = [
    "open('out/totals.csv')", r'open("out\\totals.csv")',
    "os.path.join('out', \"totals.csv\")", "f'{folder}/totals.csv'",
    "# it's the one\n    open('./out/totals.csv')", "glob('out/*.csv')",
    "'out/' + name", "os.listdir('in')"]
NOT_IN_CODE = ["open('out/other.csv')", "table['out']", "'C:/out/totals.csv'",
               "print('totals')", "''", "glob('*')"]


@pytest.mark.parametrize("code, held", [
    *((code, True) for code in IN_CODE), *((code, False)
                                           for code in NOT_IN_CODE)])
def test_a_name_in_somebodys_own_code(registry, code, held):
    graph = flow_of(registry, *BOTH, (
        "flograph.io.list_files", {"folder": "in"}))
    assert not places.in_own_code(graph)
    graph.add_node(make_node(OWN[:OWN.index("    with")] + f"    {code}\n",
                             "user.own"))
    said = places.in_own_code(graph)
    assert bool(said) == held
    assert not held or said.startswith("“Own” names ") and said.endswith(
        " in a way of its own")


def test_a_name_that_somebodys_own_code_is_given(registry):
    """In a setting for a file it starts where the others do. In any other
    text the code gets it as it is."""
    for kind, held in (("file_save", False), ("string", True)):
        for default, value in (("out.csv", "out.csv"), ("", "out.csv")):
            graph = flow_of(registry, (WRITE, {"path": "out.csv"}))
            node = graph.add_node(make_node(OWN.replace("out/totals", "x") + (
                f'PARAMS = [{{"name": "to", "type": "{kind}", '
                f'"default": "{default}"}}]\n'), "user.own"))
            graph.set_param(node.id, "to", value)
            assert bool(places.in_own_code(graph)) == held


@pytest.mark.parametrize("type_id, settings, held", [
    ("flograph.connect.duckdb_query",
     {"query": "select * from 'out/totals.csv'"}, True),
    ("flograph.automation.shell_command",
     {"command": "python send.py out/totals.csv"}, True),
    ("flograph.util.note", {"text": "It goes to 'out/totals.csv'"}, False),
])
def test_a_name_in_a_query_or_a_command(registry, type_id, settings, held):
    graph = flow_of(registry, *WRITES, (type_id, settings))
    assert bool(places.in_own_code(graph)) == held


@pytest.mark.parametrize("steps", [WRITES, READS, BOTH])
def test_own_code_does_not_come_along(folders, registry, steps):
    """It reads in the working folder. So what the flow reads and writes stays
    where it was as the flow is saved somewhere else, also for the first
    time."""
    folders.put("own data/sales.csv", "own out/")
    graph = flow_of(registry, *steps)
    code = OWN if steps != READS else OWN.replace("out/totals", "data/sales")
    graph.add_node(make_node(code, "user.own"))
    graph.place = places.place_of(graph, folders.flow,
                                  before=str(folders.cwd))
    assert folders.named(graph.place.base) == "cwd"
    assert folders.named(places.start_to_note(graph)) == "cwd"


def test_own_code_that_reads_what_the_flow_writes(folders, registry):
    """In a flow from before the two meet in the working folder, whichever that
    is. So its file goes on saying nothing."""
    folders.put("said out/totals.csv", "cwd out/")
    graph = flow_of(registry, *BACK)
    graph.starts_from = None
    been = been_in(graph, folders, said=[KEPT])
    for own, start in ((False, "said"), (True, "cwd")):
        if own:
            graph.add_node(make_node(OWN, "user.own"))
        graph.place = places.place_of(graph, folders.flow, been=been)
        assert folders.named(graph.place.base) == start
        assert folders.named(places.start_to_note(graph)) == (
            None if own else start)


@pytest.mark.parametrize("starts_from, base", [
    (None, "cwd"), ("said", "said"), ("", "own")])
def test_a_flow_saved_under_another_name(folders, registry, starts_from,
                                         base):
    """In the same folder nothing moves, not what it writes either."""
    folders.put("cwd out/", "own out/", "said out/")
    graph = flow_of(registry, *WRITES)
    graph.starts_from = starts_from and str(folders.root / starts_from)
    graph.place = places.place_of(graph, folders.flow)
    assert folders.named(graph.place.base) == base
    graph.place = places.place_of(graph, str(folders.own / "v2.flograph"),
                                  before=graph.place.base_now)
    assert folders.named(graph.place.base) == base
    assert folders.named(places.start_to_note(graph)) == base


def test_a_file_that_comes_later_is_found(folders, registry):
    """It was nowhere as the flow was opened, so nobody knows yet where its
    names start. The next Run asks again, with the names as they are then."""
    graph = flow_of(registry, *READS)
    graph.starts_from = None
    place = graph.place = places.place_of(graph, folders.flow)
    places.look_again(graph)
    assert graph.place is place             # nobody has asked for the first
    assert folders.named(place.base) == "own"
    graph.set_param(next(iter(graph.nodes)), "path", "b.csv")
    folders.put("cwd b.csv")
    places.look_again(graph)
    assert folders.named(graph.place.base) == "cwd"
    place = graph.place
    places.look_again(graph)
    assert graph.place is place             # it is known from here on


def test_whoever_needs_the_folder_waits_for_the_first(folders, registry,
                                                      monkeypatch):
    """Steps that run together ask together. The disk is asked by one."""
    folders.put("cwd data/sales.csv")
    graph = flow_of(registry, *READS)
    graph.starts_from = None
    place = places.place_of(graph, folders.flow)
    asked, there, found = [], places._there, []

    def slowly(path, memo=None):
        asked.append(path)
        time.sleep(0.05)
        return there(path, memo)
    monkeypatch.setattr(places, "_there", slowly)
    steps = [threading.Thread(target=lambda: found.append(place.base))
             for _ in range(5)]
    for step in steps:
        step.start()
    for step in steps:
        step.join()
    assert set(map(folders.named, found)) == {"cwd"} and len(found) == 5
    assert len(asked) == 1


def test_the_window_can_ask_without_the_disk(folders, registry, monkeypatch):
    folders.put("cwd data/sales.csv")
    graph = flow_of(registry, *READS)
    graph.starts_from = None
    place = graph.place = places.place_of(graph, folders.flow)
    with monkeypatch.context() as patched:
        patched.setattr(places, "_there", None)
        assert place.base_now == str(folders.own)
        assert places.start_to_note(graph) is None      # nobody has asked yet
    assert place.base == place.base_now == str(folders.cwd)


def test_a_working_folder_that_is_gone(folders, registry, monkeypatch):
    """It can be deleted under a program that runs, except on Windows."""
    def gone():
        raise FileNotFoundError(2, "No such file or directory")

    graph = flow_of(registry, *READS)
    graph.starts_from = None
    with monkeypatch.context() as patched:
        patched.setattr(os, "getcwd", gone)
        place = places.place_of(graph, folders.flow)
    assert place.base == str(folders.own)


def test_what_the_file_says(folders, registry):
    """Also if there is no such name in it yet: one may be typed later, and
    without a word it would be taken for a file from before."""
    graph = flow_of(registry, (CSV, {"path": str(folders.own / READ)}))
    assert graph_to_dict(graph)["graph"]["starts_from"] == ""
    graph.starts_from = None                # opened, and it said nothing
    graph.place = places.place_of(graph, folders.flow)
    assert places.start_to_note(graph) == ""
    graph = flow_of(registry, *READS)
    assert graph_to_dict(graph)["graph"]["starts_from"] == ""
    graph.set_starts_from(str(folders.said))
    data = graph_to_dict(graph)
    assert data["graph"]["starts_from"] == str(folders.said)
    assert graph_from_dict(data, registry).starts_from == str(folders.said)
    del data["graph"]["starts_from"]
    again = graph_from_dict(data, registry)
    assert again.starts_from is None
    assert "starts_from" not in graph_to_dict(again)["graph"]   # not known yet
    data["graph"]["starts_from"] = 5
    assert graph_from_dict(data, registry).starts_from is None


@pytest.mark.parametrize("there", ["cwd", "own"])
def test_all_of_it_reads_and_writes_in_the_same_folder(
        folders, registry, qtbot, monkeypatch, there):
    """And so what is written is what is read again, also by code of one's
    own as long as that is in the working folder."""
    from flograph.engine import ExecutionEngine
    folders.put(f"{there} data/sales.csv", "cwd out/", "own out/")
    if there == "own":              # as a schedule starts it
        monkeypatch.chdir(folders.own)
    graph = flow_of(registry, *READS, *WRITES)
    read, write = graph.nodes.values()
    graph.connect(read.id, "table", write.id, "table")
    own = graph.add_node(make_node(OWN, "user.own"))
    graph.connect(write.id, "table", own.id, "table")
    graph.connect(write.id, "flow", own.id, "flow")
    graph.starts_from = None
    graph.place = places.place_of(graph, folders.flow)
    engine = ExecutionEngine(graph)
    with qtbot.waitSignal(engine.run_finished, timeout=30_000):
        engine.run_all()
    assert there in engine.cache.outputs_for(own.id)["text"]
    assert os.listdir(folders.root / there / "out") == ["totals.csv"]
    other = "own" if there == "cwd" else "cwd"
    assert not os.listdir(folders.root / other / "out")
