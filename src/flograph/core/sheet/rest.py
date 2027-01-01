"""What to store of an edit made while some of a Table's rows are out.

Behind a slicer, or once the input has lost a few rows, a grid shows fewer
rows than the stored sheet has, and hands in only those. The others stay in
the stored sheet, between the same rows as before, with what the user has
beside them. And what the edit left alone is stored as it was: a formula that
reads a row out of sight, for which the grid had #REF!, reads it again when
the row is back.
"""
from __future__ import annotations

from functools import cached_property
from typing import Iterable, Iterator, Optional

from .engine import _followed, _merged, _users, merge_linked_sheet
from .naming import choose
from .rows import (Filled, Own, _references, _well_formed, _writer, between,
                   masked, of_the_input, put_together)
from .same_rows import ONLY_NAME, TWICE, Found, _pairs, found, stand
from .schema import Sheet


def chosen(data: Sheet, stored: Sheet) -> list:
    """The columns that name the input's rows, for the first thing typed
    beside one: by all rows that are on record, also those that a slicer
    hides now. If they are on record with other cells and stand where they
    stood, it is only one that has the same in every row: the machine, and
    not the job it works on."""
    stored = stored.before or stored
    data = data.copy()
    data.give_back()
    given = of_the_input(data)
    rows, names = list(given.rows), given.column_names()
    among = [*range(len(names))]
    if len(_pairs(given, stored)) == given.n_cols:
        was = [*_cells_of([*range(stored.n_rows)], given, stored).values()]
        sides = [[[*map(str.strip, row)] for row in side]
                 for side in (was, rows)]
        if stand(*sides):
            among = [c for c, cells in enumerate(zip(*map(zip, *sides)))
                     if all(before == now for before, now in cells)]
        out = {*range(stored.n_rows)}.difference(found(given, stored).came)
        rows += [was[i] for i in sorted(out) if any(was[i])]
    return [names[c] for c in choose(
        names, [col.type for col in given.columns], rows, among)]


def settles(data: Sheet, stored: Sheet, by: str = "") -> bool:
    """Is one of the rows in which the same was typed again (Sheet.again) one
    of which it isn't sure that it is the right one?"""
    match = found(of_the_input(data), stored.before or stored, by)
    return any(r in match.unsure or r < len(match.came)
               and match.came[r] in match.twins for r, _ in data.again)


def without_edits(data: Sheet, stored: Sheet, by: str = "") -> Sheet:
    """What the grid showed before the edits in `data`: the input's rows as
    `data` has them, merged with the stored sheet."""
    data = data.copy()
    data.give_back()
    return merge_linked_sheet(of_the_input(data), stored, by)


def with_the_rest(data: Sheet, stored: Sheet, by: str = "") -> Sheet:
    """The sheet to store in place of `stored`: `data`, as a grid hands it in,
    and the rows that the grid didn't have. Merged with the input again, it
    gives `data`."""
    stored = stored.before or stored
    given = of_the_input(data)
    match = found(given, stored, by)
    came, own = match.came, _users(stored, given.column_names())
    if came == list(range(stored.n_rows)) and not match.unsure:
        return data
    stored = _of_two(data, stored, own, match)
    mine = Own(stored, own)
    laid, moved = mine.at(came)
    gone = {*came}
    twins = {k for others in match.twins.values() for k in others}
    out = [i for i, row in enumerate(stored.rows) if i not in gone and (
        i not in twins and any(map(str.strip, row)) or mine.has(i))]
    if not (out or match.unsure or moved.stops or moved.covered):
        return data
    edit = _Edit(data, _merged(given, laid, stored), mine, came)
    edit.key = [c for c, col in enumerate(given.columns)
                if not match.names or col.name in match.names]
    edit.doubted, sure = _doubted(edit, match, _pairs(given, stored))
    out = [i for i in out if i not in sure]
    result, order = _whole(out, given, stored, edit, moved)
    typed, since = edit.typed_in(), {i: k for k, i in enumerate(stored.away)}
    result.away = sorted(
        (spot for spot, (r, i) in enumerate(order)
         if (r is None or i in since and r not in typed) and mine.typed(i)),
        key=lambda spot: since.get(order[spot][1], len(since)))
    unsure = _as_unsure(result, order, edit, match)
    # rather no remark any more than a value that goes to another row
    return unsure if unsure is result or _shown(given, unsure, by) \
        == _shown(given, result, by) else result


def _shown(given: Sheet, stored: Sheet, by: str) -> list:
    return merge_linked_sheet(given, stored, by).rows


def _of_two(data: Sheet, stored: Sheet, own: list, match: Found) -> Sheet:
    """The stored sheet with rows that were kept twice put together, and
    without the second value of a cell that has been typed in now."""
    stored, twice = put_together(stored, own, match.twins)
    at = {name: c for c, name in enumerate(data.column_names())}
    now = {i: r for r, i in enumerate(match.came)}
    for (i, c), others in twice.items():
        name = stored.columns[c].name
        if name not in at or (now[i], name) in data.again \
                or data.rows[now[i]][at[name]] != stored.rows[i][c]:
            for k in others:
                stored.rows[k][c] = ""
    return stored


def _whole(out: list, given: Sheet, stored: Sheet, edit: "_Edit", moved
           ) -> tuple[Sheet, list]:
    """The edited sheet with the stored rows that are `out`, or with those of
    them that are needed, and what stands where in it."""
    came, mine = edit.came, edit.mine
    if not (out or moved.stops or moved.covered):
        return edit.data, [*enumerate(came)]
    if None in came and not moved.covered and None not in edit.filled.values():
        # The input has other rows by now, so those it lost may never be back:
        # keep the ones with something beside them, or it all adds up. A list
        # in the first rows needs those, and one more.
        most = max(mine.fixed.values(), default=-1)
        few = [i for i in out if i <= most or mine.has(i)
               or i in edit.doubted]
        *result, sound = _put_back(few, given, stored, edit)
        if len(few) == len(out) or sound and edit.fills_the_same(result[0]):
            return result
    return _put_back(out, given, stored, edit)[:2]


def _doubted(edit: "_Edit", match: Found, pairs: list) -> tuple[set, set]:
    """The stored rows that stay as unsure as they were, for an edit settles
    nothing but the row that it was made in; and those that said the same,
    without which they would look sure. Then the ones like a row that was
    settled, which have nothing beside them and so are needed no more."""
    typed = edit.typed_in()
    rows = [tuple([row[was].strip() for was, _ in pairs])
            for row in edit.mine.sheet.rows]
    settled = {match.came[r] for r in typed}
    unsure = {match.came[r] for r, why in match.unsure.items()
              if why in (TWICE, ONLY_NAME)}
    open_ = {i for i in unsure - settled if edit.mine.has(i)}
    said = {rows[i] for i in open_}
    done = {rows[i] for i in unsure & settled} - said
    return {i for i, row in enumerate(rows)
            if i in open_ or row in said and i not in settled}, {
        i for i, row in enumerate(rows)
        if row in done and not edit.mine.has(i)}


def _as_unsure(result: Sheet, order: list, edit: "_Edit", match: Found
               ) -> Sheet:
    """What the edit has left as unsure as it was: a row that is doubted stays
    on record with the cells it had. A new row that may be a lost one under
    another name doesn't get on record yet, or the next run would take it for
    known."""
    typed, stored = edit.typed_in(), edit.mine.sheet
    unsure = {spot: i for spot, (_, i) in enumerate(order)
              if i in edit.doubted}
    if unsure:
        given = of_the_input(edit.data)
        at = {name: c for c, name in enumerate(result.column_names())}
        result = result.copy()
        for was, now in _pairs(given, stored):
            for spot, i in unsure.items():
                result.rows[spot][at[given.columns[now].name]] = \
                    stored.rows[i][was]
    new = {r for i, (r, _) in match.like.items() if edit.mine.typed(i)}
    if new - typed:
        whole = Own(result, [*edit.own.columns])
        laid, moved = whole.at([spot for spot, (r, _) in enumerate(order)
                                if r not in new - typed or whole.has(spot)])
        if edit.fills_the_same(laid) and not (moved.stops or moved.covered):
            return laid
    return result


def _put_back(out: list, given: Sheet, stored: Sheet, edit: "_Edit"
              ) -> tuple[Sheet, list, bool]:
    """The edited sheet with the stored rows `out`, which the grid didn't
    have, in the first order that suits the formulas and the values typed
    over one. If none does, one that suits the formulas, or else the last.
    Then that order, and whether it suits the formulas."""
    cells = _cells_of(out, given, stored)
    names = [tuple([row[c].strip() for c in edit.key]) for row in given.rows]
    hidden = {i: tuple([cells[i][c].strip() for c in edit.key]) for i in out}
    result, sound = (given, []), False
    for order in _orders(edit.came, out, edit, names, hidden):
        rows, places = [i for _, i in order], [r for r, _ in order]
        laid, moved = edit.mine.at(rows, seen=places)
        if moved.stops:             # it may be what the edit has put right
            moved = edit.others.at(rows, seen=places)[1]
        whole = _merged(Sheet(given.columns, [
            cells[i] if r is None else given.rows[r] for r, i in order]),
            laid, stored)
        tried, broken = edit.over(whole, order)
        good = not (broken or moved.stops)
        if good or not sound:
            result, sound = (tried, order), good
        if good and not moved.covered:
            break
    return *result, sound


def _orders(came: list, out: list, edit: "_Edit", names: list, hidden: dict
            ) -> Iterator[list]:
    """The orders to try for the rows there are and those that are `out`, as
    [(place in the grid, place in the stored sheet)], for each formula to read
    the rows it is to read: as the rows stand now, or as they stood, with the
    new ones that no range has below them. And with the rows of each range
    together, for one typed over two that have others between."""
    there = {*names}

    def late(row: tuple) -> bool:
        # of the same name, the row in sight comes first: `found` goes by that
        return row[0] is None and hidden[row[1]] in there

    order = sorted(between(came, out), key=late)
    if edit.by_the_ends():
        yield _ends_in_sight(order, names, hidden)
    yield order
    first = [*enumerate(came), *((None, i) for i in out)]
    at = {i: (r, i) for r, i in first if i is not None}
    ranges = [{first[r] for r in span if r < len(came)}
              for span in edit.own.spans]
    for span in edit.others.spans:
        rows = {at[i] for i in span if i in at}
        seen = [r for r, _ in rows if r is not None]
        new = first[min(seen):max(seen)] if seen else []
        if all(i is None or i in span for _, i in new):
            rows |= {*new}
        ranges.append(rows)
    inside = set().union(*ranges)
    yield sorted(_as_they_stood(came, out), key=lambda row: (
        late(row), row[1] is None and row not in inside))
    yield sorted(_gathered(first, ranges), key=late)


def _ends_in_sight(order: list, names: list, hidden: dict) -> list:
    """The rows that are out between the first and the last one in sight, for
    a "$" on these means whichever is first or last. Only one that has the
    name of the last comes after it."""
    ends = {len(names) - 1: 2, 0: 0}    # the grid's last row and its first
    return sorted(order, key=lambda row: (3 if hidden[row[1]] == names[-1]
                                          else 1) if row[0] is None
                  else ends.get(row[0], 1))


def _gathered(order: list, ranges: list) -> list:
    """The rows with those of each range next to each other. If that can't be
    for all the ranges, the first ones come first."""
    at = {row: k for k, row in enumerate(order)}
    reads, taken = {row: [] for row in order}, []
    for rows in filter(None, ranges):
        if all(len(reads[row]) < 100 for row in rows):  # more take too long
            for row in rows:
                reads[row].append(len(taken))
            taken.append(rows)
    groups, seen = [], set()
    for start in range(len(taken)):
        pieces, queue = [], [start]     # and the ones that overlap it
        for k in queue:
            cut = _cut(pieces, taken[k]) if k not in seen else None
            seen.add(k)
            if cut:
                pieces = cut
                queue += sorted(j for j in {
                    j for row in taken[k] for j in reads[row]} - seen
                    if not (taken[j] <= taken[k] or taken[k] <= taken[j]))
        if pieces:                      # its rows the way round they are now
            now = [min(map(at.get, piece)) for piece in pieces
                   if piece <= taken[start]]
            groups.append(pieces if now[0] <= now[-1] else pieces[::-1])

    def laid(rows: Iterable) -> list:
        run, done = [], set()
        for row in sorted(rows, key=at.get):
            if row not in done:
                run += beside[row]
                done.update(beside[row])
        return run

    beside = {row: [row] for row in order}
    for pieces in sorted(groups, key=lambda group: sum(map(len, group))):
        run = [row for piece in pieces for row in laid(piece)]
        beside.update(dict.fromkeys(run, run))
    return laid(order)


def _cut(pieces: list, rows: set) -> Optional[list]:
    """The pieces that some ranges cut each other into, in the order that has
    each range in one stretch, with one range more that overlaps them. None if
    there is no such order."""
    new = rows.difference(*pieces)
    for way in (pieces, pieces[::-1]) if pieces else ():
        hit = [k for k, piece in enumerate(way) if not piece.isdisjoint(rows)]
        a, b = hit[0], hit[-1]
        if not all(piece <= rows for piece in way[a + 1:b]) or new and not (
                b == len(way) - 1 and (a == b or way[b] <= rows)):
            continue
        ends = [way[b] & rows, way[b] - rows] if a < b else []
        return [*filter(None, [
            *way[:a], way[a] - rows, way[a] & rows, *way[a + 1:b], *ends,
            *way[b + 1:], new])]
    return None if pieces else [rows]


def _as_they_stood(came: list, out: list) -> list:
    """Like `between`, with the rows in the order of the stored sheet and the
    new ones each behind the one it stands behind now."""
    now = {i: r for r, i in enumerate(came) if i is not None}
    kept = sorted({*now, *out})
    return [(r, None if k is None else kept[k]) for k, r in between(
        [now.get(i) for i in kept],
        [r for r, i in enumerate(came) if i is None])]


def _cells_of(out: list, given: Sheet, stored: Sheet) -> dict:
    """{a row that isn't in sight: its cells in the input's columns}"""
    at = {now: was for was, now in _pairs(given, stored)}
    return {i: [stored.rows[i][at[c]] if c in at else ""
                for c in range(given.n_cols)] for i in out}


class _Edit:
    """The edits in `data`, a grid that showed `shown` before them: the rows
    that `came` of the stored sheet, whose columns of the user are `mine`."""

    def __init__(self, data: Sheet, shown: Sheet, mine: Own,
                 came: list) -> None:
        self.data, self.shown, self.mine, self.came = data, shown, mine, came
        names, had = mine.sheet.column_names(), shown.column_names()
        #: {name of a column: a row with the formula that is filled down}
        self.filled = {names[c]: column.shown_in(came)
                       for c, column in mine.columns.items() if column.fill}
        self.at = _placed(data.column_names(), had)
        self.now = {was: c for c, was in self.at.items()}
        same = self.now == {i: i for i in range(len(had))}
        self.letters = {} if same else {
            i: self.now.get(i) for i in range(len(had))}
        self.seen = {c: self._seen(self._column(shown, was),
                                   self.filled.get(had[was]))
                     for c, was in self.at.items()}
        self.own = Own(data, _users(data, of_the_input(data).column_names()))
        self.fixed = {c for c in self.own.columns
                      if c in self.at
                      and had[self.at[c]] in {names[k] for k in mine.fixed}}
        blank = {names[k] for k, column in mine.columns.items()
                 if not any(map(str.strip, column.texts))}
        self.fixed |= {c for c in self.own.totals if c not in self.at
                       or had[self.at[c]] in blank}
        for c, column in self.own.columns.items():
            if c in self.at or data.n_rows == 1:
                self.own.columns[c] = Filled(
                    column.texts, self._fill(c) if c in self.at else None)

    def _column(self, sheet: Sheet, was: int) -> list:
        """A column's cells, with the letters that `data` has by now."""
        return _followed([row[was] for row in sheet.rows], self.letters)

    @staticmethod
    def _seen(texts: list, row: Optional[int]) -> Filled:
        return Filled(texts, None if row is None
                      else masked(texts[row], row + 1))

    def _fill(self, c: int) -> Optional[str]:
        """The formula that is filled down in a column by now: another one
        only if each row in sight that had the old one has it, and not where
        somebody typed in a single row. The first one only if several rows
        got it now and it reads from row to row, as a balance does, which
        has to go through all of them."""
        seen, column = self.seen[c], self.own.columns[c]
        if not seen.fill:
            return column.fill if (column.first or column.last) \
                and column.texts != seen.texts \
                and column.shapes.count(column.fill) > 1 else None
        now = [shape for shape, was in zip(column.shapes, seen.shapes)
               if was and was == seen.fill]
        return now[0] if len(now) > 1 and len(set(now)) == 1 else seen.fill

    def _refilled(self, c: int) -> bool:
        """Has the column got another formula, filled down?"""
        return c in self.own.columns and self.own.columns[c].fill not in (
            None, self.seen[c].fill)

    def fills_the_same(self, result: Sheet) -> bool:
        """Does each column still have a formula filled down in `result`, if
        it has one?"""
        return all((Filled([row[c] for row in result.rows]).fill is None)
                   == (column.fill is None)
                   for c, column in self.own.columns.items())

    def by_the_ends(self) -> bool:
        """Has the edit put a formula into several rows that reads the first
        one or the last one by a "$"?"""
        new: dict = {}
        for c, column in self.own.columns.items():
            for r, shape in enumerate(column.shapes):
                if shape and self._typed(c, r):
                    new.setdefault((c, shape), []).append(column.texts[r])
        return any(self.own.an_end(ends) for texts in new.values()
                   if len(texts) > 1
                   for _, ends in _references(_well_formed(texts[0]) or ()))

    def _typed(self, c: int, r: int) -> bool:
        return self.own.columns[c].texts[r] != (
            self.seen[c].texts[r] if c in self.seen else "")

    def typed_in(self) -> set:
        """The rows of the grid in which the edit has changed a cell, or the
        same was typed again."""
        return {r for c in self.own.columns for r in range(self.data.n_rows)
                if self._typed(c, r)} | {r for r, _ in self.data.again}

    @cached_property
    def others(self) -> Own:
        """`mine` without the formulas and names that the edit has replaced
        or taken out."""
        mine, had = self.mine, self.shown.column_names()
        sheet, now = mine.sheet.copy(), {had[was]: c
                                         for c, was in self.at.items()}
        for k, column in mine.columns.items():
            c = now.get(sheet.columns[k].name)
            typed = set() if c is None else {
                i for i, row, text in zip(self.came, self.data.rows,
                                          self.seen[c].texts)
                if row[c] != text}
            if c is not None and self._refilled(c) and column.fill:
                typed |= {i for i, shape in enumerate(column.shapes)
                          if shape == column.fill}
            for i, row in enumerate(sheet.rows):
                if c is None or i in typed:
                    row[k] = ""
        sheet.names = {name: target for name, target in sheet.names.items()
                       if self.data.names.get(name) == self._target(
                           self.shown.names[name])}
        out = Own(sheet, [*mine.columns])
        out.fixed = mine.fixed
        out.columns = {k: Filled(column.texts, mine.columns[k].fill)
                       for k, column in out.columns.items()}
        return out

    def over(self, whole: Sheet, order: list) -> tuple[Sheet, str]:
        """`whole`, which has all the rows, with the edits made in it, and why
        a formula in them can't be kept so. A rate or a list goes by place if
        it would stay where it is in the sheet that comes out."""
        old = {c: self._column(whole, was) for c, was in self.at.items()}
        fixed = self.fixed
        while True:
            result, broken = self._over(whole, order, old, fixed)
            stay = fixed and fixed & {
                *Own(result, [*self.own.columns]).fixed,
                *(c for c in fixed if not any(
                    row[c].strip() for row in result.rows))}
            if stay == fixed:
                return result, broken
            fixed = stay

    def _over(self, whole: Sheet, order: list, old: dict, fixed: set
              ) -> tuple[Sheet, str]:
        data, n = self.data, self.data.n_rows
        self.own.fixed = dict.fromkeys(fixed, 0)
        spots = {r: spot for spot, (r, _) in enumerate(order) if r is not None}
        out = {*range(len(order))} - {*spots.values()}
        texts = [[row[c] for row in data.rows] for c in range(data.n_cols)]
        changed = {c for c in range(data.n_cols) if c not in self.at
                   or texts[c] != self.seen[c].texts or self._refilled(c)}
        filled = {c: Filled(old[c]) for c in changed if c in self.at}
        for c in filled.keys() & self.own.columns.keys():
            if not self._refilled(c):   # its first cells, if out of sight
                column = self.own.columns[c]
                column.first = min(n, filled[c].first)
                column.last = min(n, filled[c].last)
        rows = [r for r, _ in order]
        result, moved = self.own.at(rows, changed, rows)
        for c in self.at:
            cells = old[c]
            if c in changed and c in fixed:
                cells = [*(row[c] for row in result.rows[:n]), *cells[n:]]
            elif c in changed:
                cells = self._cells(
                    c, filled[c], [row[c] for row in result.rows], spots)
            for row, cell in zip(result.rows, cells):
                row[c] = cell
        for marks in ("notes", "styles"):
            getattr(result, marks).update({
                (spot, self.now[was]): value
                for (spot, was), value in getattr(whole, marks).items()
                if was in self.now and (
                    spot >= n if self.now[was] in fixed else spot in out)})
        self._dress(result, whole, out)
        return result, moved.stops

    def _cells(self, c: int, old: Filled, new: list, spots: dict) -> list:
        """A column of all the rows: the `new` cells for what the edit made
        another, also in the rows out of sight if it is what's filled down."""
        column, seen, cells = self.own.columns[c], self.seen[c], old.texts
        cells = list(cells) if not self._refilled(c) else [
            now if (shape == old.fill if seen.fill else not cell.strip())
            else cell for now, shape, cell in zip(new, old.shapes, cells)]
        n = len(column.texts)
        for r, text in enumerate(column.texts):
            if text != seen.texts[r]:
                spot = r if r < column.first else len(cells) - n + r \
                    if n - r <= column.last else spots[r]
                shape = column.shapes[r]
                back = old.fill and shape and shape == column.fill \
                    == seen.fill and not old.stays(spot)
                cells[spot] = _writer(old.fill)(spot + 1) if back \
                    else new[spot]
        return cells

    def _dress(self, result: Sheet, whole: Sheet, out: set) -> None:
        """What goes by the whole row, or by a name: as in `whole` for the
        rows that are `out`, and for all where the edit left it alone."""
        data, shown, n = self.data, self.shown, self.data.n_rows
        result.row_heights |= {spot: height for spot, height
                               in whole.row_heights.items() if spot in out}
        hidden = shown.hidden_rows if len(shown.hidden_rows) < n else set()
        result.hidden_rows = whole.hidden_rows if data.hidden_rows == hidden \
            else result.hidden_rows | (whole.hidden_rows & out)
        was, now = ([(group.start, group.end) for group in sheet.groups]
                    for sheet in (shown, data))
        result.groups = whole.groups if now == was else sorted(
            result.groups + [group for group in whole.groups if out.issuperset(
                range(group.start, group.end + 1))],
            key=lambda group: (group.start, -group.end))
        if data.freeze_rows == min(shown.freeze_rows, max(n - 1, 0)):
            result.freeze_rows = shown.freeze_rows
        for name, target in shown.names.items():
            if data.names.get(name) == self._target(target):
                result.names[name] = self._target(whole.names[name])

    def _target(self, target: str) -> str:
        return _followed(["=" + target], self.letters)[0][1:]


def _placed(names: list, had: list) -> dict:
    """{place of a column: the place it had}, for the ones that are not new.
    One that only got another name stands where it stood."""
    at = {name: i for i, name in enumerate(had)}
    out = {c: at[name] for c, name in enumerate(names) if name in at}
    if len(names) == len(had):
        out |= {c: c for c, (name, old) in enumerate(zip(names, had))
                if name not in at and old not in names}
    return out
