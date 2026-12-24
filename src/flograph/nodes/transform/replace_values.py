"""Replace Values

Swap one value for another across the table — Power Query's *Replace Values*.
Fix a recurring typo, map `N/A` / `-` / `null` to a real blank, standardise
`USA` / `U.S.A.` / `United States` to one spelling.

One `find = replace` pair per line. By default a cell must equal *find*
exactly to be replaced (*Match* = *Whole cell*); switch to *Substring* to
replace it anywhere inside the text, or *Regex* for a pattern. Leave the
right-hand side empty to replace with a blank, or write `<NA>` for a true
missing value. Restrict to some columns with *Columns*, or leave it empty for
the whole table.

With *Whole cell*, a column of numbers is searched for numbers: `20` finds
20.0 and a Decimal 20.00, and `2026-04-25` finds that day in a column of
dates. The column stays what it was as long as the new values are of the same
kind. *Substring* and *Regex* work on text, so a column of numbers in which
they change something becomes text.

**A lookup table.** For a longer mapping — country codes to names, status
codes to labels — wire a table into **lookup**: its first column is what to
find and its second what to put instead (a Series or a dict works too). The
lookup is applied in one step, so `A = B` and `B = C` in it never chain into
`A → C`. Typed pairs are applied first, then the lookup.

**Unmatched cells** (Whole cell only) decides what happens to a cell that no
pair or lookup row matched: keep it, make it missing, or write a **Default**
— `Unknown`, say — so every row ends up with a label.
"""
import re

NODE = {
    "label": "Replace Values",
    "category": "Transform",
    "version": "1.2",
    "inputs": [("table", "dataframe"),
               ("lookup", "any", {"optional": True})],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "match", "type": "choice", "label": "Match",
     "options": ["Whole cell", "Substring", "Regex"], "default": "Whole cell"},
    {"name": "columns", "type": "columns", "label": "Columns", "default": "",
     "placeholder": "empty = whole table"},
    {"name": "case_insensitive", "type": "bool", "label": "Ignore case",
     "default": False},
    {"name": "unmatched", "type": "choice", "label": "Unmatched cells",
     "options": ["keep as is", "make missing", "use default"],
     "default": "keep as is", "visible_when": {"match": ["Whole cell"]}},
    {"name": "default", "type": "string", "label": "Default",
     "default": "", "placeholder": "e.g. Unknown",
     "visible_when": {"unmatched": ["use default"]}},
    {"name": "pairs", "type": "text", "label": "Replacements (find = replace)",
     "default": "", "placeholder": "N/A = <NA>\n- = <NA>\nU.S.A. = USA"},
]


_KINDS = {}      # by type, as every cell asks


def _kind_of(held):
    if held in _KINDS:
        return _KINDS[held]
    import datetime
    import numbers
    from decimal import Decimal

    import numpy as np
    import pandas as pd

    for kind, types in (
            ("text", str), ("bool", (bool, np.bool_)), ("decimal", Decimal),
            ("number", numbers.Number), ("moment", datetime.datetime),
            ("date", datetime.date), ("period", pd.Period)):
        if issubclass(held, types):
            break
    else:
        kind = "other"
    _KINDS[held] = kind
    return kind


def _kind(value):
    return _kind_of(type(value))


def _as(token, kind, dtype=None):
    """What was typed, or stands in the lookup, as a value of that kind, or
    None if it isn't one."""
    from flograph.core import dates

    if kind == "text":
        return token
    if kind == "bool":
        return {"true": True, "false": False}.get(token.lower())
    if kind in ("moment", "date"):
        day = dates.one(token)
        if day is None or kind == "date":
            return day if day is None else day.date()
        tz = getattr(dtype, "tz", None)
        return day.tz_localize(tz) if tz else day
    if kind == "period":
        import pandas as pd
        try:
            return pd.Period(token, freq=getattr(dtype, "freq", None))
        except ValueError:
            return None
    if kind == "decimal":
        from decimal import Decimal, InvalidOperation
        try:
            return Decimal(token)
        except InvalidOperation:
            return None
    for read in (int, float) if kind == "number" else ():
        try:
            return read(token)
        except ValueError:
            pass
    return None


def _lookup_pairs(lookup):
    """(find, replace) pairs out of a wired table, Series or dict."""
    import pandas as pd

    from flograph.core.amounts import whole_text

    if lookup is None:
        return []
    if isinstance(lookup, pd.DataFrame):
        if lookup.shape[1] < 2:
            raise ValueError("the lookup table needs two columns: what to "
                             "find, then what to put instead")
        find, repl = lookup.iloc[:, 0], lookup.iloc[:, 1]
    elif isinstance(lookup, (pd.Series, dict)):
        find = pd.Series(list(lookup.keys()), dtype=object)
        repl = pd.Series(list(lookup.values()), dtype=object) \
            if isinstance(lookup, dict) else lookup
    else:
        raise ValueError("'lookup' takes a two-column table, a Series or a "
                         f"dict, not {type(lookup).__name__}")
    return [(f.strip(), r) for f, r in zip(whole_text(find), whole_text(repl))
            if f is not pd.NA]


def _set(series, places, values):
    """`series` with `values` at `places`. It stays the kind of column it was
    where they are of that kind."""
    import numpy as np
    import pandas as pd

    new = np.empty(len(values), dtype=object)
    new[:] = values
    gone = pd.isna(new)
    kinds = set(map(_kind_of, set(map(type, new[~gone]))))
    ask = pd.api.types
    if ask.is_bool_dtype(series.dtype):
        own, more = {"bool"}, ["boolean"]
    elif ask.is_numeric_dtype(series.dtype):
        # a blank among whole numbers must not cost a long one its last digits
        own, more = {"number", "decimal"}, ["float64"]
        if series.dtype.kind in "iu":
            more = ["int64", "Int64", "float64"]
    else:
        own, more = {"text"} if ask.is_string_dtype(series.dtype) \
            else {"moment", "date", "period"}, []
    if series.dtype != object and kinds <= own:
        cells = [None if g else v for v, g in zip(new, gone)]
        for dtype in [series.dtype, *more]:
            try:
                put = pd.Series(cells, dtype=dtype)
                if bool((put[~gone] == new[~gone]).all()) \
                        and bool((put.isna() == gone).all()):
                    out = series.astype(dtype).copy()
                    out.iloc[places] = put.array
                    return out
            except (TypeError, ValueError, ArithmeticError):
                pass
    out = series.astype(object).copy()
    out.iloc[places] = new
    return out if series.dtype == object else out.infer_objects()


def _whole_cells(series, pairs, mapped, lower, unmatched, default):
    """A column with whole cells replaced; how many cells are another value
    now, and how many of those no pair or lookup row knew."""
    import numpy as np
    import pandas as pd

    if isinstance(series.dtype, pd.CategoricalDtype):
        # the names are replaced, and two that became one are one category
        names = pd.Series(series.cat.categories)
        new, changed, lost = _whole_cells(names, pairs, mapped, lower,
                                          unmatched, default)
        kept = pd.Index(new.dropna().drop_duplicates())
        codes, held = series.cat.codes.to_numpy(), series.notna().to_numpy()
        out = np.where(held, kept.get_indexer(new)[codes], -1)
        return pd.Series(pd.Categorical.from_codes(
            out, kept, ordered=series.cat.ordered), index=series.index), \
            changed[codes] & held, lost[codes] & held

    inferred = pd.api.types.infer_dtype(series, skipna=True)
    can_hold = {
        "string": ["text"], "empty": ["text"], "boolean": ["bool"],
        "integer": ["number"], "floating": ["number"],
        "mixed-integer-float": ["number"], "decimal": ["decimal"],
        "datetime64": ["moment"], "datetime": ["moment"], "date": ["date"],
        "period": ["period"],
    }.get(inferred, ["text", "bool", "number", "decimal", "moment", "date"])

    def fold(value):
        return value.lower() if lower and isinstance(value, str) else value

    typed = {kind: ([fold(_as(find, kind, series.dtype)) for find, _ in pairs],
                    {key: repl for find, repl in mapped
                     if (key := fold(_as(find, kind, series.dtype))) is not None})
             for kind in can_hold}

    def put(repl, kind):
        value = None if repl is pd.NA else _as(repl, kind, series.dtype)
        if value is None and kind == "bool" and repl is not pd.NA:
            value = _as(repl, "number")         # true = 1
        return repl if value is None else value

    seen = {}

    def one(value):
        """`(what a cell becomes, whether a pair or lookup row knew it)`"""
        key = (type(value), value)
        if key in seen:
            return seen[key]
        knew = False
        for at, (find, repl) in enumerate(pairs):
            kind = _kind(value)
            # 5 = five makes text of a number, and five = six then finds it
            looked = typed[kind][0][at] if kind in typed else \
                fold(find) if kind == "text" else None
            if looked is not None and fold(value) == looked:
                value, knew = put(repl, kind), True
        kind = _kind(value)
        if kind in typed and fold(value) in typed[kind][1]:
            value, knew = put(typed[kind][1][fold(value)], kind), True
        seen[key] = value, knew
        return seen[key]

    # Only the cells that may be meant are looked at one by one.
    keys = [key for finds, rows in typed.values()
            for key in [*finds, *rows] if key is not None]
    held = series.notna().to_numpy(dtype=bool)
    maybe = series.isin(keys).to_numpy(dtype=bool) & held
    if lower and inferred in ("string", "mixed", "mixed-integer"):
        maybe = maybe | series.str.lower().isin(keys).to_numpy(dtype=bool)
    values = np.empty(len(series), dtype=object)
    hit = np.zeros(len(series), dtype=bool)
    for at, value in zip(np.flatnonzero(maybe),
                         series[maybe].astype(object).tolist()):
        values[at], hit[at] = one(value)
    lost = held & ~hit if unmatched else np.zeros(len(series), dtype=bool)
    if lost.any():
        rest = series[lost]
        types = list(map(type, rest)) if rest.dtype == object \
            else [type(rest.iloc[0])] * len(rest)
        instead = {held: put(default, _kind_of(held)) for held in set(types)}
        values[lost] = [instead[held] for held in types]
    if can_hold == ["number"] and series.dtype != object:
        for find, repl in pairs:
            if find.lower() == "nan":       # the blanks of a column of numbers
                values[~held], hit = put(repl, "number"), hit | ~held

    places = np.flatnonzero(hit | lost)
    if not len(places):
        return series, hit, lost
    new = _set(series, places, values[places])
    changed = np.zeros(len(series), dtype=bool)
    changed[places] = _differ(series.iloc[places], new.iloc[places])
    return new, changed, lost


def _differ(before, after):
    from flograph.core.amounts import whole_text

    return (whole_text(before).fillna("\x00").to_numpy()
            != whole_text(after).fillna("\x00").to_numpy())


def run(ctx, table, lookup=None):
    import pandas as pd

    from flograph.core import headings
    from flograph.core.amounts import whole_text

    p = ctx.params
    pairs = []
    for lineno, raw in enumerate(p["pairs"].splitlines(), 1):
        line = raw.strip()
        if line.startswith("#") and "=" in line:
            ctx.log(f"Line {lineno} starts with #, so it is a note and "
                    f"nothing is replaced by it: {line}")
        if not line or line.startswith("#"):
            continue
        find, sep, repl = line.partition("=")
        find = find.strip()
        if not sep or not find:
            raise ValueError(f"line {lineno}: expected 'find = replace', "
                             f"got {line!r}")
        repl = repl.strip()
        pairs.append((find, pd.NA if repl == "<NA>" else repl))
    mapped = _lookup_pairs(lookup)
    if not pairs and not mapped:
        raise ValueError("no replacements — one 'find = replace' per line, "
                         "or wire a table into 'lookup'")

    names = headings.find_all(table, p["columns"], ctx, each=True)
    # by place: a heading may be there twice
    places = table.columns.get_indexer_for(names) if names \
        else range(table.shape[1])

    mode = p["match"]
    flags = re.IGNORECASE if p["case_insensitive"] else 0
    unmatched = p.get("unmatched", "keep as is") if mode == "Whole cell" \
        else "keep as is"
    fallback = pd.NA if unmatched == "make missing" else p.get("default", "")
    result = table.copy(deep=False)
    changed = filled = 0

    for at in places:
        s = table.iloc[:, at]
        if mode == "Whole cell":
            new, other, lost = _whole_cells(
                s, pairs, mapped, bool(flags), unmatched != "keep as is",
                fallback)
            filled += int(lost.sum())
        else:
            new = before = whole_text(s)
            for find, repl in pairs + mapped:
                if not find:
                    continue        # it would match between all letters
                pat = find
                if mode != "Regex":         # C:\new holds no line break
                    pat = re.escape(find)
                    repl = repl if repl is pd.NA else repl.replace("\\", r"\\")
                new = new.str.replace(pat, "" if repl is pd.NA else repl,
                                      regex=True, flags=flags)
                if repl is pd.NA:
                    new = new.mask(new == "", pd.NA)
            other = _differ(before, new)
            if not other.any() \
                    and not pd.api.types.is_string_dtype(s):
                continue        # still numbers or dates, not text
        result.isetitem(at, new)
        changed += int(other.sum())

    ctx.log(f"{len(pairs)} rule(s)"
            + (f" + {len(mapped)} lookup row(s)" if mapped else "")
            + f" over {len(places)} column(s); {changed} cell(s) changed"
            + (f", {filled} unmatched" if filled else ""))
    return result
