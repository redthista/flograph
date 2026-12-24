"""Unpivot

Melt a wide table into a long one: the retained columns
repeat on every row, each value column becomes (variable, value) pairs.

A column that is in neither box is left out, and the log names it. The two
new columns can't take the name of a retained one: its values would be gone.
"""
NODE = {
    "label": "Unpivot",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("long", "dataframe")],
}
PARAMS = [
    {"name": "id_columns", "type": "columns", "label": "Retained columns",
     "default": "", "placeholder": "comma separated"},
    {"name": "value_columns", "type": "columns", "label": "Value columns",
     "default": "", "placeholder": "empty = all others"},
    {"name": "var_name", "type": "string", "label": "Variable column name",
     "default": "variable"},
    {"name": "value_name", "type": "string", "label": "Value column name",
     "default": "value"},
]


def run(ctx, table):
    import numpy as np

    from flograph.core import headings

    p = ctx.params
    ids = headings.find_all(table, p["id_columns"], ctx)
    values = headings.find_all(table, p["value_columns"], ctx, each=True)
    names = [p["var_name"] or "variable", p["value_name"] or "value"]
    for name, box in zip(names, ("Variable", "Value")):
        if name in map(str, ids):
            raise ValueError(
                f"There is already a column {name!r} among the retained ones. "
                f"Choose another {box} column name")
    if names[0] == names[1]:
        raise ValueError(f"Both new columns would be called {names[0]!r}. "
                         f"Give one of them another name")

    # Only the chosen columns, and names nobody has until they are melted: a
    # column called value is nothing special.
    kept = table.columns.get_indexer_for(ids).tolist()
    melted = [at for at in (table.columns.get_indexer_for(values) if values
                            else range(table.shape[1])) if at not in kept]
    long = table.iloc[:, kept + melted].melt(
        id_vars=ids, var_name="\0variable", value_name="\0value")
    long.columns = [*ids, *names]
    # A year that is 2025.0 in the heading is 2025: as text among text, and a
    # number where all are. Spaces round a heading are not part of it.
    labels = [table.columns[at] for at in melted]
    text = any(isinstance(label, str) for label in labels)
    read = [label.strip() if isinstance(label, str)
            else headings.reads(label) if text else int(label)
            if isinstance(label, float) and label.is_integer() else label
            for label in labels]
    if list(map(repr, read)) != list(map(repr, labels)):
        long.isetitem(len(ids), np.repeat(np.array(read, dtype=object),
                                          len(table)))
    left = [headings.reads(label) for at, label in enumerate(table.columns)
            if at not in kept + melted]
    if left:
        ctx.log(f"Left out, as they are in neither box: "
                f"{headings.some(left, 10)}")
    ctx.log(f"{len(table)} rows -> {len(long)}")
    return long
