"""Fill

Fill the blanks in a column from the nearest value that isn't blank — Power
Query's *Fill Down* and *Fill Up*. The classic use is a spreadsheet where a
label was written once and left blank on the rows beneath it ("North" on the
first row of the region, then empty for the next five); Fill Down turns that
back into a real column you can group on.

*Down* carries each value forward onto the blank rows below it; *Up* carries
it backward onto the blanks above. Leave *Columns* empty to fill every
column. Only missing values are touched — a cell that already has a value is
never overwritten. The log has the number of cells filled in each column.
"""
NODE = {
    "label": "Fill",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "direction", "type": "choice", "label": "Direction",
     "options": ["Down", "Up"], "default": "Down"},
    {"name": "columns", "type": "columns", "label": "Columns", "default": "",
     "placeholder": "empty = every column"},
    {"name": "treat_blank_as_missing", "type": "bool",
     "label": "Treat empty text as blank", "default": True},
]


def run(ctx, table):
    from flograph.core import headings
    from flograph.core.pairing import blank

    p = ctx.params
    names = headings.find_all(table, p["columns"], ctx, each=True)
    # by place: a heading may be there twice
    places = table.columns.get_indexer_for(names) if names \
        else range(table.shape[1])

    down = p["direction"] == "Down"
    result = table.copy(deep=False)
    counts = []
    for at in places:
        s = table.iloc[:, at]
        if p["treat_blank_as_missing"]:
            empty_text = blank(s) & s.notna()
            if empty_text.any():
                s = s.mask(empty_text)
        filled = s.ffill() if down else s.bfill()
        result.isetitem(at, filled)
        count = int(s.isna().sum() - filled.isna().sum())
        if count:
            counts.append(f"{headings.reads(table.columns[at])} {count:,}")

    ctx.log(f"filled {p['direction'].lower()} on {len(places)} column(s)"
            + (f": {headings.some(counts, 10)}" if counts else ""))
    return result
