"""Which commands there are, and when. Every command of the window is in the
table below with where it can be given; one that isn't fails the test, so that
somebody has to say whether it is for a reader of the pages."""
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMenu

from flograph.core import Page, Tile
from flograph.core.serialization import graph_to_dict
from flograph.ui import mainwindow as mod
from flograph.ui import theme
from flograph.ui.canvas.shape_item import KIND_LABELS
from flograph.ui.mainwindow import MainWindow
from flograph.ui.properties.flow_panel import ORDERS

# Where a command can be given:
#   c  on the canvas            p  on a page that is being arranged
#   l  on a locked page         s  with the start screen in front of it all
#   a  in the app view          -  nowhere, in a window that is at rest
EVERYWHERE, EDITING, FLOW = "cplsa", "cpls", "cpl"

WHERE = {
    # File
    "New": EDITING,
    "Open…": EVERYWHERE,
    "Save": EVERYWHERE,
    "Save As…": EVERYWHERE,
    "Export Workflow…": EDITING,
    "Open Recent": EVERYWHERE,
    "Open Example": EDITING,
    "Start Screen": EDITING,
    "Create Desktop Shortcut…": EDITING,
    "Quit": EVERYWHERE,
    # Edit
    "Edit": FLOW,
    "Undo": FLOW + "a",
    "Redo": FLOW + "a",
    "Cut": FLOW + "a",
    "Copy": FLOW + "a",
    "Paste": FLOW + "a",
    "Duplicate": FLOW,
    "Rename Node": FLOW,
    "Bypass Node": "cp",
    "Select All": FLOW,
    "Find Node…": FLOW,
    "Add Frame": "cp",
    "Insert Shape": "cp",
    **dict.fromkeys(KIND_LABELS.values(), "cp"),
    "Align": "cp",
    "Align Left": "cp",
    "Align Top": "cp",
    "Distribute Horizontally": "cp",
    "Distribute Vertically": "cp",
    # Run
    "Run All": FLOW,
    "Run Selected": FLOW,
    "Cancel": "-",
    "Next Stopped Step": FLOW,
    "Schedule…": "-",               # turned on in Settings
    "Reset Selected Caches": FLOW,
    "Reset Caches": FLOW,
    # Tools
    "Statistics…": EDITING,
    "Settings…": EDITING,
    "Manage Packages…": EDITING,
    "Web Libraries…": EDITING,
    "Node Packs…": EDITING,
    "What This Flow Needs…": EDITING,
    "What Changed…": EVERYWHERE,
    "Files This Flow Reads…": EVERYWHERE,
    "Dates Like 03/04/2026 Are": "cp",
    **dict.fromkeys(ORDERS.values(), "cp"),
    "Flo Assistant": "-",           # turned on in Settings
    "AI Assistant Settings…": EDITING,
    "Secrets…": EDITING,
    "Theme Customiser…": EDITING,
    # View
    "Hide All Panels": EDITING,
    "Shortcuts on Title-Bar Buttons": EDITING,
    "Theme": EDITING,
    "Node Library": EDITING,
    "Properties": EDITING,
    "Code": EDITING,
    "Log": EDITING,
    "Navigator": EDITING,
    "Selection": EDITING,
    "Inspector": EDITING,
    # Help
    "Documentation": EVERYWHERE,
    "flograph on GitHub": EDITING,
    # the menus themselves
    **dict.fromkeys(("File", "Run", "Tools", "View", "Help"), EDITING),
    # the app view's own
    "Refresh": "a",
    "Stop": "-",
}
#: Not asked about one by one: what is in these goes by the menu itself
BY_THE_MENU = ("Open Recent", "Open Example", "Theme")


@pytest.fixture(autouse=True)
def quiet(tmp_path, monkeypatch):
    """No question and no window of its own while the keys are pressed."""
    path = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mod, "QSettings",
                        lambda *a, **k: QSettings(path, QSettings.IniFormat))
    for name in ("getOpenFileName", "getSaveFileName"):
        monkeypatch.setattr(mod.QFileDialog, name, lambda *a, **k: ("", ""))
    monkeypatch.setattr(QDialog, "exec", lambda self: 0)
    monkeypatch.setattr(QMenu, "exec", lambda self, *a: None)
    monkeypatch.setattr(MainWindow, "_show_docs", lambda self: None)


@pytest.fixture(params=[True, False], ids=["own frame", "system's frame"])
def window(request, qtbot, registry, tmp_path):
    settings = mod.QSettings("flograph", "flograph")
    settings.setValue("window/custom_frame", request.param)
    recent = tmp_path / "recent.flograph"
    recent.write_bytes(b"")
    settings.setValue("recent_files", [str(recent)])
    settings.sync()
    win = MainWindow(registry)
    win.confirm_close = False
    qtbot.addWidget(win)
    graph = win.graph
    node = graph.add_node(registry.instantiate("flograph.io.table"))
    for page in (Page(id="d", title="Board"),
                 Page(id="l", title="Locked", view_mode=True),
                 Page(id="r", title="Letter", kind="report")):
        graph.add_page(page)
    graph.add_tile("l", Tile(id="t", node_id=node.id, port="table",
                             rect=(0, 0, 400, 300)))
    win._rebuild_recent_menu()
    return win


def _name(action):
    return action.text().replace("&", "")


def _walk(actions, menus, found, inside=()):
    for action in actions:
        if action.isSeparator() or action in found:
            continue
        found[action] = inside
        if action in menus:         # never action.menu(): see AppView._below
            _walk(menus[action].actions(), menus, found,
                  (*inside, _name(action)))
    return found


def _commands(window):
    """Every command, with the names of the menus it is in."""
    menus = {menu.menuAction(): menu for menu in window.findChildren(QMenu)}
    views = [page.view for page in window._dashboard_pages.values()
             if hasattr(page, "view")]
    return _walk([*window._menu_root.actions(), *window.actions(),
                  *window.view.actions(), *window.app_view.bar.menu.actions(),
                  *(action for widget in (*window._dashboard_pages.values(),
                                          *views)
                    for action in widget.actions())], menus, {})


def _go(window, where):
    view = window.app_view
    if where == "a":
        view.enter()
    elif where == "s":
        window.show_start_screen()
    else:
        window.page_bar.select_page({"c": None, "p": "d", "l": "l"}[where])


def _check(window, where):
    wrong, found = [], _commands(window)
    for action, inside in found.items():
        if set(inside) & set(BY_THE_MENU):
            continue
        name = _name(action)
        if name not in WHERE:
            pytest.fail(f"Say in the table when {name!r} can be given, and "
                        f"put it into app_view.MENU if a reader needs it.")
        if action.isEnabled() is not (where in WHERE[name]):
            wrong.append(name)
    assert wrong == []


@pytest.mark.parametrize("where", "cplsa")
def test_every_command_is_where_it_belongs(window, where):
    _go(window, where)
    _check(window, where)


def test_what_is_in_the_table_is_in_the_window(window):
    window.app_view.enter()
    names = {_name(action) for action in _commands(window)}
    assert set(WHERE) - names == (set() if window._custom_frame else {
        "Shortcuts on Title-Bar Buttons"})


def test_nothing_comes_back_on_while_reading(window, qtbot, qapp):
    """The end of a run, a failed one, another theme, another page: each of
    them switches something somewhere."""
    _go(window, "a")
    window.engine.run_all()
    qtbot.waitUntil(lambda: not window.engine.active, timeout=20000)
    _check(window, "a")
    node = window.graph.add_node(window.registry.instantiate(
        "flograph.io.read_csv"))            # with no file, so it stops
    window.engine.run_targets([node.id])
    qtbot.waitUntil(lambda: not window.engine.active, timeout=20000)
    _check(window, "a")
    was = theme.current().name
    theme.apply_theme(qapp, "light" if theme.is_dark() else "dark")
    try:
        _check(window, "a")
    finally:
        theme.apply_theme(qapp, was)
    window.page_bar.select_page("r")
    _check(window, "a")
    window.show_status("")
    window._sync_start_screen_chrome()
    _check(window, "a")


def test_a_command_nobody_thought_of_is_off_while_reading(window):
    action = QAction("Something New", window)
    window._edit_menu.addAction(action)
    window.app_view.enter()
    assert not action.isEnabled()
    with pytest.raises(pytest.fail.Exception, match="Something New"):
        _check(window, "a")
    window.app_view.leave()
    assert action.isEnabled()


def test_all_is_back_after_leaving(window):
    _go(window, "c")
    before = {_name(a): a.isEnabled() for a in _commands(window)}
    window.app_view.enter()
    window.app_view.sync()
    window.app_view.leave()
    after = {_name(a): a.isEnabled() for a in _commands(window)}
    own = ("Refresh", "Stop")
    assert {n: on for n, on in after.items() if n not in own} == before
    assert not any(after[name] for name in own)


def test_locking_the_page_in_front_takes_effect_at_once(window):
    _go(window, "p")
    assert window.action_add_frame.isEnabled()
    window._set_page_view_mode("d", True)
    _check(window, "l")
    window._set_page_view_mode("d", False)
    _check(window, "p")


# ------------------------------------------------------------------ the keys

def _keys(window):
    """Every key that anything in the window answers to, and those a canvas or
    a page takes for itself."""
    keys = {k.toString() for action in window.findChildren(QAction)
            for k in action.shortcuts()}
    keys |= {k.key().toString() for k in window.findChildren(QShortcut)}
    keys |= {"Del", "Backspace", "F", "Space", "Tab", "Return", "Menu",
             "Ctrl+0", "Ctrl++", "Ctrl+-", "Ctrl+PgDown", "Ctrl+Tab"}
    return sorted(keys - {"", QKeySequence(QKeySequence.Quit).toString()})


def _press(widget, text):
    pressed = QKeySequence(text)[0]
    QTest.keyClick(widget, pressed.key(), pressed.keyboardModifiers())


def test_no_key_does_more_than_the_menu_says(window, qtbot, monkeypatch):
    """Each key is pressed on a page. Of the commands only those that are
    allowed go off, and nothing changes the flow or leads off the page."""
    window.resize(1200, 800)
    window.show()
    window.app_view.enter()
    window.page_bar.select_page("l")
    window.activateWindow()
    qtbot.waitUntil(lambda: QApplication.activeWindow() is window,
                    timeout=5000)
    ran = []
    monkeypatch.setattr(window.app_view.fresh, "start",
                        lambda: ran.append("Refresh"))
    for action in _commands(window):
        action.triggered.connect(
            lambda _=False, name=_name(action): ran.append(name))
    view = window._dashboard_pages["l"].view
    before = graph_to_dict(window.graph)
    for key in _keys(window):
        view.setFocus()
        ran.clear()
        _press(view, key)
        QApplication.processEvents()
        for name in ran:
            assert "a" in WHERE[name], f"{key} gave {name}"
        assert graph_to_dict(window.graph) == before, key
        assert window.undo_stack.isClean(), key
        assert window._current_page_id == "l" and window.app_view.on, key
        assert not window.start_screen_visible, key
        assert not [d for d in window._model_docks if not d.isHidden()], key


@pytest.mark.parametrize("name", [
    name for name, where in WHERE.items() if "a" in where
    and name not in ("Open Recent", "Quit")])
def test_a_key_of_the_app_view_works(window, qtbot, monkeypatch, name):
    """The window's own menu is gone there, and the keys must not go with the
    button it hangs on."""
    ran = []
    monkeypatch.setattr(window.app_view.fresh, "start", lambda: None)
    monkeypatch.setattr(window.keeping, "save", lambda: None)
    window.resize(1200, 800)
    window.show()
    window.app_view.enter()
    window.activateWindow()
    qtbot.waitUntil(lambda: QApplication.activeWindow() is window,
                    timeout=5000)
    [action] = [a for a in window.app_view.bar.menu.actions()
                if _name(a) == name]
    if action.shortcut().isEmpty():
        return
    action.triggered.connect(lambda: ran.append(name))
    front = window._dashboard_pages[window._current_page_id]
    front.setFocus()
    _press(getattr(front, "view", front), action.shortcut().toString())
    assert ran == [name]


def test_stop_is_there_while_something_runs(window, monkeypatch):
    view, done = window.app_view, []
    view.enter()
    monkeypatch.setattr(type(window.engine), "active",
                        property(lambda engine: True))
    view.sync()
    assert view.action_stop.isEnabled()
    assert not view.action_refresh.isEnabled()
    monkeypatch.setattr(window.engine, "cancel", lambda: done.append("run"))
    monkeypatch.setattr(view.fresh, "stop", lambda: done.append("refresh"))
    view.action_stop.trigger()              # what a pick had started
    monkeypatch.setattr(view.fresh, "running", True)
    view.action_stop.trigger()
    assert done == ["run", "refresh"]


def test_a_key_somebody_chose_for_run_all_is_refresh_s(window):
    window.action_run.setShortcut(QKeySequence("Ctrl+Return"))
    window.app_view.enter()
    assert window.app_view.action_refresh.shortcut() == \
        QKeySequence("Ctrl+Return")


def test_a_right_click_offers_no_panels(window, monkeypatch):
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QContextMenuEvent
    shown = []
    monkeypatch.setattr(QMenu, "popup", lambda menu, *a: shown.append(menu))
    monkeypatch.setattr(QMenu, "exec", lambda menu, *a: shown.append(menu))
    window.app_view.enter()
    assert window._dock_host.createPopupMenu() is None
    for widget in (window, getattr(window, "_title_bar", None),
                   window.app_view.bar):
        if widget is not None:
            QApplication.sendEvent(widget, QContextMenuEvent(
                QContextMenuEvent.Mouse, QPoint(300, 10), QPoint(300, 10)))
    assert shown == []
