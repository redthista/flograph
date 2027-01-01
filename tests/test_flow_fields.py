"""What a flow's file says of the flow as a whole and of its pages gets to the
window and back into the file: opening moves a flow into the window's own graph
field by field, and what is left out there is lost without a word."""
import copy
import importlib.resources

import pytest

from flograph.core import Graph, NodeRegistry, Page, serialization
from flograph.core.serialization import graph_from_dict, graph_to_dict
from flograph.ui import mainwindow
from flograph.ui.commands import DuplicatePageCommand

TILE = {"id": "t", "node": "n", "port": None, "rect": [0, 0, 400, 300], "z": 0,
        "aspect": 1.5, "style": {"frame_width": 2}}

#: Everything that can be set, and what a newer flograph might add.
WHOLE = {
    "flograph_version": "99.1",
    "schema": serialization.SCHEMA_VERSION,
    "graph": {
        "nodes": [{"id": "n", "type": "flograph.io.table", "pos": [0, 0]}],
        "connections": [],
        "frames": [{"id": "f", "title": "Frame", "rect": [0, 0, 300, 200]}],
        "shapes": [{"id": "s", "kind": "rect"}],
        "pages": [
            {"id": "d", "title": "Dashboard", "kind": "dashboard",
             "color": "#336699", "group": "Monthly", "maximized_tile": "t",
             "view_mode": True, "fit_to_window": True,
             "background": "#223344", "tile_style": {"frame_width": 1},
             "tiles": [TILE], "scroll_below": 0.4},
            {"id": "r", "title": "Report", "kind": "report", "body": "# June",
             "custom_css": "h1 {}", "setup": {"orientation": "landscape"},
             "preview_mode": "web", "web": {"sidebar": "open"},
             "preview_zoom": 1.25, "preview_flow": True,
             "preview_on_submit": True},
            {"id": "c", "title": "Part", "kind": "canvas", "frame": "f"},
        ],
        "env_path": "keys.env",
        "date_order": "month",
        "ai_privacy": {"level": "names"},
        "page_group_colors": {"Monthly": "#ff0000"},
        "folded_page_groups": ["Monthly"],
        "canvases_folded": True,
        "canvas_views": {"": [0.5, 10.0, 20.0]},
        "open_page": "d",
        "opens_as_app": True,
        "folders": ["S:/Sales/2026", "C:/Sales"],
        "starts_from": "S:/Sales",
        "guide": {"by": "a newer flograph", "steps": [1, 2]},
    },
}
NEW = ("open_page", "opens_as_app", "folders")


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def whole(registry):
    return graph_from_dict(copy.deepcopy(WHOLE), registry)


def test_what_is_set_is_read(whole):
    assert whole.open_page == "d" and whole.opens_as_app is True
    assert whole.saved_in == ["S:/Sales/2026", "C:/Sales"]
    assert whole.starts_from == "S:/Sales"
    assert whole.made_with == "99.1"
    assert whole.unknown == {"guide": WHOLE["graph"]["guide"]}
    assert whole.pages["d"].unknown == {"scroll_below": 0.4}
    assert whole.pages["r"].unknown == {}


def test_it_is_written_as_it_was_read(whole):
    written = graph_to_dict(whole)
    for key in (*NEW, "starts_from", "guide", "date_order",
                "folded_page_groups"):
        assert written["graph"][key] == WHOLE["graph"][key], key
    assert written["graph"]["pages"][0]["scroll_below"] == 0.4
    assert written["flograph_version"] == serialization.FLOGRAPH_VERSION


def test_a_flow_without_any_of_it_is_written_as_before(registry):
    graph = Graph()
    graph.add_page(Page(id="d"))
    graph.place = object()              # where it stands is not for the file
    graph.made_with = "0.1.2"
    written = graph_to_dict(graph)
    assert not {*NEW, "place", "made_with", "unknown"} & {
        *written["graph"], *written["graph"]["pages"][0], *written}
    again = graph_from_dict(written, registry)
    assert (again.open_page, again.opens_as_app, again.saved_in) == (
        "", False, [])


@pytest.mark.parametrize("bad", [None, 3, "S:/Sales", {"a": 1}, [None, ""]])
def test_folders_that_are_none(registry, bad):
    data = {"schema": serialization.SCHEMA_VERSION, "graph": {"folders": bad}}
    assert graph_from_dict(data, registry).saved_in == []


def test_what_flograph_writes_is_no_surprise_to_it(whole, registry):
    """A key that is written and not named as known would come back twice:
    once as itself, and once more for good."""
    assert set(WHOLE["graph"]) - {"guide"} == serialization.FLOW_KEYS
    for page in graph_to_dict(whole)["graph"]["pages"]:
        assert set(page) - {"scroll_below"} <= serialization.PAGE_KEYS
    flows = [path for path in
             importlib.resources.files("flograph.templates").iterdir()
             if path.name.endswith(".flograph")]
    assert flows
    for path in flows:
        graph = serialization.load(path, registry)
        assert not graph.unknown, path.name
        assert not any(p.unknown for p in graph.pages.values()), path.name


def test_the_window_loses_none_of_it(qtbot, registry, whole):
    window = mainwindow.MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    before = graph_to_dict(whole)
    whole.place = object()
    window._replace_graph(whole)
    assert graph_to_dict(window.graph) == before
    assert window.graph.place is whole.place
    assert window.graph.made_with == "99.1"
    window._replace_graph(Graph())
    assert not {*NEW, "guide"} & set(graph_to_dict(window.graph)["graph"])
    assert window.graph.place is None and window.graph.made_with == ""


def test_a_copy_of_a_page_keeps_what_is_not_known(whole):
    DuplicatePageCommand(whole, "d").redo()
    copied = list(whole.pages.values())[-1]
    assert copied.unknown == {"scroll_below": 0.4}
    assert copied.unknown is not whole.pages["d"].unknown
