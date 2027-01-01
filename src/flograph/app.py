"""Application entry point: QApplication, theme, registry, main window."""
from __future__ import annotations

import sys


def _matplotlib_available() -> bool:
    import importlib.util
    return importlib.util.find_spec("matplotlib") is not None


def _claim_windows_identity() -> None:
    """Tell Windows this process is flograph, not the interpreter running it.

    Until a process declares an explicit AppUserModelID, the taskbar reads
    its identity — and therefore its icon and its grouping — off the .exe
    that started it, which for us is python.exe. Declaring one makes the
    taskbar button use the window icon we set. Must happen before the first
    window exists.
    """
    if sys.platform != "win32":
        return
    import ctypes
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "flograph.flograph")
    except (AttributeError, OSError):
        pass  # an icon is not worth failing a launch over


def main(argv: list[str] | None = None) -> int:
    from PySide6.QtCore import QSettings, Qt, QTimer
    from PySide6.QtWidgets import QApplication

    from flograph import opening

    argv = sys.argv if argv is None else argv
    # must be set before the QApplication exists: the Show Plotly card embeds
    # Qt WebEngine, which needs shared GL contexts to composite
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    # also before it, and for the same reason — the engine reads its flags
    # once. Two copies of flograph open at once must not be two Chromiums
    # working in one directory; see ui/webprofile.
    from flograph.ui.webprofile import (
        claim_chromium_dirs, claim_engine_logging,
    )
    claim_chromium_dirs()
    claim_engine_logging()
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("flograph")
    app.setOrganizationName("flograph")
    # the desktop-file name is what a Linux dock matches a window against, so
    # the running app sits under its own launcher rather than beside it
    app.setDesktopFileName("flograph")
    _claim_windows_identity()
    from flograph.ui import window_frame
    from flograph.ui.splash import show_splash
    from flograph.ui.theme import apply_theme, stored_pref
    app.setWindowIcon(window_frame.app_icon())
    apply_theme(app, stored_pref(QSettings("flograph", "flograph")))
    file = opening.asked_for(argv[1:])
    splash = show_splash(file)

    # Only now what takes the time: the window, and all it stands on.
    if _matplotlib_available():
        import matplotlib
        matplotlib.use("QtAgg")  # before any pyplot import, GUI-safe backend
    from flograph import allowed
    from flograph.core import NodeRegistry
    from flograph.paths import user_data_dir, user_nodes_dir
    from flograph.ui.mainwindow import MainWindow

    registry = NodeRegistry()
    registry.load_builtins()
    registry.load_user_nodes(user_nodes_dir())
    registry.load_installed_packs(user_data_dir())

    # before the window writes anything to the settings: they tell whether
    # flograph has been used here, and for which flows
    allowed.begin(QSettings("flograph", "flograph"))
    window = MainWindow(registry)
    window.resize(1400, 900)
    window.show()
    if not file:
        _offer_what_was_open(window)
    splash.finish(window)
    del splash
    window.watch_for_stalls()
    window.start_recovery()
    # once the window is up and answering, so that a question has something to
    # sit in front of, and the picture is not in front of the question
    view = opening.view_asked_for(argv[1:])
    QTimer.singleShot(0, lambda: _begin(window, file, view))
    code = app.exec()
    _tear_down(window)
    return code


def _begin(window, file: str, view: str = "") -> None:
    """Open the flow that was asked for, and offer what an earlier session
    left unsaved."""
    from flograph.ui import ask_first

    def go_on() -> None:
        if file and ask_first.nothing_is_open(window) \
                and not window.front_page_visible:
            _offer_what_was_open(window)
        window.offer_recovery()
    try:
        # It can take that long that somebody has begun something else by
        # then: `open_path` asks before that is lost.
        if file:
            window.open_path(file, view=view)
    finally:
        ask_first.when_answered(window, go_on)


def _offer_what_was_open(window) -> None:
    """The start screen, rather than an empty canvas (O1)."""
    if window.start_screen_on_launch:
        window.show_start_screen()


def _tear_down(window) -> None:
    """Destroy the window while the application is still whole.

    Left alone, the window outlives `app.exec()` and is deleted by PySide's
    exit-time sweep, which visits every Python-owned object in no particular
    order. A web view (a Plotly card, a Web View card, a report renderer)
    frees GPU resources as it dies, and when the sweep reaches it after the
    GL state it leans on has gone, Qt WebEngine aborts the process with
    "Failed to restore OpenGL context after clean-up." — a crash on every
    close that hits it, after the user's work is saved but loud all the same
    (flograph issue #43). So the web views go first, then the window, and both
    before Python starts finalizing.

    Deleting them early is not enough on its own. To free a texture, Qt
    WebEngine saves whichever GL context is current, switches to its own,
    and afterwards makes the saved one current again on its saved surface.
    By now the window is closed and that surface is gone, so the switch back
    fails and *that* is the qFatal. With no context current there is nothing
    to switch back to and the step is skipped, so the current context is
    released before every deletion: deleting one view can leave its own
    context current for the next.

    Steps that still run are told to stop before any of it. Taking a large
    window apart beside steps that loop took ten seconds, all of it for work
    that nobody was waiting for.
    """
    import shiboken6
    from PySide6.QtCore import QCoreApplication, QEvent

    from flograph.engine.context import leaving
    from flograph.engine.worker import see_steps_out
    from flograph.ui.report.no_window import (delete_web_views,
                                              release_gl_context)

    leaving.set()           # see_steps_out clears it
    # views already handed to deleteLater die the ordinary way first
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    delete_web_views()
    if shiboken6.isValid(window):
        release_gl_context()
        shiboken6.delete(window)
    # A step may still be running, and must not outlive what it reports through.
    see_steps_out()
    # Nor a report's preview that is still being laid out. Not imported for
    # this: a window that never showed a report has none.
    layouts = sys.modules.get("flograph.ui.report.layout_job")
    if layouts is not None:
        layouts.see_layouts_out()
    # Nor what Windows is being asked about the schedules.
    asked = sys.modules.get("flograph.ui.windows_tasks")
    if asked is not None:
        asked.see_out()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


if __name__ == "__main__":
    raise SystemExit(main())
