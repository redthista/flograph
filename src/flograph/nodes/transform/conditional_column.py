"""Conditional Column

Add a column whose value is chosen by a list of *if / then* rules — Power
Query's *Conditional Column*, without dropping into an Expression. Rules are
tried top to bottom and the first one that matches wins; a bare `=> value`
line at the end is the "otherwise" fallback.

```
score >= 90    => A
score >= 80    => B
score >= 70    => C
               => F
```

The left-hand side is `column operator value`. Operators: `=`, `!=`, `<`,
`<=`, `>`, `>=`, `contains`, `does not contain`, `starts`, `ends`,
`matches` (a regex, found anywhere in the cell), `is empty`, `is not empty`.
Results that look like a number become one, unless they start with a zero
like 007 or are in quotes; `@column` copies that column's value for the row.

The column decides how a value is read, as in Filter Rows:

- **Numbers:** 1,000 and £1,000 are 1000. A word stops the step.
- **Dates:** `due < today`, `due >= 2026-04-03`, `due = this month`,
  `due < today - 30`. 03/04/2026 is read in the flow's date order.
- **True or false:** `paid = yes`, `true` and `1` mean the same.
- **Times and lengths of time:** `start > 9:30`, `open >= 2 days`.
- **Text:** capitals don't matter unless *Match case* is ticked. A cell
  written as a number, a date or a time counts as one when you compare it
  with one; one with marks in it, like £1,500 or 45%, needs Convert Types in
  front. 007, 1.10 and 1E5 are codes, and equal only themselves.
- **Blanks** pass only `is empty`, `!=` and `does not contain`.

One rule can test several things, joined with `and` / `or`. `and` binds
tighter, as in maths, so `a and b or c` means *(a and b) or c*:

```
region = North and units >= 100    => big north
status = open or status = pending  => live
status = open or pending           => live
score > 50 and < 80                => middle
```

A condition missing its column or its operator repeats the one before it,
so `open or pending` tests `status` both times. Put a value in quotes when
it has `and` / `or` in it (`name = "Tom and Jerry"`); in a column of text a
quoted value is just that text. A column with a space in its name is written as it
is spelled, or in backticks: `` `unit price` > 5 ``.
"""
NODE = {
    "label": "Conditional Column",
    "category": "Transform",
    "version": "1.3",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "output_column", "type": "string", "label": "New column",
     "default": "category"},
    {"name": "rules", "type": "text", "label": "Rules (if => then)",
     "default": "",
     "placeholder": "units > 200 => top\n"
                    "units >= 100 and region = North => high\n"
                    "units >= 50 or priority = yes => medium\n=> low"},
    {"name": "case_sensitive", "type": "bool", "label": "Match case",
     "default": False},
]


def _coerce(text):
    """A typed result as what goes in the cells."""
    from flograph.core.column_refs import is_quoted, unquote

    t = text.strip()
    if is_quoted(t):
        return unquote(t)
    digits = t.lstrip("+-")
    if "_" in t or digits[:1] == "0" and digits[1:2].isdigit():
        return t        # 007 is a code
    if t.lower() in ("true", "false"):
        return t.lower() == "true"
    try:
        return int(t)
    except ValueError:
        pass
    try:
        return float(t)
    except ValueError:
        return t


def _parse_rule(lineno, line, columns=()):
    from flograph.core.column_refs import find_outside_quotes
    from flograph.core.conditions import parse_condition

    at = find_outside_quotes(line, "=>")
    if at == -1:
        raise ValueError(f"rule {lineno}: expected 'condition => result', "
                         f"got {line!r}")
    cond, result = line[:at].strip(), line[at + 2:].strip()
    if not cond:
        return (None, result)  # else / fallback
    return (parse_condition(f"rule {lineno}", cond, columns), result)


def run(ctx, table):
    import pandas as pd

    from flograph.core.column_refs import unquote
    from flograph.core.conditions import condition_mask, rule_lines
    from flograph.core.headings import find

    p = ctx.params
    name = p["output_column"].strip()
    if not name:
        raise ValueError("'New column' is empty")

    rules, fallback = [], pd.NA
    seen_else = False
    for lineno, line in rule_lines(p["rules"], table.columns, ctx):
        groups, result = _parse_rule(lineno, line, table.columns)
        if groups is None:
            fallback = result
            seen_else = True
        elif seen_else:
            raise ValueError(f"rule {lineno}: rules after the '=> {fallback}' "
                             "fallback can never match")
        else:
            rules.append((groups, result))
    if not rules:
        raise ValueError("no rules given — one 'condition => result' per line")

    def resolved(result):
        if isinstance(result, str) and result.startswith("@"):
            return table[find(table, unquote(result[1:]))]
        return _coerce(result) if isinstance(result, str) else result

    fb = resolved(fallback)
    out = pd.Series(list(fb) if isinstance(fb, pd.Series) else [fb] * len(table),
                    index=table.index, dtype=object)

    unassigned = pd.Series(True, index=table.index)
    case = bool(p.get("case_sensitive"))
    for groups, result in rules:
        hit = condition_mask(table, groups, ctx, case=case) & unassigned
        val = resolved(result)
        if isinstance(val, pd.Series):
            out.loc[hit] = val.loc[hit]
        else:
            out.loc[hit] = val
        unassigned &= ~hit

    result = table.copy(deep=False)
    result[name] = out.infer_objects()
    ctx.log(f"{name!r} from {len(rules)} rule(s); "
            f"{int((~unassigned).sum())}/{len(table)} rows matched a rule")
    return result
