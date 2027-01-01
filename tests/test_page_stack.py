"""What a reader does on a page of the app view: which changes are a pick,
which are an entry and which are refused, that Ctrl+Z takes them back in the
order they were made, and that taking one back needs no run
(ui.keeping.PageStack)."""
import importlib
import json
import pkgutil

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QUndoCommand

import flograph.ui
from flograph.core import Page
from flograph.core.managed_folder import FILES_PARAM, METADATA_PARAM
from flograph.ui import mainwindow as mod
from flograph.ui.commands import (
    ChooseFileCommand, SetLabelCommand, SetPageMaximizedTileCommand,
    SetPagePreviewModeCommand, SetPagePreviewViewCommand, SetParamCommand,
    SetParamsCommand)
from flograph.ui.keeping import ENTRY, PICK, kind_of
from flograph.ui.mainwindow import MainWindow

from .reader_flow import Shop, write

REFUSED = ""


@pytest.fixture(autouse=True)
def settings(tmp_path, monkeypatch):
    path = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mod, "QSettings",
                        lambda *a, **k: QSettings(path, QSettings.IniFormat))


@pytest.fixture
def make_shop(qtbot, registry, tmp_path):
    def make(**how):
        folder = tmp_path / "shop"
        folder.mkdir()
        path = write(folder / "shop.flograph", registry, qtbot, **how)
        window = MainWindow(registry)
        window.confirm_close = False
        qtbot.addWidget(window)
        assert window.open_path(str(path), confirm=False)
        shop = Shop(qtbot, window, path)
        shop.opened()
        shop.ran.clear()
        return shop
    return make


@pytest.fixture
def shop(make_shop):
    shop = make_shop()
    assert shop.window.app_view.on and shop.total() == 3039
    return shop


# ------------------------------------------------------------- pick or entry

#: What each kind of change is on a page. A new one is not listed, and fails
#: here until somebody has decided: whether it is forgotten when the flow is
#: closed, kept in it, or not for a reader to do at all.
BY_THE_SETTING = "goes by the setting"
DECIDED = {
    "SetParamCommand": BY_THE_SETTING, "SetParamsCommand": BY_THE_SETTING,
    "ChooseFileCommand": ENTRY,
    "SetPageMaximizedTileCommand": PICK, "SetPagePreviewModeCommand": PICK,
    "SetPagePreviewViewCommand": PICK,
    **dict.fromkeys((
        "HoldSweepsCommand", "AddNodeCommand", "RemoveSelectionCommand",
        "ConnectCommand", "DisconnectCommand", "RestackCommand",
        "MoveNodesCommand", "SetCodeCommand", "ResetCodeCommand",
        "SetEnvPathCommand", "SetDateOrderCommand", "SetAiPrivacyCommand",
        "SetLabelCommand", "SetDescriptionCommand", "SetActiveCommand",
        "SetManualCommand", "SetFrameFlagCommand", "SetFrozenCommand",
        "SetDropOutputCommand", "SetBypassCommand", "SetLockedCommand",
        "SetPreviewEnabledCommand", "SetExclusiveCommand",
        "SetPortLabelsCommand", "SetFlowPinsCommand",
        "SetPortsCollapsedCommand", "SetNodeColorCommand",
        "SetCompactViewCommand", "SetNodeMarkCommand", "AddFrameCommand",
        "RemoveFrameCommand", "UpdateFrameCommand", "SetFrameCanvasCommand",
        "SetItemCanvasCommand", "AddShapeCommand", "RemoveShapeCommand",
        "UpdateShapeCommand", "SetFrameCollapsedCommand",
        "SetFrameSourceCommand", "AddPageCommand", "RemovePageCommand",
        "RenamePageCommand", "SetPageBodyCommand", "SetPageCustomCssCommand",
        "SetPageColorCommand", "SetPageGroupCommand",
        "SetPageGroupColorCommand", "SetPageViewModeCommand",
        "SetPageFitToWindowCommand", "SetOpenPageCommand",
        "SetOpensAsAppCommand", "SetPageSetupCommand", "SetPageWebCommand",
        "ReorderPagesCommand", "DuplicatePageCommand", "AddTileCommand",
        "RemoveTileCommand", "MoveResizeTileCommand", "SetTilePortCommand",
        "SetTileShapeCommand", "SetPageLookCommand", "SetTileStylesCommand",
        # in the window of its own that a table can be edited in
        "_SheetEditCommand"), REFUSED),
}


def _every_command():
    """The classes of the program, from every module of the window."""
    for module in pkgutil.walk_packages(flograph.ui.__path__,
                                        "flograph.ui."):
        importlib.import_module(module.name)
    found, new = {}, [QUndoCommand]
    while new:
        for each in new.pop().__subclasses__():
            if each.__module__.startswith("flograph."):
                found[each.__name__] = each
            new.append(each)
    return found


def test_somebody_has_decided_about_every_command():
    every = _every_command()
    assert set(every) == set(DECIDED), (
        "Say in DECIDED what this is on a page of the app view, and in "
        "keeping.kind_of if it is not to be refused.")



@pytest.mark.parametrize("name", sorted(DECIDED))
def test_what_a_command_is(shop, name):
    cls = _every_command()[name]
    if DECIDED[name] == BY_THE_SETTING:
        return      # below, setting by setting
    if DECIDED[name] == REFUSED:
        command = cls.__new__(cls)          # without what it would do
        QUndoCommand.__init__(command)
    elif cls is ChooseFileCommand:
        command = cls(shop.graph, {(shop.step("Sales").id, "path"): "b"}, "")
    elif cls is SetPageMaximizedTileCommand:
        command = cls(shop.graph, "costs", "t0")
    elif cls is SetPagePreviewModeCommand:
        command = cls(shop.graph, "costs", "preview")
    else:
        command = cls(shop.graph, "costs", zoom=2.0)
    assert kind_of(shop.graph, command) == DECIDED[name]


A_FILTER = "Region = choice region\n"
MIXED = A_FILTER + "Rate = number\n"


@pytest.mark.parametrize("step, setting, kind", [
    ("flograph.viz.slicer", "selected", PICK),
    ("flograph.viz.slicer", "open_levels", PICK),
    ("flograph.viz.show_table", "selected", PICK),
    ("flograph.viz.show_table", "rules", PICK),
    ("flograph.viz.image", "scale", PICK),
    ("flograph.input.number", "value", ENTRY),
    ("flograph.input.number", "draft", ENTRY),
    ("flograph.input.number", "maximum", REFUSED),
    ("flograph.input.choice", "value", ENTRY),
    ("flograph.input.choice", "items", REFUSED),
    ("flograph.input.file_pick", "value", ENTRY),
    ("flograph.input.user_form", "value", ENTRY),
    ("flograph.input.user_form", "fields", REFUSED),
    ("flograph.io.table", "data", ENTRY),
    ("flograph.io.table", "draft", ENTRY),
    ("flograph.io.table", "rules", REFUSED),
    ("flograph.io.read_csv", "path", ENTRY),
    ("flograph.io.read_csv", "sep", REFUSED),
    ("flograph.viz.pdf_viewer", "path", ENTRY),
    ("flograph.util.constant", "value", REFUSED)])
def test_what_a_setting_is(registry, make_shop, step, setting, kind):
    graph = make_shop().graph
    node = graph.add_node(registry.instantiate(step))
    for command in (
            SetParamCommand(graph, node.id, setting, "x"),
            SetParamsCommand(graph, {(node.id, setting): "x"}, "")):
        assert kind_of(graph, command) == kind


def test_an_input_panel_is_a_pick_if_all_of_it_picks_rows(registry, shop):
    node = shop.graph.add_node(registry.instantiate(
        "flograph.input.input_panel"))
    for fields, kind in ((A_FILTER, PICK), (MIXED, ENTRY), ("", ENTRY)):
        shop.graph.set_param(node.id, "fields", fields)
        for setting in ("value", "draft"):
            assert kind_of(shop.graph, SetParamCommand(
                shop.graph, node.id, setting, "{}")) == kind
    assert kind_of(shop.graph, SetParamCommand(
        shop.graph, node.id, "fields", "")) == REFUSED


def test_uploaded_files_are_an_entry(registry, shop):
    cards = {spec.card: spec.type_id for spec in registry.all()
             if spec.card in ("managed_folder", "managed_reader")}
    for card, settings in (("managed_folder", (FILES_PARAM, METADATA_PARAM)),
                           ("managed_reader", ("filename",))):
        node = shop.graph.add_node(registry.instantiate(cards[card]))
        for setting in settings:
            assert kind_of(shop.graph, SetParamCommand(
                shop.graph, node.id, setting, {})) == ENTRY


def test_several_settings_are_what_all_of_them_are(shop):
    region, target = shop.step("Region").id, shop.step("Target").id
    assert kind_of(shop.graph, SetParamsCommand(shop.graph, {
        (region, "selected"): "", (target, "value"): 1}, "")) == REFUSED


def test_what_is_not_for_a_reader_is_refused(shop):
    target = shop.step("Target")
    shop.stack.push(SetLabelCommand(shop.graph, target.id, "Mine"))
    assert target.label == "Target" and not shop.stack.canUndo()
    assert shop.window._status_label.text() == "This page is locked."
    shop.window.app_view.leave()
    shop.stack.push(SetLabelCommand(shop.graph, target.id, "Mine"))
    assert target.label == "Mine"


# ------------------------------------------------------- one after the other

def test_a_tick_and_a_number_are_taken_back_one_by_one(shop):
    shop.pick("North")
    shop.idle()
    assert shop.total() == 1039
    shop.enter("Target", 5)
    shop.idle()
    assert shop.total() == 1059
    shop.ran.clear()

    shop.stack.undo()
    assert shop.value("Target") == 3 and shop.value("Region", "selected")
    assert shop.total() == 1039             # at once
    shop.stack.undo()
    assert not shop.value("Region", "selected") and shop.total() == 3039
    assert not shop.stack.canUndo()
    assert shop.ran_since() == []

    shop.stack.redo()
    assert shop.total() == 1039
    shop.stack.redo()
    assert shop.total() == 1059 and not shop.stack.canRedo()
    assert shop.ran_since() == []


def test_a_pick_does_not_make_the_flow_unsaved(shop):
    shop.pick("North")
    assert shop.window.undo_stack.isClean() and not shop.stack.entries()
    shop.enter("Target", 5)
    assert not shop.window.undo_stack.isClean()
    assert shop.stack.entries() == [(shop.step("Target").id, "value")]
    shop.stack.undo()
    assert shop.window.undo_stack.isClean() and not shop.stack.entries()


def test_undo_goes_no_further_than_the_app_view(make_shop):
    shop = make_shop(app=False)
    shop.window.undo_stack.push(SetLabelCommand(
        shop.graph, shop.step("Where").id, "Place"))
    shop.window.app_view.enter()
    assert not shop.stack.canUndo()
    shop.stack.undo()
    assert shop.step("Place")
    shop.enter("Target", 5)
    assert shop.stack.canUndo()
    shop.stack.undo()
    shop.stack.undo()
    assert shop.value("Target") == 3 and shop.step("Place")


def _drag(shop, name, setting, *values):
    """As a slider does while it is dragged: each joins the one before."""
    for value in values:
        shop.stack.push(SetParamCommand(
            shop.graph, shop.step(name).id, setting, value, merge=True))


def test_a_drag_is_one_step(shop):
    _drag(shop, "Target", "value", 4, 5, 6)
    shop.stack.undo()
    assert shop.value("Target") == 3 and not shop.stack.canUndo()


def test_nothing_joins_a_step_that_something_else_came_after(shop):
    _drag(shop, "Region", "open_levels", 2, 3)
    _drag(shop, "Target", "value", 4, 5)
    _drag(shop, "Region", "open_levels", 4, 5)
    region = shop.step("Region")
    shop.stack.undo()
    assert region.params["open_levels"] == 3 and shop.value("Target") == 5
    shop.stack.undo()
    assert region.params["open_levels"] == 3 and shop.value("Target") == 3
    shop.stack.undo()
    assert region.params["open_levels"] != 3 and not shop.stack.canUndo()


def test_nothing_joins_a_step_of_the_editing_window(make_shop):
    shop = make_shop(app=False)
    target = shop.step("Target").id
    shop.window.undo_stack.push(SetParamCommand(
        shop.graph, target, "value", 4, merge=True))
    shop.window.app_view.enter()
    _drag(shop, "Target", "value", 5)
    shop.stack.undo()
    assert shop.value("Target") == 4


def test_a_step_that_comes_to_nothing_is_none(shop):
    target = shop.step("Target").id
    for value in (5, 3):
        shop.stack.push(SetParamCommand(shop.graph, target, "value", value,
                                        merge="drag"))
    if shop.window.undo_stack.count():
        shop.stack.undo()       # it stayed a step of its own
    assert shop.value("Target") == 3 and not shop.stack.canUndo()


def test_a_pick_and_an_entry_in_one_step(shop):
    shop.stack.beginMacro("both")
    shop.pick("North")
    shop.enter("Target", 5)
    assert not shop.stack.canUndo()
    shop.stack.endMacro()
    shop.idle()
    assert shop.total() == 1059
    shop.stack.undo()
    assert shop.total() == 3039 and not shop.stack.canUndo()
    shop.stack.redo()
    assert shop.total() == 1059


def test_a_step_with_nothing_in_it_is_none(shop):
    shop.stack.beginMacro("nothing")
    shop.stack.push(SetLabelCommand(shop.graph, shop.step("Where").id, "No"))
    shop.stack.endMacro()
    assert not shop.stack.canUndo()


def test_the_undo_command_follows(shop):
    undo = shop.window.action_undo
    said = []
    shop.stack.canUndoChanged.connect(said.append)
    shop.pick("North")
    assert said[-1] is True and undo.isEnabled()
    shop.stack.undo()
    assert said[-1] is False


# ------------------------------------------------------- on, off, and another

def test_leaving_forgets_the_picks_and_keeps_the_entries(shop):
    shop.pick("North")
    shop.enter("Target", 5)
    shop.idle()
    shop.window.app_view.leave()
    assert not shop.value("Region", "selected") and shop.value("Target") == 5
    assert not shop.window.undo_stack.isClean()
    shop.idle()
    assert shop.window.engine.aside is None
    shop.window.app_view.enter()
    assert shop.stack.entries() == [(shop.step("Target").id, "value")]
    assert not shop.stack.others and not shop.stack.canUndo()


def test_leaving_with_a_pick_brings_back_the_figures(shop):
    shop.pick("North")
    shop.idle()
    shop.ran.clear()
    shop.window.app_view.leave()
    assert shop.total() == 3039 and not shop.step("Total").dirty
    assert shop.ran_since() == []


def test_leaving_while_a_pick_is_worked_out(shop):
    shop.make("wait")
    shop.pick("North")
    shop.qtbot.waitUntil(lambda: "Total" in shop.ran, timeout=30_000)
    shop.window.app_view.leave()
    assert not shop.value("Region", "selected")
    shop.unmake("wait")
    shop.idle()
    assert shop.window.engine.aside is None
    assert shop.total() == 3039 and not shop.step("Total").dirty


def test_what_could_not_be_worked_out_shows_no_picked_figure(shop):
    shop.pick("North")
    shop.idle()
    shop.make("down")
    shop.enter("Target", 5)
    shop.idle()
    shop.window.app_view.leave()
    shop.idle()
    assert shop.total() == 3039 and shop.step("Total").dirty


def test_what_was_never_worked_out_without_the_pick_is_now(shop):
    shop.pick("North")
    shop.enter("Target", 5)
    shop.idle()
    shop.window.app_view.leave()
    shop.idle()
    assert shop.total() == 3059 and not shop.step("Total").dirty


def test_what_was_changed_while_editing_is_no_entry(shop):
    shop.enter("Target", 5)
    shop.window.app_view.leave()
    shop.window.undo_stack.push(SetLabelCommand(
        shop.graph, shop.step("Where").id, "Place"))
    shop.window.app_view.enter()
    assert shop.stack.others
    assert shop.stack.entries() == [(shop.step("Target").id, "value")]


def test_another_flow_begins_with_nothing(shop, registry, tmp_path, qtbot):
    shop.pick("North")
    shop.enter("Target", 5)
    other = tmp_path / "other"
    other.mkdir()
    path = write(other / "other.flograph", registry, qtbot)
    assert shop.window.open_path(str(path), confirm=False)
    assert shop.window.app_view.on
    assert not shop.stack.picked and not shop.stack.entries()
    assert not shop.stack.canUndo() and not shop.stack.canRedo()
    assert shop.window.engine.aside is None
    assert shop.value("Target") == 3 and not shop.value("Region", "selected")


def test_clearing_the_results_lets_go_of_those_set_aside(shop):
    shop.pick("North")
    shop.idle()
    shop.window._reset_caches()
    shop.pick()
    assert shop.total() is None     # and not the one from before
    shop.idle()
    assert shop.total() == 3039


# ------------------------------------------------- what is there to look at

def test_how_a_page_is_looked_at_is_a_pick(shop):
    shop.graph.add_page(Page(id="letter", title="Letter", kind="report"))
    shop.window.undo_stack.setClean()
    page, costs = shop.graph.pages["letter"], shop.graph.pages["costs"]
    was = page.preview_zoom
    shop.stack.push(SetPageMaximizedTileCommand(shop.graph, "costs", "t0"))
    shop.stack.push(SetPagePreviewViewCommand(shop.graph, "letter", zoom=2.0))
    assert costs.maximized_tile == "t0" and page.preview_zoom == 2.0
    assert shop.window.undo_stack.isClean() and not shop.stack.entries()
    flow = shop.stack.flow()
    assert flow.pages["letter"].preview_zoom == was
    assert not flow.pages["costs"].maximized_tile
    assert page.preview_zoom == 2.0
    shop.window.app_view.leave()
    assert page.preview_zoom == was and not costs.maximized_tile


def test_a_file_chosen_wrongly_is_taken_back_at_once(shop):
    wrong, right = shop.folder / "wrong.csv", shop.folder / "right.csv"
    wrong.write_text("region,n\nNorth,70\n")
    right.write_text("region,n\nNorth,8\n")
    shop.read(wrong)
    shop.idle()
    assert shop.total() == 70039
    shop.ran.clear()
    shop.stack.undo()
    assert shop.total() == 3039 and shop.ran_since() == []
    shop.read(right)
    shop.idle()
    assert shop.total() == 8039
    assert shop.stack.entries() == [(shop.step("Sales").id, "path")]


def test_a_result_that_can_not_be_read_any_more_is_worked_out(shop):
    shop.pick("North")
    shop.idle()
    shop.stack.undo()
    shop.ran.clear()
    total = shop.window.engine.cache.get(shop.step("Total").id)
    total.outputs, total.spilled = {}, True
    shop.window.engine._could_not_load.emit(shop.step("Total").id)
    shop.idle()
    assert shop.total() == 3039 and "Total" in shop.ran
