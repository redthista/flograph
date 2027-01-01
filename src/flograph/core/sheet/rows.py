"""What somebody typed beside the rows of a Table's input, and how it goes
with them.

A stored sheet has the input's cells as they were when it was last edited
(``Sheet.wired`` names those columns). By now the input may have other rows,
or the same ones in another order: same_rows.py tells which row is which. By
that `Own.at` lays out all that goes by row anew: values, formulas with the
rows they read, notes, colours, heights, hidden and grouped rows.

The grid and the step's run both come here through engine.merge_linked_sheet,
so what one shows is what the other sends on. What stands beside a row that
the input doesn't have now stays in the stored sheet until the row is back:
rest.py sees to that when a grid hands in an edit.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import cached_property
from itertools import accumulate
from typing import Callable, Collection, Optional

from .. import amounts
from ..losses import mark
from .formula import _well_formed, ref_text
from .outline import Group, clamp
from .same_rows import _NUMBERS, GONE, ONLY_NAME, TWICE, Found, better, found
from .schema import Sheet, _any_formula, is_formula

_CELL = re.compile(r"\"[^\"]*\"|\[[^\]]*\]"
                   r"|(?<![\w.$])(\$?[A-Za-z]{1,3})(\d+)(?![\w(.])")
_OFFSET = re.compile("\0(-?\\d+)\0")
_LOOK_UP = frozenset(("vlookup", "hlookup", "xlookup", "match", "index"))
#: What a single cell beside a total says if it is its label, and no note.
_LABEL = re.compile(
    r".*:|(?:.*\W)?(?:(?:sub)?totals?|sum|average|mean|count|largest|smallest"
    r"|highest|lowest|max(?:imum)?|min(?:imum)?|summe|gesamt|insgesamt|anzahl"
    r"|durchschnitt|mittelwert|somme|moyenne|suma|media|promedio|somma|totale"
    r"|totaal|gemiddelde)(?:\W.*)?", re.I | re.S)


def masked(src: str, row: int) -> str:
    """The formula with how far off a row is, in place of its number, so that
    one filled down is the same text in every row."""
    return _CELL.sub(lambda m: m[0] if m[1] is None
                     else f"{m[1]}\0{int(m[2]) - row}\0", src)


def unmasked(shape: str, row: int) -> str:
    return _OFFSET.sub(lambda m: str(int(m[1]) + row), shape)


# ------------------------------------------------- what goes with the rows

@dataclass
class Moved:
    """What the merge with the input has to say of the user's rows."""
    #: the columns that name the rows, and some that would tell apart those
    #: of which one name stands more than once
    names: list = field(default_factory=list)
    better: list = field(default_factory=list)
    #: {column: how many values in it are for rows that aren't there now},
    #: and one of them, with what its row is called
    absent: dict = field(default_factory=dict)
    such: tuple = ()
    #: one of those rows, a new one that it may be, the column that has the
    #: same in both, and what (Found.like, and is that the one that names the
    #: rows, Found.still); or why it is none of them (Found.other)
    like: tuple = ()
    still: bool = False
    other: tuple = ()
    #: {why it isn't sure which row one is (`found`): how many of those have
    #: something of the user's, and what the first is called}
    unsure: dict = field(default_factory=dict)
    #: are these columns new for it, in a file from before, which went by the
    #: place of the rows so far, or as the input has `lost` the ones before?
    before: bool = False
    lost: list = field(default_factory=list)
    #: a cell that has two values, of a row that was kept twice:
    #: (column, the one that counts, the other one, row, was it typed last?)
    twice: tuple = ()
    #: a value whose row is the first one now, or the last, where its column
    #: has a cell of its own: (column, value, row)
    covered: tuple = ()
    #: totals at the top that are more than there are rows: (column, how many
    #: they are, how many rows there are)
    cut: tuple = ()
    #: why the formulas can't be worked out, with the cells in it marked
    stops: str = ""


def _writer(shape: str) -> Callable[[int], str]:
    """What writes a masked formula out for a row, counted from 1."""
    parts = _OFFSET.split(shape.replace("%", "%%"))
    form, offs = "%d".join(parts[::2]), [int(off) for off in parts[1::2]]
    return lambda row: form % tuple([row + off for off in offs])


class Filled:
    """A column of the user's: its cells, and the formula that is filled down
    in it, masked, if there is one. Its first cells and its last ones stay
    where they are if that formula reads the rows above or below its own: a
    running balance starts in the first row, whichever that is. Which one it
    is can be given, for a grid that shows only a few of the rows."""

    def __init__(self, texts: list, fill: object = ...) -> None:
        self.texts, self.shapes = texts, []
        shape, write = None, None
        if not _any_formula(texts):
            self.shapes = [None] * len(texts)
        for row, src in enumerate(texts if not self.shapes else (), 1):
            if not is_formula(src):
                self.shapes.append(None)
                continue
            if write is None or write(row) != src:
                shape = masked(src, row)
                write = _writer(shape)
            self.shapes.append(shape)
        if fill is ...:
            fill = self._filled_down()
        self.fill = fill if fill in self.shapes else None
        self.first, self.last = self._ends(self.fill)

    def _ends(self, shape: Optional[str]) -> tuple[int, int]:
        """How many cells at the top and at the end can't have it: they have
        no rows above or below them for it to read."""
        offs = [0, *map(int, _OFFSET.findall(shape or ""))]
        n = len(self.texts)
        return min(n, -min(offs)), min(n, max(offs))

    def _filled_down(self) -> Optional[str]:
        """The formula that a new row gets too: more than half of the rows
        have it, not counting those with a value typed in. One that reads the
        rows above or below its own has to be in all of them, or it is a
        subtotal, and goes with the rows it reads."""
        n, filled = len(self.texts), all(map(str.strip, self.texts))
        for shape, _ in Counter(filter(None, self.shapes)).most_common(2):
            first, last = self._ends(shape)
            rows = range(first, n - last)
            count = sum(self.shapes[i] == shape for i in rows)
            blank = sum(not self.texts[i].strip() for i in rows)
            others = sum(self.shapes[i] is not None for i in rows)
            if (count > 1 or count and filled and len(rows) == 1 and n < 3) \
                    and 2 * count > blank + others \
                    and not (blank and first + last):
                return shape
        return None

    def stays(self, i: int) -> bool:
        return i < self.first or i >= len(self.texts) - self.last

    def shown_in(self, came: list) -> Optional[int]:
        """A row with the formula that is filled down, once the rows are
        `came` (Own.at)."""
        return next((r for r in range(self.first, len(came) - self.last)
                     if came[r] is None or self.shapes[came[r]] == self.fill
                     or self.stays(came[r])), None) if self.fill else None

    def of_the_row(self, i: int) -> bool:
        """Was something typed for that row alone?"""
        return bool(self.texts[i].strip()) and not self.stays(i) and (
            self.fill is None or self.shapes[i] != self.fill)


def _references(tokens: list) -> list:
    """[(the place among the tokens, its one or two ends)] of each one."""
    out, at = [], 0
    while at < len(tokens):
        kinds = [token.kind for token in tokens[at:at + 3]]
        two = kinds == ["ref", "colon", "ref"]
        if kinds[0] == "ref":
            out.append((at, tokens[at:at + 3:2] if two else [tokens[at]]))
        at += 3 if two else 1
    return out


def _read_on(src: str, place: Callable) -> str:
    """A formula with the rows in each of its references as `place(ends)`
    gives them, or #REF! for None."""
    tokens = _well_formed(src)
    if tokens is None:
        return src
    out, done, changed = [], 0, False
    for at, ends in _references(tokens):
        rows = place(ends)
        changed = changed or rows != [end.row for end in ends]
        out += [token.text for token in tokens[done:at]]
        out.append("#REF!" if rows is None else ":".join(
            ref_text(row, end.col, end.row_abs, end.col_abs)
            for row, end in zip(rows, ends)))
        done = at + 2 * len(ends) - 1
    return "=" + "".join(out + [token.text for token in tokens[done:]]) \
        if changed else src


def _looked_up(tokens: list) -> list:
    """For each token the lookup that it is an argument of, by the place of
    the outermost one's name, or None."""
    out, inside = [], []
    for at, token in enumerate(tokens):
        if token.kind == "rp" and inside:
            inside.pop()
        out.append(next(filter(None, inside), None)
                   if inside and inside[-1] else None)
        if token.kind == "lp":
            inside.append(at if at and tokens[at - 1].kind == "ident"
                          and tokens[at - 1].text.casefold() in _LOOK_UP
                          else None)
    return out


def _box(ends: list) -> tuple[range, range]:
    """The columns and the rows of a reference."""
    return tuple(range(min(at), max(at) + 1) for at in (
        [end.col for end in ends], [end.row for end in ends]))


def _within(spans: list, n: int) -> set:
    """All the rows in these ranges, each looked at once."""
    out: set = set()
    done = 0
    for span in sorted(spans, key=lambda span: (span.start, span.stop)):
        out.update(range(max(span.start, done), min(span.stop, n)))
        done = max(done, span.stop)
    return out


class Own:
    """What the user has in a sheet, whose columns `own` aren't the
    input's, and how it goes with the rows."""

    def __init__(self, sheet: Sheet, own: list, names: list = ()) -> None:
        self.sheet, self.names = sheet, names
        self.columns = {c: Filled([row[c] for row in sheet.rows])
                        for c in own}
        self.formulas = {src: c for c, column in self.columns.items()
                         for src in dict(zip(column.shapes, column.texts)
                                         ).values() if is_formula(src)}
        #: {a name that a formula says: the column of one that does}
        self.named = {name: c for name in sheet.names
                      for src, c in self.formulas.items()
                      if name.casefold() in src.casefold()}
        #: {a column that a lookup reads by its heading: that formula's}
        self.headed: dict = {}
        self.fixed = self._fixed()
        #: those of them with totals, or with the labels of some
        self.totals = self._totals()
        self.fixed |= self.totals

    def _all_rows(self, ends: list) -> bool:
        rows = _box(ends)[1]
        return len(ends) > 1 and not rows.start \
            and rows.stop >= self.sheet.n_rows

    def _of_some(self, src: str) -> Optional[list]:
        """The references in a formula that don't read all the rows alike, as
        a total does. None if it reads its own row by a heading, or a name."""
        tokens = _well_formed(src)
        if tokens is None or any(
                token.this_row or token.kind == "ident"
                and token.text.casefold() in map(str.casefold, self.named)
                for token in tokens):
            return None
        return [ends for _, ends in _references(tokens)
                if not self._all_rows(ends)]

    def _of_all(self, src: str) -> bool:
        return self._of_some(src) == []

    def _at_the_top(self) -> dict:
        """{column: how many cells} for those of which the first cells are
        filled and no others."""
        out = {}
        for c, column in self.columns.items():
            filled = [i for i, src in enumerate(column.texts) if src.strip()]
            if filled and filled[-1] + 1 == len(filled):
                out[c] = len(filled)
        return out

    def _totals(self) -> dict:
        """{column: how many cells} for the ones with a total at the top, or
        a few of them, and for their labels in the column before. All are
        formulas that read whole columns, as =SUM([Net]) does, or cells that
        stay at the top as well. None of them has a row to go with. If each
        row has one, or one is a figure that the others read, there have to
        be labels, or they may be the rows' own."""
        n = self.sheet.n_rows
        top = {c: k for c, k in self._at_the_top().items()
               if c not in self.fixed}
        out = {c: k for c, k in top.items()
               if (self.columns[c].fill is None or n == 1)
               and self._add_up(c, k)}
        labels = {c: self._labels(c, top, out) for c in out}
        out = {c: k for c, k in out.items() if labels[c] is not None
               or k < max(n, 2) and all(self.columns[c].shapes[:k])}
        while out:
            stay = self.fixed | out | {
                labels[c]: out[c] for c in out if labels[c] is not None}
            by_row = self._readers({src for src, c in self.formulas.items()
                                    if c in out})[0]
            wrong = [c for c in out if c in by_row or not all(
                self._reads_only(src, stay)
                for src in self.columns[c].texts[:out[c]] if is_formula(src))]
            if not wrong:
                return {c: k for c, k in stay.items() if c not in self.fixed
                        and (c in out or c not in by_row)}
            for c in wrong:
                del out[c]
        return out

    def _add_up(self, c: int, k: int) -> bool:
        """Are the first cells of a column totals, or read by one of them?"""
        cells = [src for src in self.columns[c].texts[:k] if is_formula(src)]
        some = [self._of_some(src) for src in cells]
        read = {r for refs in some for cols, rows in map(_box, refs or ())
                if c in cols for r in rows}
        return any(refs == [] and any(
            token.kind in ("ref", "colref") for token in _well_formed(src))
            for src, refs in zip(cells, some)) and all(
            shape or i in read
            for i, shape in enumerate(self.columns[c].shapes[:k]))

    def _reads_only(self, src: str, stay: dict) -> bool:
        some = self._of_some(src)
        return some is not None and all(
            stay.get(c, 0) >= rows.stop
            for cols, rows in map(_box, some) for c in cols)

    def _labels(self, c: int, top: dict, totals: dict) -> Optional[int]:
        """The column with the labels of the totals in `c`: the next one on
        the left, if it has a word beside each of them and no more. A single
        one may be a note on its row, and if there is one in each row all of
        them may, unless one says that it is a label."""
        k, plain = totals[c], not all(self.columns[c].shapes[:totals[c]])
        c -= 1
        while c in totals:
            c -= 1
        texts = self.columns[c].texts[:k] if top.get(c) == k else []
        words = {text.strip() for text in texts if not is_formula(text)
                 and amounts.cell(text) is None}
        return c if texts and len(words) == k and (
            1 < k < self.sheet.n_rows and not plain
            or any(map(_LABEL.fullmatch, words))) else None

    def _fixed(self) -> dict:
        """{column: how many cells} for the ones with a rate or a total in the
        first row, or a list to look up in, rather than something for each
        row: only the first cells are filled, none with a formula that reads
        some of the rows, and each is read by a "$" or a name and by nothing
        else, or is a heading above one. If all cells are filled, or it is
        read by its heading, it is a list of two columns or more that only
        lookups read. They stay where they are."""
        short = {c: k for c, k in self._at_the_top().items() if all(
            shape is None or self._of_all(src) for shape, src
            in zip(self.columns[c].shapes, self.columns[c].texts[:k]))}
        if not short:
            return short
        by_row, boxes, beside = self._readers()
        out = {}
        for c, k in short.items():
            boxed = [box for box in boxes if c in box[0]]
            read = _within([rows for _, rows, _ in boxed], k)
            texts = self.columns[c].texts
            if c not in by_row and read and (
                    k < self.sheet.n_rows
                    or all(listed for *_, listed in boxed)) and all(
                    i in read or i + 1 in read
                    and amounts.cell(texts[i]) is None
                    and not is_formula(texts[i]) for i in range(k)):
                out[c] = k
        while apart := [c for cols in beside for c in cols
                        if c in out and not out.keys() >= cols]:
            for c in apart:             # what is beside it goes by the rows
                out.pop(c, None)
        return out

    def _readers(self, without: Collection = ()) -> tuple[set, list, list]:
        """The columns that a formula reads row by row; what one reads by a
        "$", or in a lookup by its heading, [(columns, rows, is it a list to
        look up in?)]; and the columns that are read side by side. All that
        for the formulas but some."""
        headings = {name.casefold(): c for c, name in
                    enumerate(self.sheet.column_names())}
        by_row, boxes, beside = set(), [], []
        said = {}                       # {a name: only in lookups so far?}
        for src in [*(src for src in self.formulas if src not in without),
                    *self.named]:
            tokens = _well_formed(src if src in self.formulas
                                  else "=" + self.sheet.names[src]) or ()
            lookups, reads, lists = _looked_up(tokens), [], {}
            for token, lookup in zip(tokens, lookups):
                if token.kind == "colref":
                    c = headings.get(token.value.casefold())
                    if token.this_row or lookup is None:
                        by_row.add(c)
                    else:
                        reads.append(({c}, range(self.sheet.n_rows), lookup,
                                      True))
                        self.headed[c] = self.formulas.get(src)
                elif token.kind == "ident":
                    name = token.text.casefold()
                    said[name] = said.get(name, True) and lookup is not None
            for at, ends in _references(tokens):
                if all(end.row_abs for end in ends):
                    reads.append((*_box(ends), lookups[at],
                                  self._all_rows(ends)))
                else:
                    by_row.update(_box(ends)[0])
            for cols, rows, lookup, _ in reads:
                if lookup and len(rows) > 1:
                    lists.setdefault(lookup, set()).update(cols)
            for cols, rows, lookup, all_rows in reads:
                together = lists.get(lookup, {*cols})
                listed = len(together) > 1 if lookup else said.get(
                    src.casefold(), False)
                if all_rows and not listed:
                    by_row.update(cols)
                else:
                    boxes.append((cols, rows, listed))
                    beside.append(together if len(rows) > 1 else {*cols})
        return by_row, boxes, beside

    def stay(self, ends: list) -> bool:
        return self.fixed.keys() >= {*_box(ends)[0]}

    def an_end(self, ends: list) -> bool:
        """Is it a cell of the first row, or of the last, with a "$"? Filled
        down, that means whichever row is the first now, or the last."""
        return len(ends) == 1 and ends[0].row_abs \
            and ends[0].row in (0, self.sheet.n_rows - 1)

    @cached_property
    def spans(self) -> list:
        """The rows, a range for each, that a formula or a name reads as such,
        and not because it stands beside them."""
        odd = {src for column in self.columns.values()
               for i, src in enumerate(column.texts)
               if column.shapes[i] and column.of_the_row(i)}
        filled, spans = self.formulas.keys() - odd, []
        for src in {*self.formulas, *odd, *(
                "=" + target for target in self.sheet.names.values())}:
            for _, ends in _references(_well_formed(src) or ()):
                if self._all_rows(ends) or self.stay(ends) \
                        or src in filled and self.an_end(ends):
                    continue
                if src in odd or all(end.row_abs for end in ends):
                    spans.append(_box(ends)[1])
                else:               # from the first row on is no certain row
                    spans += [range(end.row, end.row + 1) for end in ends
                              if end.row_abs and end.row]
        return spans

    @cached_property
    def _read(self) -> set:
        return _within(self.spans, self.sheet.n_rows)

    @cached_property
    def _dressed(self) -> set:
        """The rows with a note, a colour, a height or a group."""
        sheet = self.sheet
        out = {r for r, _ in (*sheet.notes, *sheet.styles)}
        out |= sheet.hidden_rows | set(sheet.row_heights)
        for group in sheet.groups:
            out.update(range(group.start, group.end + 1))
        return out

    def typed(self, i: int) -> list:
        """[(column, text)] of what was typed for that row alone."""
        return [(c, column.texts[i]) for c, column in self.columns.items()
                if c not in self.fixed and column.of_the_row(i)]

    def has(self, i: int) -> bool:
        """Would anything of the user's go with that row?"""
        return i in self._read or i in self._dressed or bool(self.typed(i))

    def label(self, i: int, more: bool = False) -> str:
        """What a row is called: by the columns that name it (`names`), or if
        there are none, or `more` is asked for, also by its other text."""
        sheet = self.sheet
        cells = [(col, cell.strip()) for c, (col, cell) in
                 enumerate(zip(sheet.columns, sheet.rows[i]))
                 if c not in self.columns and cell.strip() and cell != GONE]
        said = [cell for col, cell in cells if col.name in self.names]
        if more or not said:
            said += [cell for col, cell in cells if col.name not in self.names
                     and col.type not in (*_NUMBERS, "bool")
                     and amounts.cell(cell) is None]
        said = ", ".join((said or [cell for _, cell in cells])[:3])
        return said if len(said) <= 40 else said[:39] + "…"

    # ------------------------------------------------------ laid out anew

    def at(self, came: list, only: Optional[set] = None,
           seen: Optional[list] = None) -> tuple[Sheet, Moved]:
        """The sheet with other rows: `came` has for each the one of its own
        that it is, or None for a new one, which gets the formulas that are
        filled down. Also what there is to say of the formulas. With `only`,
        the user's other columns aren't worked out. If a grid doesn't show all
        of the rows, `seen` has for each its place there, or None."""
        sheet, n, moved = self.sheet, len(came), Moved()
        now = {i: r for r, i in enumerate(came) if i is not None}
        place = _Places(self, came, now, moved, seen)
        rows = [[""] * sheet.n_cols if i is None else list(sheet.rows[i])
                for i in came]
        for c, column in self.columns.items():
            if only is not None and c not in only:
                continue
            place.reader = c
            cells = self._cells(c, came, place) if c not in self.fixed else [
                _read_on(src, place) if is_formula(src) else src
                for src in [*column.texts, *[""] * n][:n]]
            for row, cell in zip(rows, cells):
                row[c] = cell
        for c, reader in self.headed.items():
            if c in self.fixed:
                place.reader = reader
                place.has_room_for(c)
        moved.cut = next(((sheet.columns[c].name, k, n) for c, k
                          in sorted(self.totals.items(), reverse=True)
                          if k > n > 0), ())

        def spot(r: int, c: int):
            r = r if c in self.fixed else now.get(r)
            return None if r is None or r >= n else (r, c)
        notes, styles = ({at: value for (r, c), value in marks.items()
                          if (at := spot(r, c))}
                         for marks in (sheet.notes, sheet.styles))
        names = {}
        for name, target in sheet.names.items():
            place.reader = self.named.get(name)
            names[name] = _read_on("=" + target, place)[1:]
        return replace(
            sheet, rows=rows, notes=notes, styles=styles, names=names,
            hidden_rows={now[r] for r in sheet.hidden_rows if r in now},
            away=[now[r] for r in sheet.away if r in now],
            again={(now[r], name) for r, name in sheet.again if r in now},
            row_heights={now[r]: height for r, height
                         in sheet.row_heights.items() if r in now},
            groups=self._groups(came, now)), moved

    def _cells(self, c: int, came: list, place: "_Places") -> list:
        column, out, write = self.columns[c], [], None
        texts, n, m = column.texts, len(came), len(column.texts)
        if not (any(column.shapes) or column.first or column.last):
            return ["" if i is None else texts[i] for i in came]
        for r, i in enumerate(came):
            k = r if r < column.first else m - n + r \
                if n - r <= column.last else None
            if k is not None:
                out.append(unmasked(masked(_read_on(
                    texts[k], place.filled), k + 1), r + 1))
                if i is not None and column.of_the_row(i):
                    place.moved.covered = place.moved.covered or (
                        self.sheet.columns[c].name, texts[i], self.label(i))
            elif column.fill and (i is None or column.stays(i)
                                  or column.shapes[i] == column.fill):
                if write is None:
                    row = column.shapes.index(column.fill)
                    write = _writer(masked(_read_on(
                        texts[row], place.filled), row + 1))
                out.append(write(r + 1))
            elif i is None:
                out.append("")
            else:
                out.append(texts[i] if column.shapes[i] is None
                           else _read_on(texts[i], place))
        return out

    def _groups(self, came: list, now: dict) -> list:
        """The groups of which the rows still stand together, with new ones
        that came between."""
        out = []
        for group in self.sheet.groups:
            rows = [now[i] for i in range(group.start, group.end + 1)
                    if i in now]
            if rows and all(came[r] is None or group.covers(came[r])
                            for r in range(min(rows), max(rows) + 1)):
                out.append(Group(min(rows), max(rows), group.collapsed))
        return clamp(out, len(came))


class _Places:
    """Where the rows are now that a reference reads: `_read_on` asks. Where
    there is no such place, `moved` gets the sentence that the step stops
    with, if it is a column (`reader`) that would show it."""

    def __init__(self, own: Own, came: list, now: dict, moved: Moved,
                 seen: Optional[list]) -> None:
        self.own, self.came, self.now = own, came, now
        self.n, self.m = len(came), own.sheet.n_rows
        self.moved, self.seen, self.reader = moved, seen, None
        self._known: dict = {}

    @cached_property
    def _steady(self) -> bool:
        """Are the rows in the order they were in?"""
        came = [i for i in self.came if i is not None]
        return came == sorted(came)

    @cached_property
    def _there(self) -> list:
        """How many of the rows before each one are there."""
        return list(accumulate((i in self.now for i in range(self.m)),
                               initial=0))

    def _stop(self, why: str, *rows, **words) -> None:
        if self.reader is None or self.moved.stops:
            return
        label = [f"'{mark(self.own.label(i))}'" for i in rows]
        reader = self.own.sheet.columns[self.reader].name
        self.moved.stops = f"formulas in {reader!r}" + why.format(
            *label, **words)

    def _one(self, i: int) -> Optional[int]:
        if i >= self.m:                 # below the table, as it was
            return max(i, self.n)
        if i not in self.now:
            self._stop(" read a row that the input doesn't have now: {}. "
                       "Bring it back in a step before this one, or change "
                       "those formulas.", i)
        return self.now.get(i)

    def __call__(self, ends: list) -> Optional[list]:
        rows = [end.row for end in ends]
        if self.own.stay(ends):
            longest = max(_box(ends)[0], key=self.own.fixed.get)
            return rows if self.has_room_for(longest) else None
        if len(ends) == 1:
            at = self._one(rows[0])
            return None if at is None else [at]
        if self.own._all_rows(ends):
            span = 0, max(self.n - 1, 0)
        else:
            span = self._known.get(key := (min(rows), max(rows)), ())
            if span == ():
                span = self._known[key] = self._span(*key)
            if span is None:
                return None
        return list(span if rows[0] <= rows[1] else span[::-1])

    def has_room_for(self, c: int) -> bool:
        """Is there room for all of a list that stays in the first rows?"""
        if (k := self.own.fixed[c]) <= self.n:
            return True
        self._stop(" read the list in {name!r}, which has {k} cells, and the "
                   "input has {n} now. Put the list in a Table of its own, "
                   "and bring it in with a Join.", k=k,
                   name=self.own.sheet.columns[c].name,
                   n="only one row" if self.n == 1 else f"only {self.n} rows")
        return False

    def _span(self, lo: int, hi: int) -> Optional[tuple]:
        """The rows from `lo` to `hi`, with new ones that came between, or to
        the end if there was more to come; None unless all of them are there,
        and stand together."""
        end = min(hi, self.m - 1)
        if lo > end:
            return self._one(lo), self._one(hi)
        if self._there[end + 1] - self._there[lo] <= end - lo:
            return self._one(next(i for i in range(lo, end + 1)
                                  if i not in self.now))
        first, last = self.now[lo], self.now[end]
        if not self._steady:
            at = [self.now[i] for i in range(lo, end + 1)]
            first, last = min(at), max(at)
        if hi > end:
            last = max(hi, self.n - 1)
        elif self.seen:
            if (span := self._with_new(first, last)) is None:
                return self._apart(lo, hi)
            first, last = span
        if self.seen and first == 0 and last >= self.n - 1:
            return self._apart(lo, hi)      # it would be one of all the rows
        if (self.seen or not self._steady) and any(
                i is not None and not lo <= i <= end
                for i in self.came[first:last + 1]):
            return self._apart(lo, end)
        return first, last

    @cached_property
    def _spot(self) -> dict:
        """{a row's place in the grid: its place here}"""
        return {r: k for k, r in enumerate(self.seen) if r is not None}

    def _with_new(self, first: int, last: int) -> Optional[tuple]:
        """The rows from `first` to `last` with the new ones that stand
        between them in the grid; None if there are any others."""
        there = [r for i, r in zip(self.came[first:last + 1],
                                   self.seen[first:last + 1])
                 if None not in (i, r)]
        spots = [self._spot[r] for r in range(min(there), max(there))
                 ] if there else []
        new = [k for k in spots if self.came[k] is None]
        if any(self.came[k] is not None and not first <= k <= last
               for k in spots):
            new = []                        # they are apart in the grid too
        first, last = min([first, *new]), max([last, *new])
        return (first, last) if len(new) == self.came[
            first:last + 1].count(None) else None

    def _apart(self, lo: int, hi: int) -> None:
        self._stop(" read the rows from {} to {} together, and these are "
                   "apart now. Put them in the order they were in a step "
                   "before this one, or change those formulas.", lo, hi)

    def filled(self, ends: list) -> Optional[list]:
        """The same for a formula filled down: only what has a "$" stands for
        a row of its own. One that reads the first row, or from there on, goes
        on doing so, whichever row that is now, and the last one likewise."""
        fast = [end.row_abs for end in ends]
        if self.own.stay(ends) or all(fast) and len(ends) > 1:
            return self(ends)
        out = [end.row for end in ends]
        for k, end in enumerate(ends if any(fast) else ()):
            if end.row_abs and end.row:
                last = end.row == self.m - 1
                if len(ends) > 1 and not last and end.row < self.m \
                        and not self._steady:
                    return self._apart(*sorted((end.row, self.m - 1)))
                out[k] = self.n - 1 if last else self._one(end.row)
        return None if None in out else out


def of_the_input(sheet: Sheet) -> Sheet:
    """The columns of the input in a sheet that a grid shows or has stored,
    with the cells they had then."""
    wired = set(sheet.wired or ())
    first = sheet.rows[0] if sheet.rows else []
    at = [i for i, name in enumerate(sheet.column_names())
          if name in wired and first[i:i + 1] != [GONE]]
    return Sheet([sheet.columns[i] for i in at],
                 [[row[i] for i in at] for row in sheet.rows])


def between(came: list, out: list) -> list:
    """The rows there are now and those that are `out`, each behind the one
    it stood behind: [(its place now, its place in the stored sheet)], either
    of them None where it has none."""
    behind: dict = {}
    after, last, waiting = set(came), None, set(out)
    for i in range(max([*after - {None}, *out], default=-1) + 1):
        if i in after:
            last = i
        elif i in waiting:
            behind.setdefault(last, []).append(i)
    order = [(None, i) for i in behind.get(None, ())]
    for r, i in enumerate(came):
        order.append((r, i))
        if i is not None:
            order += [(None, k) for k in behind.get(i, ())]
    return order


def put_together(stored: Sheet, own: list, twins: dict
                 ) -> tuple[Sheet, dict]:
    """`stored` with all that is typed for one row beside it, if the row was
    kept twice, as another column named the rows meanwhile (Found.twins).
    Where both have a value the other one stays where it is, {(row, column):
    the rows that have one}."""
    if not twins:
        return stored, {}
    mine, sheet, twice = Own(stored, own), stored.copy(), {}
    for i, others in twins.items():
        full = {c for c, _ in mine.typed(i)}
        for k in others:
            for c, text in mine.typed(k):
                if c in full and text != sheet.rows[i][c]:
                    twice.setdefault((i, c), []).append(k)
                    continue
                fill = mine.columns[c].fill
                full.add(c)
                sheet.rows[i][c] = _read_on(text, lambda ends: [
                    i if end.row == k else end.row for end in ends]) \
                    if is_formula(text) else text
                sheet.rows[k][c] = unmasked(fill, k + 1) if fill else ""
            for marks in (sheet.notes, sheet.styles):
                for r, c in [at for at in marks if at[0] == k]:
                    marks.setdefault((i, c), marks.pop((r, c)))
    return sheet, twice


def in_the_order_of(base: Sheet, stored: Sheet, own: list, by: str = ""
                    ) -> tuple[Sheet, Optional[Moved]]:
    """`stored` with the rows that `base`, the sheet of the input, has now,
    and what there is to say about it. The same cells if the rows are."""
    match, lost = found(base, stored, by), stored.known
    if match.known != lost:
        stored = replace(stored, known=match.known)
    if match.came == [*range(stored.n_rows)] and not match.unsure:
        return stored, None
    stored, twice = put_together(stored, own, match.twins)
    mine = Own(stored, own, match.names)
    out, moved = mine.at(match.came)
    moved.names, moved.other = match.names, match.other
    moved.lost = [name for name in lost if name not in base.column_names()]
    if not base.rows:
        moved.stops = ""        # there is nothing to work out this time
    _say_what_is_out(moved, mine, match, base)
    for r, why in sorted(match.unsure.items()):
        i = match.came[r]
        if mine.has(i):
            many, first = moved.unsure.get(why, (0, mine.label(
                i, why in (TWICE, ONLY_NAME))))
            moved.unsure[why] = many + 1, first
    if TWICE in moved.unsure or ONLY_NAME in moved.unsure:
        moved.better = better(base, stored, match.names)
    if twice:
        (i, c), (k, *_) = min(twice.items())
        moved.twice = stored.columns[c].name, stored.rows[i][c], \
            stored.rows[k][c], mine.label(i), k in stored.away
    moved.before = match.before and bool(moved.absent or moved.unsure)
    said = (moved.absent, moved.unsure, moved.twice, moved.covered, moved.cut,
            moved.stops)
    return out, moved if any(said) else None


def _say_what_is_out(moved: Moved, mine: Own, match: Found, base: Sheet
                     ) -> None:
    """What is typed for the rows that aren't there now."""
    out = {*range(mine.sheet.n_rows)}.difference(match.came)
    twins = {k for others in match.twins.values() for k in others}
    for i in sorted(out - twins, key=lambda i: (i not in match.like, i)):
        for c, text in mine.typed(i):
            column = mine.sheet.columns[c].name
            moved.absent[column] = moved.absent.get(column, 0) + 1
            moved.such = moved.such or (text, mine.label(i))
            if i in match.like and not moved.like:
                r, same = match.like[i]
                cells = dict(zip(base.column_names(), base.rows[r]))
                moved.like = mine.label(i), ", ".join(
                    [cells[name] for name in match.names]), same, cells[same]
                moved.still = match.still
