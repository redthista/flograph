"""Split Column

Split one text column into several, the way Power Query's *Split Column*
does: by a delimiter (at every occurrence, or just the first / last one), by
a fixed number of characters, or at explicit character positions. The pieces
land in new columns beside the original, or — with *Split into* set to
*Rows* — as extra rows with every other value repeated.

*Number of columns* left at 0 makes as many columns as the widest value
needs; set to N and every row gets exactly N (short ones padded, extra
pieces dropped) — a stable schema for whatever comes next. With 2 or more, the
step says how many rows had pieces dropped.

A whole number is split as it is written, 1001 and not 1001.0.
"""
NODE = {
    "label": "Split Column",
    "category": "Transform",
    "version": "1.2",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "column", "type": "columns", "label": "Column", "default": "",
     "multi": False},
    {"name": "split_by", "type": "choice", "label": "Split by",
     "options": ["Delimiter", "Number of characters", "Positions"],
     "default": "Delimiter"},
    {"name": "split_at", "type": "choice", "label": "Split at",
     "options": ["Each occurrence", "Left-most", "Right-most"],
     "default": "Each occurrence"},
    {"name": "delimiter", "type": "string", "label": "Delimiter",
     "default": ",", "placeholder": "e.g. , or ' - '"},
    {"name": "char_count", "type": "int", "label": "Number of characters",
     "default": 1, "min": 1},
    {"name": "positions", "type": "string", "label": "Positions",
     "default": "", "placeholder": "e.g. 3, 7"},
    {"name": "name_prefix", "type": "string", "label": "New column prefix",
     "default": "", "placeholder": "empty = <column>."},
    {"name": "max_columns", "type": "int", "label": "Number of columns",
     "default": 0, "min": 0, "placeholder": "0 = as many as needed"},
    {"name": "split_into", "type": "choice", "label": "Split into",
     "options": ["Columns", "Rows"], "default": "Columns"},
    {"name": "keep_original", "type": "bool", "label": "Keep original column",
     "default": False},
]


def _parse_positions(raw):
    parts = (raw or "").replace(",", " ").split()
    try:
        nums = sorted({int(x) for x in parts})
    except ValueError:
        raise ValueError(
            "'Positions' must be whole numbers separated by commas, e.g. 3, 7")
    nums = [n for n in nums if n > 0]
    if not nums:
        raise ValueError("'Positions' needs at least one positive number")
    return nums


def _by_positions(text, cuts):
    if not isinstance(text, str):
        return []
    bounds = [0] + [c for c in cuts if c < len(text)] + [len(text)]
    return [text[a:b] for a, b in zip(bounds, bounds[1:])]


def _by_count(text, n, at):
    if not isinstance(text, str):
        return []
    if at == "Left-most":
        return [text[:n], text[n:]] if len(text) > n else [text, ""]
    if at == "Right-most":
        return [text[:-n], text[-n:]] if len(text) > n else ["", text]
    return [text[i:i + n] for i in range(0, len(text), n)] or [""]


def _unique(name, seen):
    candidate, i = name, 2
    while candidate in seen:
        candidate, i = f"{name}_{i}", i + 1
    seen.add(candidate)
    return candidate


def run(ctx, table):
    import numpy as np
    import pandas as pd

    from flograph.core import headings
    from flograph.core.amounts import whole_text
    from flograph.core.losses import examples

    p = ctx.params
    if not p["column"].strip():
        raise ValueError(
            "no column selected — set 'Column' in the node's properties")
    column = headings.find(table, p["column"])

    mode = p["split_by"]
    at = p["split_at"]
    # at a point, 12.0 is meant to come apart as 12.5 does
    s = table[column].astype("string") \
        if mode == "Delimiter" and "." in p["delimiter"] \
        else whole_text(table[column])
    usual = 1 if at == "Each occurrence" else 2     # columns, with no rows

    if mode == "Delimiter":
        delim = p["delimiter"]
        if delim == "":
            raise ValueError("'Delimiter' is empty — set the text to split on")
        if at == "Left-most":
            lists = s.str.split(delim, n=1, regex=False)
        elif at == "Right-most":
            lists = s.str.rsplit(delim, n=1)
        else:
            lists = s.str.split(delim, regex=False)
    elif mode == "Number of characters":
        n = int(p["char_count"])
        if n < 1:
            raise ValueError("'Number of characters' must be at least 1")
        lists = s.astype(object).map(lambda t: _by_count(t, n, at))
    elif mode == "Positions":
        cuts = _parse_positions(p["positions"])
        lists = s.astype(object).map(lambda t: _by_positions(t, cuts))
        usual = len(cuts) + 1
    else:
        raise ValueError(f"unknown 'Split by' mode: {mode!r}")

    lists = lists.map(lambda v: list(v) if isinstance(v, list) else [])

    called = column.strip() if isinstance(column, str) \
        else headings.reads(column)
    prefix = p["name_prefix"].strip() or f"{called}."
    keep = bool(p["keep_original"])
    result = table.copy(deep=False)

    if p["split_into"] == "Rows":
        pieces = lists.reset_index(drop=True).explode()
        work = table.iloc[pieces.index].reset_index(drop=True)
        pieces = pieces.astype("string").array
        if keep:
            work[_unique(prefix.rstrip(".") or f"{called}_part",
                         set(work.columns))] = pieces
        else:
            work.isetitem(work.columns.get_loc(column), pieces)
        ctx.log(f"split {column!r} by {mode.lower()} into "
                f"{len(work)} rows (was {len(result)})")
        return work

    fixed = int(p["max_columns"])
    if fixed > 0:
        width = fixed  # exactly this many — pad short rows, drop the overflow
    else:
        width = max((len(v) for v in lists), default=0)
    if width == 0 and not len(table):
        width = usual
    if width == 0:
        raise ValueError(f"nothing to split — every value in {column!r} was empty")

    cut = np.array([any(v[width:]) for v in lists], dtype=bool)
    if cut.any():
        # the first piece alone is asked for; that a row had a fourth, only
        # this step knows
        (ctx.lost if width > 1 else ctx.log)(
            f"{int(cut.sum()):,} of {len(table):,} values in '{called}' have "
            f"more than {width} piece{'' if width == 1 else 's'}, and the rest "
            f"was left out, such as {examples(s[cut])}. Set Number of columns "
            f"to 0 to keep them all.")

    seen = set(result.columns)
    if not keep:
        seen.discard(column)
    names = [_unique(f"{prefix}{i + 1}", seen) for i in range(width)]

    insert_at = result.columns.get_loc(column)
    if keep:
        insert_at += 1
    else:
        result = result.drop(columns=[column])

    for offset, cn in enumerate(names):
        values = [v[offset] if offset < len(v) else pd.NA for v in lists]
        result.insert(min(insert_at + offset, result.shape[1]), cn,
                      pd.array(values, dtype="string"))

    ctx.log(f"split {column!r} by {mode.lower()} into {width} columns: "
            f"{', '.join(names)}")
    return result
