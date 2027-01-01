"""Sheet evaluation: dependency-ordered formula recalculation.

:func:`evaluate_sheet` works out a whole sheet from scratch, keeping
nothing — what the node's run() uses. :class:`SheetEvaluator` keeps what it
worked out (each formula and what it reads), so after an edit only the
formulas downstream of the changed cells are re-evaluated — what the grid
uses, so typing into a big table stays quick. A randomised test holds the
two to the same answers. What keeps a pass itself quick:

- each distinct formula text is parsed once (a column's formula is one
  text repeated down every row) — formula.parse_formula_cached;
- a range is one node in the dependency graph, depending on the formula
  cells inside it, so a column of ``SUMIF([Region], [@Region], [Total])``
  costs n edges rather than n²;
- a range's values are gathered once per pass and shared by every formula
  that reads it (safe: the graph puts every formula inside a range before
  anything that reads the range), and that shared value carries the
  indexes SUMIF/COUNTIF and the exact lookups build — so a column of them
  is a few scans, not one per row.
"""
from __future__ import annotations

import math
import re
from bisect import bisect_left, bisect_right
from collections import deque
from dataclasses import dataclass, field, fields, replace
from functools import lru_cache

from ..losses import unmarked
from .formula import (FormulaSyntaxError, bind_column_refs, cell_name,
                      col_letters, evaluate, parse_formula_cached,
                      refs_and_ranges)
from .outline import Group, clamp
from .rows import (Own, between, in_the_order_of, masked, of_the_input,
                   unmasked)
from .same_rows import GONE, found
from .schema import ColumnSpec, Sheet, day_cell, is_formula
from .values import (ERR_CYCLE, ERR_REF, ERR_SYNTAX, ERR_VALUE, LONG,
                     FormulaError, RangeValue, WrongOrder, format_number,
                     read_number)


@dataclass
class EvalResult:
    """values[r][c] is the computed cell value (float | str | bool | None,
    or a FormulaError); errors maps (row, col) -> human-readable message
    for every errored cell. wrong_dates has the formulas that went by a date
    the flow's order can't be right for, and that date: whatever another
    formula made of the error, no figure of the sheet is safe."""
    values: list
    errors: dict = field(default_factory=dict)
    wrong_dates: dict = field(default_factory=dict)


def literal_value(text, col_type: str = "auto"):
    """The value a non-formula cell contributes to formulas: blank -> None,
    numeric text -> float (or int: values.read_number), TRUE/FALSE -> bool,
    everything else (or any cell of a text-typed column) -> the string itself.
    20260403 and 12-05-26 in a date column are the dates the grid shows and
    the node sends."""
    if text is None:
        return None
    text = str(text)
    stripped = text.strip()
    if stripped == "":
        return None
    if col_type == "text":
        return text
    if col_type == "date" and (iso := day_cell(text, col_type)) != text:
        return iso
    try:
        number = float(stripped)
    except ValueError:
        pass
    else:
        if -LONG < number < LONG:
            return number
        # float() also accepts "nan"/"inf" words; keep those as plain text
        return read_number(stripped) if math.isfinite(number) else text
    if stripped.upper() == "TRUE":
        return True
    if stripped.upper() == "FALSE":
        return False
    return text


def exact_whole(values):
    """A column of numbers as Int64 where some are too long for a float
    (values.read_number), which is what pandas makes of whole numbers beside
    blanks. None where none is, or where Int64 can't hold them all."""
    if (not any(type(v) is int and abs(v) >= LONG for v in values)
            or all(type(v) is int for v in values)):
        return None
    if any(v is not None and v == v
           and (v % 1 or not -2 ** 63 <= v < 2 ** 63) for v in values):
        return None
    import pandas as pd
    return pd.array([None if v is None or v != v else int(v)
                     for v in values], dtype="Int64")


def _dtype_to_column_type(dtype: str) -> str:
    dtype = dtype.lower()
    if "bool" in dtype:
        return "bool"
    if "int" in dtype:
        return "integer"
    if "float" in dtype:
        return "number"
    if "datetime" in dtype:
        return "date"
    if dtype in ("string", "str"):
        return "text"
    return "auto"


def _import_cell_text(value, col_type: str) -> str:
    try:
        if value is None or value != value:   # NaN/NaT; pd.NA raises here
            return ""
    except Exception:
        return ""   # pd.NA refuses comparison — it's a missing value
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        return format_number(value)
    if isinstance(value, int):
        return str(value)
    if col_type == "date" and hasattr(value, "strftime"):
        if getattr(value, "hour", 0) or getattr(value, "minute", 0) \
                or getattr(value, "second", 0):
            return value.strftime("%Y-%m-%d %H:%M:%S")
        return value.strftime("%Y-%m-%d")
    return str(value)


#: How many rows a Table grid will take from a linked input.
#:
#: A sheet is Python cell objects, not a frame: importing one costs a cell
#: per value, merging holds a second copy, and evaluating holds a third —
#: measured at ~7 GB for 5 million rows of five columns, before anything is
#: drawn, and more for a wider file. Past this the app dies rather than
#: draws, so the node refuses and says so instead. Show Table displays data
#: of any size; this node is a spreadsheet, and a spreadsheet has a size
#: past which it is the wrong tool.
MAX_LINKED_ROWS = 200_000


def sheet_from_dataframe(frame) -> Sheet:
    """Import a pandas DataFrame into a typed Sheet: dtypes map to column
    types and values become cell text (dates as ISO, bools as TRUE/FALSE).
    Duck-typed on purpose — this module must not import pandas."""
    columns = [ColumnSpec(str(name),
                          _dtype_to_column_type(str(frame[name].dtype)))
               for name in list(frame.columns)]
    rows = [[_import_cell_text(value, col.type)
             for value, col in zip(record, columns)]
            for record in frame.itertuples(index=False, name=None)]
    if not columns:
        return Sheet([ColumnSpec("A"), ColumnSpec("B")], [["", ""]])
    if not rows:
        rows = [["" for _ in columns]]
    return Sheet(columns, rows)


#: What counts on in a heading: Feb after Jan, 2027 after 2026, Week 9 after
#: Week 8. A year behind a month belongs to it: Dec is followed by Jan 27.
_COUNTS = re.compile(
    r"(\d+)(?:(?:st|nd|rd|th)(?![a-z]))?|(?<![a-z])(?:"
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?"
    r"|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?"
    r"|dec(?:ember)?)(?![a-z])(?:[ '/-]?(\d{1,4})(?![a-z\d]))?"
    r"|(mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs(?:day)?)?"
    r"|fri(?:day)?|sat(?:urday)?|sun(?:day)?)(?![a-z]))")
_AS_ONE = re.compile(
    r"((?:19|20)\d\d)(?:(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])"
    r"|(0[1-9]|[1-4]\d|5[0-3]))")
_ROUNDS = ("jan feb mar apr may jun jul aug sep oct nov dec".split(),
           "mon tue wed thu fri sat sun".split())


@lru_cache(maxsize=4096)
def _counted(name: str) -> tuple[str, list]:
    """A heading without what counts on in it, and those: [(count, how many
    make a round, or 0)]."""
    counts: list = []

    def take(match) -> str:
        number, month, year, day = match.groups()
        if number:
            day = _AS_ONE.fullmatch(number)     # 20260131, 202601 or week 53
            parts = list(filter(None, day.groups())) if day else [number]
            counts.extend((int(part), 0) for part in parts)
            return "\0" * len(parts)
        of = _ROUNDS[0 if month else 1]
        counts.append((of.index((month or day)[:3]) + 1, len(of)))
        if month:
            counts.append((int(year) if year else None, 0))
        return "\1" if month else "\2"

    words = re.sub(r"(?<=[a-z])(?=[A-Z])", "\3", name)     # JanSales
    kind = _COUNTS.sub(take, words.casefold())
    if len(counts) > 2 and "\2" in kind:        # Mon 01.09.: the date will do
        counts = [each for each in counts if each[1] != 7]
        kind = kind.replace("\2", "\3")
    return kind, counts


def _ways(kind: str, pairs: list, was: list, names: list) -> set:
    """The ways headings of one kind went, 1 for on and -1 for back. `pairs`
    is what counts in each that changed, before and after, `was` and `names`
    the same for all of the kind that there were and are now."""
    ways = set()
    # Dates: 2026-12-31, 31.12.2026, 12/31/2026, 31.12., 12/26, Q1/26, Mon.
    n, counts = len(was[0]), was + names
    short = re.fullmatch(
        "[^\0\1]*\0([./ -]|q|h| q| fy)\0(\\1\0?)?[^\0\1]*", kind) and all(
        1 <= min(a, b) <= 12 and max(a, b) <= 31
        for (a, _), (b, _), *_year in counts)
    years = [i for i in range(n) if all(
        1900 <= (each[i][0] or 0) <= 2100 for each in counts)]
    dated = short or "\1" in kind or "\2" in kind or n > 1 and years

    def starts_again(old: int, new: int, step: int, of: int) -> bool:
        # quarters are the shortest round, seconds the longest
        return ((of or not dated) and new <= step
                and (of or 4) - step < old <= (of or 60)
                and 2 * step <= (of or old))

    for at in range(len(pairs[0][0])):          # 101, 103, 105: by one step
        steps = [(old[at][0], new[at][0], old[at][1]) for old, new in pairs]
        steps = [s for s in steps if None not in s]
        for step in {new - old for old, new, _of in steps} - {0}:
            if all(new - old == step or (
                    starts_again(old, new, step, of) if step > 0
                    else starts_again(new, old, -step, of))
                    for old, new, of in steps):
                ways.add(1 if step > 0 else -1)

    if not dated:
        return ways

    def went(steps, order) -> set:
        """The ways all these steps went, each from one date to another."""
        found = {1, -1}
        for old, new in steps:
            way = set()
            for i in order:
                (a, of), b = old[i], new[i][0]
                if a is None or b is None or a == b:
                    continue
                half = of // 2 + 1              # Thursday and then Monday
                if n == 2 and short and i == order[0] and not year:
                    of, half = 12, 3            # October and then January
                way = {go for go in (1, -1) if (
                    (b - a) * go % of <= half if of and not years
                    else (b - a) * go > 0)}
                break
            found &= way
        return found

    # Dates that stand in their order go by any step, as from Friday to Monday.
    for order in [range(n), range(n)[::-1]] + [(2, 0, 1)] * (n == 3):
        # What goes beyond 12 is no month, but it can be a year.
        year = short and any(each[order[n - 2]][0] > 12 for each in counts)
        if year and n > 2 or years and order[0] not in years:
            continue
        if went(zip(was, was[1:]), order) & went(zip(names, names[1:]), order):
            ways |= went(pairs, order)
    return ways


def _on(pairs: list, was: list, names: list) -> set:
    """The ways these columns all went, each the one that was and the one
    that is now in its place: 1 for on, -1 for back, or neither."""
    kinds: dict = {}
    for old, new in pairs:
        (kind, before), (other, after) = _counted(old), _counted(new)
        if kind != other or not before:
            return set()
        kinds.setdefault(kind, []).append((before, after))
    every = [[_counted(name) for name in side] for side in (was, names)]
    return set.intersection({1, -1}, *(_ways(kind, both, *(
        [counts for its, counts in side if its == kind] for side in every))
        for kind, both in kinds.items()))


def _same_places(was: list, names: list) -> bool:
    """Do the input's columns stand for those it had, place by place? They
    do where only some have other names, as Rename Columns has it, and where
    they have counted on, as in a table of the last three months."""
    if len(names) != len(was):
        return False
    at = {name: i for i, name in enumerate(names)}
    moved = {at[name] - i for i, name in enumerate(was) if name in at} - {0}
    if not moved:
        return True
    had = set(was)
    places = [i for i, (old, new) in enumerate(zip(was, names))
              if old != new and (old in at or new in had)]
    pairs = [(was[i], names[i]) for i in places]
    # all of them went the same way, in a round where none is new: Mon to
    # Sun and then Tue to Mon
    if len(moved) > 2 or len(moved) == 2 \
            and max(moved) - min(moved) != len(pairs):
        return False
    ways, far = _on(pairs, was, names), min(map(abs, moved))
    # Where none is new, it has to be the next one's turn, or it is another
    # order, such as April to March and then January to December.
    if not ways or had == set(names) and (
            far > 1 or 1 not in ways or len(pairs) < 3):
        return False
    # 101, 102, 103 and then 101, 103, 104 has lost 102: the others would
    # have taken 101 along
    beside = [(was[i], was[at]) for at in places for i in (at - far, at + far)
              if 0 <= i < len(was) and was[i] == names[i]]
    return not any(_on([*pairs, pair], was, names) for pair in beside)


def _followed(texts: list, now: dict) -> list:
    """A column's cells after the columns got the places in `now`
    (formula.follow_layout). Most are one formula filled down, which is
    read once."""
    from .formula import follow_layout

    out, known = [], {}
    for row, src in enumerate(texts, 1):
        if now and src[:1] == "=":
            shape = masked(src, row)
            if shape not in known:
                known[shape] = masked(follow_layout(src, now), row)
            src = unmasked(known[shape], row)
        out.append(src)
    return out


def _reads(stored: Sheet, own: list) -> tuple[dict, list]:
    """{place of a column: the heading of one whose formulas read it} for the
    user's `own` columns, and those formulas, each once, with what the names
    in them stand for."""
    from .formula import columns_read
    from .names import columns_of

    places = {name.casefold(): i
              for i, name in enumerate(stored.column_names())}
    names = {name.casefold(): target for name, target in stored.names.items()}
    cells = columns_of(stored.names)
    read, formulas = {}, set()
    for i in own:
        shapes = {masked(row[i], r): row[i]
                  for r, row in enumerate(stored.rows, 1) if row[i][:1] == "="}
        for src in shapes.values():
            for col in columns_read(src, places, names, cells):
                read.setdefault(col, stored.columns[i].name)
        formulas.update(shapes.values())
    formulas.update("=" + target for name, target in names.items()
                    if any(name in src.casefold() for src in formulas))
    return read, list(formulas)


def _laid_out(merged: Sheet, stored: Sheet) -> tuple[list, list, dict]:
    """How the table stands once the columns of its input, those of `merged`,
    are in again: the places in `stored` of the columns that aren't the
    input's, all the names in their new order, and {old place: new place} for
    the formulas. The order is the input's, with the user's own columns
    behind, unless formulas couldn't go on reading what they read. Then the
    table keeps the order it has."""
    names = merged.column_names()
    have, was = stored.column_names(), stored.wired
    known = (len(set(have)) == len(have) and len(set(names)) == len(names)
             and (was is not None or have[:len(names)] == names))
    its_own = not was or stored.unplugged       # nothing in it is the input's
    given, came = set(names), () if its_own else set(was)
    own = [i for i, name in enumerate(have)
           if name not in given and name not in came]
    blank = [i for i in own if its_own and (
        was is None or have[i] == col_letters(i))
        and not any(row[i].strip() for row in stored.rows)]
    if blank:
        # It goes, as a fresh grid's A and B, unless a formula reads it: 0 is
        # right there.
        read = _reads(stored, own)[0] if known else {}
        own = [i for i in own if i not in blank or i in read]
    if its_own and was:
        merged.kept = [have[i] for i in own if have[i] in was]
    order = names + [have[i] for i in own]
    if not known or have == order:
        return own, order, {}

    def moved(order: list) -> dict:
        at = {name: i for i, name in enumerate(order)}
        return {i: at.get(name) for i, name in enumerate(have)}

    now = moved(order)
    read, formulas = _reads(stored, own)
    if was and have[:len(was)] == was:
        # not if one of them was out: it only kept its place
        if GONE not in [cell for row in stored.rows[:1]
                        for cell in row[:len(was)]] \
                and _same_places(was, names):
            merged.instead = {have[i]: names[i] for i in sorted(read)
                              if i < len(was) and have[i] != names[i]}
            return own, order, now | {i: i for i in range(len(was))}
    lost = [i for i in sorted(read) if i < len(have) and now[i] is None]
    merged.gone = {have[i]: read[i] for i in lost}
    places = {*own, *lost}
    stay = [name for i, name in enumerate(have) if i in places or name in given]
    had = set(have)
    new = [name for name in names if name not in had]
    # Behind all that is or was the input's: one that is only out for a while
    # may be the end of a range, which would take the new ones in.
    end = 1 + max((i for i, name in enumerate(stay) if name in given
                   or name in merged.gone or name in (was or ())), default=-1)
    for order in ([order] * (not lost) + [
            stay[:end] + new + stay[end:], stay + new]):
        now = moved(order)
        if not any("#REF!" in after and "#REF!" not in before
                   for before, after in zip(formulas,
                                            _followed(formulas, now))):
            break
    return own + lost, order, now


def _users(stored: Sheet, given) -> list:
    """The places of the columns in a stored sheet that are the user's, and
    not those of its input, which gives the columns `given` now."""
    theirs = {*given, *(() if stored.unplugged else stored.wired or ())}
    return [i for i, name in enumerate(stored.column_names())
            if name not in theirs]


def merge_linked_sheet(base: Sheet, stored: Sheet, by: str = "") -> Sheet:
    """Refresh semantics for a Table fed by its input, like an Excel table
    with custom columns beside a Power Query load: input columns replace
    stored columns of the same name (keeping any stored width), while the
    user's additions survive at the end, their formulas reading the columns
    they read before (_same_places). What the input had and has no more goes,
    but stays with #REF! in its cells if a formula reads it (Sheet.gone).

    The rows are the input's too, and what the user has beside one goes where
    it goes (same_rows.py): `by` is what they are known by, if the user has
    said so. A new row gets the formulas that are filled down, and is blank
    where values were typed. What is beside a row that isn't there now is in
    Sheet.moved, and stays in the stored sheet."""
    stored = stored.before or stored
    laid, moved = in_the_order_of(
        base, stored, _users(stored, base.column_names()), by)
    merged = _merged(base, laid, stored)
    merged.moved = moved
    if moved and not merged.gone:
        merged.stops = unmarked(moved.stops)
    return merged


def _merged(base: Sheet, stored: Sheet, before: Sheet) -> Sheet:
    """The input's sheet with what is the user's in `stored`, row by row. As
    it was `before` its rows were laid out anew, it says where the columns
    go: the input may have no rows this month."""
    merged = base.copy()
    given = set(merged.column_names())
    own, order, now = _laid_out(merged, before)
    stored_by_name = {c.name: c for c in stored.columns}
    for col in merged.columns:
        mine = stored_by_name.get(col.name)
        if mine is None:
            continue
        if col.width is None and mine.width:
            col.width = mine.width
        # a dropdown list set on an input column is the user's, not the
        # input's — it survives the refresh like a width does
        col.choices, col.strict = list(mine.choices), mine.strict
        col.choices_from = (dict(mine.choices_from) if mine.choices_from
                            else None)
        col.format = dict(mine.format) if mine.format else None
        col.total = mine.total
        col.validation = dict(mine.validation) if mine.validation else None
        col.hidden = mine.hidden
    merged.freeze_rows, merged.freeze_cols = (stored.freeze_rows,
                                              stored.freeze_cols)
    merged.show_totals = stored.show_totals
    merged.known, merged.again = list(stored.known), set(stored.again)
    merged.names = {name: _followed(["=" + target], now)[0][1:]
                    for name, target in stored.names.items()}
    merged.hidden_rows = set(stored.hidden_rows)
    merged.row_heights = dict(stored.row_heights)
    merged.groups = clamp(stored.groups, merged.n_rows)

    n_rows = merged.n_rows
    for idx in own:
        col = stored.columns[idx]
        texts = [row[idx] for row in stored.rows]
        cells = _followed(texts, now)
        if col.name in merged.gone:
            cells = [GONE] * n_rows
        elif now and not merged.reworded:
            merged.reworded = next((both for both in zip(texts, cells)
                                    if both[0] != both[1]), ())
        merged.columns.append(ColumnSpec(
            col.name, col.type, col.width, list(col.choices), col.strict,
            dict(col.format) if col.format else None, col.total,
            dict(col.validation) if col.validation else None, col.hidden,
            dict(col.choices_from) if col.choices_from else None))
        for row in range(n_rows):
            merged.rows[row].append(cells[row])

    stand = merged.column_names()
    if order != stand:
        at = [stand.index(name) for name in order]
        merged.columns = [merged.columns[i] for i in at]
        merged.rows = [[row[i] for i in at] for row in merged.rows]
    merged.wired = [name for name in order
                    if name in given or name in merged.gone]
    # notes stay on their column (by name) and row, as long as both remain
    by_name = {c.name: i for i, c in enumerate(merged.columns)}
    for attr in ("notes", "styles"):
        for (r, c), value in getattr(stored, attr).items():
            if c < stored.n_cols and r < n_rows:
                col = by_name.get(stored.columns[c].name)
                if col is not None:
                    getattr(merged, attr)[(r, col)] = value
    return merged


def _look(col: ColumnSpec) -> dict:
    return {f.name: getattr(col, f.name) for f in fields(ColumnSpec)
            if f.name not in ("name", "type")}


def cut_off(shown: Sheet, stored: Sheet) -> None:
    """Before the wire goes, and `shown` is stored in place of `stored`: keep
    the sheet as the user left it (Sheet.before), if more than the figures of
    the input are others by now. The next input is merged with that one, so
    that a step that was only tried leaves no trace, such as notes lost beside
    the rows that a filter took out."""
    left = stored.before or stored
    theirs = set() if left.unplugged else set(left.wired or ())

    def users(sheet: Sheet) -> dict:
        """What the user put on it, each by the name of its column."""
        names, plain = sheet.column_names(), _look(ColumnSpec(""))
        found: dict = {("cell", r, names[i]): cell
                       for r, row in enumerate(sheet.rows)
                       for i, cell in enumerate(row) if cell.strip()
                       and (names[i] not in theirs or cell == GONE)}
        for kind in ("notes", "styles"):
            found |= {(kind, r, names[c]): value for (r, c), value
                      in getattr(sheet, kind).items() if c < len(names)}
        for kind in ("names", "row_heights"):
            found |= {(kind, key): value
                      for key, value in getattr(sheet, kind).items()}
        found |= {("look", col.name): look for col in sheet.columns
                  if (look := _look(col)) != plain}
        found |= {("hidden", r): True for r in sheet.hidden_rows}
        found |= {("group", g.start, g.end): True for g in sheet.groups}
        if sheet.freeze_rows or sheet.freeze_cols:
            found["freeze"] = sheet.freeze_rows, sheet.freeze_cols
        return found

    mine = users(left)
    if not mine or (mine == users(shown) and left.n_rows <= shown.n_rows
                    and left.column_names() == shown.column_names()):
        return
    shown.before = left.copy()


def look_on(sheet: Sheet, by: str = "") -> None:
    """The user has changed how the sheet looks and typed nothing: have that
    in Sheet.before as well, beside what `sheet` has no rows or columns for."""
    left, looks = sheet.before, {col.name: _look(col) for col in sheet.columns}
    left.columns = [replace(col, **looks.get(col.name, {}))
                    for col in left.columns]
    if sheet.freeze_rows != min(left.freeze_rows, max(sheet.n_rows - 1, 0)):
        left.freeze_rows = sheet.freeze_rows
    for name in ("freeze_cols", "show_totals"):
        setattr(left, name, getattr(sheet, name))
    at = {name: i for i, name in enumerate(left.column_names())}
    came = found(of_the_input(sheet), left, by).came
    now, seen = set(came), {at[name] for name in looks if name in at}
    for name in ("notes", "styles"):
        setattr(left, name, {
            (r, c): value for (r, c), value in getattr(left, name).items()
            if r not in now or c not in seen} | {
            (came[r], at[sheet.columns[c].name]): value
            for (r, c), value in getattr(sheet, name).items()
            if c < sheet.n_cols and sheet.columns[c].name in at
            and came[r] is not None})
    left.hidden_rows = left.hidden_rows - now | {
        came[r] for r in sheet.hidden_rows if came[r] is not None}
    left.row_heights = {
        r: height for r, height in left.row_heights.items()
        if r not in now} | {came[r]: height for r, height
                            in sheet.row_heights.items()
                            if came[r] is not None}
    whole = Own(left, []).at(came)[0].groups
    if [(g.start, g.end) for g in sheet.groups] != [
            (g.start, g.end) for g in whole]:
        rows = between(came, sorted(set(range(left.n_rows)) - now))
        spot = {r: i for r, i in rows if r is not None}
        left.groups = clamp([Group(spot[g.start], spot[g.end], g.collapsed)
                             for g in sheet.groups
                             if None not in (spot[g.start], spot[g.end])]
                            + [g for g in left.groups if now.isdisjoint(
                                range(g.start, g.end + 1))], left.n_rows)


class _Cells:
    """``get_cell`` for one pass, and the shared value of each range."""

    __slots__ = ("values", "n_rows", "n_cols", "_ranges")

    def __init__(self, values, n_rows: int, n_cols: int) -> None:
        self.values = values
        self.n_rows, self.n_cols = n_rows, n_cols
        self._ranges: dict = {}

    def __call__(self, row: int, col: int):
        if not (0 <= row < self.n_rows and 0 <= col < self.n_cols):
            return FormulaError(
                ERR_REF, f"{cell_name(row, col)} is outside the table")
        return self.values[row][col]

    def range_value(self, rng) -> RangeValue:
        from .formula import clamp_range
        box = clamp_range(rng, (self.n_rows, self.n_cols))
        shared = self._ranges.get(box)
        if shared is None:
            if box is None:
                shared = RangeValue([], 1)
            else:
                r1, c1, r2, c2 = box
                values = self.values
                shared = RangeValue([values[r][c] for r in range(r1, r2 + 1)
                                     for c in range(c1, c2 + 1)],
                                    c2 - c1 + 1)
            shared.memo = {}
            self._ranges[box] = shared
        return shared


def evaluate_sheet(sheet: Sheet) -> EvalResult:
    """Every value of the sheet, from scratch."""
    return SheetEvaluator(sheet).result


def _error_text(value: FormulaError, stops: str = "") -> str:
    if value.code == ERR_REF and stops and not value.detail:
        return stops
    return f"{value.code} — {value.detail}" if value.detail else value.code


class SheetEvaluator:
    """A sheet's values, kept up to date as cells change.

    Built, it evaluates the whole sheet. :meth:`update` then takes the
    cells that have changed since and re-evaluates only the formulas that
    read them — directly, through a range, or through other formulas —
    so typing into one cell of a big table costs what depends on that
    cell, not the whole table. Anything that changes the sheet's shape,
    column names or types goes back to a full pass, as does a change too
    big to be worth tracing.
    """

    def __init__(self, sheet: Sheet) -> None:
        self.full(sheet)

    # ------------------------------------------------------------ state

    def _signature(self, sheet: Sheet):
        return (sheet.n_rows, sheet.n_cols,
                tuple((c.name, c.type) for c in sheet.columns),
                tuple(sorted(sheet.names.items())), sheet.stops)

    def _compile(self, sheet: Sheet, r: int, c: int) -> None:
        """Read cell (r, c) afresh: its literal value, or its formula and
        what that formula reads (registered so a change can find it)."""
        text = sheet.rows[r][c]
        key = (r, c)
        self._forget(key)
        self.wrong_dates.pop(key, None)
        if is_formula(text) and self._defined:
            from .names import expand_names
            text = expand_names(text, self._defined)
        if is_formula(text):
            try:
                ast = bind_column_refs(parse_formula_cached(text), r,
                                       self._names, self._n_rows)
            except FormulaSyntaxError as exc:
                self.values[r][c] = FormulaError(ERR_SYNTAX, str(exc))
                return
            self.asts[key] = ast
            cells, ranges = refs_and_ranges(ast, self._bounds)
            self._reads[key] = (cells, ranges)
            for ref in cells:
                self._cell_readers.setdefault(ref, set()).add(key)
            for box in ranges:
                self._box_readers.setdefault(box, set()).add(key)
        else:
            self.values[r][c] = literal_value(text, sheet.columns[c].type)

    def _forget(self, key) -> None:
        self.asts.pop(key, None)
        reads = self._reads.pop(key, None)
        if reads is None:
            return
        cells, ranges = reads
        for ref in cells:
            readers = self._cell_readers.get(ref)
            if readers is not None:
                readers.discard(key)
                if not readers:
                    del self._cell_readers[ref]
        for box in ranges:
            readers = self._box_readers.get(box)
            if readers is not None:
                readers.discard(key)
                if not readers:
                    del self._box_readers[box]

    def full(self, sheet: Sheet) -> EvalResult:
        n_rows, n_cols = sheet.n_rows, sheet.n_cols
        self._n_rows, self._bounds = n_rows, (n_rows, n_cols)
        self._names = sheet.column_names()
        self._defined = dict(sheet.names)
        self._sig = self._signature(sheet)
        self.values: list[list] = [[None] * n_cols for _ in range(n_rows)]
        self.asts: dict = {}
        self._reads: dict = {}
        self._cell_readers: dict = {}
        self._box_readers: dict = {}
        self._stuck: set = set()     # formula cells left in a cycle
        self.wrong_dates: dict = {}
        for r in range(n_rows):
            for c in range(n_cols):
                self._compile(sheet, r, c)
        self._run(list(self.asts))
        self.errors = {}
        for r in range(n_rows):
            for c in range(n_cols):
                value = self.values[r][c]
                if isinstance(value, FormulaError):
                    self.errors[(r, c)] = _error_text(value, sheet.stops)
        self.result = EvalResult(self.values, self.errors, self.wrong_dates)
        return self.result

    # ------------------------------------------------------- evaluating

    def _run(self, keys: list) -> None:
        """Evaluate the formula cells `keys`, in dependency order among
        themselves (the cells they read outside `keys` are final). A range
        is a node of its own ("range", box): it waits for the formula
        cells of `keys` inside it, and what reads it waits for it — so a
        column of SUMIF([Region], …) is n edges, not n². What is left when
        nothing more can go is a cycle.

        A cell outside `keys` that an earlier pass left stuck in a cycle
        is never final: whatever reads it (directly or through a range)
        stays stuck too, as it would in a pass over the whole sheet."""
        asts = self.asts
        wanted = set(keys)
        # (a stuck cell since typed over with a value is no longer stuck)
        stuck_outside = {key for key in self._stuck - wanted if key in asts}
        rows_by_col: dict[int, list[int]] = {}
        for r, c in sorted(wanted):
            rows_by_col.setdefault(c, []).append(r)
        dependents: dict = {key: [] for key in wanted}
        indegree: dict = {key: 0 for key in wanted}

        def range_node(box):
            node = ("range", box)
            if node not in indegree:
                dependents[node] = []
                indegree[node] = 0
                r1, c1, r2, c2 = box
                for c in range(c1, c2 + 1):
                    rows = rows_by_col.get(c)
                    if not rows:
                        continue
                    for r in rows[bisect_left(rows, r1):
                                  bisect_right(rows, r2)]:
                        dependents[(r, c)].append(node)
                        indegree[node] += 1
                if any(r1 <= r <= r2 and c1 <= c <= c2
                       for r, c in stuck_outside):
                    indegree[node] += 1      # waits for good
            return node

        for key in wanted:
            cells, ranges = self._reads[key]
            for ref in cells:
                if ref == key:
                    indegree[key] += 1   # self-reference: an immediate cycle
                elif ref in wanted:
                    dependents[ref].append(key)
                    indegree[key] += 1
                elif ref in stuck_outside:
                    indegree[key] += 1   # reads a cycle: waits for good
            for box in ranges:
                node = range_node(box)
                dependents[node].append(key)
                indegree[key] += 1

        values = self.values
        get_cell = _Cells(values, *self._bounds)
        queue = deque(key for key, count in indegree.items() if count == 0)
        done = set()
        while queue:
            key = queue.popleft()
            if key[0] != "range":
                done.add(key)
                self.wrong_dates.pop(key, None)
                try:
                    value = evaluate(asts[key], get_cell, self._bounds)
                except WrongOrder as wrong:
                    value = FormulaError(ERR_VALUE, str(wrong))
                    self.wrong_dates[key] = wrong.cell
                values[key[0]][key[1]] = value
            for dependent in dependents[key]:
                indegree[dependent] -= 1
                if indegree[dependent] == 0:
                    queue.append(dependent)
        left = wanted - done
        for key in left:
            self.wrong_dates.pop(key, None)
            values[key[0]][key[1]] = FormulaError(
                ERR_CYCLE, "circular reference")
        self._stuck = stuck_outside | left

    # ---------------------------------------------------------- auditing

    def is_formula(self, cell) -> bool:
        return tuple(cell) in self.asts

    def precedents(self, cell) -> tuple[list, list]:
        """What the formula in `cell` reads: (cells, ranges), ranges as
        (r1, c1, r2, c2) kept whole. Empty for a cell with no formula."""
        cells, ranges = self._reads.get(tuple(cell), ((), ()))
        return sorted(cells), sorted(ranges)

    def dependents(self, cell) -> list:
        """The formulas that read `cell`, by name or through a range."""
        return sorted(self._readers_of(tuple(cell)))

    # ---------------------------------------------------------- updates

    def _readers_of(self, cell) -> set:
        """The formulas that read `cell`: by name, or through a range."""
        found = set(self._cell_readers.get(cell, ()))
        r, c = cell
        for box, readers in self._box_readers.items():
            r1, c1, r2, c2 = box
            if r1 <= r <= r2 and c1 <= c <= c2:
                found |= readers
        return found

    def update(self, sheet: Sheet, cells) -> EvalResult:
        """Bring the values up to date after `cells` — (row, col) pairs —
        changed in `sheet`. Falls back to a full pass when the sheet's
        shape, names or types changed, or the change is too big to trace
        cheaply."""
        cells = {(int(r), int(c)) for r, c in cells}
        n_rows, n_cols = self._bounds
        if (self._signature(sheet) != self._sig
                or len(cells) > max(64, (n_rows * n_cols) // 20)
                or any(not (0 <= r < n_rows and 0 <= c < n_cols)
                       for r, c in cells)):
            return self.full(sheet)
        for r, c in cells:
            self._compile(sheet, r, c)
        # everything downstream of the changed cells
        dirty: set = set()
        frontier = list(cells)
        seen = set(cells)
        while frontier:
            cell = frontier.pop()
            if cell in self.asts:
                dirty.add(cell)
            for reader in self._readers_of(cell):
                if reader not in seen:
                    seen.add(reader)
                    frontier.append(reader)
        self._run(list(dirty))
        for cell in seen:
            r, c = cell
            value = self.values[r][c]
            if isinstance(value, FormulaError):
                self.errors[cell] = _error_text(value, sheet.stops)
            else:
                self.errors.pop(cell, None)
        self.result = EvalResult(self.values, self.errors, self.wrong_dates)
        return self.result
