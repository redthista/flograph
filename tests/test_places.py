"""Where the files a flow names are on this PC (`flograph.places`): real folders
in a temporary one, laid out as they are after a flow was handed on."""
from __future__ import annotations

import os
from datetime import datetime

import pytest

from flograph import places, sources
from flograph.core import Graph, NodeInstance
from flograph.core.serialization import graph_from_dict, graph_to_dict
from flograph.places import (
    Found, Place, Start, here, in_words, settle, to_write)
from tests.conftest import make_node

CSV = "flograph.io.read_csv"


@pytest.fixture(autouse=True)
def elsewhere(tmp_path, monkeypatch):
    """The working folder, as it is for a window: one that has nothing to do
    with the flow."""
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return cwd


def put(path, text="region,sold\nN,1\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return str(path)


def stands(folder, *was, **more):
    folder.mkdir(parents=True, exist_ok=True)
    return Place(str(folder / "sales.flograph"), tuple(map(str, was)), **more)


def step(registry, type_id=CSV, **params):
    node = NodeInstance.create(registry.get(type_id))
    node.params = {**node.params, **params}
    return node


# ------------------------------------------------------------ a flow at home

def test_a_file_that_is_there_is_read_there(tmp_path):
    """By the text itself: a path that needed no help is not touched."""
    path = put(tmp_path / "flow" / "data" / "sales.csv")
    place = stands(tmp_path / "flow", tmp_path / "flow")
    assert here(path, place) == Found(path)
    assert here(f" {path} ", place).path.strip() == path
    assert here(path, None) == Found(path)


@pytest.mark.parametrize("text", [
    "", "https://example.com/sales.csv", "sqlite:///sales.db",
    "data:image/png;base64,AAAA", "two\nlines", "x" * 5000])
def test_what_is_no_path_is_left_alone(tmp_path, text):
    assert here(text, stands(tmp_path / "flow", tmp_path)) == Found(text)


def test_a_relative_path_is_beside_the_flow(tmp_path, elsewhere):
    path = put(tmp_path / "flow" / "data" / "sales.csv")
    assert here("data/sales.csv", stands(tmp_path / "flow")) == Found(path)


def test_a_name_starts_from_one_folder_only(tmp_path):
    """The one beside the flow is told of, and never taken by itself. A file
    that isn't in the folder is not there, wherever else there is one."""
    start = tmp_path / "start"
    beside = put(tmp_path / "flow" / "data" / "sales.csv")
    place = stands(tmp_path / "flow", start=Start(str(start)))
    path = str(start / "data" / "sales.csv")
    assert here("data/sales.csv", place) == Found(
        path, there=False, offered=(beside,))
    put(start / "data" / "sales.csv")
    found = here("data/sales.csv", place)
    assert found == Found(path, other=beside)
    assert in_words(found, "Sales") == (
        f"Sales is read from {start / 'data'}. There is also a sales.csv "
        "beside this flow.")
    assert to_write("out/total.csv", place) == str(start / "out" / "total.csv")


def test_a_name_means_its_file_however_old_that_is(tmp_path):
    """It is said, and read all the same."""
    path = put(tmp_path / "flow" / "sales.csv")
    os.utime(path, (10 ** 9,) * 2)
    read = {"kind": "file", "path": str(tmp_path / "before" / "sales.csv"),
            "as": "sales.csv", "sig": [99, 2 * 10 ** 18]}
    found = here("sales.csv", stands(tmp_path / "flow", reads=(read,)))
    assert found == Found(path, older=10 ** 9) and found.is_news([])
    assert in_words(found, "Sales") == (
        f"Sales is read from {path}. That one was saved on 9 September 2001, "
        "and is older than the one the figures came from before.")


def test_the_two_may_be_one_folder(tmp_path, monkeypatch):
    put(tmp_path / "flow" / "sales.csv")
    monkeypatch.chdir(tmp_path / "flow")
    assert here("sales.csv", stands(tmp_path / "flow")) == Found("sales.csv")


def test_a_name_that_leads_nowhere(tmp_path):
    """It is noticed once it comes, and an error says where it is looked for. A picture that was pasted into a setting is no path."""
    place = stands(tmp_path / "flow")
    beside = str(tmp_path / "flow" / "data" / "sales.csv")
    assert here("data/sales.csv", place) == Found(beside, there=False)
    for text in ("iVBORw0KGgoAAAANSUhEUgAA/AB", "<svg><g/></svg>"):
        assert here(text, place) == Found(text, there=False)


def test_a_path_through_the_folder_above(tmp_path):
    """The path says so itself, and counts from the flow like any other."""
    path = put(tmp_path / "team" / "shared" / "sales.csv")
    place = stands(tmp_path / "team" / "flow")
    assert here("../shared/sales.csv", place).path == path


def test_a_home_folder(tmp_path, monkeypatch):
    """`~` is whoever runs the flow, and never somebody else."""
    monkeypatch.setenv("HOME", str(tmp_path / "me"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "me"))
    put(tmp_path / "me" / "sales.csv")
    put(tmp_path / "flow" / "sales.csv")
    place = stands(tmp_path / "flow", tmp_path / "me")
    assert here("~/sales.csv", place) == Found("~/sales.csv")
    assert here("~/gone.csv", place) == Found("~/gone.csv")


# --------------------------------------------------- a flow that was handed on

def test_a_flow_that_was_moved_with_its_files(tmp_path):
    named = str(tmp_path / "maker" / "data" / "sales.csv")
    path = put(tmp_path / "mine" / "data" / "sales.csv")
    found = here(named, stands(tmp_path / "mine", tmp_path / "maker"))
    assert found.path == path and named in found.how and not found.other
    assert in_words(found) == (
        f"Read from {path}. The flow names {named}, which isn't there.")


def test_a_flow_that_came_from_another_kind_of_pc(tmp_path):
    """By the text: a drive letter means nothing on Linux, and the other way
    round."""
    path = put(tmp_path / "mine" / "data" / "sales.csv")
    for named, was in ((r"Q:\Maker\Flows\data\sales.csv", r"Q:\Maker\Flows"),
                       ("/srv/maker/flows/data/sales.csv",
                        "/srv/maker/flows/"),
                       (r"\\no-such-server\team\flows\data\sales.csv",
                        r"\\no-such-server\team\flows")):
        assert here(named, stands(tmp_path / "mine", was)).path == path, named


def test_windows_has_no_upper_and_lower_case_in_a_folder(tmp_path):
    path = put(tmp_path / "mine" / "data" / "sales.csv")
    place = stands(tmp_path / "mine", r"q:\MAKER\Flows")
    assert here(r"Q:\Maker\flows/data/sales.csv", place).path == path
    place = stands(tmp_path / "mine", "/srv/MAKER")
    named = "/srv/maker/data/sales.csv"
    assert here(named, place) == Found(named, there=False, offered=(path,))


def test_the_newest_folder_that_leads_somewhere(tmp_path):
    named = str(tmp_path / "work" / "flows" / "data" / "sales.csv")
    path = put(tmp_path / "mine" / "flows" / "data" / "sales.csv")
    place = stands(tmp_path / "mine", tmp_path / "work" / "flows",
                   tmp_path / "work")
    assert here(named, place).path == path


@pytest.mark.parametrize("same", [True, False])
def test_two_that_could_be_it(tmp_path, same):
    """If they are not the same, nobody but the user can say which."""
    named = str(tmp_path / "work" / "flows" / "sales.csv")
    two = (put(tmp_path / "mine" / "sales.csv", "a\n1\n"),
           put(tmp_path / "mine" / "flows" / "sales.csv",
               "a\n1\n" if same else "a\n2\n"))
    place = stands(tmp_path / "mine", tmp_path / "work" / "flows",
                   tmp_path / "work")
    found = here(named, place)
    if same:
        assert found.path == two[0] and not found.offered
    else:
        assert found == Found(named, offered=two, there=False)
        assert in_words(found).endswith("None is read until you choose one.")


def test_only_below_the_folder_and_never_above(tmp_path):
    """A path that leaves the folder of the flow does not say what is where
    here. One with the same name is offered."""
    put(tmp_path / "shared" / "sales.csv")
    named = str(tmp_path / "gone" / "shared" / "sales.csv")
    was = tmp_path / "gone" / "flows"
    place = stands(tmp_path / "mine", was)
    assert here(named, place) == Found(named, there=False)
    through = os.path.join(str(was), "..", "shared", "sales.csv")
    assert here(through, place) == Found(through, there=False)
    beside = put(tmp_path / "mine" / "sales.csv")
    found = here(named, place)
    assert found == Found(named, offered=(beside,), there=False)
    assert in_words(found) == (
        f"{named} is not there. There is a sales.csv beside this flow, at "
        f"{beside}. It is not read unless you choose it.")


@pytest.mark.parametrize("was, named", [
    ("Q:\\", r"Q:\data\sales.csv"),
    (r"\\server\team", r"\\server\team\data\sales.csv"),
    (r"Q:\Users\anna", r"Q:\Users\anna\data\sales.csv"),
    (r"Q:\Users", r"Q:\Users\anna\data\sales.csv"),
    ("/home/anna", "/home/anna/data/sales.csv"),
    ("/", "/data/sales.csv")])
def test_never_from_a_whole_drive_a_share_or_a_home(tmp_path, was, named):
    beside = put(tmp_path / "mine" / "data" / "sales.csv")
    found = here(named, stands(tmp_path / "mine", was))
    assert found == Found(named, offered=(beside,), there=False)


def test_a_flow_folder_copied_from_last_year(tmp_path):
    """The path still leads to the old folder, and that is read as it always
    was. It is said, because nobody would expect it."""
    named = put(tmp_path / "2025" / "data" / "sales.csv")
    other = put(tmp_path / "2026" / "data" / "sales.csv", "region,sold\nN,2\n")
    found = here(named, stands(tmp_path / "2026", tmp_path / "2025"))
    assert found == Found(named, other=other)
    assert in_words(found, "Sales") == (
        f"Sales is read from {tmp_path / '2025' / 'data'}. There is also a "
        "sales.csv beside this flow.")
    # in its own folder there is nothing to say
    assert here(named, stands(tmp_path / "2025", tmp_path / "2025")) \
        == Found(named)


def test_a_link_to_the_file_is_the_file(tmp_path):
    named = put(tmp_path / "2025" / "data" / "sales.csv")
    (tmp_path / "2026" / "data").mkdir(parents=True)
    try:
        os.link(named, tmp_path / "2026" / "data" / "sales.csv")
    except OSError:
        pytest.skip("no links here")
    place = stands(tmp_path / "2026", tmp_path / "2025")
    assert here(named, place) == Found(named)


# --------------------------------------------------------- folders, patterns

def test_a_pattern_is_there_if_it_finds_something(tmp_path):
    put(tmp_path / "mine" / "data" / "jan.csv")
    named = str(tmp_path / "maker" / "data" / "*.csv")
    place = stands(tmp_path / "mine", tmp_path / "maker")
    assert here(named, place).path == str(
        tmp_path / "mine" / "data" / "*.csv")
    assert here("data/*.csv", place).path == str(
        tmp_path / "mine" / "data" / "*.csv")
    assert not here(str(tmp_path / "maker" / "data" / "*.xlsx"), place).there
    # a name with a bracket in it is a name
    path = put(tmp_path / "mine" / "sales [1].csv")
    assert here("sales [1].csv", place) == Found(path)


def test_a_folder_that_is_named_and_there_is_read_empty_or_not(tmp_path):
    """Nothing in it can be the answer. That there is one with files beside
    the flow is said."""
    named = tmp_path / "maker" / "inbox"
    named.mkdir(parents=True)
    put(tmp_path / "mine" / "inbox" / "a.csv")
    found = here(str(named), stands(tmp_path / "mine", tmp_path / "maker"))
    assert found == Found(str(named),
                          other=str(tmp_path / "mine" / "inbox"))
    assert "There is also a folder inbox beside" in in_words(found)


# ------------------------------------------------------------ what is written

def test_what_is_written_by_a_relative_path_is_beside_the_flow(tmp_path,
                                                               monkeypatch):
    place = stands(tmp_path / "flow")
    assert to_write("out/total.csv", place) == str(
        tmp_path / "flow" / "out" / "total.csv")
    path = str(tmp_path / "elsewhere" / "total.csv")
    for text in (path, "", "~/total.csv", r"Q:\out\total.csv",
                 "https://example.com/x"):
        assert to_write(text, place) == text
    assert to_write("out.csv", None) == "out.csv"
    monkeypatch.chdir(tmp_path / "flow")
    assert to_write("out/total.csv", place) == "out/total.csv"


def test_writing_never_follows_the_flow_to_another_folder(tmp_path):
    named = str(tmp_path / "maker" / "out.csv")
    put(tmp_path / "mine" / "out.csv")
    assert to_write(named, stands(tmp_path / "mine", tmp_path / "maker")) \
        == named


# ----------------------------------------------------------- a step's settings

def test_a_step_gets_the_path_and_keeps_its_setting(tmp_path, registry):
    path = put(tmp_path / "mine" / "sales.csv")
    named = str(tmp_path / "maker" / "sales.csv")
    node = step(registry, path=named)
    before = dict(node.params)
    place = stands(tmp_path / "mine", tmp_path / "maker")
    params, inputs, led = settle(node, node.params, {}, place)
    assert params == {**before, "path": path} and node.params == before
    assert led[named].path == path and led[named].how


def test_a_step_with_nothing_to_find_gets_what_it_had(tmp_path, registry):
    """The very same settings: what is not touched can't be changed by it."""
    node = step(registry, path=put(tmp_path / "flow" / "sales.csv"))
    inputs = {"table": object()}
    got = settle(node, node.params, inputs, stands(tmp_path / "flow"))
    assert got[0] is node.params and got[1] is inputs
    assert settle(node, node.params, inputs, None) == (
        node.params, inputs, {})


def test_paths_in_a_text_line_by_line(tmp_path, registry):
    path = put(tmp_path / "mine" / "sales.csv")
    here_ = put(tmp_path / "other" / "costs.csv")
    named = str(tmp_path / "maker" / "sales.csv")
    text = (f"# {named}\n  sales = {named}\n\ncosts={here_}\n"
            "web = https://example.com/x.csv\nnothing")
    node = step(registry, "flograph.connect.duckdb_query", files=text)
    params, _inputs, led = settle(
        node, node.params, {}, stands(tmp_path / "mine", tmp_path / "maker"))
    assert params["files"] == (
        f"# {named}\n  sales = {path}\n\ncosts={here_}\n"
        "web = https://example.com/x.csv\nnothing")
    assert set(led) == {named, here_}


def test_a_page_typed_into_a_setting_is_no_path(tmp_path, registry):
    page = "<table><tr><td>1</td></tr></table>"
    node = step(registry, "flograph.io.read_html", url=page)
    params, *_ = settle(node, node.params, {}, stands(tmp_path / "flow"))
    assert params["url"] == page


def test_a_path_that_arrives_by_wire(tmp_path, registry):
    put(tmp_path / "mine" / "data" / "a.csv")
    folder = str(tmp_path / "mine" / "data")
    named = str(tmp_path / "maker" / "data")
    node = step(registry, "flograph.io.read_csv_folder")
    place = stands(tmp_path / "mine", tmp_path / "maker")
    for wired in (named, "data"):
        _params, inputs, led = settle(
            node, node.params, {"path_input": wired}, place)
        assert inputs == {"path_input": folder}
        assert led[wired].path == folder
    # a text that leads nowhere is most likely none
    given = {"path_input": "N/A"}
    assert settle(node, node.params, given, place)[1] is given


def test_a_text_for_somebody_elses_step_is_only_a_path_if_it_looks_so(
        tmp_path, registry):
    node = make_node(
        'NODE = {"label": "Own", "category": "x", "version": "1.0",\n'
        '        "inputs": [("name", "string")],\n'
        '        "outputs": [("v", "any")]}\n'
        'PARAMS = [{"name": "path", "type": "file_open", "default": ""}]\n'
        'def run(ctx, name): return {"v": name}\n', "user.own")
    put(tmp_path / "flow" / "north" / "sales.csv")
    place = stands(tmp_path / "flow")
    given = {"name": "north"}
    assert settle(node, node.params, given, place)[1] is given
    _params, inputs, _led = settle(
        node, node.params, {"name": "north/sales.csv"}, place)
    assert inputs["name"] == str(tmp_path / "flow" / "north" / "sales.csv")


def test_file_operations_moves_only_what_it_was_told_to(tmp_path, registry):
    """A relative path means the same file as in every other step. One that
    is gone is gone: a file beside the flow is not deleted in its place."""
    path = put(tmp_path / "mine" / "old.csv")
    named = str(tmp_path / "maker" / "old.csv")
    place = stands(tmp_path / "mine", tmp_path / "maker")
    node = step(registry, "flograph.automation.file_operations",
                operation="delete", source=named)
    assert settle(node, node.params, {}, place)[0] is node.params
    node.params["source"] = "old.csv"
    assert settle(node, node.params, {}, place)[0]["source"] == path


def test_where_file_operations_puts_them(tmp_path, registry):
    place = stands(tmp_path / "mine")
    node = step(registry, "flograph.automation.file_operations")
    to = places.written(node, {**node.params, "operation": "move",
                               "destination": "done"}, place)
    assert to["destination"] == str(tmp_path / "mine" / "done")
    to = places.written(node, {**node.params, "operation": "rename",
                               "destination": "new.csv"}, place)
    assert to["destination"] == "new.csv"


def test_where_a_step_writes(tmp_path, registry):
    node = step(registry, "flograph.io.write_csv", path="out.csv")
    place = stands(tmp_path / "flow")
    assert places.written(node, node.params, place)["path"] == str(
        tmp_path / "flow" / "out.csv")
    assert places.written_by(node, node.params) == {"path": "out.csv"}
    # as the step gets it, on its own thread: that looks at the disk
    assert settle(node, node.params, {}, place)[0]["path"] == str(
        tmp_path / "flow" / "out.csv")
    node.params["path"] = str(tmp_path / "out.csv")
    assert places.written(node, node.params, place) is node.params
    assert settle(node, node.params, {}, place)[0] is node.params


# ------------------------------------------------------ what a flow remembers

def flow_with(registry, *paths, saved_in=()):
    graph = Graph()
    for path in paths:
        graph.add_node(step(registry, path=path))
    graph.saved_in = list(saved_in)
    return graph


def test_a_folder_is_kept_only_if_a_path_begins_with_it(tmp_path, registry):
    file = str(tmp_path / "flow" / "sales.flograph")
    inside = str(tmp_path / "flow" / "data" / "sales.csv")
    note = places.folders_to_note
    assert note(flow_with(registry, inside), file) == [str(tmp_path / "flow")]
    assert note(flow_with(registry, "data/sales.csv"), file) == []
    assert note(flow_with(registry, str(tmp_path / "flow2" / "s.csv")),
                file) == []
    assert note(flow_with(registry), file) == []
    # moved, it goes on saying where the paths are from; the folder it is in
    # now has none
    graph = flow_with(registry, inside, saved_in=[str(tmp_path / "flow"),
                                                  str(tmp_path / "gone")])
    assert note(graph, str(tmp_path / "new" / "sales.flograph")) == [
        str(tmp_path / "flow")]
    # one behind a name counts as well
    query = Graph()
    query.add_node(step(registry, "flograph.connect.duckdb_query",
                        files=f"sales = {inside}\ncosts = x.csv"))
    assert note(query, file) == [str(tmp_path / "flow")]


def test_a_flow_remembers_five_folders_the_newest_first(tmp_path, registry):
    was = [rf"Q:\work\{n}" for n in range(7)]
    graph = flow_with(registry, str(tmp_path / "now" / "a.csv"),
                      *(rf"{folder}\a.csv" for folder in was), saved_in=was)
    assert places.folders_to_note(graph, str(tmp_path / "now" / "f.flograph")
                                  ) == [str(tmp_path / "now"), *was[:4]]


def test_a_home_or_a_drive_is_not_kept(registry):
    graph = flow_with(registry, r"Q:\data\sales.csv",
                      r"Q:\Users\anna\sales.csv", "/home/anna/sales.csv",
                      saved_in=["Q:\\", r"Q:\Users\anna", "/home/anna"])
    assert places.folders_to_note(graph, "sales.flograph") == []


def test_the_folders_are_in_the_file(tmp_path, registry):
    path = str(tmp_path / "flow" / "data" / "sales.csv")
    graph = flow_with(registry, path)
    assert "folders" not in graph_to_dict(graph)["graph"]
    file = str(tmp_path / "flow" / "sales.flograph")
    graph.saved_in = places.folders_to_note(graph, file)
    again = graph_from_dict(graph_to_dict(graph), registry)
    assert places.place_of(again, "x").was == (str(tmp_path / "flow"),)
    assert places.place_of(again, None) is None


def test_which_steps_name_a_file(tmp_path, registry):
    path = str(tmp_path / "flow" / "data" / "sales.csv")
    graph = flow_with(registry, path, "data/sales.csv", "costs.csv")
    graph.add_node(step(registry, "flograph.connect.duckdb_query",
                        files="s = data/sales.csv\nc = costs.csv\n"))
    graph.place = stands(tmp_path / "flow")
    one, two, _three, four = graph.nodes
    same = [(one, "path"), (two, "path"), (four, "files")]
    assert places.steps_naming(graph, path) == same
    assert places.steps_naming(graph, "data/sales.csv") == same
    assert places.steps_naming(graph, "gone.csv") == []

    chosen = put(tmp_path / "flow" / "data" / "feb.csv")
    far = str(tmp_path / "feb.csv")
    values = [places.with_another(graph.nodes[node], setting, path, chosen,
                                  graph.place) for node, setting in same]
    assert values == ["data/feb.csv", "data/feb.csv",
                      "s = data/feb.csv\nc = costs.csv\n"]
    assert places.with_another(graph.nodes[one], "path", path, far,
                               graph.place) == far


@pytest.mark.parametrize("folder, kind", [
    ("C:\\", "root"), ("/", "root"), (r"\\server\team", "root"),
    ("/mnt/team", "root"), (r"C:\Users", "root"),
    (r"C:\Users\anna", "home"), ("/home/anna/", "home"),
    (r"C:\Users\anna\Desktop", "desktop"),
    (r"C:\Users\anna\OneDrive - Team\Desktop", "desktop"),
    ("/home/anna/Downloads", "downloads"),
    (r"C:\Users\anna\Downloads\march", ""),
    (r"C:\Users\anna\Documents", ""), (r"D:\work\desktop", ""),
    (r"C:\Users\anna\AppData\Local\Temp\Temp1_report.zip", "zip"),
    (r"C:\Users\anna\AppData\Local\Temp\Temp1_report.zip\march", "zip"),
    (r"C:\Users\anna\AppData\Local\Temp\7zO4C2A1B3D", "zip"),
    (r"C:\Users\anna\AppData\Local\Temp\Rar$DIa1234.5678", "zip"),
    (r"C:\Users\anna\AppData\Local\Microsoft\Windows\INetCache"
     r"\Content.Outlook\AB12CD34", "mail"),
    (r"C:\Users\anna\AppData\Local\Temp", "temp"),
    (r"C:\Users\anna\AppData\Local\Temp\x", "temp"),
    ("/tmp/x", "temp"), ("/var/tmp", "temp"), ("/srv/tmp", ""), ("", "")])
def test_what_kind_of_folder_it_is(folder, kind, monkeypatch):
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.delenv(name, raising=False)
    assert places.kind_of_folder(folder) == kind


# ------------------------------------------------------------------ in words

def test_an_older_file_is_said_with_its_day():
    def on(*day):
        return in_words(Found("/a/sales.csv", offered=("/b/sales.csv",),
                              there=False,
                              older=datetime(*day, 9).timestamp()))
    year = datetime.now().year
    assert on(year, 1, 5) == (
        "/a/sales.csv is not there. The one beside this flow is older (saved "
        "on 5 January).")
    assert on(2021, 2, 4).endswith("(saved on 4 February 2021).")


def test_a_record_from_before_and_two_files_of_one_name(registry):
    """The release before noted only where a file was. The one of last year is
    named by its whole path, and is not the one meant by a name."""
    node = NodeInstance.create(registry.get("flograph.connect.duckdb_query"))
    node.params["files"] = ("now = data/sales.csv\n"
                            "before = /2025/data/sales.csv")
    record = {"when": 1.0, "reads": [
        {"kind": "file", "path": path, "sig": [1, 2]}
        for path in ("/start/data/sales.csv", "/2025/data/sales.csv")]}
    named = sources.with_names(record, node)
    assert [sources.called(read) for read in named["reads"]] == [
        "data/sales.csv", "/2025/data/sales.csv"]
