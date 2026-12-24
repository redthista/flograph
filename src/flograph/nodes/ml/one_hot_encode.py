"""One-Hot Encode

Turn a text column into a set of 0/1 columns, one per value — `city` becomes
`city_Leeds`, `city_York`, … — which is how a model that only reads numbers
can use a category.

Leave **Columns** empty to encode every text column. **Drop first** leaves
out one value per column (it is the row where all the others are 0), which a
linear or logistic model needs to avoid two columns saying the same thing;
tree models don't mind either way.

**encoder** remembers which columns were made. Wire it into the **encoder**
input of a second One-Hot Encode — the one on your test or new rows — and it
makes exactly the same columns in the same order, so the model sees what it
was trained on. A value the encoder never saw is, by **Unknown values**,
all zeros (*ignore*, and the step says how many there were) or an error.
"""
NODE = {
    "label": "One-Hot Encode",
    "category": "ML",
    "version": "1.1",
    "inputs": [("table", "dataframe"),
               ("encoder", "object", {"optional": True,
                                      "suggest": ["flograph.ml.one_hot_encode"]})],
    "outputs": [("table", "dataframe"), ("encoder", "object")],
}
PARAMS = [
    {"name": "columns", "type": "columns", "label": "Columns",
     "default": "", "placeholder": "empty = every text column"},
    {"name": "drop_first", "type": "bool", "label": "Drop first",
     "default": False},
    {"name": "handle_unknown", "type": "choice", "label": "Unknown values",
     "options": ["ignore", "error"], "default": "ignore"},
]

_KIND = "flograph.onehot"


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
                 f"values in '{column}' are not in the wired encoder and "
                 f"became {became}, such as {some}.")


def _levels(series):
    values = series.dropna().astype(str).unique().tolist()
    return sorted(values)


def run(ctx, table, encoder=None):
    import pandas as pd

    from flograph.core.headings import (find, find_all, heading_text, reads,
                                        twins)

    p = ctx.params
    if encoder is not None:
        if not (isinstance(encoder, dict) and encoder.get("kind") == _KIND):
            raise ValueError("'encoder' takes the encoder output of another "
                             "One-Hot Encode")
        plan = encoder
    else:
        columns = find_all(table, p["columns"], ctx)
        if not columns:
            twins(table, table.columns)
            columns = [c for c in table.columns if _is_text(table[c])]
        if not columns and len(table):
            raise ValueError("no text columns to encode — name them in "
                             "'Columns'")
        drop = bool(p["drop_first"])
        plan = {"kind": _KIND, "columns": {}}
        for c in columns:
            levels = _levels(table[c])
            plan["columns"][c] = levels[1:] if drop else levels
        plan["all"] = {c: _levels(table[c]) for c in columns}

    have = set(map(reads, table.columns))
    missing = [c for c in plan["columns"] if reads(c) not in have]
    if missing:
        raise ValueError(f"the encoder was made for columns this table "
                         f"doesn't have: {missing}")

    pieces, made, own = [], 0, []
    for c, levels in plan["columns"].items():
        own.append(find(table, heading_text(c)))
        cells = table[own[-1]]
        # "all" includes the level Drop first left out: it is known
        known = plan.get("all", {}).get(c, levels)
        text = _coded(cells, {level: level for level in known})
        unknown = text.isna() & cells.notna()
        if unknown.any() and p["handle_unknown"] == "error":
            some = sorted(set(cells[unknown].map(str)))
            from flograph.core.losses import mark, showing

            raise showing(f"'{c}' has values the encoder never saw: "
                          f"{mark(some[:5])}")
        _say_unknown(ctx, c, cells, unknown, "all zeros")
        block = pd.DataFrame(
            {f"{heading_text(c)}_{level}": (text == level).astype("int8")
             for level in levels}, index=table.index)
        pieces.append(block)
        made += len(levels)

    rest = table.drop(columns=own)
    taken = set(map(heading_text, rest.columns))
    for block in pieces:
        for heading in block.columns:
            if heading in taken:
                raise ValueError(
                    f"The new column '{heading}' would have the same heading "
                    f"as another one. Give one of them another name with "
                    f"Rename Columns first.")
            taken.add(heading)
    out = pd.concat([rest] + pieces, axis=1)
    ctx.log(f"{len(plan['columns'])} column(s) -> {made} indicator "
            f"column(s)" + (" with the wired encoder" if encoder is not None
                            else ""))
    return {"table": out, "encoder": plan}
