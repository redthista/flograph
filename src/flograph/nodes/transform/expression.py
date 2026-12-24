"""Expression

Add or overwrite columns using pandas eval expressions — one assignment per
line, e.g.:

    margin = revenue - cost
    ratio = margin / revenue
    big order = qty >= 100
    north = region == 'North'
    gap = abs(margin)

The right-hand side can do arithmetic and brackets, compare (`>=`, `==`,
`!=`; text goes in quotes), combine with `and` / `or`, and call `abs`,
`sqrt`, `log`, `exp` and the like. A later line can use a column an
earlier one made, and assigning to an existing column overwrites it. Lines
starting with `#` are skipped.

A column with a space in its name can be written as it is spelled, or in
backticks — `line total = unit price * qty` and
`` `line total` = `unit price` * qty `` both work. A name with other
punctuation in it and no space, like `price($)`, needs the backticks, and
so does one that is a number: a bare `2025` is the number.

This is pandas' own language, so text has to match in capitals too, `+` joins
amounts held as text, and nothing can be compared with a blank: the answer
is False, or blank in a column of whole numbers with gaps. Whatever else
needs numbers stops at amounts held as text, and offers to put Convert Types
in front. A date goes in quotes too, `'2026-04-03'` or in the flow's date
order. In a column of dates it means the whole day, so `day <= '2026-04-03'`
is true at noon on the 3rd. Two columns of dates or times are compared by
time, also when they are held as text.
"""
NODE = {
    "label": "Expression",
    "category": "Transform",
    "version": "1.2",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "expressions", "type": "text", "label": "Assignments",
     "default": "",
     "placeholder": "margin = revenue - cost\n"
                    "ratio = margin / revenue\n"
                    "line total = unit price * qty\n"
                    "big order = qty >= 100\n"
                    "north = region == 'North'\n"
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
            names += re.findall(r"(?<![\w.@])[^\W\d]\w*", chunk)
        elif chunk.startswith("`"):
            names.append(chunk.strip("`"))
    for name in names:
        try:
            found.append(find(table, name))
        except ValueError:              # a function, or `and`
            pass
    return list(dict.fromkeys(found))


def _answer(table, formula, ctx, lineno):
    """What a formula makes. Where pandas stops it doesn't say at which
    column, so that is found out by holding them another way."""
    import pandas as pd

    from flograph.core.amounts import amounts, is_number, look, read
    from flograph.core.conditions import evaluate
    from flograph.core.pairing import blank

    try:
        return evaluate(table, formula, ctx)
    except (TypeError, NotImplementedError) as exc:
        trouble = exc

    def held_as(cells):
        other = table.copy(deep=False)
        for label, series in cells.items():
            other[label] = series
        try:
            return evaluate(other, formula)
        except (TypeError, NotImplementedError):
            return None

    looks = {label: look(table[label]) for label in _used(table, formula)}
    empty = [label for label in looks if blank(table[label]).all()]
    # numbers and blanks in a column of anything
    given = {label: amounts(table[label], label, "std") for label in looks
             if table[label].dtype == object and is_number(table[label])}
    blanks = {}
    for dtype in ("str", "float64") if empty or given else ():
        blanks = given | dict.fromkeys(
            empty, pd.Series(index=table.index, dtype=dtype))
        answer = held_as(blanks)
        if answer is not None:
            return answer
    numbers = {label: read(table[label], k.marks) for label, k in looks.items()
               if k.kind in ("plain", "marked", "mixed")}
    if numbers and held_as(blanks | numbers) is not None:
        for label in numbers:
            others = {name: numbers[name] for name in numbers if name != label}
            if held_as(blanks | others) is None:
                amounts(table[label], label, "sum")     # stops
    words = [str(label) for label, k in looks.items()
             if label in numbers or k.kind == "words"]
    if words:
        raise ValueError(
            f"line {lineno}: {formula!r} needs numbers, and "
            f"{' and '.join(words)} {'hold' if len(words) > 1 else 'holds'} "
            f"text" + (". Merge Columns joins text" if "+" in formula else "")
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
            raise
        twins(result, [target])
        if target not in result.columns:    # 2025, held as a number
            target = next((label for label in result.columns
                           if reads(label) == reads(target)), target)
        result[target] = answer
    return result
