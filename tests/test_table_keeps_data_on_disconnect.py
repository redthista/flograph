"""Idea #8: a linked Table keeps its contents when you cut the input.

A linked Table's grid is a *merge* — upstream columns refreshed on every
run, the user's own columns stored in the node. Only the user's half is
persisted, so cutting the wire used to collapse the grid back to those few
columns and throw the data away. Disconnecting now freezes what the card is
showing into the node's own sheet first, in the same undo step.
"""
import json
from types import SimpleNamespace

import pandas as pd
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QUndoStack

from flograph.core import Graph, NodeRegistry, compile_run
from flograph.engine import ExecutionEngine
from flograph.engine.cache import OutputCache
from flograph.engine.introspect import (
    merged_linked_sheet, orphaned_table_sheets,
)
from flograph.core.sheet import evaluate_sheet, parse_sheet
from flograph.ui.canvas import NodeGraphScene
from flograph.ui.spreadsheet import SheetModel, SpreadsheetView
from flograph.ui.spreadsheet.binding import NodeSheetHost, commit_edit

from tests.conftest import FakeContext

UPSTREAM = pd.DataFrame({"qty": [1, 2, 3]})

# a stored sheet with one column of the user's own alongside the input's
STORED = json.dumps({
    "version": 2,
    "columns": [{"name": "qty", "type": "integer"},
                {"name": "double", "type": "auto"}],
    "rows": [["ignored", "=A1*2"]],
})


@pytest.fixture(scope="module")
def registry():
    reg = NodeRegistry()
    reg.load_builtins()
    return reg


@pytest.fixture
def env(qtbot, registry):
    """A source node feeding a Table, with the source's output cached — the
    state you are in after a run, which is when there is anything to lose."""
    graph = Graph()
    stack = QUndoStack()
    scene = NodeGraphScene(graph, stack, registry=registry)
    scene.output_cache = OutputCache()
    source = graph.add_node(registry.instantiate("flograph.io.table"))
    table = graph.add_node(registry.instantiate("flograph.io.table"))
    graph.set_param(table.id, "data", STORED)
    conn, _ = graph.connect(source.id, "table", table.id, "table")
    scene.output_cache.set(source.id, {"table": UPSTREAM}, 0.01)
    return SimpleNamespace(graph=graph, stack=stack, scene=scene,
                           cache=scene.output_cache, source=source,
                           table=table, conn=conn)


def sheet_of(graph, node_id) -> dict:
    return json.loads(graph.node(node_id).params["data"])


def assert_kept(graph, node_id) -> None:
    """The card's merged view is now the node's own sheet: upstream rows
    materialised, the user's formula column filled down beside them."""
    sheet = sheet_of(graph, node_id)
    assert [c["name"] for c in sheet["columns"]] == ["qty", "double"]
    assert [r[0] for r in sheet["rows"]] == ["1", "2", "3"]
    assert [r[1] for r in sheet["rows"]] == ["=A1*2", "=A2*2", "=A3*2"]


class TestMovedColumns:
    """Every run puts the input's columns back in front, so a move that
    changed letters for another order would give other totals after it."""

    @pytest.fixture
    def grid(self, qtbot, env):
        env.graph.set_param(env.table.id, "data", json.dumps({
            "version": 2,
            "columns": [{"name": n} for n in ("qty", "Rate", "Extra",
                                              "Total")],
            "rows": [["1", "2", "7", "=A1*B1"], ["2", "3", "7", "=A2*B2"],
                     ["3", "4", "7", "=A3*B3"]]}))
        host = NodeSheetHost(env.graph, lambda: env.stack, env.table.id,
                             cache_fn=lambda: env.cache)
        view = SpreadsheetView()
        model = SheetModel(merged_linked_sheet(env.graph, env.cache,
                                               env.table.id), view)
        view.setModel(model)
        view.set_host(host)
        qtbot.addWidget(view)
        said = []
        view.say = said.append

        def totals_after_a_run():
            env.graph.set_param(env.table.id, "data",
                                json.dumps(model.sheet_dict()))
            merged = parse_sheet(merged_linked_sheet(env.graph, env.cache,
                                                     env.table.id))
            at = merged.column_names().index("Total")
            return merged.column_names(), [
                row[at] for row in evaluate_sheet(merged).values]

        return SimpleNamespace(view=view, model=model, said=said,
                               totals=totals_after_a_run, host=host)

    def test_your_own_columns_move_among_themselves(self, grid):
        grid.view.select_columns([1])
        grid.view.move_columns(1)
        assert grid.model.sheet.column_names() == ["qty", "Extra", "Rate",
                                                   "Total"]
        assert grid.model.cell_source(1, 3) == "=A2*C2"
        assert grid.totals() == (["qty", "Extra", "Rate", "Total"],
                                 [2, 6, 12])
        assert not grid.said

    def test_the_inputs_columns_stay(self, grid):
        before = grid.model.sheet_dict()
        grid.view.select_columns([0])
        grid.view.move_columns(1)
        assert grid.model.sheet_dict() == before
        assert "stay in front" in grid.said[0]
        assert grid.view.selected_columns() == [0]
        assert grid.totals()[1] == [2, 6, 12]

    def test_not_before_the_input_is_known(self, env, grid):
        env.cache.evict(env.source.id)
        before = grid.model.sheet_dict()
        grid.view.select_columns([1])
        grid.view.move_columns(1)
        assert grid.model.sheet_dict() == before
        assert "Run this table once" in grid.said[0]
        env.graph.disconnect(env.conn.id)
        assert grid.host.input_columns() == []

    def test_they_cant_be_taken_out_or_parted(self, grid):
        """Each run brings them back, and =A1*B1 would have become =A1*A1."""
        before = grid.model.sheet_dict()
        grid.view.select_columns([0])
        for act in (grid.view.delete_columns, grid.view.insert_columns):
            act()
            assert grid.model.sheet_dict() == before
            assert "come back in front with every run" in grid.said.pop()
        grid.view.select_columns([0, 1])
        grid.view.delete_columns()
        assert grid.model.sheet_dict() == before and len(grid.said) == 1

    def test_your_own_can(self, grid):
        grid.view.select_columns([1])
        grid.view.insert_columns()
        assert len(grid.model.sheet.column_names()) == 5
        grid.view.select_columns([1])
        grid.view.delete_columns()
        assert grid.model.sheet.column_names() == ["qty", "Rate", "Extra",
                                                   "Total"]
        assert grid.totals()[1] == [2, 6, 12] and not grid.said

    def test_told_to_rename_it_in_the_step_before(self, env, grid, monkeypatch):
        """That left the old column in the table with its old values, and
        put it in front of the ones the formula reads. The sheet here was
        stored by a version that kept no record of the input's columns."""
        def names():
            return merged_linked_sheet(env.graph, env.cache, env.table.id)["columns"]
        env.graph.set_param(env.table.id, "data", json.dumps(
            {k: v for k, v in grid.model.sheet_dict().items() if k != "wired"}))
        steps, env.table.dirty = env.stack.count(), False
        for _ in range(2):
            grid.view.rename_column(0)
        assert "step before" in grid.said[0] and env.stack.count() == steps + 1     # the record, once
        assert not env.table.dirty and not env.table.params["draft"]
        env.cache.set(env.source.id, {"table": UPSTREAM.rename(columns={"qty": "Pieces"})}, 0.01)
        assert [c["name"] for c in names()] == ["Pieces", "Rate", "Extra", "Total"]

    def test_plugged_in_again_by_hand(self, env, grid):
        """The wire is cut, which keeps the contents, and drawn again from a
        step that gives other names."""
        env.graph.set_param(env.table.id, "data", json.dumps(grid.model.sheet_dict()))
        (_, kept), = orphaned_table_sheets(env.graph, env.cache, conn_ids=[env.conn.id]) or [(0, env.table.params["data"])]
        env.graph.set_param(env.table.id, "data", kept)
        env.graph.disconnect(env.conn.id)
        typed = parse_sheet(kept)

        def columns():
            env.graph.connect(env.source.id, "table", env.table.id, "table")
            env.cache.set(env.source.id, {"table": UPSTREAM.rename(columns={"qty": "Pieces"})}, 0.01)
            out = merged_linked_sheet(env.graph, env.cache, env.table.id)
            env.graph.disconnect(next(iter(env.graph.connections)))
            return [c["name"] for c in out["columns"]]

        assert columns() == ["Pieces", "Rate", "Extra", "Total"]
        # Typed in meanwhile, all of it is the user's.
        from flograph.core.sheet import sheet_to_dict
        from flograph.ui.spreadsheet.binding import commit_edit
        typed.set_cell(0, 0, "99")
        commit_edit(env.graph, env.stack, env.table.id, sheet_to_dict(typed))
        assert columns() == ["Pieces", "qty", "Rate", "Extra", "Total"]

    def test_a_name_that_is_taken(self, grid, monkeypatch):
        from flograph.ui.spreadsheet import menus
        before = grid.model.sheet_dict()
        monkeypatch.setattr(menus, "ask_text", lambda *a: " Rate ")
        grid.view.rename_column(2)
        assert grid.model.sheet_dict() == before
        assert grid.said == ["There is already a column called “Rate”."]

    def test_a_blank_one_stays(self, grid):
        """It went at the next run, and =A1*C1 then read the one behind."""
        grid.view.select_columns([1])
        grid.view.insert_columns()
        names = grid.model.sheet.column_names()
        assert names[0] == "qty" and names[2:] == ["Rate", "Extra", "Total"]
        assert grid.totals() == (names, [2, 6, 12])
        grid.model.set_cells((0, 2), [[""], [""], [""]])        # Delete key
        assert grid.totals() == (names, [0, 0, 0])

    def test_the_inputs_columns_keep_their_names(self, grid, monkeypatch):
        """Renamed or split, one came back and left a copy with old values."""
        from flograph.ui.spreadsheet import menus, split_dialog
        before = grid.model.sheet_dict()
        monkeypatch.setattr(menus, "ask_text", lambda *a: "Pieces")
        monkeypatch.setattr(split_dialog, "text_to_columns", lambda view: pytest.fail("it was split"))
        grid.view.rename_column(0)
        grid.view.setCurrentIndex(grid.model.index(0, 0))
        grid.view.text_to_columns()
        assert grid.model.sheet_dict() == before
        assert ["Rename it" in grid.said[0], "Split it" in grid.said[1]] == [True, True]
        grid.view.rename_column(1)
        assert grid.model.sheet.column_names()[1] == "Pieces"
        assert grid.totals()[1] == [2, 6, 12] and len(grid.said) == 2

    def test_none_of_your_own_takes_an_input_columns_name(self, grid, monkeypatch):
        """It gave way to the input's with the next run, values and all."""
        from flograph.ui.spreadsheet import menus, split_dialog
        before = grid.model.sheet_dict()
        monkeypatch.setattr(menus, "ask_text", lambda *a: "qty ")
        grid.view.rename_column(2)
        monkeypatch.setattr(split_dialog.SplitDialog, "exec", lambda self: True)
        monkeypatch.setattr(split_dialog.SplitDialog, "parts", lambda self: [["1", "2"]] * 3)
        monkeypatch.setattr(split_dialog.SplitDialog, "chosen_names", lambda self, width: ["Rate", "qty"])
        grid.view.setCurrentIndex(grid.model.index(0, 1))
        grid.view.text_to_columns()
        assert grid.model.sheet_dict() == before
        assert grid.said == ["The table's input has a column called qty. Choose another name."] * 2

    def test_a_dropped_output_says_the_way_out(self, env, grid):
        env.cache.evict(env.source.id)
        env.table.drop_output = True
        grid.view.select_columns([1])
        grid.view.delete_columns()
        assert "Turn off Drop Output" in grid.said[0]

    def test_both_things_are_said(self, grid):
        """Dropped in front of the input's columns, an own column stays
        behind them, and still lands among the ones a formula adds up."""
        grid.model.set_cells((0, 3), [["=SUM(A1:B1)"], ["=SUM(A2:B2)"],
                                      ["=SUM(A3:B3)"]])
        grid.view._col_move._move([2], 0)
        assert grid.model.sheet.column_names()[:2] == ["qty", "Extra"]
        (said,) = grid.said
        assert "stay in front" in said and "Check D1" in said


SAID = "The rows follow the table's input"


class TestTheInputsRows:
    """What was typed beside the input's rows is joined to them by place
    with every run: moved here, it would end up beside other rows."""

    @pytest.fixture
    def rows(self, qtbot, env):
        env.cache.set(env.source.id, {"table": pd.DataFrame(
            {"Item": ["Pen", "Ink", "Cap"], "Qty": [2, 1, 1]})}, 0.01)
        env.graph.set_param(env.table.id, "data", json.dumps({
            "version": 2,
            "columns": [{"name": n} for n in ("Item", "Qty", "Note")],
            "rows": [["", "", "a"], ["", "", "b"], ["", "", "c"]]}))
        host = NodeSheetHost(env.graph, lambda: env.stack, env.table.id,
                             cache_fn=lambda: env.cache)
        return self._grid(qtbot, env, host)

    def _grid(self, qtbot, env, host):
        view = SpreadsheetView()
        model = SheetModel(
            merged_linked_sheet(env.graph, env.cache, env.table.id)
            or env.graph.node(env.table.id).params["data"], view)
        view.setModel(model)
        view.set_host(host)
        qtbot.addWidget(view)
        said = []
        view.say = said.append
        return SimpleNamespace(view=view, model=model, said=said, host=host)

    WAYS = {
        "sort": lambda v: v.sort_column(1, True),
        "ribbon sort": lambda v: v.actions["sort_desc"].trigger(),
        "sort by levels": lambda v: v.sort_with_levels([(1, True, False)]),
        "custom sort": lambda v: v.actions["sort_custom"].trigger(),
        "move down": lambda v: v.actions["row_down"].trigger(),
        "move up": lambda v: v.actions["row_up"].trigger(),
        "drag": lambda v: v._row_move._move([0], 3),
        "insert above": lambda v: v.actions["row_above"].trigger(),
        "insert below": lambda v: v.actions["row_below"].trigger(),
        "delete": lambda v: v.actions["row_delete"].trigger(),
        "first row as header": lambda v: v.promote_current_row(),
        "duplicates": lambda v: v.drop_duplicates([1]),
    }

    @pytest.mark.parametrize("known", [True, False])
    @pytest.mark.parametrize("way", WAYS)
    def test_stay_as_they_came(self, env, rows, way, known, monkeypatch):
        from flograph.ui.spreadsheet import sort_dialog
        monkeypatch.setattr(sort_dialog, "custom_sort",
                            lambda view: pytest.fail("the dialog opened"))
        if not known:
            env.cache.evict(env.source.id)
        before = rows.model.sheet_dict()
        rows.view.select_rows([1])
        self.WAYS[way](rows.view)
        assert rows.model.sheet_dict() == before
        assert len(rows.said) == 1 and SAID in rows.said[0]

    def test_also_with_edits_held_until_submit(self, env, rows):
        env.graph.set_param(env.table.id, "apply", "submit")
        rows.view.sort_column(1, True)
        assert [r[2] for r in rows.model.sheet.rows] == ["a", "b", "c"]
        assert SAID in rows.said[0]

    def test_also_in_the_full_editor(self, qtbot, env, rows):
        from flograph.ui.spreadsheet import SheetEditorDialog
        dialog = SheetEditorDialog(rows.model.sheet_dict(), host=rows.host)
        qtbot.addWidget(dialog)
        said = []
        dialog.view.say = said.append
        dialog.view.sort_column(1, True)
        assert [r[2] for r in dialog.view.model().sheet.rows] == [
            "a", "b", "c"]
        assert SAID in said[0]

    def test_the_list_under_a_heading_stays_open_with_the_note(
            self, qtbot, rows):
        """Closing it would take the note away with it."""
        from flograph.ui.spreadsheet.filter import FilterPopup
        popup = FilterPopup(rows.view, 1)
        qtbot.addWidget(popup)
        popup.show()
        popup._sort(True)
        assert popup.isVisible() and SAID in rows.said[0]
        assert [r[2] for r in rows.model.sheet.rows] == ["a", "b", "c"]

    def test_a_sort_from_before_the_wire_is_not_undone_here(
            self, qtbot, env, rows):
        """Undo Sort puts back the rows as they were then."""
        env.graph.disconnect(env.conn.id)
        assert rows.host.input_rows() == 0
        rows.view.sort_column(1, True)
        env.graph.connect(env.source.id, "table", env.table.id, "table")
        before = rows.model.sheet_dict()
        assert rows.view.has_active_sort and not rows.said
        rows.view.clear_sort()
        assert rows.model.sheet_dict() == before
        assert SAID in rows.said[0]

    def test_your_own_rows_below_are_free(self, rows):
        view, model = rows.view, rows.model
        notes = lambda: [r[2] for r in model.sheet.rows]
        view.select_rows([2])
        model.insert_rows_at(3, 2)
        model.set_cells((3, 2), [["d"], ["e"]])
        view.select_rows([4])
        view.move_rows(-1)
        assert notes() == ["a", "b", "c", "e", "d"]
        view.select_rows([4])
        view.insert_rows()
        assert notes() == ["a", "b", "c", "e", "", "d"]
        view.select_rows([3, 4])
        view.delete_rows()
        assert notes() == ["a", "b", "c", "d"] and not rows.said
        view.select_rows([3])       # but not in among the input's
        view.move_rows(-1)
        assert notes() == ["a", "b", "c", "d"] and SAID in rows.said[0]

    def test_a_row_at_the_end_can_be_added_at_any_time(self, env, rows):
        env.cache.evict(env.source.id)
        rows.view.select_rows([2])
        model, view = rows.model, rows.view
        model.insert_rows_at(model.rowCount())
        assert model.rowCount() == 4 and not rows.said
        view.select_rows([3])
        view.insert_rows(below=True)
        assert model.rowCount() == 5 and not rows.said

    def test_a_table_without_an_input_is_as_it_was(self, env, rows):
        env.graph.disconnect(env.conn.id)
        view, model = rows.view, rows.model
        view.sort_column(1, True)
        assert [r[2] for r in model.sheet.rows] == ["b", "c", "a"]
        view.select_rows([0])
        view.move_rows(1)
        view.delete_rows()
        assert [r[2] for r in model.sheet.rows] == ["c", "a"]
        assert not rows.said

    def test_a_filter_is_free(self, rows):
        """It hides rows of this grid and moves none."""
        rows.view.set_column_filter(1, {"1"})
        assert rows.view.row_filtered(0) and not rows.view.row_filtered(1)
        assert not rows.said


class TestNothingAboveToAsk:
    """The node above failed after a Reset, or it reads a password and its
    rows stay out of the project file. The Table's own rows do not."""

    def test_the_grid_shows_what_the_table_was_given_last(self, env):
        # an edit stored the whole grid; the input has moved on since
        env.graph.set_param(env.table.id, "data", json.dumps({
            "version": 2,
            "columns": [{"name": "qty", "type": "integer"},
                        {"name": "double", "type": "auto"},
                        {"name": "code", "type": "auto"}],
            "rows": [["10", "=A1*2", "007"], ["20", "=A2*2", ""]]}))
        run = compile_run(env.table.spec.source, "test-table")
        made = run(FakeContext(env.table.params), table=UPSTREAM)
        made.attrs["from_input"] = 1        # by the engine, see below
        env.cache.set(env.table.id, {"table": made}, 0.0)
        with_input = merged_linked_sheet(env.graph, env.cache, env.table.id)
        env.cache.evict(env.source.id)
        alone = merged_linked_sheet(env.graph, env.cache, env.table.id)
        assert alone == with_input
        assert [row[:3] for row in alone["rows"]] == [
            ["1", "=A1*2", "007"], ["2", "=A2*2", ""], ["3", "=A3*2", ""]]
        assert len(orphaned_table_sheets(
            env.graph, env.cache, conn_ids=[env.conn.id])) == 1

    def test_decimals_stay_decimals(self, env):
        """A Table's result holds numpy's numbers. They were put in cells as
        "np.float64(2.5)", here and in a Table fed by another Table."""
        run = compile_run(env.table.spec.source, "test-table")
        made = run(FakeContext(env.table.params),
                   table=pd.DataFrame({"qty": [2.5, 1.25]}))
        made.attrs["from_input"] = 1
        env.cache.set(env.table.id, {"table": made}, 0.0)
        env.cache.evict(env.source.id)
        alone = merged_linked_sheet(env.graph, env.cache, env.table.id)
        assert [row[0] for row in alone["rows"]] == ["2.5", "1.25"]
        again = run(FakeContext(env.table.params), table=made)
        assert list(again["qty"]) == [2.5, 1.25]

    def test_after_a_run(self, qtbot, registry):
        graph = Graph()
        source = graph.add_node(registry.instantiate("flograph.io.table"))
        table = graph.add_node(registry.instantiate("flograph.io.table"))
        graph.set_param(source.id, "data", json.dumps({
            "version": 2, "columns": [{"name": "qty", "type": "integer"}],
            "rows": [["1"], ["2"], ["3"]]}))
        graph.set_param(table.id, "data", STORED)
        graph.connect(source.id, "table", table.id, "table")
        engine = ExecutionEngine(graph)
        engine.run_all()
        qtbot.waitUntil(lambda: not engine.active, timeout=15000)
        with_input = merged_linked_sheet(graph, engine.cache, table.id)
        engine.cache.evict(source.id)
        assert with_input["rows"][2] == ["3", "=A3*2"]
        assert merged_linked_sheet(graph, engine.cache, table.id) == with_input


class TestWhatTheInputHad:
    """The record that an edit stores with a sheet (Sheet.wired)."""

    def edit(self, env, **more):
        sheet = sheet_of(env.graph, env.table.id) | more
        sheet["rows"] = [["9", "=A1*3"]]
        commit_edit(env.graph, env.stack, env.table.id, sheet)
        return sheet_of(env.graph, env.table.id)

    def test_typed_after_the_wire_was_cut(self, env):
        env.graph.disconnect(env.conn.id)
        stored = self.edit(env, wired=["qty"])
        assert stored["wired"] == ["qty"] and stored["unplugged"] is True
        assert self.edit(env)["unplugged"] is True
        env.graph.connect(env.source.id, "table", env.table.id, "table")
        again = merged_linked_sheet(env.graph, env.cache, env.table.id)
        assert again["wired"] == ["qty"] and "unplugged" not in again

    def test_typed_without_an_input_or_before_it_has_run(self, env):
        env.graph.disconnect(env.conn.id)
        assert self.edit(env)["wired"] == []
        env.graph.connect(env.source.id, "table", env.table.id, "table")
        env.cache.clear()
        env.graph.set_param(env.table.id, "data", STORED)
        assert "wired" not in self.edit(env)    # it may hold the input's
        env.graph.set_param(env.table.id, "data", json.dumps({
            "version": 2, "columns": [{"name": "A"}, {"name": "B"}],
            "rows": [["", ""]]}))
        assert self.edit(env)["wired"] == []

    def test_told_to_change_the_input_with_edits_held(self, env):
        """Submit and Discard both go by the columns of now, and one Undo
        takes both back."""
        env.graph.set_param(env.table.id, "draft", STORED.replace("*2", "*5"))
        NodeSheetHost(env.graph, lambda: env.stack, env.table.id,
                      cache_fn=lambda: env.cache).note_input()
        params = env.graph.node(env.table.id).params
        assert [json.loads(params[name])["wired"]
                for name in ("data", "draft")] == [["qty"]] * 2
        env.stack.undo()
        params = env.graph.node(env.table.id).params
        assert "wired" not in params["data"] + params["draft"]


def test_the_card_shows_what_the_table_stopped_at(qtbot, registry):
    """It went on showing the last figures, as if all was well."""
    from flograph.ui.mainwindow import MainWindow

    window = MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    graph = window.graph
    source = graph.add_node(registry.instantiate("flograph.io.table"))
    table = graph.add_node(registry.instantiate("flograph.io.table"))

    def given(*names):
        graph.set_param(source.id, "data", json.dumps({
            "version": 2, "columns": [{"name": name} for name in names],
            "rows": [["1", "3"][:len(names)]]}))
        window.engine.run_all()
        qtbot.waitUntil(lambda: not window.engine.active, timeout=15000)
        model = window.scene.node_items[table.id]._table_model
        return [model.value_text(0, col) for col in range(3)]

    graph.set_param(table.id, "data", json.dumps({
        "version": 2, "columns": [{"name": n} for n in ("Id", "qty", "double")],
        "rows": [["", "", "=B1*2"]], "wired": ["Id", "qty"]}))
    graph.connect(source.id, "table", table.id, "table")
    assert given("Id", "qty") == ["1", "3", "6"]
    assert given("Id") == ["1", "#REF!", "#REF!"]
    assert "no column 'qty'" in graph.node(table.id).status_message
    assert given("Id", "qty") == ["1", "3", "6"]


class TestWhichTablesLoseTheirInput:
    """orphaned_table_sheets is the decision; the scene just pushes it."""

    def test_a_cut_wire_snapshots_the_table_it_fed(self, env):
        snaps = orphaned_table_sheets(env.graph, env.cache,
                                      conn_ids=[env.conn.id])
        assert [node_id for node_id, _ in snaps] == [env.table.id]

    def test_deleting_the_source_node_also_orphans_it(self, env):
        snaps = orphaned_table_sheets(env.graph, env.cache,
                                      node_ids=[env.source.id])
        assert [node_id for node_id, _ in snaps] == [env.table.id]

    def test_a_table_going_away_itself_needs_no_snapshot(self, env):
        assert orphaned_table_sheets(
            env.graph, env.cache, conn_ids=[env.conn.id],
            node_ids=[env.source.id, env.table.id]) == []

    def test_an_unrun_link_has_nothing_to_preserve(self, env):
        """Writing the empty merge would *delete* the user's columns —
        the opposite of the point."""
        env.cache.clear()
        assert orphaned_table_sheets(env.graph, env.cache,
                                     conn_ids=[env.conn.id]) == []
        assert sheet_of(env.graph, env.table.id)["columns"][1]["name"] \
            == "double"

    def test_an_untouched_wire_is_left_alone(self, env):
        assert orphaned_table_sheets(env.graph, env.cache) == []

    def test_a_wire_into_a_non_grid_node_is_ignored(self, env, registry):
        sort = env.graph.add_node(registry.instantiate("flograph.transform.sort"))
        conn, _ = env.graph.connect(env.source.id, "table", sort.id, "table")
        assert orphaned_table_sheets(env.graph, env.cache,
                                     conn_ids=[conn.id]) == []

    def test_snapshotting_the_same_thing_twice_is_not_an_edit(self, env):
        """Once the sheet already holds the merge — after "Import input into
        table", say — cutting the wire must not add a pointless undo step."""
        _, data = orphaned_table_sheets(env.graph, env.cache,
                                        conn_ids=[env.conn.id])[0]
        env.graph.set_param(env.table.id, "data", data)
        assert orphaned_table_sheets(env.graph, env.cache,
                                     conn_ids=[env.conn.id]) == []


class TestCuttingTheWireOnTheCanvas:

    def test_deleting_the_wire_keeps_the_contents(self, env):
        env.scene.connection_items[env.conn.id].setSelected(True)
        env.scene.delete_selection()
        assert not env.graph.connections
        assert_kept(env.graph, env.table.id)

    def test_deleting_the_source_node_keeps_the_contents(self, env):
        env.scene.node_items[env.source.id].setSelected(True)
        env.scene.delete_selection()
        assert env.source.id not in env.graph.nodes
        assert_kept(env.graph, env.table.id)

    def test_dragging_the_wire_off_keeps_the_contents(self, env):
        port = env.scene.node_items[env.table.id].input_ports["table"]
        env.scene.begin_wire_drag(port)
        env.scene.finish_wire_drag(QPointF(90_000, 90_000))
        assert not env.graph.connections
        assert_kept(env.graph, env.table.id)

    def test_moving_the_wire_to_another_table_keeps_the_contents(
            self, env, registry):
        other = env.graph.add_node(registry.instantiate("flograph.io.table"))
        port = env.scene.node_items[env.table.id].input_ports["table"]
        env.scene.begin_wire_drag(port)
        target = env.scene.node_items[other.id].input_ports["table"]
        env.scene.finish_wire_drag(target.scenePos())

        assert env.graph.input_connection(other.id, "table") is not None
        assert env.graph.input_connection(env.table.id, "table") is None
        assert_kept(env.graph, env.table.id)

    def test_one_undo_restores_the_wire_and_the_old_sheet(self, env):
        env.scene.connection_items[env.conn.id].setSelected(True)
        env.scene.delete_selection()
        env.stack.undo()
        assert env.graph.input_connection(env.table.id, "table") is not None
        assert env.graph.node(env.table.id).params["data"] == STORED
        assert env.stack.canUndo() is False   # nothing left behind it

    def test_redo_puts_the_snapshot_back(self, env):
        env.scene.connection_items[env.conn.id].setSelected(True)
        env.scene.delete_selection()
        env.stack.undo()
        env.stack.redo()
        assert not env.graph.connections
        assert_kept(env.graph, env.table.id)

    def test_a_reroute_is_not_a_disconnect(self, env):
        """Splitting the wire with a reroute dot keeps the table fed, so
        freezing its contents there would be wrong — and would stop the
        next run refreshing them."""
        env.scene.insert_reroute(env.conn, QPointF(120.0, 40.0))
        assert env.graph.input_connection(env.table.id, "table") is not None
        assert env.graph.node(env.table.id).params["data"] == STORED

    def test_the_card_shows_what_was_kept(self, env):
        item = env.scene.node_items[env.table.id]
        env.scene.connection_items[env.conn.id].setSelected(True)
        env.scene.delete_selection()
        model = item._table_model
        assert model.columnCount() == 2
        assert model.rowCount() == 3
        assert [model.index(r, 0).data() for r in range(3)] == ["1", "2", "3"]

    def test_it_announces_the_tables_it_rewrote(self, env, qtbot):
        """Silently editing someone's sheet is the one thing this feature
        does behind their back, so the window gets told and says so."""
        env.scene.connection_items[env.conn.id].setSelected(True)
        with qtbot.waitSignal(env.scene.tables_kept, timeout=1000) as kept:
            env.scene.delete_selection()
        assert kept.args[0] == [env.table.id]

    def test_nothing_is_announced_when_nothing_was_kept(self, env, qtbot):
        env.cache.clear()
        env.scene.connection_items[env.conn.id].setSelected(True)
        with qtbot.assertNotEmitted(env.scene.tables_kept):
            env.scene.delete_selection()

    def test_no_cache_no_snapshot(self, env):
        """A scene with no engine behind it (tests, headless tooling) must
        still delete wires rather than fall over."""
        env.scene.output_cache = None
        env.scene.connection_items[env.conn.id].setSelected(True)
        env.scene.delete_selection()
        assert not env.graph.connections
        assert env.graph.node(env.table.id).params["data"] == STORED


class TestTheLinkedViewSurvivesParamEdits:
    """A linked card shows the merge, but only the user's columns are
    *stored* — so anything that re-syncs the grid from params has to
    re-derive the merge or the data vanishes until the next run."""

    @pytest.fixture
    def populated(self, env):
        from flograph.engine.introspect import merged_linked_sheet
        item = env.scene.node_items[env.table.id]
        item.show_linked_sheet(
            merged_linked_sheet(env.graph, env.cache, env.table.id))
        return item._table_model

    def shown(self, model) -> list:
        return [model.index(r, 0).data() for r in range(model.rowCount())]

    def test_the_run_populates_the_card(self, populated):
        assert self.shown(populated) == ["1", "2", "3"]

    def test_resizing_the_card_does_not_revert_it(self, env, populated):
        # exactly what dragging the card's corner writes
        env.graph.set_param(env.table.id, "width", 480)
        env.graph.set_param(env.table.id, "height", 400)
        assert self.shown(populated) == ["1", "2", "3"]

    def test_reconnecting_shows_the_merge_without_waiting_for_a_run(
            self, env, populated):
        env.graph.disconnect(env.conn.id)
        assert self.shown(populated) != ["1", "2", "3"]   # back to stored
        env.graph.connect(env.source.id, "table", env.table.id, "table")
        assert self.shown(populated) == ["1", "2", "3"]


def test_the_kept_sheet_runs_standalone(env, registry):
    """The point of the whole exercise: after disconnecting, the node
    produces the same frame on its own."""
    from flograph.core import compile_run

    from tests.conftest import FakeContext

    env.scene.connection_items[env.conn.id].setSelected(True)
    env.scene.delete_selection()

    run = compile_run(registry.get("flograph.io.table").source, "test-table")
    params = dict(env.graph.node(env.table.id).params)
    out = run(FakeContext(params=params))
    assert list(out.columns) == ["qty", "double"]
    assert out["qty"].tolist() == [1, 2, 3]
    assert out["double"].tolist() == [2, 4, 6]
