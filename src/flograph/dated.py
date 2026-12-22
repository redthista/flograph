"""Which of flograph's own steps go by today's date, and by how much of it.

A step of somebody's own says so itself, as it runs (`core.clock`). Ours could
as well, but the text of a node's script is part of what its saved result is
matched by. One line added to Filter Rows would make everything below every
Filter Rows run again, in every project, the first time it is opened after an
update, and some of that costs money. So it is worked out here, from what the
step is set to and what was wired into it.

`parts` is asked as a step runs. `parts_before` is asked about a result saved
before any of this was written down, with nothing to go by but the settings.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Collection, Iterable, Mapping, Optional

from .core.clock import DAY, MINUTE, MONTH, WEEK, YEAR

_NONE: "frozenset[str]" = frozenset()
_DAILY = frozenset({DAY})

#: What Filter Rows reads as a date that moves (`_date_span` in its script).
_FROM_TODAY = re.compile(r"(?:today|yesterday|tomorrow)(?: ?[+-] ?\d+ ?[a-z]*)?"
                         r"|(?:last|next) \d+ [a-z]+")
_FROM_NOW = re.compile(r"now(?: ?[+-] ?\d+ ?[a-z]*)?")
_PERIOD = re.compile(r"(?:this|last|next) (week|month|quarter|year)")
_STARTS = {"week": WEEK, "month": MONTH, "quarter": MONTH, "year": YEAR}

#: The two words pandas takes for a date, in small letters only.
_TYPED = ("today", "now")
_QUOTED = re.compile(r"""(["'])(today|now)\1""")

#: Today in SQL. `date()` with nothing in it is SQLite's.
_SQL = re.compile(
    r"""\b(?:current_(?:date|time|timestamp)|localtime(?:stamp)?)\b
      | '\s*(?:now|today)\s*' (?:::|\s*[,)])
      | \b(?:date|timestamp)\s*'\s*(?:now|today)\s*'
      | \b(?:now|today|get_current_timestamp|transaction_timestamp)\s*\(\s*\)
      | \b(?:date|time|datetime|julianday|unixepoch)\s*\(\s*\)
    """, re.VERBOSE | re.IGNORECASE)


def value_part(text: Any) -> Optional[str]:
    """How much of the clock a value typed into Filter Rows goes by."""
    low = " ".join(str(text).lower().split())
    if _FROM_NOW.fullmatch(low):
        return MINUTE
    if _FROM_TODAY.fullmatch(low):
        return DAY
    period = _PERIOD.fullmatch(low)
    return _STARTS[period.group(1)] if period else None


# ------------------------------------------------------------- as a step runs

def _date_typed(cells) -> bool:
    from pandas.api.types import is_datetime64_any_dtype

    return is_datetime64_any_dtype(cells)


def _reads_as_dates(cells) -> bool:
    """Whether there is a date in a column of text. Not one of the two words:
    a cell that says "now" is no date to compare anything with."""
    import warnings

    import pandas as pd
    from pandas.api.types import is_numeric_dtype

    if is_numeric_dtype(cells):         # and true or false
        return False
    cells = cells.dropna()
    cells = cells[~cells.isin(_TYPED)]
    # the first few settle it nearly always, and reading them all as dates
    # takes as long as the filter does
    for part in (cells.iloc[:200], cells.iloc[200:]):
        if len(part):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                found = pd.to_datetime(part, errors="coerce", dayfirst=True,
                                       format="mixed", utc=True)
            if found.notna().any():
                return True
    return False


def _compared(table, column: str, match: str, values: Iterable[str]) -> set:
    """What one comparison of Filter Rows goes by."""
    found = {part for value in values if (part := value_part(value))}
    if not found or column not in getattr(table, "columns", ()):
        return set()
    listed = match in ("is one of", "is not one of")
    if match not in ("equals", "does not equal", "between", "=", "!=") \
            and match[:1] not in "<>" and not listed:
        return set()                    # it looks for the words themselves
    cells = table[column]
    return found if _date_typed(cells) or (
        not listed and _reads_as_dates(cells)) else set()


def _in_code(table, text: str) -> set:
    """What a pandas expression goes by. A quoted word is only a date to it
    beside a column of dates; beside any other it is a word."""
    words = {word for _quote, word in _QUOTED.findall(text)}
    if not words or not any(
            _date_typed(table[name]) and str(name) in text
            for name in getattr(table, "columns", ())
            if list(table.columns).count(name) == 1):
        return set()
    return {MINUTE if "now" in words else DAY}


def _wired_values(value: Any, column: str) -> list:
    """The texts in what was wired to a Value port, as Filter Rows takes it."""
    if isinstance(value, str):
        return [value]
    if hasattr(value, "columns"):
        value = value[column] if column in value.columns else value.iloc[:, 0]
    if hasattr(value, "tolist"):
        value = value.tolist()
    return [v for v in value if isinstance(v, str)] \
        if isinstance(value, (list, tuple, set, frozenset)) else []


def _filter_rows(p: Mapping[str, Any], inputs: Mapping[str, Any]) -> set:
    from .core.conditions import parse_condition

    table = inputs.get("table")
    column = str(p.get("column") or "").strip()
    match = str(p.get("match") or "")
    found: set = set()
    texts = []
    for name in ("value", "value_to"):
        wired = inputs.get(name)
        texts += (_wired_values(wired, column) if wired is not None
                  else [str(p.get(name) or "")])
    if match in ("is one of", "is not one of"):
        texts = [item for text in texts
                 for item in text.split("\n" if "\n" in text else ",")]
    found |= _compared(table, column, match, texts)
    for line in str(p.get("conditions") or "").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            for group in parse_condition("", line,
                                         getattr(table, "columns", ())):
                for name, op, value, _quoted in group:
                    found |= _compared(table, name, op, [value or ""])
    return found | _in_code(table, str(p.get("query") or ""))


def _date_arithmetic(p: Mapping[str, Any], _inputs=None) -> Collection[str]:
    text = str(p.get("end_date") or "").strip()
    return _DAILY if (p.get("mode") != "shift"
                      and not str(p.get("end_column") or "").strip()
                      and (not text or text in _TYPED)) else _NONE


def _complete_dates(p: Mapping[str, Any], _inputs=None) -> Collection[str]:
    return _DAILY if p.get("span") == "explicit" and any(
        str(p.get(end) or "").strip() in _TYPED
        for end in ("start", "end")) else _NONE


def _date_part(p: Mapping[str, Any], _inputs=None) -> Collection[str]:
    return _DAILY if "age in" in f"{p.get('part')}\n{p.get('extra_parts')}".lower() \
        else _NONE


def _table(p: Mapping[str, Any], _inputs=None) -> Collection[str]:
    """A date column with one of the words typed in a cell. TODAY() and NOW()
    say so for themselves (`core.sheet`)."""
    text = str(p.get("data") or "")
    if not any(f'"{word}"' in text for word in _TYPED):
        return _NONE
    data = json.loads(text)
    dates = [i for i, column in enumerate(data["columns"])
             if column.get("type") == "date"]
    return _DAILY if any(row[i] in _TYPED for row in data["rows"]
                         for i in dates if i < len(row)
                         and isinstance(row[i], str)) else _NONE


def _sql(p: Mapping[str, Any], _inputs=None) -> Collection[str]:
    # The day even for the time of day: a query that stamps its rows with the
    # time would otherwise run, and all that is below it, on every Run.
    return _DAILY if p.get("source") != "table" \
        and _SQL.search(str(p.get("query") or "")) else _NONE


_AS_IT_RUNS: "dict[str, Callable[..., Collection[str]]]" = {
    "flograph.connect.duckdb_query": _sql,
    "flograph.io.read_sqlite": _sql,
    "flograph.io.table": _table,
    "flograph.transform.complete_date_range": _complete_dates,
    "flograph.transform.date_arithmetic": _date_arithmetic,
    "flograph.transform.date_part": _date_part,
    "flograph.transform.expression": lambda p, inputs: _in_code(
        inputs.get("table"), str(p.get("expressions") or "")),
    "flograph.transform.filter_rows": _filter_rows,
    "flograph.viz.gantt":
        lambda p, _inputs: _DAILY if p.get("show_today") else _NONE,
}


def parts(type_id: str, params: Mapping[str, Any],
          inputs: Mapping[str, Any]) -> Collection[str]:
    """What of the clock this run of a step goes by, besides what it notes
    itself. Asked on the step's own thread, and never raises: a setting that
    can't be read is the step's to complain about."""
    ask = _AS_IT_RUNS.get(type_id)
    if ask is None:
        return _NONE
    try:
        return ask(params, inputs)
    except Exception:
        return _NONE


# ---------------------------------------------- about a result saved before

def _filter_before(p: Mapping[str, Any], wired: Collection[str]) -> bool:
    if "value" in wired or "value_to" in wired:
        return True                     # no telling what came in
    typed = [str(p.get(name) or "") for name in ("value", "value_to")]
    conditions, query = str(p.get("conditions") or ""), str(p.get("query") or "")
    items = [item for text in typed for item in re.split(r"[\n,]", text)]
    items += re.split(r"[=<>\n]|\band\b|\bor\b", conditions)
    return ("${" in "".join((*typed, conditions, query))
            or any(value_part(item.strip(" \"'")) for item in items)
            or _QUOTED.search(query) is not None)


def _date_before(p: Mapping[str, Any]) -> bool:
    return not p.get("value") and not (
        p.get("allow_blank") and (p.get("preset") or "fixed") == "fixed")


def _range_before(p: Mapping[str, Any]) -> bool:
    value = str(p.get("value") or "").strip()
    return not value.startswith("[") and not (
        value == "whole range" and p.get("minimum") and p.get("maximum"))


def _gantt_before(p: Mapping[str, Any]) -> bool:
    return bool(p.get("show_today")
                or not p.get("project_start") and not p.get("start"))


_BEFORE: "dict[str, Callable[[Mapping[str, Any]], bool]]" = {
    "flograph.input.date": _date_before,
    "flograph.input.date_range": _range_before,
    "flograph.input.date_time": lambda p: not p.get("value"),
    "flograph.input.input_panel":
        lambda p: "date" in str(p.get("fields") or "").lower(),
    "flograph.io.save_report": lambda p: "{date" in str(p.get("path")).lower(),
    "flograph.io.save_report_markdown":
        lambda p: "{date" in str(p.get("path")).lower(),
    "flograph.io.table": lambda p: bool(_table(p) or re.search(
        r"\b(?:today|now)\s*\(", str(p.get("data") or ""), re.IGNORECASE)),
    "flograph.transform.expression":
        lambda p: _QUOTED.search(str(p.get("expressions") or "")) is not None,
    "flograph.viz.gantt": _gantt_before,
}


def may_go_by(type_id: str) -> bool:
    """Whether what this kind of step gives can depend on what day it is."""
    return type_id in _AS_IT_RUNS or type_id in _BEFORE


def did_go_by(type_id: str, params: Mapping[str, Any],
              wired: Collection[str] = ()) -> bool:
    """Whether a result with no note of a date beside it may have gone by one.
    `wired` names the ports something is wired to: when that settles it, the
    answer is yes, for a step that is run again once costs less than one that
    never is. Never raises."""
    try:
        if type_id == "flograph.transform.filter_rows":
            return _filter_before(params, wired)
        ask = _BEFORE.get(type_id) or _AS_IT_RUNS.get(type_id)
        return ask is not None and bool(ask(params))
    except Exception:
        return True
