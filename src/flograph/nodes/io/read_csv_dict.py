"""Read CSV (Folder → Dict)

Load every CSV in a folder and hand back a **dictionary** of
`file name -> DataFrame`, one entry per file, instead of stacking them into
one table. Reach for this when the files are not one thing sliced up — a
folder holding `customers.csv`, `orders.csv` and `products.csv` has three
schemas and no sensible concatenation — or when a later step needs to know
which file it is looking at while it works.

If the files *are* one table split across months or regions, use **Read CSV
(Folder)** instead: it stacks them and can add a source-file column.

The dictionary comes out of the **tables** port, which carries an object
rather than a table, so it does not plug into Show Table or the transform
nodes. Its consumer is a **Python Script** node, where the dict arrives as an
ordinary `dict` and `for name, df in tables.items():` does the rest. Entries
are in file-name order, and an empty folder is an error rather than an empty
dict.

**Dictionary key** chooses what the keys are: the file name (`sales.csv`),
the name with its extension dropped (`sales` — handy when the key is about to
become a sheet name or a label), or the full path. Names are unique within a
folder; stems can collide (`sales.csv` and `sales.tsv`) and that is reported
rather than letting one file quietly overwrite the other.

Everything else works as it does in Read CSV (Folder): compressed files
(.gz, .zip, .bz2, .xz, .zst) count as CSVs, separator accepts \\t for tab and
'auto' to sniff per file, include/exclude are comma-separated globs matched
against file names, and column types take one `column = dtype` per line.
**Max rows per file** caps each file separately, since here each file is its
own frame. A `.tsv` file is read with tabs while the separator is a comma.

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
not as a column: they are the index. The step says so when the headings may
stand above the wrong columns.

Connect a string to **path_input** to supply the folder at run time — a
non-empty value there wins over the *Folder* parameter.

**Engine**: *polars* reads with a Rust parser and hands back a pandas frame;
pandas' own *c* parser is already fast and also releases the GIL, so both
overlap properly across files. *pyarrow* is fastest per file but honours
fewer of the options below. polars refuses by name anything it cannot apply
rather than quietly ignoring it.
"""
NODE = {
    "label": "Read CSV (Folder → Dict)",
    "category": "IO",
    "version": "1.1",
    "inputs": [("path_input", "string", {"optional": True})],
    "outputs": [("tables", "object")],
}
PARAMS = [
    {"name": "path", "type": "folder_open", "label": "Folder", "default": "",
     "placeholder": "folder holding the CSV files"},
    {"name": "key", "type": "choice", "label": "Dictionary key",
     "options": ["file name", "name without extension", "full path"],
     "default": "file name"},
    {"name": "sep", "type": "string", "label": "Separator", "default": ",",
     "placeholder": ", ; \\t or auto"},
    {"name": "include_pattern", "type": "string", "label": "Include patterns",
     "default": "", "placeholder": "globs, e.g. sales_*.csv, *2023*"},
    {"name": "exclude_pattern", "type": "string", "label": "Exclude patterns",
     "default": "", "placeholder": "globs, e.g. *draft*, *tmp*"},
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


def _keys(files, style):
    """The dictionary key for each file, in file order.

    A folder listing cannot repeat a file name, but dropping the extension
    can make two of them the same — and a dict would keep whichever was read
    last, losing a whole file without a word. So the collision is named.
    """
    import os

    if style == "full path":
        return [os.path.abspath(path) for path in files]
    names = [os.path.basename(path) for path in files]
    if style != "name without extension":
        return names

    stems, seen = [], {}
    for name in names:
        stem = os.path.splitext(name)[0]
        seen.setdefault(stem, []).append(name)
        stems.append(stem)
    clashes = {stem: got for stem, got in seen.items() if len(got) > 1}
    if clashes:
        detail = "; ".join(f"{stem!r} <- {', '.join(got)}"
                           for stem, got in sorted(clashes.items()))
        raise ValueError(
            f"dropping the extension makes these files share a key: {detail} "
            f"— set 'Dictionary key' to 'file name', or exclude one of them")
    return stems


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
    files = folders.discover(folder, EXTENSIONS, include, exclude)
    folders.require_files(files, folder, EXTENSIONS,
                          bool(folders.patterns(include) or folders.patterns(exclude)))
    # Before a byte is read, so a key clash costs nothing to find out about.
    keys = _keys(files, p.get("key", "file name"))

    settings = readers.csv_settings(p, p.get("sep"), p.get("engine", "auto"))
    engine = settings["engine"]

    def read_one(ctx, path):
        table = readers.read_csv(ctx, path, **settings)
        table = readers.dates(ctx, table, p.get("parse_dates"))
        return readers.set_index(ctx, table, p.get("index_col"),
                                 numbered=True)

    workers = folders.worker_count(p.get("parallel_files", 0), engine, len(files))
    ctx.log(f"{len(files)} file(s), {engine} engine"
            + (f", {workers} at a time" if workers > 1 else ""))

    tables, rows = {}, 0
    reads = readers.each_file(ctx, files, read_one, workers)
    for (_, frame), key in zip(reads, keys):
        tables[key] = frame
        rows += len(frame)
    ctx.progress(1.0)

    ctx.log(f"loaded {len(tables)} table(s), {rows} rows in total, via {engine}")
    # Named, not bare. A single output normally takes a bare return, but the
    # value here *is* a dict, and a bare dict whose keys happen to match the
    # port names is read as the port mapping instead — one file called
    # tables.csv, keyed by stem, and the node would quietly emit that one
    # frame rather than the dictionary. The named form is never ambiguous.
    return {"tables": tables}
