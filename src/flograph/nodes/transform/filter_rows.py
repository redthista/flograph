"""Filter Rows

Keep the rows that match; the rest come out of "rejected".
• Pick a Column, how to Match, and a Value.
• Text: contains, starts with, equals… — * is any text, ? one character.
• Lists: is one of — North, South, n*
• Numbers and dates: > >= < <= between — 100, 2026-10-05, today - 7, this month
• Empty cells: is blank / is not blank
• Wire a control into "value" to filter from a dashboard.
• Several conditions, or a pandas query: Advanced options.

In detail:

- **Text:** contains, starts with, ends with, equals (and their
  opposites). `*` stands for any run of characters and `?` for one; every
  other character means itself. Case is ignored unless *Match case* is
  ticked. *matches pattern* takes a regular expression instead, and finds
  it anywhere in the cell.
- **Lists:** *is one of* / *is not one of* take several values, one per
  line or separated by commas: `North, South, East`. Beside numbers `1,000`
  is one number, but `1,250` is two, 1 and 250, and the log says so.
- **Numbers and dates:** `>`, `>=`, `<`, `<=`, equals, and *between*
  (both ends included; the second value goes in *To*). Beside numbers,
  `1,000` and `£1,000` are 1000. A column of dates — or of text that reads
  as dates, as a CSV's often is — compares the value as a date:
  `2026-10-05`, `5 Oct 2026`, `05/10/2026` (in the flow's date order),
  `2026-10` (the month) or `2026` (the year).
- **Times and lengths of time**, as text too: `9:30`, `1:15 pm`, `2 days`,
  `1h 30m`. So are months (`Apr-26`, from its first day) and amounts of one
  thing (`12 kg`).
- **Numbers held as text** are read if they are plain digits. Ones with
  marks in them, like £1,500 or 45%, stop the step: put Convert Types in
  front. A value like 007 or 1.10, which no plain number is written as, is
  a code and equals only itself: 007 is not 7. Cells that are no number,
  date or time don't pass, and the log counts them.
- **True or false** columns take true, false, yes, no, 1 and 0.
- **Dates that move:** `today`, `yesterday`, `tomorrow`, `today - 7`,
  `today + 2 weeks`, `now`, `this week` / `month` / `quarter` / `year` (and
  `last` / `next` ones), `last 30 days`, `next 3 months`. A flow that keeps
  "the last 30 days" means the last 30 days whenever it runs.
- A value that names a day, month or year means all of it: `<= 2026-10-05`
  keeps all of the 5th, *equals* `this month` keeps the month, `> 2026`
  starts in 2027.
- **Blanks:** a blank cell matches nothing, so *does not contain* and
  *does not equal* keep it; *is blank* / *is not blank* find the empty
  cells (nothing in them, or only spaces) and need no value.

**Driving it from a dashboard:** wire a control into the **value** input
— a Slider, Date, Choice or Text — and it replaces the Value box; wire a
Between Slider's `low` and `high` into **value** and **value_to** for
*between*. A list wired into **value** suits *is one of* — and so does a
table: its column of the same name (or its only column) gives the values,
so *is one of* keeps the rows whose customer appears in another table (and
none if that table has no rows). Text in it finds the same text only.

**Advanced options:**

- **Conditions** — several conditions in Conditional Column's language,
  one per line; a row has to pass every line. `region = North and units >= 100`,
  `status = open or pending`, `name does not contain test`. Operators:
  `=`, `!=`, `<`, `<=`, `>`, `>=`, `contains`, `does not contain`,
  `starts with`, `ends with`, `matches`, `is empty`, `is not empty` — each
  matching as the dropdown of the same name does.
- **Query expression** — a pandas query, e.g. `price > 5 and region == 'North'`.
  A column with a space in its name can be written as it is spelled
  (`unit price > 5`) or in backticks (`` `unit price` > 5 ``). Here capitals
  matter. Each side of `and`, `or` and `not` is a test, `paid == 'Yes'` and not
  `paid`, or a column of true and false or of 1 and 0. For *not equal* write
  `<>`, which keeps the blank cells of every column. In a column of dates a
  quoted date means what it means above:
  `day <= '2026-04-03'` keeps all of the 3rd. In a column of text it is only
  a word, so `<=` and the like stop where the alphabet has the dates in another
  order or would leave out part of that day, and `==` finds the very same text.

Everything filled in has to pass: the dropdowns, each Conditions line and
the query.

Untick *Output rejected rows* when nothing reads the second port: it then
carries an empty table, so a large table isn't held twice in the cache.
"""
_CONTROLS = ["flograph.input.slider", "flograph.input.date",
             "flograph.input.choice", "flograph.input.text",
             "flograph.input.number", "flograph.input.between_slider"]
NODE = {
    "label": "Filter Rows",
    "category": "Transform",
    "version": "1.4",
    "inputs": [("table", "dataframe"),
               ("value", "any", {"optional": True, "suggest": _CONTROLS}),
               ("value_to", "any",
                {"optional": True,
                 "suggest": ["flograph.input.between_slider",
                             "flograph.input.slider", "flograph.input.date"]})],
    "outputs": [("filtered", "dataframe"), ("rejected", "dataframe")],
}
# The matches that look only at the cell, so need no Value.
BLANK = ["is blank", "is not blank"]
ONE_OF = ["is one of", "is not one of"]
# What the Match dropdown shows, as core.conditions calls it.
OPERATORS = {"contains": "contains", "does not contain": "not contains",
             "starts with": "starts", "ends with": "ends", "equals": "=",
             "does not equal": "!=", "is one of": "in",
             "is not one of": "not in", "> greater than": ">",
             ">= greater than or equal": ">=", "< less than": "<",
             "<= less than or equal": "<=", "between": None,
             "is blank": "is empty", "is not blank": "is not empty",
             "matches pattern (regex)": "matches"}
MATCHES = list(OPERATORS)
_NEEDS_VALUE = {"match": [m for m in MATCHES if m not in BLANK]}
PARAMS = [
    {"name": "column", "type": "columns", "label": "Column", "default": "",
     "multi": False},
    {"name": "match", "type": "choice", "label": "Match",
     "options": MATCHES, "default": "contains"},
    {"name": "value", "type": "string", "label": "Value", "default": "",
     "placeholder": "apple, 100, 2026-10-05, today - 7",
     "visible_when": _NEEDS_VALUE},
    {"name": "value_to", "type": "string", "label": "To", "default": "",
     "placeholder": "the other end, included",
     "visible_when": {"match": ["between"]}},
    {"name": "case_sensitive", "type": "bool", "label": "Match case",
     "default": False, "visible_when": _NEEDS_VALUE},
    {"name": "keep_rejected", "type": "bool", "label": "Output rejected rows",
     "default": True},
    {"name": "conditions", "type": "text", "label": "Conditions",
     "default": "", "section": "Advanced options", "folded": True,
     "placeholder": "region = North and units >= 100\n"
                    "status = open or pending"},
    {"name": "query", "type": "string", "label": "Query expression",
     "default": "", "placeholder": "col_a > 0 and col_b == 'x'",
     "section": "Advanced options", "folded": True},
]


def _condition_mask(table, column, match, value, value_to, case, whole, ctx):
    """The rows passing `column <match> value` (and `value_to`). `whole`: the
    values were wired in as a list."""
    from flograph.core.conditions import mask
    from flograph.core.headings import find

    if not column:
        raise ValueError("Pick the column to match in 'Column'")
    if match not in OPERATORS:
        raise ValueError(f"'Match' can't be {match!r}")
    cells = table[find(table, column)]
    how = dict(case=case, column=column, ctx=ctx, wild=not whole)
    if match == "between":
        if not value or not value_to:
            raise ValueError("'between' needs a value at both ends — "
                             "fill in Value and To")
        return mask(cells, ">=", value, **how) \
            & mask(cells, "<=", value_to, **how)
    if match in ONE_OF:
        # Wired values are whole: a comma in one is part of it, and so is a *.
        # Text among them is just that text: 1.10 is another code than 1.1.
        text, rest = [], [] if whole else _items(value, cells, ctx)
        for one in value if whole else ():
            text.append(one) if isinstance(one, str) \
                else rest.append(_as_value(one))
        hit = mask(cells, "in", text, quoted=True, **how) \
            | mask(cells, "in", rest, **how)
        return hit if match == "is one of" else ~hit
    return mask(cells, OPERATORS[match], value, **how)


def _items(value, cells, ctx):
    """The values of an *is one of* list: one per line, or comma-separated."""
    import re

    from flograph.core.amounts import is_number

    if "\n" in value:
        return [item.strip() for item in value.split("\n")]
    if is_number(cells):
        # Nobody lists a number as 000, so that comma marks thousands.
        value = re.sub(r"(?<![\d.])[1-9]\d{0,2}(?:,\d{3})*,0\d\d(?!\d)",
                       lambda found: found[0].replace(",", ""), value)
        if two := re.search(r"(?<![\d.])[1-9]\d{0,2}(?:,\d{3})+(?!\d)", value):
            ctx.log(f"{two[0]!r} is read as "
                    f"{' and '.join(two[0].split(','))}. If it is one number, "
                    f"leave out the comma")
    return [item.strip() for item in value.split(",")]


def _as_value(v):
    """What a wired input says, as the text the Value box would hold."""
    import datetime

    import pandas as pd

    from flograph.core.conditions import shown

    if v is None or pd.api.types.is_scalar(v) and pd.isna(v):
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple, set, frozenset)) or (
            hasattr(v, "tolist") and not hasattr(v, "year")):
        items = v.tolist() if hasattr(v, "tolist") else list(v)
        if not isinstance(items, list):     # a numpy scalar
            return _as_value(items)
        return "\n".join(_as_value(item) for item in items)
    if isinstance(v, datetime.datetime):
        if (v.hour, v.minute, v.second, v.microsecond) == (0, 0, 0, 0) \
                and v.tzinfo is None:
            return v.strftime("%Y-%m-%d")
        return v.isoformat(sep=" ")
    if isinstance(v, datetime.date):
        return v.isoformat()
    return shown(v)


# --------------------------------------------------------------- the boxes

def _conditions_mask(table, text, case, ctx):
    """Every line of the Conditions box, each in Conditional Column's
    language; a row has to pass them all."""
    from flograph.core.conditions import (condition_mask, parse_condition,
                                          rule_lines, typed_number)

    passed = None
    for lineno, line in rule_lines(text, table.columns, ctx):
        groups = parse_condition(f"Conditions line {lineno}", line,
                                 table.columns)
        # Quotes round a number make it a code: "7" is not 7.0 in a column of
        # text. A date is a date with or without them.
        groups = [[(column, op, value, quoted and op in ("=", "!=")
                    and typed_number(value) is not None)
                   for column, op, value, quoted in group]
                  for group in groups]
        hit = condition_mask(table, groups, ctx, case=case, wild=True)
        passed = hit if passed is None else passed & hit
    return passed


def _query_mask(table, query, ctx):
    import re

    import pandas as pd

    from flograph.core.conditions import evaluate

    try:
        hit = evaluate(table, query, ctx)
    except Exception as exc:
        # re.error from Python's regex engine; pyarrow-backed strings say
        # "Invalid regular expression" in an ArrowInvalid instead.
        if not (isinstance(exc, re.error)
                or "regular expression" in str(exc).lower()):
            raise
        raise ValueError(
            f"The text in .str.contains(...) is read as a pattern, and it "
            f"isn't a valid one ({exc}). `contains` already matches anywhere, "
            f"so leave out * wildcards, or add regex=False to match the text "
            f"exactly — or clear the query and use Column, Match and Value.") from None
    # Where it can't be told, the row didn't pass, and so was rejected.
    if isinstance(hit, pd.Series):
        if hit.dtype == object:
            hit = hit.fillna(False).infer_objects()
        if pd.api.types.is_bool_dtype(hit) or not len(hit):
            return hit.fillna(False).astype(bool)
    raise ValueError(f"The query {query!r} is no test that a row can pass, "
                     f"such as price > 5. A heading that is a number goes in "
                     f"backticks: `2025` > 100")


def _wired(v, column):
    """A wired table or column as its values; anything else as it is."""
    import pandas as pd

    from flograph.core.conditions import distinct
    from flograph.core.headings import find, reads

    if isinstance(v, pd.DataFrame):
        if reads(column) in map(reads, v.columns):
            v = v[find(v, column)]
        elif v.shape[1] == 1:
            v = v.iloc[:, 0]
        else:
            raise ValueError(
                f"A table wired into 'value' needs a column named {column!r} "
                f"or only one column; it has {v.shape[1]}")
    if isinstance(v, pd.Series):
        return distinct(v.dropna())[1]
    return v.tolist() if hasattr(v, "tolist") else v


def run(ctx, table, value=None, value_to=None):
    try:
        return _run(ctx, table, value, value_to)
    except ValueError as exc:
        if getattr(exc, "fix", None):       # it goes in front of the table
            exc.fix["port"] = "table"
        raise


def _run(ctx, table, value, value_to):
    import pandas as pd

    p = ctx.params
    match = p.get("match") or "contains"
    case = bool(p.get("case_sensitive"))
    column = str(p.get("column") or "").strip()
    from_table = isinstance(value, (pd.DataFrame, pd.Series))
    value, value_to = _wired(value, column), _wired(value_to, column)
    # A wired input stands in for its box.
    low = (_as_value(value) if value is not None
           else str(p.get("value") or "")).strip()
    high = (_as_value(value_to) if value_to is not None
            else str(p.get("value_to") or "")).strip()
    conditions = str(p.get("conditions") or "").strip()
    query = str(p.get("query") or "").strip()

    masks = []
    wanted, whole = low, isinstance(value, (list, tuple, set, frozenset))
    if match in ONE_OF:
        if whole:
            wanted = [one for one in value if _as_value(one)]
        if from_table and not wanted:
            ctx.log(f"the table wired into Value has no rows, so "
                    f"{'nothing' if match == 'is one of' else 'every row'} "
                    f"matches")
        elif low and not (wanted if whole else low.strip(", ")):
            raise ValueError(f"{match!r} needs at least one value")
    # The dropdowns are on once they have a value to look for — or need none.
    if low or high or match in BLANK or from_table and match in ONE_OF:
        masks.append(_condition_mask(table, column, match, wanted, high, case,
                                     whole, ctx))
    if conditions:
        masks.append(_conditions_mask(table, conditions, case, ctx))
    if query:
        masks.append(_query_mask(table, query, ctx))
    masks = [m for m in masks if m is not None]
    if not masks:
        return {"filtered": table, "rejected": table.iloc[0:0]}
    mask = masks[0]
    for more in masks[1:]:
        mask = mask & more
    ctx.log(f"kept {int(mask.sum())} / {len(table)} rows")
    rejected = table[~mask] if p.get("keep_rejected", True) else table.iloc[0:0]
    return {"filtered": table[mask], "rejected": rejected}
