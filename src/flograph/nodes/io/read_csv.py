"""Read CSV

Load a CSV file into a DataFrame. Compressed files (.gz, .zip, .bz2,
.xz, .zst) are decompressed automatically.

Separator accepts \\t for tab and 'auto' to sniff the delimiter. One of
several characters, such as ||, is searched for as a pattern, and quotes round
a value then stay in the value.
Column types take one `column = dtype` per line (e.g. `id = int64`,
`name = string`, `flag = boolean`); lines starting with # are ignored. They
are applied while reading, so a code read as `string` keeps its leading zeros.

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
"""
NODE = {
    "label": "Read CSV",
    "category": "IO",
    "version": "1.1",
    "inputs": [],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "path", "type": "file_open", "label": "CSV file", "default": ""},
    {"name": "sep", "type": "string", "label": "Separator", "default": ",",
     "placeholder": ", ; \\t or auto"},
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
    {"name": "nrows", "type": "int", "label": "Max rows (0 = all)",
     "default": 0, "min": 0},
    {"name": "decimal", "type": "string", "label": "Decimal mark",
     "default": "."},
    {"name": "thousands", "type": "string", "label": "Thousands mark",
     "default": "", "placeholder": "none"},
    {"name": "quotechar", "type": "string", "label": "Quote char",
     "default": '"'},
    {"name": "comment", "type": "string", "label": "Comment char",
     "default": "", "placeholder": "e.g. # — rest of line is ignored"},
    {"name": "na_values", "type": "string", "label": "Extra missing values",
     "default": "", "placeholder": "comma separated, e.g. -, n/a, ?"},
    {"name": "parse_dates", "type": "string", "label": "Parse dates",
     "default": "", "placeholder": "comma separated columns"},
    {"name": "dtypes", "type": "text", "label": "Column types",
     "default": "", "placeholder": "id = int64\nname = string"},
    {"name": "skip_blank_lines", "type": "bool", "label": "Skip blank lines",
     "default": True},
    {"name": "on_bad_lines", "type": "choice", "label": "On bad lines",
     "options": ["error", "warn", "skip"], "default": "error"},
    {"name": "engine", "type": "choice", "label": "Parser engine",
     "options": ["auto", "c", "python", "pyarrow"], "default": "auto"},
]



def run(ctx):
    from flograph import readers

    p = ctx.params
    path = p["path"]
    if not path:
        raise ValueError("no file selected — set 'CSV file' in the node's properties")

    table = readers.read_csv(ctx, path, **readers.csv_settings(
        p, p.get("sep"), p.get("engine", "auto")))
    table = readers.dates(ctx, table, p.get("parse_dates"))
    table = readers.set_index(ctx, table, p.get("index_col"), numbered=True)
    ctx.log(f"loaded {len(table)} rows x {len(table.columns)} columns")
    return table
