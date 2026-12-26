"""What the window says when Run had nothing to do, or found a source file
changed or missing (flograph issue #144)."""
import threading
import time

import pytest

from flograph import sources
from flograph.core import NodeInstance, NodeRegistry, NodeStatus, parse_spec
from flograph.engine import scheduler
from flograph.ui import mainwindow
from flograph.ui.commands import SetFrozenCommand


def _window(qtbot):
    registry = NodeRegistry()
    registry.load_builtins()
    win = mainwindow.MainWindow(registry)
    qtbot.addWidget(win)
    return win


@pytest.fixture
def opened(qtbot, tmp_path):
    """A window over Read CSV -> Show Table, already run."""
    path = tmp_path / "sales.csv"
    path.write_text("n\n1\n")
    win = _window(qtbot)
    read = win.graph.add_node(win.registry.instantiate("flograph.io.read_csv"))
    shown = win.graph.add_node(
        win.registry.instantiate("flograph.viz.show_table"))
    win.graph.set_param(read.id, "path", str(path))
    win.graph.connect(read.id, "table", shown.id, "table")
    win.engine.cancel()
    _run(qtbot, win)
    return win, read, shown, path


def _run(qtbot, win):
    win.action_run.trigger()
    qtbot.waitUntil(lambda: not win.engine.active, timeout=20000)


def test_closing_sees_out_the_notes_of_which_files_were_used(qtbot, opened):
    win, *_ = opened
    noted = []

    def note():
        time.sleep(0.3)
        noted.append(1)

    sources.confirm([("watch", note)], lambda *_: None)
    win.confirm_close = False
    win.close()
    assert noted == [1]


def test_nothing_to_do_is_said_with_the_time_of_the_sources(qtbot, opened):
    win, _read, _shown, _path = opened
    _run(qtbot, win)
    said = win.status_message()
    assert said.startswith("Everything is up to date. Sources last read ")
    assert time.strftime("%H:") in said or ":" in said


def test_a_changed_file_is_named_when_the_run_ends(qtbot, opened):
    win, read, shown, path = opened
    path.write_text("n\n1\n2\n")
    _run(qtbot, win)
    assert len(win.engine.cache.outputs_for(shown.id)["table"]) == 2
    assert win.status_message().startswith(
        "Run finished · read again because its file had changed: Read CSV")
    _run(qtbot, win)
    assert "read again" not in win.status_message()


@pytest.mark.parametrize("fails", [False, True])
def test_no_file_is_said_to_have_changed_that_may_not_have(
        qtbot, opened, monkeypatch, fails):
    """A flow from before steps wrote down what they read, and that doesn't
    say when it was run either. Or the look at the file went wrong."""
    win, *_ = opened
    win.engine.cache.reads.clear()
    win.engine.history.clear()
    with monkeypatch.context() as patched:
        if fails:
            patched.setattr(sources, "from_before", lambda *_, **__: 1 / 0)
        _run(qtbot, win)
    assert win.status_message() == (
        "Run finished · Read CSV was run again, to be sure")
    _run(qtbot, win)
    assert win.status_message().startswith("Everything is up to date.")


def test_a_step_that_goes_by_the_date_says_that_instead(
        qtbot, opened, monkeypatch):
    from flograph import sources
    win, read, _shown, path = opened
    today = win.graph.add_node(win.registry.instantiate("flograph.input.date"))
    win.graph.set_label(today.id, "As of")
    _run(qtbot, win)
    monkeypatch.setattr(sources, "_tick",
                        lambda what, real=sources._tick: [real(what)[0] + 1])
    _run(qtbot, win)
    assert win.status_message() == (
        "Run finished · run again because the date has changed: As of")
    path.write_text("n\n1\n2\n")
    monkeypatch.setattr(sources, "_tick",
                        lambda what, real=sources._tick: [real(what)[0] + 1])
    _run(qtbot, win)
    assert win.status_message() == (
        "Run finished · read again because its file had changed: Read CSV · "
        "run again because the date has changed: As of")


def test_a_missing_file_is_named_and_its_result_kept(qtbot, opened):
    win, _read, shown, path = opened
    path.unlink()
    _run(qtbot, win)
    assert win.status_message() == (
        "Nothing new to run · file not found for Read CSV, so its last "
        "result was kept")
    assert len(win.engine.cache.outputs_for(shown.id)["table"]) == 1


def test_the_line_goes_by_what_matters_and_then_down_the_canvas(
        qtbot, opened):
    """A narrow window cuts the end off, so what could not be read is first,
    and the whole line is there to hover over."""
    win, read, _shown, path = opened
    readers = [read]
    for name, y in (("Third", 900), ("Second", 600), ("First", 300)):
        node = win.graph.add_node(win.registry.instantiate(
            "flograph.io.read_csv", pos=(0, y)))
        win.graph.set_label(node.id, name)
        file = path.with_name(f"{name}.csv")
        file.write_text("n\n1\n")
        win.graph.set_param(node.id, "path", str(file))
        readers.append(node)
    _run(qtbot, win)
    path.write_text("n\n1\n2\n")
    for name in ("Third", "First"):
        path.with_name(f"{name}.csv").unlink()
    path.with_name("Second.csv").write_text("n\n5\n")
    _run(qtbot, win)
    assert win.status_message() == (
        "Run finished · file not found for First, Third, so their last "
        "results were kept · read again because its file had changed: "
        "Read CSV, Second")
    assert win._status_label.toolTip() == win.status_message()


def test_a_source_that_failed_was_not_read_again(qtbot, opened):
    win, read, shown, path = opened
    path.write_bytes(b"")
    _run(qtbot, win)
    assert win.status_message() == (
        "Run finished with errors: 1 step stopped, 1 more waits for it · Read "
        "CSV could not be read, so the last results were kept · F8 goes "
        "through what stopped")
    # with nothing kept there is nothing to say about it
    win.graph.set_param(read.id, "sep", ";")
    _run(qtbot, win)
    assert win.status_message() == (
        "Run finished with errors: 1 step stopped, 1 more waits for it · F8 "
        "goes through what stopped")


def test_what_was_left_out_is_counted(qtbot, opened):
    win, read, shown, _path = opened
    win.graph.set_active(shown.id, False)
    win.graph.mark_dirty(shown.id)
    _run(qtbot, win)
    assert win.status_message() == "Nothing ran: 1 node is switched off"
    win.graph.set_active(shown.id, True)
    win.graph.set_active(read.id, False)
    _run(qtbot, win)
    assert win.status_message() == (
        "Nothing ran: 1 node is switched off, and 1 more wait for that")


def test_there_is_no_everything_else_when_all_of_it_was_left_out(
        qtbot, opened):
    win, read, shown, _path = opened
    for node in (read, shown):
        win.graph.set_active(node.id, False)
    _run(qtbot, win)
    assert win.status_message() == "Nothing ran: 2 nodes are switched off"


def test_up_to_date_says_what_it_did_not_ask(qtbot, opened):
    win, read, shown, _path = opened
    win.graph.set_manual(shown.id, True)
    _run(qtbot, win)
    said = win.status_message()
    assert said.startswith("Everything else is up to date. Sources last read ")
    assert said.endswith(" · 1 node runs only when asked")
    win.engine.run_to(read.id)
    assert win.status_message().startswith("Read CSV is up to date")


def test_an_empty_flow(qtbot):
    win = _window(qtbot)
    win.engine.run_all()
    assert win.status_message() == "There is nothing to run yet"


def test_a_slow_drive_shows_and_can_be_stopped(qtbot, opened, monkeypatch):
    win, _read, _shown, _path = opened
    monkeypatch.setattr(scheduler, "CHECK_PATIENCE_S", 0.01)
    release = threading.Event()
    real = sources.compare
    monkeypatch.setattr(sources, "compare", lambda record, memo=None: (
        release.wait(10), real(record, memo))[1])
    win.action_run.trigger()
    assert win.status_message() == mainwindow.CHECKING_SOURCES
    assert win.action_cancel.isEnabled() and not win.action_run.isEnabled()
    win.action_cancel.trigger()
    assert win.status_message() == ""
    assert win.action_run.isEnabled() and not win.action_cancel.isEnabled()
    win.action_run.trigger()
    release.set()
    qtbot.waitUntil(lambda: not win.engine.active, timeout=10000)
    assert win.status_message().startswith("Everything is up to date")
    assert win.action_run.isEnabled() and not win.action_cancel.isEnabled()


def _stuck(monkeypatch):
    """Every look at a file waits for the event this returns."""
    monkeypatch.setattr(scheduler, "CHECK_PATIENCE_S", 0.01)
    release = threading.Event()
    real = sources.compare
    monkeypatch.setattr(sources, "compare", lambda record, memo=None: (
        release.wait(10), real(record, memo))[1])
    return release


def test_saving_meanwhile_gives_the_line_back(qtbot, opened, monkeypatch):
    win, _read, _shown, path = opened
    release = _stuck(monkeypatch)
    win.action_run.trigger()
    win._project_path = str(path.with_name("p.flograph"))
    assert win._save()
    qtbot.waitUntil(lambda: win._cache_save_signals is None, timeout=10000)
    assert win.status_message() == mainwindow.CHECKING_SOURCES
    win.action_cancel.trigger()
    release.set()
    assert win.status_message() == ""


@pytest.mark.parametrize("again", [False, True])
def test_a_project_hears_nothing_of_the_last_ones_run(
        qtbot, opened, monkeypatch, again):
    """Something Stop could not end is still going. It is not this flow's,
    even when this is the same project opened again."""
    win, read, _shown, path = opened
    gate = path.with_name("gate")
    stuck = win.graph.add_node(NodeInstance.create(parse_spec(f"""
NODE = {{"label": "Query", "category": "Test", "inputs": [],
        "outputs": [("value", "any")]}}
def run(ctx):
    import os, time
    while not os.path.exists({str(gate)!r}):
        time.sleep(0.01)
    return 1
""", "user.query")))
    win._project_path = str(path.with_name("p.flograph"))
    assert win._save()
    qtbot.waitUntil(lambda: win._cache_save_signals is None, timeout=10000)
    win.engine.run_to(stuck.id)
    qtbot.waitUntil(lambda: stuck.status == NodeStatus.RUNNING, timeout=10000)
    if again:
        assert win.open_path(win._project_path, confirm=False)
    else:
        win.confirm_close = False
        win._new_project()
    assert "Query" not in win.status_message()
    said = []
    monkeypatch.setattr(win, "show_status", lambda line, *_: said.append(line))
    gate.write_text("")
    qtbot.waitUntil(lambda: not win.engine.abandoned_nodes, timeout=10000)
    qtbot.wait(50)
    assert not [line for line in said if "Stopped" in line]


def test_a_run_for_one_project_does_not_start_in_the_next(
        qtbot, opened, monkeypatch):
    """Another one was opened while the first one's files were looked at."""
    win, read, shown, path = opened
    project = path.with_name("same flow.flograph")
    win._project_path = str(project)
    assert win._save()
    qtbot.waitUntil(lambda: win._cache_save_signals is None, timeout=10000)
    release = _stuck(monkeypatch)
    win.action_run.trigger()
    assert win.engine.checking
    assert win.open_path(str(project), confirm=False)
    win.graph.mark_dirty(shown.id)
    started = []
    win.engine.node_started.connect(lambda nid, *_: started.append(nid))
    release.set()
    qtbot.wait(300)
    assert not win.engine.active and started == []
    assert win.action_run.isEnabled() and not win.action_cancel.isEnabled()


@pytest.mark.parametrize("stopped", [False, True])
def test_stop_stays_there_while_the_files_are_still_looked_at(
        qtbot, opened, monkeypatch, stopped):
    """A slider's own run came and went meanwhile, and its end put Run back."""
    win, _read, shown, _path = opened
    release = _stuck(monkeypatch)
    win.action_run.trigger()
    win.engine.refresh([shown.id])
    ended = []
    win.engine.run_finished.connect(ended.append)
    win.engine.request_run([shown.id])
    qtbot.waitUntil(lambda: ended == [True], timeout=10000)
    assert win.engine.checking
    assert win.action_cancel.isEnabled() and not win.action_run.isEnabled()
    # for as long as it takes, and no longer
    assert win.status_message().endswith(mainwindow.CHECKING_SOURCES)
    assert not win._status_timer.isActive()
    if stopped:
        win.action_cancel.trigger()
        assert win.status_message() == ""
    release.set()
    qtbot.waitUntil(lambda: not win.engine.active, timeout=10000)
    assert mainwindow.CHECKING_SOURCES not in win.status_message()
    assert win.action_run.isEnabled() and not win.action_cancel.isEnabled()


@pytest.mark.parametrize("drops", [False, True])
def test_what_was_out_of_date_is_so_after_reopening(qtbot, opened, drops):
    """The file was half written at the last Run, and the project was saved
    like that. It said Everything is up to date on the next Run, for good."""
    win, read, shown, path = opened
    win.graph.set_drop_output(read.id, drops)
    path.write_bytes(b"")
    _run(qtbot, win)
    assert read.dirty and shown.dirty
    project = path.with_name("p.flograph")
    win._project_path = str(project)
    assert win._save()
    qtbot.waitUntil(lambda: win._cache_save_signals is None, timeout=10000)
    assert win.open_path(str(project), confirm=False)
    read, shown = (win.graph.nodes[n.id] for n in (read, shown))
    assert read.dirty and shown.dirty
    # its light is that of a result, hollow for not being a current one
    assert shown.status == NodeStatus.DONE
    assert len(win.engine.cache.outputs_for(shown.id)["table"]) == 1
    assert "already out of date" in win.status_message()
    path.write_text("n\n1\n2\n3\n")
    _run(qtbot, win)
    assert len(win.engine.cache.outputs_for(shown.id)["table"]) == 3


@pytest.mark.parametrize("why", ["setting", "file"])
def test_a_frozen_step_on_an_older_result_is_so_after_reopening(
        qtbot, opened, why):
    """It came back with a plain pin, as up to date as the rest."""
    win, read, shown, path = opened
    win.undo_stack.push(SetFrozenCommand(win.graph, shown.id, True))
    if why == "setting":
        win.graph.set_param(read.id, "sep", ";")
    else:
        path.write_text("n\n1\n2\n")
    _run(qtbot, win)
    assert "1 frozen node is on an older result: Show Table" \
        in win.status_message()
    project = path.with_name("p.flograph")
    win._project_path = str(project)
    assert win._save()
    qtbot.waitUntil(lambda: win._cache_save_signals is None, timeout=10000)
    assert win.open_path(str(project), confirm=False)
    read, shown = (win.graph.nodes[n.id] for n in (read, shown))
    assert shown.dirty and not read.dirty
    assert win.scene.node_items[shown.id].pin_stale
    _run(qtbot, win)
    said = win.status_message()
    assert said.startswith("Everything else is up to date")
    assert said.endswith("1 frozen node is on an older result")
