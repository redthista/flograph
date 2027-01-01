"""What of a reader's doing gets into the file: the entries and the figures
with nothing picked, after one question or by Save, and never without a yes
(ui.keeping.Keeping, the part about a reader; ui.keep_question)."""
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QMessageBox, QProgressDialog

from flograph import places
from flograph.core import (
    NodeInstance, NodeStatus, Tile, parse_spec, serialization)
from flograph.engine import ExecutionEngine, aside, meanwhile
from flograph.engine import cache_persistence as cp
from flograph.ui import files_read, keep_question, keeping
from flograph.ui import mainwindow as mod
from flograph.ui.commands import (
    ChooseFileCommand, SetLabelCommand, SetPageMaximizedTileCommand)
from flograph.ui.mainwindow import MainWindow, QFileDialog

from .reader_flow import TOTAL, WAIT, Shop, opened, write


HANDS_ON = '''
NODE = {"label": "Shown", "category": "Test", "outputs": [("value", "any")],
        "inputs": [("a", "any")]}
PARAMS = []
def run(ctx, a):
    return {"value": a}
'''

BOOKED = '''
NODE = {"label": "Booked", "category": "Test", "outputs": [("value", "any")],
        "inputs": [("a", "any")]}
PARAMS = [{"name": "to", "type": "file_save", "default": ""}]
def run(ctx, a):
    with open(ctx.params["to"], "a") as file:
        file.write(f"{a} ")
    return {"value": a}
'''


@pytest.fixture(autouse=True)
def settings(tmp_path, monkeypatch):
    path = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mod, "QSettings",
                        lambda *a, **k: QSettings(path, QSettings.IniFormat))
    monkeypatch.setattr(places, "kind_of_folder", lambda _folder: "")
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))


@pytest.fixture
def make_shop(qtbot, registry, tmp_path, asked):
    def make(**how):
        folder = tmp_path / "shop"
        folder.mkdir()
        path = write(folder / "Monthly sales.flograph", registry, qtbot, **how)
        return open_in_a_window(qtbot, registry, path)
    return make


def open_in_a_window(qtbot, registry, path):
    window = MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    assert window.open_path(str(path), confirm=False)
    shop = Shop(qtbot, window, path)
    shop.opened()
    shop.ran.clear()
    return shop


@pytest.fixture
def shop(make_shop):
    return make_shop()


@pytest.fixture
def asked(monkeypatch):
    """The questions whether to keep it, each answered by the next of
    `answers`, and those of a save that found something else in the file."""
    seen = SimpleNamespace(answers=[], questions=[], others=[], errors=[])

    def exec_(dialog):
        seen.questions.append(SimpleNamespace(
            title=dialog.windowTitle(), news=dialog.news.text(),
            typed=len(dialog.submit),
            keep=[tick.text() for tick in dialog.keep]))
        seen.answers.pop(0)(dialog)

    def choose(_window, title, *_rest):
        seen.others.append(title)
        return seen.answers.pop(0)
    monkeypatch.setattr(keep_question.KeepDialog, "exec", exec_)
    monkeypatch.setattr(keeping, "choose", choose)
    monkeypatch.setattr(QMessageBox, "critical",
                        lambda *args: seen.errors.append(args[-1]))
    return seen


def save(dialog):
    dialog._save()


def dont_save(dialog):
    dialog._dont_save()


def cancel(dialog):
    dialog.reject()


def save_without(*words):
    """Untick the lines that begin with these, and save."""
    def answer(dialog):
        for tick in dialog.keep:
            if tick.text().startswith(words):
                assert tick.isEnabled()
                tick.setChecked(False)
        dialog._save()
    return answer


@pytest.fixture
def held_up(monkeypatch):
    """While a save waits for something to be worked out: what is said, and
    what happens then."""
    seen = SimpleNamespace(said=[], then=lambda dialog: None)
    show = QProgressDialog.show

    def shown(dialog):
        show(dialog)
        if dialog.windowTitle() == "Before Saving":
            seen.said.append(dialog.labelText())
            QTimer.singleShot(0, lambda: seen.then(dialog))
    monkeypatch.setattr(QProgressDialog, "show", shown)
    return seen


def _bytes(shop):
    return Path(shop.path).read_bytes()


def _news(shop):
    """What the quiet line over the page has to say."""
    return " ".join(text for _key, text, _b in shop.window.page_notice._waiting)


# -------------------------------------------------------------- the question

def test_closing_asks_nothing_when_nothing_was_changed(shop, asked):
    before = _bytes(shop)
    assert shop.window._confirm_discard()
    shop.pick("North")
    shop.stack.push(SetPageMaximizedTileCommand(shop.graph, "costs", "t0"))
    shop.idle()
    assert shop.window._confirm_discard()
    shop.enter("Target", 5)
    shop.stack.undo()
    assert shop.window._confirm_discard()
    assert not asked.questions and _bytes(shop) == before


def test_an_entry_is_kept_and_a_pick_is_not(shop, asked, registry, qtbot):
    shop.pick("North")
    shop.enter("Target", 5)
    shop.idle()
    asked.answers = [save]
    assert shop.window._confirm_discard()
    (question,) = asked.questions
    assert question.title == "Keep the new figures in Monthly sales.flograph?"
    assert question.keep == ["Target: 5 (was 3)"] and not question.news
    filed = shop.on_file(registry)
    assert filed.value("Target") == 5 and filed.total() == (3059, True)
    assert not filed.value("Region", "selected")
    # as it is opened somewhere else
    theirs = open_in_a_window(qtbot, registry, Path(shop.path))
    assert theirs.total() == 3059 and theirs.ran_since() == []


def test_dont_save_and_cancel_write_nothing(shop, asked):
    before = _bytes(shop)
    shop.enter("Target", 5)
    shop.idle()
    asked.answers = [cancel, dont_save]
    assert not shop.window._confirm_discard()
    assert shop.value("Target") == 5 and shop.keeping.to_keep()
    assert shop.window._confirm_discard()
    assert _bytes(shop) == before


def test_what_is_unticked_goes_back(shop, asked, registry):
    shop.enter("Target", 5)
    shop.enter("Where", "There")
    shop.goal(6, 5)
    shop.idle()
    assert shop.total() == 3061
    asked.answers = [save_without("Target")]
    assert shop.window._confirm_discard()
    # what chooses from a list comes first, then as they are on the canvas
    assert asked.questions[0].keep[0] == "Where: There (was Here)"
    assert set(asked.questions[0].keep[1:]) == {"Target: 5 (was 3)",
                                                "Goals: 1 cell"}
    filed = shop.on_file(registry)
    assert filed.value("Target") == 3 and filed.value("Where") == "There"
    assert filed.total() == (3041, True)


def test_an_entry_that_another_goes_by_can_be_left_out(shop, asked, registry):
    other = shop.folder / "other.csv"
    other.write_text("region,n\nNorth,9\n")
    shop.read(other)
    shop.enter("Target", 5)
    shop.idle()
    assert shop.total() == 9059
    asked.answers = [save_without("Sales")]
    assert shop.window._confirm_discard()
    assert "Sales: other.csv (was sales.csv)" in asked.questions[0].keep
    filed = shop.on_file(registry)
    assert Path(filed.value("Sales", "path")).name == "sales.csv"
    assert filed.total() == (3059, True)


@pytest.fixture
def before(shop):
    """A folder with another sales.csv. The names in the flow start there."""
    folder = shop.folder.parent / "before"
    folder.mkdir()
    (folder / "sales.csv").write_text("region,n\nNorth,9\n")
    shop.graph.set_param(shop.step("Sales").id, "path", "sales.csv")
    shop.graph.set_starts_from(str(folder))
    shop.window.engine.run_all()
    shop.idle()
    shop.window._save()
    shop.idle()
    assert shop.total() == 9039 and not shop.keeping.to_keep()
    return folder


@pytest.mark.parametrize("keep", [True, False])
@pytest.mark.parametrize("whole", [True, False])
def test_where_names_start_is_something_to_keep(shop, before, asked, registry,
                                                keep, whole):
    """Use Those Beside This Flow changes that, and often nothing else."""
    step = shop.step("Sales").id
    if whole:       # what gets such a name with it goes back with it as well
        shop.graph.set_param(step, "path", str(before / "sales.csv"))
        shop.window._save()
        shop.idle()
    was = shop.value("Sales", "path")
    shop.stack.push(ChooseFileCommand(
        shop.graph, {(step, "path"): "sales.csv"} if whole else {},
        "use those", beside=True))
    shop.window._run_after(step)
    shop.idle()
    assert shop.total() == 3039 and shop.keeping.to_keep() == [step]
    shop.stack.undo()
    shop.idle()
    assert shop.total() == 9039 and not shop.keeping.to_keep()
    shop.stack.redo()
    shop.idle()
    assert shop.total() == 3039
    asked.answers = [save if keep else save_without("Names")]
    assert shop.window._confirm_discard()
    assert asked.questions[0].keep[-1] == (
        "Names without a folder: beside this flow (was "
        f"{files_read.short_folder(str(before))})")
    assert len(asked.questions[0].keep) == 1 + whole
    filed = shop.on_file(registry)
    assert filed.graph.starts_from == ("" if keep else str(before))
    assert filed.value("Sales", "path") == ("sales.csv" if keep else was)
    assert filed.total() == (3039 if keep else 9039, True)


def test_after_a_save_that_is_what_the_file_has(shop, before, asked):
    shop.stack.push(ChooseFileCommand(shop.graph, {}, "use those",
                                      beside=True))
    shop.window._run_after(shop.step("Sales").id)
    shop.idle()
    shop.window._save()
    shop.idle()
    assert not shop.keeping.to_keep()
    assert shop.window._confirm_discard() and not asked.questions


def test_no_yes_no_change_when_the_save_fails(shop, asked, monkeypatch):
    def full(*_args, **_kwargs):
        raise OSError("the disk is full")
    before = _bytes(shop)
    shop.pick("North")
    shop.enter("Target", 5)
    shop.enter("Where", "There")
    shop.idle()
    monkeypatch.setattr(mod.cache_persistence, "write_project", full)
    monkeypatch.setattr("flograph.engine.meanwhile.save", full)
    asked.answers = [save_without("Target")]
    assert not shop.window._confirm_discard()
    assert asked.errors and _bytes(shop) == before
    shop.idle()
    assert shop.value("Target") == 5 and shop.total() == 1059
    assert len(shop.stack.entries()) == 2


# ------------------------- set aside, and the file is another one by then

def _they_work_it_out_again(shop, registry):
    """Somebody else opens the file, has every step run and saves it."""
    graph, cache = opened(shop.path, registry)
    for step in filter(cache.has, graph.topo_order()):
        cache.set(step, dict(cache.outputs_for(step)), 0.1)
    cp.write_project(shop.path, cp.plan_project_save(graph, cache))


@pytest.fixture
def big(monkeypatch):
    """Every result is a big one: set aside, it is kept as its copy in the
    file and not in memory."""
    monkeypatch.setattr(aside, "SMALL", -1)


@pytest.mark.parametrize("how", ["taken back", "undone", "editing again"])
def test_its_copy_went_with_the_file_somebody_replaced(big, shop, registry,
                                                       how):
    shop.pick("North")
    shop.idle()
    assert shop.total() == 1039
    _they_work_it_out_again(shop, registry)
    shop.ran.clear()
    {"taken back": shop.pick, "undone": shop.stack.undo,
     "editing again": shop.window.app_view.leave}[how]()
    shop.qtbot.waitUntil(lambda: "Total" in shop.ran, timeout=WAIT)
    shop.idle()
    assert shop.total() == 3039 and not shop.step("Total").dirty


def test_a_save_with_something_picked_after_that(big, shop, registry, asked):
    """The file gets the figures without the pick, which are nowhere now."""
    shop.pick("North")
    shop.idle()
    _they_work_it_out_again(shop, registry)
    shop.window.undo_stack.push(SetLabelCommand(
        shop.graph, shop.step("Where").id, "Place"))
    assert shop.keeping.save()
    shop.idle()
    filed = shop.on_file(registry)
    assert filed.step("Place") and filed.total() == (3039, True)
    assert not filed.value("Region", "selected")
    assert shop.total() == 1039 and shop.value("Region", "selected")
    assert not asked.others


def test_a_save_with_a_change_after_their_refresh(big, shop, registry):
    """What the page shows with nothing picked is worked out twice: from what
    I have, and then from their newer figures."""
    shop.pick("North")
    shop.idle()
    (shop.folder / "sales.csv").write_text("region,n\nNorth,10\nSouth,20\n")
    graph, _cache = opened(shop.path, registry)
    engine = ExecutionEngine(graph)
    engine.refresh(list(graph.nodes))
    engine.run_all()
    shop.qtbot.waitUntil(lambda: not engine.active, timeout=WAIT)
    cp.write_project(shop.path, cp.plan_project_save(graph, engine.cache))
    shop.enter("Target", 8)
    shop.idle()
    shop.ran.clear()
    assert shop.keeping.save()
    shop.idle()
    assert "Sales" not in shop.ran
    assert shop.on_file(registry).total() == (30089, True)
    assert shop.total() == 10089 and shop.value("Region", "selected")


@pytest.mark.parametrize("target", [8, 3])      # changed, and as it was
def test_a_save_after_one_that_lost_most_results(big, shop, registry, asked,
                                                 target):
    """An earlier flograph saves only the results that it has loaded. Region's
    without the pick was in the file as it was, which only turns out when Total
    is to be worked out from it."""
    shop.pick("North")
    shop.idle()
    _most_results_are_lost(shop, registry)
    if target != 3:
        shop.enter("Target", target)
        shop.idle()
    shop.ran.clear()
    assert shop.keeping.save()
    shop.idle()
    assert "Sales" not in shop.ran
    assert shop.on_file(registry).total() == (3009 + 10 * target, True)
    assert shop.total() == 1009 + 10 * target and shop.value("Region", "selected")
    assert not asked.others


def _most_results_are_lost(shop, registry):
    graph, cache = opened(shop.path, registry)
    for node in graph.nodes.values():
        if node.label != "Sales" and cache.has(node.id):
            cache.evict(node.id)
            node.dirty = True
    cp.write_project(shop.path, cp.plan_project_save(graph, cache))


def test_a_save_never_writes_another_file(big, shop, registry):
    """What a step that writes hands on is Total's own result, and gone from
    the file with it. Total is worked out again for the page, and that one is
    not: it would write its file once more."""
    graph, out = shop.graph, shop.folder / "booked.txt"
    booked = graph.add_node(NodeInstance.create(parse_spec(BOOKED,
                                                           "user.booked")))
    graph.set_param(booked.id, "to", str(out))
    graph.connect(shop.step("Total").id, "value", booked.id, "a")
    shop.window.engine.run_all()
    shop.idle()
    assert shop.keeping.save()
    shop.idle()
    assert out.read_text() == "3039 "
    shop.pick("North")
    shop.idle()
    shop.refresh()
    shop.idle()
    _most_results_are_lost(shop, registry)
    assert shop.keeping.save()
    shop.idle()
    assert shop.on_file(registry).total() == (3039, True)
    assert out.read_text() == "3039 "


# ----------------------------------------------------------- typed, not sent

def test_what_is_not_submitted_is_part_of_the_question(make_shop, asked,
                                                       registry):
    shop = make_shop(submit=True)
    shop.goal(6, 5)
    shop.idle()
    assert shop.total() == 3039     # it isn't in the flow yet

    def look(dialog):
        (tick,) = dialog.submit.values()
        assert tick.isChecked()
        dialog._save()
    asked.answers = [look]
    assert shop.window._confirm_discard()
    assert asked.questions[0].typed == 1 and not asked.questions[0].keep
    filed = shop.on_file(registry)
    assert filed.total() == (3041, True) and not filed.value("Goals", "draft")


def test_what_is_not_to_be_submitted_goes(make_shop, asked, registry):
    shop = make_shop(submit=True)
    shop.goal(6, 5)
    shop.enter("Target", 5)

    def without(dialog):
        for tick in dialog.submit.values():
            tick.setChecked(False)
        dialog._save()
    asked.answers = [without]
    assert shop.window._confirm_discard()
    filed = shop.on_file(registry)
    assert filed.total() == (3059, True) and not filed.value("Goals", "draft")


def test_a_table_is_submitted_with_what_was_submitted_before(
        make_shop, asked, registry):
    shop = make_shop(submit=True)
    shop.goal(6, 5)
    shop.keeping._submit(shop.keeping._typed())
    shop.goal(6, 7)

    def look(dialog):
        (keep,), (submit,) = dialog.keep, dialog.submit.values()
        assert keep.text() == "Goals: 1 cell" and not keep.isEnabled()
        submit.setChecked(False)
        assert keep.isEnabled()
        keep.setChecked(False)
        submit.setChecked(True)
        assert keep.isChecked() and not keep.isEnabled()
        dialog._save()
    asked.answers = [look]
    assert shop.window._confirm_discard()
    assert shop.on_file(registry).total() == (3043, True)


def _fill_in(shop, name, text):
    shop.qtbot.keyClicks(shop.form()._editors[name], text)
    assert shop.form().unsubmitted()


def test_a_form_that_is_filled_in(shop, asked, registry):
    _fill_in(shop, "who", "Ann")
    asked.answers = [cancel, save]
    assert not shop.window._confirm_discard()
    assert asked.questions[0].typed == 1
    assert shop.window._confirm_discard()
    assert json.loads(shop.on_file(registry).value("Order"))["who"] == "Ann"


def test_a_form_that_can_not_be_submitted_keeps_the_window(shop, asked):
    before = _bytes(shop)
    _fill_in(shop, "word", "made up")       # and nothing in "Who"
    asked.answers = [save, dont_save]
    assert not shop.window._confirm_discard()
    assert "What you typed in Order is not submitted" in _news(shop)
    assert "Who" in _news(shop) and shop.form().unsubmitted()
    assert _bytes(shop) == before
    assert shop.window._confirm_discard()


def test_a_form_left_out_takes_nothing_else_back(shop, asked, monkeypatch):
    def full(*_args, **_kwargs):
        raise OSError("the disk is full")
    monkeypatch.setattr("flograph.engine.meanwhile.save", full)
    monkeypatch.setattr(mod.cache_persistence, "write_project", full)
    shop.enter("Target", 5)
    _fill_in(shop, "who", "Ann")

    def without(dialog):
        for tick in dialog.submit.values():
            tick.setChecked(False)
        dialog._save()
    asked.answers = [without]
    assert not shop.window._confirm_discard() and asked.errors
    assert shop.value("Target") == 5 and shop.form().unsubmitted()


def test_save_submits_what_is_typed(make_shop, registry):
    shop = make_shop(submit=True)
    shop.goal(6, 5)
    _fill_in(shop, "who", "Ann")
    assert shop.keeping.save()
    shop.idle()
    filed = shop.on_file(registry)
    assert filed.total() == (3041, True)
    assert json.loads(filed.value("Order"))["who"] == "Ann"
    assert not shop.keeping.to_keep() and not _news(shop)


def test_save_says_what_it_could_not_submit(shop, registry):
    _fill_in(shop, "word", "made up")
    shop.enter("Target", 5)
    assert shop.keeping.save()
    shop.idle()
    assert shop.on_file(registry).value("Target") == 5
    assert "What you typed in Order is not submitted" in _news(shop)
    assert "made up" not in _news(shop)


# ------------------------------------------------------------------ the file

def test_a_save_changes_nothing_on_the_page(shop, registry):
    shop.pick("North")
    shop.enter("Target", 5)
    shop.idle()
    shop.ran.clear()
    assert shop.keeping.to_keep() and not shop.window.app_view.bar.save.isHidden()
    assert shop.keeping.save()
    shop.idle()
    assert shop.total() == 1059 and shop.value("Region", "selected")
    assert shop.window.undo_stack.isClean() and not shop.keeping.to_keep()
    assert shop.window.app_view.bar.save.isHidden()
    assert shop.on_file(registry).total() == (3059, True)


def test_undo_goes_no_further_than_a_save(shop):
    shop.enter("Target", 5)
    shop.pick("North")
    assert shop.keeping.save()
    shop.idle()
    assert not shop.stack.canUndo()
    shop.enter("Target", 6)
    shop.stack.undo()
    assert shop.value("Target") == 5 and not shop.stack.canUndo()
    assert not shop.keeping.to_keep()


def test_an_entry_taken_back_while_it_is_written(shop, registry,
                                                 monkeypatch):
    """The file has it then, and the window has something to keep."""
    go, real = threading.Event(), meanwhile.save

    def when_told(*args, **kwargs):
        go.wait(60)
        return real(*args, **kwargs)
    monkeypatch.setattr(meanwhile, "save", when_told)
    shop.enter("Target", 5)
    shop.idle()
    assert shop.keeping.save()
    shop.stack.undo()
    go.set()
    shop.idle()
    assert shop.value("Target") == 3
    assert shop.on_file(registry).value("Target") == 5
    assert shop.stack.entries() and shop.keeping.to_keep()


def test_figures_refreshed_with_something_picked(shop, asked, registry,
                                                 held_up):
    shop.pick("North")
    shop.idle()
    (shop.folder / "sales.csv").write_text("region,n\nNorth,10\nSouth,20\n")
    shop.refresh()
    shop.idle()
    assert shop.total() == 10039
    assert shop.window.undo_stack.isClean() and shop.keeping.to_keep()
    asked.answers = [save]
    assert shop.window._confirm_discard()
    (question,) = asked.questions
    assert question.news.startswith("Figures refreshed ")
    assert "except" not in question.news and not question.keep
    assert held_up.said == ["Working out Region and Total for the file."]
    assert shop.on_file(registry).total() == (30039, True)
    shop.idle()
    assert shop.total() == 10039 and shop.value("Region", "selected")


def test_what_runs_is_waited_for(shop, registry, held_up):
    shop.make("wait")
    shop.enter("Target", 5)
    shop.qtbot.waitUntil(lambda: "Total" in shop.ran, timeout=WAIT)
    held_up.then = lambda _dialog: shop.unmake("wait")
    assert shop.keeping.save()
    shop.idle()
    assert held_up.said == ["Working out Total for the file."]
    assert shop.on_file(registry).total() == (3059, True)


def test_without_waiting_the_last_good_figure_is_kept(shop, registry,
                                                      held_up):
    shop.make("wait")
    shop.enter("Target", 5)
    held_up.then = lambda dialog: dialog.cancel()
    assert shop.keeping.save()
    shop.unmake("wait")
    shop.idle()
    filed = shop.on_file(registry)
    assert filed.value("Target") == 5
    assert filed.total() == (3039, False)       # an old one, and it says so


def test_a_step_that_fails_leaves_no_hole_in_the_file(shop, registry,
                                                      held_up):
    shop.make("down")
    shop.enter("Target", 5)
    shop.idle()
    assert shop.step("Total").status is NodeStatus.ERROR
    shop.ran.clear()
    assert shop.keeping.save()
    shop.idle()
    assert not held_up.said and "Total" not in shop.ran
    filed = shop.on_file(registry)
    assert filed.value("Target") == 5 and filed.total() == (3039, False)


def test_nobody_waits_for_a_step_that_has_failed(shop, registry, held_up):
    """Nor for what else the run is busy with."""
    graph = shop.graph
    other = graph.add_node(NodeInstance.create(parse_spec(
        TOTAL.replace("Total", "Other").replace('"wait"', '"hold"'),
        "user.other")))
    graph.set_label(other.id, "Other")
    graph.set_param(other.id, "folder", str(shop.folder))
    for port, name in (("rows", "Region"), ("target", "Target"),
                       ("goals", "Goals")):
        source = shop.step(name)
        graph.connect(source.id, source.spec.outputs[0].name, other.id, port)
    shop.make("wait")
    shop.enter("Target", 5)
    shop.qtbot.waitUntil(lambda: "Total" in shop.ran, timeout=WAIT)
    shop.window.engine.cancel()
    assert "Total" in shop.ran_since()
    for name in ("hold", "down"):
        shop.make(name)
    shop.window.engine.run_all()
    shop.qtbot.waitUntil(lambda: {"Total", "Other"} <= set(shop.ran),
                         timeout=WAIT)
    held_up.then = lambda _dialog: shop.unmake("wait")
    in_the_end = threading.Timer(WAIT / 1000, shop.unmake, ["hold"])
    in_the_end.start()
    assert shop.keeping.save()
    in_the_end.cancel()
    assert held_up.said == ["Working out Total for the file."]
    assert shop.window.engine.active        # with Other, until "hold" goes
    shop.unmake("hold")
    shop.idle()
    filed = shop.on_file(registry)
    assert filed.value("Target") == 5 and filed.total() == (3039, False)


def test_what_a_stop_left_is_worked_out(shop, asked, registry, held_up):
    (shop.folder / "sales.csv").write_text("region,n\nNorth,10\nSouth,20\n")
    shop.make("wait")
    shop.refresh()
    shop.qtbot.waitUntil(lambda: "Total" in shop.ran, timeout=WAIT)
    shop.window.app_view._stop()
    shop.unmake("wait")
    shop.idle()
    assert shop.step("Total").dirty and shop.keeping.to_keep()

    asked.answers = [save]
    assert shop.window._confirm_discard()
    assert ", but not all of them." in asked.questions[0].news
    assert shop.on_file(registry).total() == (30039, True)


def test_also_where_it_stopped_in_a_step_on_no_page(shop, registry, held_up):
    """The page shows only what is made from that one."""
    graph, total = shop.graph, shop.step("Total")
    shown = graph.add_node(NodeInstance.create(parse_spec(HANDS_ON,
                                                          "user.shown")))
    graph.connect(total.id, "value", shown.id, "a")
    page = graph.pages["costs"]
    for tile in [each for each in page.tiles.values()
                 if each.node_id == total.id]:
        graph.remove_tile("costs", tile.id)
    graph.add_tile("costs", Tile(id="shown", node_id=shown.id,
                                 rect=(0, 0, 300, 150)))
    shop.window.engine.run_all()
    shop.idle()
    assert shop.keeping.save()
    shop.idle()
    _refreshing(shop)
    shop.window.app_view._stop()
    shop.unmake("wait")
    shop.idle()
    assert total.dirty and shown.dirty
    shop.ran.clear()
    assert shop.keeping.save()
    shop.idle()
    assert shop.ran == ["Total", "Shown"]
    filed = shop.on_file(registry)
    assert filed.total() == (30039, True)
    assert not filed.step("Shown").dirty
    assert filed.cache.outputs_for(shown.id) == {"value": 30039}


def _refreshing(shop):
    (shop.folder / "sales.csv").write_text("region,n\nNorth,10\nSouth,20\n")
    shop.make("wait")
    shop.refresh()
    shop.qtbot.waitUntil(lambda: "Total" in shop.ran, timeout=WAIT)


def test_closing_during_a_refresh(shop, asked, registry, held_up):
    _refreshing(shop)
    held_up.then = lambda _dialog: shop.unmake("wait")
    asked.answers = [cancel, save]
    assert not shop.window._confirm_discard()
    assert asked.questions[0].news.startswith("Refresh is still going (")
    assert shop.window.app_view.fresh.running
    assert shop.window._confirm_discard()
    assert held_up.said == ["Waiting for Refresh to finish."]
    assert shop.on_file(registry).total() == (30039, True)


def test_whoever_will_not_wait_is_not_asked_to_again(shop, asked, registry,
                                                     held_up):
    _refreshing(shop)
    held_up.then = lambda dialog: dialog.cancel()
    asked.answers = [save]
    assert shop.window._confirm_discard()
    assert held_up.said == ["Waiting for Refresh to finish."]
    shop.unmake("wait")
    filed = shop.on_file(registry)
    assert filed.total() == (3039, False)
    # the next save waits as ever
    shop.idle()
    held_up.then = lambda _dialog: None
    assert shop.keeping.save()
    shop.idle()
    assert shop.on_file(registry).total() == (30039, True)


def test_save_during_a_refresh_writes_what_there_is(shop, registry, held_up):
    shop.enter("Target", 5)
    shop.idle()
    shop.ran.clear()
    _refreshing(shop)
    assert shop.keeping.save()
    shop.qtbot.waitUntil(lambda: shop.window._cache_save_signals is None,
                         timeout=WAIT)
    assert not held_up.said and shop.window.app_view.fresh.running
    filed = shop.on_file(registry)
    assert filed.value("Target") == 5 and filed.total() == (3059, False)
    shop.unmake("wait")
    shop.idle()
    assert shop.total() == 30059 and shop.keeping.to_keep()


# -------------------------------------------------------- others, and nobody

def test_the_question_about_the_file_comes_once_and_last(
        shop, asked, registry):
    theirs = shop.on_file(registry)
    theirs.graph.set_param(theirs.step("Where").id, "value", "There")
    cp.write_project(shop.path, cp.plan_project_save(theirs.graph,
                                                     theirs.cache))
    before = _bytes(shop)
    shop.pick("North")
    shop.enter("Target", 5)
    shop.goal(6, 5)
    shop.idle()
    asked.answers = [save_without("Target"), -1]        # and then Cancel
    assert not shop.window._confirm_discard()
    assert len(asked.questions) == 1
    assert asked.others == ["Saved Meanwhile"]
    assert _bytes(shop) == before and shop.value("Target") == 5
    asked.answers = [save, 1]                           # mine
    assert shop.window._confirm_discard()
    assert len(asked.questions) == 2 and len(asked.others) == 2
    filed = shop.on_file(registry)
    assert filed.value("Target") == 5 and filed.value("Where") == "Here"
    assert filed.total() == (3061, True)


def test_a_flow_without_a_file(shop, asked, registry, tmp_path, monkeypatch):
    shop.window._project_path = None
    shop.keeping.opened(None)
    shop.enter("Target", 5)
    shop.idle()
    chosen = [""]
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *_args: (chosen[0], ""))
    asked.answers = [save, save]
    assert not shop.window._confirm_discard()       # no file was chosen
    assert asked.questions[0].title == "Keep the new figures?"
    chosen[0] = shop.path = str(tmp_path / "Mine.flograph")
    assert shop.window._confirm_discard()
    assert shop.on_file(registry).total() == (3059, True)


def test_another_flow_opened_over_it(shop, asked, registry, tmp_path, qtbot):
    (tmp_path / "other").mkdir()
    other = write(tmp_path / "other" / "other.flograph", registry, qtbot)
    shop.window.confirm_close = True
    shop.enter("Target", 5)
    shop.idle()
    asked.answers = [cancel, save]
    assert not shop.window.open_path(str(other))
    assert shop.value("Target") == 5
    assert shop.window.open_path(str(other))
    assert shop.window._project_path == str(other)
    assert not shop.keeping.to_keep() and shop.value("Target") == 3
    assert shop.on_file(registry).total() == (3059, True)
    shop.window.confirm_close = False


def test_what_is_put_in_survives_flograph_and_a_pick_does_not(shop):
    """Windows shuts down, say, and nobody answers the question."""
    before = _bytes(shop)
    shop.window.start_recovery()
    shop.pick("North")
    shop.enter("Target", 5)
    keeper = shop.window.recovery_keeper
    assert keeper.keep_now() and shop.value("Region", "selected")
    copy = keeper._copy.path.read_text(encoding="utf-8").splitlines()[1]
    params = {node["label"]: node["params"]
              for node in json.loads(copy)["graph"]["nodes"]}
    assert params["Target"]["value"] == 5
    assert not params["Region"].get("selected")
    assert _bytes(shop) == before
    keeper.finish()


def test_what_was_brought_back_is_not_lost_at_the_next_close(
        shop, asked, registry):
    graph = serialization.load(shop.path, registry)
    graph.set_param(shop.step("Target").id, "value", 7)
    shop.window.show_unsaved_graph(graph, str(shop.path), "", "Recovered")
    shop.idle()
    assert shop.window.app_view.on and shop.value("Target") == 7
    asked.answers = [cancel, save]
    assert not shop.window._confirm_discard()
    assert shop.window._confirm_discard() and len(asked.questions) == 2
    assert shop.on_file(registry).value("Target") == 7


def test_leaving_the_app_view_with_something_unsaved(shop, asked, registry,
                                                     monkeypatch):
    shop.pick("North")
    shop.enter("Target", 5)
    shop.idle()
    shop.window.app_view.leave()
    shop.idle()
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *_args: QMessageBox.Save)
    assert shop.window._confirm_discard() and not asked.questions
    filed = shop.on_file(registry)
    assert filed.value("Target") == 5 and filed.total() == (3059, True)
    assert not filed.value("Region", "selected")


def test_a_change_from_the_editing_window_is_named(shop, asked):
    shop.window.app_view.leave()
    shop.window.undo_stack.push(SetLabelCommand(
        shop.graph, shop.step("Where").id, "Place"))
    shop.window.app_view.enter()
    assert shop.stack.others
    asked.answers = [dont_save]
    assert shop.window._confirm_discard() and len(asked.questions) == 1
