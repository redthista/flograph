"""AsOf Join

Time-based merge: for each row of the left table, take the closest row of the
right table by timestamp instead of by equality — the "latest reading no later
than this moment" join that `pd.merge_asof` and SQL ASOF joins do. The classic
use is matching events against a reference series (trades to FX rates, sensor
readings to config snapshots), where an exact-key join finds nothing because
the two clocks never line up.

Both tables are sorted by their timestamp column automatically (and it is
logged if the order had to change), so input order does not matter. Text is
read as dates in the flow's date order. **By** adds equality keys that must
also match — one asof join per key value, e.g. match each trade to its own
symbol's rate series; a blank key matches nothing. **Tolerance** caps how far
a match may reach (`30s`, `1d`, or a plain number for numeric clocks); rows
with no match in range get blanks for the right-side columns.

A left row without a time stays in the result, without a match, below the
others. A right row without one is left out. The log says how many there were.
"""
NODE = {
    "label": "AsOf Join",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("left", "dataframe"), ("right", "dataframe")],
    "outputs": [("joined", "dataframe")],
}
PARAMS = [
    {"name": "left_on", "type": "columns", "label": "Left timestamp column",
     "default": "", "multi": False,
     "placeholder": "the time column in the left table"},
    {"name": "right_on", "type": "columns", "label": "Right timestamp column",
     "default": "", "multi": False,
     "placeholder": "empty = same name as the left one"},
    {"name": "direction", "type": "choice", "label": "Direction",
     "options": ["backward", "forward", "nearest"], "default": "backward"},
    {"name": "tolerance", "type": "string", "label": "Tolerance",
     "default": "", "placeholder": "e.g. 30s, 1d — empty = no limit"},
    {"name": "by", "type": "columns", "label": "By (equality keys)",
     "default": "", "multi": True,
     "placeholder": "comma separated; must match on both sides"},
    {"name": "suffixes_left", "type": "string", "label": "Left suffix",
     "default": "_left"},
    {"name": "suffixes_right", "type": "string", "label": "Right suffix",
     "default": "_right"},
]


def _col(raw):
    return (raw or "").strip()


def _dates(ctx, table, col, side):
    """`table` with its timestamps as dates, unless they are already."""
    import pandas as pd
    from flograph.core.dates import to_dates
    from flograph.core.pairing import blank

    try:
        dates = to_dates(table[col], col, ctx)
    except ValueError as exc:
        if getattr(exc, "fix", None):
            exc.fix["port"] = side
        raise
    if dates.isna().all() and not blank(table[col]).all():
        raise ValueError(f"{side} timestamp column {str(col)!r} holds neither"
                         " dates nor numbers. Convert it first with Convert"
                         " Types")
    if dates is not table[col]:
        table = table.copy(deep=False)
        table[col] = dates
    return table, pd.to_datetime(dates)


def _one_clock(a, b):
    """The times of both tables as (rows that have one, those times), held
    alike: pandas matches only columns of exactly the same type."""
    import numpy as np
    import pandas as pd

    out = []
    for times in (a, b):
        if not pd.api.types.is_datetime64_any_dtype(times):
            times = pd.to_numeric(times, errors="coerce")
        has = times.notna().to_numpy(dtype=bool)
        times = times[has]
        if times.dtype.kind in "iu":
            times = times.to_numpy(dtype="int64")
        elif times.dtype.kind != "M":
            times = times.to_numpy(dtype="float64")
        else:
            if times.dt.tz is not None:
                times = times.dt.tz_convert("UTC").dt.tz_localize(None)
            times = times.to_numpy()
        out.append((has, times))
    held = np.promote_types(out[0][1].dtype, out[1][1].dtype)
    return [(has, times.astype(held)) for has, times in out]


def _tolerance(raw, kind):
    raw = (raw or "").strip()
    if not raw:
        return None
    import pandas as pd

    if kind in "Mm":
        try:
            return pd.Timedelta(raw)
        except (ValueError, TypeError):
            raise ValueError(f"tolerance {raw!r} is not a duration — try 30s,"
                             " 5m or 1d") from None
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"tolerance {raw!r} is neither a duration nor a"
                         " number") from None
    return int(value) if kind in "iu" else value


def _rows(count, side):
    return f"{count:,} {side} row{'' if count == 1 else 's'}"


def run(ctx, left, right):
    import numpy as np
    import pandas as pd
    from flograph.core import headings, pairing

    p = ctx.params
    l_name = _col(p.get("left_on"))
    if not l_name:
        raise ValueError("no left timestamp column — set 'Left timestamp"
                         " column'")
    r_name = _col(p.get("right_on"))

    def find(side, table, setting):
        try:
            return headings.find(table, setting)
        except ValueError as exc:
            raise ValueError(f"In the {side} table: {exc}") from None

    l_on = find("left", left, p["left_on"])
    r_on = find("right", right, p["right_on"] if r_name else p["left_on"])
    by_l, by_r = pairing.find_keys(left, right, p.get("by"))

    kinds = {pairing.kind(left[l_on]), pairing.kind(right[r_on])}
    if "numbers" in kinds and kinds <= {"numbers", "nothing"}:
        l_times, r_times = left[l_on], right[r_on]
    else:
        if kinds == {"numbers", "text"}:
            # a numeric clock beside one held as text: say which to convert
            text = min(left[l_on], right[r_on],
                       key=lambda times: pairing.kind(times) != "text")
            text = text[~pairing.blank(text)]
            if pd.to_numeric(text, errors="coerce").notna().all():
                pairing.held(left, right, [l_on], [r_on])
        left, l_times = _dates(ctx, left, l_on, "left")
        right, r_times = _dates(ctx, right, r_on, "right")
        if (l_times.dt.tz is None) != (r_times.dt.tz is None):
            raise ValueError(
                f"{l_on} in the left table and {r_on} in the right one can't "
                f"be compared: one has a time zone and the other has none")
    (l_has, l_clock), (r_has, r_clock) = _one_clock(l_times, r_times)

    # which right row each left row gets, worked out on the times and one
    # number for each set of By values
    pairing.held(left, right, by_l, by_r)
    no_by = pairing.blank_rows(left, by_l), pairing.blank_rows(right, by_r)
    l_order = np.argsort(l_clock, kind="stable")
    r_order = np.argsort(r_clock, kind="stable")
    moved = any((order[1:] < order[:-1]).any() for order in (l_order, r_order))
    l_rows = np.flatnonzero(l_has)[l_order]
    r_rows = np.flatnonzero(r_has)[r_order]
    l_keys = pd.DataFrame({"when": l_clock[l_order]})
    r_keys = pd.DataFrame({"when": r_clock[r_order], "row": r_rows})
    kwargs = {"direction": p.get("direction") or "backward"}
    if by_l:
        codes = pairing.codes(left[by_l], right[by_r])
        l_keys["by"] = np.where(no_by[0], -1, codes[0])[l_rows]
        r_keys["by"] = codes[1][r_rows]
        r_keys = r_keys[~no_by[1][r_rows]]
        kwargs["by"] = "by"
    tol = _tolerance(p.get("tolerance"), l_clock.dtype.kind)
    if tol is not None:
        kwargs["tolerance"] = tol
    found = pd.merge_asof(l_keys, r_keys, on="when", **kwargs)["row"]

    # then the rows themselves, those without a time below the others
    row = "\x00row"
    timeless = np.flatnonzero(~l_has)
    left = left.iloc[np.concatenate([l_rows, timeless])]
    left = left.assign(**{row: np.concatenate([
        found.fillna(-1).to_numpy(dtype="int64"),
        np.full(len(timeless), -1, dtype="int64")])})
    once = by_r + ([r_on] if l_on == r_on or not r_name else [])
    right = right.drop(columns=once).assign(**{row: np.arange(len(right))})
    joined, rows = pairing.pair(
        left, right, [row], [row], "left",
        suffixes=(_col(p.get("suffixes_left")) or "_left",
                  _col(p.get("suffixes_right")) or "_right"))
    joined = joined.drop(columns=row)
    joined.columns = joined.columns.infer_objects()

    detail = f"asof {kwargs['direction']} on {str(l_on)!r}/{str(r_on)!r}"
    if by_l:
        detail += f" by {', '.join(map(str, by_l))}"
    if tol is not None:
        detail += f" ±{tol}"
    if moved:
        detail += " (sorted)"
    detail += f" -> {len(joined)} rows"
    if rows.left_unmatched:
        detail += f"; {_rows(rows.left_unmatched, 'left')} found no match"
    ctx.log(detail)
    if rows.right_repeated:
        ctx.log(f"{_rows(rows.right_repeated, 'right')} matched more than one "
                "left row")
    if len(timeless):
        ctx.log(f"{_rows(len(timeless), 'left')} without a time: kept, below "
                "the others and without a match")
    if not r_has.all():
        ctx.log(f"{_rows(int((~r_has).sum()), 'right')} without a time: left "
                "out")
    for blank, side in zip(no_by, ("left", "right")):
        if blank.any():
            ctx.log(f"{_rows(int(blank.sum()), side)} without "
                    f"{' or '.join(map(str, by_l))}: a blank matches nothing")
    if len(left) and len(right) and not rows.matched:
        ctx.lost(f"None of the {_rows(len(left), 'left')} found a match in "
                 "the right table. Check Direction, Tolerance and By, and "
                 "the times on both sides.")
    return joined
