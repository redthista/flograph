"""Write CSV

Write a DataFrame to a CSV file. Passes the table through so the pipeline
can continue. A .gz/.zip/.bz2/.xz/.zst extension compresses automatically.

Separator accepts \\t for tab. Append mode adds rows to an existing file
without repeating the header. The values go under the headings the file has,
in whatever order the table has its columns; if the two don't have the same
columns, the step stops and writes nothing. Lines above the headings, such as
a title, are no trouble. With *Write header* off the rows are added as they
come, first column under first column. So are those of a table whose columns
have no headings, only the numbers 0, 1, 2.
"""
NODE = {
    "label": "Write CSV",
    "category": "IO",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "path", "type": "file_save", "label": "Output file", "default": ""},
    {"name": "index", "type": "bool", "label": "Write index", "default": False},
    {"name": "sep", "type": "string", "label": "Separator", "default": ",",
     "placeholder": ", ; or \\t"},
    {"name": "header", "type": "bool", "label": "Write header", "default": True},
    {"name": "mode", "type": "choice", "label": "If file exists",
     "options": ["overwrite", "append"], "default": "overwrite"},
    {"name": "encoding", "type": "string", "label": "Encoding", "default": "",
     "placeholder": "auto (utf-8)"},
    {"name": "columns", "type": "columns", "label": "Columns",
     "default": "", "placeholder": "empty = all columns"},
    {"name": "na_rep", "type": "string", "label": "Missing value text",
     "default": "", "placeholder": "empty cell"},
    {"name": "float_format", "type": "string", "label": "Float format",
     "default": "", "placeholder": "e.g. %.2f"},
    {"name": "date_format", "type": "string", "label": "Date format",
     "default": "", "placeholder": "e.g. %Y-%m-%d"},
    {"name": "decimal", "type": "string", "label": "Decimal mark",
     "default": "."},
    {"name": "quoting", "type": "choice", "label": "Quoting",
     "options": ["minimal", "all", "nonnumeric", "none"], "default": "minimal"},
]


#: How far down a file its headings are looked for, under a title or so.
_LINES = 20


def _headings(file, **how):
    """The headings in the first line of a CSV file, as the CSV reader calls
    them: a second Amount is Amount.1, and a blank one Unnamed: 2. With
    `skiprows`, those many lines further down."""
    import csv

    import pandas as pd

    from flograph.core.headings import unique

    how |= {"header": None, "nrows": 1, "dtype": str, "keep_default_na": False}
    try:
        line = pd.read_csv(file, **how)
    except UnicodeDecodeError:          # it may be further down, too
        return _headings(file, **how | {"encoding": "cp1252",
                                        "encoding_errors": "replace"})
    except pd.errors.EmptyDataError:
        return []
    except pd.errors.ParserError:       # a quote that is never closed
        if how.get("quoting") == csv.QUOTE_NONE:
            raise
        return _headings(file, **how | {"quoting": csv.QUOTE_NONE})
    return unique(text if text.strip() else f"Unnamed: {i}"
                  for i, text in enumerate(line.iloc[0]))


def _places(held, ours):
    """{place among the file's headings `held`: place among `ours`}, of those
    that are in both. The closest likeness comes first, or Amount could take
    the column amount."""
    from flograph.core.headings import reads

    at = {}
    for like in (str, reads, lambda text: reads(text).casefold()):
        free, taken = {}, set(at.values())
        for i, text in enumerate(ours):
            if i not in taken:
                free.setdefault(like(text), []).append(i)
        for n, text in enumerate(held):
            if n not in at and free.get(like(text)):
                at[n] = free[like(text)].pop(0)
    return at


def _under_their_headings(ctx, table, path, own, index, how):
    """The table with its columns in the order that the headings of the file
    have. `own` are the headings it would have in a file of its own, the first
    `index` of them over the row numbers."""
    import os
    import re

    from flograph.core import amounts, dates
    from flograph.core.headings import some

    def nameless(text):
        return re.fullmatch(r"Unnamed: \d+", text)

    def data(text):     # no heading, as 2024 may well be
        return (amounts.cell(text) is not None or dates.moment(text)) \
            and not re.fullmatch(r"(19|20)\d\d", text.strip())

    def rising(texts):
        return all(text.isdecimal() for text in texts) and all(
            int(a) < int(b) for a, b in zip(texts, texts[1:]))

    name, ours = os.path.basename(path), own[index:]
    first = _headings(path, **how)
    if not first:
        return table
    labelled = index and first[:index] == own[:index]
    # Columns 0, 1, 2, or 1 and 2 of them, have no headings: a line 2,1 in
    # the file is a row. 5, 6, 7 beside 4, 5, 6 or 7, 6, 5 may be weeks.
    counted = (table.columns.dtype.kind in "iu"
               and table.columns.max() < 1900)
    numbered = first[index:] != ours and not labelled and (
        ours == [str(i) for i in range(len(ours))]
        or counted and table.columns.is_monotonic_increasing
        and not rising(first[index:])
        and (set(first[index:]) != set(ours)
             or table.columns.max() <= len(ours)))
    held, under = None, 0
    # is it under a title?
    for n in range(0 if numbered else 1 if counted else _LINES):
        line = first if not n else _headings(
            path, skiprows=n, skip_blank_lines=False, **how)
        at = _places(line[index:], ours)
        if len(at) == len(ours):
            held, under = line, n
            if n:
                ctx.log(f"The headings of {name} are in line {n + 1}, so the "
                        f"rows go under those")
            break
        if not held and any(not nameless(line[index + i]) for i in at):
            held, under = line, n   # these are headings, but others too
    held = held or first
    if not numbered and set(held[:index]) & set(ours):
        raise ValueError(
            f"{name} has no column for the row numbers, so nothing was "
            f"written. Turn off Write index, or choose another file")
    # A title may have one cell, and be no less in the way.
    over, held = held[:index], held[index:] or held
    at = {} if numbered else _places(held, ours)
    if any(not nameless(held[n]) for n in at):
        rows = [row for n in (1, 2, 3) if not all(map(nameless, row := (
            _headings(path, skiprows=under + n, skip_blank_lines=False,
                      **how))))][:2]
        for i, (theirs, mine) in enumerate(zip(over, own)):
            # Row numbers go under whatever the file calls its own: Nr, but
            # not Amount or Customer.
            nr = (nameless(mine)
                  and table.index.get_level_values(i).dtype.kind in "iu"
                  and [row[i].strip() for row in rows if row[i:]]
                  in (["0"], ["0", "1"], ["1", "2"]))
            if nr and not nameless(theirs):
                ctx.log(f"The row numbers go under {theirs!r}")
            elif not (nameless(theirs) or data(theirs)
                      or _places([theirs], [mine])):
                mine = "no heading" if nameless(mine) else repr(mine)
                raise ValueError(
                    f"{name} has {theirs!r} over the column where the row "
                    f"names go, and the table has {mine}, so nothing was "
                    f"written. Turn off Write index, or choose another file")
    # A separator at the end of the line is no column that the table lacks.
    last = len(held)
    while last and last - 1 not in at and nameless(held[last - 1]):
        last -= 1
    missing = [held[n] for n in range(last) if n not in at]
    taken = set(at.values())
    new = [text for i, text in enumerate(ours) if i not in taken]
    if new and not labelled and len(ours) in (last, len(held)) and (
            numbered or all(nameless(held[n]) for n in at)
            and any(map(data, held)) and not any(map(data, ours))):
        why = ("The table's columns have only numbers for headings" if numbered
               else f"None of the table's headings is in the first line of "
                    f"{name}")
        ctx.log(f"{why}, so the rows are added in the order the columns have")
        return table
    if missing or new:
        sep = _separator(path, how, index, ours)
        if sep and sep != how["sep"]:
            sep = "\\t, for tabs" if sep == "\t" else sep
            raise ValueError(
                f"{name} has another separator, so nothing was written. Set "
                f"Separator to {sep}")
        only = [f"Only in the {where}: " + some(
            [f"{text} (it has no heading)" if nameless(text) else text
             for text in names], 10) + "."
            for where, names in (("file", missing), ("table", new)) if names]
        those = "it" if len(missing or new) == 1 else "them"
        way = ("Give them the same names with Rename Columns"
               if missing and new else
               f"Leave {those} out with Select Columns" if new else
               f"Add {those} to the table with an Expression step")
        raise ValueError(
            f"{name} doesn't have the same columns as the table, so nothing "
            f"was written. {' '.join(only)} {way}, or choose another file. "
            f"With Write header off, the rows are added in the order the "
            f"columns have")
    order = [at[n] for n in range(last)]
    return table if order == sorted(order) else table.iloc[:, order]


def _bytes(text, encoding):
    """The text in that encoding, without the mark that utf-16 and utf-8-sig
    put at the start of a file."""
    from flograph.core.headings import some

    mark = "".encode(encoding)
    try:
        return text.encode(encoding).removeprefix(mark)
    except UnicodeEncodeError:
        lost = [repr(letter) for letter in sorted(set(text))
                if letter.encode(encoding, "ignore") == mark]
        raise ValueError(
            f"the encoding {encoding} has no {some(lost, 10)}, so nothing was "
            f"written. Change that with Replace Values, or choose another "
            f"file and set Encoding to utf-8") from None


def _separator(path, how, index, ours):
    """The separator that the file has, if that is all that is wrong."""
    for sep in ",;\t|":
        if len(_places(_headings(path, **how | {"sep": sep})[index:],
                       ours)) == len(ours):
            return sep
    return None


def _add(path, text, encoding):
    """The text at the end of a file, all of it or nothing."""
    import codecs
    import io
    import os

    from pandas.io.common import get_handle

    how = {"compression": "infer", "is_text": False}
    with get_handle(path, "rb", **how) as opened:
        file = opened.handle
        start = end = file.read(4)
        if isinstance(file, io.BufferedReader):     # not a compressed one
            file.seek(max(4, os.path.getsize(path) - 4))
        while more := file.read(1 << 20):
            end = (end + more)[-4:]
    if (start.startswith(codecs.BOM_UTF16_BE)
            and codecs.lookup(encoding).name == "utf-16"):
        encoding = "utf-16-be"
    # A file saved without a line end would get the first row on its last line.
    if end and not end.endswith((_bytes("\n", encoding),
                                 _bytes("\r", encoding))):
        text = os.linesep + text
    new = _bytes(text, encoding)
    with get_handle(path, "ab", **how) as opened:
        opened.handle.write(new)


def run(ctx, table):
    from flograph.core.turns import alone_with

    path = ctx.params["path"]
    if not path:
        raise ValueError("no output file set — choose one in the node's properties")
    with alone_with(path, ctx):
        return _write(ctx, table, path)


def _write(ctx, table, path):
    import csv
    import io
    import os

    from flograph.core import headings

    p = ctx.params
    kwargs = {
        "index": p.get("index", False),
        "sep": (p.get("sep") or ",").replace("\\t", "\t"),
        "header": p.get("header", True),
    }
    appending = (p.get("mode", "overwrite") == "append"
                 and os.path.exists(path) and os.path.getsize(path) > 0)
    if appending:
        if path.lower().endswith((".zip", ".tar", ".tar.gz", ".tar.bz2",
                                  ".tar.xz")):
            raise ValueError(
                f"rows can't be added to {os.path.basename(path)}, so nothing "
                f"was written: it would get a second file, and Read CSV reads "
                f"only one. Use a name that ends in .csv or .csv.gz")
        kwargs["header"] = False  # the existing file already has one
    if p.get("encoding", "").strip():
        kwargs["encoding"] = p["encoding"].strip()
    out = table
    columns = headings.find_all(table, p.get("columns"), ctx, each=True)
    if columns:
        out = table.iloc[:, table.columns.get_indexer_for(columns)]
    if p.get("na_rep", ""):
        kwargs["na_rep"] = p["na_rep"]
    if p.get("float_format", "").strip():
        kwargs["float_format"] = p["float_format"].strip()
    if p.get("date_format", "").strip():
        kwargs["date_format"] = p["date_format"].strip()
    if (p.get("decimal") or ".") != ".":
        kwargs["decimal"] = p["decimal"]
    quoting = p.get("quoting", "minimal")
    if quoting != "minimal":
        kwargs["quoting"] = {"all": csv.QUOTE_ALL,
                             "nonnumeric": csv.QUOTE_NONNUMERIC,
                             "none": csv.QUOTE_NONE}[quoting]

    if appending and p.get("header", True) and table.columns.nlevels == 1:
        own = out.iloc[:0].to_csv(
            **kwargs | {"header": True, "quoting": csv.QUOTE_MINIMAL})
        out = _under_their_headings(
            ctx, out, path, _headings(io.StringIO(own), sep=kwargs["sep"]),
            table.index.nlevels if kwargs["index"] else 0,
            {key: kwargs[key] for key in ("sep", "encoding", "quoting")
             if key in kwargs})
    encoding = kwargs.get("encoding", "utf-8")
    if appending:
        _add(path, out.to_csv(**kwargs), encoding)
    else:
        if p.get("mode", "overwrite") == "append":
            # Rows left by a stop half way would be there twice next time.
            _bytes(out.to_csv(**kwargs), encoding)
        out.to_csv(path, **kwargs)
    verb = "appended" if appending else "wrote"
    ctx.log(f"{verb} {len(table)} rows to {path}")
    return table
