"""Expression

Add or overwrite columns by formula — one assignment per line, e.g.:

    margin = revenue - cost
    ratio = round(margin / revenue, 2)
    big order = qty >= 100
    north = region = 'North'
    size = if(qty >= 100, "big", "small")
    label = region & " - " & size

The right-hand side can do arithmetic and brackets, compare (`>=`, `<>`, and
`=` or `==`; text goes in quotes), and combine with `and`, `or` and `not`.
Each side of those is a test, `approved = "Yes"` and not `approved`, or a
column of true and false or of 1 and 0. A later line can use a column an
earlier one made, and assigning to an existing column overwrites it. Lines
starting with `#` are skipped.

These functions give one value for each row, much as in Excel:

- `if(test, then, else)`, `coalesce(a, b)` (the first that isn't blank) and
  `isblank(a)`. A blank passes only `isblank` and the tests for *not equal*;
  a `not` turns that round, so `not (a > 1)` is true for a blank.
  Leave out the last value of `if`, or write `None`, for a blank cell.
- `round(a, 2)`, `floor`, `ceil`, `abs`, `sqrt`, `exp`, `log10`, and `log` for
  the natural logarithm
- `max(a, b)` and `min(a, b)`, which skip blanks
- `left(a, 3)`, `right(a, 3)`, `mid(a, 2, 3)`, `upper`, `lower`, `trim` and
  `len`
- `year`, `month` and `day` of a date. To add days to one, use the Date
  Arithmetic step.

`&` joins texts, numbers and dates into one text, and a blank adds nothing.
Between two columns of numbers it needs a text: `a & "" & b`. Put what is
joined in brackets to compare it: `(a & b) = "x1"`. With `+` between texts the
answer is blank where one of them is.

A column with a space in its name can be written as it is spelled, or in
backticks — `line total = unit price * qty` and
`` `line total` = `unit price` * qty `` both work. A name with other
punctuation in it and no space, like `price($)`, needs the backticks, and
so does one that is a number: a bare `2025` is the number.

What pandas can do with a column works as well, such as `price.sum()` or
`name.str.contains("x")`. Text has to match in capitals too, and `+` joins
amounts held as text. Where none of the above is in the formula, as in
`n != 3`, a blank in a column of whole numbers with gaps gives a blank: write
`n <> 3`. Whatever else needs numbers stops at amounts held as text, and
offers to put Convert Types in front. A date goes in quotes too,
`'2026-04-03'` or in the flow's date order. In a column of dates it means the
whole day, so `day <= '2026-04-03'` is true at noon on the 3rd. Two columns of
dates or times are compared by time, also when they are held as text.
"""
NODE = {
    "label": "Expression",
    "category": "Transform",
    "version": "1.3",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "expressions", "type": "text", "label": "Assignments",
     "default": "",
     # The box in the Properties panel shows the first five.
     "placeholder": "margin = revenue - cost\n"
                    "line total = unit price * qty\n"
                    "size = if(qty >= 100, \"big\", \"small\")\n"
                    "label = region & \" - \" & size\n"
                    "ratio = round(margin / revenue, 2)\n"
                    "big order = qty >= 100\n"
                    "north = region = 'North'\n"
                    "gap = abs(margin)\n"
                    "euros = `price($)` * 0.92",
     "insert_columns": "inline"},
]


def _used(table, formula):
    """The columns a formula names."""
    import re

    from flograph.core.column_refs import quote_bare_columns, segments
    from flograph.core.headings import find

    names, found = [], []
    for chunk, quoted in segments(quote_bare_columns(formula, table.columns)):
        if not quoted:
            names += re.findall(r"(?<![\w.@])[^\W\d]\w*(?!\w|\s*\()", chunk)
        elif chunk.startswith("`"):
            names.append(chunk.strip("`"))
    for name in names:
        try:
            found.append(find(table, name))
        except ValueError:              # `and`, say
            pass
    return list(dict.fromkeys(found))


def _answer(table, formula, ctx, lineno):
    """What a formula makes. Where pandas stops it doesn't say at which
    column, so that is found out by holding them another way."""
    import pandas as pd

    from flograph.core.amounts import amounts, is_number, look, read
    from flograph.core.conditions import evaluate
    from flograph.core.formulas import Held, NoTest
    from flograph.core.pairing import blank

    first = Held(ctx)
    try:
        return evaluate(table, formula, first)
    except (TypeError, NotImplementedError) as exc:
        trouble = exc
    finally:
        first.tell(ctx)

    def held_as(cells, ctx=None):
        other, said = table.copy(deep=False), Held(ctx)
        for label, series in cells.items():
            other[label] = series
        try:
            answer = evaluate(other, formula, said)
        except (TypeError, NotImplementedError):
            return None
        said.tell(ctx, first.lines)
        return answer

    looks = {label: look(table[label]) for label in _used(table, formula)}
    empty = [label for label in looks if blank(table[label]).all()]
    # numbers and blanks in a column of anything
    given = {label: amounts(table[label], label, "std") for label in looks
             if table[label].dtype == object and is_number(table[label])}
    # Those are decimals, which can't hold an id of 17 digits. An old formula
    # goes on with them, as Int64 has other answers for a blank, and so does a
    # product or a total, which may run over. Two of these can be added.
    for label in given.keys() & getattr(trouble, "whole", ()):
        cells = given[label]
        if 2 ** 53 < cells.abs().max() < 2 ** 62 \
                and (table[label][cells.notna()] % 1 == 0).all():
            given[label] = pd.array(
                [None if gap else int(cell) for cell, gap
                 in zip(table[label], cells.isna())], dtype="Int64")
    blanks = {}
    for dtype in ("str", "float64") if empty or given else ():
        nothing = pd.Series(index=table.index, dtype=dtype)
        # As text, a column of "" keeps those: they are not isna().
        blanks = given | {
            label: nothing if dtype != "str" or table[label].isna().all()
            else table[label].astype("str") for label in empty}
        answer = held_as(blanks, ctx)
        if answer is not None:
            return answer
    if isinstance(trouble, NoTest):
        raise trouble
    numbers = {label: read(table[label], k.marks) for label, k in looks.items()
               if k.kind in ("plain", "marked", "mixed")}
    if numbers and held_as(blanks | numbers) is not None:
        for label in numbers:
            others = {name: numbers[name] for name in numbers if name != label}
            if held_as(blanks | others) is None:
                amounts(table[label], label, "sum")     # stops
    # len(name) * price needs no number in name: only the columns in the piece
    # that stopped can be at fault.
    looks = {label: k for label, k in looks.items()
             if label in getattr(trouble, "columns", looks)}
    words = [str(label) for label, k in looks.items()
             if label in numbers or k.kind == "words"]
    if words:
        raise ValueError(
            f"line {lineno}: {formula!r} needs numbers, and "
            f"{' and '.join(words)} {'hold' if len(words) > 1 else 'holds'} "
            f"text" + (". To join text, write & in place of +"
                       if "+" in formula else "")
        ) from None
    others = [f"{label}, such as {table[label].dropna().iloc[0]}"
              for label in looks if label not in empty
              and not is_number(table[label])]
    if others:
        raise ValueError(f"line {lineno}: {formula!r} can't be worked out "
                         f"with {' and '.join(others)}") from None
    raise trouble


def run(ctx, table):
    from flograph.core.column_refs import split_assignment
    from flograph.core.conditions import rule_lines
    from flograph.core.formulas import FormulaError
    from flograph.core.headings import reads, twins

    lines = list(rule_lines(ctx.params["expressions"], table.columns, ctx))
    if not lines:
        raise ValueError("no expressions given")
    result = table.copy(deep=False)
    for lineno, line in lines:
        parts = split_assignment(line)
        if parts is None or not parts[0] or not parts[1]:
            raise ValueError(f"line {lineno}: expected 'new_column = expression', "
                             f"got {line!r}")
        # the assignment is made here rather than by eval: pandas names a
        # backticked target BACKTICK_QUOTED_STRING_<name>
        target, expression = parts
        try:
            answer = _answer(result, expression, ctx, lineno)
        except ValueError as stop:
            if getattr(stop, "fix", None) and str(stop.column) not in map(
                    str, table.columns):
                stop.fix = None     # an earlier line made that column
            if isinstance(stop, FormulaError) and len(lines) > 1:
                raise FormulaError(f"line {lineno}: {stop}") from None
            raise
        twins(result, [target])
        if target not in result.columns:    # 2025, held as a number
            target = next((label for label in result.columns
                           if reads(label) == reads(target)), target)
        result[target] = answer
    return result
