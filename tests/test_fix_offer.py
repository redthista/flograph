"""A step that stopped says why where people look, and offers the step that
puts it right: a button in the Inspector, a link in the Log, a line in the
step's menu. One click, one undo, and nothing runs by itself.

By hand: North sells 1,234.50 and 280, South 190 and 95. That is 1514.5 and
285, and 1799.5 together. In tons, 19,910 and 978, 5 and 7 are 20900, or
1009.91 where the comma is a decimal comma.
"""
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QMenu

from flograph.core import Frame, NodeStatus, Page, Tile
from flograph.engine.cache import OutputCache
from flograph.ui import mainwindow as mw
from flograph.ui.commands import SetFrameCollapsedCommand
from tests.conftest import make_node
from tests.test_drop_splice_replace import snap

CONVERT = "flograph.transform.convert_types"
OFFER = "Put Convert Types in front"
#: a column that can be read two ways: what each button says, and the total
WAYS = [("Read 19,910 as 19910", 20900), ("Read 19,910 as 19.91", 1009.91)]

SALES = '''
NODE = {"label": "Sales", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("table", "dataframe")]}
def run(ctx):
    import pandas as pd
    return pd.DataFrame({"region": ["N", "N", "S", "S"],
                         "revenue": ["1,234.50", "280", "190", "95"],
                         "cost": ["1,000", "200", "100", "50"],
                         "tons": ["19,910", "978", "5", "7"],
                         "Net, GBP": ["234.50", "80", "90", "45"]})
'''

ADDS = '''
NODE = {"label": "Add Up", "category": "Test", "version": "1.0",
        "inputs": [("table", "dataframe"), ("other", "any", {"optional": True})],
        "outputs": [("total", "number")]}
PARAMS = [{"name": "column", "type": "string", "default": "revenue"},
          {"name": "fix", "type": "bool", "default": True},
          {"name": "or", "type": "string", "default": ""}]
class NotNumbers(ValueError):
    plain = True
def run(ctx, table, other=None):
    from flograph.core.headings import join
    column = ctx.params["column"]
    if table[column].dtype.kind != "f":
        exc = NotNumbers(f"'{column}' is text, not numbers.")
        if ctx.params["fix"]:
            exc.fix = {"port": None if other is None else "table",
                       "type_id": "flograph.transform.convert_types",
                       "params": {"columns": join([column]), "to": "float",
                                  "thousands": ","},
                       "label": "Put Convert Types in front"}
        if ctx.params["or"]:
            exc.fix["label"] = "Read 19,910 as 19910"
            exc.fix["or"] = eval(ctx.params["or"])
            exc.args = (f"{exc} There is a button for each.",)
            exc.by_hand = f"'{column}' is text. Put it in yourself."
        raise exc
    return float(table[column].sum())
'''


OTHER = {"type_id": CONVERT, "label": WAYS[1][0],
         "params": {"columns": "tons", "to": "float", "decimal": ","}}


@pytest.fixture
def flow(qtbot, registry):
    """Sales read by Add Up, in a window, before the first run."""
    window = mw.MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    window.resize(1200, 800)
    window.show()
    sales, adds = make_node(SALES, "test.sales"), make_node(ADDS, "test.adds")
    sales.id, adds.id, adds.pos = "sales", "adds", (400.0, 60.0)
    window.graph.add_node(sales)
    window.graph.add_node(adds)
    window.graph.connect("sales", "table", "adds", "table")
    return window


def run(qtbot, window):
    with qtbot.waitSignal(window.engine.run_finished, timeout=10_000):
        window.engine.run_all()


def total(window):
    return window.engine.cache.outputs_for("adds")["total"]


def select(window, node_id):
    window.scene.clearSelection()
    window.scene.node_items[node_id].setSelected(True)


def converts(window):
    return [n for n in window.graph.nodes.values() if n.type_id == CONVERT]


def click_in_log(window, text):
    """A click on `text` where the Log has it last."""
    log = window.log_console
    window.log_dock.raise_()
    document = log._text.document()
    at = document.find(text, len(document.toPlainText()),
                       document.FindFlag.FindBackward)
    assert not at.isNull()
    at.setPosition(at.selectionStart() + 2)
    log._text.setTextCursor(at)
    pos = log._text.cursorRect(at).center()
    viewport = log._text.viewport()
    for kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
        log.eventFilter(viewport, QMouseEvent(
            kind, QPointF(pos), QPointF(viewport.mapToGlobal(pos)),
            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))


def buttons(window):
    """What the Inspector offers, as {the words on the button: the button}."""
    panel = window.inspector_panel
    return {button.text(): button for button in panel._notice.buttons
            if button.isVisibleTo(panel)}


def in_inspector(window, monkeypatch, offer=OFFER):
    select(window, "adds")
    buttons(window)[offer].click()


def in_log(window, monkeypatch, offer=OFFER):
    click_in_log(window, offer)


def menu_of(window, monkeypatch, pick=""):
    """The titles on Add Up's menu, having chosen `pick`."""
    seen = []

    class Menu(QMenu):
        def exec(self, *_args):
            seen.extend(a.text() for a in self.actions())
            return next((a for a in self.actions() if a.text() == pick), None)
    monkeypatch.setattr(mw, "QMenu", Menu)
    window._show_node_menu("adds", QPoint(0, 0))
    return seen


def in_menu(window, monkeypatch, offer=OFFER):
    seen = menu_of(window, monkeypatch, offer)
    assert offer in seen[seen.index("Bypass") + 1:seen.index("Drop Output")]


class TestWhy:
    def test_the_inspector_says_why_a_step_stopped(self, qtbot, flow):
        """It used to say "Run the graph to see this output"."""
        panel = flow.inspector_panel
        select(flow, "adds")
        assert not panel._notice.isVisibleTo(panel)
        run(qtbot, flow)            # selected while it stops
        assert panel._notice.text() == "'revenue' is text, not numbers."
        assert panel._notice.isVisibleTo(panel)
        assert list(buttons(flow)) == [OFFER]
        assert not panel._tabs.isVisibleTo(panel)
        select(flow, "sales")
        assert not panel._notice.isVisibleTo(panel)
        assert panel._tabs.isVisibleTo(panel)
        select(flow, "adds")        # and picked afterwards
        assert panel._notice.text() == "'revenue' is text, not numbers."

    def test_without_a_fix_there_is_only_the_reason(self, qtbot, flow,
                                                    monkeypatch):
        flow.graph.set_param("adds", "fix", False)
        run(qtbot, flow)
        select(flow, "adds")
        notice = flow.inspector_panel._notice
        assert notice.isVisibleTo(flow.inspector_panel)
        assert not buttons(flow)
        assert OFFER not in flow.log_console._text.toPlainText()
        assert OFFER not in menu_of(flow, monkeypatch)

    def test_no_python_under_a_reason_of_our_own(self, qtbot, flow):
        """It pushed the way out of sight. A fault in a script keeps it."""
        run(qtbot, flow)
        assert "Traceback" not in flow.log_console._text.toPlainText()
        flow.graph.set_param("adds", "column", "nope")
        run(qtbot, flow)
        said = flow.log_console._text.toPlainText()
        assert "KeyError" in said and "Traceback" in said

    def test_a_reason_is_text_not_markup_and_not_endless(self, qtbot, flow):
        flow.graph.set_status("adds", NodeStatus.ERROR,
                              "<b>x</b>\nsecond" + "y" * 5000)
        select(flow, "adds")
        notice = flow.inspector_panel._notice
        said = notice._text.label.text()
        assert said.startswith("&lt;b&gt;x&lt;/b&gt;<br>second")
        assert len(said) < 1000
        assert flow.inspector_panel.minimumSizeHint().height() < 120

    def test_a_step_that_runs_again_is_not_called_stopped(self, qtbot, flow):
        run(qtbot, flow)
        select(flow, "adds")
        panel = flow.inspector_panel
        assert "stopped" in panel._header.text()
        flow.graph.set_status("adds", NodeStatus.RUNNING)
        assert "stopped" not in panel._header.text()
        assert not panel._notice.isVisibleTo(panel)


class TestOneClick:
    @pytest.mark.parametrize("click", [in_inspector, in_log, in_menu])
    def test_one_click_is_one_undo_and_no_run(self, qtbot, flow, monkeypatch,
                                              click):
        run(qtbot, flow)
        before, steps = snap(flow.graph), flow.undo_stack.count()
        runs = []
        flow.engine.run_started.connect(lambda: runs.append(1))
        click(flow, monkeypatch)
        new, = converts(flow)
        assert {k: new.params[k] for k in ("columns", "to", "thousands")} == {
            "columns": "revenue", "to": "float", "thousands": ","}
        assert sorted((c.src_node, c.dst_node)
                      for c in flow.graph.connections.values()) == sorted(
            [("sales", new.id), (new.id, "adds")])
        assert [i.node.id for i in flow.scene.selected_node_items()] == [
            new.id]
        assert flow.status_message() == (
            "Convert Types added in front of Add Up: revenue as float, "
            'Thousands mark ",". Press Run')
        assert not runs and not flow.engine.active
        assert flow.undo_stack.count() == steps + 1
        flow.undo_stack.undo()
        assert snap(flow.graph) == before
        flow.undo_stack.redo()
        run(qtbot, flow)
        assert total(flow) == 1799.5

    def test_the_offer_is_back_after_an_undo(self, qtbot, flow, monkeypatch):
        run(qtbot, flow)
        in_inspector(flow, monkeypatch)
        select(flow, "adds")
        assert not buttons(flow)
        flow.undo_stack.undo()
        assert buttons(flow)

    def test_real_figures(self, qtbot, flow, monkeypatch):
        """Revenue by region over text, which Crosstab refuses."""
        cross = flow.registry.instantiate("flograph.transform.crosstab",
                                          pos=(400.0, 300.0))
        cross.id = "cross"
        cross.params.update(rows="region", cols="region", values="revenue",
                            fill_value="0")
        flow.graph.remove_node("adds")
        flow.graph.add_node(cross)
        flow.graph.connect("sales", "table", "cross", "table")
        run(qtbot, flow)
        assert cross.status is NodeStatus.ERROR
        select(flow, "cross")
        buttons(flow)[OFFER].click()
        run(qtbot, flow)
        table, = flow.engine.cache.outputs_for("cross").values()
        assert [float(table.iloc[i][name])
                for i, name in enumerate("NS")] == [1514.5, 285.0]


class TestTwoWays:
    """19,910 is 19910 or 19.91, and only a person knows which."""

    @pytest.fixture
    def two(self, qtbot, flow):
        flow.graph.set_param("adds", "column", "tons")
        flow.graph.set_param("adds", "or", repr(OTHER))
        run(qtbot, flow)
        select(flow, "adds")
        return flow

    def test_both_are_on_offer(self, two, monkeypatch):
        both = [label for label, _total in WAYS]
        assert list(buttons(two)) == both
        assert [b.toolTip() for b in buttons(two).values()] == [
            f"In front of this step: tons as float, {how}. Undo takes it out "
            f"again." for how in ('Thousands mark ","', 'Decimal mark ","')]
        said = two.log_console._text.toPlainText()
        assert ("'tons' is text, not numbers. There is a button for each. "
                + " or ".join(both)) in said
        seen = menu_of(two, monkeypatch)
        assert seen[seen.index("Bypass") + 1:seen.index("Drop Output")] == both

    @pytest.mark.parametrize("offer, want", WAYS)
    @pytest.mark.parametrize("click", [in_inspector, in_log, in_menu])
    def test_each_does_what_it_says(self, qtbot, two, monkeypatch, click,
                                    offer, want):
        before, steps = snap(two.graph), two.undo_stack.count()
        click(two, monkeypatch, offer)
        assert len(converts(two)) == 1
        assert two.status_message().startswith(
            "Convert Types added in front of Add Up: tons as float, ")
        run(qtbot, two)
        assert total(two) == want
        assert not buttons(two)
        assert two.undo_stack.count() == steps + 1
        two.undo_stack.undo()
        assert snap(two.graph) == before

    @pytest.mark.parametrize("offer, want", WAYS)
    def test_a_total_of_ours_makes_the_same_offer(self, qtbot, flow, offer,
                                                  want):
        card = flow.registry.instantiate("flograph.viz.card")
        flow.graph.add_node(card)
        flow.graph.set_param(card.id, "column", "tons")
        flow.graph.connect("sales", "table", card.id, "table")
        run(qtbot, flow)
        select(flow, card.id)
        assert list(buttons(flow)) == [label for label, _total in WAYS]
        buttons(flow)[offer].click()
        run(qtbot, flow)
        assert flow.engine.cache.outputs_for(card.id)["value"] == want

    def test_a_line_in_the_log_does_no_other_thing_than_it_says(
            self, qtbot, two, monkeypatch):
        """The step has stopped again since, on a column with one way."""
        two.graph.set_param("adds", "or", "")
        two.graph.set_param("adds", "column", "cost")
        run(qtbot, two)
        for offer, _total in WAYS:
            in_log(two, monkeypatch, offer)
            assert not converts(two)
            assert "has changed since then" in two.status_message()
        in_log(two, monkeypatch)
        assert converts(two)[0].params["columns"] == "cost"

    @pytest.mark.parametrize("other", [
        "x", {}, {**OTHER, "params": None}, {**OTHER, "label": " "},
        {**OTHER, "type_id": "nope"}, {**OTHER, "label": WAYS[0][0]},
        {**OTHER, "params": {"columns": ["tons"]}}], ids=str)
    def test_a_second_way_that_is_not_whole(self, qtbot, two, monkeypatch,
                                            other):
        two.graph.set_param("adds", "or", repr(other))
        run(qtbot, two)
        assert list(buttons(two)) == [WAYS[0][0]]
        in_log(two, monkeypatch, WAYS[0][0])
        run(qtbot, two)
        assert total(two) == 20900

    @pytest.mark.parametrize("width, rows", [(200, 2), (700, 1)])
    def test_they_do_not_hold_the_panel_open(self, two, width, rows):
        panel = two.inspector_panel
        assert panel.minimumSizeHint().width() < 200
        panel.setParent(None)
        panel.resize(width, 300)
        panel.show()
        panel.layout().activate()
        first, second = buttons(two).values()
        assert len({first.y(), second.y()}) == rows
        assert panel._notice.rect().contains(second.geometry())


class TestOneStepForAll:
    """A Convert Types set the same that feeds the wire takes the column."""

    @pytest.fixture
    def second(self, qtbot, flow, monkeypatch):
        """revenue put right, and now the net, in a column with a comma."""
        run(qtbot, flow)
        in_inspector(flow, monkeypatch)
        flow.graph.set_param("adds", "column", "Net, GBP")
        run(qtbot, flow)
        return converts(flow)[0]

    def test_the_column_is_added_to_it(self, qtbot, flow, second, monkeypatch):
        steps = flow.undo_stack.count()
        in_inspector(flow, monkeypatch)
        assert converts(flow) == [second]
        assert second.params["columns"] == 'revenue, "Net, GBP"'
        assert flow.status_message() == (
            '"Net, GBP" added to Convert Types, in front of Add Up. '
            "Press Run")
        assert [i.node.id for i in flow.scene.selected_node_items()] == [
            second.id]
        run(qtbot, flow)
        assert total(flow) == 449.5
        assert flow.undo_stack.count() == steps + 1
        flow.undo_stack.undo()
        assert second.params["columns"] == "revenue"

    @pytest.mark.parametrize("other", [
        lambda graph, n: graph.set_param(n, "percent", False),
        lambda graph, n: graph.set_param(n, "on_error", "set missing"),
        lambda graph, n: graph.set_locked(n, True),
        lambda graph, n: graph.set_frozen(n, True),
        lambda graph, n: graph.set_bypassed(n, True),
        lambda graph, n: graph.set_manual(n, True),
    ])
    def test_but_not_to_one_set_otherwise_or_left_out(
            self, qtbot, flow, second, monkeypatch, other):
        other(flow.graph, second.id)
        run(qtbot, flow)
        before = dict(second.params)
        in_inspector(flow, monkeypatch)
        assert len(converts(flow)) == 2
        assert second.params == before

    def test_one_that_has_the_column_but_is_skipped_does_not_count(
            self, qtbot, flow, second, monkeypatch):
        flow.graph.set_param("adds", "column", "revenue")
        flow.graph.set_bypassed(second.id, True)
        run(qtbot, flow)
        assert flow.graph.nodes["adds"].status is NodeStatus.ERROR
        in_inspector(flow, monkeypatch)
        run(qtbot, flow)
        assert total(flow) == 1799.5

    def test_settings_the_new_type_does_not_have_do_not_count(
            self, qtbot, flow, second, monkeypatch):
        flow.graph.set_param(second.id, "case", "upper")    # for text only
        run(qtbot, flow)
        in_inspector(flow, monkeypatch)
        assert converts(flow) == [second]
        assert second.params["columns"] == 'revenue, "Net, GBP"'

    def test_columns_that_are_not_told_apart_by_commas(
            self, qtbot, flow, second, monkeypatch):
        """Net, GBP without quotes is one column to that step. With another
        name behind it, it would be two that are not there."""
        flow.graph.set_param(second.id, "columns", "Net, GBP")
        flow.graph.set_param("adds", "column", "cost")
        run(qtbot, flow)
        in_inspector(flow, monkeypatch)
        assert converts(flow) == [second]
        assert second.params["columns"] == '"Net, GBP", cost'
        run(qtbot, flow)
        assert total(flow) == 1350
        flow.graph.set_param("adds", "column", "Net, GBP")
        run(qtbot, flow)
        assert total(flow) == 449.5

    def test_a_setting_it_cannot_read_is_left_alone(self, flow, second,
                                                    monkeypatch):
        monkeypatch.setattr(flow.scene, "output_cache", OutputCache())
        in_inspector(flow, monkeypatch)
        assert second.params["columns"] == "revenue"
        assert len(converts(flow)) == 2


class TestOnlyWhatThisStepReads:
    """The other steps behind a Convert Types keep their figures."""

    def also(self, flow, source):
        """Add Up of cost, a wire of its own from `source`."""
        other = make_node(ADDS, "test.adds", pos=(400.0, 300.0))
        other.id = "other"
        other.params["column"] = "cost"
        flow.graph.add_node(other)
        flow.graph.connect(source, "table", "other", "table")

    def tile(self, flow, source):
        flow.graph.add_page(Page(id="p", title="Page"))
        flow.graph.add_tile("p", Tile(id="t", node_id=source))

    def twice(self, flow, source):
        flow.graph.connect(source, "table", "adds", "other")

    @pytest.mark.parametrize("uses", [also, tile, twice])
    def test_a_step_that_others_read_is_not_touched(
            self, qtbot, flow, monkeypatch, uses):
        run(qtbot, flow)
        in_inspector(flow, monkeypatch)
        first, = converts(flow)
        flow.graph.set_param(first.id, "columns", "cost")
        uses(self, flow, first.id)
        run(qtbot, flow)
        assert flow.graph.nodes["adds"].status is NodeStatus.ERROR
        in_inspector(flow, monkeypatch)
        assert first.params["columns"] == "cost"
        new, = (n for n in converts(flow) if n is not first)
        assert flow.graph.input_connection("adds", "table").src_node == new.id
        run(qtbot, flow)
        assert total(flow) == 1799.5
        if "other" in flow.graph.nodes:
            assert flow.engine.cache.outputs_for("other")["total"] == 1350

    def test_an_order_wire_reads_nothing(self, qtbot, flow, monkeypatch):
        run(qtbot, flow)
        in_inspector(flow, monkeypatch)
        first, = converts(flow)
        flow.graph.set_param(first.id, "columns", "cost")
        later = make_node(SALES, "test.sales", pos=(400.0, 300.0))
        later.id = "later"
        flow.graph.add_node(later)
        flow.graph.connect(first.id, "flow", "later", "flow")
        run(qtbot, flow)
        in_inspector(flow, monkeypatch)
        assert converts(flow) == [first]


class TestWhatRunsOnlyWhenAsked:
    """A frame that Run leaves out: a fix in there would do nothing."""

    def frame(self, flow, rect, **how):
        flow.graph.add_frame(Frame(id="f", title="Import", rect=rect, **how))

    @pytest.mark.parametrize("how", [{"manual": True}, {"active": False}])
    def test_it_stays_out_of_it(self, qtbot, flow, monkeypatch, how):
        run(qtbot, flow)
        self.frame(flow, (-60.0, -60.0, 400.0, 400.0), **how)
        in_inspector(flow, monkeypatch)
        new, = converts(flow)
        assert flow.engine.run_flags().active(new.id)
        assert not flow.engine.run_flags().manual(new.id)
        if "manual" in how:
            assert flow.status_message().endswith(". Press Run")
            run(qtbot, flow)
            assert total(flow) == 1799.5
        else:                       # Sales is switched off: nothing would run
            assert "Run leaves Add Up out for now" in flow.status_message()

    def test_a_step_that_stands_in_it_is_not_used(self, qtbot, flow,
                                                  monkeypatch):
        run(qtbot, flow)
        in_inspector(flow, monkeypatch)
        first, = converts(flow)
        flow.graph.set_param(first.id, "columns", "cost")
        run(qtbot, flow)
        x, y = first.pos
        self.frame(flow, (x - 20, y - 40, 150.0, 200.0), manual=True)
        assert flow.engine.run_flags().manual(first.id)
        in_inspector(flow, monkeypatch)
        assert first.params["columns"] == "cost" and len(converts(flow)) == 2
        run(qtbot, flow)
        assert total(flow) == 1799.5

    def test_else_it_says_what_to_press(self, qtbot, flow, monkeypatch):
        run(qtbot, flow)
        self.frame(flow, (-60.0, -60.0, 900.0, 400.0), manual=True)
        in_inspector(flow, monkeypatch)
        assert flow.status_message().endswith(
            ". Convert Types and Add Up run only when asked. "
            "Press Run Selected")
        self.run_selected(qtbot, flow)      # both are, so once is enough
        assert total(flow) == 1799.5

    def run_selected(self, qtbot, flow):
        with qtbot.waitSignal(flow.engine.run_finished, timeout=10_000):
            flow.action_run_selected.trigger()

    def test_also_where_only_the_stopped_step_does(self, qtbot, flow,
                                                   monkeypatch):
        """It said "Press Run", which passed the step by."""
        flow.graph.set_manual("adds", True)
        select(flow, "adds")
        self.run_selected(qtbot, flow)
        in_inspector(flow, monkeypatch)
        assert flow.status_message().endswith(
            ". Add Up runs only when asked. Press Run Selected")
        assert {i.node.id for i in flow.scene.selected_node_items()} == {
            "adds", converts(flow)[0].id}
        self.run_selected(qtbot, flow)
        assert total(flow) == 1799.5

    @pytest.mark.parametrize("off", [
        lambda graph: graph.set_active("adds", False),
        lambda graph: graph.set_active("sales", False)])
    def test_not_where_that_would_do_nothing(self, qtbot, flow, monkeypatch,
                                             off):
        run(qtbot, flow)
        select(flow, "adds")
        off(flow.graph)
        buttons(flow)[OFFER].click()
        assert "Press Run" not in flow.status_message()
        assert "Run leaves Add Up out for now" in flow.status_message()


def other_file(graph):
    other = make_node(SALES, "test.sales", pos=(0.0, 300.0))
    graph.add_node(other)
    graph.disconnect(graph.input_connection("adds", "table").id)
    graph.connect(other.id, "table", "adds", "table")


class TestNotOffered:
    @pytest.mark.parametrize("change", [
        lambda graph: graph.set_locked("adds", True),
        lambda graph: graph.disconnect(
            graph.input_connection("adds", "table").id),
        lambda graph: graph.set_status("adds", NodeStatus.DONE),
        lambda graph: graph.set_status("adds", NodeStatus.ERROR, "other"),
        lambda graph: graph.set_param("adds", "column", "cost"),
        other_file,
        lambda graph: graph.mark_dirty("sales"),    # another file, or setting
        lambda graph: graph.set_date_order(
            "day" if graph.date_order == "month" else "month"),
    ], ids=["locked", "no wire", "done", "another reason", "another column",
            "another table", "another file", "another order"])
    def test_what_no_longer_holds(self, qtbot, flow, monkeypatch, change):
        run(qtbot, flow)
        select(flow, "adds")
        change(flow.graph)
        before = snap(flow.graph)
        assert not buttons(flow)
        assert OFFER not in menu_of(flow, monkeypatch)
        in_log(flow, monkeypatch)       # the line is still there
        assert snap(flow.graph) == before
        assert "Press Run to see where it stands" in flow.status_message()

    def test_it_holds_again_once_the_setting_is_put_back(self, qtbot, flow):
        run(qtbot, flow)
        select(flow, "adds")
        flow.graph.set_param("adds", "column", "cost")
        assert not buttons(flow)
        flow.graph.set_param("adds", "column", "revenue")
        flow.graph.move_node("adds", (420.0, 60.0))
        assert buttons(flow)

    def test_not_for_what_changed_while_it_ran(self, qtbot, flow):
        flow.engine.node_started.connect(
            lambda node_id, *_: node_id == "adds"
            and flow.graph.set_param("adds", "column", "cost"))
        run(qtbot, flow)
        assert "'revenue' is text" in flow.graph.nodes["adds"].status_message
        assert not flow._fixes_for("adds")

    def test_a_locked_step_gets_no_link_in_the_log(self, qtbot, flow):
        flow.graph.set_locked("adds", True)
        run(qtbot, flow)
        assert OFFER not in flow.log_console._text.toPlainText()

    def test_without_a_button_it_says_what_to_do_by_hand(self, qtbot, flow):
        """A locked step said "There is a button", and there was none."""
        flow.graph.set_param("adds", "or", repr(OTHER))
        flow.graph.set_param("adds", "column", "tons")
        flow.graph.set_locked("adds", True)
        panel, item = flow.inspector_panel, flow.scene.node_items["adds"]
        flow.editor_panel.set_node("adds")
        said = []
        flow.engine.node_failed.connect(
            lambda *_: said.append(flow.status_message()))
        run(qtbot, flow)
        select(flow, "adds")
        by_hand, button = "Put it in yourself.", "There is a button for each"
        for shown in (*said, panel._notice.text(),
                      flow.log_console._text.toPlainText()):
            assert by_hand in shown and "once you unlock it" in shown
            assert button not in shown

        flow.graph.set_locked("adds", False)
        select(flow, "adds")
        item._refresh_tooltip()
        assert button in panel._notice.text() and len(buttons(flow)) == 2
        assert button in item.toolTip()
        buttons(flow)[WAYS[0][0]].click()
        select(flow, "adds")
        item._refresh_tooltip()
        for shown in (panel._notice.text(), item.toolTip()):
            assert by_hand in shown and "run it again" in shown
            assert button not in shown

    def test_a_step_deleted_while_it_ran(self, qtbot, flow):
        flow.engine.node_started.connect(
            lambda node_id, *_: node_id == "adds"
            and flow.graph.remove_node("adds"))
        run(qtbot, flow)
        assert flow._why_stopped("adds") == ""

    def test_not_twice(self, qtbot, flow, monkeypatch):
        run(qtbot, flow)
        in_log(flow, monkeypatch)
        in_log(flow, monkeypatch)
        assert len(converts(flow)) == 1

    def test_not_in_the_next_flow(self, qtbot, flow):
        run(qtbot, flow)
        flow._replace_graph(type(flow.graph)())
        assert flow._errors == {}

    def test_not_for_several_steps_at_once(self, qtbot, flow, monkeypatch):
        run(qtbot, flow)
        for item in flow.scene.node_items.values():
            item.setSelected(True)
        assert OFFER not in menu_of(flow, monkeypatch)


class TestWhereItGoes:
    def rect(self, flow, node_id):
        item = flow.scene.node_items[node_id]
        return item.mapRectToScene(item.childrenBoundingRect()
                                   | item.boundingRect())

    @pytest.mark.parametrize("adds_at", [(400.0, 60.0), (110.0, 0.0),
                                         (-300.0, 0.0)])
    @pytest.mark.parametrize("between", [False, True])
    def test_it_covers_no_other_step(self, qtbot, flow, monkeypatch, adds_at,
                                     between):
        flow.graph.move_node("adds", adds_at)
        if between:
            other = make_node(SALES, "test.sales", pos=(200.0, 60.0))
            flow.graph.add_node(other)
        run(qtbot, flow)
        in_inspector(flow, monkeypatch)
        new, = converts(flow)
        assert not [n for n in flow.graph.nodes if n != new.id
                    and self.rect(flow, n).intersects(self.rect(flow, new.id))]
        view = flow.view
        assert view.mapToScene(view.viewport().rect()).boundingRect().contains(
            flow.scene.node_items[new.id].sceneBoundingRect())

    def test_a_folded_frame_opens_with_it(self, qtbot, flow, monkeypatch):
        flow.graph.add_frame(Frame(id="f", title="Sums",
                                   rect=(-60.0, -60.0, 600.0, 300.0)))
        flow.undo_stack.push(SetFrameCollapsedCommand(
            flow.graph, "f", True, members=("sales", "adds"),
            collapsed_size=(60.0, 60.0)))
        run(qtbot, flow)
        before = snap(flow.graph)
        in_log(flow, monkeypatch)
        new, = converts(flow)
        assert not flow.graph.frames["f"].collapsed
        assert flow.scene.node_items[new.id].isVisible()
        flow.undo_stack.undo()
        assert snap(flow.graph) == before

    def test_the_pin_of_a_box_leads_to_it(self, qtbot, flow, monkeypatch):
        """The box of a model canvas kept a pin for the input of the stopped
        step, with nothing in it, beside a new one for the wire."""
        flow.graph.add_frame(Frame(id="f", title="Totals",
                                   rect=(360.0, 0.0, 400.0, 300.0)))
        flow._frame_to_canvas("f")
        flow.page_bar.select_page(None)
        run(qtbot, flow)
        frame, before = flow.graph.frames["f"], snap(flow.graph)
        ports, size = frame.ports, frame.rect[2:]

        def pins():
            return sorted((p.node_id, p.label_text())
                          for p in flow.scene._frame_pins.values()
                          if p.isVisible())
        assert pins() == [("adds", "table")]
        in_log(flow, monkeypatch)
        new, = converts(flow)
        assert new.canvas == frame.own_canvas
        assert [(p.name, p.node_id, p.port) for p in frame.ports] == [
            (p.name, new.id if p.side == "input" else p.node_id, p.port)
            for p in ports]
        flow.page_bar.select_page(None)
        assert pins() == [(new.id, "table")] and frame.rect[2:] == size
        run(qtbot, flow)
        assert total(flow) == 1799.5
        flow.undo_stack.undo()
        assert frame.ports == ports and pins() == [("adds", "table")]
        assert snap(flow.graph) == before
        flow.undo_stack.redo()
        assert pins() == [(converts(flow)[0].id, "table")]

    def test_a_pin_is_left_alone_where_the_wire_comes_from_inside(
            self, qtbot, flow, monkeypatch):
        flow.graph.add_frame(Frame(id="f", title="All",
                                   rect=(-60.0, -60.0, 900.0, 400.0)))
        flow._frame_to_canvas("f")
        ports = flow.graph.frames["f"].ports
        run(qtbot, flow)
        in_log(flow, monkeypatch)
        assert flow.graph.frames["f"].ports == ports

    def test_it_goes_on_the_canvas_of_the_step(self, qtbot, flow, monkeypatch):
        run(qtbot, flow)
        flow._add_page()
        in_log(flow, monkeypatch)
        new, = converts(flow)
        assert new.canvas == flow.graph.nodes["adds"].canvas
        assert flow.page_bar.current_page_id() is None
