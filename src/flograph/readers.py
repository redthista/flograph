"""Reading a file so that what is in it is what comes in.

Every step that reads a table goes through here, so that they can't disagree:
the same file gives the same table whichever step or engine reads it, a value
stays under its own heading, and what is left out, or read in another way than
was asked, is said. Beside folders.py: no Qt, and pandas is imported when
something is called.

Settings come as they were typed, and a column is found by how its heading
reads (`core.headings`). Dates are read last (`dates`), from the text as it is
in the file and with all the files of a folder on top of each other, so that
one column has one date order.
"""
from __future__ import annotations

import io
import os
import re
from typing import Any, Callable, Iterable, Iterator, Optional, Sequence

from .core import headings
from .core.headings import some

#: A column of decimals can't hold every whole number from here on.
_WIDE = 2 ** 53
#: What pandas takes for a blank in a workbook, but for the odd ones.
_NO_VALUE = frozenset(
    ("#N/A", "#NA", "N/A", "n/a", "NA", "<NA>", "NULL", "null", "None",
     "NaN", "nan"))
#: A day and a time in digits, such as 202610051430. It counts nothing.
_WRITTEN = re.compile(r"(19|20)\d\d(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])"
                      r"([01]\d|2[0-3])[0-5]\d([0-5]\d)?")
_LETTERS = re.compile(r"[A-Za-z]{1,3}(\s*:\s*[A-Za-z]{1,3})?"
                      r"(\s*,\s*[A-Za-z]{1,3}(\s*:\s*[A-Za-z]{1,3})?)*")


class Notes:
    """Stands in for `ctx` while a file is read on a thread of its own, and
    keeps what is said until the step's thread can say it."""

    def __init__(self) -> None:
        self.said: list[tuple[str, str]] = []

    def log(self, text: str) -> None:
        self.said.append(("log", text))

    def lost(self, text: str) -> None:
        self.said.append(("lost", text))

    def check_cancelled(self) -> None:
        pass

    def progress(self, fraction: float) -> None:
        pass


def tell(ctx, notes: Iterable[tuple[str, Notes]]) -> None:
    """Say what was noted, once for all the files it is true of."""
    where: dict[tuple[str, str], list[str]] = {}
    for name, note in notes:
        for said in note.said:
            where.setdefault(said, []).append(name)
    for (kind, text), names in where.items():
        getattr(ctx, kind)(f"{some(names)}: {text}" if names[0] else text)


def each_file(ctx, files: Sequence[str], read: Callable[[Any, str], Any],
              workers: int) -> Iterator[tuple[str, Any]]:
    """`folders.read_files` for a `read(ctx, path)` that has things to say.
    They are said after the last file, so take this to its end: in a `zip` it
    goes first."""
    from . import folders

    def one(path):
        notes = Notes()
        return notes, read(notes, path)

    said = []
    names = dict(zip(files, folders.names(files)))
    for path, (notes, result) in folders.read_files(ctx, files, one, workers):
        said.append((names[path], notes))
        yield path, result
    tell(ctx, said)


# ---------------------------------------------------------------- settings

def words(raw: Optional[str]) -> list[str]:
    """A comma list that isn't one of columns."""
    return [word.strip() for word in (raw or "").split(",") if word.strip()]


def column_types(text: Optional[str]) -> dict[str, str]:
    """Column types: one `column = type` per line."""
    types = {}
    for number, line in enumerate((text or "").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # The last =, since a heading may have one and a type never does.
        column, sign, kind = (part.strip() for part in line.rpartition("="))
        if not sign or not column or not kind:
            raise ValueError(f"column types line {number}: expected "
                             f"'column = dtype', got {line!r}")
        types[column] = kind
    return types


def csv_settings(p: dict, separator: Optional[str], engine: str,
                 other: str = "c") -> dict:
    """What `read_csv` takes, from the settings that every CSV step has.
    `other` is the engine to name where polars can't do what is asked."""
    separator = (separator or ",").replace("\\t", "\t")
    encoding = (p.get("encoding") or "").strip()
    if encoding.lower() == "utf8-lossy":        # polars' word for: if it can
        encoding = ""
    decimal = p.get("decimal") or "."
    how: dict[str, Any] = {
        "columns": p.get("columns") or "",
        "types": column_types(p.get("dtypes")),
        "dates": p.get("parse_dates") or "",
        "encoding": encoding,
        "engine": engine if engine not in (None, "", "auto") else "c",
        "sep": separator,
        "header": 0 if p.get("header", True) else None,
        "skip_blank_lines": p.get("skip_blank_lines", True),
        "on_bad_lines": p.get("on_bad_lines") or "error",
        "decimal": decimal,
        "thousands": p.get("thousands") or None,
        "quotechar": p.get("quotechar") or '"',
        "comment": (p.get("comment") or "").strip()[:1] or None,
        "na_values": words(p.get("na_values")) or None,
        "skiprows": int(p.get("skiprows", 0) or 0),
        "nrows": int(p.get("nrows", 0) or 0) or None,
    }
    if how["engine"] == "polars":
        _polars_can(how, other)
    elif separator == "auto":
        how["sep"], how["engine"] = None, "python"      # it has the sniffer
    return how


def _polars_can(how: dict, other: str) -> None:
    import importlib.util

    if importlib.util.find_spec("polars") is None:
        raise RuntimeError(
            "the polars engine needs the polars package — install it from "
            "Tools > Manage Packages, then restart flograph")
    refused = [name for name, was_set in {
        "On bad lines": how["on_bad_lines"] != "error",
        "Separator = auto (sniffing)": how["sep"] == "auto",
        "Skip blank lines (off)": not how["skip_blank_lines"],
        "Thousands mark": how["thousands"],
    }.items() if was_set]
    if refused:
        raise ValueError(
            f"the polars engine cannot apply {', '.join(map(repr, refused))} "
            f"when reading CSV — clear the option(s), or set Engine to "
            f"{other}")
    if how["decimal"] not in (".", ","):
        raise ValueError(
            f"the polars engine reads a decimal mark of '.' or ',', not "
            f"{how['decimal']!r} — set Engine to {other}")
    if how["encoding"] and not _is_utf8(how["encoding"]):
        raise ValueError(
            f"the polars engine reads utf-8 only, not {how['encoding']!r} — "
            f"set Engine to {other}")
    for label, kind in how["types"].items():
        if kind.lower() not in _POLARS:
            raise ValueError(
                f"the polars engine has no unambiguous equivalent for column "
                f"type {kind!r} on {label!r} — set Engine to {other}, or use "
                f"one of: {', '.join(sorted(_POLARS))}")


def excel_settings(p: dict) -> dict:
    """What `read_excel` takes, from the settings that every Excel step has."""
    return {
        "columns": (p.get("columns") or "").strip(),
        "types": column_types(p.get("dtypes")),
        "dates": p.get("parse_dates") or "",
        "header": 0 if p.get("header", True) else None,
        "skiprows": int(p.get("skiprows", 0) or 0) or None,
        "nrows": int(p.get("nrows", 0) or 0) or None,
        "na_values": words(p.get("na_values")) or None,
        "decimal": p.get("decimal") or ".",
        "thousands": p.get("thousands") or None,
    }


def sheet_of(raw: Optional[str]) -> Any:
    """The Sheet setting: a name, a position counted from 0, or None for *."""
    raw = (raw or "").strip() or "0"
    if raw == "*":
        return None
    return int(raw) if raw.lstrip("-").isdigit() else raw


# --------------------------------------------------------------------- CSV

def _again(source: Any) -> Callable[[], Any]:
    """What to open a file with, as often as needed: a path, or its bytes."""
    if isinstance(source, bytes):
        return lambda: io.BytesIO(source)
    return lambda: source


def _decoded(ctx, encoding: str, read: Callable[[Any, str], Any]) -> Any:
    """`read(ctx, encoding)` with the encoding asked for. If none was, it is
    UTF-8, or UTF-16 where the file starts with its mark, else Windows text."""
    if encoding:
        try:
            return read(ctx, encoding)
        except UnicodeError as exc:
            raise ValueError(f"this isn't {encoding} text. Clear Encoding to "
                             f"have it worked out") from exc
    for way, name in (("utf-8", ""), ("utf-16", "Unicode text (UTF-16)"),
                      ("cp1252", "Windows text (cp1252)")):
        notes = Notes()
        try:
            result = read(notes, way)
        except UnicodeError:
            continue
        if name:
            ctx.log(f"not UTF-8, so it was read as {name}. If letters look "
                    f"wrong, set Encoding or save the file as UTF-8")
        for kind, text in notes.said:
            getattr(ctx, kind)(text)
        return result
    raise ValueError("this is neither Unicode nor Windows text. Set "
                     "Encoding, or save the file as UTF-8")


def read_csv(ctx, path, *, columns: str = "", types: Optional[dict] = None,
             dates: str = "", encoding: str = "", tabs: Optional[bool] = None,
             **options):
    """A CSV file as a table; see `csv_settings` for the rest. A path, or the
    bytes of a file.

    Rows that are one value longer than the headings keep every value in its
    place, unless the first ones are row numbers: those are the index then. The
    columns in `dates` come back as text, as written, for the function `dates`
    to read. `tabs` says that the file is a .tsv, for bytes."""
    from .folders import meaningful_suffix
    if tabs is None:
        tabs = isinstance(path, (str, os.PathLike)) \
            and meaningful_suffix(os.path.basename(path)) == ".tsv"
    return _decoded(ctx, encoding, lambda notes, way: _csv(
        notes, _again(path), columns, types or {}, dates, tabs,
        {**options, "encoding": way}))


def _csv(notes, source, columns, types, dates, tabs, options):
    import pandas as pd

    engine = options.pop("engine", "c")
    long = [mark for mark in (options.get("sep"), options.get("quotechar"))
            if len((mark or "").encode()) > 1 and mark != r"\s+"]
    if long and engine != "python":
        notes.log(f"read with the python engine, not {engine}, which can't go "
                  f"by '{long[0]}'")
        engine = "python"
    if engine == "python" and len(options.get("sep") or "") > 1:
        options["sep"] = _pattern(options["sep"])
    lenient = options.get("on_bad_lines", "error") != "error"

    def first_row():
        return pd.read_csv(source(), **{**options, "nrows": 1,
                                        "on_bad_lines": "error"},
                           engine="python" if engine == "python" else "c")

    head = first_row()
    if tabs and options.get("sep") == "," and any(
            "\t" in str(text) for text in (*head.columns, *head.iloc[:1].to_numpy().flat)):
        notes.log("a .tsv file, so it was read with tabs between the values")
        options["sep"] = "\t"
        head = first_row()
    names = list(head.columns)
    # pandas takes the first column of rows that are longer than the headings
    # for row labels, which moves every value one heading to the left.
    longer = (0 if isinstance(head.index, pd.RangeIndex)
              else head.index.nlevels)
    more = headings.unique([*names, *(f"Unnamed: {len(names) + n}" for n
                                      in range(longer))])[len(names):]
    # The python engine only when it is all there is: it goes by the length of
    # the second row as well.
    if engine in ("polars", "pyarrow") or more and engine == "python" \
            and len(options.get("sep") or "") == 1:
        why = ("the rows are longer than the headings" if more else
               "it isn't UTF-8" if not _is_utf8(options["encoding"]) else
               "pyarrow leaves out short lines as well"
               if lenient and engine == "pyarrow" else "")
        if why:
            notes.log(f"read with the c engine, not {engine}: {why}")
            engine = "c"
    if engine == "polars":
        return _csv_polars(notes, source, columns, types, dates, options)

    counted = numbered = sure = False
    if longer == 1 and str(head.index[0]) in ("0", "1"):
        ends = pd.read_csv(source(), **{
            **options, "header": 0, "names": names + more, "dtype": "str",
            "on_bad_lines": "skip" if lenient else "error",
            **({} if engine == "python" else {"usecols": names[:1] + more})},
            engine=engine)
        counted, numbered, sure = _row_numbers(ends[names[0]], ends[more[0]])
    named = longer == 1 and not sure and _from_r(source, options, len(names))
    if named:
        counted, numbered, sure = False, True, True
    if numbered:            # in front of the first heading, without one
        more = [""]
    every = more + names if numbered else names + more
    known = pd.DataFrame(columns=names if numbered else every)
    use = headings.find_all(known, columns, notes, each=True)
    kinds = {**_types(notes, known, types),
             **dict.fromkeys(_present(known, dates), "str")}
    how = {**options, "engine": engine,
           "dtype": kinds if kinds and engine != "pyarrow" else None}
    if engine == "c":
        how["low_memory"] = False       # or a long column is typed in parts
    if more:
        how.update(header=0, names=every)
    if use and not (more and engine == "python"):   # it would shift them
        how["usecols"] = use + [name for name in more if name not in use]
    bad: list = []
    if lenient and engine == "python":
        how["on_bad_lines"] = bad.append
    table = pd.read_csv(source(), **how)
    left = len(bad)
    if more and not isinstance(table.index, pd.RangeIndex):
        raise ValueError("the rows have different numbers of values, and more "
                         "than there are headings. Set Separator to the mark "
                         "that stands between them")
    if engine == "pyarrow" and any(
            isinstance(value, bytes)
            for _, cells in table.select_dtypes("object").items()
            for value in cells):
        raise UnicodeError("not UTF-8")

    wide = [label for label in _wide(table) if label not in kinds]
    # pyarrow makes 007 a number before it makes it the text that was asked for.
    typed = [label for label in kinds
             if engine == "pyarrow" and label in table.columns]
    if wide or typed:
        texts = pd.read_csv(source(), **{
            **how, "engine": "python" if engine == "python" else "c",
            "dtype": {**kinds, **dict.fromkeys(wide, "str")},
            **({} if more else {"usecols": wide + typed})})
        for label in typed:
            table[label] = texts[label].array
        for label in wide:
            cells = texts[label]
            if options.get("thousands"):
                cells = cells.str.replace(options["thousands"], "",
                                          regex=False)
            table[label] = _whole(cells, table[label])
    if lenient and engine == "c" and not use and not options.get("nrows"):
        # With one column asked for, pandas doesn't mind how long a row is.
        left = len(pd.read_csv(source(), **{
            **how, "dtype": None, "usecols": every[:1]})) - len(table)
    if left:
        notes.lost(
            f"{left:,} of {len(table) + left:,} rows "
            f"{'was' if left == 1 else 'were'} left out, because they have "
            f"more values than there are headings. Set On bad lines to error "
            f"to see the first one.")
    if more:
        said = (f"The rows have {len(every)} values and there "
                f"{'is 1 heading' if len(names) == 1 else f'are {len(names)} headings'}")
        if numbered:
            # an Index made here is no RangeIndex, by which set_index knows
            table.index = pd.Index(table.pop("").to_numpy())
            (notes.log if sure else notes.lost)(
                f"{said}. The first values "
                + ("are the names or numbers that R gives its rows"
                   if named else "count up like row numbers")
                + ", so they were taken as that and not as a column"
                + ("" if sure else
                   ". Check that the headings stand above the right columns"))
        elif table[more].notna().any(axis=None):
            notes.lost(
                f"{said}. Each value stays in its place, and what has no "
                f"heading is called {some([repr(name) for name in more])}. If "
                f"the headings stand above the wrong columns, add the missing "
                f"one in the file")
        else:
            table = table.drop(columns=[n for n in more if n not in use])
            said = ("Every row ends with a separator that the headings don't "
                    "have. The empty column is left out")
            if counted:
                notes.lost(f"{said}. The first column counts 1, 2, 3. If those "
                           f"are row numbers, the headings stand one column "
                           f"too far left: add the missing one in the file")
            else:
                notes.log(said)
        if use:
            table = table[[name for name in table.columns if name in use]]
    return table


def _pattern(separator: str) -> str:
    """A separator of several characters is a pattern, unless it can't be one:
    || would cut between every two letters, so it stands for itself."""
    try:
        cuts = not re.match(separator, "")
    except re.error:
        cuts = False
    return separator if cuts else re.escape(separator)


def _row_numbers(first, last) -> tuple[bool, bool, bool]:
    """Whether the first column, as text, counts rows; whether that makes it
    the one without a heading, as R and pandas write their row numbers; and
    whether that is certain.

    With nothing in the last column there is another way to read the file:
    every row ends with a separator. A list that counts from 1 is likelier to
    be that, and one from 0 comes from pandas."""
    import numpy as np
    import pandas as pd

    rows, start = len(first), first.iloc[0]
    counts = pd.to_numeric(first, errors="coerce").to_numpy(dtype=float)
    # Rows may have been taken out since they were numbered, but not at once.
    if (start not in ("0", "1") or (counts % 1 != 0).any()
            or (np.diff(counts) < 1).any()
            or counts[:3].tolist() != [int(start) + n
                                       for n in range(min(rows, 3))]):
        return False, False, False
    empty = last.isna().all()
    if empty and (start == "1" or rows == 1):
        return rows > 1, False, False
    return True, True, (not empty and rows > 1
                        and counts[-1] == int(start) + rows - 1)


def _from_r(source, options, headed: int) -> bool:
    """Whether R wrote the file, with a name in front of every row and no
    heading for the names. It puts all text in quotes, the headings and the
    names among it, and no numbers."""
    import csv

    import pandas as pd

    quote, sep = options.get("quotechar") or '"', options.get("sep") or ""
    if len(sep) != 1:
        return False
    try:
        lines = pd.read_csv(source(), header=None, names=["line"], sep="\x1f",
                            quoting=csv.QUOTE_NONE, dtype="str",
                            na_filter=False, engine="c", nrows=options.get(
                                "nrows") and options["nrows"] + 1, **{
            key: options[key] for key in ("encoding", "skiprows", "comment",
                                          "skip_blank_lines")
            if options.get(key) is not None})["line"]
    except pd.errors.ParserError:       # a file with that mark in it
        return False
    # a line inside quotes belongs to the row above it
    inside = lines.str.count(re.escape(quote)).cumsum().shift(fill_value=0) % 2
    if not lines[inside == 0].str.startswith(quote).all():
        return False
    rows = lines.iloc[:1000].groupby((inside == 0).iloc[:1000].cumsum()) \
        .agg("\n".join).tolist()
    if len(rows) > 2:
        rows.pop()                      # the last of them may be half a row
    q, s = re.escape(quote), re.escape(sep)
    value = re.compile(f"(?:^|{s})({q}(?:[^{q}]|{q}{q})*{q}|[^{s}]*)")
    headings_, *rows = [value.findall(row) for row in rows]
    if len(headings_) != headed or not rows \
            or not all(one.startswith(quote) for one in headings_) \
            or any(len(row) != headed + 1 for row in rows) \
            or not any(row[-1].strip() for row in rows):
        return False
    return any(any(_NUMBER.fullmatch(one) for one in column)
               and not any(one.startswith(quote) for one in column)
               for column in list(zip(*rows))[1:])


_NUMBER = re.compile(r"\s*[-+]?\d[\d.,]*(?:[eE][-+]?\d+)?\s*")


def _is_utf8(encoding: str) -> bool:
    return re.sub("[-_]", "", encoding.lower()) == "utf8"


#: Only what is unambiguous: a guessed type is a wrong column.
_POLARS = {
    "string": "String", "str": "String", "object": "String",
    "int64": "Int64", "int32": "Int32", "int16": "Int16", "int8": "Int8",
    "uint64": "UInt64", "uint32": "UInt32",
    "float64": "Float64", "float32": "Float32",
    "bool": "Boolean", "boolean": "Boolean",
}


def _csv_polars(notes, source, columns, types, dates, options):
    import pandas as pd
    import polars as pl

    how = {"separator": options.get("sep", ","),
           "has_header": options.get("header", 0) is not None,
           "decimal_comma": options.get("decimal") == ","}
    for ours, theirs in (("skiprows", "skip_rows"), ("nrows", "n_rows"),
                         ("na_values", "null_values"),
                         ("quotechar", "quote_char"),
                         ("comment", "comment_prefix")):
        if options.get(ours):
            how[theirs] = options[ours]
    known = pd.DataFrame(columns=pl.read_csv(
        source(), **{**how, "n_rows": 1}, infer_schema_length=0).columns)
    use = headings.find_all(known, columns, notes, each=True)
    kinds = {**_types(notes, known, types),
             **dict.fromkeys(_present(known, dates), "str")}
    if use:
        how["columns"] = use
        kinds = {label: kind for label, kind in kinds.items() if label in use}
    if kinds:
        how["schema_overrides"] = {label: getattr(pl, _POLARS[kind.lower()])
                                   for label, kind in kinds.items()}
    try:
        frame = pl.read_csv(source(), **how)
    except pl.exceptions.ComputeError as exc:
        if "utf-8" in str(exc):
            raise UnicodeError(str(exc)) from exc
        # The type that the first rows gave didn't hold: look at all of them.
        frame = pl.read_csv(source(), **how, infer_schema_length=None)
    return from_polars(frame)


def from_polars(frame):
    """A polars frame as a pandas one, with its long whole numbers."""
    import polars as pl

    table = frame.to_pandas()
    for label in _wide(table):
        if frame.schema[label] in (pl.Int64, pl.UInt64):
            table[label] = _whole(frame[label].to_list(), table[label])
    return table


# ------------------------------------------------------- long whole numbers

def _wide(table) -> list:
    """The columns of decimals that may be whole numbers too long for that. A
    blank among them makes pandas read them as decimals, and 9007199254740993
    becomes 9007199254740992."""
    out = []
    for at, (label, dtype) in enumerate(zip(table.columns, table.dtypes)):
        if dtype == "float64" and len(table):
            cells = table.iloc[:, at]
            if (max(cells.max(), -cells.min()) >= _WIDE
                    and cells.isna().any() and (cells.dropna() % 1 == 0).all()):
                out.append(label)
    return out


def _whole(values, otherwise):
    """`values`, texts or numbers, as whole numbers that may be blank; or
    `otherwise`, the column it is for, if one of them isn't whole."""
    import numpy as np
    import pandas as pd

    cells = np.array(list(values), dtype=object)
    gaps = pd.isna(cells)
    if (float in set(map(type, cells[~gaps]))
            or (gaps != otherwise.isna().to_numpy()).any()):
        return otherwise
    cells[gaps] = 0
    for dtype in ("int64", "uint64"):
        try:
            return pd.Series(pd.arrays.IntegerArray(cells.astype(dtype), gaps),
                             index=otherwise.index)
        except (OverflowError, ValueError):
            continue
    return otherwise


# ------------------------------------------------------------------- Excel

#: engine -> the module it needs. Not pandas' own wrapper, which imports
#: whether or not the engine is there, and fails halfway through a read.
_EXCEL = {"calamine": "python_calamine", "openpyxl": "openpyxl",
          "xlrd": "xlrd", "pyxlsb": "pyxlsb", "odf": "odf"}
_BY_SUFFIX = {".xls": "xlrd", ".xlsb": "pyxlsb", ".ods": "odf"}


def excel_engine(ctx, chosen: Optional[str], name) -> str:
    """What reads this workbook: what was chosen, or calamine, or else what
    pandas has for this kind of file. polars left out rows and late text, so
    a step that is set to it gets what auto gives."""
    import importlib.util

    own = _BY_SUFFIX.get(os.path.splitext(str(name))[1].lower(), "openpyxl")
    ways = (("calamine", own) if chosen in (None, "", "auto", "polars")
            else (chosen,))
    for engine in ways:
        if importlib.util.find_spec(_EXCEL.get(engine, engine)) is not None:
            if chosen == "polars":
                ctx.log(f"read with {engine}, not polars, which leaves out "
                        f"text that first appears far down a column")
            return engine
    needs = [_EXCEL.get(way, way) for way in ways]
    error = RuntimeError(
        f"reading this workbook needs the {' or the '.join(needs)} package — "
        f"install it from Tools > Manage Packages, then restart flograph")
    error.about = {"kind": "package", "name": needs[0]}
    raise error


def read_excel(ctx, path, *, sheet: Any = 0, engine: Optional[str] = None,
               name: str = "", columns: str = "", types: Optional[dict] = None,
               dates: str = "", keep_text: bool = False, **options) -> list:
    """`[(sheet, table)]`: every sheet where `sheet` is None, else the one,
    with None for its name. See `excel_settings` for the rest; `name` is that
    of the file, for bytes. `keep_text` leaves what is text in the workbook as
    text, unless a decimal or thousands mark says how to read it."""
    import pandas as pd

    source = io.BytesIO(path) if isinstance(path, bytes) else path
    engine = excel_engine(ctx, engine, name or path)
    keep_text = (keep_text and options.get("decimal", ".") == "."
                 and not options.get("thousands"))
    out = []
    with pd.ExcelFile(source, engine=engine) as book:
        codes = None if keep_text else _Codes(book)
        names = book.sheet_names if sheet is None else [sheet]
        if not names:
            raise ValueError(f"no sheets in {name or path}")
        if isinstance(sheet, int) and sheet >= len(book.sheet_names) \
                and str(sheet) in book.sheet_names:
            names = [str(sheet)]        # a sheet called 2026
        elif isinstance(sheet, str) and sheet.isdigit() \
                and sheet not in book.sheet_names:
            names = [int(sheet)]
        for at, one in enumerate(names):
            ctx.check_cancelled()
            ctx.progress(at / len(names))
            notes = Notes()
            table = _sheet(notes, book, one, columns, types or {}, dates,
                           keep_text, options, codes)
            tell(ctx, [(f"sheet {one}" if sheet is None else "", notes)])
            out.append((one if sheet is None else None, table))
    return out


class _Codes:
    """Whether a sheet has a code that is text in the workbook and looks like a
    number: 007, or 1E5. Pandas makes 7 of it, and nothing tells afterwards.
    So this looks on while pandas takes the cells out."""

    def __init__(self, book) -> None:
        self.found = False
        reader = getattr(book, "_reader", None)
        take = getattr(reader, "get_sheet_data", None)
        if take is None:
            return

        def look(*args, **kwargs):
            rows = take(*args, **kwargs)
            self.found = self.found or any(
                isinstance(cell, str) and _CODE.fullmatch(cell)
                for row in rows for cell in row)
            return rows
        reader.get_sheet_data = look


#: 007 and 1E5 in a cell of text
_CODE = re.compile(r"\s*(?:0\d+|\d+[eE]\d+)\s*")


def _keep_codes(ctx, book, name, table, kinds, options):
    """A column of a workbook with such a code in it, as the text it is."""
    import pandas as pd

    from .core.amounts import whole_text
    typed = book.parse(name, **{
        **options, "dtype": object, "keep_default_na": False,
        "na_values": ["", *(options.get("na_values") or [])]})
    if len(typed) != len(table) or len(typed.columns) != len(table.columns):
        return
    for at, label in enumerate(table.columns):
        if label in kinds or not pd.api.types.is_numeric_dtype(
                table.iloc[:, at]):
            continue
        cells = typed.iloc[:, at]
        code = next((cell for cell in cells if isinstance(cell, str)
                     and _CODE.fullmatch(cell)), None)
        if code is not None:
            table.isetitem(at, whole_text(cells).astype("str"))
            ctx.log(f"'{headings.reads(label)}' has codes typed as text, such "
                    f"as {code.strip()}, so it stays text. For numbers, name "
                    f"it under Column types")


def _sheet(notes, book, name, columns, types, dates, keep_text, options,
           codes=None):
    # A range of letters goes through as it is; names are looked up.
    letters = ":" in columns and _LETTERS.fullmatch(columns)
    if letters:
        options = {**options, "usecols": columns}
    # A cell in a column of dates stays what it is in the workbook.
    asked = {**types, **dict.fromkeys(headings.split(dates), object)}
    table = book.parse(name, **{
        **options, "dtype": object, "keep_default_na": False,
        "na_values": ["", *(options.get("na_values") or [])]}) \
        if keep_text else book.parse(name, dtype=asked or None, **options)
    kinds = {**_types(notes, table, types),
             **dict.fromkeys(_present(table, dates), object)}
    if keep_text:
        typed = book.parse(name, dtype=kinds, **options) if kinds else table
        for at, label in enumerate(table.columns):
            table.isetitem(at, typed.iloc[:, at] if label in kinds
                           else _as_typed(table.iloc[:, at]))
    elif any(label not in asked for label in kinds):
        table = book.parse(name, dtype=kinds, **options)
    if codes is not None and codes.found:
        codes.found = False
        if options.get("decimal", ".") == "." and not options.get("thousands"):
            _keep_codes(notes, book, name, table, kinds, options)
            codes.found = False
    if not letters and len(table.columns):      # a sheet may be empty
        table = pick(notes, table, columns)
    return _one_kind(notes, table)


def _as_typed(cells):
    """A column of a workbook by what its cells are, not by what their text
    looks like: 007 and 1E5 are codes, and NA is a word unless it stands among
    numbers."""
    import pandas as pd

    text = cells.map(lambda value: isinstance(value, str)).astype(bool)
    rest = set(map(type, cells[~text].dropna()))
    if text.any():
        if not rest:
            return cells.astype("str")
        if not cells[text].isin(_NO_VALUE).all():
            return cells
        cells = cells.mask(text)
    if {bool} < rest <= {bool, int, float}:     # ticks, some typed as 1 or 0
        return pd.to_numeric(cells)
    return cells.infer_objects()


def _one_kind(ctx, table):
    """A code typed as the number 4000 in one cell and as the text 4000 in
    another is one code, so the whole column is text then. Other mixtures
    stay as they are, such as a title above a column of figures."""
    import pandas as pd

    from .core.amounts import whole_text
    for at, (label, dtype) in enumerate(zip(table.columns, table.dtypes)):
        if dtype != object:
            continue
        try:
            values = pd.Series(pd.unique(table.iloc[:, at]), dtype=object)
        except TypeError:               # a list in a cell
            continue
        text = values.map(lambda value: isinstance(value, str)).astype(bool)
        if text.any() and whole_text(values[~text].dropna()).isin(
                values[text].str.strip()).any():
            table.isetitem(at, whole_text(table.iloc[:, at]).astype("str"))
            ctx.log(f"'{headings.reads(label)}' has the same values as "
                    f"numbers and as text, so all of it is text")
    return table


# -------------------------------------------------------------------- JSON

def read_json(ctx, path, *, layout: Optional[str] = "records",
              encoding: str = "", flatten: bool = False, sep: str = ".",
              nrows: int = 0, detect_dates: bool = True,
              types: Optional[dict] = None, engine: str = "pandas"):
    """A JSON file as a table. A column with a type of its own is taken as it
    is written, so 007 can stay 007. Columns with a name like `date` are read
    as dates if every value is one, in the flow's order."""
    if flatten and layout not in ("records", "lines"):
        raise ValueError("flatten only works with the records or lines layout")
    types = types or {}
    if engine == "polars":
        import polars as pl
        read = pl.read_ndjson if layout == "lines" else pl.read_json
        table = from_polars(read(_again(path)(), infer_schema_length=None))
    else:
        table = _decoded(ctx, encoding, lambda notes, way: _json(
            notes, path, layout, way, flatten, sep or ".", nrows, types))
    typed = _types(Notes(), table, types)
    table = set_types(ctx, table, types)
    if detect_dates and not flatten:
        for label in table.columns:
            if label not in typed and _named_like_dates(label):
                table[label] = _detected(ctx, table[label], label)
    return table


def _json(ctx, path, layout, encoding, flatten, sep, nrows, types):
    import pandas as pd

    source, lines = _again(path), layout == "lines"
    if _is_utf8(encoding):
        encoding = "utf-8-sig"          # Windows may put a mark in front
    if flatten:
        return from_records(_records(path, encoding, lines, nrows), sep)
    how = {"orient": "records" if lines else layout, "lines": lines,
           "encoding": encoding, "convert_dates": False,
           "nrows": nrows if lines and nrows else None}
    table = pd.read_json(source(), **how)
    kept = _types(Notes(), table, types)
    if kept and layout != "table":
        table = pd.read_json(source(), **how,
                             dtype=dict.fromkeys(map(str, kept), object))
    for label in _wide(table):
        try:
            again = [record.get(label) for record
                     in _records(path, encoding, lines, nrows)]
        except (ValueError, AttributeError):
            ctx.lost(f"'{label}' has whole numbers of 16 digits or more "
                     f"beside blanks, so their last digits may be wrong. Put "
                     f"them in quotes where the file is made.")
        else:
            table[label] = _whole(again, table[label])
    return table


def from_records(records: list, sep: str = "."):
    """A list of JSON objects as a table, what is nested as `a.b`."""
    from decimal import Decimal

    import pandas as pd

    table = pd.json_normalize(records, sep=sep)
    if wide := _wide(table):
        def kept(value):                # beside a blank, too
            if isinstance(value, dict):
                return {key: kept(part) for key, part in value.items()}
            return (Decimal(value) if isinstance(value, int)
                    and not isinstance(value, bool) else value)

        exact = pd.json_normalize([kept(record) for record in records],
                                  sep=sep)
        for label in wide:
            table[label] = _whole(exact[label], table[label])
    return table


def _records(path, encoding: str, lines: bool, nrows: int):
    """The list of objects in a JSON file."""
    import json

    with (io.TextIOWrapper(io.BytesIO(path), encoding)
          if isinstance(path, bytes) else open(path, encoding=encoding)) as fh:
        if not lines:
            found = json.load(fh)
            if not isinstance(found, list):
                raise ValueError("flatten expects the file to hold a list of "
                                 "objects (records layout)")
            return found
        out: list = []
        for line in fh:
            if line.strip():
                out.append(json.loads(line))
                if nrows and len(out) >= nrows:
                    break
        return out


def _named_like_dates(label: Any) -> bool:
    """The names pandas takes for dates in a JSON file."""
    name = label.lower() if isinstance(label, str) else ""
    return (name.endswith(("_at", "_time")) or name.startswith("timestamp")
            or name in ("modified", "date", "datetime"))


def _detected(ctx, cells, label):
    """A column whose name says dates, as dates if it is that all through.
    Nobody asked for it, so one that isn't stays as it is."""
    import pandas as pd

    from .core.dates import AS_A_YEAR, DateOrderError, on_one_day, to_dates
    from .core.losses import blanked
    if pd.api.types.is_bool_dtype(cells) or not cells.notna().any():
        return cells
    if pd.api.types.is_numeric_dtype(cells):
        return _counted(ctx, cells, label)
    if any(type(cell) in (int, float) and 1900 <= cell <= 2100
           for cell in cells):      # a load_time of 1950, beside a blank text
        return cells
    notes = Notes()
    times = on_one_day(cells, label, notes)
    if times is not None:
        if len(blanked(cells, times)):
            return cells
        tell(ctx, [("", notes)])
        return times
    try:
        found = to_dates(cells, label, notes)
    except DateOrderError as exc:
        ctx.log(f"'{label}' stays text. {exc}")
        return cells
    except ValueError:
        return cells
    if any(AS_A_YEAR not in text for _, text in notes.said):
        return cells
    tell(ctx, [("", notes)])
    return found


def _counted(ctx, cells, label):
    """Numbers as the dates they count from 1970, or as they are.

    The unit is the first that has them all before 2262, where nanoseconds
    end: pandas 3 would take milliseconds for seconds, and give dates in the
    year 57982. A year's worth of seconds is where it stops taking a number
    for a moment."""
    import pandas as pd

    filled = cells.dropna()
    if not (filled > 31_536_000).all() or all(
            _WRITTEN.fullmatch(f"{value:.0f}") for value in filled):
        return cells
    for unit, name, a_second in (
            ("s", "seconds", 1), ("ms", "milliseconds", 10 ** 3),
            ("us", "microseconds", 10 ** 6), ("ns", "nanoseconds", 10 ** 9)):
        if filled.max() <= 9_223_372_036 * a_second:
            ctx.log(f"'{label}' holds numbers, read as {name} since 1970")
            return pd.to_datetime(cells, unit=unit)
    return cells


# ----------------------------------------------------------------- Parquet

_FILTER = re.compile(
    r"^(?P<col>.+?)\s+(?P<op>not in|in|==|!=|<=|>=|<|>)\s+(?P<val>.+)$")


def row_filters(text: Optional[str]) -> list[tuple[str, str, Any]]:
    """`column op value` per line, the value as it was typed; a list of them
    for in and not in."""
    out = []
    for number, line in enumerate((text or "").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        found = _FILTER.match(line)
        if not found:
            raise ValueError(
                f"row filters line {number}: expected 'column op value' "
                f"(ops: not in in == != <= >= < >), got {line!r}")
        value: Any = found["val"]
        if found["op"] in ("in", "not in"):
            value = [part.strip() for part in value.split(",")]
        out.append((found["col"].strip(), found["op"], value))
    return out


def read_parquet(ctx, path, *, columns: str = "", filters: Sequence = (),
                 engine: str = "auto", dtype_backend: str = "default",
                 nrows: int = 0):
    """A Parquet file as a table. A filter's value is read as what its column
    holds: a code that is text in the file is compared as text. Only polars
    can stop after `nrows`; see `folders.cap_rows` for the others."""
    import importlib.util

    import pandas as pd

    if engine == "polars":
        import polars as pl
        known = pd.DataFrame(columns=list(pl.read_parquet_schema(path)))
        return from_polars(pl.read_parquet(
            path, n_rows=nrows or None,
            columns=headings.find_all(known, columns, ctx, each=True) or None))
    if engine == "auto":
        engine = ("pyarrow" if importlib.util.find_spec("pyarrow")
                  else "fastparquet")
    source = _again(path)
    how: dict[str, Any] = {"engine": engine}
    if dtype_backend != "default":
        how["dtype_backend"] = dtype_backend
    schema = None
    if (engine == "pyarrow" and isinstance(path, (str, os.PathLike))
            and os.path.isdir(path)):
        import pyarrow.dataset as ds
        import pyarrow.parquet as pq

        parts = pq.ParquetDataset(path)
        schema = parts.schema
        # Pyarrow can't combine the dictionaries for a partition column
        # with blanks (flograph issue #243). Read plain values there,
        # keeping row filters in the reader.
        if len(parts.partitioning.schema) and any(
                None in ds.get_partition_keys(part.partition_expression).values()
                for part in parts.fragments):
            how["partitioning"] = ds.HivePartitioning.discover(infer_dictionary=False)
    use: list = []
    if (columns or "").strip() or filters:
        kinds = _parquet_kinds(source(), engine, schema)
        known = pd.DataFrame(columns=list(kinds))
        use = headings.find_all(known, columns, ctx, each=True)
        filters = [(label := headings.find(known, name), op,
                    _filter_value(label, kinds[label], value))
                   for name, op, value in filters]
    if use:
        how["columns"] = use
    if filters:
        # fastparquet's own `not in` leaves out rows that it should keep.
        how["filters"] = [one for one in filters if engine != "fastparquet"
                          or one[1] != "not in"] or None
        if engine == "fastparquet" and use:
            how["columns"] = list(dict.fromkeys(
                [*use, *(name for name, _, _ in filters)]))
    table = pd.read_parquet(source(), **how)
    if engine == "pyarrow" and (wide := _wide(table)):
        whole = pd.read_parquet(source(), **{
            **how, "columns": wide, "dtype_backend": "numpy_nullable"})
        for label in wide:
            if pd.api.types.is_integer_dtype(whole[label]):
                table[label] = whole[label].array
    if engine == "fastparquet" and filters:
        # It leaves out whole blocks of the file, not rows: the rest is here.
        counted = isinstance(table.index, pd.RangeIndex)
        for name, op, value in filters:
            table = table[_passes(table[name], op, value)]
        if counted:
            table = table.reset_index(drop=True)
        if use:
            table = table[use]
    return table


def _parquet_kinds(source, engine: str, schema=None) -> dict:
    """{column: what it holds}: text, numbers, yes/no, a time zone's name or
    "" for moments, a date, or None for anything else."""
    import datetime as dt

    from pandas.api import types
    if engine == "fastparquet":
        import fastparquet
        file = fastparquet.ParquetFile(source)
        return {name: "yes/no" if types.is_bool_dtype(kind) else
                "numbers" if types.is_numeric_dtype(kind) else
                (dt.datetime, getattr(kind, "tz", None))
                if types.is_datetime64_any_dtype(kind) else "text"
                for name, kind in file.dtypes.items()}
    import pyarrow.parquet as pq
    from pyarrow import types as arrow

    def kind(of):
        if arrow.is_dictionary(of):
            of = of.value_type
        if arrow.is_boolean(of):
            return "yes/no"
        if arrow.is_integer(of) or arrow.is_floating(of) \
                or arrow.is_decimal(of):
            return "numbers"
        if arrow.is_date(of):
            return dt.date, None
        if arrow.is_timestamp(of):
            return dt.datetime, of.tz
        return "text" if (arrow.is_string(of) or arrow.is_large_string(of)
                          ) else None
    if schema is None:
        schema = pq.ParquetDataset(source).schema
    return {field.name: kind(field.type) for field in schema}


def _filter_value(label, kind, value):
    import datetime as dt

    from .core.dates import one
    if isinstance(value, list):
        return [_filter_value(label, kind, part) for part in value]
    value = value.strip().strip("'\"")
    if kind == "text":
        return value
    if kind == "yes/no":
        if value.lower() in ("true", "false", "yes", "no", "1", "0"):
            return value.lower() in ("true", "yes", "1")
        raise ValueError(f"row filters: '{label}' holds true and false, and "
                         f"{value!r} is neither")
    if isinstance(kind, tuple):
        moment = one(value)
        if moment is None:
            raise ValueError(f"row filters: '{label}' holds dates, and "
                             f"{value!r} isn't one. Write it as 2026-04-03")
        if kind[0] is dt.date:
            return moment.date()
        return (moment.tz_localize(kind[1])
                if kind[1] and moment.tz is None else moment)
    for number in (int, float):
        try:
            return number(value)
        except ValueError:
            continue
    if kind == "numbers":
        raise ValueError(f"row filters: '{label}' holds numbers, and "
                         f"{value!r} isn't one")
    return value


def _passes(cells, op: str, value):
    """As pyarrow filters: a blank passes nothing but `not in`."""
    import operator

    if cells.dtype == "category":
        cells = cells.astype(cells.cat.categories.dtype)
    if op == "not in":
        return ~cells.isin(value)
    if op == "in":
        return cells.isin(value)
    compare = {"==": operator.eq, "!=": operator.ne, "<": operator.lt,
               "<=": operator.le, ">": operator.gt, ">=": operator.ge}[op]
    return (compare(cells, value) & cells.notna()).fillna(False).astype(bool)


# --------------------------------------------------------------- databases

def from_rows(rows: Sequence, names: Sequence):
    """What a database query gave, as `pandas.read_sql` has it, but with the
    long whole numbers of a column that has blanks."""
    import pandas as pd

    rows = [tuple(row) for row in rows]
    table = pd.DataFrame.from_records(rows, columns=list(names),
                                      coerce_float=True)
    for at, dtype in enumerate(table.dtypes):
        cells = table.iloc[:, at]
        if isinstance(dtype, pd.DatetimeTZDtype):
            table.isetitem(at, cells.dt.tz_convert("UTC"))
        elif dtype == "float64" and _wide(cells.to_frame()):
            table.isetitem(at, _whole([row[at] for row in rows], cells))
    return table


# ---------------------------------------------- after a file, or all of them

def _present(table, setting: str) -> list:
    """The columns of a list that this file has. Another file of the folder
    may have the rest; `dates` stops if none does."""
    out: list = []
    try:
        return headings.find_all(table, setting, each=True)
    except ValueError:
        for name in headings.split(setting):
            try:
                out.append(headings.find(table, name, each=True))
            except ValueError:
                continue
    return out


def _types(ctx, table, types: Optional[dict]) -> dict:
    """{the table's own heading: type}, for Column types as they are typed."""
    out = {}
    for name, kind in (types or {}).items():
        try:
            out[headings.find(table, name, each=True)] = kind
        except ValueError as exc:
            ctx.log(f"Column types: {exc}")
    return out


def set_types(ctx, table, types: Optional[dict]):
    """Column types, for a file that can't take them while it is read."""
    from .core.amounts import whole_text

    found = _types(ctx, table, types)
    if found:
        table = table.copy(deep=False)
    for at, label in enumerate(table.columns):
        if label not in found:
            continue
        kind, cells, name = found[label], table.iloc[:, at], headings.reads(label)
        if kind in ("str", "string"):
            cells = whole_text(cells)
        elif re.fullmatch(r"datetime64\[\w+\]", kind):
            if _kind(cells) == "text":
                cells = _dates_or_times(ctx, cells, name)
            elif _all_in_1970(cells, kind):     # 20260403, or seconds
                table.isetitem(at, dates(ctx, table.iloc[:, [at]], f"`{name}`",
                                         since_1970=True,
                                         named="Column types").iloc[:, 0])
                cells = table.iloc[:, at]
        try:
            table.isetitem(at, cells.astype(kind))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Column types: '{name}' can't be {kind}: "
                             f"{exc}") from exc
    return table


def _all_in_1970(cells, kind: str) -> bool:
    """Whether these numbers, counted in the unit of this type, all lie in the
    year where counting starts. Then they count something else, such as
    seconds, or are dates as digits."""
    import pandas as pd

    if (not pd.api.types.is_numeric_dtype(cells)
            or pd.api.types.is_bool_dtype(cells)):
        return False
    filled = cells.dropna()
    if not len(filled) or not (filled != 0).any():
        return False
    try:
        return bool((filled.astype("int64").astype(kind).dt.year == 1970).all())
    except (TypeError, ValueError, OverflowError):
        return False


def pick(ctx, table, setting: Optional[str]):
    """The columns named in Columns, in the order of the file."""
    use = headings.find_all(table, setting, ctx, each=True)
    return table.loc[:, [label in use for label in table.columns]
                     ] if use else table


def _dates_or_times(ctx, cells, name):
    """A column that was asked for as dates. Times without one (9:30) go on 1
    January 2000."""
    from .core.dates import on_one_day, to_dates
    from .core.losses import unread

    times = on_one_day(cells, name, ctx)
    if times is None:
        return to_dates(cells, name, ctx)
    unread(ctx, name, cells, times, "times",
           "Put a time there, or leave the cell empty.")
    return times


def dates(ctx, table, setting: Optional[str], since_1970: bool = False,
          named: str = "Parse dates"):
    """The columns named in Parse dates, as dates, and a year as its 1
    January. `since_1970` is for a database, where a moment may be a number
    of seconds. `named`: the setting the columns stand in."""
    import pandas as pd

    from .core.amounts import whole_text
    from .core.dates import DateOrderError, NotDates, to_dates
    from .core.losses import unread

    def elsewhere(said):
        return f"{said} For that, take it out of {named} here."

    columns = headings.find_all(table, setting, ctx, each=True)
    if columns:
        table = table.copy(deep=False)
    for at, label in enumerate(table.columns):
        if label not in columns:
            continue
        cells, name = table.iloc[:, at], headings.reads(label)
        if _kind(cells) == "text":
            try:        # a column of numbers that was read as it is written
                cells = pd.to_numeric(cells)
            except (TypeError, ValueError):
                pass
        try:
            found = _dates_or_times(ctx, cells, name)
        except DateOrderError as exc:
            exc.reword(elsewhere)
            raise
        except NotDates as exc:
            seconds = pd.to_numeric(cells, errors="coerce")
            if exc.fix and "custom_format" in exc.fix["params"]:
                found = to_dates(whole_text(cells), name)
                ctx.log(f"'{name}' holds years, read as 1 January of each")
            # Seconds that end in 1970 itself count something else.
            elif since_1970 and seconds.abs().max() > 31_536_000:
                found = pd.to_datetime(seconds, unit="s", errors="coerce")
                ctx.log(f"'{name}' holds numbers, read as seconds since 1970")
                unread(ctx, name, cells, found, "dates")
            else:
                exc.reword(elsewhere)
                raise
        table.isetitem(at, found)
    return table


def set_index(ctx, table, index: Optional[str], added: int = 0,
              numbered: bool = False):
    """The Index column: a heading, or a position among the file's own
    columns, which stand behind the `added` ones. `numbered` is for a CSV
    file: row numbers that it has in front are its column 0."""
    import pandas as pd

    index = (index or "").strip()
    if not index:
        return table
    if index.isdigit():
        at = int(index) + added
        if numbered and not isinstance(table.index, pd.RangeIndex):
            if not int(index):
                return table
            at -= 1
        if at >= len(table.columns):
            raise ValueError(f"Index column: there is no column {index}. The "
                             f"first one is 0")
        label = table.columns[at]
    else:
        label = headings.find(table, index)
    table = table.set_index(label)
    if re.fullmatch(r"Unnamed: \d+", str(label)):
        table.index.name = None         # a heading the file didn't have
    return table


def stack(ctx, frames: Sequence, names: Sequence[str], *,
          added: Optional[dict[str, Sequence]] = None,
          again: Optional[Callable[[int, list], Any]] = None,
          parse_dates: Optional[str] = None, index: Optional[str] = ""):
    """The tables of several files or sheets on top of each other.

    `added` are the columns in front that say where a row came from: {heading:
    one value for each table}. `again(n, columns)` reads those columns of the
    n-th file as text. `parse_dates` and `index` are the settings, which have
    to wait for all the files; None is for a step without Parse dates. A
    table that has a column as its index, as a Parquet file can, keeps it."""
    import pandas as pd

    counts = [frame.index for frame in frames if len(frame)]
    own = [[name for name in frame.index.names if name is not None]
           for frame in frames]
    frames = [frame.reset_index(level=[n for n in keys
                                       if n not in frame.columns])
              if keys else frame for frame, keys in zip(frames, own)]
    lined = line_up(ctx, frames, names, again, parse_dates)
    for n, frame in enumerate(lined):
        others = {label for m, other in enumerate(lined) if m != n
                  for label in other.columns}
        if others and len(frame.columns) \
                and others.isdisjoint(frame.columns):
            ctx.log(f"{names[n]} has none of the headings that the others "
                    f"have. If it doesn't belong here, leave it out")
    if again is not None and not (index or "").strip():
        named = [one for one in counts if not own[0] and _kind(
            one.to_series()) == "text"]
        if named:
            ctx.lost(f"The rows of {len(named)} of {len(frames)} files have "
                     f"names, such as '{named[0][0]}', and the names are left "
                     f"out. Set Index column to 0 to keep them")
    table = _one_kind(ctx, pd.concat(lined, ignore_index=True))
    table = dates(ctx, table, parse_dates)
    lengths = [len(frame) for frame in lined]
    for at, (heading, values) in enumerate((added or {}).items()):
        table.insert(at, heading, pd.Series(list(values)).repeat(
            lengths).array)
    if (index or "").strip():
        if counts and not any(isinstance(one, pd.RangeIndex)
                              for one in counts):
            table.index = counts[0].append(counts[1:])
        return set_index(ctx, table, index, len(added or {}), numbered=True)
    if own[0] and all(keys == own[0] for keys in own):
        table = table.set_index(own[0])
    return table


def line_up(ctx, frames: Sequence, names: Sequence[str],
            again: Optional[Callable[[int, list], Any]] = None,
            parse_dates: Optional[str] = None) -> list:
    """Tables ready to be stacked, so that each column stays in one piece.

    Headings that read the same are one column. A column that is text in one
    table and numbers in another is text from all of them, written as in the
    file, or 4000 would be two codes. A long whole number survives the blanks
    of another table. The columns in `parse_dates` are left for `dates`."""
    own = [list(frame.columns) for frame in frames]
    frames = [frame.copy(deep=False)
              for frame in headings.align(list(frames), list(names), ctx.log)]
    if not all(frame.columns.is_unique for frame in frames):
        _same_twins(frames, names)
        return frames
    places = [{label: at for at, label in enumerate(frame.columns)}
              for frame in frames]
    waiting = set(map(headings.reads, headings.split(parse_dates)))
    texts: dict[int, list] = {}
    for label in dict.fromkeys(label for place in places for label in place):
        name = headings.reads(label)
        held = {n: frames[n].iloc[:, place[label]]
                for n, place in enumerate(places) if label in place}
        if name in waiting or len(frames) == 1 or _settled(held, len(frames)):
            continue
        kinds = {n: _kind(cells) for n, cells in held.items()}
        said = {kind: some([names[n] for n in kinds if kinds[n] == kind])
                for kind in ("text", "numbers", "dates")
                if kind in kinds.values()}
        if len(said) > 1:
            join = {"text", "numbers"} <= set(said)
            ctx.log(f"'{name}' is " + " and ".join(
                f"{kind} in {where}" for kind, where in said.items())
                + (", so the numbers are text too" if join else
                   ". Make them alike with Convert Types"
                   if parse_dates is None else
                   ". To have dates from all of them, name it in Parse dates"))
            if join:
                for n, kind in kinds.items():
                    if kind == "numbers":
                        texts.setdefault(n, []).append(label)
                continue
        _same_type(frames, places, label, held, kinds)
    for n, labels in texts.items():
        ats = [places[n][label] for label in labels]
        written = again(n, [own[n][at] for at in ats]) if again else None
        for at in ats:
            cells = frames[n].iloc[:, at]
            frames[n].isetitem(at, _written(cells) if written is None
                               else written[own[n][at]].array[:len(cells)])
    return frames


def _written(cells):
    from .core.amounts import whole_text
    return whole_text(cells).astype("str")


def _same_twins(frames, names) -> None:
    """Tables can only be stacked with a heading on two columns if they all
    have the same headings: say so in better words than pandas."""
    first = list(frames[0].columns)
    if all(list(frame.columns) == first for frame in frames):
        return
    for frame, name in zip(frames, names):
        twice = frame.columns[frame.columns.duplicated()]
        if len(twice):
            raise ValueError(
                f"{name} has two columns called '{headings.reads(twice[0])}', "
                f"so it can't be told which one goes under the other tables'. "
                f"Give one of them another name first")


def _settled(held: dict, tables: int) -> bool:
    """Whether a column can be stacked as it is, by the look of its types."""
    kinds = {str(cells.dtype) for cells in held.values()}
    cells = next(iter(held.values()))
    return len(kinds) == 1 and not kinds & {"object", "category"} and (
        len(held) == tables or cells.dtype.kind not in "iu")


def _kind(cells) -> str:
    """text (words among numbers as well), numbers, dates, other or blank."""
    import pandas as pd
    from pandas.api import types

    if isinstance(cells.dtype, pd.CategoricalDtype):
        cells = pd.Series(cells.cat.categories)
    if not cells.notna().any():
        return "blank"
    if types.is_numeric_dtype(cells):       # true and false are among them
        return "numbers"
    if types.is_datetime64_any_dtype(cells):
        return "dates"
    if cells.dtype != object:
        return "text" if types.is_string_dtype(cells) else "other"
    found = types.infer_dtype(cells, skipna=True)
    if found in ("integer", "floating", "mixed-integer-float", "decimal",
                 "boolean"):
        return "numbers"
    if found in ("datetime", "datetime64", "date"):
        return "dates"
    if found == "string" or any(isinstance(value, str) for value in cells):
        return "text"
    return "other"


def _same_type(frames, places, label, held, kinds) -> None:
    """Spare a column the type it would get from the blanks of a table."""
    import numpy as np
    import pandas as pd

    filled = {n: cells for n, cells in held.items() if kinds[n] != "blank"}
    if not filled:
        return
    types = {str(cells.dtype): cells.dtype for cells in filled.values()}
    to: Any = next(iter(types.values())) if len(types) == 1 else None
    numbers = all(kind.kind in "iuf" for kind in types.values())
    if numbers and (len(filled) < len(frames) or len(types) > 1) and any(
            cells.dtype.kind in "iu" and max(cells.max(), -int(cells.min()))
            >= _WIDE for cells in filled.values()):
        low = min(cells.min() for cells in filled.values())
        high = max(cells.max() for cells in filled.values())
        exact = ("Int64" if low >= -2 ** 63 and high < 2 ** 63 else
                 "UInt64" if low >= 0 and high < 2 ** 64 else None)
        if exact and all(cells.dtype.kind != "f" or not np.mod(
                cells.dropna().to_numpy(dtype=float), 1).any()
                for cells in filled.values()):
            for n, cells in held.items():
                frames[n].isetitem(places[n][label], cells.astype(exact)
                                   if n in filled else _blank(cells, exact))
            return
    for n, cells in held.items():
        if n in filled:
            continue
        # Plain whole numbers have no blank, so only a table without rows can
        # be made to fit those.
        fit = (to if to is not None and (
                   not len(cells) or to.kind in "mM" or str(to) == "str"
                   or numbers and pd.api.types.is_extension_array_dtype(to))
               else "float64" if numbers else None)
        if fit is not None:
            frames[n].isetitem(places[n][label], _blank(cells, fit))


def _blank(cells, dtype):
    """A blank column as one of another type. Made, not converted: pandas
    makes no number of a date, though it be a missing one."""
    import pandas as pd
    return pd.Series([None] * len(cells), index=cells.index, dtype=dtype)

