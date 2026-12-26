"""Group By's results: the lines that say what to work out, and working it out.

    Revenue = sum of amount
    Orders = rows
    Customers = distinct count of customer

`name = calculation of column`. The column is all that follows "of", with its
spaces, commas and quotes. Without a name the heading is the line itself. A
name or a heading with an = in it goes in backticks, and so does a name that
starts with #, as in Rename Columns.

The step, the lint in the editor and the Set Up Results window all read and
write the lines here, so they can't come to disagree. Qt-free, and pandas is
imported inside the functions.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from .headings import find, reads
from .table_totals import canonical_agg

#: {what a line says: (what pandas calls it, what it is)}
CALCULATIONS = {
    "sum": ("sum", "added up"),
    "mean": ("mean", "the average"),
    "median": ("median", "the middle value"),
    "min": ("min", "the smallest, or the earliest date"),
    "max": ("max", "the largest, or the latest date"),
    "count": ("count", "how many cells have something in them"),
    "distinct count": ("nunique", "how many different values"),
    "first": ("first", "the first cell with something in it"),
    "last": ("last", "the last cell with something in it"),
    "std": ("std", "the standard deviation"),
}
#: The one that is not about a column.
ROWS = "rows"
ROWS_HELP = "how many rows, blanks included"

_SAME = {"average": "mean", "distinct": "distinct count",
         "count distinct": "distinct count"}
#: What stands before the first = that is not in backticks, and after it.
_HALVES = re.compile(r"(\s*`[^`]+`\s*|(?:`[^`]*`|[^`=])*)=(.*)")
#: "sum of cost of goods" is about the column "cost of goods".
_ASKED = re.compile(r"(.*?)(?:\s+(of)(?:\s+(.*))?)?", re.IGNORECASE)


@dataclass(frozen=True)
class Result:
    name: str               # the heading it gets
    how: str                # a key of CALCULATIONS, or ROWS
    column: str = ""        # as it is written, for `headings.find`
    named: bool = True      # False: the line has no name, and is the heading


def _calculation(words: str) -> str:
    words = " ".join(words.lower().split())
    words = _SAME.get(words) or canonical_agg(words) or words
    words = _SAME.get(words, words)
    return words if words in CALCULATIONS or words == ROWS else ""


def _bare(text: str) -> str:
    text = text.strip()
    return text[1:-1] if len(text) > 2 and text[0] == text[-1] == "`" \
        else text


def _like(name: str, words: str = "sum", column: str = "amount") -> str:
    """The line that was meant."""
    if words == "count" and column.lower() == ROWS:
        return f"{name or 'Orders'} = {ROWS}"
    return f"{name or 'Total'} = {words} of {column}"


#: Said of a box with only notes in it.
NOTHING = (f"There is nothing to work out in Results. Write one to a line, "
           f"like this: {_like('')}. Or empty the box, for one Aggregation "
           f"of all the Value columns.")


def _meant(name: str, words: str) -> str:
    """sum(amount) or sum amount, as in Excel or SQL, the way a line has it."""
    said = words.split()
    called, _, column = words.partition("(")
    for how, column in ((called, column.removesuffix(")")),
                        (" ".join(said[:2]), " ".join(said[2:])),
                        (said[0], " ".join(said[1:]))):
        if column.strip() and _calculation(how) not in ("", ROWS):
            return _like(name, " ".join(how.split()), column.strip())
    return _like(name)


def _halves(line: str) -> tuple[str, str, str]:
    """The name, the = and what is asked for."""
    def asks(text: str) -> bool:
        return bool(_calculation(_ASKED.fullmatch(text.strip())[1]))

    halves = _HALVES.fullmatch(line)
    if "`" in line and not (halves and asks(halves[2])):
        # A backtick can be part of a heading too (5` pipe), and then the
        # right = is the one that a calculation follows.
        if asks(line):
            return "", "", line
        for found in re.finditer("=", line):
            if asks(line[found.end():]):
                return line[:found.start()], "=", line[found.end():]
        halves = halves or re.fullmatch("([^=]*)=(.*)", line)
    return (halves[1], "=", halves[2]) if halves else ("", "", line)


def read_line(line: str) -> Result:
    """One line, or ValueError with what is wrong with it."""
    name, found, asked = _halves(line)
    name, asked = _bare(name), asked.strip()
    if found and not name:
        raise ValueError(f"there is no name in front of the =. Write it like "
                         f"this: {_like('')}")
    if not asked:
        raise ValueError(f"there is no calculation. Write it like this: "
                         f"{_like(name)}")
    words, of, column = _ASKED.fullmatch(asked).groups()
    words, column = " ".join(words.split()), (column or "").strip()
    how = _calculation(words)
    if not how:
        front = _ASKED.fullmatch(name)
        raise ValueError(
            f"{words!r} is none of the calculations: "
            f"{', '.join(CALCULATIONS)} or {ROWS}. Write it like this: "
            + (f"{_like('')}. For a heading with an = in it: {front[1]} of "
               f"`{front[3]} = {asked}`"
               if front[3] and _calculation(front[1])     # sum of a = b
               else _like(name) if of else _meant(name, words)))
    if how == ROWS and of:
        raise ValueError("rows counts the rows and takes no column. For the "
                         "cells with something in them, write: "
                         + _like(name or "Filled", "count",
                                 column or "amount"))
    if how == ROWS:
        return Result(name or words, ROWS, named=bool(name))
    if not column:
        raise ValueError(f"{words} of which column? Write it like this: "
                         + _like(name, words)
                         + (f". To count the rows, write: "
                            f"{_like(name, 'count', ROWS)}"
                            if how == "count" else ""))
    return Result(name or f"{words} of {_bare(column).strip()}", how, column,
                  named=bool(name))


def written(heading: Any) -> str:
    """A column's heading the way a line has it after "of"."""
    text = " ".join(str(heading).splitlines())
    if "=" in text or text != text.strip() and "`" not in text:
        return f"`{text}`"
    return text


def write_line(name: str, how: str, column: Any = "") -> str:
    """The line that `read_line` and `headings.find` read back as this."""
    said = ROWS if how == ROWS else f"{how} of {written(column)}"
    name = name.strip()
    if "=" in name or name[:1] == "#" or name[:1] == name[-1:] == "`":
        name = f"`{name}`"
    return f"{name} = {said}" if name else said


def read(lines: Iterable, by: Iterable = ()) -> list:
    """`[(line number, a Result, or a ValueError with what is wrong)]` of the
    lines that `conditions.rule_lines` gives. `by` is what the rows are
    grouped by, whose headings are taken."""
    out, taken = [], {reads(name): 0 for name in by}
    for number, line in lines:
        try:
            result = read_line(line)
            before = taken.setdefault(reads(result.name), number)
            if before != number:
                raise ValueError(
                    f"{result.name!r} is the name of "
                    + (f"the result on line {before}" if before
                       else "a Group by column")
                    + " too. Give one of them another name")
        except ValueError as why:
            result = why
        out.append((number, result))
    return out


def column_of(table: Any, result: Result) -> Any:
    """The table's own label for the column that a result is of."""
    try:
        return find(table, result.column)
    except ValueError as why:
        front, _as, name = result.column.rpartition(" as ")
        hint = ""
        if name.strip() and _has(table, front):     # as in SQL
            hint = ("To name a result, put the name in front: "
                    + _like(name.strip(), result.how, front.strip()))
        elif result.how == "count" and result.column.lower() == ROWS:
            hint = "To count the rows, write: " + _like(
                result.name if result.named else "", "count", ROWS)
        if not hint:
            raise
        raise ValueError(f"{str(why).split(' The table has:')[0]} {hint}") \
            from None


def _has(table: Any, name: str) -> bool:
    try:
        find(table, name)
    except ValueError:
        return False
    return True


# ------------------------------------------------------------- working it out

def wanted(table, text: Any, by, ctx=None) -> list:
    """What the lines ask for, as `worked_out` takes it: `[(heading,
    calculation, the column's label, its cells)]`. Text that would have to be
    added up or compared as numbers stops here, with the fix."""
    from .amounts import amounts, is_number
    from .conditions import rule_lines

    out, keys, same = [], [table[label] for label in by], {}
    for number, result in read(rule_lines(text, table.columns, ctx), by):
        try:
            if isinstance(result, ValueError):
                raise result
            label = None if result.how == ROWS else column_of(table, result)
        except ValueError as why:
            raise ValueError(f"Results, line {number}: {why}") from None
        cells = None if result.how == ROWS else amounts(
            table[label], label, result.how, ctx,
            work=lambda cells, how=result.how: cells.groupby(
                keys, dropna=False, observed=True).agg(how))
        if result.how in ("min", "max"):
            # Text with nothing in it counts as numbers in `amounts`. The
            # smallest of it is a blank text.
            if not cells.notna().any() and not is_number(table[label]):
                cells = table[label].where(cells.notna())
            cells = same.setdefault(label, cells)   # put in order once
        out.append((result.name, result.how, label, cells))
    if not out:
        raise ValueError(NOTHING)
    return out


def one_blank(table, by):
    """`table` with new row numbers, as its own may have a name, and with one
    kind of blank in each column of `by`: "" and nothing at all are a group."""
    from .pairing import blank

    table = table.reset_index(drop=True)
    for label in by:
        gone = blank(table[label])
        if table[label][gone].nunique(dropna=False) > 1:
            table[label] = table[label].mask(gone)
    return table


def in_order(cells, label, ctx=None):
    """Text as categories in order, which pandas can take the largest of:
    dates by time, and anything else by the alphabet."""
    import pandas as pd

    from .dates import as_time

    times = as_time(cells, label, ctx)
    if times is not None:
        cells = cells.where(times.notna())
    elif cells.dtype == "category":
        cells = cells.astype(object)
    elif cells.dtype != object:
        return cells
    each = pd.DataFrame({"cell": cells, "by": cells if times is None
                         else times}).dropna().drop_duplicates("cell")
    try:
        each = each.sort_values("by", kind="stable")["cell"].tolist()
    except TypeError:
        raise ValueError(
            f"'{label}' holds different kinds of values side by side, such as "
            f"numbers and words, so it has no smallest or largest. Convert "
            f"it first with Convert Types.") from None
    return pd.Series(pd.Categorical(cells, each, ordered=True),
                     index=cells.index)


def worked_out(table, by, results, ctx=None):
    """A row for each group of `by` and a column for each of `results`, which
    are as `wanted` gives them. The table has been through `one_blank`."""
    import pandas as pd

    from .amounts import is_number

    columns, text, held, ordered = {}, {}, {}, {}
    places: dict[str, list[int]] = {}       # one pass for each calculation
    for at, (_name, how, label, cells) in enumerate(results):
        if how == ROWS:
            continue
        if not is_number(cells) and cells.dtype.kind != "m":
            text[at] = str(label)
            if how in ("min", "max") and cells.dtype.kind != "M" \
                    and not getattr(cells.dtype, "ordered", False):
                held[at] = cells.dtype
                if id(cells) not in ordered:    # says once what it leaves out
                    ordered[id(cells)] = in_order(cells, label, ctx)
                cells = ordered[id(cells)]
        columns[at] = cells
        places.setdefault(how, []).append(at)
    groups = pd.DataFrame(columns, index=table.index, copy=False).groupby(
        [table[label] for label in by], dropna=False, observed=True)
    size, done = groups.size(), {}
    for how, there in places.items():
        try:
            made = groups[there].agg(CALCULATIONS[how][0])
        except (TypeError, NotImplementedError):
            bad = dict.fromkeys(text[at] for at in there if at in text)
            if not bad:
                raise
            raise ValueError(
                f"The {how} can't be worked out for what {' and '.join(bad)} "
                f"holds. Choose count, or another column.") from None
        for at in there:
            done[at] = made[at].astype(held[at]) if at in held else made[at]
    out = pd.DataFrame({at: done.get(at, size) for at in range(len(results))},
                       index=size.index, copy=False)
    out.columns = [name for name, *_ in results]
    return out.reset_index()
