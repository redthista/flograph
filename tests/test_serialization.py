import json

import pytest

from flograph.core import Frame, Graph, GraphError, NodeStatus, Page, Tile
from flograph.core.serialization import (
    SCHEMA_VERSION, _layout_mark, graph_from_dict, graph_to_dict, load, save,
)


def build_project_graph(registry) -> Graph:
    graph = Graph()
    const = registry.instantiate("flograph.util.constant", pos=(0, 0))
    script = registry.instantiate("flograph.scripting.python_script", pos=(200, 50))
    graph.add_node(const)
    graph.add_node(script)
    graph.set_param(const.id, "value", "hello")
    graph.connect(const.id, "value", script.id, "in1")
    graph.add_frame(Frame(id="f1", title="Stage 1", rect=(0, 0, 400, 300)))
    return graph


def test_round_trip_dict_equality(registry):
    graph = build_project_graph(registry)
    data = graph_to_dict(graph)
    restored = graph_from_dict(json.loads(json.dumps(data)), registry)
    assert graph_to_dict(restored) == data


def test_node_color_survives_round_trip(registry):
    graph = build_project_graph(registry)
    const = next(n for n in graph.nodes.values()
                 if n.type_id == "flograph.util.constant")
    graph.set_color(const.id, "#ab12cd")
    data = graph_to_dict(graph)
    restored = graph_from_dict(json.loads(json.dumps(data)), registry)
    assert restored.nodes[const.id].color == "#ab12cd"
    # untouched nodes keep the default (None)
    script = next(n for n in graph.nodes.values()
                  if n.type_id == "flograph.scripting.python_script")
    assert restored.nodes[script.id].color is None


def test_loaded_nodes_are_dirty_and_idle(registry):
    graph = build_project_graph(registry)
    for node_id in graph.nodes:
        graph.mark_clean(node_id)
        graph.set_status(node_id, NodeStatus.DONE)
    restored = graph_from_dict(graph_to_dict(graph), registry)
    for node in restored.nodes.values():
        assert node.dirty and node.status == NodeStatus.IDLE


def test_forked_code_survives_round_trip(registry):
    graph = build_project_graph(registry)
    script = next(n for n in graph.nodes.values()
                  if n.type_id == "flograph.scripting.python_script")
    graph.set_code(script.id, """
NODE = {"label": "Custom", "category": "Scripting",
        "inputs": [("in1", "any", {"optional": True})],
        "outputs": [("out1", "any"), ("extra", "number")]}
def run(ctx, in1):
    return {"out1": in1, "extra": 1}
""")
    restored = graph_from_dict(graph_to_dict(graph), registry)
    restored_script = restored.nodes[script.id]
    assert restored_script.forked
    assert restored_script.label == "Custom"
    assert restored_script.spec.output("extra") is not None


def test_file_save_load(registry, tmp_path):
    graph = build_project_graph(registry)
    path = tmp_path / "project.flograph"
    save(graph, path)
    restored = load(path, registry)
    assert graph_to_dict(restored) == graph_to_dict(graph)


def test_a_plain_file_is_utf8_whatever_the_locale(registry, tmp_path):
    """Raw UTF-8 in a hand-written or shipped file: Windows' cp1252 has no
    character for some of these bytes and garbles the rest."""
    g = Graph()
    node = g.add_node(registry.instantiate("flograph.scripting.flow_output"))
    g.set_param(node.id, "name", "café \u201d \U0001f3cf")
    path = tmp_path / "raw.flowf"
    path.write_text(json.dumps(graph_to_dict(g), ensure_ascii=False),
                    encoding="utf-8")
    loaded = load(path, registry)
    assert loaded.nodes[node.id].params["name"] == "café \u201d \U0001f3cf"


def test_bad_json_rejected(registry, tmp_path):
    path = tmp_path / "broken.flograph"
    path.write_text("{not json")
    with pytest.raises(GraphError, match="invalid JSON"):
        load(path, registry)


def test_neither_a_bundle_nor_text(registry, tmp_path):
    """A bundle whose first bytes are gone is one, or somebody's picture."""
    path = tmp_path / "hole.flograph"
    path.write_bytes(b"\0" * 80 + b"\xff\xfe\x99")
    with pytest.raises(GraphError, match="or its beginning is damaged"):
        load(path, registry)


def test_newer_schema_rejected(registry):
    with pytest.raises(GraphError, match="newer than this flograph") as said:
        graph_from_dict({"schema": SCHEMA_VERSION + 1, "graph": {},
                         "flograph_version": "9.8.7"}, registry)
    assert "saved by a newer flograph (9.8.7). Update flograph to open it" \
        in str(said.value)


def test_unknown_type_becomes_broken_placeholder(registry):
    data = {"schema": 1, "graph": {"nodes": [
        {"id": "x", "type": "flograph.gone.mystery", "pos": [0, 0],
         "params": {"note": "kept"}, "code": None, "label": None},
    ], "connections": [], "frames": []}}
    graph = graph_from_dict(data, registry)
    node = graph.nodes["x"]
    assert node.spec.broken
    assert node.type_id == "flograph.gone.mystery"
    assert node.status == NodeStatus.ERROR
    assert node.params == {"note": "kept"}


def test_broken_node_keeps_its_wiring(registry):
    const = registry.instantiate("flograph.util.constant", pos=(0, 0))
    data = {"schema": 1, "graph": {"nodes": [
        {"id": const.id, "type": const.type_id, "pos": [0, 0],
         "params": dict(const.params), "code": None, "label": None},
        {"id": "y", "type": "flograph.gone.mystery", "pos": [200, 0],
         "params": {}, "code": None, "label": None},
    ], "connections": [
        {"id": "c1", "src": [const.id, "value"], "dst": ["y", "in1"]},
    ], "frames": []}}
    restored = graph_from_dict(data, registry)
    broken = restored.nodes["y"]
    assert broken.spec.input("in1") is not None
    assert len(restored.connections) == 1


def test_rest_of_graph_still_loads_alongside_a_broken_node(registry):
    graph = build_project_graph(registry)
    data = graph_to_dict(graph)
    data["graph"]["nodes"].append(
        {"id": "z", "type": "flograph.gone.mystery", "pos": [400, 0],
         "params": {}, "code": None, "label": None})
    restored = graph_from_dict(data, registry)
    assert len(restored.nodes) == 3
    assert restored.nodes["z"].spec.broken


class TestPageSerialization:
    def test_pages_round_trip(self, registry):
        graph = build_project_graph(registry)
        const_id = next(iter(graph.nodes))
        graph.add_page(Page(id="p1", title="Sales"))
        graph.add_tile("p1", Tile(id="t1", node_id=const_id, port="value",
                                  rect=(10, 20, 400, 300)))
        graph.add_tile("p1", Tile(id="t2", node_id=const_id))
        graph.add_page(Page(id="p2", title="Ops"))
        data = graph_to_dict(graph)
        restored = graph_from_dict(json.loads(json.dumps(data)), registry)
        assert graph_to_dict(restored) == data
        assert list(restored.pages) == ["p1", "p2"]
        tile = restored.pages["p1"].tiles["t1"]
        assert (tile.node_id, tile.port) == (const_id, "value")
        assert tile.rect == (10.0, 20.0, 400.0, 300.0)
        assert restored.pages["p1"].tiles["t2"].port is None

    def test_file_without_pages_loads(self, registry):
        data = graph_to_dict(build_project_graph(registry))
        del data["graph"]["pages"]
        restored = graph_from_dict(data, registry)
        assert restored.pages == {}

    def test_tile_referencing_missing_node_survives(self, registry):
        graph = build_project_graph(registry)
        graph.add_page(Page(id="p1"))
        graph.add_tile("p1", Tile(id="t1", node_id="deleted-node", port="table"))
        data = graph_to_dict(graph)
        restored = graph_from_dict(data, registry)
        assert restored.pages["p1"].tiles["t1"].node_id == "deleted-node"
        assert graph_to_dict(restored) == data


def test_grown_spare_ports_survive_round_trip(registry):
    """A Concatenate wired past its declared ports reloads with both the
    grown port and its wire — the file carries the extras explicitly."""
    graph = Graph()
    a = registry.instantiate("flograph.util.constant", pos=(0, 0))
    b = registry.instantiate("flograph.util.constant", pos=(0, 100))
    cat = registry.instantiate("flograph.transform.concatenate", pos=(200, 50))
    for n in (a, b, cat):
        graph.add_node(n)
    graph.connect(a.id, "value", cat.id, "top")
    conn, _ = graph.connect(b.id, "value", cat.id, "more")
    assert conn.dst_port == "in3"   # landing on the spare grew a real port

    data = json.loads(json.dumps(graph_to_dict(graph)))
    restored = graph_from_dict(data, registry)
    reloaded = next(n for n in restored.nodes.values()
                    if n.type_id == "flograph.transform.concatenate")
    assert reloaded.spec.input("in3") is not None
    assert restored.input_connection(reloaded.id, "in3") is not None
    # and the invitation came back on the reloaded node too
    assert reloaded.spec.inputs[-1].name == "more"
    assert graph_to_dict(restored) == data


class TestAWireThatNoLongerFits:
    """Issues 10: one out-of-date wire made the whole project unopenable."""

    def _data(self, registry, src_port="value", dst_node=None):
        graph = build_project_graph(registry)
        data = graph_to_dict(graph)
        conn = data["graph"]["connections"][0]
        conn["src"][1] = src_port
        if dst_node is not None:
            conn["dst"][0] = dst_node
        return data

    def test_a_renamed_port_costs_the_wire_not_the_project(self, registry):
        restored = graph_from_dict(self._data(registry, src_port="table"),
                                   registry)
        assert len(restored.nodes) == 2
        assert restored.connections == {}
        assert len(restored.frames) == 1
        (line,) = restored.dropped_connections
        assert "Constant.table" in line and "no output port 'table'" in line

    def test_an_end_the_file_does_not_contain_costs_the_wire(self, registry):
        restored = graph_from_dict(
            self._data(registry, dst_node="not-in-this-file"), registry)
        assert restored.connections == {}
        (line,) = restored.dropped_connections
        assert "not-in-this-file.in1" in line

    def test_a_file_that_fits_drops_nothing(self, registry):
        restored = graph_from_dict(self._data(registry), registry)
        assert len(restored.connections) == 1
        assert restored.dropped_connections == []

    def test_a_save_after_leaves_the_wire_out(self, registry, tmp_path):
        restored = graph_from_dict(self._data(registry, src_port="table"),
                                   registry)
        save(restored, tmp_path / "p.json")
        again = load(tmp_path / "p.json", registry)
        assert again.connections == {} and again.dropped_connections == []


def test_a_node_says_which_edition_it_was_saved_with(registry):
    graph = build_project_graph(registry)
    entries = graph_to_dict(graph)["graph"]["nodes"]
    for entry in entries:
        assert entry["version"] == graph.nodes[entry["id"]].spec.version

    # a script need not declare one, and then the file says nothing
    script = next(n for n in graph.nodes.values()
                  if n.type_id == "flograph.scripting.python_script")
    graph.set_code(script.id, '''
NODE = {"label": "Mine", "category": "Test", "inputs": [("in1", "any")],
        "outputs": [("out1", "any")]}
def run(ctx, in1):
    return {"out1": in1}
''')
    entry = next(e for e in graph_to_dict(graph)["graph"]["nodes"]
                 if e["id"] == script.id)
    assert "version" not in entry


def test_the_edition_in_the_file_is_not_read_back(registry):
    graph = build_project_graph(registry)
    data = graph_to_dict(graph)
    before = json.loads(json.dumps(data))
    for entry in data["graph"]["nodes"]:
        entry["version"] = "99.0"
    restored = graph_from_dict(data, registry)
    assert not any(n.spec.broken for n in restored.nodes.values())
    assert graph_to_dict(restored) == before


def test_a_node_that_is_not_installed_keeps_its_edition(registry):
    """Whoever has the node needs to know which one the flow was made with."""
    data = {"schema": 1, "graph": {"nodes": [
        {"id": "a", "type": "pack.sap.read_orders", "version": "2.3",
         "params": {"x": 1}, "code": None},
        {"id": "b", "type": "pack.sap.read_orders", "code": None}]}}
    graph = graph_from_dict(data, registry)
    assert all(node.spec.broken for node in graph.nodes.values())
    first, second = graph_to_dict(graph)["graph"]["nodes"]
    assert first["version"] == "2.3" and first["params"] == {"x": 1}
    assert "version" not in second


class TestWhatAFrameHoldsBack:
    def _frame(self, graph, registry, **flags):
        node = graph.add_node(registry.instantiate("flograph.util.constant"))
        graph.add_frame(Frame(id="f1", title="Stage", **flags))
        graph.frame_holds["f1"] = [node.id, "deleted-since"]
        return node

    @pytest.mark.parametrize("flags", [{"active": False}, {"manual": True}])
    def test_it_survives_a_round_trip(self, registry, flags):
        graph = Graph()
        node = self._frame(graph, registry, **flags)
        data = json.loads(json.dumps(graph_to_dict(graph)))
        assert data["graph"]["frames"][0]["holds"] == [node.id]
        restored = graph_from_dict(data, registry)
        assert restored.frame_holds == {"f1": [node.id]}
        assert graph_to_dict(restored) == data

    @pytest.mark.parametrize("change, still_true", [
        (lambda g: g["nodes"][0].update(pos=[900, 0]), False),
        (lambda g: g["nodes"][0].update(canvas="tab"), False),
        (lambda g: g["nodes"].append({**g["nodes"][0], "id": "added"}), False),
        (lambda g: g["frames"][0].update(rect=[0, 0, 9000, 9000]), False),
        (lambda g: g["frames"][1].update(collapsed=True), False),
        (lambda g: g["frames"][0].pop("holds_layout"), False),
        (lambda g: g["frames"][0].update(rect="wide"), False),
        # and what has nothing to do with where things are
        (lambda g: g["nodes"][0].update(label="Renamed", locked=True), True),
        (lambda g: g["nodes"].reverse(), True),
        (lambda g: g["frames"][0].update(rect=[0, 0, 300, 200]), True),
    ], ids=["moved", "other canvas", "added", "wider frame", "other frame",
            "no mark", "nonsense", "renamed", "reordered", "whole numbers"])
    def test_it_is_only_true_of_the_layout_it_was_saved_with(
            self, registry, change, still_true):
        """A script that moves a node into the frame, or adds one there, has
        no canvas to ask what the frame holds now."""
        graph = Graph()
        node = self._frame(graph, registry, active=False)
        graph.add_node(registry.instantiate("flograph.util.constant"))
        graph.add_frame(Frame(id="f2", title="Other"))
        data = json.loads(json.dumps(graph_to_dict(graph)))
        change(data["graph"])
        if data["graph"]["frames"][0]["rect"] == "wide":
            from flograph.core.serialization import _saved_holds
            assert _saved_holds(data["graph"]) == {}
            return
        assert graph_from_dict(data, registry).frame_holds == (
            {"f1": [node.id]} if still_true else {})

    def test_a_script_that_loads_moves_and_saves_is_noticed_too(self, registry):
        graph = Graph()
        node = self._frame(graph, registry, active=False)
        loaded = graph_from_dict(graph_to_dict(graph), registry)
        loaded.move_node(node.id, (900.0, 0.0))
        assert graph_from_dict(graph_to_dict(loaded), registry).frame_holds == {}
        # with a canvas to ask, it is an answer again
        loaded.frame_holds = {"f1": []}
        assert graph_from_dict(graph_to_dict(loaded),
                               registry).frame_holds == {"f1": []}

    def test_a_frame_that_holds_nothing_back_says_nothing(self, registry):
        graph = Graph()
        self._frame(graph, registry)
        data = graph_to_dict(graph)
        assert "holds" not in data["graph"]["frames"][0]
        assert graph_from_dict(data, registry).frame_holds == {}

    def test_nothing_in_it_is_not_the_same_as_not_known(self, registry):
        graph = Graph()
        graph.add_frame(Frame(id="empty", title="E", manual=True))
        graph.add_frame(Frame(id="older", title="O", manual=True))
        graph.frame_holds["empty"] = []
        restored = graph_from_dict(graph_to_dict(graph), registry)
        assert restored.frame_holds == {"empty": []}


class TestALockedStepInAFileFromTheReleaseBefore:
    """That one drew a locked step in the corner of the canvas once the file
    had been opened, and saved what the frames hold with it standing there."""

    @staticmethod
    def _held(registry, node, frame, others, seen):
        """What a file says the frame `off` holds. `seen` ends the mark of a
        file from a release that draws a locked step in its place."""
        graph = {
            "nodes": [{"id": "send", "type": "flograph.util.constant",
                       "pos": [900, 300], "locked": True, **node}],
            "frames": [{"id": "off", "rect": [400, 150, 900, 500],
                        "active": False, **frame}, *others]}
        graph["frames"][0]["holds_layout"] = _layout_mark(graph) + seen
        return graph_from_dict({"schema": 1, "graph": graph},
                               registry).frame_holds.get("off")

    @pytest.mark.parametrize("node, frame, others, right", [
        ({}, {"holds": []}, [], False),
        ({"pos": [2000, 300]}, {"holds": ["send"]}, [], False),
        ({"canvas": "tab"}, {"holds": [], "canvas": "tab"}, [], False),
        ({}, {"holds": []}, [{"id": "lid", "rect": [0, 0, 60, 60],
                              "collapsed": True, "members": ["send"],
                              "member_frames": ["off"]}], False),
        # and these are as good as they ever were
        ({}, {"holds": ["send"]}, [], True),
        ({"pos": [2000, 300]}, {"holds": []}, [], True),
        # its middle is what counts: 30 right of its place, 25 below
        ({"pos": [390, 140]}, {"holds": ["send"]}, [], True),
        ({"pos": [1290, 300]}, {"holds": []}, [], True),
        ({"locked": False}, {"holds": []}, [], True),
        ({"canvas": "tab"}, {"holds": []}, [], True),
        ({}, {"holds": [], "collapsed": True}, [], True),
        ({"canvas": "tab"}, {"holds": ["send"], "own_canvas": "tab"}, [],
         True),
        ({}, {"holds": []}, [{"id": "lid", "rect": [0, 0, 60, 60],
                              "collapsed": True, "members": ["send"]}], True),
        ({}, {"holds": []}, [{"id": "lid", "rect": [0, 0, 60, 60],
                              "collapsed": True, "member_frames": ["off"]}],
         True),
    ], ids=["lost", "taken in", "on a tab", "folded away with its frame",
            "held", "elsewhere", "over the near edge", "over the far edge",
            "not locked", "on another canvas", "folded", "a box",
            "folded away elsewhere", "frame folded away without it"])
    def test_it_is_believed_unless_it_cant_be_right(
            self, registry, node, frame, others, right):
        held = self._held(registry, node, frame, others, "")
        assert held == (frame["holds"] if right else None)
        # this release saw it where it stands, so there is nothing to doubt
        assert self._held(registry, node, frame, others,
                          "+locked") == frame["holds"]

    def test_the_mark_is_the_one_that_release_writes(self):
        assert _layout_mark({
            "nodes": [{"id": "send", "pos": [900, 300]}],
            "frames": [{"id": "off", "rect": [400, 150, 900, 500]}]}) == (
                "909b1d857b85fa04")

    def test_what_the_canvas_says_now_is_kept_as_it_is(self, registry):
        """A card over the edge of the frame, by its place in it and by its
        middle outside: only the canvas can tell."""
        graph = Graph()
        node = graph.add_node(
            registry.instantiate("flograph.util.constant", pos=(100, 100)))
        graph.add_frame(Frame(id="off", title="Off", active=False,
                              rect=(0, 0, 300, 200)))
        graph.frame_holds["off"] = []
        plain = graph_to_dict(graph)["graph"]
        assert plain["frames"][0]["holds_layout"] == _layout_mark(plain)
        graph.set_locked(node.id, True)
        for _ in range(2):      # and by a script that has no canvas to ask
            data = json.loads(json.dumps(graph_to_dict(graph)))
            graph = graph_from_dict(data, registry)
            assert graph.frame_holds == {"off": []}
