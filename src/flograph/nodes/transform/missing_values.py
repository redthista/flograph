"""Missing Values

Handle missing values: drop the rows that contain
them, or fill them — with a fixed value, the previous/next row's value, or
a per-column mean/median. With "Blank text is missing" ticked, empty or
whitespace-only text cells count as missing too, so they are dropped or
filled alongside NaN.

**Fill value** goes in as the kind of thing the column holds: 0 is a number
among numbers and text among text. Where it can't be one, as with 0 in a
column of dates, the blanks stay, and the log names the column. A word goes
in anywhere, but a column of numbers with a word in it can't be added up any
more.
"""
NODE = {
    "label": "Missing Values",
    "category": "Transform",
    "version": "1.2",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "strategy", "type": "choice", "label": "Strategy",
     "options": ["drop rows", "fill value", "forward fill", "backward fill",
                 "mean", "median"],
     "default": "drop rows"},
    {"name": "fill_value", "type": "string", "label": "Fill value",
     "default": "", "placeholder": "used by 'fill value' (number if it parses)"},
    {"name": "columns", "type": "columns", "label": "Columns",
     "default": "", "placeholder": "empty = all columns"},
    {"name": "blank_as_missing", "type": "bool",
     "label": "Blank text is missing",
     "default": False},
]


def _filler(series, raw):
    """`(what to put in the blanks of a column, what the column holds)`: the
    typed value as one of its kind, or None where it can't be one."""
    import pandas as pd

    from flograph.core import amounts, dates

    tz = getattr(series.dtype, "tz", None)
    if isinstance(series.dtype, pd.CategoricalDtype):
        series = pd.Series(series.cat.categories)
    kind = pd.api.types.infer_dtype(series, skipna=True)
    try:
        number = float(raw)
    except ValueError:
        number = amounts.cell(raw)
    if number is not None and number.is_integer():
        number = int(number)
    value = raw if number is None else number

    if kind in ("string", "empty"):
        return (raw if series.notna().any() else value), "text"
    if kind == "decimal" and number is not None:
        from decimal import Decimal
        return Decimal(str(number)), "numbers"
    if kind in ("floating", "integer", "mixed-integer-float", "decimal"):
        return (value if raw.strip() else None), "numbers"
    if kind == "boolean":
        value = {"true": True, "1": True, "false": False, "0": False}.get(
            raw.strip().lower(), raw.strip() if number is None else None)
        return (None if value == "" else value), "true and false"
    if kind in ("datetime64", "datetime", "date"):
        day = dates.one(raw)
        if day is not None:
            return (day.date() if kind == "date" else
                    day.tz_localize(tz) if tz else day), "dates"
    if kind in ("datetime64", "datetime", "date", "time", "period",
                "timedelta64", "timedelta"):
        # a word goes in, but not 04/25/2026 where the day comes first
        word = raw.strip() and number is None and not dates.other_way(raw)
        return (raw if word else None), "dates or times"
    return value, ""


def _put(series, value):
    """`series` with `value` in its blanks. It becomes another kind of column
    only where it has to: for 1.5 among whole numbers, or a word."""
    import numbers

    import pandas as pd

    if isinstance(series.dtype, pd.CategoricalDtype) \
            and value not in series.cat.categories:
        series = series.cat.add_categories([value])
    gaps = series.isna()
    kinds = (series.dtype, "float64") if isinstance(value, numbers.Real) \
        else (series.dtype,)
    for kind in kinds:
        try:
            filled = series.astype(kind).fillna(value)
            if bool((filled[gaps] == value).all()):
                return filled
        except (TypeError, ValueError, ArithmeticError):
            pass
    return series.astype(object).mask(gaps, value)


def _averages(ctx, table, columns, strategy):
    """`{place: what to fill with}`, and the columns with blanks that have no
    average. Text that holds amounts stops the step."""
    import statistics

    import pandas as pd

    from flograph.core import amounts

    names = columns or dict.fromkeys(
        amounts.value_columns(table, (), ctx, flags=True))
    out, left, some = {}, [], False
    for at in table.columns.get_indexer_for(names).tolist():
        label, series = table.columns[at], table.iloc[:, at]
        number = amounts.is_number(series)
        if not number and columns and amounts.look(series).kind in (
                "plain", "marked", "mixed"):
            amounts.amounts(series, label, strategy, ctx)
        some |= number
        if not series.isna().any():
            continue
        kind = pd.api.types.infer_dtype(series, skipna=True)
        if not number or kind == "boolean":
            left.append(label)
            continue
        if kind == "decimal":       # in decimals: 1.65, not 1.6500000000001
            cells = series.dropna().tolist()
            if not cells:
                continue
            out[at] = sum(cells) / len(cells) if strategy == "mean" \
                else statistics.median(cells)
            continue
        middle = getattr(amounts.amounts(series, label, strategy, ctx),
                         strategy)()
        if not pd.isna(middle):
            out[at] = middle
    if not some:
        raise ValueError(f"'{strategy}' needs numeric columns, found none")
    return out, left


def run(ctx, table):
    from flograph.core import headings
    from flograph.core.pairing import blank

    p = ctx.params
    columns = headings.find_all(table, p["columns"], ctx, each=True)
    if not len(table):
        return table
    # by place: a heading may be there twice
    places = table.columns.get_indexer_for(columns).tolist() if columns \
        else list(range(table.shape[1]))

    result = table.copy(deep=False)
    if p.get("blank_as_missing"):
        for at in places:
            series = result.iloc[:, at]
            empty = blank(series) & series.notna()
            if empty.any():
                result.isetitem(at, series.mask(empty))

    strategy, raw = p["strategy"], p["fill_value"]
    before = int(result.iloc[:, places].isna().sum().sum())
    if strategy == "drop rows":
        out = result[~result.iloc[:, places].isna().any(axis=1).to_numpy()]
        ctx.log(f"dropped {len(table) - len(out)} rows with missing values")
        return out

    left, words, fits = {}, [], False
    if strategy == "fill value":
        for at in places:
            series = result.iloc[:, at]
            value, holds = _filler(series, raw)
            fits |= value is not None
            if not series.isna().any():
                continue
            name = headings.reads(table.columns[at])
            if value is None:
                left[name] = holds
                continue
            if holds not in ("text", "") and isinstance(value, str):
                words.append(name)
            result.isetitem(at, _put(series, value))
        if left and not fits:
            name, holds = next(iter(left.items()))
            raise ValueError(
                f"{name!r} holds {holds}, and "
                + (f"{raw.strip()!r} is none of those" if raw.strip()
                   else "Fill value is empty")
                + {"numbers": ". Type a number there, such as 0",
                   "true and false": ". Type true or false there"}.get(
                    holds, ". Type a date there, with the year first, such as "
                           "2026-04-25"))
    elif strategy in ("mean", "median"):
        averages, none = _averages(ctx, result, columns, strategy)
        for at, value in averages.items():
            result.isetitem(at, _put(result.iloc[:, at], value))
        if none:
            ctx.log(f"No {strategy} of {headings.some(none, 10)}, so the "
                    f"blanks there stay.")
    else:
        for at in places:
            series = result.iloc[:, at]
            if series.isna().any():
                result.isetitem(at, series.ffill()
                                if strategy == "forward fill"
                                else series.bfill())
    after = int(result.iloc[:, places].isna().sum().sum())
    ctx.log(f"filled {before - after} missing values ({after} remain)")
    if left:
        what = repr(raw.strip()) if raw.strip() else "an empty Fill value"
        ctx.log(f"{what} doesn't go with what these columns hold, so their "
                f"blanks stay: {headings.some(list(left), 10)}")
    if words:
        ctx.log(f"{raw!r} is text among other values, so these columns can't "
                f"be added up or put in order any more: "
                f"{headings.some(words, 10)}")
    return result
