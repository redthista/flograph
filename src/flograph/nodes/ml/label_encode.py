"""Label Encode

Swap each value of a text column for a whole number — `bronze`, `gold`,
`silver` become 0, 1, 2 (in sorted order) — and keep the key, so numbers a
model predicts can be turned back into words.

Leave **Columns** empty to encode every text column. A missing cell becomes
**Missing as** (−1 by default).

**mappings** holds the key for every column. Wire it into the **mappings**
input of another Label Encode and that node uses the same key rather than
making its own — set **Direction** to *decode* there to turn codes back into
labels, which is how a model's predictions get their class names back. A
value the key doesn't have encodes as *Missing as*, and a code it doesn't
have decodes as missing; the step says how many there were.
"""
NODE = {
    "label": "Label Encode",
    "category": "ML",
    "version": "1.1",
    "inputs": [("table", "dataframe"),
               ("mappings", "object", {"optional": True,
                                       "suggest": ["flograph.ml.label_encode"]})],
    "outputs": [("encoded", "dataframe"), ("mappings", "object")],
}
PARAMS = [
    {"name": "direction", "type": "choice", "label": "Direction",
     "options": ["encode", "decode"], "default": "encode"},
    {"name": "columns", "type": "columns", "label": "Columns",
     "default": "", "placeholder": "empty = every text column (or every "
                                   "column the key has)"},
    {"name": "missing_value", "type": "int", "label": "Missing as",
     "default": -1},
]

_KIND = "flograph.labels"


def _coded(cells, codes):
    """Each cell's code by the key, None where the key has none for it. A
    number may have been a whole one when the key was made, and not now."""
    import re

    from flograph.core.amounts import is_number

    text = cells.astype("object").where(cells.notna(), None).map(
        lambda v: None if v is None else str(v))
    found = text.map(codes)
    if is_number(cells) and (found.isna() & text.notna()).any():
        def whole(t):
            return re.sub(r"\.0$", "", t)

        found = found.fillna(text.map(whole, na_action="ignore").map(
            {whole(level): code for level, code in codes.items()}))
    return found


def _is_text(cells):
    """Neither dates nor numbers, such as Decimals in an object column."""
    from pandas.api.types import (infer_dtype, is_datetime64_any_dtype,
                                  is_numeric_dtype)

    from flograph.core.amounts import is_number

    if is_numeric_dtype(cells) or is_datetime64_any_dtype(cells):
        return False
    return not (cells.dtype == object and is_number(cells)
                and infer_dtype(cells, skipna=True) != "boolean")


def _say_unknown(ctx, column, cells, unknown, became):
    """Which values the wired key had nothing for."""
    if unknown.any():
        some = ", ".join(f"'{v}'" for v in
                         list(dict.fromkeys(cells[unknown].map(str)))[:3])
        ctx.lost(f"{int(unknown.sum()):,} of {int(cells.notna().sum()):,} "
                 f"values in '{column}' are not in the wired key and became "
                 f"{became}, such as {some}.")


def run(ctx, table, mappings=None):
    from flograph.core.headings import (find, find_all, heading_text, reads,
                                        twins)

    p = ctx.params
    if mappings is not None and not (isinstance(mappings, dict)
                                     and mappings.get("kind") == _KIND):
        raise ValueError("'mappings' takes the mappings output of another "
                         "Label Encode")
    key = dict(mappings["columns"]) if mappings is not None else {}
    decode = p["direction"] == "decode"
    if decode and mappings is None:
        raise ValueError("decoding needs the key — wire the mappings output "
                         "of the Label Encode that made the codes")

    # The key has a column by the heading it had when the key was made.
    keyed = {reads(c): c for c in key}
    have = set(map(reads, table.columns))
    columns = find_all(table, p["columns"], ctx)
    if not columns and key:
        columns = [find(table, heading_text(c)) for c in key
                   if reads(c) in have]
    elif not columns:
        twins(table, table.columns)
        columns = [c for c in table.columns if _is_text(table[c])]
    if not columns and len(table):
        raise ValueError("no columns to encode — name them in 'Columns'")

    out = table.copy(deep=False)
    blank = int(p["missing_value"])
    sizes = []
    for c in columns:
        cells = table[c]
        own = c if c in key else keyed.get(reads(c), c)
        if own not in key:
            if decode:
                raise ValueError(f"the key has no column '{c}'")
            levels = sorted(cells.dropna().astype(str).unique().tolist())
            key[own] = {level: i for i, level in enumerate(levels)}
        if decode:
            out[c] = found = cells.map(
                {code: label for label, code in key[own].items()})
        else:
            found = _coded(cells, key[own])
            out[c] = found.fillna(blank).astype("int64")
        unknown = found.isna() & cells.notna()
        if decode:
            unknown &= cells != blank       # what a blank was encoded as
        _say_unknown(ctx, c, cells, unknown, "blank" if decode else blank)
        sizes.append(f"{c} ({len(key[own])})")

    ctx.log(("decoded " if decode else "encoded ") + ", ".join(sizes))
    return {"encoded": out, "mappings": {"kind": _KIND, "columns": key}}
