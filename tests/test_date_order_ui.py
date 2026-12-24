"""A flow's date order in the window: chosen under "This flow" or in Tools,
taken from this PC by a new flow and an old file, and offered as a fix for one
column that is written the other way round.

03/04/2026 is 3 April day first and 4 March month first.
"""
import re

import pytest
import shiboken6
from PySide6.QtWidgets import QLabel, QRadioButton

from flograph.core import (
    Graph, NodeRegistry, NodeStatus, parse_spec, serialization)
from flograph.engine import cache_persistence, date_order
from flograph.engine.check import Finding
from flograph.ui import mainwindow as mw
from flograph.ui.properties.flow_panel import ORDERS, FlowPanel

ROWS = '''
NODE = {"label": "Rows", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("table", "dataframe")]}
PARAMS = [{"name": "due", "type": "string", "default": "03/04/2026"}]
def run(ctx):
    import pandas as pd
    return pd.DataFrame({"due": [d.strip() for d in
                                 ctx.params["due"].split(",")]})
'''

MONTHS = '''
NODE = {"label": "Months", "category": "Test", "version": "1.0",
        "inputs": [("table", "dataframe")], "outputs": [("months", "any")]}
def run(ctx, table):
    from flograph.core.dates import to_dates
    return to_dates(table["due"], "due", ctx).dt.month.tolist()
'''


@pytest.fixture(scope="module")
def registry():
    registry = NodeRegistry()
    registry.load_builtins()
    for name, source in (("rows", ROWS), ("months", MONTHS)):
        registry.register(parse_spec(source, f"test.{name}"))
    return registry


@pytest.fixture
def make(qtbot, registry, monkeypatch, tmp_path):
    """A window on a PC that writes dates `pc` first."""
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))

    def make(pc="day"):
        monkeypatch.setattr(date_order, "for_this_pc", lambda: pc)
        window = mw.MainWindow(registry)
        window.confirm_close = False
        qtbot.addWidget(window)
        return window
    return make


@pytest.fixture
def flow(make):
    window = make()
    for i, name in enumerate(("rows", "months")):
        node = window.registry.instantiate(f"test.{name}", (300.0 * i, 0.0))
        node.id = name
        window.graph.add_node(node)
    window.graph.connect("rows", "table", "months", "table")
    return window


def run(qtbot, window):
    with qtbot.waitSignal(window.engine.run_finished, timeout=10_000):
        window.engine.run_all()


def months(window):
    return window.engine.cache.outputs_for("months")["months"]


def choices(window):
    """The choices under This flow: {what they say: whether picked}."""
    panel = window.params_panel.flow_panel
    return {b.text(): b.isChecked() for b in panel.findChildren(QRadioButton)}


class TestThisFlow:
    def test_it_stands_where_a_steps_settings_do(self, flow):
        panel = flow.params_panel
        assert panel.flow_panel.isVisibleTo(panel)
        said = [label.text() for label in panel.flow_panel.findChildren(QLabel)]
        assert said == ["<b>This flow</b>", "Dates written like 03/04/2026 are"]
        assert choices(flow) == {"3 April (day first)": True,
                                 "4 March (month first)": False}
        flow.scene.node_items["rows"].setSelected(True)
        assert not panel.flow_panel.isVisibleTo(panel)
        flow.scene.clearSelection()
        assert panel.flow_panel.isVisibleTo(panel)

    def test_a_choice_is_an_edit_that_can_be_undone(self, qtbot, flow):
        run(qtbot, flow)
        assert months(flow) == [4]
        month = flow.params_panel.flow_panel.choices["month"]
        steps = flow.undo_stack.count()
        month.click()
        month.click()                           # no second step for this one
        assert flow.undo_stack.count() == steps + 1
        assert flow.graph.date_order == "month"
        assert flow.graph.nodes["months"].dirty
        assert not flow.graph.nodes["rows"].dirty
        run(qtbot, flow)
        assert months(flow) == [3]
        flow.undo_stack.undo()
        assert flow.graph.date_order == "day"
        assert choices(flow) == {"3 April (day first)": True,
                                 "4 March (month first)": False}

    def test_tools_has_the_same_two_choices(self, flow):
        menu = flow._dates_menu
        assert menu.title().replace("&", "") == "Dates Like 03/04/2026 Are"
        day, month = menu.actions()
        assert [day.text(), month.text()] == list(ORDERS.values())
        menu.aboutToShow.emit()
        assert day.isChecked() and not month.isChecked()
        month.trigger()
        assert flow.graph.date_order == "month"
        assert choices(flow)["4 March (month first)"]
        flow.undo_stack.undo()
        menu.aboutToShow.emit()
        assert day.isChecked() and not month.isChecked()


    def test_not_while_no_flow_is_on_show(self, flow):
        """On the start screen it would change the flow behind it, which then
        asks to be saved."""
        flow.show_start_screen()
        assert not flow._dates_menu.menuAction().isEnabled()
        flow._dates_menu.actions()[1].trigger()
        assert flow.graph.date_order == "day" and flow.undo_stack.isClean()
        flow.leave_start_screen()
        assert flow._dates_menu.menuAction().isEnabled()
        flow._dates_menu.actions()[1].trigger()
        assert flow.graph.date_order == "month"

    def test_nor_is_there_anything_to_edit(self, flow):
        flow.show_start_screen()
        for action in (flow.action_add_frame, flow.action_undo):
            action.trigger()
        assert not flow.graph.frames and flow.undo_stack.isClean()
        flow.leave_start_screen()
        flow.action_add_frame.trigger()
        assert flow.graph.frames
        flow.action_undo.trigger()
        assert not flow.graph.frames

    def test_a_steps_own_window_has_none(self, flow):
        """Not even as it closes because its step went."""
        flow.open_node_window("rows")
        panel = flow._node_windows["rows"].params_panel
        flow.graph.remove_node("rows")
        assert panel.flow_panel is None

    def test_one_that_is_gone_is_not_asked(self, flow):
        # what raises in there fails the test, through sys.excepthook
        shiboken6.delete(FlowPanel(flow.graph, flow.undo_stack))
        flow.graph.set_date_order("month")
        assert choices(flow)["4 March (month first)"]


def test_a_report_card_follows_it(qtbot, flow):
    """The table in it is put in order as it is drawn, so no step has to run
    again and nothing else says that the card is an old one."""
    graph = flow.graph
    graph.set_param("rows", "due", "03/04/2026, 02/05/2026, 04/03/2026")
    for name, type_id in (("dues", "viz.show_table"),
                          ("card", "viz.report_card")):
        node = flow.registry.instantiate(f"flograph.{type_id}", (0.0, 150.0))
        node.id = name
        graph.add_node(node)
    graph.connect("rows", "table", "dues", "table")
    graph.set_param("dues", "format_rules", "due sort asc")
    graph.connect("dues", "table", "card", "a")
    graph.set_param("card", "text", "![[a]]")
    flow.resize(1200, 800)
    flow.show()
    # One out of sight is drawn when it is seen, and how much of the canvas
    # shows depends on the panels the window before this one was closed with.
    flow.view.center_on_scene(
        flow.scene.node_items["card"].sceneBoundingRect().center())
    run(qtbot, flow)

    def shown(dates):
        card = flow.scene.node_items["card"]
        text = card._report_view.toPlainText()
        assert re.findall(r"\d\d/\d\d/2026", text) == dates, (
            text, flow.scene.can_see(card), list(card.deferred_refreshes))
    first = ["04/03/2026", "03/04/2026", "02/05/2026"]
    qtbot.waitUntil(lambda: shown(first), timeout=10_000)
    graph.set_date_order("month")
    qtbot.waitUntil(lambda: shown(first[::-1]), timeout=10_000)


class TestWhereAFlowGetsIt:
    @pytest.mark.parametrize("pc", ["day", "month"])
    def test_a_new_flow_takes_this_pcs(self, make, pc):
        window = make(pc)
        assert window.graph.date_order == pc            # the first, empty one
        window.graph.set_date_order("day" if pc == "month" else "month")
        window._new_project()
        assert window.graph.date_order == pc
        assert choices(window)[ORDERS[pc]]
        assert window.undo_stack.isClean()

    @pytest.mark.parametrize("saved, now", [
        ("day", "day"), ("month", "month"), ("", "month")])
    def test_a_file_keeps_its_own(self, make, tmp_path, saved, now):
        """One from before flows had an order takes this PC's, and is not
        marked changed by that."""
        graph = Graph()
        graph.set_date_order(saved)
        path = tmp_path / "flow.flograph"
        serialization.save(graph, path)
        window = make("month")
        assert window.open_path(str(path))
        assert window.graph.date_order == now
        assert choices(window)[ORDERS[now]]
        assert window.undo_stack.isClean() and not window.undo_stack.count()

    def test_a_saved_result_is_as_it_was_on_another_pc(self, qtbot, make,
                                                       flow, tmp_path):
        """Worked out month first and saved, then opened where dates are
        written day first: still March, and nothing to run."""
        flow.graph.set_date_order("month")
        run(qtbot, flow)
        flow._project_path = str(tmp_path / "flow.flograph")
        assert flow._save()
        qtbot.waitUntil(lambda: flow._cache_save_signals is None,
                        timeout=10_000)
        window = make("day")
        assert window.open_path(flow._project_path, confirm=False)
        assert window.graph.date_order == "month"
        assert not window.graph.nodes["months"].dirty
        assert months(window) == [3]


def test_a_column_the_other_way_round_offers_its_fix(qtbot, flow):
    """25 can only be a day, so this one column is month first: 25 March and
    4 March. The flow, and every other column, stays day first."""
    flow.graph.set_param("rows", "due", "03/25/2026, 03/04/2026")
    run(qtbot, flow)
    assert flow.graph.nodes["months"].status is NodeStatus.ERROR
    flow.scene.node_items["months"].setSelected(True)
    notice = flow.inspector_panel._notice
    assert "03/25/2026" in notice.text()
    notice.button.click()
    assert "month/day/year" in flow.status_message()
    run(qtbot, flow)
    assert months(flow) == [3, 3]
    assert flow.graph.date_order == "day"


def test_the_check_hands_on_what_it_came_upon(flow, monkeypatch):
    """Report.same() goes to the engine as it is, less what doesn't hold."""
    got = []
    cache = flow.engine.cache
    for name in ("rows", "months"):
        cache.set(name, {}, 0.0)
        cache.before[name] = {}
    monkeypatch.setattr(cache_persistence, "stored_stamps", lambda _path: {
        "rows": ("", cache.get("rows").timestamp), "months": ("", -1.0)})
    monkeypatch.setattr(flow.engine, "adopt",
                        lambda ids: got.append(ids) or list(ids))
    found = {n: Finding(n, n, "test", "same") for n in ("rows", "months", "x")}
    assert flow.adopt_checked(found) == ["rows"]
    assert flow.adopt_checked(list(found)) == ["rows"]
    assert got == [{"rows": found["rows"]}, ["rows"]]
