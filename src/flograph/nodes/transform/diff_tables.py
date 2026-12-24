"""Diff Tables

Compare two versions of the same table on a set of key columns and split the
difference into **added** (keys only in *new*), **removed** (keys only in
*old*), **changed** (keys in both, some non-key value differs) and
**unchanged**. The `summary` output is a one-row table with the four counts.

The **changed** frame carries every compared column twice — `col__old` and
`col__new` — so a downstream Show Table reads as a before/after list. Set
**Compare columns** to limit which non-key columns count as a change (blank =
all columns the two tables share). A column only one of them has is not
compared, and the log names it.

A blank equals a blank, and a difference in the last decimals of a sum is no
change. Text is compared as it is written. Where one table holds numbers and
the other the same column as text, the step stops and offers to put Convert
Types in front, as every row would show as changed. Dates held as text beside
real dates are read in the flow's order.

Use it on last-night's and tonight's snapshot to find exactly what moved:
price changes, status flips, new or retired records.
"""
NODE = {
    "label": "Diff Tables",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("old", "dataframe"), ("new", "dataframe")],
    "outputs": [
        ("added", "dataframe"),
        ("removed", "dataframe"),
        ("changed", "dataframe"),
        ("unchanged", "dataframe"),
        ("summary", "dataframe"),
    ],
}
PARAMS = [
    {"name": "keys", "type": "columns", "label": "Key columns",
     "default": "", "placeholder": "id  (comma separated)"},
    {"name": "compare", "type": "columns", "label": "Compare columns",
     "default": "", "placeholder": "empty = all shared non-key columns"},
]


def _in(side, what, table, setting):
    try:
        return what(table, setting)
    except ValueError as exc:
        raise ValueError(f"In the {side} table: {exc}") from None


def _keys_match(old, new, keys):
    """Stops where a key is numbers in one table and text in the other."""
    from flograph.core.pairing import KeysDiffer, held

    try:
        return held(old, new, keys, keys)
    except KeysDiffer as exc:
        for a, b in (("left table", "old table"), ("right table", "new table"),
                     ("right one", "new one")):
            exc.reword(lambda said, a=a, b=b: said.replace(a, b))
        if exc.fix:
            exc.fix["port"] = {"left": "old", "right": "new"}[exc.fix["port"]]
        raise


def _alike(ctx, name, old, new, key=False):
    """Two columns held the same way, so that their cells can be compared, or
    a stop that says which one to convert."""
    import pandas as pd
    from pandas.api.types import is_datetime64_any_dtype

    from flograph.core.amounts import NotNumbers, amounts, is_number
    from flograph.core.dates import to_dates
    from flograph.core.pairing import kind

    sides = {"old": old, "new": new}
    for side, cells in sides.items():
        if isinstance(cells.dtype, pd.CategoricalDtype):
            sides[side] = cells.astype(object).infer_objects()
    kinds = {side: kind(cells) for side, cells in sides.items()}
    for side, other in (("old", "new"), ("new", "old")):
        cells, there = sides[side], kinds[other]
        if not key and there == "numbers" and not is_number(cells) \
                and kinds[side] in ("text", "mixed"):
            if cells.dtype == object:   # real numbers in it are no trouble
                cells = cells[[isinstance(v, str) for v in cells]]
            try:
                amounts(cells, name, "sum")
            except NotNumbers as exc:
                if exc.fix:
                    exc.fix["port"] = side
                exc.reword(lambda said: (
                    f"'{name}' holds numbers in the {other} table and text in "
                    f"the {side} one, so the same amount would show as changed. "
                    + said.replace("in front of this one",
                                   f"in front of the {side} table")))
                raise
        if there == "dates" and (kinds[side] == "text" or (
                kinds[side] == "dates" and old.dtype != new.dtype)):
            try:
                sides[side] = to_dates(cells, name, ctx)
            except ValueError as exc:
                if getattr(exc, "fix", None):
                    exc.fix["port"] = side
                raise
    zones = [cells.dt.tz is None for cells in sides.values()
             if is_datetime64_any_dtype(cells.dtype)]
    if set(zones) == {True, False}:
        raise ValueError(
            f"'{name}' has a time zone in one table and none in the other, so "
            f"they can't be compared. Make them the same where they come from")
    return sides["old"], sides["new"]


def _same(name, old, new):
    """Whether the cells of two columns, row by row, say the same."""
    import numpy as np
    from pandas.api.types import is_integer_dtype

    from flograph.core.amounts import is_number, read
    from flograph.core.pairing import blank

    gone = blank(old).to_numpy(), blank(new).to_numpy()
    same, both = gone[0] & gone[1], ~(gone[0] | gone[1])
    old, new = old[both], new[both]
    if is_number(old) and is_number(new):
        old, new = (cells if is_integer_dtype(cells.dtype)
                    else read(cells, whole=True) for cells in (old, new))
        if not (is_integer_dtype(old.dtype) and is_integer_dtype(new.dtype)):
            a, b = (cells.to_numpy(dtype=float) for cells in (old, new))
            with np.errstate(invalid="ignore"):
                apart = np.abs(a - b)
                # 0.1 + 0.2 is 0.3, and half a penny is never rounding
                same[both] = (a == b) | (apart < 0.005) & (
                    apart <= 1e-12 * np.maximum(np.abs(a), np.abs(b)))
            return same
    elif old.dtype != new.dtype:
        old, new = old.astype(object), new.astype(object)
    same[both] = (old == new).to_numpy(dtype=bool)
    return same


def run(ctx, old, new):
    import numpy as np
    import pandas as pd

    from flograph.core.headings import align, find_all, twins
    from flograph.core.pairing import as_text, blank, codes

    if not (ctx.params.get("keys") or "").strip(" ,"):
        raise ValueError("no key columns — set 'Key columns' to the column(s) "
                         "that identify a row across both tables")
    # A column has one heading in both, however each table spells it.
    old, new = (table.reset_index(drop=True) for table in align(
        [old, new], ["old", "new"], ctx.log))
    keys = _in("old", find_all, old, ctx.params["keys"])
    _in("new", find_all, new, ctx.params["keys"])

    shared = [c for c in old.columns if c in new.columns and c not in keys]
    if (ctx.params.get("compare") or "").strip(" ,"):
        compare = _in("old", find_all, old, ctx.params["compare"])
        unknown = [c for c in compare if c not in shared]
        if unknown:
            raise ValueError(f"compare column(s) {unknown} are not shared "
                             f"non-key columns (shared: {shared or 'none'})")
        shared = compare
    for side, table in (("old", old), ("new", new)):
        _in(side, twins, table, shared)

    # One number for each key, the same in both tables.
    holds = _keys_match(old, new, keys)
    theirs, ours = old[keys].copy(), new[keys].copy()
    for at, name in enumerate(keys):
        pair = _alike(ctx, name, theirs[name], ours[name], key=True)
        for table, cells in zip((theirs, ours), pair):
            table.isetitem(at, cells.mask(blank(cells)))
    in_old, in_new = codes(theirs, ours)
    if len(set(in_old)) < len(old) or len(set(in_new)) < len(new):
        raise ValueError("the key columns are not unique — a diff needs one "
                         "row per key on each side")
    if any("mixed" in both for both in holds):
        found = np.isin(in_old, in_new).sum()
        more = np.isin(*codes(theirs.apply(as_text),
                              ours.apply(as_text))).sum() - found
        if more > 0:
            ctx.log(f"{more:,} more rows would match if numbers and the same "
                    f"numbers held as text were equal. Put Convert Types in "
                    f"front of both tables, with "
                    f"{' and '.join(map(str, keys))} as string.")

    # The rows of both, in the old table's order.
    place = np.full(max(in_old.max(initial=-1), in_new.max(initial=-1)) + 1, -1)
    place[in_new] = np.arange(len(new))
    at_new = place[in_old]
    at_old = np.flatnonzero(at_new >= 0)
    at_new = at_new[at_old]

    names = np.full(len(at_old), "", dtype=object)
    for name in shared if len(at_old) else ():
        ctx.check_cancelled()
        a, b = _alike(ctx, name, old[name], new[name])
        differs = ~_same(name, a.iloc[at_old].reset_index(drop=True),
                         b.iloc[at_new].reset_index(drop=True))
        names[differs] += f", {name}"
    differs = names != ""
    was, now = old.iloc[at_old[differs]], new.iloc[at_new[differs]]
    columns = {name: now[name].array for name in keys}
    for name in shared:
        columns[f"{name}__old"] = was[name].array
        columns[f"{name}__new"] = now[name].array
    columns["_changed"] = [text[2:] for text in names[differs]]
    changed = pd.DataFrame(columns, columns=list(columns))

    added = new[~np.isin(in_new, in_old)].reset_index(drop=True)
    removed = old[~np.isin(in_old, in_new)].reset_index(drop=True)
    unchanged = new.iloc[at_new[~differs]].reset_index(drop=True)

    summary = pd.DataFrame([{
        "added": len(added), "removed": len(removed),
        "changed": len(changed), "unchanged": len(unchanged),
    }])
    ctx.log(f"+{len(added)}  -{len(removed)}  ~{len(changed)}  "
            f"={len(unchanged)}")
    return {"added": added, "removed": removed, "changed": changed,
            "unchanged": unchanged, "summary": summary}
