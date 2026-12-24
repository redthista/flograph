"""Statistics

Summary statistics per column: count, mean, std,
min/max, quartiles — pandas describe() as a table, one row per statistic.

Amounts and dates held as text have none of these, and the log names them:
Convert Types turns them into numbers or dates.
"""
NODE = {
    "label": "Statistics",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("stats", "dataframe")],
}
PARAMS = [
    {"name": "include", "type": "choice", "label": "Columns",
     "options": ["numeric only", "all"], "default": "numeric only"},
]


def _held_as_text(series):
    """An example, if a column holds amounts or dates as text."""
    from flograph.core.amounts import BLANK_WORDS, look
    from flograph.core.dates import DAY, MONTH, one

    k = look(series.dropna().iloc[:1000])
    if k.kind in ("plain", "marked", "mixed"):
        return k.example
    if k.kind != "words":
        return ""
    texts = [v for v in dict.fromkeys(map(str, series.dropna().iloc[:1000]))
             if v.strip() and v.strip().lower() not in BLANK_WORDS]
    return texts[0] if texts and all(
        one(v, DAY) is not None or one(v, MONTH) is not None
        for v in texts) else ""


def run(ctx, table):
    from pandas.api.types import infer_dtype

    from flograph.core.amounts import amounts, is_number
    from flograph.core.dates import to_dates

    if len(table.columns) == 0:
        raise ValueError("table has no columns")
    held, texts = table.copy(deep=False), {}
    for at, label in enumerate(table.columns):
        series = table.iloc[:, at]
        if is_number(series) and infer_dtype(series) != "boolean":
            # exact decimals, and numbers in a column of anything
            number = amounts(series, label, "std")
            if number is not series:
                held.isetitem(at, number)
        elif series.dtype == object and infer_dtype(series) == "date":
            held.isetitem(at, to_dates(series, label))
        elif example := _held_as_text(series):
            texts[label] = f"'{label}' (such as '{example}')"
    if ctx.params["include"] != "all":
        chosen = held.select_dtypes(["number", "datetime", "datetimetz"])
        held = chosen if len(chosen.columns) else held
    stats = held.describe(include="all")
    if texts:
        out = ("without a mean, a smallest or a largest"
               if next(iter(texts)) in stats.columns else "left out")
        ctx.log(f"Held as text, so {out}: {', '.join(texts.values())}. "
                f"Convert Types turns them into numbers or dates.")
    stats.insert(0, "statistic", stats.index)
    stats = stats.reset_index(drop=True)
    ctx.log(f"{len(stats)} statistics over {len(stats.columns) - 1} column(s)")
    return stats
