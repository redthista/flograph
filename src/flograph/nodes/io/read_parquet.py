"""Read Parquet

Load a Parquet file into a DataFrame. Needs one of the two engines pandas
supports, pyarrow or fastparquet — both come with the 'parquet' extra, and
either can be installed from Tools > Manage Packages. **Engine** picks
between them; **auto** prefers pyarrow and falls back to fastparquet.
Install one into a running app and flograph must be restarted before the
node can use it.

Row filters push down to the reader so filtered row groups are never
loaded: one `column op value` per line (ops: == != < <= > >= in
not in; `in` takes a comma-separated list), combined with AND. A value is
compared as what its column holds: numbers as numbers, dates as dates, and
in a column of text as text, so `code == 00123` finds the code 00123. Lines
starting with # are ignored.

A column is found by how its heading reads, so spaces round it don't matter.
In **Columns**, put a heading that has a comma in it in quotes.

**Max rows** keeps the first N rows, for building a flow against a slice of
something large. It trims after the read rather than during it — pandas'
Parquet reader takes no row limit — so it bounds what the rest of the flow
carries, not the read. Columns and Row filters are the ones that make the
read itself cheaper.
"""
NODE = {
    "label": "Read Parquet",
    "category": "IO",
    "version": "1.1",
    "inputs": [],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "path", "type": "file_open", "label": "Parquet file", "default": ""},
    {"name": "columns", "type": "columns", "label": "Columns",
     "default": "", "placeholder": "empty = all columns"},
    {"name": "filters", "type": "text", "label": "Row filters",
     "default": "", "placeholder": "region == north\nunits >= 10"},
    {"name": "engine", "type": "choice", "label": "Engine",
     "options": ["auto", "pyarrow", "fastparquet"], "default": "auto"},
    {"name": "dtype_backend", "type": "choice", "label": "Dtype backend",
     "options": ["default", "numpy_nullable", "pyarrow"], "default": "default"},
    {"name": "nrows", "type": "int", "label": "Max rows (0 = all)",
     "default": 0, "min": 0},
]


def run(ctx):
    from flograph import readers
    from flograph.packages import parquet_problem

    p = ctx.params
    problem = parquet_problem(p.get("engine", "auto"))
    if problem:
        raise RuntimeError(problem)

    path = p["path"]
    if not path:
        raise ValueError("no file selected — set 'Parquet file' in the node's properties")

    table = readers.read_parquet(
        ctx, path, columns=p.get("columns") or "",
        filters=readers.row_filters(p.get("filters")),
        engine=p.get("engine", "auto"),
        dtype_backend=p.get("dtype_backend", "default"))
    nrows = int(p.get("nrows", 0) or 0)
    if nrows and len(table) > nrows:
        # Trimmed after reading, not while: pandas' Parquet reader has no
        # row limit to push down, so this bounds what the rest of the flow
        # carries rather than what the read itself costs. Row filters and
        # Columns above *do* push down — reach for those first on a file
        # too big to read at all.
        table = table.head(nrows).copy()
        ctx.log(f"trimmed to the first {nrows} rows")
    ctx.log(f"loaded {len(table)} rows x {len(table.columns)} columns")
    return table
