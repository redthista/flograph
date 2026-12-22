"""Stopping an install stops what the install started, too.

pip runs a package's build in processes of its own. Killing only pip left
those going after the window said the install was over.
"""
import sys

import psutil
import pytest

from flograph import packages
from flograph.ui import packages_dialog

#: an "installer" that starts a "build", says who it is, and waits
INSTALLER = """
import subprocess, sys, time
build = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
print("build", build.pid, "ready", flush=True)
if len(sys.argv) > 1:
    print(sys.argv[1], end="", flush=True)
time.sleep(60)
"""


@pytest.fixture
def installing(qtbot, monkeypatch):
    """A dialog part-way through an install, and every process of it."""
    monkeypatch.setattr(packages, "list_installed", lambda: [])
    dialog = packages_dialog.PackagesDialog()
    qtbot.addWidget(dialog)
    # neither a real index nor its login window belongs in this
    monkeypatch.setattr(dialog, "_retry_after_sign_in", lambda refused: None)
    started = []

    def start(says=""):
        monkeypatch.setattr(
            packages, "build_command",
            lambda *a, **kw: [sys.executable, "-c", INSTALLER,
                              *([says] if says else [])])
        killed = []
        real = packages_dialog.end_process_tree

        def spy(pid):
            root = psutil.Process(pid)
            started.extend([root, *root.children(recursive=True)])
            killed.append(pid)
            real(pid)

        monkeypatch.setattr(packages_dialog, "end_process_tree", spy)
        dialog._run_installer("install", ["something"])
        qtbot.waitUntil(lambda: "ready" in dialog._run_output, timeout=20000)
        if not killed:
            root = psutil.Process(dialog._process.processId())
            started.extend([root, *root.children(recursive=True)])
        assert len(started) >= 2
        return dialog

    yield start, started
    for process in started:
        try:
            process.kill()
        except psutil.NoSuchProcess:
            pass
    if dialog._process is not None:
        dialog._process.waitForFinished(5000)


def _gone(process) -> bool:
    try:
        return (not process.is_running()
                or process.status() == psutil.STATUS_ZOMBIE)
    except psutil.NoSuchProcess:    # it went between the two questions
        return True


def _all_gone(processes) -> bool:
    return all(_gone(process) for process in processes)


def test_cancel_ends_the_build_as_well(qtbot, installing):
    start, processes = installing
    dialog = start()
    dialog._cancel_btn.click()
    qtbot.waitUntil(lambda: _all_gone(processes), timeout=5000)
    qtbot.waitUntil(lambda: not dialog.busy, timeout=5000)
    assert not dialog._cancel_btn.isEnabled()


def test_closing_the_window_ends_the_build_as_well(qtbot, installing):
    start, processes = installing
    dialog = start()
    dialog.show()
    dialog.close()
    qtbot.waitUntil(lambda: _all_gone(processes), timeout=5000)


def test_a_login_prompt_ends_the_build_as_well(qtbot, installing):
    start, processes = installing
    start(says="User for pypi.example.com: ")
    qtbot.waitUntil(lambda: _all_gone(processes), timeout=5000)
