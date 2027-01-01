"""What the window shows of a step that worked and left something out: a
triangle for its light, the reason in its tooltip and above the Inspector's
table, a mark of its own in the Log, and a word at the end of the run."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter

from flograph.core import Frame, NodeStatus
from flograph.ui import mainwindow as mw
from flograph.ui import theme
from flograph.ui.canvas import frame_item
from flograph.ui.canvas.node_item import LOST_SHOWN, paint_status_led
from flograph.ui.commands import SetFrameCollapsedCommand
from tests.conftest import make_node

READS = '''
NODE = {"label": "Reads", "category": "Test", "version": "1.0",
        "inputs": [("after", "any", {"optional": True})],
        "outputs": [("table", "dataframe")]}
PARAMS = [{"name": "bad", "type": "int", "default": 1},
          {"name": "stop", "type": "bool", "default": False}]
def run(ctx, after=None):
    import pandas as pd
    if ctx.params["stop"]:
        raise ValueError("no")
    for i in range(ctx.params["bad"]):
        ctx.lost(f"Column {i}: 2 cells <n/a> were left blank")
    return pd.DataFrame({"n": [1, 2]})
'''


@pytest.fixture
def flow(qtbot, registry):
    """One step that leaves a line out, one after it that leaves out none."""
    window = mw.MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    for i, name in enumerate(("lossy", "whole")):
        node = make_node(READS, "test.reads", pos=(200.0 * i, 0.0))
        node.id = node.label_override = name
        window.graph.add_node(node)
    window.graph.connect("lossy", "table", "whole", "after")
    window.graph.set_param("whole", "bad", 0)
    return window


def run(qtbot, window):
    with qtbot.waitSignal(window.engine.run_finished, timeout=10_000):
        window.engine.run_all()


def light(**how):
    """A light drawn ten times its size, as the pixels that are not bare."""
    image = QImage(200, 200, QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    paint_status_led(painter, 100, 100, radius=50, behind=QColor("#123456"),
                     **{"status": NodeStatus.DONE, "progress": 0.0,
                        "pulse": 0.0, "stale": False, **how})
    painter.end()
    return image


def painted(image, x, y):
    return image.pixelColor(x, y).alpha() > 0


class TestTheLight:
    def test_the_shape_says_it(self):
        """So it reads in grey too: a square has its upper corners, and a
        triangle has none but stands wider and higher."""
        square, triangle = light(), light(lost=True)
        assert painted(square, 60, 60) and painted(square, 140, 60)
        assert not painted(triangle, 60, 60) and not painted(triangle, 140, 60)
        assert painted(triangle, 100, 42) and not painted(square, 100, 42)
        assert painted(triangle, 42, 148)
        amber = QColor(theme.status_color(NodeStatus.QUEUED))
        assert triangle.pixelColor(75, 130) == amber
        assert triangle.pixelColor(100, 90) != amber        # the "!"

    def test_it_is_hollow_when_out_of_date(self):
        hollow = light(lost=True, stale=True)
        assert not painted(hollow, 75, 130)
        assert painted(hollow, 100, 38) and painted(hollow, 100, 90)

    @pytest.mark.parametrize("status", [
        s for s in NodeStatus if s is not NodeStatus.DONE])
    def test_any_other_state_keeps_its_own(self, status):
        assert light(status=status, lost=True) == light(status=status)


class TestOnTheCanvas:
    def test_the_minimap_marks_a_loss_until_it_is_cleared(self, qtbot, flow):
        from flograph.ui.canvas.minimap import _node_brush, _node_pen

        run(qtbot, flow)
        lossy = flow.scene.node_items["lossy"]
        whole = flow.scene.node_items["whole"]
        amber = theme.status_color(NodeStatus.QUEUED)
        assert _node_brush(lossy) == amber != _node_brush(whole)

        minimap = flow.view.minimap
        minimap._snapshot()
        flow.graph.set_lost("lossy", ())
        assert minimap._stale
        assert _node_brush(lossy) == _node_brush(whole)

        flow.graph.set_lost("lossy", ("One row missing",))
        flow.engine.refresh(["lossy"])
        assert _node_brush(lossy) != amber
        assert _node_pen(lossy).color() == amber

    def test_the_tooltip_has_the_lines(self, qtbot, flow):
        item = flow.scene.node_items["lossy"]
        assert not item.toolTip()
        run(qtbot, flow)
        assert "This result leaves something out:" in item.toolTip()
        assert "Column 0: 2 cells &lt;n/a&gt; were left blank" in (
            item.toolTip())
        assert not flow.scene.node_items["whole"].toolTip()
        flow.graph.set_frozen("lossy", True)
        assert "Frozen" in item.toolTip() and "Column 0" in item.toolTip()
        flow.graph.set_frozen("lossy", False)
        flow.graph.set_param("lossy", "bad", 0)
        run(qtbot, flow)
        assert not item.toolTip()

    def test_a_long_list_is_cut_short(self, qtbot, flow):
        flow.graph.set_param("lossy", "bad", LOST_SHOWN + 3)
        run(qtbot, flow)
        tip = flow.scene.node_items["lossy"].toolTip()
        assert tip.count("Column") == LOST_SHOWN
        assert "and 3 more, in the Inspector" in tip

    def test_a_folded_frame_shows_it(self, qtbot, flow, monkeypatch):
        flow.graph.add_frame(Frame(id="f", title="Clean",
                                   rect=(-60.0, -60.0, 500.0, 300.0)))
        flow.undo_stack.push(SetFrameCollapsedCommand(
            flow.graph, "f", True, members=("lossy", "whole"),
            collapsed_size=(60.0, 60.0)))
        box = flow.scene.frame_items["f"]
        lights = []
        monkeypatch.setattr(
            frame_item, "paint_status_led",
            lambda *_args, lost=False, **_how: lights.append(lost))

        def drawn():
            lights.clear()
            image = QImage(300, 300, QImage.Format_ARGB32)
            painter = QPainter(image)
            box.paint(painter, None)
            painter.end()
            return lights
        assert drawn() == [False, False, False]
        run(qtbot, flow)
        # a light for each step, and the frame's own
        assert sorted(drawn()) == [False, True, True] and lights[-1]
        assert "2 of 2 done" in box.toolTip()
        assert "1 step left something out" in box.toolTip()
        flow.graph.set_param("lossy", "bad", 0)
        run(qtbot, flow)
        assert "left something out" not in box.toolTip()


class TestInTheInspector:
    def test_the_lines_stand_above_the_table(self, qtbot, flow):
        panel, notice = flow.inspector_panel, flow.inspector_panel._notice
        flow.scene.node_items["lossy"].setSelected(True)
        assert not notice.isVisibleTo(panel)
        run(qtbot, flow)                # selected while it runs
        assert notice.text() == "Column 0: 2 cells <n/a> were left blank"
        assert notice.isVisibleTo(panel) and panel._tabs.isVisibleTo(panel)
        assert not notice.button.isVisibleTo(panel)
        layout = panel.layout()
        assert layout.indexOf(notice) < layout.indexOf(panel._tabs)
        flow.scene.clearSelection()
        assert not notice.isVisibleTo(panel)
        flow.scene.node_items["whole"].setSelected(True)
        assert not notice.isVisibleTo(panel)

    def test_a_long_list_opens_with_a_click(self, qtbot, flow):
        flow.graph.set_param("lossy", "bad", 8)
        run(qtbot, flow)
        flow.scene.node_items["lossy"].setSelected(True)
        label = flow.inspector_panel._notice._text.label
        assert label.text().count("Column") == 3
        assert "and 5 more" in label.text()
        label.linkActivated.emit("more")
        assert label.text().count("Column") == 8
        assert "more" not in label.text()

    def test_it_goes_with_the_result(self, qtbot, flow):
        run(qtbot, flow)
        flow.scene.node_items["lossy"].setSelected(True)
        panel = flow.inspector_panel
        flow.graph.set_frozen("lossy", True)
        flow.graph.mark_dirty("lossy")
        assert panel._notice.isVisibleTo(panel)
        assert panel._notice._mark.hollow       # the old result, still shown
        flow.graph.set_frozen("lossy", False)
        flow.graph.mark_dirty("lossy")
        assert not panel._notice.isVisibleTo(panel)


@pytest.mark.parametrize("reset", ["_reset_caches",
                                   "_reset_caches_for_selection"])
@pytest.mark.parametrize("frozen", [False, True])
def test_it_goes_when_the_result_is_thrown_away(qtbot, flow, reset, frozen):
    run(qtbot, flow)
    item, panel = flow.scene.node_items["lossy"], flow.inspector_panel
    item.setSelected(True)
    if frozen:
        flow.graph.set_frozen("lossy", True)
    assert panel._notice.isVisibleTo(panel)
    getattr(flow, reset)()
    assert not flow.engine.cache.has("lossy")
    assert flow.graph.nodes["lossy"].lost == ()
    assert "leaves something out" not in item.toolTip()
    assert not panel._notice.isVisibleTo(panel)


def test_the_log_marks_its_line(qtbot, flow):
    run(qtbot, flow)
    line, = [line for line in flow.log_console._text.toPlainText().splitlines()
             if "Column 0" in line]
    assert "\u25b2 [lossy] Column 0: 2 cells <n/a> were left blank" in line


@pytest.mark.parametrize("bad, stop, said", [
    ((0, 0), False, "Run finished"),
    ((1, 0), False, "Run finished, 1 step left something out"),
    ((1, 2), False, "Run finished, 2 steps left something out"),
    ((1, 0), True,
     "Run finished with errors: 1 step stopped, 1 step left something out · "
     "F8 goes through what stopped"),
])
def test_the_end_of_a_run_says_it(qtbot, flow, bad, stop, said):
    for name, n in zip(("lossy", "whole"), bad):
        flow.graph.set_param(name, "bad", n)
    flow.graph.set_param("whole", "stop", stop)
    run(qtbot, flow)
    assert flow.status_message() == said


def test_only_what_ran_is_counted(qtbot, flow):
    run(qtbot, flow)
    flow.graph.set_param("whole", "bad", 0)
    flow.graph.mark_dirty("whole")
    run(qtbot, flow)
    assert flow.status_message() == "Run finished"
