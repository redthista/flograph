"""Convert Types

Convert columns to another type. Each target type brings its own options,
shown only while that type is picked:

- int / float: decimal and thousands marks (1.234,56 and 1,234.56 can both
  be read), currency symbols to strip, trailing % as a fraction, and
  accounting brackets — (123) means -123. A thousands mark counts only where
  three digits follow it, so 9,50 is never 950. int takes whole numbers only.
- datetime: preset formats (ISO, US, EU, dotted, month names, compact,
  unix seconds/millis, Excel serial days) or a custom strftime pattern
  such as %d.%m.%Y. Auto-detect reads 03/04/2026 in the flow's date order,
  or day first where that is ticked. A Date format chosen here wins over both.
  Times without a date (9:30) go on 1 January 2000, so that the hours between
  two of them are right.
- boolean: your own true/false words, matched without regard to case —
  1/0 always count, and anything unlisted follows On bad values.
- string: trims whitespace, changes case, and keeps missings missing
  (or writes them as empty text) instead of the literal "nan". Whole numbers
  come out as 1001, not 1001.0.
- category: ordered or not, with an optional explicit category order.

A cell that can't be converted stops the step, which names the column, the
cell and the setting to change. With On bad values set to "set missing" it is
left blank instead, and the step says how many were.

A column with a comma in its name goes in quotes: region, "Net, GBP".
"""
NODE = {
    "label": "Convert Types",
    "category": "Transform",
    "version": "2.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}

_NUMERIC = ("int", "float")

_DATE_FORMATS = {
    "auto-detect": "auto",
    "ISO 8601 (2024-03-15T14:30)": "iso",
    "year-month-day (2024-03-15)": "%Y-%m-%d",
    "day/month/year (15/03/2024)": "%d/%m/%Y",
    "month/day/year (03/15/2024)": "%m/%d/%Y",
    "day-month-year (15-03-2024)": "%d-%m-%Y",
    "day.month.year (15.03.2024)": "%d.%m.%Y",
    "day Mon year (15 Mar 2024)": "%d %b %Y",
    "Month day, year (March 15, 2024)": "%B %d, %Y",
    "compact (20240315)": "%Y%m%d",
    "unix seconds": "unix_s",
    "unix milliseconds": "unix_ms",
    "Excel serial days": "excel",
    "custom...": "custom",
}
_DAY_NUMBERS = {
    "unix_s": {"unit": "s"},
    "unix_ms": {"unit": "ms"},
    "excel": {"unit": "D", "origin": "1899-12-30"},
}
# Formats that say which comes first. 15/3/24 and 15-03-2024 14:30 are read by
# "day/month/year" too.
_FIRST = {"%d/%m/%Y": "day", "%d-%m-%Y": "day", "%d.%m.%Y": "day",
          "%m/%d/%Y": "month"}

PARAMS = [
    {"name": "columns", "type": "columns", "label": "Columns",
     "default": "", "placeholder": "comma separated"},
    {"name": "to", "type": "choice", "label": "Target type",
     "options": ["int", "float", "string", "bool", "datetime", "category"],
     "default": "float"},
    {"name": "on_error", "type": "choice", "label": "On bad values",
     "options": ["fail", "set missing"], "default": "fail"},

    # --- numbers ------------------------------------------------------
    {"name": "decimal", "type": "choice", "label": "Decimal mark",
     "options": [".", ","], "default": ".",
     "visible_when": {"to": ["int", "float"]}},
    {"name": "thousands", "type": "choice", "label": "Thousands mark",
     "options": ["none", ",", ".", "space", "'"], "default": "none",
     "visible_when": {"to": ["int", "float"]}},
    {"name": "strip_symbols", "type": "string", "label": "Strip symbols",
     "default": "$, \u20ac, \u00a3",
     "placeholder": "comma separated, e.g. $, \u20ac, USD",
     "visible_when": {"to": ["int", "float"]}},
    {"name": "percent", "type": "bool", "label": "45% means 0.45",
     "default": True, "visible_when": {"to": ["int", "float"]}},
    {"name": "accounting", "type": "bool", "label": "(123) means -123",
     "default": False, "visible_when": {"to": ["int", "float"]}},

    # --- datetimes ----------------------------------------------------
    {"name": "date_format", "type": "choice", "label": "Date format",
     "options": list(_DATE_FORMATS), "default": "auto-detect",
     "visible_when": {"to": ["datetime"]}},
    {"name": "custom_format", "type": "string", "label": "Custom pattern",
     "default": "", "placeholder": "strftime, e.g. %d.%m.%Y %H:%M",
     "visible_when": {"to": ["datetime"],
                      "date_format": ["custom..."]}},
    {"name": "dayfirst", "type": "bool",
     "label": "Day first, whatever the flow's order",
     "default": False, "visible_when": {"to": ["datetime"]}},

    # --- booleans -----------------------------------------------------
    {"name": "true_values", "type": "string", "label": "True words",
     "default": "true, yes, y, 1",
     "placeholder": "comma separated",
     "visible_when": {"to": ["bool"]}},
    {"name": "false_values", "type": "string", "label": "False words",
     "default": "false, no, n, 0",
     "placeholder": "comma separated",
     "visible_when": {"to": ["bool"]}},

    # --- strings ------------------------------------------------------
    {"name": "trim", "type": "bool", "label": "Trim whitespace",
     "default": False, "visible_when": {"to": ["string"]}},
    {"name": "case", "type": "choice", "label": "Case",
     "options": ["keep", "lower", "upper", "title"], "default": "keep",
     "visible_when": {"to": ["string"]}},
    {"name": "on_missing", "type": "choice", "label": "On missing values",
     "options": ["keep missing", "empty text"], "default": "keep missing",
     "visible_when": {"to": ["string"]}},

    # --- categories ---------------------------------------------------
    {"name": "ordered", "type": "bool", "label": "Ordered categories",
     "default": False, "visible_when": {"to": ["category"]}},
    {"name": "categories", "type": "string", "label": "Category order",
     "default": "", "placeholder": "comma separated — empty = as they appear",
     "visible_when": {"to": ["category"], "ordered": ["True"]}},
]


class CannotConvert(ValueError):
    plain = True        # its message is for the user as it stands

    def __init__(self, words):
        from flograph.core.losses import unmarked

        super().__init__(unmarked(words))
        self.marked = words


def _words(box):
    """A comma-separated box as a set of lowercase words."""
    return {w.strip().lower() for w in str(box).split(",") if w.strip()}


def _unread(ctx, name, before, after, kind, do=""):
    """The cells that didn't convert: stop at them, or say how many were
    left blank, as On bad values asks."""
    from flograph.core.losses import blanked, examples, mark, unread

    if ctx.params["on_error"] == "set missing":
        unread(ctx, name, before, after, kind, do)
        return
    gone = blanked(before, after)
    if len(gone):
        them = "it" if len(gone) == 1 else "them"
        raise CannotConvert(
            f"{len(gone):,} of {len(before):,} values in '{name}' can't be "
            f"read as {kind}, such as {mark(examples(gone))}. "
            f"{do or f'Put {them} right first.'} Or set On bad values to "
            f'"set missing", which leaves {them} blank.')


def _convert_number(ctx, name, series, target):
    from flograph.core.amounts import convert_types
    from flograph.core.losses import examples, mark

    out, do = convert_types(series, ctx.params, whole=target == "int")
    if out.isna().sum() > series.isna().sum():
        # A cell of nothing but symbols to strip was a blank.
        bare = series.astype("string")
        for symbol in str(ctx.params.get("strip_symbols", "")).split(","):
            if symbol.strip():
                bare = bare.str.replace(symbol.strip(), "", regex=False)
        _unread(ctx, name, series.astype(object).where(
            (bare.str.strip() != "").fillna(False).to_numpy(dtype=bool)),
            out, "numbers", do)

    if target == "int" and out.dtype != "Int64":
        part = out[(out.notna() & (out % 1 != 0)).to_numpy(dtype=bool)]
        raise CannotConvert(
            f"'{name}' has numbers that are not whole, such as "
            f"{mark(examples(part))}. Choose float as the Target type."
            if len(part) else
            f"'{name}' has numbers too long for int. Choose float or string "
            f"as the Target type.")
    return out


def _no_year(series):
    """What to do about 25-Apr, and about Apr 26 where it is a month."""
    import pandas as pd

    do = "A date needs its year, as in 3 April 2026."
    for form in ("%b %y", "%b-%y", "%B %y", "%B-%y"):
        if pd.to_datetime(series.dropna(), format=form,
                          errors="coerce").notna().all():
            return (f"{do} If they are months, choose Date format custom... "
                    f"and Custom pattern {form}.")
    return do


def _convert_datetime(ctx, name, series):
    from types import SimpleNamespace

    import pandas as pd

    from flograph.core import dates
    from flograph.core.amounts import is_number, whole_text
    from flograph.core.losses import blanked, examples, mark

    p = ctx.params
    if pd.api.types.is_datetime64_any_dtype(series):
        return series
    fmt = _DATE_FORMATS.get(p.get("date_format", "auto-detect"), "auto")
    if fmt == "custom":
        fmt = str(p.get("custom_format", "")).strip()
        if not fmt:
            raise ValueError("custom date pattern is empty")

    kind, do = "dates", "Choose the Date format they are written in."
    times = dates.on_one_day(series, name, ctx) if fmt == "auto" else None
    if times is not None:
        kind, out = "times", times
        do = "Put a time there, or leave the cell empty."
    elif fmt in ("auto", "iso"):
        if fmt == "auto" and dates.without_year(series, name):
            do = _no_year(series)
        own = dates.DAY if fmt == "auto" and p.get("dayfirst") else ""
        wanted = series
        if fmt == "iso":        # the year comes first, or it isn't ISO
            wanted = series.where(series.astype("string").str.match(
                r"\s*[0-9]{4}").fillna(False).to_numpy(dtype=bool))
        try:
            out = dates.to_dates(wanted, name, SimpleNamespace(log=ctx.log),
                                 own)
        except dates.NotDates as exc:
            put = exc.fix["params"] if exc.fix else {}
            if "custom_format" in put:
                do = (f"If they are years, choose Date format custom... and "
                      f"Custom pattern {put['custom_format']}.")
            elif put:
                do = (f"If they are Excel's day numbers, choose Date format "
                      f"{put['date_format']}.")
            raise CannotConvert(
                f"'{name}' holds numbers, not dates, such as "
                f"{mark(examples(series.dropna(), 1))}. {do}") from None
        except dates.DateOrderError as exc:
            if exc.fix is None:
                raise
            raise CannotConvert(
                f"'{name}' has '{mark(exc.cell)}', which can't be "
                f"{own or dates.order()} first. Choose Date format "
                f"{exc.fix['params']['date_format']} here, or "
                + ("untick Day first." if own else
                   "change the flow's date order.")) from None
    elif fmt in _DAY_NUMBERS:
        out = pd.to_datetime(pd.to_numeric(series, errors="coerce"),
                             errors="coerce", **_DAY_NUMBERS[fmt])
    else:
        if is_number(series):
            series = whole_text(series)
        out = pd.to_datetime(series, format=fmt, errors="coerce")
        if fmt in _FIRST:
            found = {text: dates.one(text, _FIRST[fmt])
                     for text in blanked(series, out).unique()}
            found = {text: day for text, day in found.items()
                     if day is not None and day.tz is None}
            if found:
                out = out.where(out.notna(), pd.to_datetime(
                    series.astype(object).map(found)))
    _unread(ctx, name, series, out, kind, do)
    return out


def _convert_bool(ctx, name, series):
    import pandas as pd

    params = ctx.params
    true = _words(params.get("true_values", ""))
    false = _words(params.get("false_values", ""))

    def convert(value):
        if value is None or (not isinstance(value, bool) and pd.isna(value)):
            return pd.NA
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            if value == 1:
                return True
            if value == 0:
                return False
        key = str(value).strip().lower()
        return True if key in true else False if key in false else pd.NA

    converted = series.astype(object).map(convert).astype("boolean")
    _unread(ctx, name, series, converted, "true or false",
            "Add the words to True words or False words.")
    return converted


def _convert_string(ctx, series):
    import pandas as pd

    from flograph.core.amounts import whole_text

    params = ctx.params
    missing = series.isna()
    text = whole_text(series)
    if bool(params.get("trim", False)):
        text = text.str.strip()
    case = params.get("case", "keep")
    if case == "lower":
        text = text.str.lower()
    elif case == "upper":
        text = text.str.upper()
    elif case == "title":
        text = text.str.title()
    text[missing.to_numpy()] = pd.NA
    if params.get("on_missing", "keep missing") == "empty text":
        text = text.fillna("")
    return text


def _convert_category(ctx, name, series):
    import pandas as pd

    from flograph.core.amounts import whole_text

    params = ctx.params
    ordered = bool(params.get("ordered", False))
    cats = [c.strip() for c in str(
        params.get("categories", "")).split(",") if c.strip()]
    if not cats:
        converted = series.astype("category")
        return converted.cat.as_ordered() if ordered else converted
    # The order is typed as text, and the column may hold numbers.
    each = pd.Series(series.dropna().unique())
    held = dict(zip(whole_text(each), each))
    converted = pd.Series(pd.Categorical(
        series, categories=[held.get(c, c) for c in cats], ordered=ordered),
        index=series.index, name=series.name)
    _unread(ctx, name, whole_text(series), converted, "one of the categories",
            "Add them to Category order.")
    return converted


def run(ctx, table):
    from flograph.core.headings import find_all, heading_text

    # Each column by itself, so two with one heading are both converted.
    wanted = {(type(c), c) for c in find_all(
        table, ctx.params["columns"], ctx, each=True)}
    if not wanted:
        raise ValueError("no columns listed")
    target = ctx.params["to"]
    result, count = table.copy(), 0
    for at, label in enumerate(table.columns):
        if (type(label), label) not in wanted:
            continue
        series, name = table.iloc[:, at], heading_text(label)
        if target == "datetime":
            new = _convert_datetime(ctx, name, series)
        elif target in ("int", "float"):
            new = _convert_number(ctx, name, series, target)
        elif target == "string":
            new = _convert_string(ctx, series)
        elif target == "bool":
            new = _convert_bool(ctx, name, series)
        else:
            new = _convert_category(ctx, name, series)
        result.isetitem(at, new)
        count += 1
    ctx.log(f"converted {count} column(s) to {target}")
    return result
