"""`flograph check ...`: what an update changes in the results of a flow.

    flograph check month_end.flograph       one flow, or several
    flograph check "C:/flows/*.flograph"    all that match
    flograph check C:/flows                 every .flograph file in a folder

    --own-code    run your own code as well (Python Script, edited steps, your
                  own nodes and packs), except what looks as if it writes
                  files, sends something or changes a database
    --allow       check a flow as well that was not saved on this PC and has
                  not been opened here. To be checked a flow has to be loaded,
                  and a flow is a program: use this if you know who made it

After an update, a step that was corrected gives other figures than the ones
saved with your flows. This works those steps out again from the results saved
in the file, and what comes after them, and says which results change, from
what to what, and where the change begins. Nothing is written: not your flow,
and not the files it writes. A step that writes, sends or asks a service does
not run. One that reads a file runs only if the file still has the size and
time that were saved with the flow. What that leaves unknown is listed as not
checked.

Exit code 0 if no figure changes, 1 if one does or a step now stops with an
error, 2 if not everything could be checked. For several flows, 1 if any of
them gives 1.
"""
from __future__ import annotations

import contextlib
import faulthandler
import glob
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Iterable, Mapping

from flograph.engine import check_steps

#: Of the memory that was free at the start, how much a check may take before
#: it is ended. The engine leaves out a step that would need too much, as far
#: as the file says; this is for one that needs more than it did.
_TOO_MUCH = 0.7
#: How long after its time a quick check is ended, if it has not done so, and
#: how long after that if it can't even be told to.
_GRACE = _LAST = 5

_NOT_OPENED = "Can't open it."
_NOT_KNOWN = ("It was not saved on this PC and has not been opened here, so it "
              "was not checked.")


def main(argv: list[str]) -> int:
    if not argv or any(a in ("-h", "--help") for a in argv):
        print(__doc__.strip())
        return 0 if argv else 2
    options = {a for a in argv if a.startswith("-")}
    # These two are for the window, which runs its check in a process of its
    # own. --events prints what is found as it is found, a JSON object on a
    # line each (see `check`); it ends when its input is closed, so that it
    # never outlives the window. --quick keeps to small steps.
    unknown = options - {"--own-code", "--allow", "--events", "--quick"}
    if unknown:
        print(f"unknown option {sorted(unknown)[0]!r}\n\n{__doc__.strip()}",
              file=sys.stderr)
        return 2
    events = "--events" in options
    paths, problems = _files(a for a in argv if not a.startswith("-"))
    for problem in problems:
        print(problem, file=sys.stderr)
    if not paths:
        return 2

    if events:
        _step_back()
    with _to_ourselves(events) as out:
        guard = _Guard(paths, out, events, quick="--quick" in options)
        _check_all(paths, options, guard)
        if not events:
            _print_details(guard.reports, out)
    return _exit_code(guard.reports, bool(problems))


def _exit_code(reports: list, not_all: bool) -> int:
    results = {report.exit_code() for report in reports}
    return 1 if 1 in results else 2 if not_all else max(results)


def _check_all(paths: list[str], options: set[str], guard: "_Guard") -> None:
    from flograph import allowed
    from flograph.core import NodeRegistry
    from flograph.engine.check import Report, check
    from flograph.engine.headless import _why_not_opened
    from flograph.paths import user_data_dir, user_nodes_dir

    registry = NodeRegistry()
    registry.load_builtins()
    registry.load_user_nodes(user_nodes_dir())
    registry.load_installed_packs(user_data_dir())
    asks = "--allow" not in options and _asks_first()
    folders = {path: os.path.dirname(os.path.abspath(path)) for path in paths}
    allowed.find_here(but=folders.values())
    for path in paths:
        try:
            if asks and not allowed.known(allowed.look(path)):
                guard.done(Report(path, "", stopped=f"{_NOT_KNOWN} Open it in "
                                  f"flograph once, or add --allow."))
                continue
            allowed.find_beside(folders[path])
            report = check(path, registry, quick="--quick" in options,
                           own_code="--own-code" in options, tell=guard.tell)
        except Exception as exc:
            report = Report(path, "", stopped=f"{_NOT_OPENED} "
                            f"{_why_not_opened(exc)}")
            guard.tell({"event": "end", "complete": False,
                        "stopped": report.stopped})
        guard.done(report)


def _asks_first() -> bool:
    """Whether a flow is only checked if it is known on this PC."""
    from flograph import allowed
    if not allowed.is_on(True):
        return False
    from PySide6.QtCore import QSettings
    settings = QSettings("flograph", "flograph")
    allowed.begin(settings)     # this can be the first thing after an update
    return allowed.asks(settings)


def _print_details(reports: list, out) -> None:
    for report in reports:
        if details := as_text(report, named=len(reports) > 1):
            print(f"\n{details}", file=out)


def _step_back() -> None:
    """The window is in use meanwhile, and may be running a flow."""
    import psutil
    try:
        psutil.Process().nice(getattr(
            psutil, "BELOW_NORMAL_PRIORITY_CLASS", 10))
    except (psutil.Error, OSError):
        pass


def _files(given: Iterable[str]) -> tuple[list[str], list[str]]:
    """`(the files meant, what is wrong with the rest)`. Windows leaves it to
    the program to say what `*.flograph` stands for."""
    found: dict[str, None] = {}
    problems = []
    for name in given:
        if os.path.isdir(name):
            inside = sorted(str(p) for p in Path(name).glob("*.flograph")
                            if p.is_file())
            if not inside:
                problems.append(f"No .flograph files in {name}.")
        elif glob.has_magic(name) and not os.path.exists(name):
            inside = sorted(p for p in glob.glob(name, recursive=True)
                            if os.path.isfile(p))
            if not inside:
                problems.append(f"No file matches {name}.")
        else:
            inside = [name]
        found.update(dict.fromkeys(inside))
    return list(found), problems


# ------------------------------------------------------ in a process of its own

@contextlib.contextmanager
def _to_ourselves(events: bool):
    """The output, for the answer alone: whatever a step prints meanwhile goes
    nowhere. For the window that is taken down to the level a C library
    prints at, since one stray line would spoil what it reads."""
    if not events:
        out = sys.stdout
        if hasattr(out, "reconfigure"):
            out.reconfigure(errors="replace")   # a console that has no such sign
        with open(os.devnull, "w", encoding="utf-8") as nowhere, \
                contextlib.redirect_stdout(nowhere):
            yield out
        return
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    yield out
    out.flush()


def _end_whatever_happens(seconds: float) -> None:
    """End this process then, by a timer that needs no turn in Python."""
    if sys.platform != "win32":
        faulthandler.dump_traceback_later(seconds, exit=True,
                                          file=open(os.devnull, "w"))
        return
    # On Windows that one gets stuck: once Qt is loaded, a process that is to
    # exit waits for the lock as well. Here the system's own timer calls
    # TerminateProcess, with -1 for "this one", and that waits for nothing.
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateTimerQueueTimer(
        ctypes.byref(wintypes.HANDLE()), None, kernel32.TerminateProcess,
        wintypes.HANDLE(-1), int(seconds * 1000), 0, 0)


class _Guard:
    """Watches over the check from a thread beside it: a step can't be told to
    stop, so when it has to be, the whole process ends."""

    def __init__(self, paths: list[str], out, events: bool,
                 quick: bool) -> None:
        self._paths, self._out, self._events = paths, out, events
        self._lock = threading.RLock()
        self._ends = None
        #: of the files that are done, and of the one it is at
        self.reports: list = []
        self._so_far = None
        if quick:
            from flograph.engine.check import QUICK_S
            # The check itself looks between steps. This is for a step that
            # goes on and on.
            self._ends = time.monotonic() + QUICK_S + _GRACE
            # And this for one that never lets go of Python's lock, as a
            # search for a pattern can: no thread gets a turn then, neither
            # the one that looks at the clock nor the one that sees the
            # window close.
            _end_whatever_happens(QUICK_S + _GRACE + _LAST)
        if events:
            # In place of our input, whatever a step may start is given none:
            # on Windows it would wait for the read below to end.
            told = os.dup(0)
            os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
            threading.Thread(target=self._until_closed, args=(told,),
                             daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()

    def tell(self, event: dict) -> None:
        if self._events:
            with self._lock:
                print(json.dumps(event), file=self._out, flush=True)
            return
        # `check` gives its report when it is done. This is the same one, for
        # when it does not get there.
        from flograph.engine.check import Finding, Report
        kind = event["event"]
        said = {k: v for k, v in event.items() if k not in ("event", "steps")}
        if kind == "start":
            self._so_far = Report(**said)
        elif kind == "step":
            self._so_far.findings[event["id"]] = Finding(**said)

    def done(self, report) -> None:
        """One file is. Its details come when they all are."""
        with self._lock:
            path = self._paths[len(self.reports)]
            self.reports.append(report)
            self._so_far = None
            if not self._events:
                print(f"{path}: {in_short(report)}", file=self._out,
                      flush=True)

    def _until_closed(self, told: int) -> None:
        try:
            while os.read(told, 1024):
                pass
        except OSError:
            pass
        os._exit(2)

    def _watch(self) -> None:
        import psutil

        from flograph.engine.pressure import read_memory
        mine = psutil.Process()
        most = mine.memory_info().rss + _TOO_MUCH * read_memory()[2]
        while True:
            time.sleep(0.2)
            if self._ends and time.monotonic() > self._ends:
                self._end("It took too long.")
            if mine.memory_info().rss > most:
                self._end("It needed too much memory.")

    def _end(self, why: str) -> None:
        if self._events:
            self.tell({"event": "end", "complete": False, "stopped": why})
            os._exit(2)
        from flograph.engine.check import Report
        with self._lock:
            if len(self.reports) == len(self._paths):
                return              # it is done, but for the printing
            report = self._so_far or Report(self._paths[len(self.reports)], "")
            report.stopped = why
            self.done(report)
            left = self._paths[len(self.reports):]
            for path in left:
                print(f"{path}: Not checked. The check ended before it got "
                      f"to this one.", file=self._out)
            _print_details(self.reports, self._out)
            self._out.flush()
            os._exit(_exit_code(self.reports, bool(left)))


# ---------------------------------------------------------------- in plain words

def in_short(report, pages: "Mapping[str, list[str]] | None" = None,
             notice: bool = False) -> str:
    """What came of it, in a sentence or two. With the `pages` each step is
    on, the figures on them are counted apart: they are what somebody looks
    at. For the `notice` in the corner they are enough, if there are any."""
    from flograph.engine.check import NO_RESULTS, SAVED_OVER, TOO_LATE

    if (report.newer or report.current
            or report.stopped.startswith((NO_RESULTS, _NOT_OPENED,
                                          _NOT_KNOWN))):
        return report.stopped
    update = left_open(report)
    if not (report.findings or report.complete or update):
        return f"The check did not finish. {report.stopped}"
    moved, stops = report.moved(), len(report.stops())
    shown = sum(f.id in (pages or ()) for f in moved)
    unknown = report.unchecked()
    said = []
    if moved:
        what = [_many(shown, "figure") + " on your pages"] if shown else []
        others = len(moved) - shown
        if others and not (shown and notice):
            what.append(_many(others, "other result" if shown else "result"))
        only = (shown if notice and shown else len(moved)) == 1
        said.append(
            f"{'At least ' if unknown or not report.complete else ''}"
            f"{' and '.join(what)} change{'s' * only} with the update.")
    if stops:
        said.append(f"{_many(stops, 'step')} now stop{'s' * (stops == 1)} "
                    f"with an error.")
    if not (report.complete or said and notice):
        # once they are saved over, nobody can say any more whether they did
        may = ("figures may differ from the ones you had"
               if report.stopped in (SAVED_OVER, TOO_LATE)
               else "figures may change")
        if notice and update:
            return (f"The update {update} in this flow, but the check did not "
                    f"finish, so {may}.")
        if not said:
            said = [f"The update {update} in this flow, so {may}." if update
                    else "Nothing that changes was found so far."]
        return " ".join(["The check did not finish.", report.stopped, *said])
    count = _many(len(unknown), "result")
    if said:
        if unknown and not notice:
            said.append(f"{count} could not be checked.")
        return " ".join(said)
    if unknown:
        if not update:
            return (f"Nothing that could be checked has changed; {count} "
                    f"could not be.")
        return (f"The update {update} in this flow, but {count} could not be "
                f"checked, so {'its' if len(unknown) == 1 else 'their'} "
                f"figures may change.")
    if frozen := kept_old(report):
        one = len(frozen) == 1
        return (f"The update changes no figure in this flow, but "
                f"{_names(frozen)} {'is' if one else 'are'} frozen and "
                f"keep{'s' * one} {'its result' if one else 'their results'} "
                f"from before a correction.")
    if any(f.held for f in report.findings.values()):
        return "The update changes no figure in this flow's results."
    states = {f.state for f in report.findings.values()}
    if not (report.updated or report.made_by or "frozen" in states):
        # So it is after a run and a save, and there the update can well have
        # made a difference. What did not have to run is still an older one's.
        every = ("Apart from what is switched off, every" if "off" in states
                 else "Every")
        return (f"{every} result in this file was worked out with the steps "
                f"as they are now, so there is nothing to compare.")
    return "The update makes no difference to this flow's results."


def kept_old(report) -> list[str]:
    """The names of the steps that were corrected, and are frozen, so that
    their old result stays."""
    return [f.label for f in report.findings.values()
            if f.state == "frozen" and f.kind == "corrected"]


def left_open(report) -> str:
    """"corrects Join and Card": the updated steps the check has no answer
    for, or "". Where nobody wrote down that something was put right, the
    update "changes" them."""
    ids = {f.id for f in report.unchecked()}
    if not report.complete:
        ids |= {n for u in report.updated for n in u["steps"]
                if n not in report.findings}
    updated = [u for u in report.updated if not ids.isdisjoint(u["steps"])]
    corrected = [u for u in updated if u["says"]]
    labels = list(dict.fromkeys(u["label"] for u in corrected or updated))
    if len(labels) > 3:
        labels[3:] = [_many(len(labels) - 3, "other step")]
    return labels and (f"{'corrects' if corrected else 'changes'} "
                       f"{_names(labels)}") or ""


def as_text(report, named: bool = False) -> str:
    """The whole answer as text, or "" if `in_short` says it all. `named` to
    say which file it is about."""
    label = lambda n: report.findings[n].label if n in report.findings else n
    lines: list[str] = []

    def section(title: str, body: Iterable[str]) -> None:
        body = [f"  {line}" for line in body]
        if body:
            lines.extend(["", title, *body])

    section("Updated steps in this flow", (
        " ".join([f"{u['label']} {u['from']} to {u['to']}" if u["from"] else
                  f"{u['label']}, now {u['to']}",
                  f"({_many(len(u['steps']), 'step')})"])
        + (f": {' '.join(u['says'])}" if u["says"] else "")
        for u in report.updated))
    section("What changes", _changes(report, label))
    section("What now stops with an error", (
        f"{f.label}{f.reason.removeprefix('now stops with an error')}"
        f"{_waits(f, label)}" for f in report.stops()))
    section("Left out by a step", (
        f"{f.label}: {line}"
        for f in report.findings.values() for line in f.lost))
    section("Not checked", _unchecked(report))

    section("Also", also(report, label))
    if not lines:
        return ""
    made_by = (f", its figures with {report.made_by}"
               if report.made_by not in ("", report.saved_by) else "")
    head = (f"{f'{report.path}: s' if named else 'S'}aved with flograph "
            f"{report.saved_by or '(it does not say which)'}{made_by}, "
            f"checked with {this_one(report)}")
    if report.moved():
        lines += ["", 'The figures after "is now" are for the data as it was '
                      'when the file was saved. A Run reads your files again, '
                      'so its figures are different if those have changed.']
    return "\n".join([head, *lines])


def this_one(report) -> str:
    """The flograph of the check. Steps are corrected between two releases as
    well, and whoever runs it from its source has both under one number."""
    return (f"a later edition of {report.version}"
            if report.version in report.made_by.split(", ")
            else report.version)


def also(report, label) -> list[str]:
    """What else there is to know, a line each: what neither changes nor
    could not be checked, and why not. `label` gives a step's name."""
    held = [f.label for f in report.findings.values() if f.held]
    off = sum(f.state == "off" for f in report.findings.values())
    return [
        *([f"{_many(len(held), 'result')} with the same figures, held or "
           f"ordered another way: {_names(held)}."] if held else ()),
        *(f"{f.label} {f.reason}." for f in report.findings.values()
          if f.state == "frozen"),
        *([f"Your own edited copy of a corrected step, which the correction "
           f"may or may not reach: {_names(map(label, report.own_copies))}."]
          if report.own_copies else ()),
        *([f"Switched off, or after a step that is, and left out: "
           f"{_many(off, 'step')}."] if off else ()),
        *report.notes]


def _changes(report, label) -> list[str]:
    groups: dict[tuple, list] = {}
    for f in report.moved():
        groups.setdefault(tuple(f.because), []).append(f)
    lines = []
    for starts, findings in groups.items():
        # a start that may lie higher up says so in its last sentence
        higher = next((there for f in findings if f.began and (
            there := f.words.partition(" begins here or in ")[2])), "")
        lines.append(f"Beginning at {_names(map(label, starts), len(starts))}"
                     f"{', or in ' * bool(higher)}{higher.rstrip('.')}:")
        lines += [f"  {f.label}: {_change(f)}{_waits(f, label)}"
                  for f in findings]
    return lines


def _change(f) -> str:
    said = " ".join(f.words.split())
    if f.old or f.new:
        what = f"{f.what}: " if f.what else ""
        change = f" ({f.change})" if f.change else ""
        said = f"{what}{f.old or 'nothing'} is now {f.new or 'nothing'}{change}"
    if f.not_written:
        said += f". Not written: the next Run writes it to {f.not_written}"
    return " ".join(said.split())


def _waits(f, label) -> str:
    return (f" (once {label(f.waits_for)} is asked to run)"
            if f.waits_for else "")


def _unchecked(report) -> list[str]:
    reasons: dict[str, list[str]] = {}
    for f in report.unchecked():
        reasons.setdefault(f.reason, []).append(f.label)
    return [f"{_names(names)}: {why}"
            + (" (--own-code runs it)" if why == check_steps.OWN_CODE else "")
            for why, names in reasons.items()]


def _many(count: int, thing: str) -> str:
    return f"{count} {thing}{'s' * (count != 1)}"


def _names(labels: Iterable[str], most: int = 8) -> str:
    """The first few of them, in one line."""
    labels = list(dict.fromkeys(labels))
    shown = labels[:most]
    if len(labels) > most:
        return f"{', '.join(shown)} and {len(labels) - most} more"
    return " and ".join(filter(None, [", ".join(shown[:-1]), shown[-1]]))
