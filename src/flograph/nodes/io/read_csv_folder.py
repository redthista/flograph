"""Read CSV (Folder)

Load every CSV in a folder and stack the results into one DataFrame.
Compressed files (.gz, .zip, .bz2, .xz, .zst) count as CSVs and are
decompressed as they are read, so `sales.csv.gz` is picked up alongside
`sales.csv`.

**Columns are lined up by heading**, by how it reads: `region ` and `region`
are one column, and so are the number 2025 and the text 2025. The log says
what was matched, and which files lack a column that others have. Different
capitals stay two columns. A column that holds text in one file and numbers in
another comes in as text from all of them, as written in the file, so that
code 4000 is one code.

Separator accepts \\t for tab and 'auto' to sniff the delimiter per file —
useful for a folder of exports that do not all agree. A `.tsv` file is read
with tabs while the setting is a comma. Column types take one
`column = dtype` per line; lines starting with # are ignored, and the types
are applied while parsing, so a column declared `string` keeps its leading
zeros.

**Encoding** left empty means UTF-8, or Unicode text (UTF-16) or Windows text
where the file is that; the log says so. An encoding you type is used as it
is.

**Parse dates** reads the columns you name in the flow's date order, the whole
column one way. A cell that is no date is left blank, and a date that can't be
in that order stops the step. **Columns**, **Parse dates** and **Index
column** find a heading by how it reads, so spaces round it don't matter. Put
a heading that has a comma in it in quotes: `region, "Net, GBP"`.

Rows that are one value longer than the headings, as when each ends with a
comma, keep every value in its place. Only if they begin 1, 2, 3 are those
taken as row numbers without a heading, as R and pandas can write them, and
left out. The step says so when the headings may stand above the wrong columns.

Connect a string to **path_input** to supply the folder at run time — a
non-empty value there wins over the *Folder* parameter.

**Include / exclude patterns** are comma-separated globs matched against file
names: include keeps only what matches (blank = keep everything), exclude
then drops what matches. **Add source file column** records which file each
row came from — worth having when the file name carries the month or region
that is not inside the data.

**Search subfolders** walks the whole tree below the folder rather than
reading only its top level. **Include / exclude folders** then narrow that
walk: they are globs matched against a subfolder's path below the chosen
folder (`2023/q1`) or against its own name (`q1`), include keeps only the
folders that match, and exclude drops a folder together with everything
under it. `*` crosses `/`, so `2023*` covers everything below `2023`. A file
pattern containing a `/` is matched against the file's path below the folder
instead of its name, e.g. `2023/*.csv`.

**Add folder column** records which subfolder each row came from — `.` for
the folder itself, otherwise a relative path like `2023/q1`.

**Max rows per file** keeps the first N rows of each file, so reading a
folder gives a slice of every file rather than all of the first one.

**Engine**: *polars* reads with a Rust parser and hands back a pandas frame;
pandas' own *c* parser is already fast and also releases the GIL, so both
overlap properly across files. *pyarrow* is fastest per file but honours
fewer of the options below. polars refuses by name anything it cannot apply
rather than quietly ignoring it. A file that one of these two would get wrong
is read with *c*, and the log says why.
"""
NODE = {
    "label": "Read CSV (Folder)",
    "category": "IO",
    "version": "1.1",
    "inputs": [("path_input", "string", {"optional": True})],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "path", "type": "folder_open", "label": "Folder", "default": "",
     "placeholder": "folder holding the CSV files"},
    {"name": "sep", "type": "string", "label": "Separator", "default": ",",
     "placeholder": ", ; \\t or auto"},
    {"name": "recursive", "type": "bool", "label": "Search subfolders",
     "default": False},
    {"name": "include_pattern", "type": "string", "label": "Include patterns",
     "default": "", "placeholder": "globs, e.g. sales_*.csv, *2023*"},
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
    {"name": "encoding", "type": "string", "label": "Encoding", "default": "",
     "placeholder": "auto (utf-8)"},
    {"name": "columns", "type": "string", "label": "Columns",
     "default": "", "placeholder": "empty = all columns"},
    {"name": "index_col", "type": "string", "label": "Index column",
     "default": "", "placeholder": "name or 0-based position"},
    {"name": "skiprows", "type": "int", "label": "Skip rows at start",
     "default": 0, "min": 0},
    {"name": "nrows", "type": "int", "label": "Max rows per file (0 = all)",
     "default": 0, "min": 0},
    {"name": "decimal", "type": "string", "label": "Decimal mark", "default": "."},
    {"name": "thousands", "type": "string", "label": "Thousands mark",
     "default": "", "placeholder": "none"},
    {"name": "quotechar", "type": "string", "label": "Quote char", "default": '"'},
    {"name": "comment", "type": "string", "label": "Comment char",
     "default": "", "placeholder": "e.g. # — rest of line is ignored"},
    {"name": "na_values", "type": "string", "label": "Extra missing values",
     "default": "", "placeholder": "comma separated, e.g. -, n/a, ?"},
    {"name": "parse_dates", "type": "string", "label": "Parse dates",
     "default": "", "placeholder": "comma separated columns"},
    {"name": "skip_blank_lines", "type": "bool", "label": "Skip blank lines",
     "default": True},
    {"name": "on_bad_lines", "type": "choice", "label": "On bad lines",
     "options": ["error", "warn", "skip"], "default": "error"},
    {"name": "engine", "type": "choice", "label": "Engine",
     "options": ["auto", "polars", "c", "python", "pyarrow"], "default": "auto"},
    {"name": "parallel_files", "type": "int", "label": "Parallel file reads (0 = auto)",
     "default": 0, "min": 0, "max": 32},
    {"name": "dtypes", "type": "text", "label": "Column types",
     "default": "", "placeholder": "id = int64\nname = string"},
]

EXTENSIONS = (".csv", ".tsv", ".txt", ".psv")


def run(ctx, path_input=None):
    from flograph import folders, readers

    p = ctx.params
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

    settings = readers.csv_settings(p, p.get("sep"), p.get("engine", "auto"))
    engine = settings["engine"]
    nrows = int(p.get("nrows", 0) or 0)

    def read_one(ctx, path, as_text=()):
        types = {**settings["types"], **{str(c): "str" for c in as_text}}
        return readers.read_csv(ctx, path, **{**settings, "types": types})

    workers = folders.worker_count(p.get("parallel_files", 0), engine, len(files))
    ctx.log(f"{len(files)} file(s), {engine} engine"
            + (f", {workers} at a time" if workers > 1 else "")
            + (" (subfolders included)" if recursive else ""))

    frames = [folders.cap_rows(frame, nrows) for _, frame
              in readers.each_file(ctx, files, read_one, workers)]
    table = readers.stack(
        ctx, frames, folders.names(files),
        added=folders.origins(files, folder, p.get("add_folder_column", False),
                              p.get("add_source_file", False)),
        again=lambda n, columns: read_one(readers.Notes(), files[n], columns),
        parse_dates=p.get("parse_dates"), index=p.get("index_col"))
    ctx.progress(1.0)

    ctx.log(f"loaded {len(table)} rows x {len(table.columns)} columns "
            f"from {len(files)} file(s) via {engine}")
    return table
