"""What a step prints or logs reaches the window in batches, not one signal a
line: 50,000 lines held the window for three and a half seconds. The order in
the Log stays as it was, `flograph run` still prints every line, and the Log
says how many earlier lines it no longer holds."""
import gc
import subprocess
import sys
import threading
import types
import weakref

import pytest
from PySide6.QtCore import QObject, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import QToolButton, QWidget

from flograph.app import _tear_down
from flograph.core import (
    Graph, NodeInstance, NodeRegistry, parse_spec, serialization,
)
from flograph.engine import ExecutionEngine
from flograph.engine.context import CancellationToken
from flograph.engine.worker import NodeRunnable, WorkerSignals, _LineWriter
from flograph.ui import theme
from flograph.ui.console import log_dock
from flograph.ui.console.log_dock import LogConsole

KEPT = log_dock.MAX_BLOCKS


def step(body: str, label: str = "Talker", own=False) -> NodeInstance:
    """A step that does `body`: a user's, or one of flograph's own."""
    lines = "\n".join("    " + line for line in body.splitlines())
    return NodeInstance.create(parse_spec(f"""
NODE = {{"label": "{label}", "category": "Test", "version": "1.0",
        "inputs": [], "outputs": [("value", "any")]}}
def run(ctx):
    import sys
{lines}
    return 1
""", "test." + label.lower(), builtin=own))


def forever(body: str) -> str:
    """`body` over and over, though not beyond a minute: a step that should
    have been ended must not outlive the test for good."""
    lines = "\n".join("    " + line for line in body.splitlines())
    return ("import time\nend = time.monotonic() + 60\n"
            f"while time.monotonic() < end:\n{lines}")


@pytest.fixture
def gate(monkeypatch):
    """An event that a step can wait for: `from step_gate import gate`. And
    `done`, a list for it to put down how far it got, and `there`, for it to
    say that it has come to where it waits. What it prints doesn't tell that:
    the window hears a line while the step is still inside that `print`, and
    a Stop on hearing it can end the step there."""
    module = types.ModuleType("step_gate")
    module.gate, module.done = threading.Event(), []
    module.there = threading.Event()
    monkeypatch.setitem(sys.modules, "step_gate", module)
    yield module.gate
    module.gate.set()


def flow_of(*nodes):
    graph = Graph()
    for node in nodes:
        graph.add_node(node)
    return graph, ExecutionEngine(graph)


def shown(console) -> list[str]:
    """The lines in the Log, without the time at the front."""
    return [line.partition("] ")[2] or line
            for line in console._text.toPlainText().splitlines()]


def said(console) -> list[str]:
    """The same without the mark and the step's name."""
    return [line.partition("] ")[2] or line for line in shown(console)]


class _Engine(QObject):
    """Just the signals LogConsole listens to."""
    node_lines = Signal(str, object)
    node_failed = Signal(str, object)
    run_started = Signal()
    run_finished = Signal(bool)


@pytest.fixture
def console(qtbot):
    engine = _Engine()
    console = LogConsole(Graph(), engine)
    console.engine = engine
    qtbot.addWidget(console)
    console.resize(600, 200)
    console.show()
    return console


def settle(qtbot, console):
    qtbot.waitUntil(lambda: not console._waiting, timeout=20000)


def lines_of(count, start=0):
    return [(f"line {n}", "stdout") for n in range(start, start + count)]


class TestTheStep:
    def job(self, body):
        node = step(body)
        signals = WorkerSignals()
        return NodeRunnable(node.id, node.source, {}, {},
                            list(node.spec.outputs), CancellationToken(),
                            signals), signals

    def test_word_is_sent_once_until_the_lines_are_taken(self, qtbot):
        job, signals = self.job(
            "for n in range(1000): print('line', n)\n"
            "ctx.log('logged')\nprint('warned', file=sys.stderr)")
        boxes = []
        signals.logged.connect(lambda _node, box: boxes.append(box))
        job.run()
        assert len(boxes) == 1
        lines = boxes[0].take()
        assert lines == [*((f"line {n}", "stdout") for n in range(1000)),
                         ("logged", "log"), ("warned", "stderr")]
        assert boxes[0].take() == []

    def test_word_is_sent_again_once_they_are_taken(self, qtbot):
        job, signals = self.job("for n in range(3): print('line', n)")
        batches = []
        signals.logged.connect(lambda _node, box: batches.append(box.take()))
        job.run()
        assert batches == [[(f"line {n}", "stdout")] for n in range(3)]

    def test_half_a_line_comes_before_the_end(self, qtbot):
        """It used to be sent after the result, so the Log had it below "run
        finished"."""
        for body, end in (("print('half', end='')", "finished"),
                          ("print('half', end=''); 1 / 0", "failed")):
            job, signals = self.job(body)
            order = []
            signals.logged.connect(
                lambda _node, box: order.extend(t for t, _s in box.take()))
            signals.finished.connect(lambda *_: order.append("finished"))
            signals.failed.connect(lambda *_: order.append("failed"))
            job.run()
            assert order == ["half", end]

    def test_many_lines_in_one_go(self):
        got = []
        writer = _LineWriter(got.append)
        assert writer.write("a") == 1
        assert writer.write("b\nc\n\nd") == 6
        assert got == ["ab", "c", ""]
        writer.write("\n")
        writer.flush_remainder()
        assert got == ["ab", "c", "", "d"]

    def test_a_line_that_comes_in_pieces(self):
        got = []
        writer = _LineWriter(got.append)
        for _ in range(3000):
            writer.write(".")
        assert got == []
        writer.write("|\n.")
        writer.flush_remainder()
        writer.flush_remainder()
        assert got == ["." * 3000 + "|", "."]


class TestTheEngine:
    def test_lines_that_wait_come_in_one_go_and_in_order(self, qtbot):
        node = step("for n in range(5000): print('line', n)\nctx.log('done')")
        _graph, engine = flow_of(node)
        heard = []
        engine.node_lines.connect(
            lambda nid, lines: heard.append((nid, lines)))
        engine.node_log.connect(
            lambda nid, line, stream: heard.append((nid, line, stream)))
        engine.node_succeeded.connect(lambda nid: heard.append("succeeded"))
        engine.run_all()
        assert QThreadPool.globalInstance().waitForDone(20000)
        with qtbot.waitSignal(engine.run_finished, timeout=20000):
            pass
        lines = [*((f"line {n}", "stdout") for n in range(5000)),
                 ("done", "log")]
        # what the window listens to, once; then each line by itself; and only
        # then the end of the step
        assert heard == [(node.id, lines),
                         *((node.id, *line) for line in lines), "succeeded"]

    def test_what_flograph_says_itself_comes_both_ways(self, qtbot, tmp_path):
        """A file gone since the last run is said by the engine, not a step."""
        import os

        path = tmp_path / "in.csv"
        path.write_text("a\n1\n")
        registry = NodeRegistry()
        registry.load_builtins()
        node = NodeInstance.create(registry.get("flograph.io.read_csv"))
        node.params["path"] = str(path)
        _graph, engine = flow_of(node)
        with qtbot.waitSignal(engine.run_finished, timeout=20000):
            engine.run_all()
        os.remove(path)
        one, many = [], []
        engine.node_log.connect(lambda *what: one.append(what))
        engine.node_lines.connect(
            lambda nid, lines: many.extend((nid, *line) for line in lines))
        with qtbot.waitSignal(engine.nothing_to_run, timeout=20000):
            engine.run_all()
        assert one and one == many
        assert "is not there now" in one[0][1] and one[0][2] == "stderr"

    def test_stop_is_heard_while_a_step_prints_without_end(self, qtbot):
        node = step(
            "while True:\n    print('again')\n    ctx.check_cancelled()")
        graph, engine = flow_of(node)
        console = LogConsole(graph, engine)
        qtbot.addWidget(console)
        QTimer.singleShot(200, engine.cancel)
        with qtbot.waitSignal(engine.run_finished, timeout=20000):
            engine.run_all()
        qtbot.waitUntil(lambda: not engine.abandoned_nodes, timeout=20000)

    @pytest.mark.parametrize("body", [
        "print('again')",
        "print('.', end='')",                   # never a whole line
        "print('again', file=sys.stderr)",
        "ctx.log('again')",
        "import logging; log = logging.Logger('mine')\n"
        "log.addHandler(logging.StreamHandler()); log.error('again')",
        # to these two, Stop is one more failure to try again after
        "try: print('again')\n"
        "except Exception as exc: print('failed', exc)",
        "try: ctx.check_cancelled()\n"
        "except Exception as exc: ctx.log(f'failed {exc}')",
        "try: pass\nfinally: print('clearing up')\nprint('again')",
    ])
    def test_stop_ends_a_step_that_never_asks(self, qtbot, body):
        """Left to itself it went on for good, and filled the Log of the next
        flow as well."""
        node = step(forever(body))
        _graph, engine = flow_of(node)
        heard = []
        engine.node_lines.connect(
            lambda _nid, lines: heard.extend(line for line, _ in lines))
        QTimer.singleShot(200, engine.cancel)
        with qtbot.waitSignal(engine.run_finished, timeout=20000):
            engine.run_all()
        qtbot.waitUntil(lambda: not engine.abandoned_nodes, timeout=20000)
        assert node.status_message == "cancelled"
        assert not any("Traceback" in line for line in heard)

    def said_after_stop(self, qtbot, gate, body):
        """The lines of a step that is stopped before it gets to `body`."""
        node = step("from step_gate import gate, there\nprint('begun')\n"
                    f"there.set(); gate.wait(60)\n{body}")
        _graph, engine = flow_of(node)
        heard = []
        engine.node_lines.connect(
            lambda _nid, lines: heard.extend(line for line, _ in lines))
        with qtbot.waitSignal(engine.node_lines, timeout=20000):
            engine.run_all()
        assert sys.modules["step_gate"].there.wait(20)
        engine.cancel()
        gate.set()
        qtbot.waitUntil(lambda: not engine.abandoned_nodes, timeout=20000)
        assert heard[0] == "begun"
        return heard[1:]

    @pytest.mark.parametrize("body, last", [
        ("print('a\\nb\\nc')\nprint('d')", ["a", "b", "c"]),
        ("ctx.log('a')\nctx.log('b')", ["a"])])
    def test_what_it_ends_at_is_still_said(self, qtbot, gate, body, last):
        assert self.said_after_stop(qtbot, gate, body) == last

    @pytest.mark.parametrize("told_by", ["print('on')",
                                         "ctx.check_cancelled()"])
    def test_a_step_may_talk_while_it_clears_up(self, qtbot, gate, told_by):
        """Ended at the first word of that, it would leave its lock behind."""
        lines = self.said_after_stop(
            qtbot, gate,
            f"try: {told_by}\n"
            "finally:\n"
            "    print('clearing up'); ctx.log('half way')\n"
            "    ctx.progress(1.0); print('clear')")
        assert lines[-3:] == ["clearing up", "half way", "clear"]

    @pytest.mark.parametrize("body", [
        # one error more, which it expects, while it clears up
        "try: print('on')\n"
        "except Exception:\n"
        "    try: open('')\n"
        "    except OSError: print('nothing there')\n"
        "    print('clear')\n    raise",
        # the same after it asked, over and over
        "try: ctx.check_cancelled()\n"
        "except Exception:\n"
        "    for _ in range(3):\n"
        "        try: ctx.check_cancelled()\n"
        "        except Exception as exc: print('not now', exc)\n"
        "    print('clear')\n    raise",
        # two threads of its own, and each has something to clear up
        "import threading\n"
        "def part():\n"
        "    try: ctx.log('on')\n"
        "    except Exception: ctx.log('part way'); ctx.log('clear')\n"
        "for _ in range(2):\n"
        "    thread = threading.Thread(target=part)\n"
        "    thread.start(); thread.join()",
        # nothing told it to stop before it came to this
        "try: pass\n"
        "finally: print('clearing up'); print('clear')",
    ])
    def test_it_always_gets_to_the_end_of_that(self, qtbot, gate, body):
        lines = self.said_after_stop(qtbot, gate, body)
        assert lines[-1] == "clear"
        assert lines.count("clear") == (2 if "threading" in body else 1)

    @pytest.mark.parametrize("whose, does", [
        ("flograph's own", ["old one away", "new one there"]),
        ("a changed copy", ["old one away"]), ("a user's", ["old one away"])])
    @pytest.mark.parametrize("closed", [False, True])
    def test_flographs_own_steps_end_where_they_ask(
            self, qtbot, gate, whose, does, closed):
        """Dataiku Upload says that the old files are gone before it puts the
        new one there. Ended at that line, it left the folder empty."""
        node = step("import sys\nfrom step_gate import gate, done, there\n"
                    "print('begun')\nthere.set(); gate.wait(60)\n"
                    "done.append('old one away')\n"
                    "ctx.log('cleared'); ctx.progress(0.5); print('on')\n"
                    "print('a warning', file=sys.stderr); ctx.lost('a row')\n"
                    "done.append('new one there')\n"
                    "ctx.check_cancelled()\ndone.append('more')",
                    own=whose != "a user's")
        graph, engine = flow_of(node)
        if whose == "a changed copy":
            graph.set_code(node.id, node.source + "# mine\n")
        with qtbot.waitSignal(engine.node_lines, timeout=20000):
            engine.run_all()
        assert sys.modules["step_gate"].there.wait(20)
        engine.cancel()
        if closed:              # New, or another flow opened
            graph.remove_node(node.id)
        gate.set()
        qtbot.waitUntil(lambda: not engine.abandoned_nodes, timeout=20000)
        assert sys.modules["step_gate"].done == does

    def test_a_closed_flow_says_nothing_in_the_next_one(self, qtbot, gate):
        """This step takes no telling, so it is still at it by then."""
        node = step("from step_gate import gate\nwhile not gate.is_set():\n"
                    "    try: print('again')\n    except Exception: pass")
        graph, engine = flow_of(node)
        with qtbot.waitSignal(engine.node_lines, timeout=20000):
            engine.run_all()
        engine.cancel()
        graph.remove_node(node.id)
        console = LogConsole(graph, engine)
        qtbot.addWidget(console)
        graph.add_node(step("for n in range(300): print('line', n)", "New"))
        with qtbot.waitSignal(engine.run_finished, timeout=20000):
            engine.run_all()
        assert engine.abandoned_nodes == {node.id}
        settle(qtbot, console)
        assert said(console)[1:-1] == [f"line {n}" for n in range(300)]
        gate.set()
        qtbot.waitUntil(lambda: not engine.abandoned_nodes, timeout=20000)

    @pytest.mark.parametrize("says", [
        "print('again')", "print('.', end='')",
        "try: pass\nfinally: print('again')"])
    @pytest.mark.parametrize("own", [False, True])
    def test_closing_the_window_ends_a_step_that_only_prints(
            self, qtbot, gate, says, own):
        """It is stopped at the next thing it says, and there is nobody left by
        then to take the lines before it."""
        graph = Graph()
        graph.add_node(step(
            "from step_gate import done\nprint('begun')\n" + forever(says)
            + "\ndone.append('a whole minute')", own=own))
        window = QWidget()
        engine = ExecutionEngine(graph, parent=window)
        LogConsole(graph, engine, window)
        with qtbot.waitSignal(engine.node_lines, timeout=20000):
            engine.run_all()
        _tear_down(window)
        assert QThreadPool.globalInstance().activeThreadCount() == 0
        assert not sys.modules["step_gate"].done


    def test_nothing_it_said_keeps_the_engine(self, qtbot):
        """Asking Qt whether anybody listens line by line did, for good."""
        node = step("for n in range(300): print('line', n)")
        _graph, engine = flow_of(node)
        with qtbot.waitSignal(engine.run_finished, timeout=20000):
            engine.run_all()
        gone = weakref.ref(engine)
        del _graph, engine
        gc.collect()
        assert gone() is None


class TestTheLog:
    def test_the_order_holds_over_many_goes(self, qtbot):
        """The step's lines, its error, and "run finished" at the end."""
        node = step("for n in range(1800): print('line', n)\n"
                    "print('half', end='')\nraise ValueError('no good')")
        graph, engine = flow_of(node)
        console = LogConsole(graph, engine)
        qtbot.addWidget(console)
        with qtbot.waitSignal(engine.run_finished, timeout=20000):
            engine.run_all()
        settle(qtbot, console)
        lines = said(console)
        assert "run started" in lines[0]
        assert lines[1:1802] == [*(f"line {n}" for n in range(1800)), "half"]
        assert "no good" in lines[1802]
        assert "run finished with errors" in lines[-1]

    def test_only_so_many_are_drawn_in_one_go(self, qtbot, console):
        """However many come, the window gets a turn in between."""
        console.engine.node_lines.emit("n", lines_of(2000))
        assert len(shown(console)) == log_dock.AT_ONCE < 2000
        console.engine.run_finished.emit(True)
        assert len(shown(console)) == log_dock.AT_ONCE      # it waits its turn
        settle(qtbot, console)
        assert said(console)[:2000] == [f"line {n}" for n in range(2000)]
        assert "run finished" in shown(console)[-1]

    def test_a_few_lines_are_drawn_at_once(self, console):
        console.engine.node_lines.emit("n", lines_of(3))
        assert said(console) == ["line 0", "line 1", "line 2"]

    def test_it_says_how_many_lines_it_no_longer_holds(self, qtbot, console):
        console.engine.node_lines.emit("n", lines_of(KEPT))
        settle(qtbot, console)
        assert said(console) == [f"line {n}" for n in range(KEPT)]

        console.engine.node_lines.emit("n", lines_of(1, KEPT))
        assert shown(console)[0] == (
            "— 1 earlier line not shown: the log keeps the last 5,000 —")
        assert said(console)[1:] == [f"line {n + 1}" for n in range(KEPT)]

        # more than it holds, in one go and on top of what still waits
        console.engine.node_lines.emit("n", lines_of(2000, KEPT + 1))
        console.engine.node_lines.emit("n", lines_of(300_000, KEPT + 2001))
        console.engine.run_finished.emit(True)
        settle(qtbot, console)
        lines = shown(console)
        total = KEPT + 302_001 + 1          # and "run finished"
        assert lines[0] == (f"— {total - KEPT:,} earlier lines not shown: "
                            "the log keeps the last 5,000 —")
        assert len(lines) == 1 + KEPT
        assert said(console)[1:-1] == [
            f"line {n}" for n in range(total - KEPT, total - 1)]
        assert "run finished" in lines[-1]

    def test_the_count_is_right_while_they_come_in(self, qtbot, console):
        """Whatever sizes they come in, nothing goes without being counted."""
        total = 0
        for size in (4999, 1, 1, 700, 5001, 3, 12_000, 499, 500, 501, 2):
            console.engine.node_lines.emit("n", lines_of(size, total))
            total += size
            if size % 2:
                settle(qtbot, console)
            lines = said(console)
            gone = 0
            if "earlier line" in lines[0]:
                gone = int(lines[0].split()[1].replace(",", ""))
                lines = lines[1:]
            assert len(lines) <= KEPT
            assert gone + len(lines) + len(console._waiting) == total
            assert lines == [
                f"line {n}" for n in range(gone, gone + len(lines))]

    def test_one_line_said_is_one_line_in_the_log(self, console):
        """Or it would not be counted. Text from the web may hold these."""
        for odd in ("a\u2029b", "a\u2028b", "a\nb", "a\rb", "<br>", ""):
            console._clear()
            console.engine.node_lines.emit("n", [(odd, "log"), ("c", "log")])
            assert console._text.blockCount() == 2, ascii(odd)

    def test_clear_takes_what_waits_too(self, qtbot, console):
        console.engine.node_lines.emit("n", lines_of(KEPT + 700))
        console.findChild(QToolButton).click()
        assert not console._waiting and shown(console) == []
        console.engine.node_lines.emit("n", lines_of(2))
        qtbot.wait(3 * log_dock.PAUSE_MS)
        assert said(console) == ["line 0", "line 1"]

    def test_a_very_long_line_is_cut(self, console):
        long, whole = "x" * 5_000_000, "y" * log_dock.MAX_LINE
        console.engine.node_lines.emit("n", [(long, "stdout"),
                                             (whole, "stdout")])
        first, second = said(console)
        assert first == "x" * log_dock.MAX_LINE + "… (5,000,000 characters)"
        assert second == whole

    @pytest.mark.parametrize("stream", ["stdout", "stderr"])
    def test_a_progress_bar_shows_how_far_it_got(self, console, stream):
        """It writes itself over and over on one line, and the end of that was
        cut off."""
        bar = "".join(f"\r{n:3}%|{'#' * (n // 5):20}| {n}/100"
                      for n in range(101))
        assert len(bar) > log_dock.MAX_LINE
        for end in ("", "\r", "\r" + 40 * " " + "\r"):    # or wiped at the end
            console._clear()
            console.engine.node_lines.emit("n", [(bar + end, stream)])
            assert said(console) == [f"100%|{'#' * 20}| 100/100"]

    def test_text_from_elsewhere_is_left_whole(self, console):
        """Only what is printed is written for a terminal."""
        console.engine.node_lines.emit("n", [("old\rmac", "log")])
        text = console._text.toPlainText()
        assert "old" in text and "mac" in text

    def test_a_printed_table_keeps_its_columns(self, console):
        table = ["   region    price", "0   North     1.50", "\tindented"]
        console.engine.node_lines.emit("n", [(row, "stdout") for row in table])
        assert [line.partition("[n] ")[2] for line
                in console._text.toPlainText().split("\n")] == table
        # and one that comes as a single text
        console._clear()
        console.engine.node_lines.emit("n", [("\n".join(table), "log")])
        assert console._text.toPlainText().endswith("\n".join(table))

    def test_a_printed_colour_is_the_one_that_was_said(self, qapp, console):
        """The colours of the Log follow the theme, the words in it do not."""
        said_by_it = f"use {log_dock._STREAM_COLORS['error']} for errors"
        try:
            theme.apply_theme(qapp, "light")
            console.engine.node_lines.emit("n", [(said_by_it, "stdout")])
            assert said(console) == [said_by_it]
        finally:
            theme.apply_theme(qapp, "dark")

    def test_what_is_read_further_up_stays_put(self, qtbot, console):
        """Somebody reading an earlier line is not taken to the end."""
        console.engine.node_lines.emit("n", lines_of(300))
        bar = console._text.verticalScrollBar()
        assert bar.value() == bar.maximum()     # at the end it follows
        console.engine.node_lines.emit("n", lines_of(10, 300))
        assert bar.value() == bar.maximum()
        bar.setValue(20)
        top = console._text.firstVisibleBlock().text()
        console.engine.node_lines.emit("n", lines_of(10, 310))
        assert console._text.firstVisibleBlock().text() == top


def test_a_run_without_a_window_prints_every_line(tmp_path):
    """Where nobody waits for a window there is nothing to leave out."""
    count = 3 * KEPT
    registry = NodeRegistry()
    registry.load_builtins()
    graph = Graph()
    node = graph.add_node(NodeInstance.create(
        registry.get("flograph.scripting.python_script")))
    graph.set_code(node.id, step(
        f"for n in range({count}): print('line', n)\n"
        f"print('x' * 5000)\nprint('half', end='')").source)
    path = tmp_path / "talks.flograph"
    serialization.save(graph, path)
    done = subprocess.run(
        [sys.executable, "-m", "flograph", "run", str(path)],
        capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr
    lines = [line.removeprefix("[Talker] ")
             for line in done.stdout.splitlines()
             if line.startswith("[Talker] ")]
    assert lines == [*(f"line {n}" for n in range(count)), "x" * 5000, "half"]
