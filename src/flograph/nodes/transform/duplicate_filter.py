"""Duplicate Row Filter

Remove duplicate rows, judged over all columns
or a subset. Keep the first or last occurrence, or drop every row that has
a duplicate.
"""
NODE = {
    "label": "Duplicate Row Filter",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("unique", "dataframe"), ("duplicates", "dataframe")],
}
PARAMS = [
    {"name": "columns", "type": "columns", "label": "Compare columns",
     "default": "", "placeholder": "empty = all columns"},
    {"name": "keep", "type": "choice", "label": "Keep",
     "options": ["first", "last", "none"], "default": "first"},
]


def run(ctx, table):
    from flograph.core.headings import find_all

    subset = find_all(table, ctx.params["columns"], ctx, each=True)
    keep = ctx.params["keep"]
    mask = table.duplicated(subset=subset or None,
                            keep=False if keep == "none" else keep)
    ctx.log(f"removed {int(mask.sum())} of {len(table)} rows as duplicates")
    return {"unique": table[~mask], "duplicates": table[mask]}
