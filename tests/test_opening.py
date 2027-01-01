"""Opening a flow: its file is read once, all of it in one go, and what is in
it is the same whichever way it is read (core.container.ProjectFile)."""
import os
import shutil
import sys
import threading
import tracemalloc
import warnings
import zipfile

import pytest

from flograph import opening
from flograph.core import Graph, NodeRegistry, container, serialization
from flograph.core.graph import GraphError
from flograph.engine import ExecutionEngine
from flograph.engine import cache_persistence as cp
from flograph.engine.cache import OutputCache
from flograph.ui import mainwindow
from flograph.ui.mainwindow import MainWindow

TABLE = '{"columns": ["n"], "rows": [[1], [2]]}'


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def window(qtbot, registry):
    win = MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    return win


@pytest.fixture
def flow(qtbot, registry, tmp_path):
    """The file of a flow that has run: a table, what shows it, a variable."""
    graph = Graph()
    table = graph.add_node(registry.instantiate("flograph.io.table"))
    table.params["data"] = TABLE
    shown = graph.add_node(registry.instantiate("flograph.viz.show_table"))
    graph.connect(table.id, "table", shown.id, "table")
    engine = ExecutionEngine(graph)
    engine.run_all()
    qtbot.waitUntil(lambda: not engine.active, timeout=20000)
    path = tmp_path / "numbers.flograph"
    cp.write_project(path, cp.plan_project_save(
        graph, engine.cache, engine.history))
    return path


class _Opens:
    """Which thread opened the file, once for each time."""

    def __init__(self):
        self.watched, self.by = None, []
        sys.addaudithook(self._heard)       # there is no taking one out again

    def _heard(self, event, args):
        if (self.watched and event == "open"
                and isinstance(args[0], (str, os.PathLike))
                and os.path.basename(os.fspath(args[0])) == self.watched):
            self.by.append(threading.get_ident())

    def here(self):
        return self.by.count(threading.get_ident())


_opens = _Opens()


@pytest.fixture
def opens(flow):
    _opens.watched, _opens.by = flow.name, []
    yield _opens
    _opens.watched = None


def test_opening_reads_the_file_once(window, flow, opens):
    assert window.open_path(str(flow), confirm=False)
    assert opens.here() == 1
    assert not any(node.dirty for node in window.graph.nodes.values())
    assert len(window.engine.history.all()) == 1


def test_showing_an_unsaved_version_reads_the_file_once(
        window, flow, registry, opens):
    loaded = serialization.load(flow, registry)
    opens.by.clear()
    window.show_unsaved_graph(loaded, str(flow), "", "Recovered")
    assert opens.here() == 1
    assert len(window.engine.history.all()) == 1


def everything(path, registry):
    """What opening finds in a project's file."""
    graph = serialization.load(path, registry)
    cache = OutputCache()
    back = cp.register_cache(graph, cache, path, before_update=True)
    report = cp.restore_report(graph, path, back)
    return (serialization.graph_to_dict(graph), sorted(back),
            {n: cache.peek(n) for n in back}, report,
            [r.when for r in cp.load_run_history(path)],
            cp.saved_results(path), cp.sidecar_stats(path))


def test_the_same_is_found_in_it_either_way(flow, registry):
    held = container.ProjectFile(flow)
    assert everything(held, registry) == everything(flow, registry)
    assert everything(held, registry)[1]


def test_a_flow_with_its_results_beside_it(flow, registry, tmp_path):
    """How projects were kept before they were one file."""
    old = tmp_path / "old.flograph"
    with zipfile.ZipFile(flow) as bundle:
        old.write_bytes(bundle.read(container.PROJECT_MEMBER))
        beside = cp._cache_dir_for(old)
        for member in bundle.namelist():
            if member.startswith(container.CACHE_PREFIX):
                to = beside / member[len(container.CACHE_PREFIX):]
                to.parent.mkdir(parents=True, exist_ok=True)
                to.write_bytes(bundle.read(member))
    held = container.ProjectFile(old)
    assert not held.is_bundle
    assert everything(held, registry) == everything(old, registry)
    assert everything(held, registry)[1]


def test_what_was_read_stays_what_it_was(flow, registry, tmp_path):
    """Somebody saves over it while it is being opened."""
    held = container.ProjectFile(flow)
    before = everything(flow, registry)[0]
    empty = tmp_path / "empty.flograph"
    cp.write_project(empty, cp.plan_project_save(
        Graph(), OutputCache(), ExecutionEngine(Graph()).history))
    os.replace(empty, flow)
    assert everything(held, registry)[0] == before
    assert container.ProjectFile(flow).state != held.state


@pytest.mark.parametrize("keep", [0.95, 0.5, 0.1])
def test_a_file_that_is_cut_short(flow, registry, keep):
    whole = flow.read_bytes()
    flow.write_bytes(whole[:int(len(whole) * keep)])
    held = container.ProjectFile(flow)
    for path in (flow, held):
        with pytest.raises(serialization.DamagedProject):
            serialization.load(path, registry)
    assert cp.load_run_history(held) == cp.load_run_history(flow) == []


@pytest.mark.parametrize("member", [
    container.PROJECT_MEMBER, container.MANIFEST_MEMBER,
    container.RUNS_MEMBER])
def test_a_part_that_is_damaged(flow, registry, member):
    with zipfile.ZipFile(flow) as bundle:
        info = bundle.getinfo(member)
    data = bytearray(flow.read_bytes())
    start = info.header_offset + 30 + len(member) + 5
    for at in range(start, start + min(20, info.compress_size - 5)):
        data[at] ^= 0xFF
    flow.write_bytes(data)
    held = container.ProjectFile(flow)
    if member == container.PROJECT_MEMBER:
        for path in (flow, held):
            with pytest.raises(serialization.DamagedProject):
                serialization.load(path, registry)
    else:
        assert everything(held, registry) == everything(flow, registry)


def _written(path, *members):
    """A bundle of these members, (name, data) each, in this order."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")     # two of one name
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bundle:
            for name, data in members:
                bundle.writestr(name, data)
    return path


def _of(flow, name=container.PROJECT_MEMBER):
    with zipfile.ZipFile(flow) as bundle:
        return bundle.read(name)


@pytest.mark.parametrize("name", [
    container.PROJECT_MEMBER, container.MANIFEST_MEMBER, "assets/x"])
def test_two_parts_of_one_name(window, flow, registry, tmp_path, told, name):
    """Which of them counts would depend on who reads it. It isn't a damaged
    file either, of which something is to be saved."""
    path = _written(tmp_path / "two.flograph", (name, _of(flow)),
                    (container.PROJECT_MEMBER, _of(flow)), (name, b"{}"))
    for each in (path, container.ProjectFile(path)):
        with pytest.raises(GraphError, match="two parts") as raised:
            serialization.load(each, registry)
        assert not isinstance(raised.value, serialization.DamagedProject)
        assert serialization.salvage(each, registry) is None
    assert not window.open_path(str(path), confirm=False)
    assert len(told) == 1 and "two parts" in told[0]


def test_what_is_left_is_read_as_the_list_says(flow, registry, tmp_path):
    """Whoever tells somebody of a damaged flow and whoever then opens it find
    the same one."""
    path = _written(tmp_path / "p.flograph",
                    (container.PROJECT_MEMBER, _of(flow)),
                    (container.MANIFEST_MEMBER, b"{}"))
    whole = path.read_bytes()
    listed = whole.rindex(b"PK\x01\x02", 0, whole.rindex(b"PK\x01\x02"))
    for damaged in (whole[:-30],                # no list at all
                    whole[:listed + 46] + b"q" + whole[listed + 47:]):
        path.write_bytes(damaged)
        held = container.ProjectFile(path)
        with pytest.raises(serialization.DamagedProject):
            serialization.load(held, registry)
        assert held.left()[container.PROJECT_MEMBER] == _of(flow)
        assert set(serialization.salvage(held, registry).nodes) == set(
            serialization.load(flow, registry).nodes)


@pytest.mark.parametrize("names, there", [("ab", True), ("aa", False)])
def test_what_is_left_is_the_same_without_the_files_kept_in_it(
        tmp_path, names, there):
    """The page about a flow leaves those out. The first one is damaged."""
    path = _written(tmp_path / "p.flograph",
                    *((container.ASSET_PREFIX + name, b"kept" * 9)
                      for name in names),
                    (container.PROJECT_MEMBER, b"{}"))
    data = path.read_bytes()[:-30]
    at = data.index(b"assets/a") + len("assets/a")
    path.write_bytes(data[:at] + b"\xff\xff" + data[at + 2:])
    for whole in (True, False):
        left = container.ProjectFile(path, whole=whole).left()
        assert (container.PROJECT_MEMBER in left) is there


@pytest.mark.parametrize("listed", [True, False])
def test_a_part_is_no_bigger_than_it_says(tmp_path, listed):
    """What is packed small can be big when it is unpacked."""
    big = 40 << 20
    path = _written(tmp_path / "p.flograph",
                    (container.PROJECT_MEMBER, bytes(big)))
    data = bytearray(path.read_bytes())
    for at, place in ((0, 22), (data.rindex(b"PK\x01\x02"), 24)):
        data[at + place:at + place + 4] = (100).to_bytes(4, "little")
    path.write_bytes(data if listed else data[:-10])
    tracemalloc.start()
    try:
        held = container.ProjectFile(path)
        assert container.flow_and_results(held)[0] is None
        assert tracemalloc.get_traced_memory()[1] < big / 4
    finally:
        tracemalloc.stop()


def test_a_flow_bigger_than_the_memory(window, flow, told, monkeypatch):
    def read(path):
        raise MemoryError
    monkeypatch.setattr(opening, "read", read)
    assert not window.open_path(str(flow), confirm=False)
    assert "memory" in told[0] and window.status_message() == ""


def test_a_flow_that_needs_more_than_the_memory(window, flow, told,
                                                monkeypatch):
    def load(file, registry):
        raise MemoryError
    monkeypatch.setattr(serialization, "load", load)
    assert not window.open_path(str(flow), confirm=False)
    assert "memory" in told[0] and window.status_message() == ""


@pytest.mark.parametrize("name", ["p.flograph", "p.flowf"])
def test_a_text_that_is_all_brackets(window, tmp_path, told, name):
    path, text = tmp_path / name, b"[" * 200_000
    if name.endswith("flowf"):
        path.write_bytes(text)
    else:
        _written(path, (container.PROJECT_MEMBER, text))
    assert not window.open_path(str(path), confirm=False)
    assert told[0].startswith(f"{name} couldn't be opened.")


def test_the_file_can_be_replaced_afterwards(flow, tmp_path):
    """Nothing keeps it open. Windows wouldn't let anybody save it."""
    held = container.ProjectFile(flow)
    other = tmp_path / "other.flograph"
    shutil.copy(flow, other)
    os.replace(other, flow)
    assert held.read_text(container.PROJECT_MEMBER)


@pytest.mark.parametrize("name, project, workflow", [
    ("Sales.flograph", True, False), ("SALES.FLOGRAPH", True, False),
    ("Sales.FlowF", False, True), ("Sales.xlsx", False, False)])
def test_what_a_file_is_by_its_name(name, project, workflow):
    assert container.is_project_name(name) is project
    assert container.is_workflow_name(name) is workflow


# ---------------------------------------------------------- which file

@pytest.mark.parametrize("args, file", [
    ([], ""),
    (["Sales.flograph"], "Sales.flograph"),
    (["SALES.FLOGRAPH"], "SALES.FLOGRAPH"),
    (["steps.flowf"], "steps.flowf"),
    (["--odd", "Sales.flograph"], "Sales.flograph"),
    (["Sales.xlsx"], ""),
    (["open", "Sales.flograph"], "Sales.flograph"),
    (["open", "Sales.xlsx"], "Sales.xlsx"),
    (["open"], "")])
def test_the_file_a_command_names(args, file, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert opening.asked_for(args) == (str(tmp_path / file) if file else "")


@pytest.fixture
def told(monkeypatch):
    """What the window says in a box of its own."""
    said = []
    monkeypatch.setattr(mainwindow.QMessageBox, "critical",
                        lambda parent, title, text: said.append(text))
    return said


def test_a_flow_that_is_not_there(window, tmp_path, told):
    path = tmp_path / "Sales figures.flograph"
    assert not window.open_path(str(path), confirm=False)
    assert told == ["Sales figures.flograph isn't there, or this PC can't "
                    f"reach the folder it is in:\n\n{tmp_path}"]
    assert window.status_message() == ""
    assert str(path) not in window._recent_files()


def test_a_folder_with_the_name_of_a_flow(window, tmp_path, told):
    folder = tmp_path / "Sales.flograph"
    folder.mkdir()
    assert not window.open_path(str(folder), confirm=False)
    assert "This is a folder" in told[0] and "\\\\" not in told[0]


@pytest.mark.parametrize("content", [b"PK\x03\x04 and so on", b"a,b\n1,2\n",
                                     b"", b'{"a": 1}'])
def test_a_file_of_another_kind(window, tmp_path, told, content):
    path = tmp_path / "Sales.xlsx"
    path.write_bytes(content)
    assert not window.open_path(str(path), confirm=False)
    assert "Sales.xlsx" in told[0] and "damaged" not in told[0]
    assert window.status_message() == ""


def test_a_whole_workbook(window, tmp_path, told):
    path = tmp_path / "Sales.xlsx"
    with zipfile.ZipFile(path, "w") as workbook:
        workbook.writestr("xl/workbook.xml", "<workbook/>")
    assert not window.open_path(str(path), confirm=False)
    assert told[0].startswith("flograph can't open Sales.xlsx as a flow.")


def test_a_flow_under_another_name(window, flow, tmp_path):
    """Some mail programs add .zip to what they hand on."""
    path = tmp_path / "numbers.flograph.zip"
    shutil.copy(flow, path)
    assert window.open_path(str(path), confirm=False)
    assert window.graph.nodes


def test_a_name_in_capitals(window, qtbot, flow, tmp_path, monkeypatch):
    """It is saved where it is, and not under a second name."""
    path = tmp_path / "LOUD.FLOGRAPH"
    shutil.copy(flow, path)
    assert window.open_path(str(path), confirm=False)
    monkeypatch.setattr(mainwindow.QFileDialog, "getSaveFileName",
                        lambda *args: pytest.fail("asked for a name"))
    window.graph.set_label(next(iter(window.graph.nodes)), "Renamed")
    assert window._save()
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=20000)
    assert b"Renamed" in zipfile.ZipFile(path).read(container.PROJECT_MEMBER)
    monkeypatch.setattr(mainwindow.QFileDialog, "getSaveFileName",
                        lambda *args: (str(tmp_path / "TWO.FLOGRAPH"), ""))
    assert window._save_as()
    assert window._project_path == str(tmp_path / "TWO.FLOGRAPH")
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=20000)


def test_a_workflow_in_capitals_is_saved_as_a_project(
        window, qtbot, flow, registry, tmp_path, monkeypatch):
    path = tmp_path / "STEPS.FLOWF"
    serialization.save(serialization.load(flow, registry), path)
    assert window.open_path(str(path), confirm=False)
    assert "Save writes a .flograph project" in window.status_message()
    monkeypatch.setattr(mainwindow.QFileDialog, "getSaveFileName",
                        lambda *args: (str(path), ""))
    assert window._save()
    assert window._project_path == str(tmp_path / "STEPS.flograph")
    qtbot.waitUntil(lambda: window._cache_save_signals is None, timeout=20000)
