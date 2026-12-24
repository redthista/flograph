"""Data Quality Gate

Validate a table against a list of rules and let the rest of the flow branch
on the result. Three outputs: **passed** is a single bool (every rule held),
**report** is one row per rule with its violation count and a few example bad
values, and **clean** is the input with every row that broke a row-level rule
removed.

One rule per line, `column check [args]`. Blank lines and lines starting with
`#` are ignored. Checks:

    order_id     not_null
    order_id     unique
    status       in  open | closed | pending
    amount       between 0 and 100000
    amount       >= 0
    due          >= 2026-04-03
    email        regex  ^[^@]+@[^@]+\\.[^@]+$
    country      max_null_pct 2
    @rows        >= 1000

A column with a space in its name is written as it is spelled
(`unit price >= 0`) or in backticks (`` `unit price` not_null ``).
`@rows` is the table-level row count. `max_null_pct N` passes when the column
is blank in at most N% of rows. Everything else is a row-level check and
feeds the **clean** output.

A value is read by its column, as in Filter Rows: 1,000 beside numbers is
1000, and dates can be `today - 7` or `2026-04`. Capitals count. `regex` has
to fit the whole cell. Blanks (nothing there, or only spaces) are for
`not_null` to find, and pass every other check but `unique`, where two of
them are a repeat.

**On fail** decides what a failing gate does: `report only` just fills the
outputs, `raise` stops the node (and everything downstream of it) with the
summary as the error — the way you make a bad feed block a report.
"""
NODE = {
    "label": "Data Quality Gate",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [
        ("passed", "bool"),
        ("report", "dataframe"),
        ("clean", "dataframe"),
    ],
}
PARAMS = [
    {"name": "on_fail", "type": "choice", "label": "On fail",
     "options": ["report only", "raise"], "default": "report only"},
    {"name": "rules", "type": "text", "label": "Rules",
     "default": "",
     "placeholder": "order_id not_null\nstatus in open | closed\namount between 0 and 1e6\n@rows >= 1"},
]

_COMPARATORS = (">", ">=", "<", "<=", "==", "!=")


def _num(token):
    from flograph.core.conditions import typed_number

    number = typed_number(token)
    if number is None:
        raise ValueError(f"expected a number, got {token!r}")
    return number


def _leading_column(line, spaced):
    """(column, rest) off the front of a rule line: a name in backticks, a
    table column with a space in its name, or else the first word."""
    if line.startswith("`"):
        end = line.find("`", 1)
        return (line[1:end], line[end + 1:]) if end != -1 else (None, "")
    for name in spaced:
        if line.startswith(name) and line[len(name):len(name) + 1].isspace():
            return name, line[len(name):]
    parts = line.split(None, 1)
    return parts[0], (parts[1] if len(parts) > 1 else "")


def _parse_rules(text, columns=(), ctx=None):
    from flograph.core.conditions import rule_lines

    # longest first, so `unit price usd` is never read as `unit price`
    spaced = sorted((str(c) for c in columns
                     if any(ch.isspace() for ch in str(c))),
                    key=len, reverse=True)
    rules = []
    for lineno, line in rule_lines(text, columns, ctx):
        column, rest = _leading_column(line, spaced)
        parts = rest.split()
        if not column or not parts:
            raise ValueError(
                f"rule line {lineno}: expected 'column check [args]', got {line!r}")
        check, args = parts[0].lower(), parts[1:]
        rules.append((lineno, line, column, check, args))
    return rules


def _examples(series, mask, limit=5):
    bad = series[mask]
    if bad.empty:
        return ""
    seen = list(dict.fromkeys(str(v) for v in bad.tolist()))
    head = ", ".join(seen[:limit])
    return head + (" …" if len(seen) > limit else "")


def _passing(cells, column, check, args, ctx):
    """The rows that pass a check on their value."""
    from flograph.core.column_refs import is_quoted, split_keyword, unquote
    from flograph.core.conditions import mask, same_value, shown_text

    typed = " ".join(args)
    if check == "in":
        allowed = [a.strip() for a in typed.split("|") if a.strip()]
        if not allowed:
            raise ValueError(f"'in' needs values, e.g. "
                             f"'{column} in a | b | c'")
        return same_value(cells, allowed)
    if check == "between":
        ends = split_keyword(typed, "and")
        ends = ends if len(ends) > 1 else args
        if len(ends) != 2:
            raise ValueError(f"'between' needs two bounds, e.g. "
                             f"'{column} between 0 and 100'")
        return mask(cells, ">=", ends[0], case=True, column=column, ctx=ctx) \
            & mask(cells, "<=", ends[1], case=True, column=column, ctx=ctx)
    if check == "regex":
        if not typed:
            raise ValueError("'regex' needs a pattern")
        return shown_text(cells).astype("string").str.fullmatch(typed) \
            .fillna(False).astype(bool)
    if check not in _COMPARATORS:
        raise ValueError(f"unknown check {check!r} (not_null, unique, in, "
                         f"between, regex, max_null_pct, or a comparator)")
    return mask(cells, "=" if check == "==" else check,
                unquote(typed) or "0", quoted=is_quoted(typed), case=True,
                column=column, ctx=ctx)


def run(ctx, table):
    import pandas as pd

    from flograph.core.conditions import blank, distinct
    from flograph.core.headings import find

    rules = _parse_rules(ctx.params.get("rules"), table.columns, ctx)
    if not rules:
        raise ValueError("no rules given — add at least one 'column check' line")

    rows = []
    row_level_bad = pd.Series(False, index=table.index)

    for lineno, text, column, check, args in rules:
        table_level = column == "@rows"
        violations = 0
        example = ""
        removes_rows = False

        try:
            cells = None if table_level else table[find(table, column)]
            if table_level:
                if check not in _COMPARATORS:
                    raise ValueError(f"@rows needs a comparator "
                                     f"({'/'.join(_COMPARATORS)}), got "
                                     f"{check!r}")
                target = str(_num(" ".join(args) or "0"))
                ok = bool(_passing(pd.Series([len(table)]), column, check,
                                   [target], ctx).iloc[0])
                violations = 0 if ok else len(table)
                example = "" if ok else f"row count is {len(table)}"

            elif check == "max_null_pct":
                limit = _num(args[0]) if args else 0.0
                blanks = blank(cells)
                pct = float(blanks.mean() * 100.0) if len(table) else 0.0
                ok = pct <= limit
                violations = 0 if ok else int(blanks.sum())
                example = "" if ok else f"{pct:.1f}% null (limit {limit:g}%)"

            else:
                if check == "not_null":
                    mask = blank(cells)
                    cells = table.index.to_series()
                elif check == "unique":
                    mask = cells.duplicated(keep=False)
                    if cells.dtype == object:       # TRUE is not a second 1
                        mask &= pd.Series(distinct(cells)[0], cells.index) \
                            .duplicated(keep=False)
                else:       # a blank passes, and is for not_null to find
                    mask = ~_passing(cells, column, check, args, ctx) \
                        & ~blank(cells)
                violations = int(mask.sum())
                example = _examples(cells, mask)
                row_level_bad |= mask
                removes_rows = True
        except ValueError as exc:
            if hasattr(exc, "fix"):     # says all by itself what to do
                raise
            raise ValueError(f"rule line {lineno}: {exc}") from None

        rows.append({
            "rule": text,
            "column": column,
            "check": check,
            "scope": "table" if table_level else ("row" if removes_rows else "column"),
            "violations": violations,
            "passed": violations == 0,
            "examples": example,
        })

    report = pd.DataFrame(rows, columns=[
        "rule", "column", "check", "scope", "violations", "passed", "examples"])
    passed = bool(report["passed"].all())
    clean = table[~row_level_bad]

    failed = report[~report["passed"]]
    if passed:
        ctx.log(f"all {len(report)} rules passed")
    else:
        summary = "; ".join(
            f"{r.rule} ({r.violations})" for r in failed.itertuples())
        ctx.log(f"{len(failed)}/{len(report)} rules failed: {summary}")
        if ctx.params.get("on_fail") == "raise":
            raise ValueError(f"data quality gate failed — {summary}")

    return {"passed": passed, "report": report, "clean": clean}
