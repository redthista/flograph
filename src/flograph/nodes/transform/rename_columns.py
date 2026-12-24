"""Rename Columns

Rename columns: one `old = new` mapping per line.
Lines starting with # are ignored. A name that has an = in it, or starts
with #, goes in backticks.

A column is found by how its heading reads, so 2025 finds the column 2025
whether the file held a number or text. A new name that another column
already has stops the step: with two columns of one name, no later step could
tell them apart.
"""
import re

NODE = {
    "label": "Rename Columns",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "mapping", "type": "text", "label": "Renames (old = new)",
     "default": "", "placeholder": "revenue = revenue_usd\nunits = qty",
     "insert_columns": "mapping"},
]


def run(ctx, table):
    from flograph.core import conditions, headings

    mapping = {}
    for lineno, line in conditions.rule_lines(ctx.params["mapping"],
                                              table.columns, ctx):
        # a name may be written in backticks, the way Expression takes it
        parts = re.fullmatch(r"(`[^`]+`\s*|[^=]*)=(.*)", line)
        old, new = (s[1:-1] if len(s) > 1 and s[0] == s[-1] == "`" else s
                    for s in map(str.strip, parts.groups() if parts else ("", "")))
        if not old or not new:
            raise ValueError(f"line {lineno}: expected 'old = new', got {line!r}")
        mapping[headings.find(table, old)] = new
    if not mapping:
        raise ValueError("no renames given — one 'old = new' per line")
    names = [new if isinstance(new := mapping.get(label, label), str)
             else headings.reads(new) for label in table.columns]
    for label, new in mapping.items():
        if names.count(new) > 1:
            raise ValueError(
                f"There is already a column {new!r}, so "
                f"{headings.reads(label)!r} can't be called that too. Choose "
                f"another name, or rename the other column as well")
    ctx.log(f"renamed {len(mapping)} column(s)")
    return table.rename(columns=mapping)
