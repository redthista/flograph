"""Pivoting a table (X1): the Pivot node's arithmetic, and Show Table's
**Matrix** mode, which pivots inside the card instead of needing a Pivot
node wired in front of it.

The matrix keeps every conditional-formatting rule, and a rule may read the
rows *before* the pivot as well as the cells after it. That is the reason
to have it: a table of values with a checker column beside each one, there
only to feed an icon, becomes one long table with a status column, one rule
on its rows, and a pivot of the result.

How a rule reaches across the pivot: nothing downstream learns anything
new. The card, the dashboard tile and the printed page draw the matrix
with the rule engine they already have. Instead, the column a rule reads is
pivoted *alongside* the values — into hidden helper columns, one per cell,
in the same pass so they cannot fall out of line — and the
rule is rewritten, one per cell, to read its own cell's helper. Where a
cell is built from several rows, the helper settles which verdict wins:

* a highlight flags the cell when **any** of its rows passes;
* a map (`iconmap`, `colormap`) takes the value **listed first in the
  map** among its rows — write the worst case first and it wins;
* a note joins every row's note, each once;
* a `by` column is aggregated the way the values are.

A rule that reads nothing but the value itself (`value > 90 => bg green`,
`value scale green`) is about the cell, so it simply moves onto the cells
built from that value; a colour scale, bar or icon set is then measured
across all of them at once (`Rule.pool`), the way a matrix heatmap is read,
rather than one column at a time.

Qt-free.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any

from .headings import find, heading_text, twins
from .table_format import (
    Rule, _column_list, _condition_mask, _is_glob, _is_missing,
    _label as _label_for, column_matches, hidden_columns, index_shown,
    missing_text, rule_summary, rules_from_style, shown_columns,
    value_matches)

AGGREGATIONS = ("sum", "mean", "median", "min", "max", "count",
                "distinct count", "std", "first")
ORDERS = ("as they appear", "sorted")
HEADERS = ("value first", "values only", "pivot first")
TOTALS = ("off", "rows + columns", "rows only", "columns only")

#: display names the Pivot node offers for pandas aggfuncs under other names
_AGG_FUNCS = {"distinct count": "nunique"}
#: modes measured against the spread of values — pooled across a matrix
_MEASURED = ("color_scale", "data_bar", "icons")
#: rules that shape the table rather than paint a cell
_LAYOUT = ("column_width", "align", "header_label", "wrap", "sort",
           "row_height")
#: what a highlight's helper holds for a cell one of its rows passed
_YES = "yes"


def column_list(value: Any) -> list[str]:
    """A `columns` param's value as a list of names."""
    return _column_list(value)


# ------------------------------------------------------------- the pivot

def _axis(table, columns, by_sort: bool, together: bool = True,
          ctx=None) -> tuple:
    """One side of a pivot: (a number per row of `table`, the labels each
    number stands for, one row of them per number).

    Only sets of labels that occur, so two columns down the side are not
    every pairing of their values. Blank is a label like any other, and one
    label however it is held: empty text, spaces, or nothing at all. Dates
    held as text are sorted by time.

    Not sorted, each column's labels stand as they are first seen, those of
    the first `together`; or else the sets do."""
    import numpy as np
    import pandas as pd

    from .dates import as_time
    from .pairing import blank

    keys = table[columns].reset_index(drop=True)
    for name in columns:
        gone = blank(keys[name])
        if (gone & keys[name].notna()).any() \
                and keys[name][gone].nunique(dropna=False) > 1:
            keys[name] = keys[name].mask(gone)
    by = []
    for name in columns:
        time = as_time(keys[name], name, ctx) if by_sort else None
        if time is not None:
            by.append(time)
        cells = keys[name]
        if by_sort and cells.dtype == object and cells.isna().any():
            # with a blank among them, True and False are not put in order
            cells = pd.factorize(cells, sort=True)[0]
            cells = np.where(cells < 0, len(cells), cells)
        by.append(cells)
    if together and not by_sort and len(by) > 1:
        by_sort = True
        by = [keys.groupby(one, sort=False, dropna=False,
                           observed=True).ngroup() for one in by]
    codes = keys.groupby(by, sort=by_sort, dropna=False,
                         observed=True).ngroup()
    first = codes.drop_duplicates().sort_values().index
    labels = keys.iloc[first].reset_index(drop=True)
    for name in columns:
        labels[name] = labels[name].infer_objects()
    return codes.to_numpy(), labels


def _by_time(series, time):
    """Dates held as text as something pandas can take the largest of:
    categories, in the order that `time` puts them in."""
    import pandas as pd
    each = pd.DataFrame({"text": series, "time": time}).dropna(
        subset="time").drop_duplicates("text").sort_values(
        "time", kind="stable")
    return pd.Series(pd.Categorical(series.where(time.notna()), each["text"],
                                    ordered=True), index=series.index)


def _worked(work, by, funcs: dict):
    """`work` worked out for each group, dates held as text (see `_by_time`)
    coming out the way they were written."""
    out = work.groupby(by).agg(funcs)
    for key, dtype in work.attrs.get("dates", {}).items():
        out[key] = out[key].astype(dtype)
    return out


def _cells(work, rows, columns, shape: tuple, funcs: dict):
    """`work`'s columns worked out for each pair of numbers `_axis` gave: a
    row per row label, and a column (name, column number) per column of `work`
    and column label, whether or not anything is in it."""
    import pandas as pd

    from .pairing import whole_safe

    across = pd.MultiIndex.from_product([list(funcs), range(shape[1])])
    if not len(work):
        return pd.DataFrame(index=range(shape[0]), columns=across, dtype=float)
    long = _worked(work, [rows, columns], funcs)
    if len(long) < shape[0] * shape[1]:
        long = whole_safe(long)             # some cells come out blank
    return long.unstack().reindex(columns=across)


def _named(labels) -> list[tuple]:
    """The rows of a table of labels as text. A blank reads "nan" however it
    is held, and a year beside one is still 2025, not 2025.0."""
    from pandas.api.types import is_float_dtype

    parts = []
    for at in range(labels.shape[1]):
        cells = labels.iloc[:, at]
        if cells.dtype == "category":
            cells = cells.astype(object).infer_objects()
        whole = is_float_dtype(cells.dtype) and cells.isna().any() \
            and (cells.dropna() % 1 == 0).all()
        parts.append(["nan" if gone else heading_text(int(v) if whole else v)
                      for v, gone in zip(cells.tolist(), cells.isna())])
    return list(zip(*parts))


def _depth(keys) -> int:
    """How many of the outer levels of these column keys say the same for
    every column (the value's name, when one value is pivoted), and so are
    left out of the headings. The last level always stays."""
    drop = 0
    while keys and len(keys[0]) - drop > 1 \
            and len({key[drop] for key in keys}) == 1:
        drop += 1
    return drop


def _unique_names(names, taken=()) -> list[str]:
    """`names` with later duplicates suffixed ` (2)`, ` (3)` — a pivot must
    hand downstream real columns, and bare pivot values collide as soon as
    two value columns share them, or one is called what a row column is."""
    taken = set(map(str, taken))
    out: list[str] = []
    for name in names:
        candidate, n = name, 2
        while candidate in taken:
            candidate, n = f"{name} ({n})", n + 1
        taken.add(candidate)
        out.append(candidate)
    return out


def _one_each(rows, columns) -> bool:
    """Whether every row of the table has a cell of the pivot to itself."""
    import numpy as np
    pairs = rows * (int(columns.max(initial=0)) + 1) + columns
    return len(np.unique(pairs)) == len(pairs)


def _picked(agg: str, groupings):
    """For `amounts.amounts`: the smallest or largest of every cell and total
    that is shown, each of `groupings` being the numbers to group by."""
    import pandas as pd

    def work(cells):
        cells = cells.reset_index(drop=True)
        return pd.concat([
            cells.groupby(by).agg(agg) if by else pd.Series([cells.agg(agg)])
            for by in groupings], ignore_index=True)
    return work


def _fit(columns: dict, agg: str, one_each, ctx=None, work_=None,
         say=None) -> tuple:
    """(a table of the value columns ready for `agg`, {key: what to work out})
    from {key: (heading, column)}.

    Numbers held as text stop here, with `amounts.NotNumbers`, unless `ctx` is
    given: then what can't be worked out is left out and logged. Where every
    row has a cell of its own, as `one_each()` says, nothing is added up, and
    a column that isn't numbers is handed on as it is. Dates held as text are
    compared by time, so `_worked` has to work the table out."""
    import pandas as pd

    from . import amounts
    from .dates import as_time

    func = _AGG_FUNCS.get(agg, agg)
    work, funcs, refused, alone, dates = {}, {}, [], None, {}
    for key, (heading, series) in columns.items():
        funcs[key] = func
        if agg in ("sum", "min", "max") and not amounts.is_number(series) \
                and series.notna().any():
            alone = one_each() if alone is None else alone
            if alone:
                funcs[key], work[key] = "first", series
                continue
        if isinstance(series.dtype, pd.CategoricalDtype) \
                and not series.dtype.ordered:
            series = series.astype(series.cat.categories.dtype)
        try:
            series = amounts.amounts(series, heading, agg, work=work_)
            work[key] = series
        except amounts.NotNumbers as exc:
            refused.append((str(heading), exc))
            continue
        time = as_time(series, heading, say) if agg in ("min", "max") else None
        if time is not None:
            work[key], dates[key] = _by_time(series, time), series.dtype
    if refused and (ctx is None or not work):
        raise refused[0][1]
    if refused:
        ctx.log(f"Value columns is empty, and these are not numbers, so they "
                f"were left out: {', '.join(name for name, _ in refused)}. "
                f"Convert Types turns amounts held as text into numbers.")
    work = pd.DataFrame({key: series.reset_index(drop=True)
                         for key, series in work.items()})
    work.attrs["dates"] = dates
    return work, {key: funcs[key] for key in work.columns}


def _grand(series, func: str):
    """A whole column worked out, for the corner where the totals meet."""
    from pandas.api.types import is_numeric_dtype

    if func in ("first", "last") or not is_numeric_dtype(series.dtype):
        series = series.dropna()        # as a group leaves them out
    if func in ("first", "last"):
        return series.iloc[0 if func == "first" else -1] if len(series) \
            else None
    return series.agg(func)


def pivot(table, index, columns, values=None, agg="sum",
          order="as they appear", headers="value first", separator="_",
          fill=None, totals="off", total_label="Total", ctx=None):
    """`table` pivoted: a row per `index` group, a column per value of
    `columns`, each cell `agg` of the rows behind it. The Pivot and Crosstab
    nodes are this function and Matrix mode is made of the same parts, so
    they cannot come to disagree.

    Only labels that occur make a row or a column. With "as they appear" both
    stand in the order they are first seen in, where pandas would sort them,
    and those of a second column within those of the first. A pivot value whose
    cells are all empty stays as a blank column, the way Power Query keeps
    every pivoted value; `fill` writes a value into blanks.

    `values` of None means every column not used already that `agg` can work
    out; `ctx.log` names the others. Text is never added up: see `_fit`.

    `headers` decides what the new columns are called: with one value
    column they are always the bare pivot values, with several "value
    first" (`revenue_Jan`) and "pivot first" (`Jan_revenue`) carry the
    value name on either side of `separator`, while "values only" drops
    it and dedupes collisions with ` (2)`, ` (3)`.

    `totals` adds a `total_label` row and/or column aggregated from the
    underlying rows with the same `agg` — a mean total is the mean of the
    rows, not of the displayed cells.
    """
    import pandas as pd

    index, columns = list(index), list(columns)
    agg = agg if agg in (*AGGREGATIONS, "last") else "sum"
    headers = headers if headers in HEADERS else HEADERS[0]
    separator = "_" if separator is None else str(separator)
    totals = totals if totals in TOTALS else TOTALS[0]
    total_label = str(total_label).strip() or "Total"
    by_sort = order == "sorted"

    say = ctx
    rows, row_labels = _axis(table, index, by_sort, ctx=say)
    cols, col_labels = _axis(table, columns, by_sort, ctx=say)
    shape = len(row_labels), len(col_labels)

    # by place, as two columns nobody listed may have the same heading
    if values is None:
        places = [at for at, c in enumerate(table.columns)
                  if c not in (*index, *columns)]
        if not places:
            raise ValueError("no columns left to pivot — list the Value "
                             "columns explicitly")
    else:
        places, ctx = [table.columns.get_loc(c) for c in values], None
    multi = len(places) > 1
    heading = {at: str(table.columns[at]) for at in places}
    work, funcs = _fit(
        {at: (table.columns[at], table.iloc[:, at]) for at in places}, agg,
        lambda: totals == "off" and _one_each(rows, cols), ctx,
        _picked(agg, [[rows, cols]] + (
            [] if totals == "off" else [[rows], [cols], []])), say)

    def called(value, across: str) -> str:
        if not multi or headers == "values only":
            return across
        if not across:
            return heading[value]
        pair = heading[value], across
        return separator.join(pair[::-1] if headers == "pivot first"
                              else pair)

    shown = sorted(funcs, key=heading.get) if by_sort else funcs
    wide = _cells(work, rows, cols, shape, {at: funcs[at] for at in shown})
    keys, sets = list(wide.columns), _named(col_labels)
    names = _unique_names([called(value, separator.join(sets[at]))
                           for value, at in keys], index)
    wide.columns = names
    frame = pd.concat([row_labels, wide], axis=1)

    total_cols: list[str] = []
    if totals in ("rows + columns", "rows only"):
        if multi and headers == "values only":
            headers = "value first"         # or the totals are not told apart
        total_cols = _unique_names([called(v, total_label) for v in funcs],
                                   frame.columns)
        per_row = _worked(work, rows, funcs)
        for value, name in zip(funcs, total_cols):
            frame[name] = per_row[value]

    if totals in ("rows + columns", "columns only") and len(table):
        # each total of its column's type, or a blank one makes it objects
        per_pivot = _worked(work, cols, funcs)
        row = {c: [total_label if at == 0 else ""]
               for at, c in enumerate(index)}
        for name, (value, at) in zip(names, keys):
            row[name] = per_pivot[value].array[[at]]
        for value, name in zip(funcs, total_cols):
            row[name] = pd.Series([_grand(work[value], funcs[value])],
                                  dtype=per_pivot[value].dtype)
        frame = pd.concat([frame, pd.DataFrame(row)], ignore_index=True)

    if fill is not None:
        data = [c for c in frame.columns if c not in index]
        try:
            frame[data] = frame[data].fillna(fill)
        except (TypeError, ValueError):     # a 0 among words, or dates
            frame[data] = frame[data].astype(object).fillna(fill)
    return frame


# ----------------------------------------- how several rows become one

def _any_row(series):
    """A highlight's helper: the cell passes if any of its rows did."""
    return _YES if bool(series.fillna(False).astype(bool).any()) else None


def _first_listed(mapping: dict):
    """A map's helper: the value listed first in the map, among the
    cell's rows — so the case written first wins a cell built from a
    breach and an ok."""
    order = [str(k).strip() for k in (mapping or {})]

    def combine(series):
        present = [str(v).strip() for v in series if not _is_missing(v)]
        for key in order:
            # a key may be a pattern, so the first *matching* row wins the
            # cell rather than the first identically-spelled one
            hit = next((v for v in present if value_matches(key, v)), None)
            if hit is not None:
                return hit
        return present[0] if present else None
    return combine


def _test_label(column: str, rule) -> str:
    """What a highlight's carried column is called: its test, so the
    column says what it holds rather than borrowing the name of the column
    it tested ("status = breach", not a second "status")."""
    if rule.op in ("empty", "notempty"):
        return f"{column} {'is empty' if rule.op == 'empty' else 'is set'}"
    shown = (" and ".join(str(v) for v in rule.value)
             if isinstance(rule.value, (list, tuple)) else str(rule.value))
    return f"{column} {rule.op} {shown}"


def _joined(series):
    """A note's helper: every row's note, each once, one to a line."""
    notes = []
    for v in series:
        if _is_missing(v) or not str(v).strip():
            continue
        if str(v).strip() not in notes:
            notes.append(str(v).strip())
    return "\n".join(notes) if notes else None


# ------------------------------------------------------------ the matrix

@dataclass
class Matrix:
    frame: Any                  # the pivoted table, helper columns included
    style: dict                 # the style, rewritten onto the matrix
    notes: list = field(default_factory=list)   # for the node's log


def _matching(patterns, names) -> list[str]:
    return [n for n in names if patterns and column_matches(patterns, n)]


def build_matrix(table, rows, columns, values=(), agg="sum",
                 order="as they appear", style=None,
                 totals: bool = False, headings: bool = True,
                 ctx=None) -> Matrix:
    """`table` as a matrix, with `style`'s rules carried onto its cells.

    `headings` puts the matrix's column levels in column headings
    (core/table_bands.py) — `2024 › Q1` over `revenue` rather than one
    column called `revenue_2024_Q1` — each folding to its true value over
    the rows beneath it (see `_heading_rules`).

    `totals` carries each cell column's true grand total on the style
    (``"grand"``): the matrix's own aggregation over the *rows* behind the
    column, which is what a total row of a mean matrix has to be — the mean
    of the cells would weight a cell of one row like a cell of a thousand.

    Raises ValueError, naming the setting to fix, when the rows or columns
    are missing — the card shows it the way any node shows a failure. Numbers
    held as text raise `amounts.NotNumbers` the same way.
    """
    import types

    import pandas as pd

    from . import amounts
    from .table_totals import _scalar, canonical_agg

    rows, columns, values = list(rows), list(columns), list(values or ())
    if not rows:
        raise ValueError("Matrix: pick the Rows — the column whose values "
                         "run down the side")
    if not columns:
        raise ValueError("Matrix: pick the Columns — the column whose values "
                         "run across the top")
    try:
        rows, columns, values = (
            list(dict.fromkeys(str(find(table, c)) for c in listed))
            for listed in (rows, columns, values))
        rules = rules_from_style(style)
        twins(table, [r.source for r in rules if r.source])
        rules = [dataclasses.replace(r, source=str(label)) if r.source
                 and (label := _label_for(table, r.source)) is not None else r
                 for r in rules]
    except ValueError as exc:
        raise ValueError(f"Matrix: {exc}") from None
    # the rules know a column by its name as text, so from here all do
    names = [str(c) for c in table.columns]
    table = table.set_axis(names, axis=1).reset_index(drop=True)
    agg = agg if agg in AGGREGATIONS else "sum"
    func = _AGG_FUNCS.get(agg, agg)
    by_sort = order == "sorted"

    notes: list[str] = []
    read = {r.source for r in rules if r.source and r.source not in rows}
    if not values:
        # every column of numbers, less the checker columns a rule reads
        # rather than shows
        values = amounts.value_columns(table, {*rows, *columns, *read},
                                       types.SimpleNamespace(log=notes.append),
                                       flags=True)
        values = [v for v in values if table[v].dtype.kind != "m"]
    if not values:
        raise ValueError(" ".join(["Matrix: no numeric column is left to "
                                   "fill the cells — pick the Values.",
                                   *notes]))

    twins(table, values)
    row_of, row_labels = _axis(table, rows, by_sort, ctx=ctx)
    column_of, column_labels = _axis(table, columns, by_sort, together=False,
                                     ctx=ctx)
    shape = len(row_labels), len(column_labels)

    if by_sort:
        values = sorted(values)
    shown = [[row_of, column_of], [column_of]]      # each cell and its total
    if headings:                                    # and each heading's, folded
        for depth in range(len(columns)):
            up = [_axis(table, columns[:depth], False)[0]] if depth else []
            shown += [[row_of, *up], up]
    work, aggfunc = _fit({v: (v, table[v]) for v in values}, agg,
                         lambda: _one_each(row_of, column_of),
                         work_=_picked(agg, shown), say=ctx)
    cells_of, cell_funcs = work.copy(deep=False), dict(aggfunc)
    #: rule index -> how it is rewritten once the pivot has been made:
    #: ("keep",) | ("move", value) | ("carry", value, helper, label)
    #: | ("row_carry", helper, label) | ("row_cells", value) | ("drop",)
    plans: list[tuple] = []

    def helper(values_series, combine, _label) -> str:
        """Stage a column to pivot beside the values, combined per cell by
        `combine`; `_label` is only for reading the call."""
        key = f"\x00carry{len(aggfunc)}"
        work[key] = values_series
        aggfunc[key] = combine
        return key

    for rule in rules:
        hits = _matching(rule.columns, values)

        if rule.mode == "highlight" and rule.scope == "row":
            tested = rule.source or next(
                (c for c in names if rule.columns
                 and column_matches(rule.columns, c)), None)
            if tested is None or tested in rows or tested not in names:
                plans.append(("keep",))
            elif tested in values:
                plans.append(("row_cells", tested))
            else:
                mask = _condition_mask(table[tested], rule.op, rule.value)
                label = _test_label(tested, rule)
                plans.append(("row_carry",
                              helper(mask, _any_row, label), label))
            continue

        if rule.mode in _LAYOUT:
            if not hits:
                plans.append(("keep",))
            elif rule.mode in ("sort", "header_label"):
                notes.append(f"“{rule_summary(rule)}” was left out: a matrix "
                             f"has a column per value of "
                             f"{', '.join(columns)}, so it can't be "
                             f"{'sorted by' if rule.mode == 'sort' else 'relabelled as'}"
                             f" one of them")
                plans.append(("drop",))
            else:
                plans.append(("move", hits[0]))
            continue

        if not hits:
            drawn = [c for c in rule.columns if c in names]
            if drawn and all(c not in rows for c in drawn):
                notes.append(f"“{rule_summary(rule)}” was left out: "
                             f"{', '.join(drawn)} is not in the matrix — a "
                             f"rule can read it through the value it goes "
                             f"with instead")
                plans.append(("drop",))
            else:
                plans.append(("keep",))
            continue

        value = hits[0]
        source = rule.source
        if not source or source == value or source in rows:
            plans.append(("move", value))
            continue
        if source not in names:
            plans.append(("move", value))      # reported as a missing column
            continue
        if rule.mode == "highlight":
            mask = _condition_mask(table[source], rule.op, rule.value)
            label = _test_label(source, rule)
            plans.append(("carry", value, helper(mask, _any_row, label),
                          label))
        elif rule.mode in ("icon_map", "color_map"):
            plans.append(("carry", value,
                          helper(table[source], _first_listed(rule.mapping),
                                 source), source))
        elif rule.mode == "tooltip":
            plans.append(("carry", value,
                          helper(table[source], _joined, source), source))
        elif rule.mode in _MEASURED:
            try:
                measured = amounts.amounts(table[source], source, agg)
            except amounts.NotNumbers as exc:
                exc.fix = None              # there is no button in the log
                notes.append(f"“{rule_summary(rule)}” was left out: {exc}")
                plans.append(("drop",))
                continue
            plans.append(("carry", value, helper(measured, func, source),
                          source))
        else:
            notes.append(f"“{rule_summary(rule)}” was left out: its colours "
                         f"are chosen per column, so they would not agree "
                         f"across a matrix")
            plans.append(("drop",))

    # A column of `pivoted` is (a value or a helper, which column label).
    pivoted = _cells(work, row_of, column_of, shape, aggfunc)
    value_keys = [c for c in pivoted.columns if c[0] in values]
    sets = _named(column_labels)
    parts_of = {key: (key[0], *sets[key[1]]) for key in value_keys}
    drop = _depth(list(parts_of.values()))
    cell_names = _unique_names(
        ["_".join(parts_of[key][drop:]) for key in value_keys], rows)
    name_of = dict(zip(value_keys, cell_names))
    cells = {v: [name_of[k] for k in value_keys if k[0] == v] for v in values}
    frame = pivoted[value_keys].copy()
    frame.columns = cell_names
    taken = set(cell_names) | set(rows)

    def unique(name: str) -> str:
        out, n = name, 2
        while out in taken:
            out, n = f"{name} ({n})", n + 1
        taken.add(out)
        return out

    #: helper key -> {cell name: helper column name}
    helper_cells: dict = {}
    #: helper key -> the one row-flag column name
    helper_rows: dict = {}
    hidden_helpers: list[str] = []
    for plan in plans:
        if plan[0] == "carry":
            _kind, value, key, label = plan
            placed = {}
            for vk in value_keys:
                if vk[0] != value:
                    continue
                hk = (key, vk[1])
                if pivoted[hk].notna().any():
                    column = unique(f"{label} · {name_of[vk]}")
                    frame[column] = pivoted[hk]
                    placed[name_of[vk]] = column
                    hidden_helpers.append(column)
            helper_cells[key] = placed
        elif plan[0] == "row_carry":
            _kind, key, label = plan
            parts = [c for c in pivoted.columns if c[0] == key]
            flag = (pivoted[parts].notna().any(axis=1) if parts
                    else pd.Series(False, index=pivoted.index))
            column = unique(f"{label} · row")
            frame[column] = flag.map(lambda hit: _YES if hit else None)
            helper_rows[key] = column
            hidden_helpers.append(column)

    new_rules: list[Rule] = []
    for rule, plan in zip(rules, plans):
        kind = plan[0]
        if kind == "keep":
            new_rules.append(rule)
        elif kind == "move":
            moved = cells[plan[1]]
            new_rules.append(dataclasses.replace(
                rule, columns=list(moved),
                pool=list(moved) if rule.mode in _MEASURED else []))
        elif kind == "carry":
            _kind, value, key, _label = plan
            placed = helper_cells.get(key, {})
            pooled = list(placed.values()) if rule.mode in _MEASURED else []
            for cell, column in placed.items():
                changes = {"columns": [cell], "source": column, "pool": pooled}
                if rule.mode == "highlight":
                    changes.update(op="notempty", value=None)
                new_rules.append(dataclasses.replace(rule, **changes))
        elif kind == "row_carry":
            new_rules.append(dataclasses.replace(
                rule, columns=[], source=helper_rows[plan[1]],
                op="notempty", value=None))
        elif kind == "row_cells":
            value = plan[1]
            hit = pd.Series(False, index=frame.index)
            for cell in cells[value]:
                try:
                    hit |= _condition_mask(frame[cell], rule.op,
                                           rule.value).fillna(False)
                except Exception:
                    continue
            column = unique(f"{value} · row")
            frame[column] = hit.map(lambda passed: _YES if passed else None)
            hidden_helpers.append(column)
            new_rules.append(dataclasses.replace(
                rule, columns=[], source=column, op="notempty", value=None))

    heading_rules: list[Rule] = []
    face_grand: dict = {}
    faces: dict = {}
    if headings:
        heading_rules, face_grand, faces = _heading_rules(
            cells_of, cell_funcs, agg, table[columns], (row_of, column_of),
            len(row_labels), parts_of, drop, name_of, unique)
    # before the reader's own lines, so a `heading "2024" sum` of theirs
    # still has the last word
    new_rules = heading_rules + new_rules

    frame = pd.concat([row_labels, frame], axis=1)
    present = {str(c) for c in frame.columns}

    def spread(listed) -> list[str]:
        """A value's name stands for every cell built from it; a column the
        matrix no longer has (the pivot column, a status it read) is let
        go quietly — there is nothing left of it to show or hide."""
        out: list[str] = []
        for name in listed:
            if name in cells:
                out.extend(cells[name])
            elif name in present or _is_glob(name):
                out.append(name)
        return out

    payload = {
        "rules": [r.to_dict() for r in new_rules],
        "show": spread(shown_columns(style)),
        "hide": list(dict.fromkeys(spread(hidden_columns(style))
                                   + hidden_helpers)),
        "errors": list((style or {}).get("errors") or [])
        if isinstance(style, dict) else [],
    }
    if not index_shown(style):
        payload["index"] = False
    if missing_text(style) is not None:
        payload["missing"] = missing_text(style)
    if totals:
        per = _worked(cells_of, column_of, cell_funcs)
        grand = {name_of[v, at]: _scalar(per[v].iloc[at])
                 for v, at in value_keys if cell_funcs[v] == func}
        grand.update(face_grand)
        if grand:
            payload["grand"] = {"agg": canonical_agg(
                "distinct" if agg == "distinct count" else agg),
                "values": grand}
    if faces:
        # a folded heading's values ride on the style, not in the table:
        # a node downstream summing every number column would otherwise
        # count each one twice (see table_bands.with_carried)
        payload.setdefault("grand", {})["faces"] = faces
    return Matrix(frame=frame, style=payload, notes=notes)


def _heading_rules(work, funcs, agg, across, numbers, height, parts_of,
                   drop, name_of, unique) -> tuple:
    """(rules, grand totals, faces) giving a matrix its column headings.

    The parts that would be joined into one name (`parts_of`, less the first
    `drop`) become the headings, outermost first, and each cell is headed by
    its last part alone. A folded heading shows a column worked out the way
    the matrix was — the aggregation over the *rows* beneath it, pivoted one
    level coarser — which is the only honest answer for anything but a sum:
    the mean of three monthly means is not the quarter's mean. Those columns
    are hidden until a heading is folded (`keep`), and travel as `faces`
    — {column: a value per matrix row} — on the style.
    """
    import numpy as np

    from .table_bands import MODE, KEEP, path_text
    from .table_totals import _scalar, canonical_agg

    if not parts_of or len(next(iter(parts_of.values()))) - drop < 2:
        return [], {}, {}             # one level: nothing to head
    word = canonical_agg("distinct" if agg == "distinct count" else agg) \
        or agg
    row_of, column_of = numbers

    leaf_of: dict = {}                # heading path -> [cell names]
    labels: dict = {}                 # cell's own label -> [cell names]
    prefixes: dict = {}               # heading path -> (value, column, depth)
    for (value, at), parts in parts_of.items():
        kept = parts[drop:]
        leaf_of.setdefault(kept[:-1], []).append(name_of[value, at])
        labels.setdefault(kept[-1], []).append(name_of[value, at])
        for j in range(1, len(kept)):
            prefixes.setdefault(kept[:j], (value, at, drop + j - 1))

    coarse: dict = {}                 # pivot columns used -> what they give

    def coarser(depth):
        """The matrix over its first `depth` pivot columns: the number there
        of each full label, the cells, and each column worked out whole."""
        if depth not in coarse:
            up = (_axis(across, list(across.columns[:depth]), False)[0]
                  if depth else np.zeros(len(work), dtype=int))
            first = np.unique(column_of, return_index=True)[1]
            coarse[depth] = (
                up[first],
                _cells(work, row_of, up, (height, up.max() + 1), funcs),
                _worked(work, up, funcs))
        return coarse[depth]

    rules: list[Rule] = []
    grand: dict = {}
    faces: dict = {}
    for path, (value, at, depth) in prefixes.items():
        text = path_text(path)
        if funcs[value] != _AGG_FUNCS.get(agg, agg):
            # words, one to a cell: nothing to show for several of them
            rules.append(Rule(MODE, list(leaf_of.get(path, [])), label=text))
            continue
        up, cells, whole = coarser(depth)
        face = unique(f"{text} · {word}")
        faces[face] = [_scalar(v) for v in cells[value, up[at]].tolist()]
        grand[face] = _scalar(whole[value].iloc[up[at]])
        rules.append(Rule(MODE, list(leaf_of.get(path, [])), label=text,
                          total_agg=KEEP, source=face))
    for label, cells in labels.items():
        rules.append(Rule("header_label", list(cells), label=label))
    if faces:
        rules.append(Rule("header_label", list(faces), label=word))
    return rules, grand, faces
