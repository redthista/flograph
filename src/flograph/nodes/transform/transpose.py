"""Transpose

Flip the table on its diagonal — rows become columns and columns become
rows, the same as Power Query's *Transpose*. The usual reason is a table that
came in "wide", one row per metric and one column per period, when every node
downstream wants it the other way round.

By default the new columns are named positionally (`Column1`, `Column2`, …)
and the old column names are kept as a first column. Set *Use column as
headers* to promote one existing column's values to the new header row
instead, and *Keep headers as a column* to preserve the old names. A blank in
that column gets a positional name, as `Column2` for the second row.
"""
NODE = {
    "label": "Transpose",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "header_column", "type": "columns", "label": "Use column as headers",
     "default": "", "multi": False,
     "placeholder": "empty = Column1, Column2, …"},
    {"name": "keep_headers", "type": "bool", "label": "Keep headers as a column",
     "default": True},
    {"name": "headers_name", "type": "string", "label": "Name for that column",
     "default": "name"},
    {"name": "name_prefix", "type": "string", "label": "Positional name prefix",
     "default": "Column"},
]


def _headings(cells, prefix):
    """A column's cells as headings. A blank gets the name that Headers gives
    it: by its place, and with a number where a cell has that name."""
    from flograph.core.amounts import whole_text

    out = [text if text.strip() else "" for text in whole_text(cells).fillna("")]
    given = set(out)
    for i, text in enumerate(out):
        n = 0
        while not text or (n and text in given):
            text = f"{prefix}{i + 1}" + (f"_{n}" if n else "")
            n += 1
        out[i] = text
    return out


def run(ctx, table):
    from flograph.core.headings import find
    from flograph.core.losses import mark, showing
    from flograph.core.pairing import whole_safe

    p = ctx.params
    df = table

    if p["header_column"].strip():
        header_col = find(df, p["header_column"])
        new_cols = _headings(df[header_col], p["name_prefix"])
        df = df.drop(columns=[header_col])
        seen = set()
        twice = next((c for c in new_cols if c in seen or seen.add(c)), None)
        if twice is not None:
            raise showing(
                f"the values in {header_col!r} are not unique: "
                f"{mark(repr(twice))} is there more than once, and every new "
                f"column needs a heading of its own")
    else:
        new_cols = [f"{p['name_prefix']}{i + 1}" for i in range(len(df))]

    old_names = df.columns.tolist()
    result = df.T
    if "f" in {dtype.kind for dtype in result.dtypes} \
            and whole_safe(df) is not df:
        # among decimals, a whole number of 17 digits loses its last ones
        result = df.astype(object).T
    result.columns = new_cols
    result = result.reset_index(drop=True)

    if p["keep_headers"]:
        label = p["headers_name"].strip() or "name"
        if label in new_cols:
            raise ValueError(f"there is already the heading {label!r} — type "
                             f"another 'Name for that column'")
        result.insert(0, label, old_names)

    ctx.log(f"transposed to {result.shape[0]} rows × {result.shape[1]} columns")
    return result
