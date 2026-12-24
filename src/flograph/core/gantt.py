"""Gantt scheduling: turn a table of tasks — durations, dependency ids and
the odd pinned date — into concrete start and finish dates, so a task that
slips pushes everything downstream of it.

Qt-free and plotly-free on purpose. The Gantt node draws what this works
out, and the arithmetic is worth testing without a figure in the way.

Two conventions run through the whole module. **Finishes are exclusive**: a
one-day task starting Monday finishes at Tuesday 00:00, so its bar covers
Monday and its successor starts where it ended. And **working days count
whole days** — under that calendar a date is a date, times of day are
dropped, because "three working days" has no meaning at 14:30.
"""
from __future__ import annotations

from collections import deque
from types import SimpleNamespace

from . import clock, dates
from .losses import mark, showing

UNITS = ("days", "hours", "weeks")
CALENDAR_DAYS = "calendar days"
WORKING_DAYS = "working days (Mon-Fri)"
CALENDARS = (CALENDAR_DAYS, WORKING_DAYS)

# Business days per unit, for the working-days calendar. Hours are absent
# deliberately — see _advance.
_BUSINESS_PER_UNIT = {"days": 1, "weeks": 5}

SCHEDULE_COLUMNS = ["id", "task", "group", "start", "finish", "duration",
                    "progress", "depends_on", "is_milestone"]


def schedule(table, *, task, id=None, start=None, finish=None, duration=None,
             depends_on=None, progress=None, group=None,
             baseline_start=None, baseline_finish=None,
             unit="days", calendar=CALENDAR_DAYS, project_start=None,
             ctx=None):
    """Resolve every task's start and finish, returning a new DataFrame with
    one row per input row, in input order.

    Every keyword bar `task` names a column that may be absent — pass "" or
    None and that feature is simply not in play. Text dates are read a
    column at a time in the flow's order (core/dates.py). A shift from 9:30
    to 17:00 is on 1 January 2000, which `ctx.log` says. `project_start`
    only decides where tasks with neither a pinned start nor a predecessor
    begin.
    """
    import pandas as pd

    if unit not in UNITS:
        raise ValueError(f"duration unit must be one of {', '.join(UNITS)}")
    if calendar not in CALENDARS:
        raise ValueError(f"calendar must be one of {', '.join(CALENDARS)}")
    working = calendar == WORKING_DAYS
    if working and unit not in _BUSINESS_PER_UNIT:
        raise ValueError(
            f"the {WORKING_DAYS} calendar counts whole days — set the "
            f"duration unit to days or weeks, or use {CALENDAR_DAYS!r}")

    tasks = _column(table, task, "Task")
    if tasks is None:
        raise ValueError("a Gantt chart needs a Task column — the name that "
                         "labels each bar")
    tasks = [_text(v) for v in tasks]
    rows = len(tasks)

    durations = _numbers(_column(table, duration, "Duration"), "Duration")
    timed, dated = [], []
    starts, finishes, base_start, base_finish = (
        _dates(table, name, label, timed, dated, ctx) for name, label in (
            (start, "Start"), (finish, "Finish"),
            (baseline_start, "Baseline start"),
            (baseline_finish, "Baseline finish")))
    if timed and dated:
        raise ValueError(f"{timed[0]!r} holds times without a date, and "
                         f"{dated[0]!r} holds dates. Write the date with the "
                         f"times, as in 2026-04-25 09:30")
    if timed and working:
        raise ValueError(
            f"the {WORKING_DAYS} calendar counts whole days, and "
            f"{timed[0]!r} holds times without a date — use "
            f"{CALENDAR_DAYS!r}")
    if working:         # whole days, by the clock of the dates' own zone
        starts, finishes = (
            days and [day and day.tz_localize(None) for day in days]
            for days in (starts, finishes))
    if durations is None and finishes is None:
        raise ValueError("a Gantt chart needs a Duration column or a Finish "
                         "column, so it can tell how long each task runs")

    ids = _ids(_column(table, id, "Task id"), tasks)
    preds = _dependencies(_column(table, depends_on, "Depends on"), ids, tasks)
    order = _topological(ids, preds, tasks)

    if timed and not _blank(project_start) and any(
            not preds[i] and (starts is None or starts[i] is None)
            for i in range(rows)):
        raise ValueError(f"{timed[0]!r} holds times without a date, and "
                         f"Project start is a date. Clear Project start, or "
                         f"write the date with the times")
    origin = _origin(project_start, starts, pd)
    if working:
        origin = _roll(origin, pd)

    resolved_start: dict[int, object] = {}
    resolved_finish: dict[int, object] = {}
    resolved_length: dict[int, float] = {}
    for i in order:
        pinned = starts[i] if starts else None
        if pinned is not None:
            begin = pinned
        elif preds[i]:
            begin = max(resolved_finish[j] for j in preds[i])
        else:
            begin = origin
        if working:
            begin = _roll(begin, pd)

        length = durations[i] if durations else None
        pinned_finish = finishes[i] if finishes else None
        if length is None and pinned_finish is not None:
            end = pinned_finish
            if end < begin:
                raise showing(
                    f"{mark(repr(tasks[i]))} finishes "
                    f"{mark(f'{end:%Y-%m-%d}')} but cannot start until "
                    f"{mark(f'{begin:%Y-%m-%d}')} — check its dependencies")
            length = _span(begin, end, unit, working, pd)
        else:
            length = 0.0 if length is None else float(length)
            if length < 0:
                raise showing(f"{mark(repr(tasks[i]))} has a negative "
                              f"duration ({mark(f'{length:g}')})")
            end = _advance(begin, length, unit, working, pd)
        resolved_start[i] = begin
        resolved_finish[i] = end
        resolved_length[i] = length

    groups = _column(table, group, "Group")
    out = {
        "id": ids,
        "task": tasks,
        "group": [_text(v) for v in groups] if groups else [""] * rows,
        "start": [resolved_start[i] for i in range(rows)],
        "finish": [resolved_finish[i] for i in range(rows)],
        "duration": [resolved_length[i] for i in range(rows)],
        "progress": _progress(_column(table, progress, "Progress"), rows),
        "depends_on": [", ".join(ids[j] for j in preds[i])
                       for i in range(rows)],
        "is_milestone": [resolved_length[i] == 0 for i in range(rows)],
    }
    if base_start is not None or base_finish is not None:
        out["baseline_start"] = base_start or [None] * rows
        out["baseline_finish"] = base_finish or [None] * rows
    frame = pd.DataFrame(out)
    for column in ("start", "finish", "baseline_start", "baseline_finish"):
        if column in frame:
            frame[column] = pd.to_datetime(frame[column])
    return frame


# ---- reading the input ---------------------------------------------------

def _column(table, name, label):
    """The named column as a plain list, or None when no name was given."""
    name = (name or "").strip()
    if not name:
        return None
    if name not in table.columns:
        raise ValueError(f"{label} column {name!r} is not in the table")
    return list(table[name])


def _text(value):
    return "" if _blank(value) else str(value).strip()


def _blank(value):
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    try:
        # NaN and NaT, without importing pandas for a scalar test
        return bool(value != value)
    except (TypeError, ValueError):
        # pandas' NA refuses to become a bool at all, which is itself the
        # answer — an empty cell of a typed column arrives as one.
        return True


def _key(value):
    """A task id as text, so an id column pandas made a float still matches
    the same id typed into a depends-on cell."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _dates(table, name, label, timed, dated, ctx=None):
    """The named column's dates, None for a blank cell — or None for the
    lot when no name was given. The name goes in `timed` where they are times
    without a date, in `dated` where they are dates."""
    cells = _column(table, name, label)
    if cells is None:
        return None
    name = name.strip()
    say = SimpleNamespace(log=ctx.log) if ctx else None
    kind, days = dates.without_year(table[name]) or ("", None)
    if kind != "time":
        days = dates.to_dates(table[name], name, say)
    out = []
    for value, day in zip(cells, days):
        if _blank(value):
            day = None
        elif _blank(day):
            value = mark(repr(value))
            raise showing(
                f"{label} is not a time: {value}" if kind == "time" else
                f"{label} is not a date: {value}"
                f"{kind and '. It needs its year, as in 3 April 2026'}")
        out.append(day)
    if any(day is not None for day in out):
        (timed if kind == "time" else dated).append(name)
    if say and kind == "time":
        say.log(f"{name!r} holds times without a date, so they go on 1 "
                f"January 2000")
    return out


def _numbers(values, label):
    if values is None:
        return None
    out = []
    for value in values:
        if _blank(value):
            out.append(None)
            continue
        try:
            out.append(float(value))
        except (ValueError, TypeError):
            raise showing(f"{label} is not a number: "
                          f"{mark(repr(value))}") from None
    return out


def _progress(values, rows):
    """0..1 per task. A column whose largest value is over 1 is read as a
    percentage — the whole column, not value by value, so a mixed column
    cannot mean two different things in two rows."""
    if values is None:
        return [None] * rows
    numbers = _numbers(values, "Progress")
    scale = 100.0 if any(v is not None and v > 1 for v in numbers) else 1.0
    return [None if v is None else min(max(v / scale, 0.0), 1.0)
            for v in numbers]


def _ids(values, tasks):
    ids = [_key(v) for v in values] if values else list(tasks)
    seen = {}
    for i, tid in enumerate(ids):
        if not tid:
            raise showing(f"{mark(repr(tasks[i]))} has no task id — a blank "
                          f"id cannot be depended on")
        if tid in seen:
            raise showing(
                f"two tasks share the id {mark(repr(tid))} "
                f"({mark(repr(tasks[seen[tid]]))} and {mark(repr(tasks[i]))}) "
                f"— dependencies could not tell them apart")
        seen[tid] = i
    return ids


def _dependencies(values, ids, tasks):
    """Per row, the row indices it waits for. Ids are resolved here so a
    typo is reported against the task that made it."""
    index = {tid: i for i, tid in enumerate(ids)}
    preds = []
    for i in range(len(ids)):
        # A one-dependency column can arrive numeric, in which case pandas
        # may have made it a float — _key puts it back the way an id reads.
        raw = None if values is None else values[i]
        cell = "" if _blank(raw) else (
            raw.strip() if isinstance(raw, str) else _key(raw))
        seen = []
        for key in (_key(part) for part in cell.split(",") if part.strip()):
            if key not in index:
                raise showing(
                    f"{mark(repr(tasks[i]))} depends on {mark(repr(key))}, "
                    f"which is not a task id in this table")
            if index[key] not in seen:
                seen.append(index[key])
        preds.append(seen)
    return preds


def _topological(ids, preds, tasks):
    """Row indices in an order where every task follows its predecessors."""
    successors: dict[int, list[int]] = {i: [] for i in range(len(ids))}
    indegree = [len(p) for p in preds]
    for i, parents in enumerate(preds):
        for j in parents:
            successors[j].append(i)
    queue = deque(i for i in range(len(ids)) if indegree[i] == 0)
    order = []
    while queue:
        i = queue.popleft()
        order.append(i)
        for j in successors[i]:
            indegree[j] -= 1
            if indegree[j] == 0:
                queue.append(j)
    if len(order) < len(ids):
        done = set(order)
        stuck = [tasks[i] for i in range(len(ids)) if i not in done]
        raise showing("these tasks depend on each other in a circle, so "
                      "none of them can start: " + mark(", ".join(stuck)))
    return order


# ---- date arithmetic -----------------------------------------------------

def _origin(project_start, starts, pd):
    """Where a task with no pinned start and no predecessor begins."""
    if not _blank(project_start):
        found = dates.span(project_start)
        if found is None:
            if dates.other_way(project_start):
                raise ValueError(
                    f"Project start is {project_start!r}, which can't be "
                    f"{dates.order()} first, the order this flow reads dates "
                    f"in. Write it with the year first, such as 2026-04-25, "
                    f"or change the flow's date order.")
            raise ValueError(f"Project start is not a date: {project_start!r}")
        zone = next((day.tz for day in starts or [] if day is not None), None)
        return found[0].tz_localize(None).tz_localize(zone)
    pinned = [s for s in (starts or []) if s is not None]
    if pinned:
        return min(pinned)
    clock.note_day()            # tomorrow it starts tomorrow
    return pd.Timestamp.now().normalize()


def _roll(when, pd):
    """The same day, or the next working day when it lands on a weekend."""
    import numpy as np

    day = np.busday_offset(when.to_numpy().astype("datetime64[D]"), 0,
                           roll="forward")
    return pd.Timestamp(day)


def _advance(begin, length, unit, working, pd):
    if working:
        import numpy as np

        days = int(round(length * _BUSINESS_PER_UNIT[unit]))
        day = np.busday_offset(begin.to_numpy().astype("datetime64[D]"),
                               days, roll="forward")
        return pd.Timestamp(day)
    return begin + pd.Timedelta(**{unit: length})


def _span(begin, end, unit, working, pd):
    """How long `begin`..`end` is, in `unit`."""
    if working:
        import numpy as np

        days = int(np.busday_count(begin.to_numpy().astype("datetime64[D]"),
                                   end.to_numpy().astype("datetime64[D]")))
        return days / _BUSINESS_PER_UNIT[unit]
    return (end - begin) / pd.Timedelta(**{unit: 1})
