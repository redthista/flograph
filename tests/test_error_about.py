"""What a stopped step's error is about (`NodeError.about`): a file, a column,
a password. It is read from the error itself, so that whoever offers help never
has to guess from a sentence."""
from __future__ import annotations

import pandas as pd
import pytest

from flograph.core import Graph
from flograph.core.amounts import amounts
from flograph.core.headings import find_all
from flograph.core.script import (
    MissingDependencyError, NodeScriptError, node_filename)
from flograph.engine import ExecutionEngine
from flograph.engine.errors import build_node_error, build_script_error
from flograph.folders import require_files, search
from tests.conftest import make_node

TABLE = pd.DataFrame({"region": ["N", "S"], "price": ["ten", "9"]})


def about(raises, files=None, inputs=None):
    """What the error is about that this raises in a step."""
    try:
        raises()
    except BaseException as exc:                        # noqa: BLE001
        return build_node_error("n", "", exc, inputs or {}, files).about
    raise AssertionError("it did not stop")


def throws(exc):
    def raises():
        raise exc
    return raises


def kind(name, base=Exception, module="somewhere", **has):
    """An error of a library that needn't be here."""
    return type(name, (base,), {"__module__": module, **has})


# --------------------------------------------------------------- the files

def test_a_file_that_is_not_there(tmp_path):
    path = str(tmp_path / "sales.csv")
    assert about(lambda: pd.read_csv(path)) == {
        "kind": "file", "name": path, "path": path}


def test_it_goes_by_the_name_the_flow_has_for_it(tmp_path):
    path = str(tmp_path / "data" / "sales.csv")
    assert about(lambda: open(path), {path: "data/sales.csv"}) == {
        "kind": "file", "name": "data/sales.csv", "path": path}
    # and by the only one there is where the error names none
    assert about(throws(FileNotFoundError("nothing there")),
                 {path: "data/sales.csv"}) == {
        "kind": "file", "name": "data/sales.csv", "path": path}
    assert about(throws(FileNotFoundError("nothing there")),
                 {path: "data/sales.csv", "other": "other"}) == {"kind": "file"}


def test_a_file_that_is_held():
    held = PermissionError(13, "Permission denied", "stock.xlsx")
    assert about(throws(held))["kind"] == "held"
    # an error of a program that may not be started is about no file
    assert about(throws(PermissionError(13, "Permission denied"))) == {}


def test_a_folder_where_a_file_should_be(tmp_path):
    assert about(lambda: open(tmp_path)) == {
        "kind": "unreadable", "name": str(tmp_path), "path": str(tmp_path)}


def test_a_file_with_nothing_to_read(tmp_path):
    empty = tmp_path / "sales.csv"
    empty.touch()
    assert about(lambda: pd.read_csv(empty), {str(empty): "sales.csv"}) == {
        "kind": "unreadable", "name": "sales.csv", "path": str(empty)}


def test_a_folder_of_files(tmp_path):
    gone = str(tmp_path / "gone")
    assert about(lambda: search(gone, (".csv",))) == {
        "kind": "file", "name": gone, "path": gone}
    assert about(lambda: require_files([], str(tmp_path), (".csv",), False)) \
        == {"kind": "file", "name": str(tmp_path), "path": str(tmp_path),
            "why": "empty"}


def test_what_a_step_writes_is_not_what_it_reads(tmp_path):
    """Choosing another file for it would put the source in the place of the
    file that is written."""
    out = str(tmp_path / "gone" / "out.csv")
    # it is the folder that is not there
    folder = {"kind": "folder", "path": str(tmp_path / "gone")}
    files = {"in.csv": "in.csv", out: ""}
    assert about(lambda: TABLE.to_csv(out)) == folder
    for write in (lambda: TABLE.to_csv(out), lambda: open(out, "w")):
        assert about(write, files) == {**folder, "name": out}
    here = str(tmp_path / "out.csv")
    lost = FileNotFoundError(2, "No such file or directory", here)
    assert about(throws(lost), {here: ""}) == {}
    # but one that is open in Excel is in the way there too
    held = PermissionError(13, "Permission denied", out)
    assert about(throws(held), {out: ""})["kind"] == "held"


# --------------------------------------------------------------- the data

def test_a_column_that_is_not_there():
    assert about(lambda: find_all(TABLE, "sold")) == {
        "kind": "column", "name": "sold"}
    assert about(lambda: TABLE["sold"], inputs={"table": TABLE}) == {
        "kind": "column", "name": "sold"}
    # a key of something else is not a column
    assert about(lambda: {"a": 1}["sold"], inputs={"table": TABLE}) == {}


def test_text_where_numbers_are_needed():
    assert about(lambda: amounts(TABLE["price"], "price", "stop")) == {
        "kind": "numbers", "name": "price"}


# ------------------------------------------------------------ this computer

def test_a_package_that_is_not_here():
    assert about(lambda: __import__("no_such_module.part")) == {
        "kind": "package", "name": "no_such_module"}
    script = MissingDependencyError("no_such_module")
    assert build_script_error("n", "", script).about == {
        "kind": "package", "name": "no_such_module"}
    assert build_script_error("n", "", NodeScriptError("no run()")).about == {}


def test_the_package_an_excel_reader_needs(monkeypatch):
    from flograph import readers
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    assert about(lambda: readers.excel_engine(None, "calamine", "a.xlsx")) == {
        "kind": "package", "name": "python_calamine"}


def test_no_memory():
    assert about(throws(MemoryError())) == {"kind": "memory"}


# -------------------------------------------------------------- the servers

def _asked(host):
    url = type("Url", (), {"host": host})
    return type("Request", (), {"url": url})


HTTPX = dict(module="httpx")
SQL = dict(module="sqlalchemy.exc", statement=None)


@pytest.mark.parametrize("error, says", [
    (kind("ConnectError", kind("NetworkError", **HTTPX), **HTTPX, request=_asked("data.example.com")),
     {"why": "unreachable", "name": "data.example.com"}),
    (kind("ReadTimeout", kind("TimeoutException", **HTTPX), **HTTPX),
     {"why": "silent"}),
    (ConnectionRefusedError, {"why": "unreachable"}),
    (kind("ReadTimeout", kind("Timeout", OSError, module="requests"),
          module="requests"), {"why": "silent"}),
    (kind("URLError", OSError, module="urllib.error"),
     {"why": "unreachable"}),
    (kind("OperationalError", **SQL, orig=ConnectionError()),
     {"why": "unreachable"}),
    (kind("InterfaceError", **SQL, orig=Exception("28000", "no")),
     {"why": "login"}),
    (kind("OperationalError", **SQL, orig=Exception(1045, "no")),
     {"why": "login"}),
    (kind("OperationalError", **SQL,
          orig=type("InvalidPassword", (Exception,), {"sqlstate": "28P01"})()),
     {"why": "login"}),
], ids=lambda value: getattr(value, "__name__", None))
def test_a_server_that_does_not_play_along(error, says):
    assert about(throws(error("no"))) == {"kind": "server", **says}


@pytest.mark.parametrize("error", [
    # the server is there, and what it was asked is what is wrong
    kind("OperationalError", module="sqlalchemy.exc", statement="SELECT",
         orig=Exception("no such table")),
    kind("ProgrammingError", **SQL, orig=Exception("no")),
    # it answered, with something else than what was hoped for
    kind("HTTPError", kind("URLError", OSError), module="urllib.error"),
    # a file, whatever the library calls it
    kind("OperationalError", **SQL,
         orig=kind("OperationalError", module="sqlite3")("no")),
], ids=["asked wrongly", "programming", "answered", "sqlite"])
def test_not_the_server(error):
    assert about(throws(error("no"))) == {}


def test_a_step_that_gives_up_by_itself_has_no_server():
    source = "def run():\n    raise TimeoutError('The child flow took too long')"
    space = {"__name__": "node"}
    exec(compile(source, node_filename("n"), "exec"), space)
    assert about(space["run"]) == {}


# ---------------------------------------------------------- the step itself

def test_a_slip_is_about_nothing():
    assert about(lambda: int("x")) == {}


def test_an_error_can_say_it():
    said = ValueError("no")
    said.about = {"kind": "file", "name": "a.csv"}
    assert about(throws(said)) == {"kind": "file", "name": "a.csv"}
    said.about = {"kind": 7}                    # anybody can write a step
    assert about(throws(said)) == {}


# --------------------------------------------------------- through the engine

@pytest.fixture
def stops(qtbot):
    """Runs a step and gives what its error is about."""
    def run(node):
        graph = Graph()
        graph.add_node(node)
        engine = ExecutionEngine(graph)
        errors = []
        engine.node_failed.connect(lambda _id, error: errors.append(error))
        with qtbot.waitSignal(engine.run_finished, timeout=20_000):
            engine.run_all()
        [error] = errors
        return error.about
    return run


def test_a_reader_whose_file_is_gone(registry, stops, tmp_path):
    node = registry.instantiate("flograph.io.read_csv")
    node.params["path"] = path = str(tmp_path / "sales.csv")
    found = stops(node)
    assert (found["kind"], found["name"]) == ("file", path)


def test_a_file_picked_on_a_page(registry, stops, tmp_path):
    """The step's own words name the file, and the error has no field for it."""
    node = registry.instantiate("flograph.input.file_pick")
    node.params["value"] = path = str(tmp_path / "sales.csv")
    found = stops(node)
    assert (found["kind"], found["name"]) == ("file", path)


def test_a_password_this_pc_does_not_have(stops):
    node = make_node('''
NODE = {"label": "Query", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("table", "dataframe")]}
PARAMS = [{"name": "url", "type": "string", "default": "${env:SALES_DB}"}]
def run(ctx):
    return {"table": None}
''')
    assert stops(node) == {"kind": "secret", "name": "SALES_DB"}


def test_a_setting_that_is_empty_is_about_nothing(stops):
    node = make_node('''
NODE = {"label": "Query", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("table", "dataframe")]}
PARAMS = [{"name": "url", "type": "string", "default": "${nowhere}"}]
def run(ctx):
    return {"table": None}
''')
    assert stops(node) == {}
