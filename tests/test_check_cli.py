"""`flograph check`: the command around the check, and what it says.

Run as a process of its own, as the window runs it. The update is played by
saving a flow with an older Constant step than the one that is here.
"""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from flograph import allowed, check_cli, cli
from flograph.core import NodeRegistry, parse_spec
from flograph.engine.check import (
    ALL_CURRENT, NO_RESULTS, SAVED_OVER, TOO_LATE, Finding, Report)
from tests.test_check import OWN, Flow

CONSTANT = "flograph.util.constant"
ADDS = """
NODE = {"label": "Mine", "category": "Test", "version": "1.0",
        "inputs": [("a", "any")], "outputs": [("value", "any")]}
def run(ctx, a):
    LINE
    return a + 1
"""


@pytest.fixture(scope="module")
def before():
    """The steps of a flograph in which a Constant was a hundred short."""
    registry = NodeRegistry()
    registry.load_builtins()
    source = registry.get(CONSTANT).source
    assert "return int(raw)" in source and '"version": "1.0"' in source
    registry.register(parse_spec(
        source.replace("return int(raw)", "return int(raw) - 100")
        .replace('"version": "1.0"', '"version": "0.9"'), CONSTANT,
        builtin=True))
    return registry


@pytest.fixture
def make(qtbot, before, tmp_path, monkeypatch):
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    monkeypatch.chdir(tmp_path)

    def one(name, kind="int", line=""):
        """A flow with a Constant, and below it a step with own code if there
        is a `line` for it, which runs here as well, on 150, before the check
        runs it on 250. The update changes a number, and no text."""
        flow = Flow(qtbot, before, tmp_path / f"{name}.flograph", monkeypatch)
        flow.add("Budget", CONSTANT, kind=kind, value="250")
        if line:
            flow.add("Mine", OWN, "Budget", code=ADDS.replace("LINE", line))
        flow.save()
        return str(flow.path)
    return one


def run(*args, **options):
    return subprocess.run(
        [sys.executable, "-m", "flograph", "check", *args], timeout=120,
        capture_output=True, text=True, encoding="utf-8", **options)


def test_cli_dispatches_check(monkeypatch):
    seen = []
    monkeypatch.setattr(check_cli, "main", lambda a: seen.append(a) or 0)
    assert cli.main(["check", "a.flograph", "--own-code"]) == 0
    assert seen == [["a.flograph", "--own-code"]]


def test_one_flow(make):
    done = run(make("budget"))
    assert done.returncode == 1, done.stderr
    lines = done.stdout.splitlines()
    assert lines[0].endswith("budget.flograph: 1 result changes "
                             "with the update.")
    assert "  Constant 0.9 to 1.0 (1 step)" in lines
    [change] = [line for line in lines if line.startswith("    Budget: ")]
    assert "150" in change and "250" in change
    # nothing is said about steps that write, or anything else there is none of
    assert "Not checked" not in done.stdout and "Also" not in done.stdout


def test_several_flows(make, tmp_path):
    """One line for each comes first. A folder stands for the flows in it, and
    what a pattern matches is for the command to find out: on Windows nothing
    else does. No file twice."""
    moved, same = make("a moved"), make("b same", kind="string")
    (tmp_path / "notes.txt").write_text("not a flow")
    done = run(str(tmp_path), str(tmp_path / "*.flograph"), moved)
    assert done.returncode == 1
    first, second, blank = done.stdout.splitlines()[:3]
    assert first == f"{moved}: 1 result changes with the update."
    assert second == (f"{same}: The update makes no difference to this flow's "
                      f"results.")
    assert blank == ""
    assert f"{moved}: saved with flograph 0.1.31" in done.stdout
    assert run(same).returncode == 0


@pytest.mark.parametrize("args, says", [
    (["nowhere.flograph"], "There is no such file."),
    (["nowhere*.flograph"], "No file matches nowhere*.flograph."),
    (["--quickly", "a.flograph"], "unknown option '--quickly'"),
    (["notes.flograph"], "Can't open it."),
])
def test_what_it_can_not_do(make, tmp_path, args, says):
    (tmp_path / "notes.flograph").write_text("shopping: eggs")
    done = run(*args)
    assert done.returncode == 2 and says in done.stdout + done.stderr


def test_a_bad_file_does_not_hide_the_good_one(make, tmp_path):
    (tmp_path / "bad.flograph").write_text("nothing of the kind")
    good = make("good", kind="string")
    done = run("bad.flograph", good)
    assert done.returncode == 2
    assert f"{good}: The update makes no difference" in done.stdout


#: `flograph` with settings of its own: it looks into them for what was open
#: before it began to ask.
WITH_SETTINGS = """
import os, sys
from PySide6 import QtCore
class Settings(QtCore.QSettings):
    def __init__(self, *args):
        super().__init__(os.path.join(os.environ["FLOGRAPH_USER_DIR"], "s.ini"),
                         QtCore.QSettings.IniFormat)
QtCore.QSettings = Settings
from flograph.cli import main
sys.exit(main())
"""


@pytest.fixture
def asks(monkeypatch, tmp_path):
    """Run the check of a flograph that asks before it opens a flow, and was
    never used here."""
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    monkeypatch.delenv("FLOGRAPH_ASK")

    def run(*args):
        done = subprocess.run(
            [sys.executable, "-c", WITH_SETTINGS, "check", *args], timeout=120,
            capture_output=True, text=True, encoding="utf-8")
        assert allowed._noted().since in (None, 0)
        return done
    return run


def test_a_flow_that_is_not_known_here_is_not_checked(make, asks, tmp_path):
    ran = tmp_path / "ran"
    path = make("theirs", line=f"open({str(ran)!r}, 'w').close()")
    ran.unlink(missing_ok=True)     # it ran here, to have a result
    for options in ((), ("--own-code",)):
        done = asks(path, *options)
        assert done.returncode == 2, done.stderr
        assert done.stdout.strip() == (
            f"{path}: It was not saved on this PC and has not been opened "
            f"here, so it was not checked. Open it in flograph once, or add "
            f"--allow.")
        assert not ran.exists()
    assert "Budget: 150 is now 250" in asks(path, "--allow").stdout
    # for that one time
    assert asks(path).returncode == 2


def test_one_that_was_opened_here_is(make, asks):
    theirs, mine = make("theirs"), make("mine")
    allowed.saved(mine, None)
    done = asks(theirs, mine)
    assert "Budget: 150 is now 250" in done.stdout
    assert done.stdout.count("so it was not checked") == 1
    assert done.returncode == 1


def test_a_file_that_is_not_there_is_not_called_unknown(asks, tmp_path):
    done = asks(str(tmp_path / "gone.flograph"))
    assert "Can't open it." in done.stdout and "not saved" not in done.stdout


def test_help_says_what_the_module_does():
    done = run("--help")
    assert done.returncode == 0
    assert done.stdout.strip() == check_cli.__doc__.strip()
    assert run().returncode == 2


# ------------------------------------------------------------- for the window

ENDLESS = "import time; time.sleep(600 if a > 200 else 0)"
#: The same, and nothing else in the process gets a turn meanwhile.
GRABS_ALL = "import re; re.match('(a+)+$', 'a' * (60 if a > 200 else 1) + 'b')"
#: From the step itself, from a thread it starts, and past Python altogether.
#: (Written so that it does not look like code that writes a file.)
NOISE = ("import os, threading; print('from the step'); "
         "t = threading.Thread(target=print, args=('from a thread',)); "
         "t.start(); t.join(); getattr(os, 'wr' + 'ite')(1, b'from below')")


def with_this(change):
    """The command, with `change` run first in the same process."""
    return [sys.executable, "-c",
            f"import sys; from flograph import check_cli; "
            f"from flograph.engine import check; {change or 'pass'}\n"
            f"sys.exit(check_cli.main(sys.argv[1:]))"]


def as_the_window(*args, before=""):
    """`(the events, how it ended)`, with its input left open, as the window
    keeps it. `before` is code to run first."""
    process = subprocess.Popen(
        [*with_this(before), "--events", *args],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL)
    late = threading.Timer(90, process.kill)
    late.start()
    try:
        out = process.stdout.read().decode("utf-8")
        assert late.is_alive(), "it did not end"
        return [json.loads(line) for line in out.splitlines()], process.wait(60)
    finally:
        late.cancel()
        process.kill()
        process.communicate()


def test_events_and_nothing_else(make):
    """Whatever a step prints, by whatever way, goes nowhere."""
    events, code = as_the_window("--own-code", make("noisy", line=NOISE))
    assert [e["event"] for e in events] == ["start", "step", "step", "end"]
    assert [e.get("state") for e in events[1:3]] == ["moved", "moved"]
    assert events[-1]["complete"] is True and code == 1


def test_what_a_step_prints_is_not_in_the_text(make):
    done = run("--own-code", make("noisy", line="print('from the step')"))
    assert "2 results change with the update." in done.stdout
    assert "from the step" not in done.stdout


def test_it_ends_with_the_window(make):
    """A step can go on for ever, and there is no telling it to stop. When
    whoever asked closes the other end, or is gone, so is this."""
    path = make("endless", line=ENDLESS)
    process = subprocess.Popen(
        [sys.executable, "-m", "flograph", "check", "--events", "--own-code",
         path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL)
    try:
        started = [json.loads(process.stdout.readline()) for _ in range(2)]
        assert started[1]["label"] == "Budget"
        time.sleep(0.5)
        assert process.poll() is None
        process.stdin.close()
        process.wait(30)
        # no closing line: so it did not finish
        assert process.stdout.read() == b""
    finally:
        process.kill()
        process.wait()
        process.stdout.close()


def test_a_file_that_can_not_be_opened_ends_as_well(tmp_path):
    (tmp_path / "bad.flograph").write_text("nothing of the kind")
    [end], code = as_the_window(str(tmp_path / "bad.flograph"))
    assert code == 2 and end["event"] == "end" and end["complete"] is False
    assert end["stopped"].startswith("Can't open it.")


@pytest.mark.parametrize("change, says", [
    ("check_cli._GRACE = 3 - check.QUICK_S", "It took too long."),
    ("check_cli._TOO_MUCH = -1", "It needed too much memory.")])
def test_a_step_that_takes_too_much_is_ended(make, change, says):
    """The check looks at the clock and the memory between steps. In the
    middle of one, something else has to."""
    path = make("endless", line=ENDLESS)
    events, code = as_the_window("--own-code", "--quick", path, before=change)
    assert code == 2
    assert events[-1] == {"event": "end", "complete": False, "stopped": says}


def test_a_step_that_lets_nothing_else_have_a_turn_is_ended(make):
    """Not the one that looks at the clock either, nor the one that sees that
    the window is gone. (On a busy computer it takes seconds to get to that
    step, and the time runs from the start.)"""
    path = make("grabs all", line=GRABS_ALL)
    events, code = as_the_window(
        "--own-code", "--quick", path,
        before="check_cli._LAST = 1; check_cli._GRACE = 9 - check.QUICK_S")
    assert code != 0
    assert [e["event"] for e in events] == ["start", "step"]


def test_what_was_found_before_the_end_is_said(make):
    """And of which files, and which it never got to."""
    first, second, third = make("a"), make("b", line=ENDLESS), make("c")
    done = subprocess.run(
        [*with_this("check_cli._GRACE = 9 - check.QUICK_S"), "--own-code",
         "--quick", first, second, third], timeout=120, capture_output=True,
        text=True, encoding="utf-8")
    assert done.returncode == 1
    lines = done.stdout.splitlines()
    assert lines[:3] == [
        f"{first}: 1 result changes with the update.",
        f"{second}: The check did not finish. It took too long. At least 1 "
        f"result changes with the update.",
        f"{third}: Not checked. The check ended before it got to this one."]
    assert done.stdout.count("    Budget: 150 is now 250 (+100)") == 2


# ----------------------------------------------------------- what the text says

def finding(name, state="same", **said):
    return Finding(name, name, "flograph.util.constant", state, **said)


def report(*findings, **said):
    return Report("flow.flograph", "0.1.31", findings={
        f.id: f for f in findings}, **{"complete": True, **said})


def updates(*labels, says=("It was too low.",), steps=("A",)):
    return [{"type_id": label, "label": label, "from": "1.0", "to": "1.1",
             "says": list(says), "steps": list(steps)} for label in labels]


@pytest.mark.parametrize("findings, more, said, code", [
    ([finding("A")], {"updated": updates("Join")},
     "The update makes no difference to this flow's results.", 0),
    # what is below an updated step that is frozen, or keeps no result
    ([finding("A"), finding("B", "frozen")], {},
     "The update makes no difference to this flow's results.", 0),
    ([finding("A")], {"made_by": "0.1.31"},
     "The update makes no difference to this flow's results.", 0),
    # unless what was wrong in that one has been put right
    ([finding("A"), finding("B", "frozen", kind="corrected")], {},
     "The update changes no figure in this flow, but B is frozen and keeps "
     "its result from before a correction.", 0),
    ([finding("A", "frozen", kind="corrected"),
      finding("B", "frozen", kind="corrected")], {"updated": updates("Join")},
     "The update changes no figure in this flow, but A and B are frozen and "
     "keep their results from before a correction.", 0),
    ([finding("A", "moved"), finding("B", "frozen", kind="corrected")], {},
     "1 result changes with the update.", 1),
    # as it is once the flow has been run and saved
    ([finding("A")], {},
     "Every result in this file was worked out with the steps as they are "
     "now, so there is nothing to compare.", 0),
    # what is switched off can hold an older one's all the same
    ([finding("A"), finding("B", "off")], {},
     "Apart from what is switched off, every result in this file was worked "
     "out with the steps as they are now, so there is nothing to compare.", 0),
    # held another way is no change, and what is switched off gives nothing
    ([finding("A", "moved", held=True), finding("B", "off")], {},
     "The update changes no figure in this flow's results.", 0),
    ([finding("A"), finding("B", "unchecked", kind="own-code")], {},
     "Nothing that could be checked has changed; 1 result could not be.", 2),
    ([finding("A", "moved")], {}, "1 result changes with the update.", 1),
    ([finding("A", "moved"), finding("B", "moved"),
      finding("C", "unchecked"), finding("D", "stops")], {},
     "At least 2 results change with the update. 1 step now stops with an "
     "error. 1 result could not be checked.", 1),
    # an updated step that could not be checked is no good news
    ([finding("A"), finding("B", "unchecked")], {"updated": updates("Join")},
     "Nothing that could be checked has changed; 1 result could not be.", 2),
    ([finding("A", "unchecked")], {"updated": updates("Join")},
     "The update corrects Join in this flow, but 1 result could not be "
     "checked, so its figures may change.", 2),
    ([finding("A", "unchecked"), finding("B", "unchecked")],
     {"updated": updates("Card", "Join", "Group By")
      + updates("Pivot", says=())},
     "The update corrects Card, Join and Group By in this flow, but 2 results "
     "could not be checked, so their figures may change.", 2),
    ([finding("A", "unchecked")],
     {"updated": updates("Card", "Join", "Sort", "Pivot", "Crosstab",
                         says=())},
     "The update changes Card, Join, Sort and 2 other steps in this flow, but "
     "1 result could not be checked, so its figures may change.", 2),
    ([finding("A", "unchecked"), finding("B", "moved")],
     {"updated": updates("Join")},
     "At least 1 result changes with the update. 1 result could not be "
     "checked.", 1),
    # it did not get to the end
    ([], {"complete": False, "stopped": "You stopped it."},
     "The check did not finish. You stopped it.", 2),
    ([finding("A")], {"complete": False, "stopped": "It took too long."},
     "The check did not finish. It took too long. Nothing that changes was "
     "found so far.", 2),
    # there was nothing for it to do
    ([], {"complete": False, "newer": True, "stopped": "Saved by a newer one."},
     "Saved by a newer one.", 2),
    ([], {"complete": False, "current": True, "stopped": ALL_CURRENT},
     ALL_CURRENT, 0),
    ([], {"complete": False, "stopped": NO_RESULTS}, NO_RESULTS, 2),
    ([], {"complete": False, "stopped": "Can't open it. Not a flow."},
     "Can't open it. Not a flow.", 2),
])
def test_in_short(findings, more, said, code):
    found = report(*findings, **more)
    assert check_cli.in_short(found) == said
    assert found.exit_code() == code


@pytest.mark.parametrize("moved, notice, said", [
    ("AB", False, "1 figure on your pages and 1 other result change with the "
                  "update. "),
    ("AB", True, "1 figure on your pages changes with the update."),
    ("B", True, "1 result changes with the update."),
])
def test_the_figures_on_the_pages_come_first(moved, notice, said):
    found = report(*(finding(n, "moved") for n in moved),
                   finding("C", "unchecked"))
    assert check_cli.in_short(found, {"A": ["Sales"]}, notice) == (
        f"At least {said}" + "1 result could not be checked." * (not notice))
    # why it did not finish is for the list to say
    found.complete, found.stopped = False, "It took too long."
    assert (check_cli.in_short(found, {"A": ["Sales"]}, notice)
            == f"At least {said}") == notice


@pytest.mark.parametrize("findings, left_open", [
    # it did not get to the updated step, or not to any, or left it out
    ([finding("B")], True), ([], True), ([finding("A", "unchecked")], True),
    ([finding("A")], False),
])
@pytest.mark.parametrize("stopped, may", [
    ("It took too long.", "change"),
    # there they are gone, and new ones have taken their place
    (SAVED_OVER, "differ from the ones you had"),
    (TOO_LATE, "differ from the ones you had"),
])
def test_a_check_that_did_not_finish(findings, left_open, stopped, may):
    found = report(*findings, updated=updates("Join"), complete=False,
                   stopped=stopped)
    nothing = (f"The check did not finish. {stopped} Nothing that changes was "
               f"found so far.")
    assert check_cli.in_short(found, notice=True) == (
        f"The update corrects Join in this flow, but the check did not "
        f"finish, so figures may {may}." if left_open else nothing)
    assert check_cli.in_short(found) == (
        f"The check did not finish. {stopped} The update corrects Join in "
        f"this flow, so figures may {may}." if left_open else nothing)


def test_the_text():
    found = report(
        finding("Join", "moved", began=True, because=["Join"], what="rows",
                old="4,877", new="4,501", change="-376"),
        finding("Total", "moved", because=["Join"], old="9,783,100.56",
                new="9,030,156.08", change="-7.7 %", waits_for="Ask"),
        finding("Ask", "moved", because=["Join"], words="Another colour."),
        finding("File", "moved", because=["Join"], old="1", new="2",
                not_written="out/regions.csv"),
        finding("Count", "moved", began=True, because=["Count"], old="1",
                new="2", words="2, was 1. The change begins here or in Gap, "
                "which keeps no result."),
        finding("Card", "stops", because=["Card"], reason="now stops with an "
                "error: ValueError: 'vat' is text"),
        finding("Quiet", "stops", reason="now stops with an error"),
        finding("Types", "same", ran={"Types": {"lost": [
            "2 of 9 values in 'due' can't be read as dates, such as 'soon'."],
            "order": ""}, "Above": {"lost": ["Not its own."], "order": ""}}),
        finding("Below", "unchecked", kind="below",
                reason="comes after Card, which now stops with an error"),
        *(finding(f"Mine {i}", "unchecked", kind="own-code",
                  reason="runs your own code") for i in range(10)),
        finding("Pinned", "frozen", reason="is frozen, so it keeps the result "
                "that Join 1.1 gave"),
        finding("Off", "off"),
        updated=[{"type_id": "x", "label": "Join", "from": "1.1", "to": "1.2",
                  "says": ["Empty keys matched each other."],
                  "steps": ["Join"]}],
        own_copies=["Mine 1"], notes=["Something else."])
    assert check_cli.as_text(found) == f"""\
Saved with flograph 0.1.31, checked with {found.version}

Updated steps in this flow
  Join 1.1 to 1.2 (1 step): Empty keys matched each other.

What changes
  Beginning at Join:
    Join: rows: 4,877 is now 4,501 (-376)
    Total: 9,783,100.56 is now 9,030,156.08 (-7.7 %) (once Ask is asked to run)
    Ask: Another colour.
    File: 1 is now 2. Not written: the next Run writes it to out/regions.csv
  Beginning at Count, or in Gap, which keeps no result:
    Count: 1 is now 2

What now stops with an error
  Card: ValueError: 'vat' is text
  Quiet

Left out by a step
  Types: 2 of 9 values in 'due' can't be read as dates, such as 'soon'.

Not checked
  Below: comes after Card, which now stops with an error
  Mine 0, Mine 1, Mine 2, Mine 3, Mine 4, Mine 5, Mine 6, Mine 7 and 2 more: \
runs your own code (--own-code runs it)

Also
  Pinned is frozen, so it keeps the result that Join 1.1 gave.
  Your own edited copy of a corrected step, which the correction may or may \
not reach: Mine 1.
  Switched off, or after a step that is, and left out: 1 step.
  Something else.

The figures after "is now" are for the data as it was when the file was \
saved. A Run reads your files again, so its figures are different if those \
have changed."""
    # the flograph that saved the file need not be the one they are from
    for by, says in (("0.1.31", ""), ("0.1.29, 0.1.30",
                                      ", its figures with 0.1.29, 0.1.30")):
        found.made_by = by
        assert check_cli.as_text(found, named=True).splitlines()[0] == (
            f"flow.flograph: saved with flograph 0.1.31{says}, checked with "
            f"{found.version}")
    # a step corrected between two releases
    found.saved_by = found.made_by = found.version
    assert check_cli.as_text(found).splitlines()[0] == (
        f"Saved with flograph {found.version}, checked with a later edition "
        f"of {found.version}")
