"""Join

Put two tables side by side: each left row gets the columns of the right rows
with the same value in the key. **Join type** says which rows stay when there
is no match: *left* keeps every left row, *right* every right row, *outer*
both, *inner* neither.

**Keys.** Name them once under *Shared key columns* when both tables call them
the same, or once for each side when the names differ. With nothing filled in,
the one column the tables share is used; if they share several, the step stops
and asks which.

**A blank key matches nothing**, so an order without a customer does not get
the details of a customer without a name. With several key columns, one blank
is enough. Tick **Blank keys match each other** to pair them after all.

**A key that is on the right more than once** repeats the left row, and a
total of a left column then counts it more than once. The log says how many
rows that happened to, how many found no match, and how many had a blank key.
**Check cardinality** stops the step instead.

A key that is numbers in one table and text in the other can't match anything,
so the step stops and says which side to convert.
"""
NODE = {
    "label": "Join",
    "category": "Transform",
    "version": "1.2",
    "inputs": [("left", "dataframe"), ("right", "dataframe")],
    "outputs": [("joined", "dataframe")],
}
PARAMS = [
    {"name": "how", "type": "choice", "label": "Join type",
     "options": ["inner", "left", "right", "outer"], "default": "left",
     "section": "Join"},
    {"name": "on", "type": "columns", "label": "Shared key columns",
     "default": "", "section": "Key columns",
     "placeholder": "in both tables; or fill in the two boxes below"},
    {"name": "left_on", "type": "columns", "label": "Left key columns",
     "default": "", "section": "Key columns",
     "placeholder": "from the left table, when the names differ"},
    {"name": "right_on", "type": "columns", "label": "Right key columns",
     "default": "", "section": "Key columns",
     "placeholder": "from the right table, in the same order"},
    {"name": "match_blanks", "type": "bool",
     "label": "Blank keys match each other", "default": False,
     "section": "Key columns"},
    {"name": "suffixes_left", "type": "string", "label": "Left suffix",
     "default": "_left", "section": "Options",
     "placeholder": "added to a column name both tables share"},
    {"name": "suffixes_right", "type": "string", "label": "Right suffix",
     "default": "_right", "section": "Options",
     "placeholder": "added to a column name both tables share"},
    {"name": "indicator", "type": "bool", "label": "Add merge indicator",
     "default": False, "section": "Options"},
    {"name": "validate", "type": "choice", "label": "Check cardinality",
     "options": ["", "one_to_one", "one_to_many", "many_to_one",
                 "many_to_many"],
     "default": "", "unset_label": "Don't check", "section": "Validation"},
]


def _keys(ctx, left, right):
    """(the left table's key columns, the right table's)."""
    from flograph.core import headings
    from flograph.core.pairing import find_keys

    p = ctx.params
    on, on_left, on_right = (
        (p.get(name) or "").strip(" ,") for name in ("on", "left_on",
                                                     "right_on"))
    if on_left or on_right:
        if not (on_left and on_right):
            raise ValueError("Fill in both 'Left key columns' and 'Right key "
                             "columns', or name the keys once under 'Shared "
                             "key columns'.")
        if on:
            ctx.log("Shared key columns was passed over: the left and right "
                    "key columns are filled in as well")
        keys = find_keys(left, right, on_left, on_right, ctx)
        if len(keys[0]) != len(keys[1]):
            raise ValueError(f"'Left key columns' lists {len(keys[0])} and "
                             f"'Right key columns' {len(keys[1])}. List as "
                             f"many in both, in the same order.")
        return keys
    if on:
        return find_keys(left, right, on, ctx=ctx)

    # a heading both tables spell alike, or else one that reads the same
    ours, theirs = ([headings.reads(c) for c in table.columns]
                    for table in (left, right))
    alike = {str(c) for c in right.columns}.intersection(
        map(str, left.columns))
    done = {headings.reads(c) for c in alike}
    shared = list(dict.fromkeys(
        headings.join([name if ours.count(name) == theirs.count(name) == 1
                       else str(c)])
        for c, name in zip(left.columns, ours) if str(c) in alike
        or name in theirs and name not in done))
    if not shared:
        raise ValueError("No key columns are set, and the tables have no "
                         "column in common. Choose the ones to match under "
                         "'Left key columns' and 'Right key columns'.")
    if len(shared) > 1:
        raise ValueError(
            f"No key columns are set. Both tables have "
            f"{', '.join(shared[:-1])} and {shared[-1]}: choose the ones that "
            f"say which rows belong together under 'Shared key columns'.")
    ctx.log(f"no key columns set: matched by {shared[0]}, the one column "
            f"both tables have")
    return find_keys(left, right, shared[0])


def _rows(count, side):
    return f"{count:,} {side} row{'' if count == 1 else 's'}"


def _check(table, keys, side, validate, match_blanks):
    """Stops if two rows of a table that should have each key once share it."""
    from flograph.core.pairing import blank_rows
    cells = table[keys]
    if not match_blanks:
        cells = cells[~blank_rows(table, keys)]
    again = int(cells.duplicated(keep=False).sum())
    if again:
        raise ValueError(
            f"Check cardinality is {validate}, but {_rows(again, side)} have "
            f"the same {' and '.join(map(str, keys))} as another. Remove the "
            f"repeats from the {side} table, or choose another check.")


def run(ctx, left, right):
    from flograph.core import headings
    from flograph.core.pairing import pair

    p = ctx.params
    left_on, right_on = _keys(ctx, left, right)
    if not (p.get("left_on") or "").strip(" ,"):
        # one key under one name, however each table spells it
        others = {str(c) for c in right.columns if c not in right_on}
        for a, b in zip(left_on, right_on):
            if str(a) in others:
                raise ValueError(
                    f"The right table has both {headings.join([a])} and "
                    f"{headings.join([b])}. Choose the two columns to match "
                    f"under 'Left key columns' and 'Right key columns'.")
        right = right.rename(columns={
            b: a for a, b in zip(left_on, right_on) if a != b or
            type(a) is not type(b)})
        right_on = left_on
    match_blanks = bool(p.get("match_blanks", False))
    validate = p.get("validate") or ""
    if validate in ("one_to_one", "one_to_many"):
        _check(left, left_on, "left", validate, match_blanks)
    if validate in ("one_to_one", "many_to_one"):
        _check(right, right_on, "right", validate, match_blanks)

    joined, rows = pair(
        left, right, left_on, right_on, p["how"],
        suffixes=(p["suffixes_left"], p["suffixes_right"]),
        match_blanks=match_blanks, indicator=bool(p.get("indicator")))

    names = " and ".join(map(str, left_on))
    said = [f"{rows.left_rows:,} left and {_rows(rows.right_rows, 'right')} "
            f"made {rows.rows:,}"]
    if rows.left_unmatched:
        said.append(f"{_rows(rows.left_unmatched, 'left')} found no match")
    if rows.right_unused:
        said.append(f"{_rows(rows.right_unused, 'right')} not used")
    ctx.log("; ".join(said))
    if rows.left_repeated:
        ctx.log(f"{_rows(rows.left_repeated, 'left')} matched more than one "
                f"right row, so a total of a left column counts "
                f"{'it' if rows.left_repeated == 1 else 'them'} more than "
                f"once. Remove the repeats from the right table, or set "
                f"Check cardinality to stop at them.")
    if not match_blanks and (rows.left_blank or rows.right_blank):
        blanks = [f"{_rows(count, side)} without {' or '.join(map(str, keys))}"
                  for count, side, keys in (
                      (rows.left_blank, "left", left_on),
                      (rows.right_blank, "right", right_on)) if count]
        ctx.log(f"{', '.join(blanks)}: a blank matches nothing. Tick Blank "
                f"keys match each other if it should.")
    if rows.would_match:
        ctx.log(f"{_rows(rows.would_match, 'left')} more would match if "
                f"numbers and the same numbers held as text were equal. Put "
                f"Convert Types in front of both tables, with {names} as "
                f"string.")
    if rows.left_rows and rows.right_rows and not rows.matched:
        ctx.lost(f"None of the {_rows(rows.left_rows, 'left')} has a match in "
                 f"the right table by {names}. Check capitals, spaces and "
                 f"which columns are matched.")
    return joined
