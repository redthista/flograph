"""Date Arithmetic

Work out how far apart two dates are, or move a date forward or back.

*Difference* subtracts *Start column* from an end — a second column, a fixed
*End date*, or today when both are left empty — and gives the gap in days,
business days (Monday to Friday), weeks, months or years. A negative number
means the end comes before the start. *Shift* adds *Amount* of that unit to
every date in *Start column* (negative moves back).

Months and years are whole calendar steps: a difference counts only completed
ones, and a shift clips to the month's last day (31 Jan + 1 month = 28 Feb).
Missing or unreadable dates give a missing result, and the step says how
many it could not read. Text is read as dates in the flow's date order, or day
first when that is ticked; 2026-04-03 is never in doubt.
"""
NODE = {
    "label": "Date Arithmetic",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
_UNITS = ["days", "business days", "weeks", "months", "years"]
PARAMS = [
    {"name": "mode", "type": "choice", "label": "Mode",
     "options": ["difference", "shift"], "default": "difference"},
    {"name": "start_column", "type": "columns", "label": "Start column",
     "default": "", "multi": False},
    {"name": "end_column", "type": "columns", "label": "End column",
     "default": "", "multi": False,
     "placeholder": "empty = End date, else today",
     "visible_when": {"mode": ["difference"]}},
    {"name": "end_date", "type": "string", "label": "End date",
     "default": "", "placeholder": "e.g. 2026-12-31 (empty = today)",
     "visible_when": {"mode": ["difference"]}},
    {"name": "unit", "type": "choice", "label": "Unit", "options": _UNITS,
     "default": "days"},
    {"name": "amount", "type": "int", "label": "Amount to shift by",
     "default": 1, "min": -100000, "max": 100000,
     "visible_when": {"mode": ["shift"]}},
    {"name": "dayfirst", "type": "bool", "label":
     "Day first, whatever the flow's order", "default": False},
    {"name": "output_column", "type": "string", "label": "Output column",
     "default": "", "placeholder": "empty = automatic"},
]


def _dates(ctx, table, col, own):
    import pandas as pd

    from flograph.core.dates import to_dates
    from flograph.core.headings import find

    if not col:
        raise ValueError("no column selected — set 'Start column'")
    col = find(table, col)
    dt = pd.to_datetime(to_dates(table[col], col, ctx, own))
    if len(dt) and dt.isna().all():
        raise ValueError(f"column {str(col)!r} has no values that parse as "
                         "dates")
    if dt.dt.tz is not None:
        dt = dt.dt.tz_localize(None)
    return dt


def _typed(label, text, own):
    """A date typed into a setting; a month, a quarter or a year is its first
    day."""
    import re

    import pandas as pd

    from flograph.core import dates

    if text in ("today", "now"):
        return pd.Timestamp.now()
    found = dates.span(text, own)
    if found:
        return found[0].tz_localize(None)
    if re.fullmatch(r"\d{4}-?[Qq][1-4]", text):
        return pd.Period(text).start_time
    asked = own or dates.order()
    turned = dates.one(text, "month" if asked == "day" else "day")
    if turned is None:
        raise ValueError(f"{label!r} {text!r} is not a date")
    raise ValueError(f"{label!r} {text!r} can't be {asked} first, the order "
                     f"it is read in. Write it as {turned:%Y-%m-%d}")


def _whole_months(a, b):
    """Completed calendar months from a to b (both datetime Series)."""
    months = (b.dt.year - a.dt.year) * 12 + (b.dt.month - a.dt.month)
    # Position inside the month: day, then time of day.
    pos_a = a.dt.day.astype('float64') * 86400 + (a - a.dt.normalize()).dt.total_seconds()
    pos_b = b.dt.day.astype('float64') * 86400 + (b - b.dt.normalize()).dt.total_seconds()
    # A month only counts once b has reached a's place in it (and, going
    # backwards, once b has passed it).
    months = months - ((months > 0) & (pos_b < pos_a)).astype("int64") \
        + ((months < 0) & (pos_b > pos_a)).astype("int64")
    return months.where(a.notna() & b.notna()).astype("Int64")


def run(ctx, table):
    import numpy as np
    import pandas as pd

    p = ctx.params
    unit = p["unit"]
    own = "day" if p.get("dayfirst") else ""
    start = _dates(ctx, table, p["start_column"].strip(), own)
    result = table.copy(deep=False)
    name = p["output_column"].strip()

    if p["mode"] == "shift":
        n = int(p["amount"])
        if unit == "days":
            out = start + pd.to_timedelta(n, unit="D")
        elif unit == "weeks":
            out = start + pd.to_timedelta(7 * n, unit="D")
        elif unit == "business days":
            valid = start.notna()
            out = start.copy()
            shifted = np.busday_offset(
                start[valid].values.astype("datetime64[D]"), n, roll="forward")
            clock = start[valid] - start[valid].dt.normalize()
            out[valid] = pd.to_datetime(shifted) + clock.values
        else:
            step = pd.DateOffset(months=n * (12 if unit == "years" else 1))
            out = start + step
        result[name or f"{p['start_column'].strip()}.shifted"] = out
        ctx.log(f"shifted {p['start_column']!r} by {n} {unit}")
        return result

    end_col = p["end_column"].strip()
    if end_col:
        end = _dates(ctx, table, end_col, own)
    else:
        text = p["end_date"].strip()
        stamp = _typed("End date", text, own) if text \
            else pd.Timestamp.now().normalize()
        end = pd.Series(stamp, index=table.index, dtype="datetime64[us]")

    if unit == "days":
        out = np.trunc((end - start).dt.total_seconds() / 86400).astype(
            "Int64")
    elif unit == "weeks":
        out = np.trunc((end - start).dt.total_seconds() / (7 * 86400)).astype(
            "Int64")
    elif unit == "business days":
        valid = start.notna() & end.notna()
        counts = pd.Series(pd.NA, index=table.index, dtype="Int64")
        counts[valid] = np.busday_count(
            start[valid].values.astype("datetime64[D]"),
            end[valid].values.astype("datetime64[D]"))
        out = counts
    else:
        months = _whole_months(start, end)
        out = months if unit == "months" else \
            np.trunc(months.astype("float64") / 12).astype("Int64")
    label = f"{p['start_column'].strip()}.to_{end_col or 'end'}.{unit.replace(' ', '_')}"
    result[name or label] = out
    ctx.log(f"difference in {unit} -> {name or label!r}")
    return result
