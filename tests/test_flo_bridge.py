"""What Flo's worker sends through, and who lets go of it (flograph issue
#178): never deleted while the worker is out, and never taken apart on the
worker's thread."""
import gc
import threading
import weakref

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt
from PySide6.QtGui import QUndoStack
from PySide6.QtWidgets import QWidget
from shiboken6 import delete, isValid

from flograph.core.graph import Graph
from flograph.flo.agent import Event
from flograph.llm import profiles, wire
from flograph.llm.profiles import ProfileSet
from flograph.ui.flo import FloPanel, bridge as bridge_mod
from flograph.ui.flo.bridge import Retired, TurnBridge

from tests.test_flo import BUILD
from tests.test_flo_panel import (  # noqa: F401 — fixtures
    LOCAL, ScriptedModel, settings, user_dir,
)
from tests.test_llm_stream import _SSE


def _panel(registry, settings):  # noqa: F811
    profiles.save(ProfileSet([LOCAL], LOCAL.id))
    return FloPanel(Graph(), registry, QUndoStack(), None, settings=settings)


def _all_over(qtbot):
    qtbot.waitUntil(lambda: not bridge_mod._out, timeout=5000)


def _deleted_now():
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.fixture
def held_mid_send(qtbot):
    """A worker stopped in the middle of sending, until told to go on."""
    inside, go_on = threading.Event(), threading.Event()

    def hold(*_args):               # on the worker's thread, inside its send
        inside.set()
        go_on.wait(10)

    def begin(bridge, work=None):
        bridge.said.connect(hold, Qt.DirectConnection)
        thread = bridge.start(work or (lambda: bridge.tell("word")))
        assert inside.wait(5)
        return thread

    yield begin, go_on
    go_on.set()
    _all_over(qtbot)


class TestTheBridgeOutlivesItsWorker:
    def test_its_owner_going_leaves_it_be_and_closes_it(self, held_mid_send):
        begin, _go_on = held_mid_send
        owner = QObject()
        bridge = TurnBridge(owner)
        begin(bridge)
        owner.deleteLater()
        _deleted_now()
        assert not isValid(owner)
        assert isValid(bridge)      # the worker is still sending through it
        assert bridge.closed

    def test_a_new_chat_leaves_it_be(self, qtbot, monkeypatch, registry,
                                     settings, user_dir, held_mid_send):  # noqa: F811
        begin, go_on = held_mid_send
        ScriptedModel(monkeypatch, ["hello"])
        panel = _panel(registry, settings)
        qtbot.addWidget(panel)
        assert panel._ensure_chat()
        bridge = panel.bridge
        begin(bridge, lambda: bridge.tell(Event("text", detail="old answer")))
        panel.new_chat()
        _deleted_now()
        assert panel.bridge is None
        assert isValid(bridge) and bridge.closed
        # the word on its way meanwhile is not the new chat's
        go_on.set()
        _all_over(qtbot)
        assert not panel._live_raw and not panel._live_timer.isActive()

    def test_nobody_else_need_hold_it(self, qtbot, held_mid_send):
        begin, go_on = held_mid_send
        bridge = TurnBridge()
        gone = weakref.ref(bridge)
        thread = begin(bridge, lambda told=bridge.tell: told("word"))
        del bridge
        gc.collect()
        assert gone() is not None and isValid(gone())
        go_on.set()
        qtbot.waitUntil(lambda: gone() is None, timeout=5000)
        assert not thread.is_alive() and not bridge_mod._out


class TestTheWindowLetsGo:
    @pytest.mark.parametrize("ends", ["well", "badly"])
    def test_what_the_worker_was_given_goes_on_the_windows_thread(
            self, qtbot, ends):
        class Held:
            pass

        held, went_on = Held(), []
        weakref.finalize(
            held, lambda: went_on.append(threading.current_thread()))
        bridge, heard = TurnBridge(), []
        bridge.finished.connect(heard.append)
        bridge.failed.connect(heard.append)

        def work(held=held):
            if ends == "badly":
                raise ValueError("no")
            return "done"

        thread = bridge.start(work)
        del held, work              # the worker's now, but for the bridge
        thread.join(5)
        assert not went_on          # over, and it took nothing with it
        qtbot.waitUntil(lambda: bool(went_on), timeout=5000)
        assert went_on == [threading.main_thread()]
        assert heard == ["done" if ends == "well" else "ValueError: no"]


    @pytest.mark.parametrize("ends", ["well", "badly"])
    def test_a_turn_that_worked_in_the_window_lets_go_too(self, qtbot, ends):
        """Every real turn does: it opens and closes an undo step there. The
        collector may run on any thread, so nothing may be left for it."""
        def job():
            if ends == "badly":
                raise ValueError("no")

        owner = QObject()
        bridge, went_on = TurnBridge(owner), []
        gone = weakref.ref(bridge)
        weakref.finalize(
            bridge, lambda: went_on.append(threading.current_thread()))

        def work(on_ui=bridge.on_ui):
            try:
                on_ui(job)
            except ValueError:
                pass

        bridge.start(work)
        del bridge, work
        _all_over(qtbot)
        collector = threading.Thread(target=gc.collect)
        collector.start()
        collector.join()
        assert gone() is None
        assert went_on == [threading.main_thread()]

    def test_a_worker_that_ends_after_qt_has_gone_says_nothing(
            self, qtbot, monkeypatch):
        """At exit PySide deletes what is left while a worker may be out. What
        it printed then, as Python was closing, ended the process with an
        error."""
        monkeypatch.setattr(bridge_mod, "_out", {})
        monkeypatch.setattr(bridge_mod, "_letting_go", bridge_mod._LetGo())
        said, go_on = [], threading.Event()
        monkeypatch.setattr(threading, "excepthook", said.append)
        thread = TurnBridge().start(lambda: go_on.wait(10))
        delete(bridge_mod._letting_go)
        go_on.set()
        thread.join(5)
        assert not thread.is_alive() and not said


class TestAClosedBridge:
    def test_tells_the_panel_nothing_more(self, qtbot):
        bridge, heard = TurnBridge(), []
        bridge.said.connect(heard.append)
        bridge.tell(1)
        bridge.close()
        with pytest.raises(Retired):
            bridge.tell(2)
        assert heard == [1]

    def test_ends_a_turn_that_is_still_writing(self, qtbot):
        bridge, heard, wrote = TurnBridge(), [], []
        bridge.finished.connect(heard.append)
        bridge.failed.connect(heard.append)
        started = threading.Event()

        def work():
            while True:
                bridge.tell("word")
                wrote.append(1)
                started.set()

        thread = bridge.start(work)
        assert started.wait(5)
        bridge.close()
        thread.join(5)
        assert not thread.is_alive()
        _all_over(qtbot)
        assert heard == []


class _Held(_SSE):
    """An answer that stops after its first word until told to go on."""

    def __init__(self, *words):
        super().__init__([{"choices": [{"delta": {"content": w}}]}
                          for w in words])
        self.begun, self.go_on = threading.Event(), threading.Event()

    def iter_lines(self):
        for index, line in enumerate(self._lines):
            if index == 2:
                self.begun.set()
                self.go_on.wait(10)
            yield line


class TestAChatThatWasDropped:
    """Through the panel, as New chat, Open and closing the window do it."""

    def test_its_words_stay_out_of_the_next(
            self, qtbot, monkeypatch, registry, settings, user_dir):  # noqa: F811
        old, new = _Held("old ", "answer"), _Held("new ", "answer")
        answers = [old, new]
        monkeypatch.setattr(wire, "_post_stream", lambda *a: answers.pop(0))
        panel = _panel(registry, settings)
        qtbot.addWidget(panel)
        assert panel.send("first")
        first, = bridge_mod._out
        qtbot.waitUntil(lambda: panel._live_raw == "old ", timeout=5000)
        panel.new_chat()
        assert panel.send("second")
        qtbot.waitUntil(lambda: panel._live_raw == "new ", timeout=5000)
        old.go_on.set()
        qtbot.waitUntil(lambda: first not in bridge_mod._out, timeout=5000)
        assert panel._live_raw == "new " and panel._busy
        new.go_on.set()
        qtbot.waitUntil(lambda: not panel._busy, timeout=5000)

    def test_its_error_stays_out_of_the_next(
            self, qtbot, registry, settings, user_dir):  # noqa: F811
        panel = _panel(registry, settings)
        qtbot.addWidget(panel)
        assert panel._ensure_chat()
        late = threading.Thread(target=panel.bridge.failed.emit, args=("no",))
        late.start()
        late.join()                 # on its way, and not yet delivered
        panel.new_chat()
        qtbot.wait(20)
        assert not panel.findChildren(QWidget, "flo_error")

    def test_a_panel_that_goes_takes_its_turn_with_it(
            self, qtbot, monkeypatch, registry, settings, user_dir):  # noqa: F811
        model = ScriptedModel(monkeypatch, BUILD)
        answer, asked, go_on = model.post, threading.Event(), threading.Event()

        def post(*args):
            if len(model.bodies) == 2:      # the flow half built
                asked.set()
                go_on.wait(10)
            return answer(*args)

        monkeypatch.setattr(wire, "_post", post)
        panel = _panel(registry, settings)
        graph = panel.graph
        assert panel.send("build it")
        qtbot.waitUntil(asked.is_set, timeout=5000)
        built = len(graph.nodes)
        panel.deleteLater()
        _deleted_now()
        go_on.set()
        _all_over(qtbot)
        assert len(graph.nodes) == built and len(model.bodies) == 3

    @pytest.mark.parametrize("confirm", [True, False])
    def test_it_starts_no_new_request(
            self, qtbot, monkeypatch, registry, settings, user_dir,  # noqa: F811
            confirm):
        """Dropped just before a request goes."""
        model = ScriptedModel(monkeypatch, ["hello"])
        panel = _panel(registry, settings)
        qtbot.addWidget(panel)
        panel.action_confirm.setChecked(confirm)
        about_to, go_on, before = (threading.Event(), threading.Event(),
                                   panel._before_send)

        def held(*args):
            about_to.set()
            go_on.wait(10)
            return before(*args)

        monkeypatch.setattr(panel, "_before_send", held)
        assert panel.send("hi")
        qtbot.waitUntil(about_to.is_set, timeout=5000)
        panel.new_chat()
        go_on.set()
        _all_over(qtbot)
        assert not model.bodies
