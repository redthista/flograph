"""Read Excel (Folder)

Load a sheet from every Excel workbook (.xlsx, .xlsm, .xls, .xlsb, .ods) in a
folder and stack the results into one DataFrame. Excel's own `~$…` lock files
are ignored.

Sheet takes a name, a 0-based index, or * for every sheet, stacked with a
leading `sheet` column. Columns takes names or Excel letter ranges (e.g.
`A:C,F`). Column types take one `column = dtype` per line; lines starting
with # are ignored.

**Columns are lined up by heading**, by how it reads: `region ` and `region`
are one column, and so are the number 2025 and the text 2025. The log says
what was matched, and which workbooks lack a column that others have.
Different capitals stay two columns. A column that holds text in one workbook
and numbers in another comes in as text from all of them.

**Parse dates** reads the columns you name in the flow's date order, the whole
column one way; cells that are dates in the workbook stay as they are. A cell
that is no date is left blank, and a date that can't be in that order stops
the step. **Columns**, **Parse dates** and **Index column** find a heading by
how it reads, so spaces round it don't matter, and nor does it whether 2025 is
a number or text. Put a heading that has a comma in it in quotes:
`region, "Net, GBP"`.

A code that is a number in some cells and the same digits as text in others is
text in all of them, so that 4000 is one code.

**Text stays text.** A code typed as text, such as 007 or 1E5, comes in as it
is written, and so does NA, unless it stands among numbers. Amounts held as
text stay text as well: name them in *Column types* (`price = float64`), or put
Convert Types behind this step. A *Decimal mark* other than a point, or a
*Thousands mark*, has such text read as numbers. Read Excel always takes text
that looks like a number for one.

Connect a string to **path_input** to supply the folder at run time — a
non-empty value there wins over the *Folder* parameter, so one flow can be
pointed at a different folder per run.

**Include / exclude patterns** are comma-separated globs matched against file
names: include keeps only what matches (blank = keep everything), exclude
then drops what matches. A pattern containing a `/` is matched against the
file's path below the folder instead, e.g. `2023/*.xlsx`.

**Search subfolders** walks the whole tree below the folder rather than
reading only its top level. **Include / exclude folders** then narrow that
walk: they are globs matched against a subfolder's path below the chosen
folder (`2023/q1`) or against its own name (`q1`), include keeps only the
folders that match, and exclude drops a folder together with everything
under it. `*` crosses `/`, so `2023*` covers everything below `2023`.

**Add source file column** records which workbook each row came from, and
**Add folder column** which subfolder — `.` for the folder itself,
otherwise a relative path like `2023/q1`.

**Max rows per sheet** keeps the first N rows of each sheet read, so a
folder of workbooks gives a slice of every one of them rather than all of
the first. With *Sheet* set to `*` the cap is per sheet, not per workbook.

**Header** — ticked, row 0 holds the column names. Unticked, *Header row*
names the 0-based row that does; leave it blank for no header at all.

**Engine** is where the time goes on a folder of any size. *calamine* is a
Rust reader that produces the same frame as *openpyxl* roughly 6x quicker.
*auto* uses it where it is installed, and otherwise openpyxl. *polars* left
out text that first appears far down a column, so a step set to it reads with
calamine too. **Parallel file reads** is how many
are parsed at once — 0 lets the engine decide, and openpyxl stays at one
because it is pure Python and gains nothing from threads.
"""
NODE = {
    "label": "Read Excel (Folder)",
    "category": "IO",
    "version": "1.1",
    # Optional: a required input that nobody has wired up blocks the node
    # from ever running, which is not what a fallback port wants.
    "inputs": [("path_input", "string", {"optional": True})],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "path", "type": "folder_open", "label": "Folder", "default": "",
     "placeholder": "folder holding the workbooks"},
    {"name": "sheet_name", "type": "string", "label": "Sheet",
     "default": "0", "placeholder": "name, 0-based index, or * for all"},
    {"name": "recursive", "type": "bool", "label": "Search subfolders",
     "default": False},
    {"name": "include_pattern", "type": "string", "label": "Include patterns",
     "default": "", "placeholder": "globs, e.g. sales_*.xlsx, *2023*"},
    {"name": "exclude_pattern", "type": "string", "label": "Exclude patterns",
     "default": "", "placeholder": "globs, e.g. *draft*, *tmp*"},
    {"name": "include_dirs", "type": "string", "label": "Include folders",
     "default": "", "placeholder": "globs, e.g. 2023*, */actuals",
     "visible_when": {"recursive": ["True"]}},
    {"name": "exclude_dirs", "type": "string", "label": "Exclude folders",
     "default": "", "placeholder": "globs, e.g. archive*, *_old",
     "visible_when": {"recursive": ["True"]}},
    {"name": "add_source_file", "type": "bool", "label": "Add source file column",
     "default": False},
    {"name": "add_folder_column", "type": "bool", "label": "Add folder column",
     "default": False},
    {"name": "header", "type": "bool", "label": "First row is header",
     "default": True},
    {"name": "header_row", "type": "string", "label": "Header row (0-based)",
     "default": "", "placeholder": "blank = no header",
     "visible_when": {"header": ["False"]}},
    {"name": "skiprows", "type": "int", "label": "Skip rows at start",
     "default": 0, "min": 0},
    {"name": "nrows", "type": "int", "label": "Max rows per sheet (0 = all)",
     "default": 0, "min": 0},
    {"name": "columns", "type": "string", "label": "Columns",
     "default": "", "placeholder": "names or ranges like A:C,F; empty = all"},
    {"name": "index_col", "type": "string", "label": "Index column",
     "default": "", "placeholder": "name or 0-based position"},
    {"name": "na_values", "type": "string", "label": "Extra missing values",
     "default": "", "placeholder": "comma separated, e.g. -, n/a, ?"},
    {"name": "parse_dates", "type": "string", "label": "Parse dates",
     "default": "", "placeholder": "comma separated columns"},
    {"name": "decimal", "type": "string", "label": "Decimal mark", "default": "."},
    {"name": "thousands", "type": "string", "label": "Thousands mark",
     "default": "", "placeholder": "none"},
    {"name": "engine", "type": "choice", "label": "Engine",
     "options": ["auto", "polars", "calamine", "openpyxl", "xlrd", "pyxlsb", "odf"],
     "default": "auto"},
    {"name": "parallel_files", "type": "int", "label": "Parallel file reads (0 = auto)",
     "default": 0, "min": 0, "max": 32},
    {"name": "dtypes", "type": "text", "label": "Column types",
     "default": "", "placeholder": "id = int64\nname = string"},
]

EXTENSIONS = (".xlsx", ".xlsm", ".xls", ".xlsb", ".ods")


def _header(p):
    if p.get("header", True):
        return 0
    raw = (p.get("header_row") or "").strip()
    if not raw:
        return None
    try:
        row = int(raw)
    except ValueError:
        raise ValueError(
            f"header row must be a whole 0-based row number, got {raw!r}")
    if row < 0:
        raise ValueError("header row cannot be negative")
    return row


def run(ctx, path_input=None):
    from flograph import folders, readers

    p = ctx.params
    # An empty string on the port means "nothing to say", not "read the
    # folder called ''" — otherwise a disconnected upstream blanks the node.
    folder = (path_input.strip() if isinstance(path_input, str) and path_input.strip()
              else p["path"])
    if not folder:
        raise ValueError(
            "no folder selected — set 'Folder' in the node's properties, or "
            "connect a non-empty string to 'path_input'")

    include, exclude = p.get("include_pattern", ""), p.get("exclude_pattern", "")
    recursive = bool(p.get("recursive", False))
    # The folder patterns only mean anything while the walk is on, so a
    # subfolder rule left behind from a recursive run cannot silently empty
    # a flat one.
    include_dirs = p.get("include_dirs", "") if recursive else ""
    exclude_dirs = p.get("exclude_dirs", "") if recursive else ""
    files = folders.discover(folder, EXTENSIONS, include, exclude,
                             recursive=recursive, include_dirs=include_dirs,
                             exclude_dirs=exclude_dirs)
    folders.require_files(
        files, folder, EXTENSIONS,
        any(folders.patterns(raw)
            for raw in (include, exclude, include_dirs, exclude_dirs)),
        recursive)

    sheet = readers.sheet_of(p.get("sheet_name"))
    settings = {**readers.excel_settings(p), "header": _header(p)}
    chosen = p.get("engine", "auto")
    # Asked before a file is read, in case the package isn't there.
    engine = readers.excel_engine(readers.Notes(), chosen, files[0])
    nrows = int(p.get("nrows", 0) or 0)

    def read_one(ctx, path):
        return readers.read_excel(ctx, path, sheet=sheet, engine=chosen,
                                  keep_text=True, **settings)

    workers = folders.worker_count(p.get("parallel_files", 0), engine, len(files))
    ctx.log(f"{len(files)} workbook(s), sheet "
            f"{'*' if sheet is None else str(sheet)!r}, {engine} engine"
            + (f", {workers} at a time" if workers > 1 else "")
            + (" (subfolders included)" if recursive else ""))

    frames, names, of = [], [], []      # of: the file, one per table
    for (path, sheets), name in zip(
            readers.each_file(ctx, files, read_one, workers),
            folders.names(files)):
        for sheet_name, frame in sheets:
            # Per sheet rather than per file: a sheet is what becomes a
            # table here.
            frames.append(folders.cap_rows(frame, nrows))
            names.append(name if sheet_name is None
                         else f"{name} sheet {sheet_name}")
            of.append((path, sheet_name))

    origins = folders.origins([path for path, _ in of], folder,
                              p.get("add_folder_column", False),
                              p.get("add_source_file", False))
    if sheet is None:
        origins = {"sheet": [name for _, name in of], **origins}
    table = readers.stack(ctx, frames, names, added=origins,
                          parse_dates=p.get("parse_dates"),
                          index=p.get("index_col"))
    ctx.progress(1.0)

    ctx.log(f"loaded {len(table)} rows x {len(table.columns)} columns "
            f"from {len(files)} workbook(s) via {engine}")
    return table
