"""Every step that stopped, and every step that waits for one, says why: in
the Inspector, on its card, in its tooltip and in the Code tab. F8 goes from
one to the next, and the line that ends a run counts them."""
from __future__ import annotations

import random
import re

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QKeySequence, QPainter
from PySide6.QtTest import QTest

from flograph.core import (Frame, Graph, NodeStatus, Page, app_facts,
                           serialization)
from flograph.core.table_format import contrast_ratio
from flograph.engine.cache import OutputCache
from flograph.engine.errors import NodeError
from flograph.engine.scheduler import RunFlags, build_plan
from flograph.ui import mainwindow as mw
from flograph.ui import theme, themes
from flograph.ui.canvas.node_item import paint_status_led
from flograph.ui.commands import (RemoveSelectionCommand, SetCodeCommand,
                                  SetFrameCollapsedCommand)
from flograph.ui.inspector.inspector_dock import idle_text
from flograph.ui.stopped import STOPPED, matter, stopped, stopped_step, waiting
from tests.conftest import make_node

STEP = '''
NODE = {"label": "Step", "category": "Test", "version": "1.0",
        "inputs": [("table", "dataframe", {"optional": True})],
        "outputs": [("table", "dataframe")]}
PARAMS = [{"name": "stop", "type": "bool", "default": False},
          {"name": "lose", "type": "bool", "default": False}]
def run(ctx, table=None):
    import pandas as pd
    if ctx.params["lose"]:
        ctx.lost("1 row was left out")
    if ctx.params["stop"]:
        raise ValueError("The month is <missing>")
    return {"table": pd.DataFrame({"region": ["N", "S"], "sold": [3, 4]})}
'''


@pytest.fixture
def window(qtbot, registry):
    window = mw.MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    return window


def add(window, name, above=(), source=STEP, type_id="test.step", at=None,
        **params):
    """A step of that name and id, below the one named `above`."""
    node = make_node(source, type_id)
    node.id = name.lower().replace(" ", "-")
    node.pos = at or (0.0, 100.0 * len(window.graph.nodes))
    window.graph.add_node(node)
    window.graph.set_label(node.id, name)
    for param, value in params.items():
        window.graph.set_param(node.id, param, value)
    if above:
        window.graph.connect(above, "table", node.id, "table")
    return node


@pytest.fixture
def flow(window):
    """Sales, which stops, with Sorted and then Chart below it, and Beside,
    which is fine."""
    add(window, "Sales", stop=True)
    add(window, "Sorted", "sales")
    add(window, "Chart", "sorted")
    add(window, "Beside")
    return window


@pytest.fixture
def file(window, tmp_path):
    """Sales read from a file, Sorted below it, which leaves something out.
    Emptying the file stops Sales, and what was made of it so far is kept."""
    path = tmp_path / "sales.csv"
    path.write_text("region,sold\nN,3\n")
    sales = window.registry.instantiate("flograph.io.read_csv")
    sales.id = "sales"
    window.graph.add_node(sales)
    window.graph.set_label("sales", "Sales")
    window.graph.set_param("sales", "path", str(path))
    add(window, "Sorted", "sales", lose=True)
    return path


def run(qtbot, window, *names):
    with qtbot.waitSignal(window.engine.run_finished, timeout=20_000):
        if names:
            window.engine.run_to(*names)
        else:
            window.engine.run_all()


def select(window, *names):
    window.scene.clearSelection()
    for name in names:
        window.scene.node_items[name].setSelected(True)


def settle(window):
    """What is told a moment later, told now."""
    if window.stopped_steps._timer.isActive():
        window.stopped_steps.look()


def notice(window):
    panel = window.inspector_panel._notice
    return panel.text() if not panel.isHidden() else None


def html(window):
    return window.inspector_panel._notice._text.label.text()


def header(window):
    return window.inspector_panel._header.text()


def idle(window):
    panel = window.inspector_panel
    assert not panel._idle.isHidden()
    text = re.sub("<[^>]+>", "", panel._idle.label.text().replace("<br>", "\n"))
    return text.replace("&lt;", "<").replace("&gt;", ">").splitlines()


# ------------------------------------------------- which steps, and for which

def test_what_waits_is_what_every_step_names_for_itself():
    """`waiting` looks at the whole flow once, `stopped_step` at one step."""
    for seed in range(60):
        pick = random.Random(seed)
        graph, nodes = Graph(), []
        for _ in range(24):
            node = make_node(STEP, "test.step")
            graph.add_node(node)
            for above in pick.sample(nodes, min(len(nodes), pick.randint(0, 2))):
                graph.connect(above.id, "flow", node.id, "flow")
            nodes.append(node)
            node.dirty, node.frozen = pick.random() < .8, pick.random() < .15
            if pick.random() < .2:
                node.status, node.dirty = NodeStatus.ERROR, True
                node.status_message = pick.choice(["no", "cancelled"])
        waits = waiting(graph)

        def away(node, step):
            near, seen = {node.id}, 0
            while step.id not in near:
                near = {a for n in near for a in graph.predecessors(n)
                        if graph.nodes[a].dirty and not graph.nodes[a].frozen}
                seen += 1
            return seen
        for node in nodes:
            if stopped(node) or not node.dirty or node.frozen:
                assert node.id not in waits
                continue
            step = stopped_step(graph, node)
            assert (step is None) == (node.id not in waits)
            # of two that are equally near, either will do
            assert step is None or away(node, step) == away(
                node, waits[node.id])


def test_a_step_waits_only_for_what_would_let_it_run():
    """Put right all that stopped and press Run: the steps that were said to
    wait for one of those run, and those that were told of another don't."""
    told = {True: 0, False: 0}
    for seed in range(300):
        pick = random.Random(seed)
        graph, nodes, cache = Graph(), [], OutputCache()
        for _ in range(12):
            node = make_node(STEP, "test.step")
            graph.add_node(node)
            for above in pick.sample(nodes, min(len(nodes), pick.randint(0, 2))):
                graph.connect(above.id, "flow", node.id, "flow")
            nodes.append(node)
        for node in nodes:
            node.dirty = pick.random() < .8
            state = pick.choice(["", "", "", "off", "asked", "frozen", "new",
                                 "bypassed"])
            node.active, node.manual = state != "off", state == "asked"
            node.frozen, node.bypassed = state == "frozen", state == "bypassed"
            if state == "new":
                graph.proposed_new.add(node.id)
            if pick.random() < .3:
                node.status, node.dirty = NodeStatus.ERROR, True
                node.status_message = "no"
            elif not node.dirty or node.frozen or pick.random() < .3:
                cache.set(node.id, {"table": 1}, 0.0)
        state = app_facts.AppState(run_flags=lambda: RunFlags(graph),
                                   has_result=cache.has)
        app_facts.set_provider(graph, lambda: state)
        waits = {node_id: matter(graph, step) == STOPPED
                 for node_id, step in waiting(graph).items()}
        for node in nodes:
            step = stopped_step(graph, node)
            if node.dirty and not node.frozen and not stopped(node):
                assert (step is not None) == (node.id in waits)
                assert step is None or \
                    (matter(graph, step) == STOPPED) == waits[node.id]
        for node in filter(stopped, nodes):
            node.status = NodeStatus.IDLE
            if node.manual and node.active:     # mended by asking for it
                cache.set(node.id, {"table": 1}, 0.0)
                node.dirty = False
        plan = build_plan(graph, list(graph.nodes), cache, asked=())
        for node_id, runs in waits.items():
            assert (node_id in plan) == runs, seed
            told[runs] += 1
    assert min(told.values()) > 100


def test_one_the_user_stopped_is_none_of_them(flow):
    graph, cancelled = flow.graph, NodeError("sales", "cancelled",
                                             "NodeCancelled", "")
    said = NodeError("sales", "cancelled", "ValueError", "")
    for error, counts in ((None, False), (cancelled, False), (said, True)):
        graph.set_status("sales", NodeStatus.ERROR, "cancelled", error)
        assert stopped(graph.nodes["sales"]) is counts
        assert (stopped_step(graph, graph.nodes["chart"]) is None) \
            is not counts
        assert set(waiting(graph)) == ({"sorted", "chart"} if counts else set())
    graph.set_status("sales", NodeStatus.ERROR, "cancelled", cancelled)
    flow.stopped_steps.go_next()
    assert flow.status_message() == "No step has stopped"


# --------------------------------------------------------------- the Inspector

def test_a_step_that_never_ran_names_the_one_it_waits_for(qtbot, flow):
    select(flow, "chart")
    assert header(flow) == "Chart — not computed yet" and notice(flow) is None
    run(qtbot, flow)            # nothing happens to Chart itself in it
    assert header(flow) == "Chart — not run"
    assert notice(flow) == "Not run. It waits for Sales, which stopped."
    mark = flow.inspector_panel._notice._mark
    assert mark.waits and not mark.failed
    assert flow.inspector_panel._tabs.isHidden()
    # its name leads there
    flow.inspector_panel._notice._text.label.linkActivated.emit("node:sales")
    assert flow.scene.node_items["sales"].isSelected()
    assert header(flow) == "Sales — stopped"
    assert notice(flow) == "The month is <missing>"
    assert "&lt;missing&gt;" in html(flow)


def test_it_no_longer_does_once_that_one_works(qtbot, flow):
    run(qtbot, flow)
    select(flow, "chart")
    flow.graph.set_param("sales", "stop", False)
    assert notice(flow) is not None         # nobody has looked since
    run(qtbot, flow)
    assert notice(flow) is None and header(flow).startswith("Chart · table")


def test_an_older_result_is_shown_and_called_one(qtbot, window, file):
    run(qtbot, window)
    select(window, "sorted")
    page = window.inspector_panel._tabs.widget(0)
    stale = window.inspector_panel._stale
    file.write_bytes(b"")
    run(qtbot, window)
    assert notice(window).splitlines() == [
        "Out of date: this is the last result it had. It waits for Sales, "
        "which stopped.", "1 row was left out"]
    # another run would do nothing for it, nor for the one that stopped
    assert not stale.isHidden() and stale.text() == "STALE"
    # whoever reads it keeps his place
    assert window.inspector_panel._tabs.widget(0) is page
    assert "Out of date: “Sales” stopped" in \
        window.scene.node_items["sorted"].toolTip()
    select(window, "sales")
    assert notice(window).startswith("There is nothing to read in the file.")
    # one that waits for nothing any more only asks to be run
    select(window, "sorted")
    window.graph.set_status("sales", NodeStatus.IDLE)
    settle(window)
    assert not stale.isHidden() and stale.text() == "STALE — re-run to refresh"
    assert notice(window) == "1 row was left out"


def frame_around(window, name, **flags):
    x, y = window.graph.nodes[name].pos
    window.graph.add_frame(Frame(id="frame", title="Frame",
                                 rect=(x - 40, y - 40, 400.0, 99.0)))
    for flag, value in flags.items():
        window.graph.set_frame_run_flag("frame", flag, value)


@pytest.mark.parametrize("change, back, why", [
    (lambda flow: flow.graph.set_active("sorted", False),
     lambda flow: flow.graph.set_active("sorted", True), "is switched off"),
    (lambda flow: frame_around(flow, "sorted", active=False),
     lambda flow: flow.graph.set_frame_run_flag("frame", "active", True),
     "is switched off"),
    (lambda flow: flow.graph.set_manual("sorted", True),
     lambda flow: flow.graph.set_manual("sorted", False),
     "runs only when asked"),
    (lambda flow: frame_around(flow, "sorted", manual=True),
     lambda flow: flow.graph.set_frame_run_flag("frame", "manual", False),
     "runs only when asked"),
    (lambda flow: flow.graph.propose(new=["sorted"]),
     lambda flow: flow.graph.clear_proposed(), "is from Flo and not kept yet"),
], ids=["off", "frame off", "when asked", "frame when asked", "proposed"])
def test_one_that_would_not_run_anyway_waits_for_nothing(
        qtbot, flow, change, back, why):
    change(flow)
    run(qtbot, flow)
    assert flow.status_message().startswith(
        "Run finished with errors: 1 step stopped \u00b7")
    select(flow, "sorted")
    assert notice(flow) == f"Not run. It {why}."
    select(flow, "chart")
    assert notice(flow) == f"Not run. It waits for Sorted, which {why}."
    assert '<a href="node:sorted">Sorted</a>' in html(flow)
    assert flow.scene.node_items["chart"].toolTip() == \
        f"Not run: \u201cSorted\u201d {why}"
    flow.scene.clearSelection()
    assert idle(flow)[2:] == ["\u2715 Sales: The month is <missing>"]
    # and that is so: mended and run, there is still nothing
    flow.graph.set_param("sales", "stop", False)
    run(qtbot, flow)
    assert flow.graph.nodes["chart"].dirty
    # turned back, it waits like any other, and that is noticed at once
    flow.graph.set_param("sales", "stop", True)
    run(qtbot, flow)
    back(flow)
    settle(flow)
    assert idle(flow)[2:] == [
        "\u2715 Sales: The month is <missing>. 2 more wait for it."]
    select(flow, "chart")
    assert notice(flow) == "Not run. It waits for Sales, which stopped."


def test_one_that_runs_only_when_asked_hands_its_older_result_on(
        qtbot, window, file):
    add(window, "Chart", "sorted")
    run(qtbot, window)
    window.graph.set_manual("sorted", True)
    file.write_bytes(b"")
    run(qtbot, window)
    select(window, "sorted")
    assert notice(window).startswith(
        "Out of date: this is the last result it had. It runs only when asked.")
    # a run is all that Chart needs
    window.graph.mark_dirty("chart")
    settle(window)
    select(window, "chart")
    assert notice(window) is None
    run(qtbot, window)
    assert not window.graph.nodes["chart"].dirty


def test_one_switched_off_after_it_stopped_is_left_out(qtbot, three):
    three.graph.set_active("sales", False)
    settle(three)
    three.scene.clearSelection()
    assert [line[2:].split(":")[0] for line in idle(three)[2:]] == [
        "Targets", "Late"]
    assert press(three).startswith("Stopped step 1 of 2: Targets")
    assert press(three) == "Stopped step 2 of 2: Late. F8 goes to the next"
    select(three, "chart")
    assert notice(three) == "Not run. It waits for Sales, which is switched off."
    # the reason is still there for whoever looks at it
    select(three, "sales")
    assert notice(three) == "The month is <missing>"
    for name in ("targets", "late"):
        three.graph.set_active(name, False)
    assert press(three) == "No step has stopped"
    # and it is noticed when one comes back, with no red light in the list
    settle(three)
    three.graph.set_active("sales", True)
    settle(three)
    three.scene.clearSelection()
    assert idle(three)[2:] == [
        "\u2715 Sales: The month is <missing>. 2 more wait for it."]


def test_with_nothing_stopped_nothing_is_said(qtbot, flow):
    """A flow with a step switched off is no flow that went wrong."""
    flow.graph.set_param("sales", "stop", False)
    flow.graph.set_active("sorted", False)
    run(qtbot, flow)
    select(flow, "chart")
    assert notice(flow) is None and header(flow) == "Chart — not computed yet"
    assert flow.scene.stopped_above == {}


def test_a_frozen_step_waits_for_nobody(qtbot, flow):
    flow.graph.set_param("sales", "stop", False)
    run(qtbot, flow)
    flow.graph.set_frozen("sorted", True)
    flow.graph.set_param("sales", "stop", True)
    flow.graph.mark_dirty("chart")
    run(qtbot, flow)
    assert stopped(flow.graph.nodes["sales"])
    for name in ("sorted", "chart"):
        select(flow, name)
        assert notice(flow) is None
    assert set(flow.scene.stopped_above) == {"sales"}


@pytest.mark.parametrize("change", [
    lambda window: window.graph.remove_node("sales"),
    lambda window: window.graph.disconnect(
        window.graph.input_connection("sorted", "table").id),
    lambda window: window.graph.set_status("sales", NodeStatus.IDLE)])
def test_it_goes_with_what_it_waited_for(qtbot, flow, change):
    run(qtbot, flow)
    select(flow, "chart")
    change(flow)
    settle(flow)
    assert notice(flow) is None and header(flow) == "Chart — not computed yet"
    assert "chart" not in flow.scene.stopped_above


def test_a_new_name_is_taken_over(qtbot, flow):
    run(qtbot, flow)
    select(flow, "chart")
    flow.graph.set_label("sales", "Sales & <b>more</b>")
    settle(flow)
    assert notice(flow).startswith("Not run. It waits for Sales & <b>more</b>")
    assert "Sales &amp; &lt;b&gt;more&lt;/b&gt;</a>" in html(flow)
    assert flow.scene.stopped_above["chart"] == (
        "\u201cSales & <b>more</b>\u201d stopped")


# --------------------------------------------------------- the user's own code

def own(window, body, **kwargs):
    """A step whose script the user has changed."""
    node = add(window, "Mine", "sales", **kwargs)
    window.undo_stack.push(SetCodeCommand(window.graph, node.id, STEP.replace(
        '    if ctx.params["lose"]:', f'    {body}\n    if ctx.params["lose"]:'
    )))
    return node


def test_the_line_of_ones_own_code_is_shown(qtbot, flow):
    flow.graph.set_param("sales", "stop", False)
    own(flow, 'table["sould"] < 3')
    add(flow, "Built", "sales", stop=True)
    run(qtbot, flow)
    select(flow, "mine")
    assert "KeyError: 'sould'. The table" in notice(flow)
    assert re.search(r"Line \d+: <code>table\[&quot;sould&quot;\] &lt; 3"
                     r"</code>.*<a href=\"code:mine\">Show in Code</a>",
                     html(flow))
    # a built-in step's script isn't the user's to mend
    select(flow, "built")
    assert "Line" not in html(flow)


def test_the_line_of_a_mistake_at_the_top_is_shown_too(qtbot, flow, tmp_path):
    limit = tmp_path / "limit.txt"
    limit.write_text("2")           # it is read when the code is applied, too
    node = add(flow, "Mine")
    flow.undo_stack.push(SetCodeCommand(
        flow.graph, node.id,
        f"LIMIT = 10 / int(open({str(limit)!r}).read())\n{STEP}"))
    limit.write_text("0")
    run(qtbot, flow, "mine")
    select(flow, "mine")
    assert "ZeroDivisionError" in notice(flow)
    assert "Line 1: <code>LIMIT = 10 / int(open(" in html(flow)
    assert "Show in Code" in html(flow)
    log = flow.log_console._text.toPlainText()
    assert "Traceback" in log and "line 1, in <module>" in log


def test_so_is_one_from_the_users_library(qtbot, window):
    add(window, "Mine", type_id="user.mine", stop=True)
    run(qtbot, window)
    select(window, "mine")
    assert "Line 12: <code>raise ValueError(" in html(window)


def test_show_in_code_leads_to_it(qtbot, flow):
    flow.graph.set_param("sales", "stop", False)
    own(flow, 'table["sould"]')
    run(qtbot, flow)
    select(flow, "mine")
    flow.show()
    flow.log_dock.raise_()
    flow.inspector_panel._notice._text.label.linkActivated.emit("code:mine")
    editor = flow.editor_panel.editor
    line = editor.error_line
    assert editor.toPlainText().splitlines()[line - 1].strip() == \
        'table["sould"]'
    assert editor.textCursor().blockNumber() == line - 1
    assert not editor.visibleRegion().isEmpty()


def test_not_when_the_code_is_another_by_now(qtbot, flow):
    flow.graph.set_param("sales", "stop", False)
    own(flow, 'table["sould"]')
    run(qtbot, flow)
    select(flow, "mine")
    flow.undo_stack.push(SetCodeCommand(
        flow.graph, "mine", "\n\n" + flow.graph.nodes["mine"].source))
    select(flow, "mine")
    assert "KeyError" in notice(flow) and "Line" not in html(flow)
    assert flow.editor_panel.editor.error_line is None
    assert "KeyError" in flow.editor_panel._message.text()
    flow.undo_stack.undo()
    select(flow, "mine")
    assert "Line" in html(flow) and flow.editor_panel.editor.error_line


# ---------------------------------------------------------------- the Code tab

def test_the_code_tab_says_it_however_late_it_is_asked(qtbot, flow):
    run(qtbot, flow)
    panel = flow.editor_panel
    for _ in range(2):
        select(flow, "sales")
        assert panel._message.text() == "The month is <missing>"
        assert panel.editor.error_line == 12
        # what a click copies is the whole of it
        assert panel._copy_text.splitlines()[-1] == \
            "ValueError: The month is <missing>"
        select(flow, "sorted")
        assert not panel._message.text() and panel.editor.error_line is None


def test_edits_that_wait_to_be_applied_have_no_mark(qtbot, flow):
    select(flow, "sales")
    panel = flow.editor_panel
    panel.editor.setPlainText("# mine\n" + STEP)
    run(qtbot, flow)
    assert panel._message.text() == "The month is <missing>"
    assert panel.editor.error_line is None
    select(flow, "sorted")
    select(flow, "sales")
    assert panel.editor.toPlainText().startswith("# mine")
    assert panel._message.text() == "The month is <missing>"
    assert panel.editor.error_line is None


def test_code_from_flo_is_announced_all_the_same(qtbot, flow):
    run(qtbot, flow)
    select(flow, "sorted")
    flow.editor_panel.suggest_code("sales", "# better\n" + STEP)
    select(flow, "sales")
    assert "wrote this code" in flow.editor_panel._message.text()


def test_a_node_in_a_window_of_its_own(qtbot, flow):
    run(qtbot, flow)
    flow.open_node_window("sales", "code")
    panel = flow._node_windows["sales"].editor_panel
    assert panel._message.text() == "The month is <missing>"
    assert panel.editor.error_line == 12
    flow.graph.set_param("sales", "stop", False)
    run(qtbot, flow)
    assert not panel._message.text() and panel.editor.error_line is None
    flow.graph.set_param("sales", "stop", True)
    run(qtbot, flow)
    assert panel.editor.error_line == 12
    flow._node_windows["sales"].close()


# --------------------------------------------------------- the list of them all

def test_with_nothing_selected_all_are_listed(qtbot, flow):
    add(flow, "Targets", stop=True, at=(50.0, -200.0))
    add(flow, "Goal", "targets")
    run(qtbot, flow)
    said = idle(flow)
    assert said[1].endswith("2 nodes failed.") and "Log" not in said[1]
    assert said[2:] == [
        "\u2715 Targets: The month is <missing>. 1 more waits for it.",
        "\u2715 Sales: The month is <missing>. 2 more wait for it."]
    flow.inspector_panel._idle.label.linkActivated.emit("node:targets")
    assert flow.scene.node_items["targets"].isSelected()
    # as things stand, not as they stood when the run ended
    flow.scene.clearSelection()
    flow.graph.remove_node("targets")
    settle(flow)
    assert len(idle(flow)) == 3


def test_one_that_could_not_start_is_counted_as_well(qtbot, window):
    """The run's own record has only those that ran."""
    sort = window.registry.instantiate("flograph.transform.sort")
    sort.id = "sort"
    window.graph.add_node(sort)
    for _ in range(2):
        run(qtbot, window)
        assert "0 nodes in " in idle(window)[1]
        assert idle(window)[1].endswith(", 1 node failed.")
    add(window, "Sales", stop=True)
    run(qtbot, window)
    assert idle(window)[1].endswith(", 2 nodes failed.")
    # what the run was doesn't change with what is done after it
    window.graph.set_active("sort", False)
    settle(window)
    assert idle(window)[1].endswith(", 2 nodes failed.")
    assert len(idle(window)) == 3


def test_a_long_list_and_a_long_reason_are_cut():
    rows = [(f"n{i}", f"S{i}", "word\n  " * 100, 0) for i in range(3)]
    said = idle_text(None, (rows, 7)).split("<br>")
    assert len(said) == 5 and said[-1] == "and 7 more"
    assert said[1].endswith("word word word word\u2026")
    assert len(re.sub("<[^>]+>", "", said[1])) == len("\u2715 S0: ") + 150


def test_only_so_many_are_asked_for_their_reason(qtbot, window):
    for i in range(60):
        add(window, f"S{i}")
        window.graph.set_status(f"s{i}", NodeStatus.ERROR, "no")
    settle(window)
    said = idle(window)
    assert said[1] == "\u2715 S0: no" and said[-1] == "and 10 more"
    assert len(said) == 1 + 50 + 1


def test_a_step_that_cannot_be_opened_is_listed(qtbot, window, tmp_path):
    """Red from the moment the file is opened: nothing has run."""
    for name in ("Odd", "After"):
        node = window.registry.instantiate("flograph.transform.sort")
        node.id = name.lower()
        window.graph.add_node(node)
        window.graph.set_label(node.id, name)
    window.graph.connect("odd", "table", "after", "table")
    data = serialization.graph_to_dict(window.graph)
    for entry in data["graph"]["nodes"]:
        if entry["id"] == "odd":
            entry["code"] = "import no_such_package_at_all\n" + STEP
    loaded = serialization.graph_from_dict(data, window.registry)
    assert loaded.nodes["odd"].status is NodeStatus.ERROR
    window._replace_graph(loaded)
    settle(window)
    said = idle(window)
    assert said[1].startswith("\u2715 Odd: ") and "no_such_package" in said[1]
    assert window.scene.stopped_above["after"] == "\u201cOdd\u201d stopped"


# --------------------------------------------------------------------- F8

def press(window, key=Qt.Key_F8):
    QTest.keyClick(window, key)
    return window.status_message()


def picked(window):
    return [item.node.id for item in window.scene.selected_node_items()]


@pytest.fixture
def three(qtbot, flow):
    """Three that stopped. Down the canvas: Targets, Sales, Late."""
    add(flow, "Late", stop=True, at=(0.0, 900.0))
    add(flow, "Targets", stop=True, at=(50.0, -200.0))
    with qtbot.waitActive(flow):
        flow.show()
    run(qtbot, flow)
    return flow


def test_f8_goes_from_one_to_the_next_and_round(three):
    assert press(three) == "Stopped step 1 of 3: Targets. F8 goes to the next"
    assert picked(three) == ["targets"]
    assert notice(three) == "The month is <missing>"
    assert press(three) == "Stopped step 2 of 3: Sales. F8 goes to the next"
    assert picked(three) == ["sales"]
    press(three)
    assert picked(three) == ["late"]
    press(three)
    assert picked(three) == ["targets"]


def test_a_look_elsewhere_does_not_lose_the_place(three):
    press(three), press(three)
    select(three, "beside")
    press(three)
    assert picked(three) == ["late"]
    # a click on another of them is a place as well
    select(three, "targets")
    press(three)
    assert picked(three) == ["sales"]


def test_a_new_run_starts_with_the_first(qtbot, three):
    press(three), press(three)
    three.scene.clearSelection()
    run(qtbot, three)
    press(three)
    assert picked(three) == ["targets"]


def test_from_any_page(three):
    three.graph.add_page(Page(id="page", title="Page", kind="dashboard"))
    three.page_bar.select_page("page")
    press(three)
    assert three.page_bar.current_page_id() is None
    assert picked(three) == ["targets"]


def test_a_canvas_tab_is_gone_through_before_the_next(three):
    graph = three.graph
    graph.add_page(Page(id="other", title="Other", kind="canvas"))
    graph.set_item_canvas("node", "sales", "other")
    where = []
    for _ in range(3):
        press(three)
        where.append((*picked(three), three.page_bar.current_page_id()))
    assert where == [("targets", None), ("late", None), ("sales", "other")]


def test_one_in_a_folded_frame(three):
    """Only the frame can be selected. The panels show the step, and the next
    F8 goes on from it."""
    three.graph.add_frame(Frame(id="box", title="Box",
                                rect=(-40.0, -40.0, 400.0, 500.0)))
    three.undo_stack.push(SetFrameCollapsedCommand(
        three.graph, "box", True, members=("sales", "sorted"),
        collapsed_size=(60.0, 60.0)))
    press(three)
    said = press(three)
    assert said.startswith("Stopped step 2 of 3: Sales, in this folded frame.")
    assert picked(three) == []
    assert header(three) == "Sales — stopped"
    assert shown_beside(three) == ("sales", "sales")
    press(three)
    assert picked(three) == ["late"]
    assert shown_beside(three) == ("late", "late")


def shown_beside(window):
    return window.params_panel._node_id, window.editor_panel._node_id


def boxed(window, name, folded_in=False):
    """Put a step in a box whose tab is closed."""
    x, y = window.graph.nodes[name].pos
    window.graph.add_frame(Frame(id="box", title="Box",
                                 rect=(x - 40, y - 40, 400.0, 99.0)))
    window._frame_to_canvas("box")
    window._delete_page(window.graph.frames["box"].own_canvas)
    window.page_bar.select_page(None)
    assert window.graph.nodes[name].canvas


def test_one_in_a_box_whose_tab_is_closed(three):
    """F8 only looks: no tab is opened, nothing is there to undo, and so the
    round is the same the next time."""
    boxed(three, "sales")
    undo, pages = three.undo_stack.count(), list(three.graph.pages)
    rounds = [[press(three) for _ in range(3)] for _ in range(2)]
    assert rounds[0] == rounds[1] == [
        "Stopped step 1 of 3: Targets. F8 goes to the next",
        "Stopped step 2 of 3: Sales, in this box. F8 goes to the next",
        "Stopped step 3 of 3: Late. F8 goes to the next"]
    press(three), press(three)
    assert [item.frame.id for item in three.scene.selected_frame_items()] == \
        ["box"]
    assert header(three) == "Sales — stopped"
    assert notice(three) == "The month is <missing>"
    assert shown_beside(three) == ("sales", "sales")
    # nor does the name of a step in the list
    three.scene.clearSelection()
    three.inspector_panel._idle.label.linkActivated.emit("node:sales")
    assert header(three) == "Sales — stopped"
    assert three.undo_stack.count() == undo
    assert list(three.graph.pages) == pages
    # its turn comes where the box is
    three.graph.update_frame("box", rect=(0.0, 2000.0, 160.0, 90.0))
    said = [press(three) for _ in range(3)][-1]
    assert said.startswith("Stopped step 3 of 3: Sales, in this box.")


def test_one_in_a_box_that_is_folded_away_itself(three):
    boxed(three, "sales")
    three.graph.add_frame(Frame(id="outer", title="Outer",
                                rect=(-90.0, -90.0, 700.0, 300.0)))
    three.undo_stack.push(SetFrameCollapsedCommand(
        three.graph, "outer", True, members=(), member_frames=("box",),
        collapsed_size=(60.0, 60.0)))
    press(three)
    assert press(three).startswith(
        "Stopped step 2 of 3: Sales, in this folded frame.")
    assert header(three) == "Sales — stopped"


def test_the_only_one_and_none(qtbot, flow):
    with qtbot.waitActive(flow):
        flow.show()
    assert press(flow) == "No step has stopped"
    run(qtbot, flow)
    assert press(flow) == "The only stopped step: Sales"


def test_the_words_go_by_the_key_it_has(qtbot, three):
    action = three.action_next_stopped
    action.setShortcut(QKeySequence("Ctrl+Shift+F8"))
    three.stopped_steps.go_next()
    assert three.status_message().endswith("Ctrl+Shift+F8 goes to the next")
    action.setShortcut(QKeySequence())
    three.stopped_steps.go_next()
    assert three.status_message() == "Stopped step 2 of 3: Sales"
    run(qtbot, three)
    assert three.status_message().endswith("3 steps stopped, 2 more wait for "
                                           "them")


def test_a_goto_and_its_from_deleted_together(window):
    """The From names its Goto for a moment longer than that is there."""
    add(window, "Sales", stop=True)
    pair = [window.registry.instantiate(f"flograph.util.{kind}")
            for kind in ("goto", "goto_from")]
    for node in pair:
        window.graph.add_node(node)
    there, back = pair
    window.graph.connect("sales", "table", there.id, "value")
    window.graph.set_param(back.id, "source", there.id)
    assert there.id in window.graph.predecessors(back.id)       # setup
    looked = []

    def look(node_id):
        looked.append(there.id in window.graph.predecessors(back.id))
        assert stopped_step(window.graph, back) is None
    window.graph.set_status("sales", NodeStatus.ERROR, "no")
    window.graph.events.node_removed.connect(look)
    window.graph.remove_node(there.id)
    assert looked == [True]         # it was that moment


def test_another_flow_has_not_been_run(qtbot, flow):
    run(qtbot, flow)
    assert idle(flow)[1].startswith("Last run at ")
    flow._replace_graph(Graph())
    assert idle(flow) == [idle_text(None)]
    add(flow, "Sales")
    run(qtbot, flow)
    assert idle(flow)[1].startswith("Last run at ")


def test_not_behind_the_start_screen(three):
    three.show_start_screen()
    assert not three.action_next_stopped.isEnabled()
    three.leave_start_screen()
    assert three.action_next_stopped.isEnabled()


# ----------------------------------------------------- the line that ends a run

@pytest.mark.parametrize("stops, said", [
    (["sales"], ": 1 step stopped, 2 more wait for it"),
    (["sorted"], ": 1 step stopped, 1 more waits for it"),
    (["chart"], ": 1 step stopped"),
    (["sales", "beside"], ": 2 steps stopped, 2 more wait for them")])
def test_the_end_of_a_run_counts_them(qtbot, flow, stops, said):
    for name in ("sales", "sorted", "chart", "beside"):
        flow.graph.set_param(name, "stop", name in stops)
    run(qtbot, flow)
    assert flow.status_message() == (
        f"Run finished with errors{said} · F8 goes through what stopped")


def test_it_counts_what_stopped_in_that_run(qtbot, flow):
    flow.graph.set_param("beside", "stop", True)
    run(qtbot, flow)
    flow.graph.set_param("beside", "stop", False)
    run(qtbot, flow, "beside")
    assert flow.status_message() == "Run finished"
    flow.graph.set_param("beside", "stop", True)
    run(qtbot, flow, "beside")
    assert flow.status_message().startswith(
        "Run finished with errors: 1 step stopped \u00b7")


def test_it_counts_one_whose_result_could_not_be_kept(qtbot, flow, monkeypatch):
    """It ran, so the engine never says of it that it failed."""
    from pytestqt.exceptions import capture_exceptions
    flow.graph.set_param("sales", "stop", False)
    keep = flow.engine._keep

    def full(node_id, *args):
        if node_id == "sales":
            raise OSError("no room for it")
        return keep(node_id, *args)
    monkeypatch.setattr(flow.engine, "_keep", full)
    with capture_exceptions():
        run(qtbot, flow)
    assert "no room for it" in flow.graph.nodes["sales"].status_message
    assert flow.status_message().startswith(
        "Run finished with errors: 1 step stopped, 2 more wait for it \u00b7")


# ------------------------------------------------------- cards and tooltips

BARS = {"kind": "bar", "x": "region", "y": "sold"}
CARDS = [("viz.show_table", {}), ("viz.show_plot", BARS),
         ("viz.show_plotly", BARS), ("viz.slicer", {"column": "region"}),
         ("viz.card", {"column": "sold", "aggregation": "Sum"})]


def card(window, type_id, **params):
    node = window.registry.instantiate(f"flograph.{type_id}", pos=(400, 0))
    node.id = "card"
    window.graph.add_node(node)
    for name, value in params.items():
        window.graph.set_param(node.id, name, value)
    window.graph.connect("sales", "table", "card",
                         node.spec.inputs[0].name)


def on_card(window):
    """What the card says in the place of a result; None if it has one."""
    item = window.scene.node_items["card"]
    if item.kpi_card:
        return None if item._kpi_has_value else item._why_empty("Run the graph")
    label = (item._figure_placeholder or item._table_viewer_placeholder
             or item._slicer_panel._placeholder)
    return None if label.isHidden() else label.text()


NOTHING = "“Sales” stopped, so there is nothing to show here."


@pytest.mark.parametrize("type_id, params", CARDS,
                         ids=[c[0].split(".")[-1] for c in CARDS])
def test_a_card_names_the_step_instead_of_asking_for_a_run(
        qtbot, flow, type_id, params):
    card(flow, type_id, **params)
    assert on_card(flow).startswith("Run the graph")
    run(qtbot, flow)
    assert on_card(flow) == NOTHING
    # and still when it is asked for its (missing) content once more
    flow.scene.node_items["card"].clear_output()
    assert on_card(flow) == NOTHING
    # with that one gone there is a run to ask for again
    flow.graph.set_status("sales", NodeStatus.IDLE)
    settle(flow)
    assert on_card(flow).startswith("Run the graph")
    flow.graph.set_param("sales", "stop", False)
    run(qtbot, flow)
    assert on_card(flow) is None


def test_a_card_that_comes_back_knows_it_too(qtbot, flow):
    card(flow, "viz.show_table")
    run(qtbot, flow)
    flow.undo_stack.push(RemoveSelectionCommand(flow.graph, ["card"]))
    flow.undo_stack.undo()
    assert on_card(flow) == NOTHING
    settle(flow)
    assert on_card(flow) == NOTHING


def test_only_the_cards_it_concerns_are_touched(qtbot, flow, monkeypatch):
    from flograph.ui.canvas.node_item import NodeItem
    touched = []
    monkeypatch.setattr(NodeItem, "refresh_reason",
                        lambda item: touched.append(item.node.id))
    run(qtbot, flow)
    assert sorted(touched) == ["chart", "sales", "sorted"]
    touched.clear()
    flow.graph.mark_dirty("beside")
    run(qtbot, flow)
    flow.stopped_steps.look()
    assert touched == []


def test_the_inspector_is_told_only_what_is_news(qtbot, flow, monkeypatch):
    run(qtbot, flow)
    told = []
    monkeypatch.setattr(flow.inspector_panel, "on_stopped_changed",
                        lambda: told.append(1))
    flow.stopped_steps.look()
    assert told == []
    flow.graph.set_label("sales", "Sales 2026")
    flow.stopped_steps.look()
    assert told == [1]


def test_a_grey_step_says_it_in_its_tooltip(qtbot, flow):
    items = flow.scene.node_items
    assert not items["sorted"].toolTip()
    run(qtbot, flow)
    assert items["sorted"].toolTip() == "Not run: “Sales” stopped"
    assert items["chart"].toolTip() == "Not run: “Sales” stopped"
    assert "The month is" in items["sales"].toolTip()
    assert not items["beside"].toolTip()
    flow.graph.set_param("sales", "stop", False)
    run(qtbot, flow)
    assert not items["sorted"].toolTip()


# ------------------------------------------------------------------- the light

def light(status, radius=5.0):
    """The light without its colours."""
    image = QImage(64, 64, QImage.Format_ARGB32)
    image.fill(theme.CANVAS_BG)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(4, 4)
    # one colour for all: only the shape is left
    paint_status_led(painter, 8, 8, status=status, progress=0.0, pulse=0.0,
                     stale=False, behind=QColor(theme.CANVAS_BG),
                     radius=radius)
    painter.end()
    return image


@pytest.mark.parametrize("radius", [5.0, 2.5])
def test_a_red_light_has_a_shape_of_its_own(qapp, monkeypatch, radius):
    monkeypatch.setattr(theme, "status_color", lambda status: QColor("#888888"))
    done, idle_, red = (light(status, radius) for status in (
        NodeStatus.DONE, NodeStatus.IDLE, NodeStatus.ERROR))
    assert done == idle_ and red != done
    # a cross: ground at its middle, light between its arms
    assert red.pixelColor(32, 32).lightness() < 80
    assert done.pixelColor(32, 32).lightness() > 120
    off = round(4 * 0.8 * radius)
    for x, y in ((32 - off, 32), (32 + off, 32), (32, 32 - off), (32, 32 + off)):
        assert red.pixelColor(x, y).lightness() > 100


@pytest.mark.parametrize("name", themes.BUILTIN)
def test_the_cross_shows_in_every_theme(name):
    of = themes.load(name)
    assert contrast_ratio(of.section("status")["error"],
                          of.section("canvas")["CANVAS_BG"]) > 2.5


# --------------------------------------------------------------------- the Log

def test_the_log_shows_python_for_ones_own_code_only(qtbot, flow):
    flow.graph.set_param("sales", "stop", False)
    own(flow, 'raise ValueError("Mine says no")')
    add(flow, "Built", stop=True)
    run(qtbot, flow)
    log = flow.log_console._text.toPlainText().splitlines()
    mine = [line for line in log if "[Mine]" in line]
    assert mine[0].endswith("[Mine] Mine says no")
    assert any("Traceback" in line for line in mine)
    assert mine[-1].endswith("ValueError: Mine says no")
    built = [line for line in log if "[Built]" in line]
    assert len(built) == 1 and built[0].endswith("The month is <missing>")


def test_the_log_says_it_once_where_no_python_ran(qtbot, window):
    add(window, "Mine", type_id="user.mine",
        source=STEP.replace(', {"optional": True}', ""))
    run(qtbot, window)
    log = window.log_console._text.toPlainText().splitlines()
    mine = [line for line in log if "[Mine]" in line]
    assert len(mine) == 1 and "'table' is not connected" in mine[0]
