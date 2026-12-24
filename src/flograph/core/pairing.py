"""Which rows of two tables belong together.

Two rows belong together when they hold the same value in the key. A blank is
not a value: it matches nothing, so an order without a customer does not pick
up whatever stands on the lookup's blank line. (A summary is another matter:
there all blanks stand together, as one line.) Join, As-of Join, Fuzzy Join and
Lookup Chooser all ask here, so that they cannot come to disagree.

No Qt; pandas is imported when something is called.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

from . import amounts
from .headings import join
from .losses import ShowsCells, examples, mark

#: above this, a column of decimals no longer holds every whole number
_WHOLE_LIMIT = 2 ** 53
_WHOLE = r"-?(?:0|[1-9]\d*)(?:\.0+)?"
_WRITTEN = r"-?(?:0|[1-9]\d*)(?:\.\d*[1-9])?"
_KINDS = {"string": "text", "empty": "nothing", "integer": "numbers",
          "floating": "numbers", "mixed-integer-float": "numbers",
          "decimal": "numbers", "boolean": "yes/no", "datetime": "dates",
          "datetime64": "dates", "date": "dates"}


class KeysDiffer(ShowsCells):
    """The key is numbers in one table and text in the other, or the like.

    `held` and `columns` are what each table holds, and in which column;
    `fix` is the step that puts it right, for the engine to offer: one of
    the `ways`, {side: (its settings, those in words)}. `why` says for a side
    without one why there is none."""
    plain = True        # its message is for the user as it stands

    def __init__(self, message, held, columns, fix=None, ways=None, why=None):
        super().__init__(message)
        self.held, self.columns, self.fix = tuple(held), columns, fix
        self.ways, self.why = ways or {}, why or {}


# ------------------------------------------------------------------ blanks

def blank(series):
    """True where there is no value, or text with nothing but spaces in it."""
    import pandas as pd
    if isinstance(series.dtype, pd.CategoricalDtype):
        empty = blank(pd.Series(series.cat.categories))
        codes = series.cat.codes
        return (codes == -1) | codes.isin(empty.index[empty])
    gone = series.isna()
    if series.dtype == object:
        return gone | pd.Series(
            [isinstance(v, str) and not v.strip() for v in series.tolist()],
            index=series.index, dtype=bool)
    if pd.api.types.is_string_dtype(series.dtype):
        return gone | (series.str.strip() == "").fillna(False).astype(bool)
    return gone


def blank_rows(table, columns):
    """An array, true for each row with a blank in any of `columns`."""
    import numpy as np
    out = np.zeros(len(table), dtype=bool)
    for name in columns:
        out |= blank(table[name]).to_numpy(dtype=bool)
    return out


def keys_at(table, columns, rows) -> list:
    """The keys of these rows, to show. Column by column: a row taken whole
    turns the whole numbers in it into decimals."""
    return list(zip(*(table[name].iloc[rows].tolist() for name in columns)))


def whole_safe(table, skip=()):
    """`table`, able to take blanks without losing a digit.

    A blank turns a column of whole numbers into decimals, and a decimal
    can't hold every whole number of 17 digits: 9007199254740993 comes back
    as 9007199254740992. A column with one that long is held as whole numbers
    that may be blank; every other column stays as it is."""
    import numpy as np
    out = table
    for at, (name, dtype) in enumerate(zip(table.columns, table.dtypes)):
        if not (len(table) and isinstance(dtype, np.dtype)
                and dtype.kind in "iu" and dtype.itemsize == 8) \
                or name in skip:
            continue
        cells = table.iloc[:, at]
        if cells.max() > _WHOLE_LIMIT or cells.min() < -_WHOLE_LIMIT:
            if out is table:
                out = table.copy(deep=False)
            out.isetitem(at, cells.astype(
                "Int64" if dtype.kind == "i" else "UInt64"))
    return out


# ----------------------------------------------------------- the keys

def find_keys(left, right, on, on_right=None, ctx=None):
    """(the left table's key columns, the right table's), as each of them
    spells what the setting `on` names; `on_right` if the right table has a
    setting of its own."""
    from . import headings
    keys = []
    for table, side, setting in ((left, "left", on), (
            right, "right", on if on_right is None else on_right)):
        try:
            keys.append(headings.find_all(table, setting, ctx))
        except ValueError as exc:
            raise ValueError(f"In the {side} table: {exc}") from None
    if on_right is None and len(keys[0]) != len(keys[1]):
        n, m = map(len, keys)
        raise ValueError(f"{on} names {n} column{'' if n == 1 else 's'} in "
                         f"the left table and {m} in the right. Give the "
                         f"columns that belong together the same heading in "
                         f"both tables.")
    return tuple(keys)


# ------------------------------------------------------- what a key holds

def kind(series) -> str:
    """numbers, text, dates, yes/no, mixed, or nothing."""
    import pandas as pd
    from pandas.api import types
    dtype = series.dtype
    if isinstance(dtype, pd.CategoricalDtype):
        return kind(pd.Series(dtype.categories))
    if types.is_bool_dtype(dtype):
        return "yes/no"
    if types.is_numeric_dtype(dtype):
        return "numbers"
    if types.is_datetime64_any_dtype(dtype):
        return "dates"
    if dtype != object and types.is_string_dtype(dtype):
        return "text"
    return _KINDS.get(types.infer_dtype(series, skipna=True), "mixed")


def holds(series) -> str:
    """`kind`, but "nothing" where there are only blanks, of any type."""
    return "nothing" if blank(series).all() else kind(series)


def apart(one, other) -> bool:
    """Whether no key of one kind can match one of the other."""
    return {one, other} in ({"numbers", "text"}, {"dates", "text"},
                            {"dates", "numbers"})


def as_text(series):
    """Keys written one way: 1, 1.0, "1" and "1.0" are all "1". Codes keep
    their looks: "007" and "1.10" stay as they are."""
    import pandas as pd
    codes, values = pd.factorize(series)
    texts = pd.Series(
        [str(int(v)) if isinstance(v, float) and v % 1 == 0 else str(v).strip()
         for v in values.tolist()], dtype="str")
    whole = texts.str.fullmatch(_WHOLE).astype(bool)
    texts = texts.where(~whole, texts.str.replace(r"\.0+$", "", regex=True))
    return pd.Series(texts.reindex(codes).to_numpy(), index=series.index,
                     dtype="str")


_CHECK = ", so check which columns are matched."


def _as_numbers(cells, numbers) -> tuple:
    """What Convert Types makes keys held as text the other table's `numbers`
    with, and how to say it. Or None, why a click can't do that, and what a
    person can do; nothing at all where they aren't numbers."""
    import pandas as pd
    look = amounts.look(cells)
    if look.kind not in ("plain", "marked"):
        return None, "", ""
    if look.other:
        # 1,001 is 1001 or 1.001: whichever the other table knows more of
        theirs = pd.to_numeric(numbers, errors="coerce").dropna()
        here, there = (int(amounts.read(cells, marks).isin(theirs).sum())
                       for marks in (look.marks, look.other))
        if here == there:
            return None, f"{amounts.two_ways(look)}.", (
                "Put a Convert Types step in front of the {} table, set the "
                "way that is right.")
        if there > here:
            look = replace(look, marks=look.other, other=look.marks)
    params = amounts.settings(look)
    if look.harmed:
        if not re.search(r"^\D*0\d|[eE]", look.harmed):
            return None, "", ""         # too long for a number, so not one
        number = int(amounts.cell(look.harmed, look.marks.decimal == ","))
        return None, (f"{mark(repr(look.harmed))} would become "
                      f"{mark(number)} as a number."), (
            f"If those are the same key, put a Convert Types step in front of "
            f"the {{}} table, with {{}} as {params['to']}.")
    if look.kind == "plain":
        params = {"to": params["to"]}
    return params, amounts.choose(look), ""


def _as_text(cells) -> tuple:
    """The same for the other way round: numbers held as text match only
    what is written as a number is, so some of the text must be."""
    texts = cells[~blank(cells)].astype("str").str.strip()
    if texts.str.fullmatch(_WRITTEN).any():
        return {"to": "string"}, [], ""
    return None, ("No text there is written the way a number is, such as "
                  f"{mark(examples(texts))}{_CHECK}"), ""


def _as_dates(cells, name, dates) -> tuple:
    """The same for keys held as text, beside the other table's `dates`."""
    from .dates import DAY, MONTH, DateOrderError, order, to_dates
    params, said = {"to": "datetime"}, []
    try:
        try:
            read = to_dates(cells, name)
        except DateOrderError as exc:
            if not exc.fix:
                raise
            read = to_dates(cells, name, own=MONTH if order() == DAY else DAY)
            params["date_format"] = exc.fix["params"]["date_format"]
            said.append(f"Date format {params['date_format']}")
    except ValueError as exc:
        return None, getattr(exc, "marked", str(exc)), ""
    if dates.dtype == object:       # days, as Parquet has them
        return None, "", ("Put a Convert Types step in front of both tables, "
                          "with the key as datetime.")
    gone = cells[read.isna() & ~blank(cells)]
    if read.isna().all():
        return None, (f"No text there is a date, such as "
                      f"{mark(examples(gone))}{_CHECK}"), ""
    if (getattr(read.dtype, "tz", None) is None) != (
            getattr(dates.dtype, "tz", None) is None):
        return None, ("One of them has a time zone and the other has none, "
                      "so make them alike where they come from."), ""
    if len(gone):
        params["on_error"] = "set missing"
        said.append(f'On bad values "set missing", which leaves '
                    f"{mark(examples(gone))} blank")
    return params, said, ""


def _differ(name_left, name_right, left, right, held):
    """The refusal when nothing in the two key columns can match."""
    same = str(name_left) == str(name_right)
    message = (f"{name_left} holds {held[0]} in the left table and "
               f"{held[1]} in the right one, so nothing can match." if same
               else f"{name_left} in the left table holds {held[0]} and "
               f"{name_right} in the right one holds {held[1]}, so nothing "
               f"can match.")
    columns = str(name_left), str(name_right)
    if "text" not in held:
        return KeysDiffer(f"{message} Use Convert Types to make them the "
                          f"same.", held, columns)
    side = held.index("text")
    sides = [("left", columns[0]), ("right", columns[1])]
    (where, name), (other, others_name) = sides[side], sides[1 - side]
    texts, others = (left, right) if side == 0 else (right, left)
    if "numbers" in held:
        # the text, when it reads as what the other table holds; or else the
        # numbers as text, unless that would leave some 007 beside its 7
        found = [(where, name, *_as_numbers(texts, others))]
        found += [(other, others_name, *(
            _as_text(texts) if found[0][2] or not found[0][3]
            else found[0][2:]))]
    else:
        found = [(where, name, *_as_dates(texts, name, others))]
    ways, why = {}, {}
    for port, column, params, said, _ in found:
        if params:
            ways[port] = params, " and ".join(
                [f"{column} as {params['to']}", *said])
        else:
            why[port] = said
    if not ways:
        advice = found[0][4].format(where, name)
        said = why[where] or why.get(other)
        return KeysDiffer(" ".join(filter(None, (message, said, advice))),
                          held, columns, None, ways, why)
    port, column = (where, name) if where in ways else (other, others_name)
    params, said = ways[port]
    return KeysDiffer(
        f"{message} Put a Convert Types step in front of the {port} table, "
        f"with {said}.", held, columns, fix(port, column, params), ways, why)


def fix(port, column, params) -> dict:
    """The step for the engine to offer."""
    return {"port": port, "type_id": "flograph.transform.convert_types",
            "params": {"columns": join([column]), **params},
            "label": "Put Convert Types in front"}


def _two_ways(left, right, names_left, names_right):
    """The refusal when both hold the same kind of thing, but differently: a
    date with a time zone and one without. None if that isn't the reason."""
    for a, b in zip(names_left, names_right):
        if left[a].dtype != right[b].dtype:
            return KeysDiffer(
                f"{a} in the left table and {b} in the right one can't be "
                f"matched: both hold {kind(left[a])}, but in two ways "
                f"({left[a].dtype} and {right[b].dtype}). Use Convert Types "
                f"to make them the same.", (kind(left[a]), kind(right[b])),
                (str(a), str(b)))


def held(left, right, names_left, names_right) -> list:
    """What each pair of key columns holds, as (left, right). Raises where
    they are so different that no row could find a partner."""
    out = []
    for a, b in zip(names_left, names_right):
        held = [kind(left[a]), kind(right[b])]
        if held[0] != held[1]:
            held = [holds(left[a]), holds(right[b])]
            if apart(*held):
                raise _differ(a, b, left[a], right[b], held)
        out.append(tuple(held))
    return out


# ----------------------------------------------------------------- pairing

@dataclass
class Paired:
    """What became of the rows. Blank keys are counted on their own, not
    among the rows that found no match."""
    left_rows: int
    right_rows: int
    rows: int = 0
    left_blank: int = 0
    right_blank: int = 0
    left_unmatched: int = 0
    right_unused: int = 0
    left_repeated: int = 0      # left rows that matched more than one
    right_repeated: int = 0
    matched: int = 0            # left rows that found a match
    would_match: int = 0        # more, if numbers and text were held alike


def codes(left, right):
    """One number for each row of two tables of keys, the same number where
    every key is the same."""
    import pandas as pd
    out = None
    for at in range(left.shape[1]):
        cells = pd.concat([left.iloc[:, at], right.iloc[:, at]],
                          ignore_index=True)
        part = pd.factorize(cells, use_na_sentinel=False)[0].astype("int64")
        out = part if out is None else pd.factorize(
            out * (int(part.max(initial=0)) + 1) + part)[0].astype("int64")
    return out[:len(left)], out[len(left):]


def _partners(left, right, left_blank, right_blank):
    """For each row, how many rows of the other table hold the same key."""
    import numpy as np
    a, b = codes(left, right)
    size = int(max(a.max(initial=-1), b.max(initial=-1))) + 1
    of_left = np.bincount(b[~right_blank], minlength=size)[a]
    of_right = np.bincount(a[~left_blank], minlength=size)[b]
    of_left[left_blank] = 0
    of_right[right_blank] = 0
    return of_left, of_right


def pair(left, right, left_on, right_on, how, *, suffixes,
         match_blanks=False, indicator=False):
    """(the two tables joined, a Paired saying what became of the rows).

    pandas' own merge, in its row order and with its names, but a blank in any
    part of a key matches nothing; `match_blanks` lets blank match blank.
    """
    import numpy as np
    import pandas as pd

    left_on, right_on = list(left_on), list(right_on)
    # row numbers named like a column would stand in its way
    left, right = left.reset_index(drop=True), right.reset_index(drop=True)
    shared = [a for a, b in zip(left_on, right_on) if a == b]
    twice = [str(c) for c in left.columns.intersection(right.columns)
             if c not in shared]
    if twice and not any(suffixes):
        raise ValueError(f"Both tables have {', '.join(twice)}. Give one of "
                         f"them a suffix, so that both can be kept.")
    if indicator and ("_merge" in left.columns or "_merge" in right.columns):
        raise ValueError("There is a column called _merge already, which is "
                         "the name the merge indicator gets. Rename it first.")
    holds = held(left, right, left_on, right_on)
    left_blank = blank_rows(left, left_on)
    right_blank = blank_rows(right, right_on)
    counts = Paired(len(left), len(right), left_blank=int(left_blank.sum()),
                    right_blank=int(right_blank.sum()))
    apart = left_blank.any() and right_blank.any()

    if match_blanks:
        if apart:
            # empty text and a missing value are the same blank
            left, right = left.copy(deep=False), right.copy(deep=False)
            for table, names in ((left, left_on), (right, right_on)):
                for name in names:
                    table[name] = table[name].mask(blank(table[name]))
        apart = False
        left_blank = np.zeros(len(left), dtype=bool)
        right_blank = np.zeros(len(right), dtype=bool)

    of_left, of_right = _partners(left[left_on], right[right_on],
                                  left_blank, right_blank)
    counts.matched = int((of_left > 0).sum())
    counts.left_unmatched = int(((of_left == 0) & ~left_blank).sum())
    counts.right_unused = int(((of_right == 0) & ~right_blank).sum())
    counts.left_repeated = int((of_left > 1).sum())
    counts.right_repeated = int((of_right > 1).sum())
    if any("mixed" in both for both in holds):
        a = left[left_on].apply(as_text)
        b = right[right_on].apply(as_text)
        counts.would_match = int(((_partners(
            a, b, left_blank, right_blank)[0] > 0) & (of_left == 0)).sum())

    if how in ("left", "outer") and not of_left.all():
        right = whole_safe(right, shared)
    if how in ("right", "outer") and not of_right.all():
        left = whole_safe(left, shared)

    keys_left, keys_right = left_on, right_on
    mark, places = "\x00blank", ["\x00left", "\x00right"]
    in_order = apart and how == "inner"
    if in_order:
        # out they go. With other rows than it had, pandas may put the ones
        # that stay in another order, so that is seen to below
        left, right = (table.assign(**{place: np.arange(len(table))})[~gone]
                       for table, place, gone in zip(
                           (left, right), places, (left_blank, right_blank)))
        apart = False
    elif how == "outer" and (
            left_blank.any() and left_blank.all()
            or right_blank.any() and right_blank.all()):
        apart = True        # pandas may stop at a key of nothing but a blank
    if apart:
        # one more key, which no blank of one table shares with the other's
        left = left.assign(**{mark: np.where(left_blank, 1, 0)})
        right = right.assign(**{mark: np.where(right_blank, 2, 0)})
        keys_left, keys_right = left_on + [mark], right_on + [mark]
    keys = ({"on": keys_left} if keys_left == keys_right
            else {"left_on": keys_left, "right_on": keys_right})

    def merged(left, right):
        return left.merge(right, how=how, suffixes=tuple(suffixes),
                          indicator=indicator, **keys)

    try:
        out = merged(left, right)
    except pd.errors.MergeError:
        raise ValueError(
            "Two columns of the joined table would have the same name. "
            "Choose other suffixes.") from None
    except (ValueError, TypeError) as exc:
        # pandas refuses columns of different kinds, also where rows in them
        # match (numbers beside a column of numbers and text) or where one
        # is all blank
        loose = [at for at, (a, b) in enumerate(holds) if a != b]
        if not loose:
            raise (_two_ways(left, right, left_on, right_on) or exc) from None
        out = merged(left.astype({left_on[at]: object for at in loose}),
                     right.astype({right_on[at]: object for at in loose}))
        names = {left_on[at] for at in loose} | {right_on[at] for at in loose}
        for name in names.intersection(out.columns):
            out[name] = out[name].infer_objects()
    if in_order:
        out = out.sort_values(places, ignore_index=True)
    if in_order or apart:
        out = out.drop(columns=places if in_order else mark)
        out.columns = out.columns.infer_objects()
    counts.rows = len(out)
    return out, counts
