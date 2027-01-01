"""A flow run once for each row of a table: what `flograph run --rows` does, in
the process that Run Flow starts for it. The other half is `flow_rows`.

One process does all the rows, one after another. The first is a run like any
other. For each one after it the variables get new values and the steps below
them run again, as when somebody moves a slider. So what hangs on no variable
has run once, and all the rows are from one reading of the data.

What there is to do is in a file, since the values of a table have no place on
a command line. What came of it goes into another one beside it, line by line
as it happens. Whoever waits for it sees each row as it is done, and knows
which one it was if this process ends in the middle.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional

from PySide6.QtCore import QCoreApplication, QEventLoop

from flograph import secrets, sources
from flograph.core import clock, conditions, dates, file_names
from flograph.core.bypass import passthrough
from flograph.core.column_refs import as_typed, find_outside_quotes
from flograph.core.headings import some
from flograph.core.ports import is_flow
from flograph.core.reportlinks import card_text, is_reader
from flograph.core.slicer import selected_paths, slicer_columns
from flograph.core.varlinks import (
    PATTERN, _param_texts, is_vars, providers,
)

from . import data_read, headless, outline, runlog
from .cache_persistence import (
    KeepOut, _dump, last_reads, lost_for_a_file, reads_behind,
    resolve_entries,
)
from .check_steps import (
    RUN_FLOW, acts, adds, hands_on, is_own_code, may_send, may_write,
)
from .flow_rows import DONE, FAILED, NOT_RUN, OK, in_words
from .scheduler import ExecutionEngine, RunFlags, build_plan
from .worker import see_steps_out


class _Refused(Exception):
    """Why no row can be done. The message is for whoever pressed Run, and
    `cell` a date in the column `heading` that can be read both ways."""

    def __init__(self, message: str, heading: str = "", cell: str = "") -> None:
        super().__init__(message)
        self.heading, self.cell = heading, cell


@dataclass
class _Row:
    """What is run once: a row, and those `also` that ask for the same."""
    number: int
    values: dict[str, str]          # {variable: its value}
    cells: list[str]                # the text of each of the job's headings
    name: str                       # "Fjord A/S", as it is called in the Log
    keys: dict[str, str]            # {heading: a cell that is a password}
    also: list[int] = field(default_factory=list)

    def __str__(self) -> str:
        return f"row {self.number}" + (f" ({self.name})" if self.name else "")


def run(graph, project: str, job_file: str, borrowed: bool, tell) -> int:
    """Do the rows in this file. `borrowed` as in `headless.reads_behind`."""
    with open(job_file, encoding="utf-8") as stream:
        job = json.load(stream)
    with open(os.path.join(os.path.dirname(job_file), DONE), "a",
              encoding="utf-8") as done:
        def write(**line: Any) -> None:
            print(json.dumps(line), file=done, flush=True)

        try:
            plan = _Plan(graph, project, job)
        except _Refused as exc:
            write(refused=str(exc), heading=exc.heading, cell=exc.cell)
            return tell.refuse(str(exc))
        write(about=plan.about(), who=plan.who())
        for row, why, blank in plan.not_run:
            write(row=row.number, also=row.also, name=row.name, status=NOT_RUN,
                  message=why, blank=blank)
        if plan.rows:
            _Work(plan, os.path.dirname(job_file), borrowed, write,
                  tell).do_all()
        write(over=True)
    return 0


# ------------------------------------------------------- what there is to do

class _Plan:
    """The rows and the flow brought together, before anything is run. Raises
    `_Refused` for what would go wrong with every row, or go unnoticed."""

    def __init__(self, graph, project: str, job: dict) -> None:
        self.graph, self.project, self.job = graph, project, job
        self.flow = os.path.basename(project)
        #: {variable: the flow has it like this}
        self.there = {var.name: var for var in outline._variables(graph)}
        #: the variables that rows set, those typed into Run Flow first
        self.providers = providers(graph)
        self.used = self._used()
        #: and those of them with a cell in them, and not only typed words
        self.cells = [name for name in self.used if name in job["cells"]]
        if not self.cells:
            raise _Refused(self._no_match())
        #: and the headings of the columns those are from
        self.of = {name: job["cells"][name] for name in self.cells}
        self.steps = {self.there[name].node_id for name in self.used}
        #: `(a row that is not to be run, why, its columns with nothing in
        #: them)`
        self.not_run: list[tuple[_Row, str, list[str]]] = []
        self.rows = self._rows()
        self.single = job.get("count", 1) == 1
        self._dates_read_one_way()

        self.holds, unknown = headless.frame_members(graph)
        self.flags = RunFlags(graph, self.holds)
        self.stored = headless._Stored(resolve_entries(graph, project))
        if unknown:
            raise _Refused(headless._cant_tell_what_is_in(unknown, project))
        refused = headless._not_settable(
            graph, project, self.stored, self.flags, self.holds,
            {name: self.there[name].node_id for name in self.used}, self.steps)
        if refused:
            raise _Refused("\n".join(refused))

        self.out, self.causes = headless.left_out(graph, self.stored,
                                                  self.flags)
        self.outputs = [
            n for n, node in graph.nodes.items()
            if node.type_id == "flograph.scripting.flow_output" and
            str(node.params.get("name", "")).strip() == job["output"] != ""]
        self.targets = self._targets()
        self.output = next((n for n in self.outputs if n in self.targets),
                           None)
        self.below = self.reached_by(self.used)
        self._keep_to_their_own()
        #: steps whose result is another for another row of this table
        self.varies = self.reached_by(
            name for name in self.used
            if len({row.values[name] for row in self.rows}) > 1)
        self.goes_by = self._what_goes_by()
        self._each_is_its_own()

    # ................................................ columns and variables

    def _used(self) -> list[str]:
        job, there, published = self.job, self.there, self.providers
        for name in job["typed"]:
            if name in there:
                continue
            if name in published:
                by = self.graph.nodes[published[name][0]].label
                raise _Refused(
                    f"The variable {name} comes from [{by}] in {self.flow}, "
                    f"which can't be set from outside. A Variables step or an "
                    f"input control of its own can.")
            raise _Refused(f"{self.flow} has no variable {name}. "
                           f"{self._has()}")
        used = [*job["typed"],
                *(name for name in job["columns"] if name in there)]
        for name in used:
            if name in job["twice"] and name not in job["typed"]:
                raise _Refused(f"Two columns are called {name}, so it can't "
                               f"be told which of them the variable is to "
                               f"have. Rename one.")
            by = published.get(name, ())
            if len(by) > 1:
                raise _Refused(
                    f"{runlog.names_in_words(self.graph.nodes[n].label for n in by)}"
                    f" in {self.flow} both give the variable {name}, so no "
                    f"step can use it. Rename one of the two.")
        nearly = {_letters(name): name for name in there if name not in used}
        for heading in [*job["others"], *job["columns"]]:
            name = nearly.get(_letters(heading))
            if name and heading not in used:
                raise _Refused(
                    f"The column {heading} is not used, because the variable "
                    f"in {self.flow} is called {name}. If it is for that, "
                    f"write this line in Variables: {name} = {{{heading}}}. If "
                    f"not, give the variable its value there: {name} = "
                    f"{there[name].value}")
        return used

    def _has(self) -> str:
        if not self.there:
            return ("It has none that can be set. Give it a Variables step, or "
                    "an input control with a Variable name, and write "
                    "${name} where a row is to make the difference.")
        return f"It has {some(list(self.there), 12)}."

    def _no_match(self) -> str:
        if not self.there:
            return f"{self.flow} has no variable for a row to set. {self._has()}"
        headings = [*self.job["columns"], *self.job["others"]]
        return (f"No column has the name of a variable of {self.flow}. The "
                f"columns are {some(headings, 12)}. The variables are "
                f"{some(list(self.there), 12)}. For each that a row is to set, "
                f"write a line in Variables, such as: {next(iter(self.there))}"
                f" = {{{next(iter(headings), 'Column')}}}")

    def _rows(self) -> list[_Row]:
        """The rows to run. Not one with a blank: given that, most filters
        keep the rows of all the others."""
        same: dict[tuple, _Row] = {}
        used = dict.fromkeys(
            each for name in self.cells for each in self.job["cells"][name])
        for number, values, cells in self.job["rows"]:
            asked = {name: values[name] for name in self.used}
            text = dict(zip(self.job["headings"], cells))
            keys = {heading: cell for heading, cell in text.items()
                    if secrets.is_secret_value(heading, cell)}
            new = _Row(number, asked, cells, _called(asked, self.of, keys),
                       keys)
            blank = [each for each in used if not text[each]]
            if blank:
                self.not_run.append(
                    (new, f"It has nothing in {in_words(blank)}.", blank))
                continue
            row = same.setdefault(tuple(asked.values()), new)
            if row is not new:
                row.also.append(number)
        return list(same.values())

    def _dates_read_one_way(self) -> None:
        """03/04/2026 is typed into the variable as it is, and read by this
        flow. The one it comes from may read it the other way round."""
        if self.graph.date_order == self.job["order"]:
            return
        for name, headings in self.job["cells"].items():
            for row in self.rows if name in self.used else ():
                cell = row.values[name]
                both = {dates.moment(cell, order)
                        for order in (dates.DAY, dates.MONTH)}
                if None not in both and len(both) == 2:
                    raise _Refused(
                        f"{self.flow} reads dates {self.graph.date_order} "
                        f"first and this flow reads them {self.job['order']} "
                        f"first, so '{cell}' in the column {headings[0]} would "
                        f"be another day there. Turn the column into dates "
                        f"first, with Convert Types.", headings[0], cell)

    # ............................................................ the steps

    def _keep_to_their_own(self) -> None:
        """Don't run Ann if a filter would keep the rows of Joanna for her, or
        "Acme, Inc." if it would keep those of Acme. A * in the cell is meant:
        it stands for any text."""
        graph, moved = self.graph, self.reached_by(self.cells)
        everybody = [*self.rows, *(row for row, _why, _blank in self.not_run)]
        #: filters that nobody can look into from here, in words for the Log
        self.unseen: list[str] = []
        for n in graph.topo_order():
            node = graph.nodes[n]
            if (n not in moved or node.bypassed or n in self.out
                    or self.targets.isdisjoint({n, *graph.downstream(n)})):
                continue
            if node.type_id == RUN_FLOW:
                self.unseen.append(
                    f"[{node.label}] runs a flow of its own for each row. The "
                    f"filters in it are not looked at, so set Match to equals "
                    f"there.")
            elif node.type_id == _SLICER:
                deep = len(slicer_columns(node.params.get("column"))) > 1
                self._read_as_meant(
                    node, str(node.params.get("selected") or ""),
                    _count_ticks if deep else selected_paths,
                    "Selected values", "" if deep else "[{}]",
                    ' If several names are meant, write the cell as '
                    '["Acme", "Beta"].')
            elif node.type_id == _FILTER:
                self._look_for_one(node, moved, everybody)
            elif _WORD.search(self._plain(str(node.params.get(
                    _FILES_BY.get(node.type_id, "include_pattern")) or ""))):
                self.unseen.append(
                    f"[{node.label}] picks its files by a name. Which it finds "
                    f"is not looked at, and Acme*.csv finds those of Acme "
                    f"North as well.")
            for setting in _CONDITIONS.get(node.type_id, ()):
                for line in str(node.params.get(setting) or "").splitlines():
                    line = line.strip()
                    for _column, how, name in self._read_as_meant(
                            node, line, _conditions(node), line, "{}"):
                        if how == "=":
                            plain = self._plain(line)
                            self._find_no_other(
                                node, "equals", name, everybody,
                                quoted=any(f"{quote}{name}{quote}" in plain
                                           for quote in "'\""))

    def _leave_out(self, amiss: Callable[[_Row], str]) -> None:
        """Don't run the rows that something is amiss with."""
        why = [(row, amiss(row)) for row in self.rows]
        self.rows = [row for row, words in why if not words]
        self.not_run += [(row, words, []) for row, words in why if words]

    def _look_for_one(self, node, moved: set[str], everybody: list[_Row]
                      ) -> None:
        """Column, Match and Value of a Filter Rows."""
        how, wire = node.params.get("match"), self.graph.input_connection(
            node.id, "value")
        text = self._typed_into(node, "value")
        if how not in _LOOSELY or not text and not wire:
            return
        if not text:
            if wire.src_node in moved and _LOOSELY[how]:
                self.unseen.append(
                    f"[{node.label}] looks for what "
                    f"[{self.graph.nodes[wire.src_node].label}] gives. Nobody "
                    f"can tell that beforehand, so set Match to equals there.")
            return
        plain = self._plain(text)
        if how == "is one of":
            fixed = any(is_vars(self.graph.nodes[self.there[name].node_id])
                        for _env, name in PATTERN.findall(text)
                        if name in self.cells)
            meant = _names(plain)
            self._leave_out(lambda row: "" if (
                "\n" in _put(plain, row.cells)
                or _names(_put(plain, row.cells)) == _put(meant, row.cells))
                else f"With Match set to {how}, [{node.label}] takes a comma "
                     f"for the end of a name. Set it to equals. If several "
                     f"names are meant, put each on a line of its own in the "
                     f"cell." + fixed * (
                         " For that the variable has to come from a Text "
                         "control, not from a Variables step."))
        self._find_no_other(node, how, plain, everybody, text)

    def _find_no_other(self, node, how: str, plain: str,
                       everybody: list[_Row], text: str = "",
                       quoted: bool = False) -> None:
        """Don't run a row if a filter that looks for this finds the name of
        another one as well. `quoted`: it stands in quotes, under Conditions,
        so that no number is made of it."""
        if not _WORD.search(plain):
            return
        fold = str if node.params.get("case_sensitive") else str.casefold
        column = node.params.get("column")
        equals = "Set it to equals."
        named, laid = plain, []
        its_own: list[str] = []         # variables, if there is no more to it
        if how == _PATTERN:
            # A pattern is laid on the names of the others. Between two cells
            # can be more of it, such as \s+ or .*, or what was not meant as
            # any. So both are tried, as typed and as it stands in a name.
            # With equals, all that would be looked for as it stands there.
            some_of = _VARIABLES.search(text)[0]
            only = _BETWEEN.sub(_in_a_name, some_of)
            named = self._plain(only)
            for a_pattern, on in dict.fromkeys([
                    (self._plain(text.replace(some_of, only)), named),
                    (plain, named), (plain, self._plain(some_of))]):
                laid.append((a_pattern, [
                    (fold(_put(named, row.cells)), _put(on, row.cells), row)
                    for row in everybody]))
            if only != text.strip():
                equals = f"Set it to equals, with only {only} as its Value."
            if text.removeprefix("^").removesuffix("$") == some_of:
                its_own = [name for _env, name in PATTERN.findall(text)
                           if name in self.cells]
        names: dict[str, dict[str, _Row]] = {}
        for row in everybody:
            name = _put(named, row.cells)
            names.setdefault(fold(name), {}).setdefault(name, row)
        numbers: dict[float, list[str]] = {}    # 1,000 and 1000 are one
        for name in names if how == "equals" and not quoted else ():
            if (number := conditions.typed_number(name)) is not None:
                numbers.setdefault(number, []).append(name)

        def one_number(name: str) -> Optional[_Row]:
            """Another whose name is the same number, if equals goes by it."""
            alike = numbers.get(conditions.typed_number(name), ()) \
                if numbers else ()
            if len(alike) < 2:
                return None
            import pandas as pd

            try:
                found = conditions.mask(pd.Series(alike, dtype=object), "=",
                                        name)
            except ValueError:
                return None         # the step itself says what is wrong
            return next((next(iter(names[each].values()))
                         for each, hit in zip(alike, found)
                         if hit and each != name), None)

        def amiss(row: _Row) -> str:
            name = _put(named, row.cells)
            if how == _PATTERN:
                try:
                    looks = [(re.compile(
                        _put(a_pattern, row.cells), 0 if fold is str
                        else re.IGNORECASE).search, on)
                        for a_pattern, on in laid]
                except re.error:
                    return ""       # the step itself says what is wrong
                if not all(_finds_itself(row.values[each])
                           for each in its_own):
                    return (f"With Match set to {how}, [{node.label}] reads "
                            f"this cell as a pattern, and that doesn't find "
                            f"the name itself. {equals} If the cell is meant "
                            f"as a pattern, write {as_typed(column)} matches "
                            f'"{text}" under Conditions instead.')
                other = next((its for finds, on in looks
                              for each, there, its in on
                              if each != fold(name) and finds(there)), None)
            else:
                other = next((next(iter(rows.values()))
                              for each, rows in names.items()
                              if each != fold(name)
                              and _LOOSELY[how](each, fold(name))), None
                             ) if _LOOSELY[how] else None
            if other is not None:
                return (f"With Match set to {how}, [{node.label}] would get "
                        f"what belongs to {other} as well. {equals} "
                        f"If it is meant, write {as_typed(column)} "
                        f"{'matches' if how == _PATTERN else how} "
                        f'"{text}" under Conditions instead.')
            other = one_number(fold(name))
            if other is not None:
                return (f"[{node.label}] takes this name and that of {other} "
                        f"for one number, so it would get what belongs to "
                        f"both. " + (
                            f'Write {as_typed(column)} = "{text}" under '
                            f"Conditions instead, with the quotes." if text
                            else "Put quotes round the name in its "
                                 "Conditions."))
            other = next((row for each, row in names[fold(name)].items()
                          if each != name), None)
            return "" if other is None else (
                f"[{node.label}] makes no difference between capitals and "
                f"small letters, so it would get what belongs to {other} as "
                f"well. If the two are one, write it the same way in both "
                f"rows. If they are not, tick Match case.")
        self._leave_out(amiss)

    def _read_as_meant(self, node, text: str, read: Callable[[str], list],
                       where: str, whole: str, several: str = "") -> list:
        """Don't run a row if a step reads this text another way with its
        cells in it than with a plain word for each: "Smith or Jones" as two
        names. What comes back is how it is read, with words for the cells.
        `whole`: what goes round a text that is in quotes, or "" if that is no
        help. `several`: how a cell says that it is a list."""
        plain = self._plain(text)
        try:
            meant = read(plain)
        except ValueError:
            # the cell is more than a name, such as a condition
            if _WORD.sub("", plain).strip() and _WORD.search(plain):
                self.unseen.append(
                    f"[{node.label}] has {text}, and whether that can find "
                    f"the lines of another one can't be seen beforehand. Put "
                    f"the heading in `backticks` and the name in quotes.")
            return []
        better = whole.format(_BARE.sub(
            lambda found: f'"{found[0]}"' if found[1] in self.cells
            else found[0], text))

        def as_meant(text: str, row: _Row) -> bool:
            try:
                return (_put(read(_put(text, row.cells)), row.cells)
                        == _put(meant, row.cells))
            except ValueError:
                return False
        if _WORD.search(plain):
            self._leave_out(lambda row: "" if as_meant(plain, row) or (
                several and _is_list(_put(plain, row.cells))
                and not _is_list(plain)) else (
                f"[{node.label}] would not take this cell for one name in "
                f"{where}. " + (
                    f"Write {better} there."
                    if as_meant(self._plain(better), row) else
                    "Use Column, Match and Value of a Filter Rows for it, "
                    "with Match set to equals.") + several))
        return meant

    def _typed_into(self, node, setting: str) -> str:
        """What stands in this setting. With a wire in its place, what stands
        at the other end of that: `${customer}` for the control of this
        variable, also over steps that only hand its value on. "" if nobody can
        tell."""
        graph = self.graph
        wire = graph.input_connection(node.id, setting)
        if wire is None:
            return str(node.params.get(setting) or "").strip()
        while wire is not None:
            by = graph.nodes[wire.src_node]
            if by.bypassed or by.type_id in _HAND_ON or hands_on(by):
                port = passthrough(by.spec).get(wire.src_port)
                wire = graph.input_connection(by.id, port) if port else None
                continue
            for name in self.cells:
                if self.there[name].node_id == by.id and not is_vars(by):
                    return f"${{{name}}}"
            return (str(by.params.get("value") or "").strip()
                    if by.type_id in _SAYS else "")
        return ""

    def _plain(self, text: str) -> str:
        """This text with its variables filled in, and a word for each cell of
        a row in it. `_put` puts the cell there."""
        def value(found: re.Match) -> str:
            env, name = found.groups()
            if env:
                return (self.graph.env or {}).get(name, found[0])
            if name in self.used:
                return "".join(
                    f"\ue000{self.job['headings'].index(part)}\ue001"
                    if at % 2 else part
                    for at, part in enumerate(self.job["lines"][name]))
            return self.there[name].value if name in self.there else found[0]
        return PATTERN.sub(value, text)

    def reached_by(self, names: Iterable[str]) -> set[str]:
        """The steps that another value of these variables may make a
        difference to. Not one that only goes by a variable beside them in the
        same Variables step, such as the folder that all rows are read from."""
        graph, moved, found = self.graph, set(names), set()
        for n in graph.topo_order():
            node = graph.nodes[n]
            if (any(name in moved and not env
                    for _setting, text in _param_texts(node)
                    for env, name in PATTERN.findall(text))
                    or any(edge.src_node in found and (
                        edge.id not in graph.var_links
                        or sources.own_code(node))      # it has them all
                        for edge in graph.in_connections(n))):
                found.add(n)
                moved |= {name for name, by in self.providers.items()
                          if n in by}
            elif any(self.there[name].node_id == n
                     for name in moved.intersection(self.there)):
                found.add(n)
        return found

    def _why_not(self, node_id: str) -> str:
        return (f"[{self.graph.nodes[node_id].label}] " + headless.why_not_run(
            self.graph, self.holds, self.flags, self.causes, node_id))

    def _targets(self) -> set[str]:
        """The steps that a row is run for. Not one that was frozen, or is only
        to run when asked, to keep it out of the way."""
        makers = outline.products(self.graph) | set(self.outputs)
        kept = headless._kept_back(self.graph, self.flags).intersection(
            self.stored).difference(self.outputs)
        output = self.job["output"]
        if len(self.outputs) > 1:
            raise _Refused(f"{self.flow} has {len(self.outputs)} Flow Outputs "
                           f"named {output!r}. Give each a name of its own.")
        if not makers:
            named = f" named {output!r}" if output else ""
            raise _Refused(f"{self.flow} makes nothing that a row could have: "
                           f"it has no Save Report, no other step that writes "
                           f"or sends something, and no Flow Output{named}.")
        gone = {n for n in makers
                if n in self.out | kept or self.graph.nodes[n].bypassed}
        if makers == gone:
            raise _Refused("Nothing would be made: " + ", ".join(
                self._why_not(n) for n in self.graph.topo_order()
                if n in gone) + ".")
        return makers - gone

    def _what_goes_by(self) -> dict[str, set[str]]:
        """`{a step: the variables of a row that make a difference to what it
        gives}`. Apart from that, in `named` those that only say where it puts
        it, and in `idle` those in a step that is bypassed."""
        graph, found = self.graph, {}
        handed: dict[str, set[str]] = {}    # without what a step sets itself
        self.named: dict[str, set[str]] = {}
        self.idle: dict[str, set[str]] = {}

        def hands_on(edge, node) -> bool:
            if edge.src_node in self.out:
                return False
            if edge.id in graph.report_links:
                return node.type_id != outline._MARKDOWN
            if node.bypassed:
                return edge.dst_port in passthrough(node.spec).values()
            if edge.id in graph.var_links:      # code has them in ctx.vars
                return sources.own_code(node)
            return (not is_flow(edge.dst_port)
                    or acts(graph.nodes[edge.src_node]))

        for n in graph.topo_order():
            node = graph.nodes[n]
            place = _place(node, node.params)
            named, inside, handed[n] = set(), set(), set()
            for setting, text in _param_texts(node):
                into = named if setting in place else inside
                for env, name in PATTERN.findall(text):
                    if name in self.used and not env:
                        into.add(name)
                    for source in () if env else self.providers.get(name, ()):
                        into |= handed.get(source, set())
            for edge in graph.in_connections(n):
                if hands_on(edge, node):
                    into = (named if edge.dst_port in place and
                            _wired(graph, node, edge.dst_port) else handed[n])
                    into |= found[edge.src_node]
            self.named[n] = named
            self.idle[n] = inside if node.bypassed else set()
            handed[n] |= inside - self.idle[n]
            found[n] = handed[n] | {
                name for name in self.used if self.there[name].node_id == n}
        return found

    def _each_is_its_own(self) -> None:
        """Refuse what would give every row the same, or leave one file for
        all of them."""
        graph, cells = self.graph, set(self.cells)
        kept = headless._kept_back(graph, self.flags) & self.below
        for n in graph.topo_order():
            node = graph.nodes[n]
            if self.targets.isdisjoint({n, *graph.downstream(n)}):
                continue
            if n in kept:
                raise _Refused(f"{self._why_not(n)}, so what comes after it "
                               f"would be the same for every row.")
            for name in sorted(self.idle[n] & cells):
                raise _Refused(
                    f"[{node.label}] is bypassed, so ${{{name}}} in it makes "
                    f"no difference between the rows. Take the bypass off, or "
                    f"delete the step if it isn't needed.")
        name, targets = self.cells[0], [
            graph.nodes[n] for n in graph.topo_order() if n in self.targets]
        several = len(self.rows) > 1
        if several and not any(
                cells & (self.goes_by[node.id] | self.named[node.id])
                for node in targets):
            raise _Refused(f"Nothing that {self.flow} makes goes by {name}, so "
                           f"every row would give the same. {_write(name)}")
        for node in targets:
            self._more_than_a_name(node)
            setting = (self._same_place(node)
                       if several and node.id in self.varies else None)
            if setting is not None:
                raise _Refused(
                    f"[{node.label}] would write the same "
                    f"{_kind(setting.name)} for every row: {setting.label} is "
                    f"{node.params.get(setting.name)}. Put ${{{name}}} in it.")

    def _more_than_a_name(self, node) -> None:
        """Refuse what has the name of one customer and the figures of all of
        them, as without a filter, or of another one."""
        goes_by = self.goes_by[node.id].intersection(self.cells)
        named = [name for name in self.cells
                 if name in self.named[node.id] - goes_by]
        if node.type_id == _NOTIFY and not any(
                self.graph.input_connection(node.id, port.name)
                for port in node.spec.inputs):
            return      # the same few words to everybody
        which = "every row"
        if goes_by:
            first: dict[tuple, _Row] = {}
            for row in self.rows:
                other = first.setdefault(
                    tuple(row.values[name] for name in goes_by), row)
                apart = [name for name in named
                         if row.values[name] != other.values[name]]
                if apart:
                    named, which = apart, f"{other} and {row}"
                    break
            else:
                return
        if not named:
            return
        if node.type_id == outline._MARKDOWN:
            raise _Refused(f"[{node.label}] saves the text of its page as it "
                           f"is written, so {which} would give the same. Save "
                           f"Report saves what the page shows.")
        what = "address" if node.type_id == _NOTIFY else "name"
        raise _Refused(f"Only the {what} of what [{node.label}] makes goes by "
                       f"{named[0]}, so {which} would give the same. "
                       f"{_write(named[0])}")

    def _same_place(self, node):
        """The setting that names the file or the table a step writes, if no
        variable in it makes a difference between rows. None for all other
        steps."""
        place = _place(node, node.params)
        if (not place or _own_each_time(node, node.params)
                or _wired(self.graph, node, place[0])):
            return None
        if any(len({row.values[name] for row in self.rows}) > 1
               for name in self.named[node.id]):
            return None
        return node.spec.param(place[0])

    def who(self) -> list[tuple[int, str]]:
        """What tells a row from the others, also in the run of tomorrow, where
        it may be another line of the table. For the rows that get a report, or
        would if they were run."""
        if not any(is_reader(self.graph.nodes[n]) for n in self.targets):
            return []
        # without its first cell nobody can tell whose it would be
        first = self.job["cells"][self.cells[0]]
        rows = [*self.rows, *(row for row, _why, blank in self.not_run
                              if set(blank).isdisjoint(first))]
        names = Counter(row.name for row in rows)
        return [(number, row.name if row.name and names[row.name] == 1 else
                 ", ".join(_texts(row.values, self.of, row.keys))
                 or f"row {number}")
                for row in rows for number in (row.number, *row.also)]

    # .......................................................... for the Log

    def about(self) -> dict:
        """What Run Flow says once, before the first row."""
        known = secrets.spelt(secrets.of_a_run(self.graph))
        notes = [f"{self._why_not(n)}." for n in
                 (*headless.switched_off(self.graph, self.flags), *self.causes)]
        # "result" is what the setting says until somebody changes it
        if self.job["output"] not in ("", "result") and not self.outputs:
            notes.append(f"It has no Flow Output named {self.job['output']!r}, "
                         f"so there is no column value.")
        made = outline.products(self.graph) & self.targets
        if made and not self.single and not made & self.below:
            notes.append(
                f"What {some([self.graph.nodes[n].label for n in made], 5)} "
                f"saves is the same for every row, so it is not in the column "
                f"report.")
        return {
            "used": self.used,
            "kept": {name: "(hidden)" if secrets.is_secret_value(
                name, var.value) else secrets.hide(var.value, known)
                for name, var in self.there.items() if name not in self.used},
            "carried": [*(name for name in self.job["columns"]
                          if name not in self.used), *self.job["others"]],
            "output": self.output is not None,
            "notes": [*notes, *self.unseen, *self._on_every_report()]}

    def _on_every_report(self) -> list[str]:
        """What of a report is not of the row. It may well be meant to be."""
        graph, same = self.graph, {}
        for n in filter(self.targets.__contains__, graph.topo_order()):
            for edge in graph.in_connections(n):
                shown = graph.nodes[edge.src_node]
                if (edge.id in graph.report_links and card_text(shown) is None
                        and self.goes_by[shown.id].isdisjoint(self.cells)):
                    same[shown.label] = None
        return [f"The same on every report: {', '.join(same)}."] if same else []


_FILTER = "flograph.transform.filter_rows"
_SLICER = "flograph.viz.slicer"
#: Where conditions are typed, as `core.conditions` reads them
_CONDITIONS = {_FILTER: ("conditions",),
               "flograph.transform.conditional_column": ("rules",)}
#: These give what they get
_HAND_ON = {f"flograph.util.{name}" for name in ("reroute", "goto",
                                                 "goto_from")}
#: and these what is typed into them
_SAYS = {"flograph.util.constant", "flograph.input.text"}

#: Of the ways below, the one that takes a pattern, and not a name
_PATTERN = "matches pattern (regex)"

#: The ways of Filter Rows to look for a name, and how each finds others than
#: the one it is given
_LOOSELY: dict[str, Optional[Callable[[str, str], bool]]] = {
    "contains": str.__contains__, "starts with": str.startswith,
    "ends with": str.endswith, "is one of": None, "equals": None,
    _PATTERN: str.__contains__}

#: What stands for a cell: a word that nobody can type
_WORD = re.compile("\ue000(\\d+)\ue001")
#: In a setting, from its first variable to its last
_VARIABLES = re.compile(r"\$\{\w+\}(?:.*\$\{\w+\})?")
#: What stands between two of them, if it is a pattern itself
_BETWEEN = re.compile(r"(?<=\})[^$]*[][\\(){}?*+|.^][^$]*(?=\$\{)")
#: Where a step has the pattern of its files, if not in include_pattern
_FILES_BY = {"flograph.io.list_files": "pattern",
             "flograph.io.watch_folder": "pattern"}
#: A variable that is not in quotes yet
_BARE = re.compile(r"(?<![\"'`])\$\{(\w+)\}(?![\"'`])")


def _put(plain: Any, cells: list[str]) -> Any:
    """A text, or what was read of one, with the cells of a row in it."""
    if isinstance(plain, str):
        return _WORD.sub(lambda found: cells[int(found[1])], plain)
    if isinstance(plain, (list, tuple)):
        return [_put(each, cells) for each in plain]
    return plain


def _names(text: str) -> list[str]:
    return [name.strip() for name in text.split(",")]


def _count_ticks(text: str) -> list:
    """How a Slicer with more than one column reads its Selected values. There
    North > Shop A is one tick, and nobody can tell whether it is meant."""
    return [None] * len(selected_paths(text))


def _is_list(text: str) -> bool:
    """Whether a Slicer finds a list here as its card writes it."""
    try:
        return isinstance(json.loads(text), list)
    except ValueError:
        return False


def _parsed(line: str) -> list:
    """A condition, as it is read where the headings are known. Here they are
    not, so `Sales and Marketing = Ann` is tried with the "and" as part of the
    heading if it makes no sense without."""
    try:
        return conditions.parse_condition("", line)
    except ValueError:
        first = conditions.find_operator(line)
        if not first or not first[0]:
            raise
        return conditions.parse_condition("", line, [first[0]])


def _conditions(node) -> Callable[[str], list]:
    """How a step reads a line of its conditions, as (column, how, value). In
    a Conditional Column what comes after the => is no part of it."""
    def read(text: str) -> list:
        found = []
        for _number, line in conditions.rule_lines(text):
            if node.type_id != _FILTER:
                end = find_outside_quotes(line, "=>")
                if end < 0:
                    raise ValueError("no rule")     # the step says so itself
                line = line[:end]
            found += [clause[:3] for group in _parsed(line)
                      for clause in [*group, ("or", "", "")]]
        return found
    return read


def _write(name: str) -> str:
    return (f"Write ${{{name}}} where a row is to make the difference, such as "
            f"in a Filter Rows.")


def _letters(name: str) -> str:
    return "".join(filter(str.isalnum, name.casefold()))


def _called(values: Mapping[str, str], of: Mapping[str, list[str]],
            keys: Mapping[str, str]) -> str:
    """What to call a row: the first cell that says something, and is no
    password."""
    text = next(_texts(values, of, keys), "")
    return text if len(text) <= 40 else text[:39] + "…"


def _texts(values: Mapping[str, str], of: Mapping[str, list[str]],
           keys: Mapping[str, str]) -> Iterator[str]:
    """The values without a password. `of`: {variable: the columns it is
    from}, and one of those can have it, as in login = {User}:{Password}."""
    for name, headings in of.items():
        text = " ".join(values[name].split())
        if (text and keys.keys().isdisjoint(headings)
                and not secrets.is_secret_value(name, text)
                and secrets.hide(text) == text):    # an address with a login
            yield text


def _in_a_name(between: re.Match) -> str:
    """What stands between two cells of a name that this pattern is for: ", "
    for ", *", and a space for "\\s+"."""
    text = re.sub(r"\\(\W)|\\.|\[[^]]*\]|[][\\().|^]",
                  lambda found: found[1] or " ",
                  re.sub(r"\{[^}]*\}|(?<!\\)[*+?]", "", between[0]))
    return re.sub(" +", " ", text)


def _finds_itself(name: str) -> bool:
    """Not so if some of it means something else in a pattern: Acme (UK)."""
    name = name.removeprefix("^").removesuffix("$")
    try:
        return re.fullmatch(name, name) is not None
    except re.error:
        return False


# ------------------------------------------------------------ files of rows

_SQL = "flograph.connect.sql_write"
_NOTIFY = "flograph.automation.notify"
_FILES = "flograph.automation.file_operations"
_UPLOAD = "flograph.connect.dataiku_upload"


def _place(node, params: Mapping[str, Any]) -> list[str]:
    """The settings that say where a step puts what it makes: its file and,
    where it leaves the rest of that file as it was, which part of it; a table
    in a database; an address."""
    if node.type_id == _SQL:
        return ["table", "url"]
    if node.type_id == _NOTIFY:
        return ["email_to", "endpoint"]
    if node.type_id == _UPLOAD:
        if params.get("target") == "uploaded dataset":
            return ["dataset_name", "project_key"]
        file = [] if params.get("replace") == "clear first" else ["path"]
        return [*file, "folder_id", "project_key"]
    if node.type_id == _FILES:
        return ["destination"] if params.get("operation") == "zip" else []
    name = outline._file_param(node, params)
    part = (["table_name"] if "table_name" in params else
            ["sheet_name"] if params.get("mode") == "add sheet" else [])
    return [name, *part] if name else []


def _wired(graph, node, setting: str) -> bool:
    """Whether a wire says this in the place of the setting. What goes into
    the port `table` of SQL Write is not the name of one."""
    return (node.type_id != _SQL
            and graph.input_connection(node.id, setting) is not None)


def _kind(setting: str) -> str:
    return {"table": "table", "dataset_name": "dataset",
            "folder_id": "folder"}.get(setting, "file")


def _own_each_time(node, params: Mapping[str, Any]) -> bool:
    """Whether a step that writes is set to leave alone what is there."""
    return (adds(node, params) or node.type_id == _NOTIFY
            or str(params.get("if_exists") or "").lower() in (
                "add a number", "upsert")
            or (node.type_id == _UPLOAD and params.get("replace") !=
                "clear first" and params.get("target") == "uploaded dataset"))


def _leaves_it_twice(node, params: Mapping[str, Any]) -> bool:
    """Whether something is there twice if this step does the same once more:
    it adds to a file or a table, or sends something. Of somebody's own code
    that is a guess, by how it looks."""
    if is_own_code(node, params):
        return may_write(node, params) or may_send(node)
    return adds(node, params) or (
        str(params.get("if_exists") or "").lower() == "add a number"
        or node.type_id not in (_SQL, _UPLOAD, RUN_FLOW)
        and bool(outline._sends(node, params)))


# ------------------------------------------------------------- the rows, run

class _Work:
    """Runs the flow of a plan, row by row."""

    def __init__(self, plan: _Plan, folder: str, borrowed: bool, write,
                 tell) -> None:
        self.plan, self.graph = plan, plan.graph
        self.folder, self.borrowed = folder, borrowed
        self.write, self.tell = write, tell
        #: {a file: (the row that wrote it, the values its step went by)}.
        #: Later ones leave it alone, unless they want the same in it
        self.written: dict[str, list] = dict(plan.job["wrote"])
        self.made: dict[str, list[str]] = {}    # {step: the files it wrote}
        #: {a step that began: whether it adds or sends something}
        self.leaves: dict[str, bool] = {}
        self.told: Optional[dict] = None    # what was read, as last written
        self.ran = False
        #: how the row before went, while the flow is still as it left it
        self.last: Optional[dict] = None
        self.values: dict[str, str] = {}
        self.known = secrets.spelt(secrets.of_a_run(self.graph))
        makers = outline.products(self.graph) & plan.targets
        # one for everybody is no row's own, unless there is only one
        makers = makers & plan.below or (makers if plan.single else set())
        #: the steps whose files a row is given: its reports if it has any
        self.shown = {n for n in makers if is_reader(self.graph.nodes[n])
                      } or makers
        self._forget()

    def _forget(self) -> None:
        self.ok: Optional[bool] = None
        self.failed: dict[str, str] = {}    # {step: why}
        self.odd: dict[str, str] = {}   # {step: why it gives another value}
        self.wrote: dict[str, list[str]] = {}
        self.mine: dict[str, str] = {}      # {step: the file it is to write}

    def do_all(self) -> None:
        plan, graph = self.plan, self.graph
        project, stored, flags = plan.project, plan.stored, plan.flags
        # Rows that come later read these again. Let go of, they would run
        # again, and the rows would be from more than one reading.
        for n in graph.topo_order():
            if n in plan.outputs or plan.varies & graph.successors(n):
                graph.set_drop_output(n, False)
        graph.row_variables = frozenset(plan.cells)
        draws = headless._draws(graph, project, stored, flags)
        self.app = headless._application(draws)
        engine = self.engine = ExecutionEngine(graph)
        engine.read_before = last_reads(graph, project)
        engine.frame_membership = lambda: plan.holds
        headless.serve_saved(graph, engine.cache, project, stored, flags,
                             wanted=plan.outputs)
        planned = set(build_plan(graph, list(graph.nodes), engine.cache, (),
                                 flags))
        #: the steps whose saved result is used
        self.served = set(graph.nodes) - planned - plan.out
        said: list[str] = []
        headless._say_served(
            graph, SimpleNamespace(say=said.append, record=self.tell.record),
            engine.cache, project, stored, plan.holds, self.served, planned)
        self.write(saved=[*map(self._in_a_line, said)])
        headless._tell_as_it_goes(engine, self.tell)
        self.loop = QEventLoop()
        engine.objection = self._may_not_start
        engine.more_to_come = True      # what is used up is used by all rows
        engine.node_succeeded.connect(self._as_asked)
        engine.node_failed.connect(self._on_failed)
        engine.node_closed.connect(self._on_closed)
        engine.run_finished.connect(self._on_finished)

        good = not plan.job["failed"]
        with headless._saving_reports(engine, project,
                                      draws and self.app.inherits(
                                          "QApplication")):
            for row in plan.rows:
                self.write(begins=row.number, also=row.also, name=row.name)
                began = time.monotonic()
                came = self._do(row)
                every = came.pop("every", False)
                self.write(row=row.number, also=row.also, name=row.name,
                           seconds=round(time.monotonic() - began, 2), **came)
                good = good and came["status"] == OK
                if every:
                    self.write(every=came["message"])
                    break
        engine.no_more_to_come(good)
        sources.settle()
        QCoreApplication.processEvents()

    # .............................................................. one row

    def _do(self, row: _Row) -> dict:
        """How this row went, for its line."""
        self._forget()
        before, self.last = self.last, None
        dirty = self._dirty()
        try:
            changed = self._set(row.values)
        except ValueError as exc:
            self.known = self.tell.hide_keys_of(self.graph, row.values,
                                                row.keys.values())
            if self._dirty() == dirty:
                self.last = before      # not one of its values was taken
            return {"status": FAILED, "message": self._in_a_line(str(exc))}
        if before is not None and not changed:
            self.last = before
            return dict(before)         # 5 and 5.0 are one value of a slider
        self.values = row.values
        self.known = self.tell.hide_keys_of(self.graph, row.values,
                                            row.keys.values())
        self._run_it()
        message, every = self._what_went_wrong()
        came = {"files": self._files(), "lost": self._lost(),
                "wrote": self._now_written(row)}
        if not message and self.plan.output:
            try:
                came["value"] = self._value(row)
            except Exception as exc:
                message = f"Its value could not be handed over: {exc}"
        came = {"status": FAILED if message else OK,
                "message": self._in_a_line(message), **came}
        self.last = dict(came)
        record = self._record()
        if record != self.told:
            came["reads"] = self.told = record
        return {**came, "every": every}

    def _dirty(self) -> set[str]:
        return {n for n, node in self.graph.nodes.items() if node.dirty}

    def _set(self, values: dict[str, str]) -> set[str]:
        """Give the flow the values of a row: the steps this changed. What
        doesn't go by one that is another than before keeps its result, and
        doesn't read its file again."""
        graph, engine = self.graph, self.engine
        reached = self.plan.reached_by(
            name for name in values if self.values.get(name) != values[name])
        keep = {n: graph.nodes[n].released
                for n in graph.nodes.keys() - reached - self._dirty()}
        try:
            with engine._refreshing():
                return headless.apply_overrides(graph, values)[1]
        finally:
            for n, released in keep.items():
                graph.mark_clean(n)
                graph.set_released(n, released)
            for n in self._dirty():
                if not graph.nodes[n].frozen:
                    engine.cache.evict(n)
                    graph.set_lost(n, ())

    def _run_it(self) -> None:
        engine = self.engine
        if self.ran:
            engine.run_targets(list(self.graph.nodes), asked=(), reactive=True)
        else:
            self.ran = True
            engine.run_all()
        if self.ok is None and engine.active:
            self.loop.exec()
        if self.odd:
            see_steps_out()         # those that ran beside it are not wanted
            QCoreApplication.processEvents()

    def _on_finished(self, ok: bool) -> None:
        self.ok = ok
        self.loop.quit()

    def _on_failed(self, node_id: str, error) -> None:
        self.failed[node_id] = error.by_hand or error.message

    def _on_closed(self, run) -> None:
        if run.outcome == "ok":
            self.wrote[run.node_id] = run.wrote
            if self.leaves.get(run.node_id):    # said now: the row may die
                node = self.graph.nodes[run.node_id]
                self.write(did=[node.label, node.id, self._goes_by(node.id)],
                           own_code=is_own_code(node, node.params))

    def _as_asked(self, node_id: str) -> None:
        """Stop before anything goes by a value that isn't the row's."""
        there = self.plan.there
        asked = {name: value for name, value in self.values.items()
                 if there[name].node_id == node_id}
        cache = self.engine.cache
        lines = headless._not_as_asked(self.graph, cache, node_id, asked,
                                       cache.outputs_for(node_id))
        if lines:
            self.odd[node_id] = " ".join(lines)
            self.engine.cancel()

    def _goes_by(self, node_id: str) -> dict[str, str]:
        """The values of this row that make a difference to a step."""
        plan = self.plan
        return {name: self.values[name] for name in
                sorted(plan.goes_by[node_id] | plan.named[node_id])}

    def _may_not_start(self, node, params: dict) -> str:
        why = self._saves_over(node, params)
        self.leaves[node.id] = _leaves_it_twice(node, params)
        return why

    def _saves_over(self, node, params: dict) -> str:
        """Why this step must not start: it would write the file of an earlier
        row. "" if it may."""
        place = _place(node, params)
        if (not place or _own_each_time(node, params)
                or _wired(self.graph, node, place[0])):
            return ""
        where = [str(params.get(name) or "") for name in place]
        called = where[0]
        if place[0] == outline._file_param(node, params):
            path = outline._path(self.graph, node, params, place[0],
                                 clock.run_began())
            if not path:
                return ""
            where[0], called = file_names.key(path), os.path.basename(path)
        key = " ".join(where)
        if place[0] != outline._file_param(node, params):
            # an address can have a password in it, and this is written down
            key = hashlib.sha256(key.encode("utf-8", "surrogatepass")
                                 ).hexdigest()
        row, values = self.written.get(key, ("", None))
        if row and values != self._goes_by(node.id):
            return (f"it would save over {called}, the {_kind(place[0])} of "
                    f"{row}. Put something in the name that tells the two "
                    f"apart.")
        self.mine[node.id] = key
        return ""

    # ...................................................... what came of it

    def _what_went_wrong(self) -> tuple[str, bool]:
        """`(why the row failed, or "", whether every row would)`. It is of all
        rows if the step that failed hangs on no variable, such as one whose
        file is missing."""
        plan, graph = self.plan, self.graph
        for node_id, words in self.odd.items():
            return words, is_vars(graph.nodes[node_id])

        def of_all(node_id: str) -> bool:
            return node_id not in plan.below or (
                node_id in plan.steps and is_vars(graph.nodes[node_id]))

        failed = [n for n in graph.topo_order() if n in self.failed]
        for n in sorted(failed, key=of_all, reverse=True):
            more = (f" {len(failed) - 1} more failed as well."
                    if len(failed) > 1 else "")
            return (f"[{graph.nodes[n].label}] {self.failed[n]}{more}",
                    of_all(n))
        left = [n for n in graph.topo_order() if n in plan.targets
                and n not in self.served and graph.nodes[n].dirty]
        for n in left:
            return f"[{graph.nodes[n].label}] did not run.", False
        return ("" if self.ok else "It was not finished."), False

    def _now_written(self, row: _Row) -> dict[str, dict[str, str]]:
        """The files that are this row's from now on, whether or not it all
        went well: they are there. With the values their steps went by."""
        found = {self.mine[n]: self._goes_by(n)
                 for n in self.wrote if n in self.mine}
        for n, paths in self.wrote.items():
            if is_reader(self.graph.nodes[n]):  # only it knows the {time}
                found.update(dict.fromkeys(map(file_names.key, paths),
                                           self._goes_by(n)))
        self.written.update({key: [str(row), values]
                             for key, values in found.items()})
        return found

    def _files(self) -> list[str]:
        """The files of this row. A step it makes no difference to wrote its
        own for an earlier one."""
        found = []
        for n in filter(self.shown.__contains__, self.graph.topo_order()):
            if n in self.wrote:
                self.made[n] = self.wrote[n]
            if n not in self.failed and not self.graph.nodes[n].dirty:
                found += self.made.get(n, ())
        return found

    def _value(self, row: _Row) -> str:
        path = os.path.join(self.folder, f"value-{row.number}.bin")
        with open(path, "wb") as stream:
            _dump(self.engine.cache.outputs_for(self.plan.output)["value"],
                  stream)
        return path

    def _lost(self) -> list[list[str]]:
        """What the steps left out, as it may stand in another flow's file."""
        keep_out = KeepOut.of(self.graph)
        return [[self.graph.nodes[n].label, self._in_a_line(line)]
                for n in self.graph.topo_order()
                for line in lost_for_a_file(self.graph, n, keep_out)]

    def _record(self) -> dict:
        """What the results of this row were read from: for Run Flow, to see
        when to ask for them again."""
        cache, targets = self.engine.cache, sorted(self.plan.targets)
        reads = headless._without(cache.reads, self.served)
        merged: list[dict] = []
        for n in targets:
            record, _complete = reads_behind(self.graph, reads, n,
                                             self.borrowed)
            merged += [read for read in record["reads"] if read not in merged]
        return headless._read_at(self.graph, {"reads": merged}, data_read.behind(
            self.graph, cache, targets))

    def _in_a_line(self, text: str) -> str:
        return secrets.hide_cut(" ".join(text.split()), self.known)
