"""Select Columns

Keep (or drop) the listed columns. A column listed twice is kept once.
"""
NODE = {
    "label": "Select Columns",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "columns", "type": "columns", "label": "Columns",
     "default": "", "placeholder": "comma separated"},
    {"name": "mode", "type": "choice", "label": "Mode",
     "options": ["keep", "drop"], "default": "keep"},
]


def run(ctx, table):
    from flograph.core import headings

    names = headings.find_all(table, ctx.params["columns"], ctx, each=True)
    if not names:
        raise ValueError("no columns listed")
    if ctx.params["mode"] == "keep":
        return table[names]
    return table.drop(columns=names)
