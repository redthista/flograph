"""Run Flow with a table wired to it: its child flow is run for each row. This
is the half that waits, in the step itself; `rows_run` is the half in the
child process, and says how the two talk to each other.

A row that fails doesn't stop the ones after it. Nor does a child process that
ends in the middle of a row, or takes longer over one than it may: another one
goes on with the next, unless that happens to three in a row. What would go
wrong with every row stops all of it.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Optional

from flograph import secrets, sources
from flograph.core import clock, dates, file_names, headings, losses
from flograph.launch import run_command

from . import runlog

#: What the column `status` says of a row
OK, FAILED, NOT_RUN = "done", "failed", "not run"

#: The files the two halves share, in a folder that is gone afterwards
JOB, DONE = "rows.json", "done.jsonl"

_CELL = re.compile(r"\{([^{}]+)\}")


# --------------------------------------------------------- the child process

def scratch_folder(prefix: str) -> tempfile.TemporaryDirectory:
    """For what a child and its parent hand each other. A program that a step
    of the child opened, and left open, can have the log there in use: what is
    done is done all the same."""
    return tempfile.TemporaryDirectory(prefix=prefix,
                                       ignore_cleanup_errors=True)


def start(args: list[str], folder: Path, log) -> subprocess.Popen:
    """`flograph run <args>`, in this folder, with all it says in `log`."""
    env = os.environ.copy()
    if sources.asked_anew():
        env[sources.ANEW] = "1"
        if "--capture-output" in args and "--always-run" not in args:
            args = [*args, "--always-run"]
    return subprocess.Popen(
        run_command("run", *args), cwd=folder, stdout=log,
        stderr=subprocess.STDOUT, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def stop(process: subprocess.Popen) -> None:
    """End a child and all that it started, and wait until they are gone.

    The whole tree, not just the process we started: a Windows venv's
    python.exe is a launcher, and the real interpreter beneath it exits a
    moment later, with the log still open until it does. Anything the child
    flow itself started would otherwise outlive it.
    """
    import psutil

    try:
        root = psutil.Process(process.pid)
        tree = [*root.children(recursive=True), root]
    except psutil.NoSuchProcess:
        tree = []
    for member in tree:
        try:
            member.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(tree, timeout=2)
    for member in alive:
        try:
            member.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(alive, timeout=5)
    process.wait()


def last_words(log_file: Path) -> list[str]:
    """The end of what a child said."""
    try:
        with log_file.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - 65536))
            return stream.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []


# ------------------------------------------------------ the table, as text

def as_typed(series) -> list[str]:
    """The cells of a column as somebody would type them into a Variables
    step: 1001 and not 1001.0, 2026-03-04 for a date, with the time if it has
    one, nothing for a blank."""
    import pandas as pd

    from flograph.core.amounts import whole_text

    return ["" if pd.isna(text) else
            (headings.heading_text(value) if hasattr(value, "year") else
             text).strip()
            for value, text in zip(series, whole_text(series))]


def _job(table, typed: dict[str, str], output: str) -> dict:
    """What the child is to know: `rows_run._Plan` reads it."""
    names = [headings.heading_text(label) for label in table.columns]
    cells: dict[str, list[str]] = {}    # {variable: the columns it is from}
    texts: dict[str, list[str]] = {}
    of: dict[str, list[str]] = {}

    def column(heading: str) -> list[str]:
        if heading not in texts:
            texts[heading] = as_typed(table.iloc[:, names.index(heading)])
        return texts[heading]

    def filled(line: str, at: int) -> str:
        text, end = "", 0
        for cell in _CELL.finditer(line):
            text += line[end:cell.start()]
            value = column(asked[cell[0]])[at]
            # after C:/reports/ a cell is a name, as it is in a setting
            text += (file_names.from_value(value, True)
                     if file_names.is_full(text) else value)
            end = cell.end()
        return (text + line[end:]).strip()

    asked: dict[str, str] = {}          # {"{Customer Name}": its heading}
    for name, line in typed.items():
        for cell in _CELL.finditer(line):
            label = headings.find(table, cell[1].strip())
            asked[cell[0]] = headings.heading_text(label)
            cells.setdefault(name, []).append(asked[cell[0]])
        of[name] = [filled(line, at) for at in range(len(table))]
    columns = [name for name in dict.fromkeys(names)
               if name.isidentifier() and name not in typed]
    for name in columns:
        cells[name], of[name] = [name], column(name)
    # each line as text, a heading, text, a heading, and so on, text
    lines = {name: [asked[f"{{{part}}}"] if at % 2 else part
                    for at, part in enumerate(_CELL.split(line))]
             for name, line in typed.items()}
    return {
        "typed": list(typed), "columns": columns, "cells": cells,
        "lines": {**{name: ["", name, ""] for name in columns}, **lines},
        "headings": list(texts),
        "others": [name for name in dict.fromkeys(names)
                   if name not in columns and name not in asked.values()],
        "twice": [name for name in dict.fromkeys(names)
                  if names.count(name) > 1],
        "rows": [[at + 1, {name: of[name][at] for name in of},
                  [text[at] for text in texts.values()]]
                 for at in range(len(table))],
        "count": len(table), "output": output, "order": dates.order()}


# ---------------------------------------------------------------- the rows

def run(ctx, table, project: Path, typed: dict[str, str], output: str,
        timeout: int):
    """The table, with what came of each of its rows. `timeout`: how many
    seconds one row may take."""
    with scratch_folder("flograph-rows-") as scratch:
        rows = _Rows(ctx, table, project, typed, output, timeout,
                     Path(scratch))
        if not len(table):
            ctx.lost(f"The table {runlog.NO_ROWS}")
        if table.shape[1]:      # also without rows: is there a value to give?
            rows.do_all()
        return rows.result()


class _Rows:
    def __init__(self, ctx, table, project: Path, typed: dict[str, str],
                 output: str, timeout: int, scratch: Path) -> None:
        self.ctx, self.table, self.project = ctx, table, project
        self.typed, self.timeout, self.scratch = typed, timeout, scratch
        self.job = _job(table, typed, output)
        self.about: dict = {}
        self.who: dict[int, str] = {}   # {row: whose report it makes}
        self.came: dict[int, dict] = {}     # {row: the line about it}
        #: {file: (the row that wrote it, the values its step went by)}
        self.written: dict[str, list] = {}
        self.did: set[str] = set()    # what was added or sent, for whom
        self.again: dict[str, str] = {}     # {step: the row it did so again}
        self.reads: list[dict] = []
        #: where the child stands, as its records say
        self.stands: dict[str, Any] = {}
        self.when: list[float] = []
        self.children = 0
        self.every = ""         # what is wrong for every row

    def do_all(self) -> None:
        waiting, ends = self.job["rows"], []
        while waiting or not self.children:
            why = self._a_child(waiting)
            waiting = [row for row in waiting if row[0] not in self.came]
            ends = [*([] if self.finished else ends),
                    *([_called(self.begun)] if self.begun else [])]
            if self.every:
                why = f"Every row needs what failed: {self.every}"
            elif why and not (self.begun or self.finished):
                # Another one would only end at the same place.
                if not any(line["status"] != NOT_RUN
                           for line in self.came.values()):
                    raise RuntimeError(why)
                why = f"Not tried any more. {why}"
            elif len(ends) == 3:
                why = (f"Not tried any more, because {self.project.name} had "
                       f"to be started again at three rows one after the "
                       f"other: {ends[0]}, {ends[1]} and {ends[2]}.")
            else:
                continue
            self._leave(waiting, why)
            break
        self._tell()

    # ......................................................... one process

    def _a_child(self, waiting: list) -> str:
        """Have a process do these rows. What comes back is why it ended
        before it was through, or ""."""
        self.children += 1
        self.finished, self.over = False, False
        self.begun: Optional[dict] = None
        folder = self.scratch / str(self.children)
        folder.mkdir()
        job = folder / JOB
        job.write_text(json.dumps({
            **self.job, "rows": waiting, "wrote": self.written,
            "failed": any(row["status"] == FAILED
                          for row in self.came.values())}), encoding="utf-8")
        log_file = folder / "child.log"
        with log_file.open("w", encoding="utf-8", errors="replace") as log:
            process = start([str(self.project), "--rows", str(job),
                             "--date-order", dates.order()],
                            self.project.parent, log)
            try:
                in_time = self._follow(process, folder / DONE)
            except BaseException:
                stop(process)
                raise
            if not in_time:
                stop(process)
        if self.over or self.every:
            return ""
        said = [line for line in last_words(log_file) if line.strip()]
        for line in said:
            self.ctx.log(line)
        at = (f"at {_called(self.begun)}" if self.begun else
              "between two rows" if self.finished else "before its first row")
        why = (f"it took longer than {self.timeout} s, the Timeout of this "
               f"step" if not in_time else
               f"its process ended {at} with code {process.returncode}. What "
               f"it said last is in the Log")
        if said and not (self.begun or self.finished):
            why += f": {said[-1].strip(' .')}"
        if self.begun is not None:
            self._take({**self.begun, "row": self.begun["begins"],
                        "status": FAILED,
                        "message": why[0].upper() + why[1:] + "."})
        return f"{self.project.name}: {why}."

    def _follow(self, process: subprocess.Popen, done: Path) -> bool:
        """Take in what the child writes, until it ends. False if a row took
        too long."""
        read, since = 0, time.monotonic()
        while True:
            ended = process.poll() is not None      # before the last look
            try:
                with done.open("rb") as stream:
                    stream.seek(read)
                    new = stream.read()
            except OSError:
                new = b""
            new = new[:new.rfind(b"\n") + 1]        # a line that is whole
            read += len(new)
            for line in map(json.loads, new.splitlines()):
                self._take_in(line)
                if "did" not in line:       # in the middle of a row
                    since = time.monotonic()
            if ended:
                return True
            self.ctx.check_cancelled()
            if time.monotonic() - since >= self.timeout:
                return False
            time.sleep(0.1)

    # .................................................... a line from the child

    def _take_in(self, line: dict) -> None:
        if "refused" in line:
            raise self._refusal(line)
        if "about" in line and not self.about:
            self.about, self.who = line["about"], dict(line["who"])
            self._say_about()
        elif "saved" in line and self.children == 1:
            for words in line["saved"]:
                self.ctx.log(f"In {self.project.name}: {words}")
        elif "begins" in line:
            self.begun = line
        elif "did" in line:
            label, *what = line["did"]
            done = json.dumps(what)
            # what own code does is a guess, and here it may well be meant
            if done in self.did and (self.children > 1
                                     or not line["own_code"]):
                self.again.setdefault(label, _called(self.begun or {}))
            self.did.add(done)
        elif "row" in line:
            self.finished |= line["status"] != NOT_RUN
            self.begun = None
            self._take(line)
        elif "every" in line:
            self.every = line["every"]
        elif "over" in line:
            self.over = True

    def _refusal(self, line: dict) -> Exception:
        if not line["cell"]:
            return ValueError(line["refused"])
        fix = {**dates._convert(line["heading"], dates._FORMAT[dates.order()]),
               "port": "table"}
        return dates.DateOrderError(line["refused"], line["heading"],
                                    line["cell"], fix)

    def _take(self, line: dict) -> None:
        """How a row went, and the others that ask for the same."""
        for number in [line["row"], *line["also"]]:
            self.came[number] = line
        self.written.update({file: [_called(line), values] for file, values
                             in line.get("wrote", {}).items()})
        read = line.get("reads")
        if read:
            self.when += filter(None, [read["when"]])       # 0: not known
            self.reads += [r for r in read["reads"] if r not in self.reads]
            self.stands = {key: read[key] for key in ("was", "start")
                           if key in read}
        if self.children > 1 and line["status"] == OK:
            line["message"] = ("The data was read again for this row: the "
                               "process before it had ended in the middle.")
        self.ctx.log(self._in_a_line(line))
        self.ctx.progress(len(self.came) / len(self.table))

    def _leave(self, waiting: list, why: str) -> None:
        """What is still to do is not done."""
        for number, _values, _empty in waiting:
            self.came.setdefault(number, {
                "row": number, "also": [], "status": NOT_RUN, "message": why,
                "left": True})

    # ............................................................ in words

    def _say_about(self) -> None:
        about, name = self.about, self.project.name
        same = [n for n in about["used"] if n not in self.typed]
        ways = ([f"{', '.join(same)} from the column{'s' * (len(same) > 1)} "
                 f"of that name"] if same else [])
        ways += [f"{n} = " + ("(hidden)" if secrets.is_secret_value(n, text)
                             else text)
                 for n, text in self.typed.items()]
        self.ctx.log(f"Set for each row: {'; '.join(ways)}.")
        if about["kept"]:
            self.ctx.log(f"The same for every row, as {name} has it: " + ", ".join(
                f"{n} = {value}" for n, value in about["kept"].items()) + ".")
        if about["carried"]:
            self.ctx.log(f"Columns that are only carried along: "
                         f"{', '.join(about['carried'])}.")
        for note in about["notes"]:
            self.ctx.log(f"In {name}: {note}")
        self._say_spaces({heading for n in about["used"]
                          for heading in self.job["cells"].get(n, ())})

    def _say_spaces(self, used: set[str]) -> None:
        """A name with a space behind it is not found by the name alone. The
        row is said and not the cell: that can be a password."""
        for at, label in enumerate(self.table.columns):
            heading = headings.heading_text(label)
            if heading not in used:
                continue
            used.remove(heading)        # of two with one name it is the first
            cells = self.table.iloc[:, at]
            spaced = [row for row, cell in enumerate(cells, 1)
                      if isinstance(cell, str) and cell != cell.strip() != ""]
            if spaced:
                self.ctx.lost(
                    f"{len(spaced)} of {len(cells)} cells in {heading} "
                    f"{'has' if len(spaced) == 1 else 'have'} a space at the "
                    f"beginning or the end, which is not used. If it is in "
                    f"the data of {self.project.name} as well, a filter set "
                    f"to equals doesn't find it there. Take it away in both, "
                    f"with String Manipulation set to strip, such as in row "
                    f"{spaced[0]}")

    def _in_a_line(self, line: dict) -> str:
        called = f", {line['name']}" if line.get("name") else ""
        words = f"{line['row']} of {len(self.table)}{called}: "
        took = f"{line.get('seconds', 0):.1f} s"
        if line["status"] == OK:
            files = [os.path.basename(path) for path in line["files"]]
            words += f"{', '.join(files) or 'done'}, {took}"
        else:
            words += f"{line['status']}"
            words += f" after {took}" if "seconds" in line else ""
            words += f". {line['message']}"
        also = line["also"]
        return words + (f" (the same for row{'s' * (len(also) > 1)} "
                        f"{', '.join(map(str, also))})" if also else "")

    def _tell(self) -> None:
        """What the rows come to: nothing at all is an error of this step."""
        from flograph.sources import note_reads

        came = self.came
        if self.again:
            self.ctx.lost(
                f"In {self.project.name}, "
                f"{runlog.names_in_words(self.again)} did the same thing once "
                f"more at {next(iter(self.again.values()))}. What was added or "
                f"sent may be there twice")
        failed = [n for n in sorted(came) if came[n]["status"] == FAILED]
        left = [n for n in sorted(came) if came[n].get("left")]
        if came and not any(line["status"] == OK for line in came.values()):
            if self.every:
                raise RuntimeError(self.every)
            first = came[min(failed or came)]
            raise RuntimeError(
                f"No row {'went well' if failed else 'could be run'}. "
                f"{_called(first)}: {first['message']}"
                + (f" {came[left[0]]['message']}" if left else ""))
        if self.when:
            note_reads({"when": min(self.when), "reads": self.reads,
                        **self.stands})
        if failed or left:
            clock.note(clock.AGAIN)
            self._lost(failed + left, runlog.ROWS_FAILED + (
                " or were not tried" if left else "") + ". The next Run does "
                "all rows again. The column message says why each failed")
        # an empty line under a table from Excel is no loss
        blank = [n for n in sorted(came) if came[n].get("blank")
                 and self._has_something(n)]
        loose = [n for n in sorted(came) if came[n].get("blank") == []]
        self._lost(loose, f"rows {'was' if len(loose) == 1 else 'were'} not "
                          f"run, because a filter would give "
                          f"{'it' if len(loose) == 1 else 'them'} something "
                          f"else than {'its' if len(loose) == 1 else 'their'} "
                          f"own. The column message says what to change")
        self._lost(blank, f"rows w{'as' if len(blank) == 1 else 'ere'} not "
                          f"run, because a filter takes a blank for everybody. "
                          f"Fill in the blanks first, such as with Missing "
                          f"Values. They are in " + in_words(
                              each for n in blank for each in came[n]["blank"]))
        for path, times in Counter(read["path"] for read in self.reads
                                   if read["kind"] == sources.FILE).items():
            if times > 1 and file_names.key(path) not in self.written:
                self.ctx.lost(
                    f"{os.path.basename(path)} was saved again while the rows "
                    f"were done, so some are from the old one and some from "
                    f"the new. The next Run does all rows again")
        self._lost_in_the_child()

    def _lost(self, rows: list[int], what: str) -> None:
        import pandas as pd

        if rows:
            names = pd.Series([
                not line.get("blank") and line.get("name") or f"row {n}"
                for n in rows for line in [self.came[n]]])
            self.ctx.lost(f"{len(rows)} of {len(self.table)} {what}, such as "
                          f"{losses.examples(names)}")

    def _has_something(self, number: int) -> bool:
        return any(as_typed(self.table.iloc[number - 1:number, at])[0]
                   for at in range(self.table.shape[1]))

    def _lost_in_the_child(self) -> None:
        """One line for each thing a step of the child left out, however many
        rows it was for."""
        said: dict[tuple, dict[int, str]] = {}
        done = {line["row"]: line for line in self.came.values()
                if "lost" in line}
        for number, line in sorted(done.items()):
            for label, words in line["lost"]:
                about = re.sub(r"\d[\d,.]*", "#", losses.no_examples(words))
                said.setdefault((label, about), {})[number] = words
        for (label, _about), words in said.items():
            first = min(words)
            which = ("" if len(words) == len(done) and
                     len(set(words.values())) == 1 else
                     f"for {len(words)} of {len(done)} rows, here for row "
                     f"{first}, ")
            self.ctx.lost(f"In {self.project.name}, {which}{label}: "
                          f"{words[first]}")

    # .......................................................... the result

    def result(self):
        import numpy as np
        import pandas as pd

        from .cache_persistence import _load

        table = self.table.copy()
        lines = [self.came[n + 1] for n in range(len(table))]
        who = [self.who.get(n + 1) for n in range(len(table))]
        sources.has_made(
            [path for line in lines for path in line.get("files", ())],
            # of two rows with one report, the one that it was made for
            {path: name for name, line in reversed([*zip(who, lines)]) if name
             for path in line.get("files", ())},
            [name for name, line in zip(who, lines) if name
             and line["status"] != OK and not line.get("files")])
        columns: dict[str, Any] = {
            "report": ["; ".join(line.get("files", ())) for line in lines],
            "status": [line["status"] for line in lines],
            "message": [line["message"] for line in lines],
            "seconds": np.array([line.get("seconds", np.nan)
                                 for line in lines], dtype=float)}
        if self.about.get("output"):
            values = np.empty(len(lines), dtype=object)
            for at, line in enumerate(lines):
                if line.get("value"):
                    with open(line["value"], "rb") as stream:
                        values[at] = _load(stream)
            columns["value"] = pd.Series(
                values, index=table.index).infer_objects()
        names = headings.unique([*table.columns, *columns])[-len(columns):]
        for name, (wanted, cells) in zip(names, columns.items()):
            if name != wanted:
                self.ctx.log(f"The table has a column {wanted} of its own, so "
                             f"the new one is called {name}.")
            table[name] = cells
        return table


def _called(line: dict) -> str:
    """row 3 (Fjord A/S)"""
    number = line.get("row", line.get("begins"))
    return f"row {number}" + (f" ({line['name']})" if line.get("name") else "")


def in_words(names: Iterable[str]) -> str:
    """customer, region and month"""
    names = list(dict.fromkeys(names))
    return " and ".join(filter(None, [", ".join(names[:-1]), *names[-1:]]))
