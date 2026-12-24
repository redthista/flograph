"""Sort

Sort rows by one or more columns. Blank cells come last either way.

Dates held as text are put in order by time, and stay as they were written.
A few cells that are no dates (TBC) come after them, and the step says so.
Where numbers held as text would come in another order than the numbers do
(10 before 9), the step stops and offers to put Convert Types in front, also
if there are a few words (TBC) among them. If they are codes, and the
alphabet is what you want, set **Numbers held as text** to *sort as text*.
With a code such as 10A among them they go by the alphabet in any case, and
the step says so.
"""
NODE = {
    "label": "Sort",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "by", "type": "columns", "label": "Sort by",
     "default": "", "placeholder": "comma separated"},
    {"name": "descending", "type": "bool", "label": "Descending",
     "default": False},
    {"name": "text_numbers", "type": "choice",
     "label": "Numbers held as text",
     "options": ["stop and say so", "sort as text"],
     "default": "stop and say so"},
]


def run(ctx, table):
    from flograph.core.amounts import rows_in_order
    from flograph.core.headings import find_all

    by = find_all(table, ctx.params["by"], ctx)
    if not by:
        raise ValueError("no sort columns listed")
    return table.iloc[rows_in_order(
        table, by, ctx.params["descending"], ctx,
        as_text=ctx.params.get("text_numbers") == "sort as text").index]
