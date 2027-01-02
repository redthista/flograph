"""The .floframe component library: saving a frame and reading it back."""
import json
from dataclasses import replace

import pytest
from PySide6.QtCore import QPoint, QPointF
from PySide6.QtWidgets import QInputDialog, QMenu, QMessageBox

from flograph.core import Frame, Page, Shape, Tile
from flograph.core import user_frames as uf
from flograph.core.serialization import graph_from_dict, graph_to_dict
from flograph.engine.scheduler import _InFlight
from flograph.ui import mainwindow
from flograph.ui.commands import ConnectCommand, SetFrameCanvasCommand
from flograph.ui.dashboard.tile_item import NOTHING_TO_SHOW, RUN_PROMPT
from flograph.ui.mainwindow import MainWindow


def payload(label="Filter", param=1, wired=True):
    """A clipboard-shaped fragment: one frame, two nodes, one wire."""
    return {
        "nodes": [
            {"id": "a", "type": "flograph.util.constant", "label": "Load",
             "params": {"value": 1}, "code": None, "pos": [0.0, 0.0]},
            {"id": "b", "type": "flograph.scripting.python_script",
             "label": label, "params": {"n": param}, "code": None,
             "pos": [200.0, 0.0]},
        ],
        "connections": ([{"src": ["a", "out1"], "dst": ["b", "in1"]}]
                        if wired else []),
        "frames": [{"title": "Prep", "rect": [0, 0, 300, 200],
                    "color": "#33415c", "collapsed": True}],
    }


class TestNaming:
    def test_ids_encode_the_layout(self):
        assert uf.frame_id_for(None, "prep") == "frame.prep"
        assert uf.frame_id_for("etl", "prep") == "frame.etl.prep"

    def test_ids_split_back(self):
        assert uf.split_frame_id("frame.prep") == (None, "prep")
        assert uf.split_frame_id("frame.etl.prep") == ("etl", "prep")

    def test_a_node_id_is_rejected(self):
        with pytest.raises(uf.UserFrameError):
            uf.split_frame_id("user.etl.prep")

    def test_names_are_slugged(self):
        assert uf.slugify("Sales Prep!") == "sales_prep"
        assert uf.slugify("???") == "frame"


class TestFingerprint:
    def test_the_same_content_hashes_the_same(self):
        assert uf.content_hash(payload()) == uf.content_hash(payload())

    def test_ids_and_positions_do_not_count(self):
        """Inserting a component regenerates every id and moves it; neither
        means the user changed anything."""
        moved = payload()
        moved["nodes"][0]["id"] = "fresh-uuid"
        moved["nodes"][1]["id"] = "another-uuid"
        moved["connections"] = [{"src": ["fresh-uuid", "out1"],
                                 "dst": ["another-uuid", "in1"]}]
        for node in moved["nodes"]:
            node["pos"] = [999.0, 999.0]
        moved["frames"][0]["rect"] = [500, 500, 300, 200]
        assert uf.content_hash(moved) == uf.content_hash(payload())

    def test_a_changed_param_counts(self):
        assert uf.content_hash(payload(param=2)) != uf.content_hash(payload())

    def test_a_renamed_node_counts(self):
        assert uf.content_hash(payload(label="Sift")) != uf.content_hash(payload())

    def test_rewiring_counts(self):
        assert uf.content_hash(payload(wired=False)) != uf.content_hash(payload())

    def test_the_hash_of_an_ordinary_component_never_moves(self):
        """It is stamped on every copy in people's flows. Another answer here
        and none of them could be updated again."""
        assert uf.content_hash(payload()) == "29d440f95399af995c556141d490ced8"

    def test_a_box_and_its_inputs_and_outputs_count(self):
        """Its ports are what a wire to the box is made to."""
        def box(**port):
            made = payload()
            made["frames"][0].update(own_canvas="any id", ports=[
                {"name": "sales", "node": "a", "port": "in1", "side": "input",
                 **port}])
            return made
        same = box(node="fresh-uuid")
        same["nodes"][0]["id"] = "fresh-uuid"
        same["connections"][0]["src"][0] = "fresh-uuid"
        same["frames"][0]["own_canvas"] = "another id"
        assert uf.content_hash(same) == uf.content_hash(box())
        assert len({uf.content_hash(p) for p in (
            payload(), box(), box(name="orders"), box(port="in2"),
            box(node="b"), box(side="output"))}) == 6


class TestFiles:
    def test_write_then_scan_and_read(self, tmp_path):
        frame_id = uf.write_user_frame(tmp_path, None, "Sales Prep", payload())
        assert frame_id == "frame.sales_prep"
        found = uf.scan(tmp_path)
        assert [f["id"] for f in found] == ["frame.sales_prep"]
        assert found[0]["name"] == "Sales Prep"
        assert found[0]["group"] is None
        assert found[0]["fingerprint"] == uf.content_hash(payload())

    def test_groups_are_one_level_of_subdirectory(self, tmp_path):
        uf.write_user_frame(tmp_path, "etl", "Prep", payload())
        found = uf.scan(tmp_path)
        assert found[0]["id"] == "frame.etl.prep"
        assert found[0]["group"] == "etl"
        assert (tmp_path / "etl" / "prep.floframe").exists()

    def test_writing_over_an_existing_one_is_refused(self, tmp_path):
        uf.write_user_frame(tmp_path, None, "Prep", payload())
        with pytest.raises(uf.UserFrameError):
            uf.write_user_frame(tmp_path, None, "Prep", payload())
        uf.write_user_frame(tmp_path, None, "Prep", payload(), overwrite=True)

    def test_scanning_an_absent_directory_is_empty(self, tmp_path):
        assert uf.scan(tmp_path / "nope") == []

    def test_a_broken_file_is_skipped_not_fatal(self, tmp_path):
        uf.write_user_frame(tmp_path, None, "Good", payload())
        (tmp_path / "broken.floframe").write_text("{not json")
        (tmp_path / "wrong.floframe").write_text(json.dumps({"hello": 1}))
        assert [f["id"] for f in uf.scan(tmp_path)] == ["frame.good"]

    def test_rename_moves_the_file_and_the_name(self, tmp_path):
        uf.write_user_frame(tmp_path, None, "Prep", payload())
        new_id = uf.rename_user_frame(tmp_path, "frame.prep", "Cleanup")
        assert new_id == "frame.cleanup"
        assert not (tmp_path / "prep.floframe").exists()
        assert uf.scan(tmp_path)[0]["name"] == "Cleanup"

    def test_move_between_groups(self, tmp_path):
        uf.write_user_frame(tmp_path, None, "Prep", payload())
        new_id = uf.move_user_frame(tmp_path, "frame.prep", "etl")
        assert new_id == "frame.etl.prep"
        assert uf.scan(tmp_path)[0]["group"] == "etl"
        back = uf.move_user_frame(tmp_path, new_id, None)
        assert back == "frame.prep"

    def test_delete(self, tmp_path):
        uf.write_user_frame(tmp_path, None, "Prep", payload())
        uf.delete_user_frame(tmp_path, "frame.prep")
        assert uf.scan(tmp_path) == []
        with pytest.raises(uf.UserFrameError):
            uf.delete_user_frame(tmp_path, "frame.prep")

    def test_the_payload_survives_the_round_trip(self, tmp_path):
        uf.write_user_frame(tmp_path, None, "Prep", payload())
        data = uf.read(tmp_path / "prep.floframe")
        assert data["payload"]["frames"][0]["collapsed"] is True
        assert len(data["payload"]["nodes"]) == 2


def test_a_from_is_hashed_by_the_name_of_its_goto():
    """It holds the id, which is another in every copy: a copy nobody had
    touched counted as edited from the first moment."""
    def pair(goto, name="Total"):
        made = payload()
        made["nodes"] += [
            {"id": goto, "type": "flograph.util.goto", "label": name,
             "params": {}, "code": None},
            {"id": goto + "+", "type": "flograph.util.goto_from",
             "label": "Back", "params": {"source": goto}, "code": None}]
        return made
    assert uf.content_hash(pair("x")) == uf.content_hash(pair("y"))
    assert uf.content_hash(pair("x")) != uf.content_hash(pair("x", "Sum"))
    # the one stamped on the frame it was saved from until now is still known
    old = uf.content_hash(pair("x"), ids_as_written=True)
    assert old != uf.content_hash(pair("x")) and old in uf.stamps(pair("x"))


def test_a_setting_a_step_has_got_since_is_no_change(registry):
    """Opening a flow gives a step the settings it lacks, and every copy with
    a Join in it would have counted as edited after an update of flograph."""
    for type_id, settings in uf._NEWER.items():
        defaults = registry.get(type_id).default_params()
        assert {key: defaults[key] for key in settings} == settings

        def made(**params):
            return {"nodes": [{"id": "a", "type": type_id, "label": "It",
                               "params": {"how": "x", **params}}]}
        stamped = uf.content_hash(made())
        assert stamped in uf.stamps(made(**settings))
        assert stamped not in uf.stamps(made(**dict.fromkeys(settings, "own")))


def test_settings_that_came_one_after_another():
    """A copy put in between two of them has the one and not the other."""
    def made(lacking=None):
        return {"nodes": [
            {"id": type_id, "type": type_id, "label": "It",
             "params": {} if type_id == lacking else dict(settings)}
            for type_id, settings in uf._NEWER.items()]}
    stamps = set(uf.stamps(made()))
    for type_id in uf._NEWER:
        assert uf.content_hash(made(lacking=type_id)) in stamps


class TestTheMarkOfACopy:
    """`copy_mark`: whatever an update would put back as the component has it."""

    def _copy(self, **step):
        made = payload()
        made["nodes"][0].update(step)
        made["frames"] = [
            {"id": "outer", "title": "Prep", "color": "#33415c",
             "rect": [0, 0, 600, 400], "own_canvas": "c", "ports": [
                 {"name": "sales", "node": "b", "port": "in1",
                  "side": "input"}]},
            {"id": "inner", "title": "Inner", "color": "#33415c",
             "rect": [0, 0, 60, 60], "canvas": "c"}]
        made["shapes"] = [{"id": "s", "kind": "text", "text": "read me",
                           "rect": [0, 0, 100, 40], "canvas": "c"}]
        return made

    def _mark(self, made, usual=None):
        return uf.copy_mark(made, "outer", usual or {})

    @pytest.mark.parametrize("change", [
        {"active": False}, {"manual": True}, {"bypassed": True},
        {"drop_output": True}, {"exclusive": False}, {"description": "why"},
        {"color": "#ff0000"}, {"mark": "emoji", "mark_text": "x"},
        {"params": {"value": 2}}, {"label": "Loaded"}, {"code": "# mine"}],
        ids=lambda change: next(iter(change)))
    def test_counts(self, change):
        assert self._mark(self._copy(**change)) != self._mark(self._copy())

    @pytest.mark.parametrize("change", [
        {"pos": [900.0, 900.0]}, {"preview": False}, {"port_labels": True},
        {"flow_pins": True}, {"ports_collapsed": True}, {"compact_view": True},
        {"extra_inputs": [{"name": "in2", "type": "any"}]}],
        ids=lambda change: next(iter(change)))
    def test_does_not_count(self, change):
        assert self._mark(self._copy(**change)) == self._mark(self._copy())

    def test_the_outer_frame_s_look_and_switches_do_not(self):
        made = self._copy()
        made["frames"][0].update(title="Supplier A", color="#884400",
                                 active=False, manual=True, rect=[9, 9, 60, 60])
        assert self._mark(made) == self._mark(self._copy())
        for key, value in (("title", "Mine"), ("color", "#884400"),
                           ("active", False), ("manual", True)):
            made = self._copy()
            made["frames"][1][key] = value      # one inside it is part of it
            assert self._mark(made) != self._mark(self._copy())

    def test_drawings_behind_a_box_do(self):
        moved, larger, gone, loose = (self._copy() for _ in range(4))
        moved["shapes"][0]["rect"] = [500, 500, 100, 40]
        assert self._mark(moved) == self._mark(self._copy())
        larger["shapes"][0]["rect"] = [0, 0, 300, 40]
        gone["shapes"] = []
        loose["shapes"].append({"id": "t", "kind": "rect",
                                "rect": [0, 0, 9, 9]})
        assert self._mark(larger) != self._mark(self._copy())
        assert self._mark(gone) != self._mark(self._copy())
        assert self._mark(loose) == self._mark(self._copy())

    def test_a_wire_moved_between_two_steps_of_one_name_does(self):
        """By name alone they are the same wires."""
        def two(first, second):
            nodes = [{"id": i, "type": "filter", "label": None,
                      "params": {"q": i * 2}} for i in ("f", "g")]
            made = self._copy()
            made["nodes"] += nodes
            made["connections"] = [{"src": ["a", "out1"], "dst": [first, "t"]},
                                   {"src": ["b", "out1"], "dst": [second, "t"]}]
            return made
        assert self._mark(two("f", "g")) != self._mark(two("g", "f"))
        assert (uf.content_hash(two("f", "g"))
                == uf.content_hash(two("g", "f")))

    def test_wires_crossed_between_two_steps_just_alike_do(self):
        """Each of the two is what it was, and so is every end of a wire."""
        def two(load, script):
            made = self._copy()
            made["nodes"] += [{"id": i, "type": "filter", "label": name,
                               "params": {}} for i, name in (
                ("f", None), ("g", None), ("up", "Up"), ("down", "Down"))]
            made["connections"] = [
                {"src": [a, "out"], "dst": [b, "in"]} for a, b in (
                    ("a", load), ("b", script), ("f", "up"), ("g", "down"))]
            return made
        assert self._mark(two("f", "g")) != self._mark(two("g", "f"))
        assert (uf.content_hash(two("f", "g"))
                == uf.content_hash(two("g", "f")))

    def test_ids_and_settings_as_they_come_do_not(self):
        usual = {("flograph.util.constant", ""): {"value": 1, "new": ""}}
        fresh = json.loads(json.dumps(self._copy()).replace('"a"', '"z"'))
        fresh["nodes"][0]["params"]["new"] = ""
        assert self._mark(fresh, usual) == self._mark(self._copy(), usual)
        fresh["nodes"][0]["params"]["new"] = "mine"
        assert self._mark(fresh, usual) != self._mark(self._copy(), usual)


class TestWhichStepIsWhich:
    """`carry_over`: a new step takes the id of the one it stands in for, and
    with it the wires from outside. On the wrong one they give wrong figures,
    so what could be either of two is left out."""

    #: name, setting, x, y; a copy stands elsewhere than the component does
    AT = (3000, 500)

    def _made(self, steps, wires=(), at=(0, 0), root="f"):
        return {
            "nodes": [{"id": i, "type": "filter", "label": name,
                       "params": {"q": q} if q else {},
                       "pos": [x + at[0], y + at[1]]}
                      for i, (name, q, x, y) in steps.items()],
            "connections": [{"src": [a, "out"], "dst": [b, "in"]}
                            for a, b in wires],
            "frames": [{"id": root, "title": "F",
                        "rect": [at[0], at[1], 900, 600]}]}

    def _pairs(self, old, new, old_wires=(), new_wires=()):
        copy = self._made(old, old_wires, self.AT, "copy")
        kept = uf.carry_over(copy, "copy", self._made(new, new_wires), {})
        assert kept["frames"] == {"f": "copy"}
        self.by_place = sorted(kept["by_place"])
        return kept["nodes"]

    TWO = {"a": (None, "x", 100, 100), "b": (None, "y", 100, 300)}

    @pytest.mark.parametrize("new, pairs", [
        # a name there is one of on both sides, whatever else was changed
        ({"A": ("Load", "other", 700, 0)}, {}),
        # what they are set to tells two of one name apart
        ({"B": (None, "y", 500, 0), "A": (None, "x", 0, 900)},
         {"A": "a", "B": "b"}),
        ({"A": (None, "x", 100, 100), "B": (None, "y", 100, 300),
          "C": (None, "z", 100, 200)}, {"A": "a", "B": "b"}),
        # the other one is then the one that is left
        ({"A": (None, "new", 100, 100), "B": (None, "y", 100, 300)},
         {"A": "a", "B": "b"}),
        # or the order they stand in
        ({"B": (None, "n", 120, 300), "A": (None, "m", 120, 100)},
         {"A": "a", "B": "b"}),
        # with a third one, there is no telling which was changed
        ({"A": (None, "m", 100, 100), "B": (None, "y", 100, 300),
          "C": (None, "n", 100, 200)}, {"B": "b"}),
        # one of them renamed
        ({"A": ("Sales", "x", 100, 100), "B": (None, "n", 100, 350)}, {}),
    ])
    def test_two_of_one_name(self, new, pairs):
        assert self._pairs(self.TWO, new) == pairs

    def test_names_there_is_one_of(self):
        old = {"a": ("Load", "x", 0, 0), "b": (None, "x", 200, 0),
               "c": ("Gone", "x", 400, 0)}
        new = {"B": (None, "y", 0, 0), "A": ("Load", "y", 200, 0),
               "D": ("New", "x", 400, 0)}
        assert self._pairs(old, new) == {"A": "a", "B": "b"}

    def test_the_wires_inside_tell_two_alike_apart(self):
        old = {"s": ("Sales", "", 0, 0), "r": ("Refunds", "", 0, 200),
               "a": (None, "", 200, 0), "b": (None, "", 200, 200)}
        new = {"S": ("Sales", "", 0, 0), "R": ("Refunds", "", 0, 200),
               "A": (None, "", 300, 20), "B": (None, "", 300, 220),
               "C": (None, "", 400, 0)}
        wires = [("s", "a"), ("r", "b")], [("S", "A"), ("R", "B")]
        assert self._pairs(old, new, *wires) == {
            "S": "s", "R": "r", "A": "a", "B": "b"}
        assert not self.by_place
        # but not when each stands where the other one did
        new["A"], new["B"] = (None, "", 200, 200), (None, "", 200, 0)
        assert self._pairs(old, new, *wires) == {"S": "s", "R": "r"}

    def test_where_the_results_go_does_so_too(self):
        """Each stands where the other did, to uncross two wires. By their
        places alone each would have got the other's wire from outside."""
        old = {"a": (None, "", 0, 0), "b": (None, "", 0, 200),
               "n": ("North", "", 300, 0), "s": ("South", "", 300, 200)}
        new = {"A": (None, "", 0, 200), "B": (None, "", 0, 0),
               "N": ("North", "", 300, 0), "S": ("South", "", 300, 200)}
        wires = [("a", "n"), ("b", "s")], [("A", "N"), ("B", "S")]
        assert self._pairs(old, new, *wires) == {"N": "n", "S": "s"}
        new["A"], new["B"] = (None, "", 80, 0), (None, "", 80, 200)
        assert self._pairs(old, new, *wires) == {
            "N": "n", "S": "s", "A": "a", "B": "b"}
        assert not self.by_place

    def test_two_without_a_wire_are_not_the_same_for_that(self):
        """`N` was put before `A`. Neither it nor `a` is fed by anything."""
        old = {"s": ("Sales", "", 0, 0), "a": (None, "", 400, 0)}
        new = {"S": ("Sales", "", 0, 0), "A": (None, "", 400, 0),
               "N": (None, "", 200, 0)}
        assert self._pairs(old, new, (), [("N", "A")]) == {
            "S": "s", "A": "a"}
        assert self.by_place == ["a"]

    def test_a_nudge_does_not_turn_the_order_round(self):
        """From left to right they are now the other way round."""
        old = {"s": ("Sales", "", 0, 0), "a": (None, "x", 200, 0),
               "b": (None, "y", 200, 200)}
        new = {"S": ("Sales", "", 0, 0), "A": (None, "m", 200, 0),
               "B": (None, "n", 180, 200)}
        assert self._pairs(old, new) == {"S": "s", "A": "a", "B": "b"}
        # and with nothing to go by, neither is taken for the other
        del old["s"], new["S"]
        new["A"] = (None, "m", 220, 20)
        assert self._pairs(old, new) == {}

    def test_two_that_are_alike_go_by_their_places(self):
        old = {"s": ("Sales", "", 0, 0), "a": (None, "", 200, 0),
               "b": (None, "", 200, 200)}
        new = {"S": ("Sales", "", 0, 0), "C": (None, "", 200, 100),
               "A": (None, "", 200, 0), "B": (None, "", 200, 200)}
        assert self._pairs(old, new) == {"S": "s", "A": "a", "B": "b"}
        assert self.by_place == ["a", "b"]

    def test_one_that_became_like_the_one_taken_out(self):
        """`b` lost the step that fed it, `a`, and is now all that `a` was."""
        old = {"a": (None, "", 0, 0), "b": (None, "", 200, 0)}
        new = {"B": (None, "", 200, 0)}
        assert self._pairs(old, new, [("a", "b")]) == {}

    def test_frames_and_canvases_go_along(self):
        def made(root, inner, canvas, colour="#1", at=0):
            return {"nodes": [], "frames": [
                {"id": root, "root": True, "title": "F",
                 "rect": [at, at, 60, 60], "own_canvas": canvas + "1"},
                {"id": inner, "root": False, "title": "In", "color": colour,
                 "rect": [at, at, 60, 60], "own_canvas": canvas + "2",
                 "canvas": canvas + "1"},
                {"id": inner + "+", "root": False, "title": inner,
                 "rect": [at, at, 60, 60], "own_canvas": canvas + "3"}]}
        assert uf.carry_over(made("f", "i", "c", at=50), "f",
                             made("F", "I", "C", "#2"), {}) == {
            "nodes": {}, "by_place": [], "frames": {"F": "f", "I": "i"},
            "canvases": {"C1": "c1", "C2": "c2"}}


class TestWhatAComponentGoesBy:
    """An id in the file. Copies knew it by its name, and a rename cut them
    off; the next one saved under that name was offered to them instead."""

    def _found(self, folder, *known):
        found = uf.find(folder, *known)
        return found and found[0]

    def test_renaming_and_moving_keep_it(self, tmp_path):
        uf.write_user_frame(tmp_path, None, "Prep", payload())
        known = uf.read(tmp_path / "prep.floframe")["id"]
        assert self._found(tmp_path, "frame.prep", known) == "frame.prep"
        now = uf.rename_user_frame(tmp_path, "frame.prep", "Clean up")
        assert self._found(tmp_path, "frame.prep", known) == now
        now = uf.move_user_frame(tmp_path, now, "etl")
        assert self._found(tmp_path, "frame.prep", known) == now
        # another one under the old name is not it
        uf.write_user_frame(tmp_path, None, "Prep", payload(param=9))
        assert self._found(tmp_path, "frame.prep", known) == "frame.etl.clean_up"
        uf.delete_user_frame(tmp_path, now)
        assert self._found(tmp_path, "frame.prep", known) is None

    def test_the_next_version_keeps_it(self, tmp_path):
        uf.write_user_frame(tmp_path, None, "Prep", payload())
        known = uf.read(tmp_path / "prep.floframe")["id"]
        uf.write_user_frame(tmp_path, None, "Prep", payload(param=2),
                            overwrite=True)
        assert uf.read(tmp_path / "prep.floframe")["id"] == known

    @pytest.mark.parametrize("how", ["left", "saved", "renamed", "moved"])
    def test_an_old_file_and_an_old_copy(self, tmp_path, how):
        """Neither has one. The copy knows the name, and so does the file from
        then on, wherever it is put."""
        old = {"flograph_component": 1, "name": "Prep", "payload": payload()}
        (tmp_path / "prep.floframe").write_text(json.dumps(old))
        now = "frame.prep"
        if how == "saved":
            uf.write_user_frame(tmp_path, None, "Prep", payload(param=2),
                                overwrite=True)
        elif how == "renamed":
            now = uf.rename_user_frame(tmp_path, now, "Clean")
        elif how == "moved":
            now = uf.move_user_frame(tmp_path, now, "etl")
        assert self._found(tmp_path, "frame.prep") == now
        # and so does a copy made of it since
        assert self._found(tmp_path, now, uf.file_id(
            uf.read(uf.path_for(tmp_path, now)), now)) == now
        if how in ("renamed", "moved"):
            uf.write_user_frame(tmp_path, None, "Prep", payload(param=9))
            assert self._found(tmp_path, "frame.prep") == now
            uf.delete_user_frame(tmp_path, now)
            assert self._found(tmp_path, "frame.prep") is None

    def test_two_files_with_one_id(self, tmp_path):
        """One copied by hand. The name says which, and without it none."""
        uf.write_user_frame(tmp_path, None, "Prep", payload())
        text = (tmp_path / "prep.floframe").read_text()
        known = json.loads(text)["id"]
        (tmp_path / "spare.floframe").write_text(text)
        assert self._found(tmp_path, "frame.spare", known) == "frame.spare"
        assert self._found(tmp_path, "frame.gone", known) is None


@pytest.fixture
def library(tmp_path, monkeypatch):
    """Point the library at a tmp dir so nothing touches the real profile."""
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path))
    return tmp_path / "frames"


class TestSaveAndInsert:
    """The round trip through the window: save a frame, drop it back in."""

    @pytest.fixture
    def window(self, qtbot, library):
        from flograph.core import NodeRegistry
        from flograph.ui.mainwindow import MainWindow
        reg = NodeRegistry()
        reg.load_builtins()
        win = MainWindow(reg)
        win.confirm_close = False
        qtbot.addWidget(win)
        return win

    def _build_frame(self, window):
        from flograph.core import Frame
        from flograph.ui.commands import AddFrameCommand, AddNodeCommand
        node = window.registry.instantiate("flograph.scripting.python_script",
                                           pos=(50.0, 50.0))
        window.undo_stack.push(AddNodeCommand(window.graph, node))
        frame = Frame(id="f1", rect=(0.0, 0.0, 300.0, 200.0), title="Prep")
        window.undo_stack.push(AddFrameCommand(window.graph, frame))
        return frame, node

    def test_save_then_insert_makes_an_independent_copy(self, window, library,
                                                        monkeypatch):
        from PySide6.QtCore import QPointF
        from PySide6.QtWidgets import QInputDialog
        from flograph.core import user_frames as uf
        frame, node = self._build_frame(window)
        monkeypatch.setattr(QInputDialog, "getText",
                            staticmethod(lambda *a, **k: ("Prep", True)))
        window._save_frame_as_component("f1")

        assert [e["id"] for e in uf.scan(library)] == ["frame.prep"]
        # the frame we saved from is stamped as an instance of what it became
        assert window.graph.frames["f1"].source == "frame.prep"
        assert window.graph.frames["f1"].source_fingerprint

        before_nodes = len(window.graph.nodes)
        window._insert_component_at("frame.prep", QPointF(900.0, 900.0))
        assert len(window.graph.frames) == 2
        assert len(window.graph.nodes) == before_nodes + 1
        new_frame = next(f for f in window.graph.frames.values()
                         if f.id != "f1")
        # a copy, but one that remembers where it came from
        assert new_frame.source == "frame.prep"
        assert new_frame.source_fingerprint == \
            window.graph.frames["f1"].source_fingerprint
        # and it landed where it was dropped, not at the paste offset
        assert new_frame.rect[0] == pytest.approx(900.0)
        assert new_frame.rect[1] == pytest.approx(900.0)

    def test_insert_is_one_undo_step(self, window, library, monkeypatch):
        from PySide6.QtCore import QPointF
        from PySide6.QtWidgets import QInputDialog
        self._build_frame(window)
        monkeypatch.setattr(QInputDialog, "getText",
                            staticmethod(lambda *a, **k: ("Prep", True)))
        window._save_frame_as_component("f1")
        depth = window.undo_stack.index()
        window._insert_component_at("frame.prep", QPointF(900.0, 900.0))
        assert window.undo_stack.index() == depth + 1
        window.undo_stack.undo()
        assert len(window.graph.frames) == 1

    def test_a_collapsed_frame_saves_and_inserts_collapsed(self, window,
                                                           library, monkeypatch):
        from PySide6.QtCore import QPointF
        from PySide6.QtWidgets import QInputDialog
        from flograph.ui.commands import SetFrameCollapsedCommand
        self._build_frame(window)
        window.undo_stack.push(
            SetFrameCollapsedCommand(window.graph, "f1", True))
        monkeypatch.setattr(QInputDialog, "getText",
                            staticmethod(lambda *a, **k: ("Prep", True)))
        window._save_frame_as_component("f1")
        window._insert_component_at("frame.prep", QPointF(900.0, 900.0))
        new_frame = next(f for f in window.graph.frames.values()
                         if f.id != "f1")
        assert new_frame.collapsed is True

    def test_a_fresh_insert_reads_pristine_and_an_edit_detaches(
            self, window, library, monkeypatch):
        """The whole pristine-vs-detached test, with no per-node bookkeeping:
        hash what the instance is now and compare with what it was stamped
        from."""
        from PySide6.QtCore import QPointF
        from PySide6.QtWidgets import QInputDialog
        from flograph.core import user_frames as uf
        from flograph.ui.commands import SetLabelCommand
        self._build_frame(window)
        monkeypatch.setattr(QInputDialog, "getText",
                            staticmethod(lambda *a, **k: ("Prep", True)))
        window._save_frame_as_component("f1")
        window._insert_component_at("frame.prep", QPointF(900.0, 900.0))
        new_frame = next(f for f in window.graph.frames.values()
                         if f.id != "f1")

        window.scene.clearSelection()
        window.scene.frame_items[new_frame.id].setSelected(True)
        pristine = uf.content_hash(window._selection_payload())
        assert pristine == new_frame.source_fingerprint

        inner = window._frame_node_ids_by_id(new_frame.id)[0]
        window.undo_stack.push(SetLabelCommand(window.graph, inner, "Renamed"))
        window.scene.clearSelection()
        window.scene.frame_items[new_frame.id].setSelected(True)
        assert uf.content_hash(window._selection_payload()) != \
            new_frame.source_fingerprint


class TestComponentUpdate:
    """A pristine instance can take a newer version of its component."""

    @pytest.fixture
    def window(self, qtbot, library):
        from flograph.core import NodeRegistry
        from flograph.ui.mainwindow import MainWindow
        reg = NodeRegistry()
        reg.load_builtins()
        win = MainWindow(reg)
        win.confirm_close = False
        qtbot.addWidget(win)
        return win

    def _instance(self, window, monkeypatch):
        """Save a one-node component, insert it, and wire something to it."""
        from PySide6.QtCore import QPointF
        from PySide6.QtWidgets import QInputDialog
        from flograph.core import Frame
        from flograph.ui.commands import (AddFrameCommand, AddNodeCommand,
                                          ConnectCommand, SetLabelCommand)
        node = window.registry.instantiate("flograph.scripting.python_script",
                                           pos=(50.0, 50.0))
        window.undo_stack.push(AddNodeCommand(window.graph, node))
        window.undo_stack.push(SetLabelCommand(window.graph, node.id, "Core"))
        window.undo_stack.push(AddFrameCommand(
            window.graph, Frame(id="f1", rect=(0.0, 0.0, 300.0, 200.0),
                                title="Prep")))
        monkeypatch.setattr(QInputDialog, "getText",
                            staticmethod(lambda *a, **k: ("Prep", True)))
        window._save_frame_as_component("f1")
        window._insert_component_at("frame.prep", QPointF(900.0, 900.0))
        inst = next(f for f in window.graph.frames.values() if f.id != "f1")
        # an outside consumer wired to the copy's inner node
        sink = window.registry.instantiate("flograph.scripting.python_script",
                                           pos=(1600.0, 900.0))
        window.undo_stack.push(AddNodeCommand(window.graph, sink))
        inner = window._frame_node_ids_by_id(inst.id)[0]
        window.undo_stack.push(
            ConnectCommand(window.graph, inner, "out1", sink.id, "in1"))
        return inst, sink

    def _republish(self, window, library, monkeypatch, code="# v2", **look):
        """Edit the library file behind the instance's back."""
        from flograph.core import user_frames as uf
        data = uf.read(library / "prep.floframe")
        data["payload"]["nodes"][0]["params"] = {"code": code}
        data["payload"]["frames"][0].update(look)
        (library / "prep.floframe").write_text(__import__("json").dumps(data))

    def test_no_state_without_provenance(self, window):
        from flograph.core import Frame
        from flograph.ui.commands import AddFrameCommand
        window.undo_stack.push(AddFrameCommand(window.graph, Frame(id="bare")))
        assert window._component_state("bare") is None

    def test_a_fresh_instance_is_pristine_and_current(self, window, library,
                                                      monkeypatch):
        inst, _sink = self._instance(window, monkeypatch)
        state = window._component_state(inst.id)
        assert state["pristine"] is True
        assert state["stale"] is False

    def test_republishing_makes_it_stale(self, window, library, monkeypatch):
        inst, _sink = self._instance(window, monkeypatch)
        self._republish(window, library, monkeypatch)
        state = window._component_state(inst.id)
        assert state["stale"] is True
        assert state["pristine"] is True     # nobody touched the copy

    def test_editing_the_copy_detaches_it(self, window, library, monkeypatch):
        from flograph.ui.commands import SetLabelCommand
        inst, _sink = self._instance(window, monkeypatch)
        self._republish(window, library, monkeypatch)
        inner = window._frame_node_ids_by_id(inst.id)[0]
        window.undo_stack.push(SetLabelCommand(window.graph, inner, "Mine"))
        state = window._component_state(inst.id)
        assert state["stale"] is True
        assert state["pristine"] is False    # so no update is offered

    @pytest.mark.parametrize("look", [
        {"title": "Supplier A"}, {"color": "#884400"},
        {"title": "Supplier B", "color": "#884400"}])
    def test_a_copy_with_a_name_or_colour_of_its_own_keeps_it(
            self, window, library, monkeypatch, look):
        """Naming the copies apart is what anyone with more than one does,
        and it left every one of them stuck at the version it was made from."""
        from flograph.ui.commands import SetLabelCommand, UpdateFrameCommand
        inst, sink = self._instance(window, monkeypatch)
        window.undo_stack.push(
            UpdateFrameCommand(window.graph, inst.id, **look))
        for version in ("# v2", "# v3"):        # and the time after that
            self._republish(window, library, monkeypatch, version)
            state = window._component_state(inst.id)
            assert state["stale"] and state["pristine"]
            depth = window.undo_stack.index()
            window._update_component_instance(inst.id)
            assert window.undo_stack.index() == depth + 1
            inst = next(f for f in window.graph.frames.values()
                        if f.id != "f1")
            assert (inst.title, inst.color) == (
                look.get("title", "Prep"), look.get("color", "#33415c"))
            inner, = window._frame_node_ids_by_id(inst.id)
            assert window.graph.nodes[inner].params["code"] == version
            assert window.graph.input_connection(sink.id, "in1") is not None
            assert "its own name and colour" in window.status_message()
            assert window._component_state(inst.id)["stale"] is False
        # anything else of its own still stops it
        window.undo_stack.push(SetLabelCommand(window.graph, inner, "Mine"))
        self._republish(window, library, monkeypatch, "# v4")
        assert window._component_state(inst.id)["pristine"] is False

    def test_an_untouched_copy_takes_the_library_s_name_and_colour(
            self, window, library, monkeypatch):
        from flograph.ui.commands import UpdateFrameCommand
        inst, _sink = self._instance(window, monkeypatch)
        self._republish(window, library, monkeypatch,
                        title="Prepare", color="#225588")
        assert window._component_state(inst.id)["pristine"]
        window._update_component_instance(inst.id)
        inst = next(f for f in window.graph.frames.values() if f.id != "f1")
        assert (inst.title, inst.color) == ("Prepare", "#225588")
        assert "its own" not in window.status_message()
        # with both renamed the copy's stays: it is no longer the one it came
        # with, and `source_mark` says that nothing else is changed
        window.undo_stack.push(
            UpdateFrameCommand(window.graph, inst.id, title="Mine"))
        self._republish(window, library, monkeypatch, title="Third")
        assert window._component_state(inst.id)["pristine"]
        assert window._component_state(inst.id)["look"]["title"] == "Mine"
        # which a copy from before it was kept cannot say
        inst.source_mark = ""
        assert window._component_state(inst.id)["pristine"] is False

    def test_update_replaces_the_contents(self, window, library, monkeypatch):
        inst, _sink = self._instance(window, monkeypatch)
        self._republish(window, library, monkeypatch)
        window._update_component_instance(inst.id)
        new_inst = next(f for f in window.graph.frames.values() if f.id != "f1")
        assert new_inst.source == "frame.prep"
        inner = window._frame_node_ids_by_id(new_inst.id)[0]
        assert window.graph.nodes[inner].params.get("code") == "# v2"
        assert window._component_state(new_inst.id)["stale"] is False

    def test_update_remakes_the_crossing_wire(self, window, library, monkeypatch):
        """The step is thrown away and built again, and its wires with it."""
        inst, sink = self._instance(window, monkeypatch)
        self._republish(window, library, monkeypatch)
        window._update_component_instance(inst.id)
        feeding = window.graph.input_connection(sink.id, "in1")
        assert feeding is not None
        assert window.graph.nodes[feeding.src_node].label == "Core"

    def test_update_is_one_undo_step(self, window, library, monkeypatch):
        inst, sink = self._instance(window, monkeypatch)
        self._republish(window, library, monkeypatch)
        depth = window.undo_stack.index()
        window._update_component_instance(inst.id)
        assert window.undo_stack.index() == depth + 1
        window.undo_stack.undo()
        # back to the old contents, wire and all
        assert window.graph.input_connection(sink.id, "in1") is not None
        restored = next(f for f in window.graph.frames.values() if f.id != "f1")
        inner = window._frame_node_ids_by_id(restored.id)[0]
        assert window.graph.nodes[inner].params.get("code") != "# v2"

    def test_a_collapsed_instance_updates_still_collapsed(self, window, library,
                                                          monkeypatch):
        from flograph.ui.commands import SetFrameCollapsedCommand
        inst, _sink = self._instance(window, monkeypatch)
        window.undo_stack.push(
            SetFrameCollapsedCommand(window.graph, inst.id, True))
        self._republish(window, library, monkeypatch)
        window._update_component_instance(inst.id)
        new_inst = next(f for f in window.graph.frames.values() if f.id != "f1")
        assert new_inst.collapsed is True

    def test_update_keeps_it_where_it_was(self, window, library, monkeypatch):
        inst, _sink = self._instance(window, monkeypatch)
        where = inst.rect[:2]
        self._republish(window, library, monkeypatch)
        window._update_component_instance(inst.id)
        new_inst = next(f for f in window.graph.frames.values() if f.id != "f1")
        assert new_inst.rect[0] == pytest.approx(where[0])
        assert new_inst.rect[1] == pytest.approx(where[1])

    @pytest.mark.parametrize("saved, copy", [(False, True), (True, False)])
    def test_folded_one_way_and_saved_the_other(self, window, library,
                                                monkeypatch, saved, copy):
        """Taking the fold alone from the copy gave a folded frame of full
        size with its steps standing on top of it, or an open one of 60 by
        60 round nothing."""
        from PySide6.QtWidgets import QMessageBox
        inst, _sink = self._instance(window, monkeypatch)
        monkeypatch.setattr(QMessageBox, "question",
                            staticmethod(lambda *a, **k: QMessageBox.Yes))
        scene = window.scene
        if saved:
            scene.frame_items["f1"].toggle_collapsed()
            window._save_frame_as_component("f1")
            scene.frame_items["f1"].toggle_collapsed()
        if copy:
            scene.frame_items[inst.id].toggle_collapsed()
        self._republish(window, library, monkeypatch)
        window._update_component_instance(inst.id)
        inst = next(f for f in window.graph.frames.values() if f.id != "f1")
        inner, = window._frame_node_ids_by_id(inst.id)
        assert inst.collapsed is copy
        assert (inst.members == (inner,)) is copy
        assert scene.node_items[inner].isVisible() is not copy
        assert (inst.rect[2:] == (300.0, 200.0)) is not copy
        if copy:
            assert inst.expanded_size == (300.0, 200.0)

    def test_a_step_hanging_out_does_not_move_it(self, window, library,
                                                 monkeypatch):
        """The frame stays where it is, not the outermost thing in it."""
        inst, _sink = self._instance(window, monkeypatch)
        where = inst.rect[:2]
        data = uf.read(library / "prep.floframe")
        data["payload"]["nodes"][0]["pos"] = [-20.0, 50.0]
        (library / "prep.floframe").write_text(json.dumps(data))
        self._republish(window, library, monkeypatch)
        window._update_component_instance(inst.id)
        inst = next(f for f in window.graph.frames.values() if f.id != "f1")
        assert inst.rect[:2] == where


# ------------------------------------------------- copies, as they are used

TABLE = "flograph.io.table"
FILTER = "flograph.transform.filter_rows"
JOIN = "flograph.transform.join"
GOTO, FROM = "flograph.util.goto", "flograph.util.goto_from"

#: waits for the file `gate` before it hands on `n`
SLOW = '''
import os, time
NODE = {"label": "Slow", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("n", "number")]}
PARAMS = [{"name": "n", "type": "int", "default": 0},
          {"name": "gate", "type": "string", "default": ""}]

def run(ctx):
    end = time.monotonic() + 60
    while not os.path.exists(ctx.params["gate"]) and time.monotonic() < end:
        time.sleep(0.01)
    return {"n": ctx.params["n"]}
'''


class Desk:
    """A window with a component library, and what a person does with it."""

    def __init__(self, window, library):
        self.window, self.library = window, library
        self.graph, self.scene = window.graph, window.scene

    def step(self, kind, x, y, label=None, canvas="", **params):
        node = self.window.registry.instantiate(kind, pos=(float(x), float(y)))
        node.label_override, node.canvas = label, canvas
        node.params.update(params)
        return self.graph.add_node(node)

    def frame(self, frame_id, title, *rect):
        return self.graph.add_frame(Frame(
            id=frame_id, title=title, rect=tuple(map(float, rect))))

    def wire(self, src, dst, dst_port="table", src_port=None):
        self.window.undo_stack.push(ConnectCommand(
            self.graph, src.id, src_port or src.spec.outputs[0].name,
            dst.id, dst_port))

    def select(self, *ids):
        self.scene.clearSelection()
        self.scene.select_items([
            table[i] for i in ids for table in (
                self.scene.node_items, self.scene.frame_items,
                self.scene.shape_items) if i in table])

    def save(self, frame_id="f1"):
        self.select(frame_id)
        self.window._save_frame_as_component(frame_id)

    def copy_at(self, x, y, component="frame.clean"):
        known = set(self.graph.frames)
        self.window._insert_component_at(component, QPointF(x, y))
        return next(f for f in self.graph.frames.values()
                    if f.id not in known and f.source)

    def inside(self, frame, label=None):
        """Its steps from top to bottom, or the one of that name."""
        payload = self.window._frame_payload(frame.id)
        nodes = sorted((self.graph.nodes[n["id"]] for n in payload["nodes"]),
                       key=lambda n: (n.pos[1], n.pos[0]))
        return nodes if label is None else next(
            n for n in nodes if n.label == label)

    def state(self, frame):
        return self.window._component_state(frame.id)

    def update(self, frame):
        """Update it, and return what was said and the frame now there."""
        stack = self.window.undo_stack
        before, depth = flow(self.graph), stack.index()
        self.window._update_component_instance(frame.id)
        said, after = self.window.status_message(), flow(self.graph)
        assert stack.index() == depth + 1
        for _ in range(2):
            stack.undo()
            assert flow(self.graph) == before
            stack.redo()
            assert flow(self.graph) == after
        return said, self.graph.frames[frame.id]

    def wires(self):
        """Each by the names and heights of its ends."""
        def end(node_id):
            node = self.graph.nodes[node_id]
            return node.label, node.pos[1]
        return sorted((*end(c.src_node), *end(c.dst_node), c.dst_port)
                      for c in self.graph.connections.values())


def flow(graph) -> dict:
    """All a file would hold of it, in an order undo does not promise."""
    data = graph_to_dict(graph)["graph"]
    for kind in ("nodes", "connections", "frames", "shapes"):
        data[kind] = sorted(data[kind], key=lambda entry: entry["id"])
    return data


@pytest.fixture
def desk(qtbot, registry, library, monkeypatch):
    monkeypatch.setattr(QInputDialog, "getText",
                        staticmethod(lambda *a, **k: ("Clean", True)))
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.Yes))
    monkeypatch.setattr(QMessageBox, "exec", lambda box: QMessageBox.Yes)
    window = MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    return Desk(window, library)


@pytest.fixture(params=["frame", "box"])
def clean(request, desk):
    """`f1` holds First, which feeds Second. Saved as a component, as an
    ordinary frame and as a box."""
    first = desk.step(FILTER, 100, 120, "First")
    second = desk.step(FILTER, 400, 250, "Second")
    desk.frame("f1", "Cleaning", 0, 0, 800, 500)
    desk.wire(first, second, src_port="filtered")
    if request.param == "box":
        desk.window._frame_to_canvas("f1")
    desk.save()
    return first, second


HELD = {"active": False, "manual": True, "bypassed": True,
        "drop_output": True}


class TestWhatACopyKeeps:
    """Steps held back on purpose came out of a paste running."""

    @pytest.mark.parametrize("kind", ["frame", "folded", "box"])
    @pytest.mark.parametrize("way", ["copy", "cut", "duplicate", "component"])
    def test_what_is_held_back_stays_held_back(self, desk, way, kind):
        graph, window = desk.graph, desk.window
        for place, (name, value) in enumerate(HELD.items()):
            setattr(desk.step(FILTER, 100, 100 + 150 * place, name),
                    name, value)
        desk.step(FILTER, 400, 100, "ordinary")
        frame = desk.frame("f1", "Cleaning", 0, 0, 800, 800)
        frame.active, frame.manual = False, True
        if kind == "folded":
            desk.scene.frame_items["f1"].toggle_collapsed()
        elif kind == "box":
            window._frame_to_canvas("f1")
        known = set(graph.nodes)
        desk.select("f1")
        if way == "duplicate":
            window._duplicate()
        elif way == "component":
            desk.save()
            desk.copy_at(0, 2000)
        else:
            getattr(window, f"_{way}_selection")()
            window._paste()
        added = {n.label: n for n in graph.nodes.values() if n.id not in known}
        assert set(added) == {*HELD, "ordinary"}
        for name, value in HELD.items():
            assert getattr(added[name], name) is value
            assert [other for other in HELD
                    if getattr(added[name], other) == HELD[other]] == [name]
            assert not any(getattr(added["ordinary"], name) == value
                           for name, value in HELD.items())
        copy = [f for f in graph.frames.values()][-1]
        assert (copy.active, copy.manual) == (False, True)

    def test_an_ordinary_step_says_nothing_of_it(self, desk):
        """As in a component file from before: they are the usual."""
        node = desk.step(FILTER, 0, 0)
        assert not {*HELD, "frozen", "locked"} & set(
            desk.window._node_clip_entry(node))
        node.frozen = node.locked = True
        assert not {*HELD, "frozen", "locked"} & set(
            desk.window._node_clip_entry(node))


class TestCut:
    """It takes away what it put on the clipboard, and nothing else."""

    @pytest.mark.parametrize("inner", ["none", "open", "folded", "box"])
    def test_an_open_frame_goes_with_its_steps(self, desk, inner):
        """They stayed behind, and ran beside the copies."""
        graph, window = desk.graph, desk.window
        first = desk.step(FILTER, 100, 120, "First")
        second = desk.step(FILTER, 400, 250, "Second")
        outside = desk.step(FILTER, 1500, 0, "Outside")
        desk.wire(first, second, src_port="filtered")
        desk.frame("f1", "Cleaning", 0, 0, 800, 500)
        if inner != "none":
            desk.frame("in", "Inner", 350, 200, 400, 200)
        if inner == "folded":
            desk.scene.frame_items["in"].toggle_collapsed()
        elif inner == "box":
            window._frame_to_canvas("in")
        before, depth = flow(graph), window.undo_stack.index()
        desk.select("f1")
        window._cut_selection()
        assert set(graph.nodes) == {outside.id} and not graph.frames
        assert window.undo_stack.index() == depth + 1
        window._paste()
        assert sorted(n.label for n in graph.nodes.values()) == [
            "First", "Outside", "Second"]
        assert len(graph.connections) == 1
        window.undo_stack.undo()
        window.undo_stack.undo()
        assert flow(graph) == before

    def test_a_wire_that_was_not_copied_stays(self, desk):
        a, b, c = (desk.step(FILTER, 300 * i, 0) for i in range(3))
        desk.wire(a, b, src_port="filtered")
        wire, = desk.scene.connection_items.values()
        desk.select(c.id)
        wire.setSelected(True)
        desk.window._cut_selection()
        assert set(desk.graph.nodes) == {a.id, b.id}
        assert len(desk.graph.connections) == 1

    def test_drawings_and_cancel(self, desk, monkeypatch):
        desk.step(FILTER, 100, 120)
        desk.frame("f1", "Cleaning", 0, 0, 800, 500)
        desk.scene.frame_items["f1"].toggle_collapsed()
        for name in ("mine", "other"):
            desk.graph.add_shape(Shape(id=name))
        before = flow(desk.graph)
        desk.select("f1", "mine")
        monkeypatch.setattr(QMessageBox, "exec",
                            lambda box: QMessageBox.Cancel)
        desk.window._cut_selection()
        assert flow(desk.graph) == before
        monkeypatch.setattr(QMessageBox, "exec", lambda box: QMessageBox.Yes)
        desk.window._cut_selection()
        assert not desk.graph.nodes and set(desk.graph.shapes) == {"other"}


class TestACopyThatWasChanged:
    """An update would undo it, so none is offered, and the menu says why."""

    def _entry(self, desk, frame, monkeypatch):
        """The menu's Update entry: (enabled, why not), or None."""
        shown = []

        class Menu(QMenu):      # a patched exec would open the menu all the same
            def exec(self, *_):
                assert self.toolTipsVisible()
                shown.extend((a.text(), a.isEnabled(), a.toolTip())
                             for a in self.actions())
        monkeypatch.setattr(mainwindow, "QMenu", Menu)
        desk.window._show_frame_menu(frame.id, QPoint(0, 0))
        return next(((on, why) for text, on, why in shown
                     if text == "Update from component"), None)

    @pytest.mark.parametrize("change", [
        lambda d, n: d.graph.set_active(n.id, False),
        lambda d, n: d.graph.set_manual(n.id, True),
        lambda d, n: d.graph.set_bypassed(n.id, True),
        lambda d, n: d.graph.set_drop_output(n.id, True),
        lambda d, n: d.graph.set_frozen(n.id, True),
        lambda d, n: d.graph.set_locked(n.id, True),
        lambda d, n: d.graph.set_description(n.id, "until March"),
        lambda d, n: d.graph.set_color(n.id, "#ff0000"),
        lambda d, n: d.graph.set_param(n.id, "query", "a > 1"),
    ], ids=["off", "when asked", "bypassed", "drop output", "frozen",
            "locked", "description", "colour", "setting"])
    def test_a_step(self, desk, clean, change, monkeypatch):
        first, _second = clean
        copy = desk.copy_at(0, 2000)
        assert self._entry(desk, copy, monkeypatch) is None   # it is current
        desk.graph.set_param(first.id, "query", "b > 2")
        desk.save()
        assert self._entry(desk, copy, monkeypatch) == (True, "Update from component")
        change(desk, desk.inside(copy, "First"))
        enabled, why = self._entry(desk, copy, monkeypatch)
        assert not enabled and "An update would undo that." in why
        before = flow(desk.graph)
        desk.window._update_component_instance(copy.id)
        assert flow(desk.graph) == before
        assert desk.window.status_message() == why

    def test_a_note_on_the_canvas_of_a_box(self, desk):
        first = desk.step(FILTER, 100, 120, "First")
        desk.frame("f1", "Cleaning", 0, 0, 800, 500)
        desk.window._frame_to_canvas("f1")
        desk.save()
        copy = desk.copy_at(0, 2000)
        desk.graph.set_param(first.id, "query", "b > 2")
        desk.save()
        assert desk.state(copy)["pristine"]
        desk.graph.add_shape(Shape(id="note", kind="text", text="ask Anna",
                                   canvas=copy.own_canvas))
        assert not desk.state(copy)["pristine"]

    def test_what_is_no_change(self, desk, clean):
        """Where a step stands, how it is drawn, and all that is the outer
        frame's own, which an update keeps."""
        first, _second = clean
        copy, step = desk.copy_at(0, 2000), None
        step = desk.inside(copy, "First")
        x, y = step.pos
        desk.graph.move_node(step.id, (x + 40, y + 20))
        desk.graph.set_preview_enabled(step.id, False)
        desk.graph.update_frame(copy.id, title="Supplier A", color="#884400")
        desk.graph.set_frame_run_flag(copy.id, "active", False)
        desk.graph.set_frame_run_flag(copy.id, "manual", True)
        desk.graph.set_param(first.id, "query", "b > 2")
        desk.graph.set_frame_run_flag("f1", "manual", True)
        desk.save()
        assert desk.state(copy)["stale"] and desk.state(copy)["pristine"]
        said, now = desk.update(copy)
        assert said == "Updated from “Clean”, keeping its own name and colour."
        assert (now.title, now.color, now.active, now.manual) == (
            "Supplier A", "#884400", False, True)
        step = desk.inside(now, "First")
        assert step.pos == (x, y) and step.params["query"] == "b > 2"

    def test_a_step_that_does_not_load_here(self, desk, clean):
        """An update left it out, and said nothing."""
        copy = desk.copy_at(0, 2000)
        path = desk.library / "clean.floframe"
        data = uf.read(path)
        data["payload"]["nodes"].append(
            {"id": "x", "type": "pack.maps.route", "label": "Route",
             "params": {}, "code": None, "pos": [0, 0]})
        path.write_text(json.dumps(data))
        state = desk.state(copy)
        assert state["pristine"] and "“Route”" in state["why_not"]


class TestWhatTheAuthorChanged:
    """A newer version is there whenever a copy would get something else."""

    @pytest.mark.parametrize("name, value", [
        *HELD.items(), ("exclusive_override", True),
        ("description", "until March"), ("color", "#ff0000")])
    def test_is_offered(self, desk, clean, name, value):
        first, _second = clean
        copy = desk.copy_at(0, 2000)
        assert not desk.state(copy)["stale"]
        x, y = first.pos
        desk.graph.move_node(first.id, (x + 40, y))     # changes nothing
        desk.save()
        assert not desk.state(copy)["stale"]
        setattr(first, name, value)
        desk.save()
        assert desk.state(copy)["stale"] and not desk.state(copy)["why_not"]
        _said, now = desk.update(copy)
        assert getattr(desk.inside(now, "First"), name) == value
        assert not desk.state(now)["stale"]

    def test_a_drawing_behind_a_box_and_a_step_with_its_own_code(self, desk):
        step = desk.step("flograph.scripting.python_script", 100, 120, "Own")
        desk.graph.set_code(step.id, SLOW)
        desk.frame("f1", "Cleaning", 0, 0, 800, 500)
        desk.window._frame_to_canvas("f1")
        desk.save()
        copy = desk.copy_at(0, 2000)
        assert desk.state(copy)["pristine"] and not desk.state(copy)["stale"]
        desk.graph.add_shape(Shape(
            id="note", kind="text", text="ask Anna",
            canvas=desk.graph.frames["f1"].own_canvas))
        desk.save()
        assert desk.state(copy)["stale"]


class TestWhatIsSelectedBesideTheFrame:
    def test_a_step_is_not_in_the_component(self, desk, clean):
        """The copies do not hold it, so they counted as changed at once."""
        first, _second = clean
        beside = desk.step(FILTER, 2000, 0, "Beside", canvas="")
        desk.graph.add_shape(Shape(id="note", kind="text", text="ask Anna"))
        desk.select("f1", beside.id, "note")
        desk.window._save_frame_as_component("f1")
        assert desk.window.status_message() == (
            "Saved component “Clean”. What was selected beside its frame is "
            "not in it.")
        made = uf.read(desk.library / "clean.floframe")["payload"]
        assert [n["label"] for n in made["nodes"]] == ["First", "Second"]
        assert [s["text"] for s in made["shapes"]] == ["ask Anna"]
        copy = desk.copy_at(0, 2000)
        assert desk.state(copy)["pristine"] and not desk.state(copy)["stale"]
        desk.save()
        assert desk.window.status_message() == "Saved component “Clean”."


class TestACopyFromAnEarlierFlograph:
    """It has the one stamp, and none of the switches in it."""

    @pytest.fixture
    def old(self, desk, clean):
        """A copy, and a component that has moved on since."""
        copy = desk.copy_at(0, 2000)
        copy.source_id = copy.source_mark = ""
        path = desk.library / "clean.floframe"
        data = uf.read(path)
        del data["id"]
        for node in data["payload"]["nodes"]:
            node["description"] = "of the component"
            if node["label"] == "Second":
                node["active"] = False
        data["payload"]["nodes"].append(
            {**data["payload"]["nodes"][0], "id": "new", "label": "Third"})
        path.write_text(json.dumps(data))
        return copy

    def test_is_updated_as_ever(self, desk, old):
        assert desk.state(old)["stale"] and desk.state(old)["pristine"]
        _said, now = desk.update(old)
        assert len(desk.inside(now)) == 3
        assert not desk.inside(now, "Second").active
        assert now.source_mark and now.source_id == "frame.clean"

    def test_what_neither_the_step_nor_the_component_has_is_the_user_s(
            self, desk, old):
        graph = desk.graph
        # the component has these by now
        graph.set_active(desk.inside(old, "Second").id, False)
        graph.set_description(desk.inside(old, "First").id,
                              "of the component")
        assert desk.state(old)["pristine"]
        graph.set_active(desk.inside(old, "First").id, False)
        why = desk.state(old)["why_not"]
        assert why.startswith("“First” in this copy is not as the component")
        graph.set_active(desk.inside(old, "First").id, True)
        assert desk.state(old)["pristine"]
        graph.set_frame_run_flag(old.id, "active", False)   # the user's, and kept
        assert desk.state(old)["pristine"]
        if old.own_canvas:
            graph.add_shape(Shape(id="note", canvas=old.own_canvas))
            assert desk.state(old)["why_not"].startswith("A drawing in this")

    def test_frames_inside_were_stamped_as_well(self, desk):
        """They are parts of a copy, and none themselves: one had an entry of
        its own that could only ever be grey."""
        first = desk.step(FILTER, 100, 120, "First")
        desk.frame("f1", "Cleaning", 0, 0, 800, 500)
        desk.frame("in", "Inner", 50, 50, 300, 250)
        desk.save()
        copy = desk.copy_at(0, 2000)
        inner = next(f for f in desk.graph.frames.values()
                     if f.title == "Inner" and f.id != "in")
        assert not inner.source
        inner.source, inner.source_fingerprint = (copy.source,
                                                  copy.source_fingerprint)
        desk.graph.set_param(first.id, "query", "b > 2")
        desk.save()
        assert desk.state(inner) is None and desk.state(copy)["stale"]

    def test_one_with_a_goto_and_a_from(self, desk):
        """Its stamp holds an id that is in no copy, so there is no telling."""
        goto = desk.step(GOTO, 100, 120, "Total")
        desk.step(FROM, 100, 320, "Back", source=goto.id)
        desk.frame("f1", "Cleaning", 0, 0, 800, 500)
        desk.save()
        copy = desk.copy_at(0, 2000)
        assert (desk.inside(copy, "Back").params["source"]
                == desk.inside(copy, "Total").id)
        # and it was once stamped like this
        copy.source_fingerprint = uf.content_hash(
            uf.read(desk.library / "clean.floframe")["payload"],
            ids_as_written=True)
        copy.source_mark = ""
        assert not desk.state(copy)["stale"]
        goto.label_override = "Sum"
        desk.save()
        assert "An earlier flograph" in desk.state(copy)["why_not"]


class TestWhatAnUpdateLeavesAlone:
    """What leads to a step of the copy goes on leading to it."""

    @pytest.mark.parametrize("box", [False, True])
    def test_two_steps_of_one_name(self, desk, box):
        """Both had the name they come with. The first got all the wires, and
        the figures were wrong without a word."""
        upper, lower = (desk.step(FILTER, 150, y) for y in (150, 350))
        desk.frame("f1", "Cleaning", 0, 0, 600, 600)
        if box:
            desk.window._frame_to_canvas("f1")
        desk.save()
        copy = desk.copy_at(0, 0 if box else 2000)
        sales, refunds = (desk.step(TABLE, -400, y, name) for y, name in
                          ((0, "Sales"), (200, "Refunds")))
        both = desk.step(JOIN, 1200, 100, "Both")
        for source, step, port in zip((sales, refunds), desk.inside(copy),
                                      ("left", "right")):
            desk.wire(source, step)
            desk.wire(step, both, port, "filtered")
        wires = desk.wires()
        desk.graph.set_param(lower.id, "query", "amount > 5")
        desk.save()
        said, now = desk.update(copy)
        # one of the two that were alike has changed: the places decide
        assert said == (
            "Updated from “Clean”. Check the wires and tiles of “Filter "
            "Rows”: several steps are alike, and only their places told them "
            "apart.")
        assert desk.wires() == wires
        assert [n.params["query"] for n in desk.inside(now)] == [
            "", "amount > 5"]
        # a third one that is like the first: nothing tells which is which
        desk.step(FILTER, 150, 250, canvas=upper.canvas)
        desk.graph.move_node(upper.id, (300.0, 150.0))
        desk.save()
        said, now = desk.update(now)
        assert "2 connections could not be remade." in said
        assert len(desk.wires()) == 2

    def test_tiles_froms_tabs_and_the_names_on_an_outer_box(self, desk):
        """They hold the ids of steps and frames."""
        window, graph = desk.window, desk.graph
        goto = desk.step(GOTO, 100, 120, "Total")
        desk.frame("f1", "Cleaning", 0, 0, 800, 500)
        desk.frame("in", "Inner", 50, 400, 300, 80)
        desk.window._frame_to_canvas("in")
        desk.save()
        copy = desk.copy_at(0, 2000)
        inside = desk.inside(copy, "Total")
        back = desk.step(FROM, 1500, 0, "Back", source=inside.id)
        source = desk.step(TABLE, -900, 2100)
        desk.wire(source, inside, "value")
        graph.add_page(Page(id="board", title="Board"))
        graph.add_tile("board", Tile(id="t", node_id=inside.id,
                                     rect=(0, 0, 100, 100)))
        desk.frame("outer", "Outer", -100, 1900, 1100, 800)
        window._open_frame_tab(copy.id)
        inner = next(f for f in graph.frames.values()
                     if f.title == "Inner" and f.id != "in")
        window._open_frame_canvas(inner.id)
        window.page_bar.select_page(None)
        window._frame_to_canvas("outer")
        outer = graph.frames["outer"]
        port, = outer.ports
        window.undo_stack.push(SetFrameCanvasCommand(
            graph, "outer", outer.own_canvas,
            ports=(replace(port, name="Monthly sales"),),
            box_size=outer.rect[2:]))
        ports, tabs = graph.frames["outer"].ports, list(graph.pages)
        links = [(c.src_node, c.dst_node) for c in graph.links.values()]
        assert links == [(inside.id, back.id)]
        graph.set_param(goto.id, "show_lines", True)
        desk.save()

        said, now = desk.update(copy)
        assert said == "Updated from “Clean”."
        assert graph.nodes[inside.id] is not inside
        assert graph.nodes[inside.id].params["show_lines"] is True
        assert [(c.src_node, c.dst_node)
                for c in graph.links.values()] == links
        assert graph.frames["outer"].ports == ports
        assert list(graph.pages) == tabs
        assert graph.frames[inner.id].own_canvas in graph.pages
        assert graph.input_connection(inside.id, "value").src_node == source.id
        assert now.canvas == outer.own_canvas

    @pytest.mark.parametrize("maximized", [False, True])
    @pytest.mark.parametrize("kind, port", [
        ("flograph.transform.sort", "table"),
        ("flograph.viz.show_plot", "figure"), (FILTER, None)])
    def test_a_tile_whose_step_is_of_another_kind_now(self, desk, kind, port,
                                                      maximized):
        """It is built for one kind, and went on showing the old figures."""
        import pandas as pd
        from matplotlib.figure import Figure
        graph, engine = desk.graph, desk.window.engine
        view = desk.step("flograph.viz.show_table", 100, 120, "View")
        desk.frame("f1", "Cleaning", 0, 0, 800, 700)
        desk.save()
        copy = desk.copy_at(0, 2000)
        shown = desk.inside(copy, "View")
        graph.add_page(Page(id="board", title="Board"))
        graph.add_tile("board", Tile(id="t", node_id=shown.id, port="table",
                                     rect=(0, 0, 300, 200)))
        page = desk.window._dashboard_pages["board"]

        def ran(node, outputs):
            engine.cache.set(node.id, outputs, 0.0)
            graph.mark_clean(node.id)
            engine.node_succeeded.emit(node.id)

        def table():
            tile = page.scene.tile_items["t"]
            return (tile._table_view or tile._generic_child).model()._df
        old, new = (pd.DataFrame({"n": n}) for n in ([1, 2], [3, 4]))
        ran(shown, {"table": old})
        assert table() is old
        if maximized:
            page.scene.toggle_fullscreen("t")

        graph.remove_node(view.id)
        desk.step(kind, 100, 120, "View")
        desk.save()
        said, now = desk.update(copy)
        node, item = desk.inside(now, "View"), page.scene.tile_items["t"]
        assert node.id == shown.id and node.type_id == kind
        if port is None:
            assert said.endswith("Now leading nowhere: 1 dashboard tile.")
            assert item._placeholder.text() == NOTHING_TO_SHOW
        else:
            assert said == "Updated from “Clean”."
            assert item._placeholder.text() == RUN_PROMPT
            assert graph.pages["board"].tiles["t"].port == port
        if port == "table":
            ran(node, {"table": new})
            assert table() is new
        elif port == "figure":
            fig = Figure()
            ran(node, {"figure": fig})
            assert item._figure_view._canvas.figure is fig
        desk.window.undo_stack.undo()
        assert graph.nodes[shown.id] is shown
        ran(shown, {"table": old})
        assert table() is old

    def test_what_it_cannot_put_back_is_said(self, desk, clean):
        """The step was given another name, which is what a component has
        for telling steps apart."""
        first, second = clean
        graph = desk.graph
        copy = desk.copy_at(0, 2000)
        step = desk.inside(copy, "First")
        desk.wire(desk.step(TABLE, -900, 0), step)
        graph.set_label(first.id, "Sales only")
        desk.save()
        said, now = desk.update(copy)
        assert said == (
            "Updated from “Clean”. 1 connection could not be remade.")
        assert step.id not in graph.nodes
        graph.add_page(Page(id="board", title="Board"))
        for n, node in enumerate(desk.inside(now)):
            graph.add_tile("board", Tile(id=str(n), node_id=node.id,
                                         rect=(0, 0, 100, 100)))
        desk.step(FROM, 1500, 0, source=desk.inside(now, "Second").id)
        graph.remove_node(second.id)
        desk.save()
        said, now = desk.update(now)
        assert said == ("Updated from “Clean”. Now leading nowhere: 1 "
                        "dashboard tile, 1 From step.")

    def test_a_wire_the_new_version_has_inside_is_not_pushed_out(
            self, desk, clean):
        first, second = clean
        load = desk.step(FILTER, 60, 260, "Load", canvas=first.canvas)
        desk.save()
        copy = desk.copy_at(0, 2000)
        assert len(desk.inside(copy)) == 3
        desk.wire(desk.step(TABLE, -900, 0, "Sales"),
                  desk.inside(copy, "First"))
        desk.wire(load, first, src_port="filtered")
        desk.save()
        said, now = desk.update(copy)
        assert "1 connection could not be remade." in said
        feeding = desk.graph.input_connection(
            desk.inside(now, "First").id, "table")
        assert desk.graph.nodes[feeding.src_node].label == "Load"
        assert desk.state(now)["pristine"]

    def test_a_table_keeps_what_it_shows_only_when_its_wire_goes(
            self, desk, clean):
        """It wrote the linked rows into its own sheet although the wire was
        there again."""
        import pandas as pd
        first, second = clean
        copy = desk.copy_at(0, 2000)
        step, table = desk.inside(copy, "Second"), desk.step(TABLE, 1500, 0)
        desk.wire(step, table, src_port="filtered")
        rows = {"filtered": pd.DataFrame({"kept": ["x"]})}
        desk.window.engine.cache.set(step.id, rows, 0.0)
        own = table.params["data"]
        desk.graph.set_param(first.id, "query", "b > 2")
        desk.save()
        _said, now = desk.update(copy)
        assert table.params["data"] == own
        desk.window.engine.cache.set(step.id, rows, 0.0)
        desk.graph.set_label(second.id, "Other")
        desk.save()
        said, _now = desk.update(now)
        assert said.endswith(f"“{table.label}” kept what it showed.")
        assert "kept" in table.params["data"]

    def test_a_folded_copy_takes_in_only_what_came_with_it(self, desk):
        """It was put in open and then folded, over whatever of the user's
        stood in the room the folded copy had freed."""
        first = desk.step(FILTER, 100, 120, "First")
        desk.frame("f1", "Cleaning", 0, 0, 800, 500)
        desk.frame("in", "Inner", 50, 80, 300, 200)
        desk.save()
        copy = desk.copy_at(0, 2000)
        desk.scene.frame_items[copy.id].toggle_collapsed()
        mine = desk.step(FILTER, 500, 2200, "Mine")
        around = desk.frame("mine", "Mine too", 420, 2100, 350, 300)
        desk.graph.set_param(first.id, "query", "b > 2")
        desk.save()
        _said, now = desk.update(copy)
        assert now.collapsed and now.rect == copy.rect
        assert now.expanded_size == (800.0, 500.0)
        step = desk.inside(now, "First")
        assert now.members == (step.id,) and len(now.member_frames) == 1
        assert desk.scene.node_items[mine.id].isVisible()
        assert desk.scene.frame_items[around.id].isVisible()
        assert not desk.scene.node_items[step.id].isVisible()
        assert step.pos == (100.0, 2120.0)
        assert desk.state(now)["pristine"]

    def test_a_box_that_is_a_frame_again(self, desk):
        """Opened out, it would lie over the steps round the box."""
        first = desk.step(FILTER, 100, 120, "First")
        desk.frame("f1", "Cleaning", 0, 0, 800, 500)
        desk.window._frame_to_canvas("f1")
        desk.save()
        copy = desk.copy_at(0, 2000)
        desk.window._open_frame_canvas(copy.id)
        desk.window.page_bar.select_page(None)
        canvas = copy.own_canvas
        mine = desk.step(FILTER, 500, 2200, "Mine")
        desk.window._canvas_to_frame("f1")
        desk.save()
        _said, now = desk.update(copy)
        assert now.collapsed and not now.own_canvas
        assert [n.label for n in desk.inside(now)] == ["First"]
        assert canvas not in desk.graph.pages
        assert desk.scene.node_items[mine.id].isVisible()

    def test_steps_the_new_frame_lies_over_are_a_change(self, desk, clean):
        """They count as inside an open frame, so the next update would take
        them away as part of the copy."""
        first, _second = clean
        desk.step(FILTER, 300, 2300, "Mine")
        copy = desk.copy_at(0, 2000)
        desk.graph.set_param(first.id, "query", "b > 2")
        desk.save()
        assert desk.state(copy)["pristine"] is bool(copy.own_canvas)

    def test_a_result_still_on_its_way_is_not_the_new_step_s(
            self, desk, clean):
        """The new step has the id of the old one."""
        first, _second = clean
        copy = desk.copy_at(0, 2000)
        step, engine = desk.inside(copy, "First"), desk.window.engine
        running = _InFlight(step.id, node=step)
        assert engine._still_there(running)
        desk.graph.set_param(first.id, "query", "b > 2")
        desk.save()
        desk.update(copy)
        assert not engine._still_there(running)

    @pytest.mark.parametrize("again", [False, True])
    def test_an_update_while_the_old_step_is_running(
            self, desk, qtbot, tmp_path, again):
        """The old step ends under the id of the new one, and both may have
        been changed as often. What it gives is not kept, and a Run pressed
        meanwhile goes on to the new one's."""
        gate = tmp_path / "go"
        step = desk.step("flograph.scripting.python_script", 100, 120, "Slow")
        desk.graph.set_code(step.id, SLOW)
        step.params.update(n=1, gate=str(gate))
        desk.frame("f1", "Cleaning", 0, 0, 800, 500)
        desk.save()
        copy = desk.copy_at(0, 2000)
        old, engine = desk.inside(copy, "Slow"), desk.window.engine
        engine.run_to(old.id)
        qtbot.waitUntil(lambda: old.id in engine._running, timeout=30000)
        desk.graph.set_param(step.id, "n", 2)
        desk.save()
        desk.window._update_component_instance(copy.id)
        new = desk.graph.nodes[old.id]
        assert new is not old and new.params["n"] == 2
        new.changes = engine._running[old.id].changes
        if again:
            engine.run_to(new.id)
        gate.write_text("go")
        qtbot.waitUntil(
            lambda: not engine.active and new.dirty != again, timeout=30000)
        entry = engine.cache.get(new.id)
        assert (entry and entry.outputs["n"]) == (2 if again else None)

    def test_a_renamed_component_still_has_its_copies(self, desk, clean,
                                                      monkeypatch):
        first, _second = clean
        copy = desk.copy_at(0, 2000)
        monkeypatch.setattr(QInputDialog, "getText",
                            staticmethod(lambda *a, **k: ("Tidy", True)))
        desk.window._rename_user_frame("frame.clean")
        desk.graph.set_param(first.id, "query", "b > 2")
        desk.save()
        # and one put under the old name is none of theirs
        uf.write_user_frame(desk.library, None, "Clean", payload())
        assert desk.state(copy)["component_id"] == "frame.tidy"
        said, now = desk.update(copy)
        assert said == "Updated from “Tidy”."
        assert now.source == "frame.tidy"
        assert desk.inside(now, "First").params["query"] == "b > 2"
        # the stamps are in the file
        again = graph_from_dict(graph_to_dict(desk.graph),
                                desk.window.registry).frames[copy.id]
        assert (again.source_id, again.source_mark) == (
            now.source_id, now.source_mark) != ("", "")

    def test_deleting_a_component_names_it_not_its_id(self, desk, monkeypatch):
        component_id = uf.write_user_frame(
            desk.library, None, "My First Component", payload())
        asked = []
        deleted = []
        real_delete = uf.delete_user_frame

        def fake_question(_parent, title, text, *a, **k):
            asked.append((title, text))
            return QMessageBox.Yes

        def spy_delete(frames_dir, frame_id):
            deleted.append(frame_id)
            return real_delete(frames_dir, frame_id)

        monkeypatch.setattr(QMessageBox, "question", staticmethod(fake_question))
        monkeypatch.setattr(uf, "delete_user_frame", spy_delete)
        desk.window._delete_user_frame(component_id)
        assert len(asked) == 1
        assert "My First Component" in asked[0][1]
        assert component_id not in asked[0][1]
        assert deleted == [component_id]
        assert not uf.path_for(desk.library, component_id).exists()

        # Fallback to component_id when metadata cannot be read
        broken_id = "frame.broken_component"
        uf.path_for(desk.library, broken_id).write_text("not json",
                                                         encoding="utf-8")
        asked.clear()
        deleted.clear()
        desk.window._delete_user_frame(broken_id)
        assert len(asked) == 1
        assert broken_id in asked[0][1]
        assert deleted == [broken_id]
        assert not uf.path_for(desk.library, broken_id).exists()
