"""Every built-in step that takes a table, on tables that catch steps out.

None of these need an answer worked out by hand, and each is asked of every
step with its sensible settings, the first with every choice it has:

1. the same data gives the same answer however it is held. Or the step stops
   and says why in its own words, and what it offers to put in front of it
   gives that answer. Where it offers two, for 19,910 that may be 19.91, they
   give two answers, and one of them is that one
2. a table with no rows gives no rows, headings and all
3. it leaves its input alone, and goes by the rows and not by their numbers
4. nothing is said to be lost where nothing is
5. a step that takes each row by itself gives the same for a table in halves

What the answer *is* on the plain table is in `step_answers.py`, worked out by
hand. With 1 it then holds for every way of writing the table down.

`data/known_faults.json` lists what is still wrong: "wrong" for another
answer, "error" for a stop in Python's words, "stops" for one where there is
an answer, "goes on" for one that should have stopped. A test fails when a
fault is not on the list, when a step that did stop now gives a wrong answer,
and when a fault is gone: take it off. The list is only meant to get shorter.

    python -m tests.test_every_step             what is wrong now, and how
    python -m tests.test_every_step --renew     writes the list again

It is four files, test_every_step_2.py to _4.py beside this one, so that they
can run side by side: tests/test_every_step*.py -k transform.sort
"""
import json
import re
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tests import every_step as e
from tests.step_answers import ANSWERS, Stops, wanted

KNOWN = Path(__file__).parent / "data" / "known_faults.json"
#: tried with every single choice; the rest only with the sensible settings
EVERY_CHOICE = ("repeated row numbers", "text as category", "numbers that can be blank",
                "numbers as Decimal", "numbers as text", "dates as 25/04/2026")
STEPS: dict = {}
for _step in e.STEPS:
    STEPS.setdefault(_step.type_id.removeprefix("flograph."), []).append(_step)
CASES: dict = {}
for _case in ANSWERS:
    CASES.setdefault(_case.step, []).append(_case)
NAMES = sorted(STEPS.keys() | CASES.keys())
#: nobody would notice these
SILENT = ("wrong", "goes on")


# ------------------------------------------------------------ one comparison

def difference(base, got, way="", log=(), any_order=False) -> str:
    """The first thing that reads differently, or nothing."""
    for port, want in base.items():
        only, now = None, got.get(port)
        if isinstance(want, pd.DataFrame) and isinstance(now, pd.DataFrame):
            names, there = ([e.heading(label, way) for label in table.columns] for table in (want, now))
            if "heading" in way:            # columns nobody asked about
                only = names
            else:                           # one left out and named as such is not at issue, nor amount_Tea
                said = set(re.findall(r"\w+", " ".join(log)))
                only = there + [name for name in names if name not in there
                                and not {name, name.split("_")[0]} & said]
        w, g = (e.read(value, way, only) for value in (want, now))
        if w == g or any_order and e.in_any_order(w) == e.in_any_order(g):
            continue
        if isinstance(want, pd.DataFrame) and isinstance(now, pd.DataFrame) and w[0] == g[0]:
            w, g = next(((a, b) for a, b in zip(w[1], g[1]) if a != b), (f"{len(w[1])} rows", f"{len(g[1])} rows"))
        if isinstance(w, str) and isinstance(g, str):       # a page: from where they part
            at = max(0, next((at for at, (a, b) in enumerate(zip(w, g)) if a != b), min(len(w), len(g))) - 40)
            w, g = w[at:at + 100], g[at:at + 100]
        return f"{port}: {w} is {g}"
    return ""


def outcome(step, inputs, settings, base=None, way="", order="day"):
    """(how it went, why, what it gave). It went the "same", "wrong", or to an
    "error"; it "stops"; it "offers" a step to put in front, with which the
    answer is right; or it "says" itself that something is not in the answer."""
    # groups come in a category's own order, and by the alphabet where they are text
    any_order = way == "text as category" or step.goes_by != "order" and way.startswith(("numbers as", "dates as"))
    offered = ""
    try:
        got, log = e.run(step.type_id, inputs, settings, order)
    except e.Stopped as stop:
        if str(getattr(stop.error, "column", "extra" if way == "a repeated heading" else "")) not in str(stop.error):
            return "wrong", f"the column is not named: {stop}", None
        if not (stop.own and stop.fix):
            return "stops" if stop.own else "error", str(stop), None
        offered = f" after the fix offered with {stop}"
        try:
            tried = [e.with_the_fix(step, inputs, settings, stop, order, which) for which in range(len(e.offers(stop)))]
        except e.Stopped as again:
            return "stops" if again.own else "error", f"{again}{offered}", None
        got, log = tried[0]
        if len(tried) > 1:                  # two ways to read it: two answers, and one of them is right
            if not difference(got, tried[1][0]):
                return "wrong", f"both ways give the same{offered}", got
            if base and difference(base, got, way, log, any_order):
                got, log = tried[1]
    if base and (why := difference(base, got, way, log, any_order)):
        return "says" if any(line.startswith("lost: ") for line in log) else "wrong", why + offered, got
    return "offers" if offered else "same", offered, got


# -------------------------------------------------------------- the questions

def faults_of(name: str) -> dict[str, tuple[str, str]]:
    """{what was tried: (what is wrong with it, more about that)}"""
    found: dict[str, tuple[str, str]] = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for step in STEPS.get(name, ()):
            here: dict[str, tuple[str, str]] = {}
            _by_the_rule(name, step, here)
            found |= {what: how for what, how in here.items()
                      if not (what in step.may_differ and how[0] in ("wrong", "stops"))}
        for case in CASES.get(name, ()):
            settings = {case.about: ""} if case.about and case.about != "blanks" else {case.about: ""} | case.settings
            what = "by hand: " + ", ".join(f"{key}={value}" if value != "" else key for key, value in settings.items()
                                           if key not in ("", "output_column")).replace("\n", "; ")
            if how := _answer(case):
                found[what] = how
    return found


def _by_the_rule(name, step, found) -> None:
    defaults = e.registry().get(step.type_id).default_params()

    def tried(what, table, settings, base=None, way="", order="day", fine=("same",)):
        inputs = table if isinstance(table, dict) else e.inputs_of(step, table)
        how, why, got = outcome(step, inputs, settings, base, way, order)
        if how not in fine:
            other = {key: value for key, value in settings.items() if step.settings.get(key) != value}
            fault({"offers": "stops", "same": "goes on", "says": "wrong"}.get(how, how), what, f"{other or ''} {why}")
        return got

    def fault(how, what, why=""):
        found.setdefault(what, (how, why.strip()))

    sensible = [step.settings | extra for extra in ({}, *step.more)]
    for settings in e.variations(step):
        table = e.plain()
        base = tried("plain", table, settings)
        if base is None:
            continue
        if not table.equals(e.plain()):
            fault("wrong", "its input is changed")
        for way, (_make, rule, order) in e.ANOTHER_WAY.items():
            if settings in sensible or way in EVERY_CHOICE:
                looks = (step.tells_kinds and not way.startswith(("row numbers", "repeated row numbers"))
                         or step.all_columns and "heading" in way)
                tried(way, e.held(way), settings, None if looks else base, way, order,
                      wanted(name, defaults | settings, way) if rule == "stops" else ("same",))
        if settings not in sensible:
            continue
        if lost := [line for line in e.run(step.type_id, e.inputs_of(step, e.plain()), settings)[1]
                    if line.startswith("lost: ")]:
            fault("wrong", "nothing is lost", lost[0])
        got = tried("no rows", e.plain().iloc[:0], settings)
        for port, value in base.items() if got and step.keeps_headings else ():
            if isinstance(value, pd.DataFrame) and list(value.columns) != list(got[port].columns):
                fault("wrong", "no rows", f"{port}: {list(value.columns)} are {list(got[port].columns)}")
        # as read from a file with only headings: nothing says what is a number
        tried("no rows", e.plain().iloc[:0].astype(object), settings)
        if step.goes_by != "order":
            got = tried("rows in another order", e.plain().iloc[[5, 2, 7, 0, 3, 6, 1, 4]], settings)
            for port, value in base.items() if got else ():
                if e.in_any_order(e.read(value)) != e.in_any_order(e.read(got[port])):
                    fault("wrong", "rows in another order", port)
        if step.goes_by == "rows":
            halves = [tried("in halves", half, settings) for half in (e.plain().iloc[:3], e.plain().iloc[3:])]
            for port, value in base.items() if all(halves) else ():
                if isinstance(value, pd.DataFrame):
                    (names, rows), (_same, more) = (e.read(half[port]) for half in halves)
                    if e.in_any_order(e.read(value)) != e.in_any_order((names, rows + more)):
                        fault("wrong", "in halves", port)
        blanks = tried("blanks", e.with_blanks(), settings, fine=("same", "stops", "offers"))
        for way, make in e.BLANK_AS.items() if blanks else ():
            tried(way, make(e.with_blanks()), settings, None if step.tells_kinds else blanks, "text as category")
        for column in ("region", "amount", "day"):
            held_as = [tried("a column with nothing in it", e.plain().assign(**{column: nothing}), settings,
                             fine=("same", "stops", "offers")) for nothing in (np.nan, None)]
            if all(held_as) and not step.tells_kinds and (why := difference(*held_as, log=[column])):
                fault("wrong", "a column with nothing in it", f"{column}: {why}")

        # a column is found by how its heading reads
        renamed = settings | {param.name: ", ".join("2025" if one == "amount" else one for one in str(
            settings[param.name]).split(", ")) for param in e.registry().get(step.type_id).params
            if param.type == "columns" and param.name in settings}
        if renamed != settings:
            def called(label):
                return {port: value.rename(columns={"amount": label}) if isinstance(value, pd.DataFrame) else value
                        for port, value in e.inputs_of(step, e.plain()).items()}

            how, _why, base = outcome(step, called("2025"), renamed)
            for what, label in (("a heading that is a number", 2025), ("a heading with a space round it", " 2025 ")):
                if how == "same":
                    tried(what, called(label), renamed, base, what)


# ------------------------------------------------------------ worked by hand

def close(a, b) -> bool:
    if isinstance(a, bool) or not all(isinstance(value, (int, float)) for value in (a, b)):
        return a == b
    return abs(a - b) <= 1e-9 * max(1, abs(a), abs(b)) and (abs(a) < 2 ** 53 or a == b)


def _answer(case) -> tuple[str, str]:
    """What is wrong with it, or nothing."""
    made, step = case.table() if callable(case.table) else case.table, STEPS[case.step][0]
    inputs = made if isinstance(made, dict) else e.inputs_of(step, made)
    stops = isinstance(case.want, Stops)
    try:
        got, log = e.run("flograph." + case.step, inputs, case.settings, case.order)
    except e.Stopped as stop:
        if not (stop.own and stops):
            return "stops" if stop.own else "error", str(stop)
        fixes = e.offers(stop)
        said = "\n".join([str(stop), *(fix["label"] for fix in fixes)])
        if len(fixes) != len(case.want.answers) or case.says not in said:
            return "wrong", f"it should offer {len(case.want.answers)} and say {case.says!r}: {said}"
        try:
            tried = [e.with_the_fix(step, inputs, case.settings, stop, case.order, at)[0] for at in range(len(fixes))]
        except e.Stopped as again:
            return "error", f"{again} after the fix offered with {stop}"
        return next(filter(None, map(_reads, tried, case.want.answers)), ())
    if stops:
        return "goes on", str({port: e.read(value) for port, value in got.items()})[:300]
    if how := _reads(got, case.want):
        return how
    if case.says and not any(case.says in line for line in log):
        return "wrong", f"the log should have {case.says!r}: {log}"
    return ()


def _reads(got, want) -> tuple[str, str]:
    """What is wrong with this result, or nothing."""
    want = want if isinstance(want, tuple) else (None, want)
    value = got[want[0] or next(iter(got))]
    if not {2: _same_value, 3: _same_column, 4: _same_rows}[len(want)](value, *want[1:]):
        return "wrong", f"{want[1:]} is {str(e.read(value))[:600]}"
    return ()


def _same_value(value, want) -> bool:
    if isinstance(value, str):
        return all(part in value for part in ([want] if isinstance(want, str) else want))
    return close(want, e.cell(value))


def _same_column(frame, column, want) -> bool:
    names, rows = e.read(frame)
    return names.count(column) == 1 and len(rows) == len(want) and all(
        close(e.cell(value), row[names.index(column)]) for value, row in zip(want, rows))


def _same_rows(frame, keys, column, want) -> bool:
    if frame.index.name in keys:                    # Crosstab keeps its labels there
        frame = frame.reset_index()
    names, rows = e.read(frame)
    if not {column, *keys} <= set(names):
        return False
    seen = {tuple(row[names.index(key)] for key in keys): row[names.index(column)] for row in rows}
    part = "..." in want                            # a few of its rows are enough
    want = {tuple(map(e.cell, key)): value for key, value in want.items() if key != "..."}
    return len(seen) == len(rows) and (part or len(want) == len(seen)) and all(
        key in seen and close(value, seen[key]) for key, value in want.items())


# ----------------------------------------------------------------- the tests

def test_every_step_that_takes_a_table_is_here():
    takes = {spec.type_id for spec in e.registry().all() if spec.category in ("Transform", "ML", "Viz")
             and any(getattr(port.type, "value", port.type) == "dataframe" for port in spec.inputs)}
    missing = sorted(takes - {step.type_id for step in e.STEPS} - e.NOT_YET)
    assert not missing, (f"{missing}: add it to STEPS in every_step.py, with settings that make sense "
                         f"for `plain()`, or to NOT_YET")


def part(number):
    """The test for every fourth step."""
    @pytest.mark.parametrize("name", NAMES[number - 1::4])
    def test(name):
        found = faults_of(name)
        known = json.loads(KNOWN.read_text("utf-8")).get(name, {})
        new = [f"{what}: {how}. {why}" for what, (how, why) in found.items()
               if what not in known or how in SILENT and known[what] not in SILENT]
        if new:
            pytest.fail("\n".join([name, *new]), pytrace=False)
        if gone := sorted(known.keys() - found.keys()):
            pytest.fail(f"{name} is right now for {gone}: take them out of {KNOWN.name}", pytrace=False)
    return test


test_the_same_data_gives_the_same_answer = part(1)


if __name__ == "__main__":
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(8) as pool:
        faults = {name: found for name, found in zip(NAMES, pool.map(faults_of, NAMES)) if found}
    if "--renew" in sys.argv:
        KNOWN.write_text(json.dumps({name: {what: found[what][0] for what in sorted(found)}
                                     for name, found in faults.items()}, indent=1, ensure_ascii=False) + "\n", "utf-8")
    for name, found in faults.items():
        print(f"\n{name}", *(f"  {what}: {how}. {why}" for what, (how, why) in found.items()), sep="\n")
    print(f"\n{sum(map(len, faults.values()))} faults in {len(faults)} of {len(NAMES)} steps, "
          f"{len(ANSWERS)} answers worked out by hand")
