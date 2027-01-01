"""Which row of a Table's input is which of the rows that were there when its
sheet was last edited.

`found` goes by the columns that name them: those the user has set under "Rows
are known by", or else the ones that flograph chose when the first thing was
typed (``Sheet.known``, naming.py). The same name is the same row, and nothing
else counts for it; what speaks against it is for the step to say.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Optional

from .. import amounts
from ..headings import find_all
from .naming import (CODE, COUNT, FIGURE, NUMBER, STATE, TEXT, TIME, WHOLE,
                     kinds_of, only_counts, says_time, staying)
from .schema import Sheet, normalize_date
from .values import LONG, format_number

_NUMBERS = frozenset(("number", "integer"))
GONE = "=#REF!"         # in each cell of a column that the input has no more

#: Why it isn't sure that a row is the one somebody typed beside (`found`):
#: another one has the same name, only the name is as it was, there is nothing
#: that names the rows, they aren't on record, or the columns that the user
#: has set aren't yet. Or it was another one until now, in a file from before
#: flograph chose a column.
TWICE, ONLY_NAME, NAMELESS, UNKNOWN, NOT_YET, BEFORE = range(6)


@dataclass
class Found:
    """Which row is which (`found`)."""
    #: for each row of the input the place of the stored row it is, or None
    #: for a new one
    came: list
    #: the columns that name each row
    names: list = field(default_factory=list)
    #: the same as flograph chose them, to be stored; none if nobody has
    #: typed anything yet, or for a file from before that goes by place
    known: list = field(default_factory=list)
    #: {row: why that isn't sure}
    unsure: dict = field(default_factory=dict)
    #: {a stored row that isn't there now: (a new one that may be the same
    #: under another name, the column that has the same in both)}, and is that
    #: a column of text which still names nearly all of the rows?
    like: dict = field(default_factory=dict)
    still: bool = False
    #: (column, what it had in all rows, what it has in all rows now): these
    #: are quite other rows
    other: tuple = ()
    #: {a stored row: others of the same name, kept while another column
    #: named the rows}, those first beside which somebody typed last
    twins: dict = field(default_factory=dict)
    #: is it a file from before, for which nobody has chosen a column yet?
    before: bool = False


def known_by(setting, names: list) -> list:
    """The columns chosen under "Rows are known by". None if one of them isn't
    among `names`: the step stops there, and a grid has to show something."""
    try:
        return find_all(SimpleNamespace(columns=names), setting)
    except ValueError:
        return []


def _pairs(base: Sheet, stored: Sheet) -> list:
    """The columns of the input that have their cells of then in the stored
    sheet, [(place there, place now)]: those of the same name, and those that
    only got another one."""
    from .engine import _same_places
    names, have = base.column_names(), stored.column_names()
    wired = set(stored.wired or have)
    was = [name for name in have if name in wired]
    at = {name: i for i, name in enumerate(names)}
    pairs = [(have.index(name), at[name]) for name in was if name in at]
    if stored.wired and len(was) == len(names) and _same_places(was, names):
        pairs += [(have.index(old), i)
                  for i, (old, new) in enumerate(zip(was, names))
                  if old not in at and new not in was]
    first = stored.rows[0] if stored.rows else [GONE] * len(have)
    return [pair for pair in pairs if first[pair[0]] != GONE]


def _plainly(cells: set, figures: bool, sides: list) -> dict:
    """{a cell: its number or date as they are written in here}, whichever way
    it is. ACME is Acme, and where one side has `figures` and the other text,
    0816 is 816, but not if that makes two cells of a side the same."""
    plain = {}
    for cell in cells:
        number = None if cell.isdigit() else amounts.cell(cell)
        plain[cell] = cell if cell.isdigit() else normalize_date(cell) or (
            cell if number is None or abs(number) >= LONG
            else format_number(number))
    for write in (str.casefold, _without_zeros)[:1 + figures]:
        other = {cell: write(said) for cell, said in plain.items()}
        if all(len({other[cell] for cell in side}) == len(side)
               for side in sides):
            plain = other
    return plain


def _without_zeros(said: str) -> str:
    return said.lstrip("0") or "0" if said.isdigit() else said


def _write_alike(sides: tuple, c: int, types: tuple) -> None:
    """Have the same number or date written the same way on both sides."""
    figures = [kind in _NUMBERS for kind in types]
    if all(figures):
        return
    cells = [{row[c] for row in side} for side in sides]
    plain = _plainly(set.union(*cells), any(figures), cells)
    for row in (row for side in sides for row in side):
        row[c] = plain[row[c]]


def _pair(was: list, now: list, came: list) -> None:
    """Give the rows left on either side to each other where they say the
    same, in their order. If one side has more of them, those that are still
    in their place come first."""
    taken, waiting = set(came), {}
    then = Counter(said for i, said in enumerate(was) if i not in taken)
    left = Counter(said for said, i in zip(now, came) if i is None)
    for r, (before, said) in enumerate(zip(was, now)):
        if before == said and came[r] is None and r not in taken \
                and then[said] != left[said]:
            came[r] = r
    taken.update(came)
    for i in range(len(was) - 1, -1, -1):
        if i not in taken:
            waiting.setdefault(was[i], []).append(i)
    for r, said in enumerate(now):
        if came[r] is None and waiting.get(said):
            came[r] = waiting[said].pop()


def stand(was: list, now: list) -> Optional[bool]:
    """Do the rows stand where they stood? They do if the columns that have
    the same in every row as before tell all rows apart. None if they don't,
    but have the same in every row for all that."""
    same = [k for k, (before, after) in enumerate(zip(zip(*was), zip(*now)))
            if all(map(str.__eq__, before, after)) and len({*before}) > 1
            and not only_counts(before)]
    if not same:
        return False
    return all(len({tuple([row[c] for c in same]) for row in side})
               == len(side) for side in (was, now)) or None


def _nameless(sides: tuple, sure: bool) -> tuple:
    """The rows if no column names them: one of which all cells are the same,
    and else the one in the same place."""
    whole = [[*map(tuple, side)] for side in sides]
    came: list = [None] * len(sides[1])
    if len({*whole[0]} & {*whole[1]}) == len(came):
        _pair(*whole, came)
        return came, [], []
    for r in range(min(map(len, sides))):
        came[r] = r
    return came, [], [], {} if sure else {
        r: NAMELESS for r, i in enumerate(came)
        if i is not None and whole[0][i] != whole[1][r]}


class _Match:
    """The rows as they `was` and as they are `now`, with the columns `key`
    that name them, which are `ours` if flograph chose them."""

    def __init__(self, names: list, types: list, sides: tuple, key: list,
                 ours: bool, full: list, away: list = ()) -> None:
        self.names, self.ours = names, ours
        self.was, self.now = sides
        self.full = full        # as they are now, with the new columns
        self.away = away        # Sheet.away
        self.kinds = kinds_of(names, types, [*zip(*self.was)])
        self.other = self._other(key) if ours else ()
        self.key = self._more(key) if ours else key

    def _alone(self) -> dict:
        """{column: the cell that all the rows had in it}, of those with text
        or codes, which say what the rows are about."""
        return {c: self.was[0][c] for c, kind in enumerate(self.kinds)
                if len(self.was) > 1 and self.was[0][c]
                and kind in (CODE, NUMBER, TEXT, TIME)
                and len({row[c] for row in self.was}) == 1}

    def _other(self, key: list) -> tuple:
        """The column that had one value in all rows and has another one in
        all of them now, as with the stock of another warehouse. A month is
        another one each time."""
        for c, then in self._alone().items():
            now = {row[c] for row in self.now}
            if len(now) == 1 and not now & {then, ""} and c not in key \
                    and self.kinds[c] != TIME \
                    and not says_time(self.names[c]):
                return c, then, *now
        return ()

    def _more(self, key: list) -> list:
        """The key, with one more column if a name stands twice now and that
        column, which had one value in all rows, tells those apart."""
        if self.other:
            return sorted([*key, self.other[0]])
        more = [] if self._single(key) else [
            c for c in self._alone() if c not in key
            and self._single([*key, c])]
        return sorted([*key, *more[:1]])

    @staticmethod
    def _said(row: list, key: list) -> tuple:
        return tuple([row[c] for c in key])

    def _single(self, key: list) -> bool:
        return all(len({self._said(row, key) for row in side}) == len(side)
                   for side in (self.was, self.now))

    def found(self) -> Found:
        came: list = [None] * len(self.now)
        whole = [[*map(tuple, side)] for side in (self.was, self.now)]
        named = [[self._said(row, self.key) for row in side]
                 for side in (self.was, self.now)]
        if not self.other:
            _pair(*whole, came)
            _pair(*named, came)
        out = Found(came, [self.names[c] for c in self.key])
        if self.other:
            out.other = self.names[self.other[0]], *self.other[1:]
            return out
        if not self.ours:
            self._put_twins(out, *named)
        self._doubt(out, whole, named)
        if self.ours:
            out.like = self._like(came)
            out.still = bool(out.like) and self._by_code()
        return out

    def _put_twins(self, out: Found, was: list, now: list) -> None:
        """A name that one row has now, and more had then: all of these are
        that row. What was typed last counts: beside one that hasn't been out
        of the grid since, or else the last one to go."""
        gone = {i: k for k, i in enumerate(self.away)}
        of: dict = {}
        for i, said in enumerate(was):
            of.setdefault(said, []).append(i)
        times = Counter(now)
        for r, said in enumerate(now):
            if any(said) and times[said] == 1 and len(of.get(said, ())) > 1:
                first, *others = sorted(of[said], reverse=True, key=lambda i:
                                        (gone.get(i, len(gone)), -i))
                out.came[r], out.twins[first] = first, others

    def _doubt(self, out: Found, whole: list, named: list) -> None:
        """What isn't sure: a name that others have as well, unless the rows
        are the same in all their cells."""
        then, now = map(Counter, named)
        all_then, all_now = map(Counter, whole)
        full = [*map(tuple, self.full)]
        full_now = Counter(full)
        rest = self._rest(out.came)
        for r, i in enumerate(out.came):
            if i is None:
                continue
            said, cells = named[1][r], whole[1][r]
            if any(said) and now[said] == 1 and not self.ours:
                continue
            if any(said) and now[said] == then[said] == 1:
                if rest and all(whole[0][i][c] != cells[c] for c in rest):
                    out.unsure[r] = ONLY_NAME
            elif whole[0][i] != cells or not (
                    all_then[cells] == all_now[cells] == full_now[full[r]]):
                out.unsure[r] = TWICE

    def _rest(self, came: list) -> list:
        """The columns that also say what a row is about, if its name can be
        that of another one too: one in words also names the next order, and
        a count from 1 whatever is in that place now. It takes two of them,
        and not only states such as "open", which change as well. Beside a
        count one will do if it has many values, or most rows have another
        one now. And beside a name one that looks like the number of something,
        if at least half of the rows still have theirs."""
        counts = [self._counts(c) for c in self.key]
        if not self.ours or not all(count or self.kinds[c] == TEXT
                                    for count, c in zip(counts, self.key)):
            return []
        rest = [c for c, kind in enumerate(self.kinds)
                if c not in self.key
                and kind in (CODE, NUMBER, TEXT, TIME, STATE)
                and len({row[c] for row in self.now}) > 1]
        if all(self.kinds[c] == STATE for c in rest):
            return []
        if len(rest) == 1:
            many = len({row[rest[0]] for row in self.now})
            same = [self.was[i][rest[0]] == row[rest[0]]
                    for i, row in zip(came, self.now) if i is not None]
            stays = 2 * sum(same) >= len(same)
            if any(counts):
                enough = not stays or 2 * many >= len(self.now) and many > 3
            else:
                enough = stays and many == len(self.now) \
                    and self.kinds[rest[0]] == NUMBER
            return rest if enough else []
        return rest

    def _counts(self, c: int) -> bool:
        """Does a column of the key only number the rows? It may do so in the
        input alone, as rows that are gone are still on record."""
        return self.kinds[c] == COUNT or not says_time(
            self.names[c]) and only_counts({row[c] for row in self.now})

    def _by_code(self) -> bool:
        return all(self.kinds[c] in (CODE, NUMBER, WHOLE, COUNT)
                   for c in self.key)

    def _still(self, gone: set, new: list, came: list) -> dict:
        """The same for rows named by a code, which may be that of the job a
        machine works on. It is if a column of text names the rows as well,
        and at least four in five of its names are still there, or half of
        them if none of the codes is. Two of them have to have another code
        now, or one if all the names are as they were."""
        now, stay = [*zip(*self.now)], {*came} - {None}
        for c, cells in enumerate(zip(*self.was)):
            if self.kinds[c] != TEXT or not (all(cells) and all(now[c])):
                continue
            then, here = {*cells}, {*now[c]}
            if len({cells[i] for i in stay}) < len(stay) \
                    or len(here) < len(now[c]) \
                    or 10 * len(then & here) < (8 if stay else 5) * len(then):
                continue
            at = {now[c][r]: r for r in new}
            like = {i: (at[cells[i]], self.names[c]) for i in gone
                    if cells[i] in at}
            if len(like) > 1 or like and then == here and len(then) > 1:
                return like
        return {}

    def _like(self, came: list) -> dict:
        """The rows that aren't there, but may be under another name: a new
        one has a cell in common with it that no other row has or had, and no
        figure below 1,000, which is so by chance. Nobody writes a number
        another way. And if all rows are of one customer now who was there
        before, those of the others are just out of sight."""
        shown = [c for c in self.key if len({row[c] for row in self.now}) == 1
                 and self.now[0][c] in {row[c] for row in self.was}]
        gone = {i for i in {*range(len(self.was))}.difference(came)
                if self._said(self.was[i], shown)
                == self._said(self.now[0], shown)}
        new = [r for r, i in enumerate(came) if i is None]
        out: dict = {}
        if not gone or not new:
            return out
        if self._by_code():
            return self._still(gone, new, came)
        for c, kind in enumerate(self.kinds):
            if [c] == self.key or kind in (0, COUNT, STATE):
                continue                # the third is the third each time
            then, now = (Counter(row[c] for row in side)
                         for side in (self.was, self.now))
            at = {self.now[r][c]: r for r in new}
            for i in gone:
                cell = self.was[i][c]
                small = kind in (WHOLE, FIGURE) and len(cell) < 4
                if cell in at and cell and not small \
                        and then[cell] == now[cell] == 1:
                    out.setdefault(i, (at[cell], self.names[c]))
        return out


def found(base: Sheet, stored: Sheet, by: str = "") -> Found:
    """Which stored row each row of the input is. `by` is what the user has
    set under "Rows are known by". One of which all cells are the same comes
    first, and then one of the same name."""
    n, m, pairs = base.n_rows, stored.n_rows, _pairs(base, stored)
    names = [base.columns[j].name for _, j in pairs]
    place = [r if r < m else None for r in range(n)]
    at = {stored.columns[i].name: name for (i, _), name in zip(pairs, names)}
    known = [at[name] for name in stored.known if name in at]
    known = known if len(known) == len(stored.known) else []
    asked = known_by(by, base.column_names())
    sides = [[row[i].strip() for i, _ in pairs] for row in stored.rows], [
        [row[j].strip() for _, j in pairs] for row in base.rows]
    if not any(map(any, sides[0])):
        if stored.wired and not pairs and not stored.unplugged:
            return Found([None] * n)            # quite another table
        return Found(place, asked, unsure=dict.fromkeys(
            range(min(n, m) if max(n, m) > 1 else 0), UNKNOWN))
    if sides[0] == sides[1] or not n:
        return Found(place, asked or known, known)
    types = [(stored.columns[i].type, base.columns[j].type) for i, j in pairs]
    late = not {*asked} <= {*names}
    key = [names.index(name) for name in (known if late else asked or known)]
    for c, kinds in enumerate(types):
        if kinds[0] != kinds[1] or c in key:
            _write_alike(sides, c, kinds)
    now_types = [kinds[1] for kinds in types]
    if not key and (still := stand(*sides)):
        return Found(place, asked)
    before = not key
    key = key or staying(names, now_types, *sides)
    if not key:
        # one row of figures is a total, whatever it says
        return Found(*_nameless(sides, still is None or n == m == 1
                                and _NUMBERS.issuperset(now_types)))
    out = _Match(names, now_types, sides, key, late or not asked,
                 base.rows, stored.away).found()
    out.known = known if asked and not late else out.names
    if late:
        out.unsure = {r: NOT_YET for r, i in enumerate(out.came)
                      if i is not None and sides[0][i] != sides[1][r]}
    elif before:
        out.before = True
        out.unsure |= {r: BEFORE for r, i in enumerate(out.came)
                       if i not in (None, place[r])}
    return out


def better(base: Sheet, stored: Sheet, names: list) -> list:
    """The columns for the user to choose that tell all rows apart, then and
    now, where those that name them (`names`) don't: a number or a code, or
    the same ones and one more, or quite others. A figure isn't named: it
    does so by chance."""
    pairs = _pairs(base, stored)
    cols = [base.columns[j] for _, j in pairs]
    heads, types = [col.name for col in cols], [col.type for col in cols]
    was = [[row[i] for i, _ in pairs] for row in stored.rows]
    now = [[row[j] for _, j in pairs] for row in base.rows]
    others = [k for k, name in enumerate(heads) if name not in names]
    key = staying(heads, types, was, now, others)
    kinds = kinds_of(heads, types, [[*map(str.strip, cells)]
                                    for cells in zip(*now)])
    alone = [] if any(kinds[k] > TIME for k in key) \
        else [heads[k] for k in key]
    if [kinds[k] for k in key] in ([CODE], [NUMBER], [WHOLE]):
        return alone
    at = {name: j for j, name in enumerate(base.column_names())}
    have = {col.name: i for i, col in enumerate(stored.columns)}
    named = [[*zip(*([row[place[name]].strip().casefold() for row in rows]
                     for name in names))]
             for place, rows in ((have, stored.rows), (at, base.rows))] \
        if names and {*names} <= have.keys() else []
    if not named or any(only_counts(cells) for cells in zip(*named[1])):
        return alone                    # a count from 1 makes nothing surer
    best: tuple = 0, None
    for k in sorted(others, key=kinds.__getitem__):
        sides = [{(*name, row[k].strip().casefold())
                  for name, row in zip(side, rows)}
                 for side, rows in zip(named, (was, now))]
        both = len(sides[0] & sides[1])
        if kinds[k] in (CODE, TEXT, NUMBER, WHOLE, TIME) and both > best[0] \
                and 2 * both >= min(len(was), len(now)) \
                and [*map(len, sides)] == [len(was), len(now)]:
            best = both, k
    return alone if best[1] is None else [
        name for name in at if name in (*names, heads[best[1]])]
