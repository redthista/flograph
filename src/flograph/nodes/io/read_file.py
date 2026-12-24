"""Read File

Load a table from a file — CSV, Excel, JSON, Parquet or SQLite — with one
node. **Format** picks the reader; **auto** decides from the file's
extension and says which it chose in the log. Options that belong to a
format only appear once that format is chosen, so pick the format to tidy
the panel down to what applies.

**Engine** picks what does the reading. *pandas* is the safe default and
honours every option below. *polars* reads the file with a Rust parser and
hands back a pandas frame — several times faster and it releases the GIL, so
several Read File nodes actually run in parallel rather than taking turns.
It supports fewer options; anything it cannot honour is refused with a
message naming the option rather than quietly ignored. For Excel, where it
left out text that first appears far down a column, the **Excel engine** reads
instead.

**Excel engine** is the one worth changing on a slow flow: *calamine* is a
Rust reader, typically ~6x faster than *openpyxl* on the same workbook and
producing the same frame. **auto** uses it when `python-calamine` is
installed and falls back to openpyxl when it is not — install it from
Tools > Manage Packages.

Column types take one `column = dtype` per line; lines starting with # are
ignored. They are applied while parsing, not after, so a column declared
`string` keeps leading zeros. In JSON that goes for text; Parquet and SQLite
have types of their own, which are converted.

CSV rows that are one value longer than the headings keep every value in its
place. Only if they begin 1, 2, 3 are those taken as row numbers without a
heading, as R and pandas can write them, and not as a column. The step says so
when the headings may stand above the wrong columns.

**Encoding** left empty means UTF-8, or Unicode text (UTF-16) or Windows text
where the file is that; the log says so.

**Parse dates** reads the columns you name in the flow's date order, the whole
column one way. A cell that is no date is left blank, and a date that can't be
in that order stops the step. In SQLite a number is read as seconds since
1970, unless it is one like 20261005.

**Columns**, **Parse dates** and **Index column** work for every format, and
find a heading by how it reads, so spaces round it don't matter. Put a heading
that has a comma in it in quotes: `region, "Net, GBP"`. If a setting is filled
in that this format has no use for, the log says so.
"""
NODE = {
    "label": "Read File",
    "category": "IO",
    "version": "1.1",
    "inputs": [],
    "outputs": [("table", "dataframe")],
}

_FORMATS = ["auto", "csv", "excel", "json", "parquet", "sqlite"]
# Every format-specific row lists "auto" alongside its own format: while the
# format is undecided the node cannot know which options are irrelevant, and
# hiding one the user needs with no way to bring it back is worse than a
# long panel. Choosing a format is what shortens it.
_CSV = ["auto", "csv"]
_EXCEL = ["auto", "excel"]
_JSON = ["auto", "json"]
_PARQUET = ["auto", "parquet"]
_SQLITE = ["auto", "sqlite"]
_TABULAR = ["auto", "csv", "excel"]

PARAMS = [
    {"name": "path", "type": "file_open", "label": "File", "default": ""},
    {"name": "format", "type": "choice", "label": "Format",
     "options": _FORMATS, "default": "auto"},

    # --- what to read out of the file -------------------------------------
    {"name": "sheet_name", "type": "string", "label": "Sheet",
     "default": "0", "placeholder": "name, 0-based index, or * for all",
     "visible_when": {"format": _EXCEL}},
    {"name": "separator", "type": "string", "label": "Separator",
     "default": ",", "placeholder": ", ; \\t or auto",
     "visible_when": {"format": _CSV}},
    {"name": "layout", "type": "choice", "label": "Layout",
     "options": ["records", "lines", "columns", "index", "table"],
     "default": "records", "visible_when": {"format": _JSON}},
    {"name": "source", "type": "choice", "label": "Read from",
     "options": ["query", "table"], "default": "query",
     "visible_when": {"format": _SQLITE}},
    {"name": "table", "type": "string", "label": "Table",
     "default": "", "placeholder": "table name",
     "visible_when": {"format": _SQLITE}},

    # --- shaping, shared across formats -----------------------------------
    {"name": "header", "type": "bool", "label": "First row is header",
     "default": True, "visible_when": {"format": _TABULAR}},
    {"name": "skiprows", "type": "int", "label": "Skip rows at start",
     "default": 0, "min": 0, "visible_when": {"format": _TABULAR}},
    {"name": "nrows", "type": "int", "label": "Max rows (0 = all)",
     "default": 0, "min": 0},
    {"name": "columns", "type": "columns", "label": "Columns",
     "default": "", "placeholder": "empty = all columns"},
    {"name": "index_col", "type": "string", "label": "Index column",
     "default": "", "placeholder": "name or 0-based position"},
    {"name": "encoding", "type": "string", "label": "Encoding", "default": "",
     "placeholder": "auto (utf-8)",
     "visible_when": {"format": ["auto", "csv", "json"]}},
    {"name": "na_values", "type": "string", "label": "Extra missing values",
     "default": "", "placeholder": "comma separated, e.g. -, n/a, ?",
     "visible_when": {"format": _TABULAR}},
    {"name": "parse_dates", "type": "string", "label": "Parse dates",
     "default": "", "placeholder": "comma separated columns"},
    {"name": "decimal", "type": "string", "label": "Decimal mark",
     "default": ".", "visible_when": {"format": _TABULAR}},
    {"name": "thousands", "type": "string", "label": "Thousands mark",
     "default": "", "placeholder": "none",
     "visible_when": {"format": _TABULAR}},

    # --- CSV's long tail ---------------------------------------------------
    {"name": "quotechar", "type": "string", "label": "Quote char",
     "default": '"', "visible_when": {"format": _CSV}},
    {"name": "comment", "type": "string", "label": "Comment char",
     "default": "", "placeholder": "e.g. # — rest of line is ignored",
     "visible_when": {"format": _CSV}},
    {"name": "skip_blank_lines", "type": "bool", "label": "Skip blank lines",
     "default": True, "visible_when": {"format": _CSV}},
    {"name": "on_bad_lines", "type": "choice", "label": "On bad lines",
     "options": ["error", "warn", "skip"], "default": "error",
     "visible_when": {"format": _CSV}},

    # --- JSON ---------------------------------------------------------------
    {"name": "flatten", "type": "bool", "label": "Flatten nested objects",
     "default": False, "visible_when": {"format": _JSON}},
    {"name": "flatten_sep", "type": "string", "label": "Flatten separator",
     "default": ".", "visible_when": {"format": _JSON}},
    {"name": "convert_dates", "type": "bool", "label": "Detect date columns",
     "default": True, "visible_when": {"format": _JSON}},

    # --- Parquet ------------------------------------------------------------
    {"name": "dtype_backend", "type": "choice", "label": "Dtype backend",
     "options": ["default", "numpy_nullable", "pyarrow"], "default": "default",
     "visible_when": {"format": _PARQUET}},

    # --- engines ------------------------------------------------------------
    {"name": "engine", "type": "choice", "label": "Engine",
     "options": ["auto", "pandas", "polars"], "default": "auto"},
    {"name": "excel_engine", "type": "choice", "label": "Excel engine",
     "options": ["auto", "calamine", "openpyxl", "xlrd", "pyxlsb", "odf"],
     "default": "auto", "visible_when": {"format": _EXCEL}},
    {"name": "csv_engine", "type": "choice", "label": "CSV parser",
     "options": ["auto", "c", "python", "pyarrow"], "default": "auto",
     "visible_when": {"format": _CSV}},
    {"name": "parquet_engine", "type": "choice", "label": "Parquet engine",
     "options": ["auto", "pyarrow", "fastparquet"], "default": "auto",
     "visible_when": {"format": _PARQUET}},

    # --- multiline blocks last (see the panel's tall-row rule) --------------
    {"name": "query", "type": "text", "label": "SQL query",
     "default": "", "placeholder": "SELECT * FROM my_table",
     "visible_when": {"format": _SQLITE}},
    {"name": "filters", "type": "text", "label": "Row filters",
     "default": "", "placeholder": "region == north\nunits >= 10",
     "visible_when": {"format": _PARQUET}},
    {"name": "dtypes", "type": "text", "label": "Column types",
     "default": "", "placeholder": "id = int64\nname = string"},
]

# Extension -> format. Compression suffixes are stripped first, so
# "sales.csv.gz" is a CSV rather than an unknown ".gz".
_COMPRESSED = {".gz", ".zip", ".bz2", ".xz", ".zst", ".zstd"}
_BY_SUFFIX = {
    ".csv": "csv", ".tsv": "csv", ".txt": "csv", ".psv": "csv",
    ".xlsx": "excel", ".xlsm": "excel", ".xls": "excel",
    ".xlsb": "excel", ".ods": "excel",
    ".json": "json", ".jsonl": "json", ".ndjson": "json",
    ".parquet": "parquet", ".pq": "parquet",
    ".db": "sqlite", ".sqlite": "sqlite", ".sqlite3": "sqlite",
}
# Extensions that mean JSONL whatever the Layout box says — the layout
# default is "records" and a .jsonl file read as records fails confusingly.
_LINES_SUFFIXES = {".jsonl", ".ndjson"}


def _suffix(path):
    """The meaningful extension, with any compression suffix peeled off."""
    from pathlib import Path

    suffixes = Path(path).suffixes
    while suffixes and suffixes[-1].lower() in _COMPRESSED:
        suffixes.pop()
    return suffixes[-1].lower() if suffixes else ""


def _detect(path):
    suffix = _suffix(path)
    fmt = _BY_SUFFIX.get(suffix)
    if not fmt:
        known = ", ".join(sorted(set(_BY_SUFFIX)))
        raise ValueError(
            f"cannot tell the format of {path!r} from its extension "
            f"{suffix or '(none)'} — set Format explicitly. Known "
            f"extensions: {known}")
    return fmt


def _have(module):
    import importlib.util

    return importlib.util.find_spec(module) is not None


def _refuse(engine, fmt, unsupported):
    """Fail on options the chosen engine cannot honour.

    Silently ignoring one is the worst outcome available: the run succeeds
    and the frame is quietly wrong. `unsupported` maps a param's label to
    whether the user actually set it.
    """
    named = sorted(label for label, was_set in unsupported.items() if was_set)
    if named:
        options = ", ".join(repr(n) for n in named)
        raise ValueError(
            f"the {engine} engine cannot apply {options} when reading "
            f"{fmt} — clear the option(s), or set Engine to pandas")


def _unused(p, fmt):
    """The settings that are filled in and say nothing about this format."""
    return [spec["label"] for spec in PARAMS
            if fmt not in spec.get("visible_when", {}).get("format", [fmt])
            and p.get(spec["name"], spec["default"]) not in (
                spec["default"], None, "")]


# ------------------------------------------------------------------ readers


def _read_csv(ctx, p, path, engine, layout):
    from flograph import readers

    return readers.read_csv(ctx, path, **readers.csv_settings(
        p, p.get("separator"),
        "polars" if engine == "polars" else p.get("csv_engine", "auto"),
        other="pandas"))


def _read_excel(ctx, p, path, engine, layout):
    from flograph import readers

    chosen = p.get("excel_engine", "auto")
    if engine == "polars" and chosen == "auto":
        chosen = "polars"
    sheet = readers.sheet_of(p.get("sheet_name"))
    sheets = readers.read_excel(ctx, path, sheet=sheet, engine=chosen,
                                **readers.excel_settings(p))
    names, tables = zip(*sheets)
    if sheet is None:
        ctx.log(f"read {len(names)} sheet(s): {', '.join(names)}")
    else:
        ctx.log(f"read sheet {str(sheet)!r} with the "
                f"{readers.excel_engine(readers.Notes(), chosen, path)} engine")
    # Every sheet has its own row limit, so the stack can hold more.
    return readers.stack(ctx, tables, [f"sheet {name}" for name in names],
                         added={"sheet": names} if sheet is None else None,
                         parse_dates=p.get("parse_dates"),
                         index=p.get("index_col"))


def _read_json(ctx, p, path, engine, layout):
    from flograph import readers

    if engine == "polars":
        _refuse("polars", "JSON", {
            "Flatten nested objects": bool(p.get("flatten", False)),
        })
        if layout not in ("records", "lines"):
            raise ValueError(
                f"the polars engine reads the records and lines layouts, not "
                f"{layout!r} — set Engine to pandas")
    return readers.read_json(
        ctx, path, layout=layout, encoding=(p.get("encoding") or "").strip(),
        flatten=p.get("flatten", False), sep=p.get("flatten_sep") or ".",
        nrows=int(p.get("nrows", 0) or 0), engine=engine,
        detect_dates=p.get("convert_dates", True),
        types=readers.column_types(p.get("dtypes")))


def _read_parquet(ctx, p, path, engine, layout):
    from flograph import readers
    from flograph.packages import parquet_problem

    if engine == "polars":
        _refuse("polars", "Parquet", {
            "Row filters": bool((p.get("filters") or "").strip()),
            "Dtype backend": p.get("dtype_backend", "default") != "default",
        })
    else:
        engine = p.get("parquet_engine", "auto")
        problem = parquet_problem(engine)
        if problem:
            raise RuntimeError(problem)
    return readers.set_types(ctx, readers.read_parquet(
        ctx, path, columns=p.get("columns") or "",
        filters=readers.row_filters(p.get("filters")), engine=engine,
        dtype_backend=p.get("dtype_backend", "default"),
        nrows=int(p.get("nrows", 0) or 0)),
        readers.column_types(p.get("dtypes")))


def _read_sqlite(ctx, p, path, engine, layout):
    import sqlite3

    from flograph import readers

    nrows = int(p.get("nrows", 0) or 0)
    with sqlite3.connect(path) as conn:
        if p.get("source", "query") == "table":
            name = (p.get("table") or "").strip()
            if not name:
                rows = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "ORDER BY name").fetchall()
                available = ", ".join(r[0] for r in rows) or "(none)"
                raise ValueError(f"no table name given — tables in this "
                                 f"database: {available}")
            quoted = name.replace('"', '""')
            query = f'SELECT * FROM "{quoted}"'
            if nrows:
                # This half we wrote, so the limit goes into the SQL and the
                # rows are never fetched at all.
                query += f" LIMIT {nrows}"
        else:
            # The SQL is the user's; wrapping it to bolt a LIMIT on breaks as
            # soon as it is anything but a plain SELECT.
            query = (p.get("query") or "").strip()
            if not query:
                raise ValueError("no SQL query given")

        cursor = conn.execute(query)
        if cursor.description is None:
            raise ValueError("this SQL gives no table back — start it with "
                             "SELECT")
        table = readers.from_rows(cursor.fetchall(),
                                  [column[0] for column in cursor.description])
    return readers.set_types(ctx, table, readers.column_types(p.get("dtypes")))


_READERS = {"csv": _read_csv, "excel": _read_excel, "json": _read_json,
            "parquet": _read_parquet, "sqlite": _read_sqlite}


def run(ctx):
    from flograph import readers

    p = ctx.params
    path = p["path"]
    if not path:
        raise ValueError("no file selected — set 'File' in the node's properties")

    fmt = p.get("format", "auto")
    if fmt == "auto":
        fmt = _detect(path)
        ctx.log(f"detected {fmt} from the file extension")

    engine = p.get("engine", "auto")
    if engine == "auto":
        # pandas: it honours every option on the panel, so the default never
        # refuses a flow that used to run. polars is the deliberate choice.
        engine = "pandas"
    if engine == "polars" and fmt == "sqlite":
        raise ValueError("the polars engine cannot read sqlite in this node — "
                         "set Engine to pandas")
    if engine == "polars" and not _have("polars"):
        raise RuntimeError(
            "the polars engine needs the polars package — install it from "
            "Tools > Manage Packages, then restart flograph")
    if unused := _unused(p, fmt):
        ctx.log(f"filled in, but not used for {fmt}: {', '.join(unused)}")

    layout = p.get("layout", "records")
    if fmt == "json" and _suffix(path) in _LINES_SUFFIXES and layout == "records":
        # .jsonl / .ndjson with the default layout: the extension is a
        # clearer statement of intent than a box the user never touched.
        layout = "lines"
        ctx.log("reading as JSON lines (from the file extension)")

    table = _READERS[fmt](ctx, p, path, engine, layout)

    # What a reader above could not do while reading, done once here so that
    # every format and engine behaves the same way from the outside.
    nrows = int(p.get("nrows", 0) or 0)
    if fmt != "excel":
        if nrows and len(table) > nrows:
            table = table.head(nrows).copy()
            ctx.log(f"trimmed to the first {nrows} rows")
        if fmt in ("json", "sqlite"):
            table = readers.pick(ctx, table, p.get("columns"))
        table = readers.dates(ctx, table, p.get("parse_dates"),
                              since_1970=fmt == "sqlite")
        table = readers.set_index(ctx, table, p.get("index_col"),
                                  numbered=fmt == "csv")

    ctx.log(f"loaded {len(table)} rows x {len(table.columns)} columns "
            f"({fmt} via {engine})")
    return table
