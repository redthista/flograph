"""Read JSON

Load a JSON file into a DataFrame. 'records' expects a list of objects;
'lines' one JSON object per line (JSONL); 'columns' a mapping of
column -> {row -> value}.

Flatten nested objects expands nested dicts into dotted columns
(json_normalize) — records and lines layouts only. Column types take
one `column = dtype` per line; lines starting with # are ignored. They are
applied to what is written in the file, so the text "007" read as `string`
stays 007.

**Detect date columns** looks at the columns called `date`, `datetime` or
`modified`, or with a name that ends in `_at` or `_time` or starts with
`timestamp`. One in which every value is a date comes in as dates, read in the
flow's date order; any other stays as it is in the file. Numbers as large as
those of a clock are read as seconds, milliseconds, microseconds or
nanoseconds since 1970, and the log says which.
"""
NODE = {
    "label": "Read JSON",
    "category": "IO",
    "version": "1.1",
    "inputs": [],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "path", "type": "file_open", "label": "JSON file", "default": ""},
    {"name": "layout", "type": "choice", "label": "Layout",
     "options": ["records", "lines", "columns", "index", "table"],
     "default": "records"},
    {"name": "encoding", "type": "string", "label": "Encoding", "default": "",
     "placeholder": "auto (utf-8)"},
    {"name": "flatten", "type": "bool", "label": "Flatten nested objects",
     "default": False},
    {"name": "flatten_sep", "type": "string", "label": "Flatten separator",
     "default": "."},
    {"name": "nrows", "type": "int", "label": "Max rows (0 = all, lines only)",
     "default": 0, "min": 0},
    {"name": "convert_dates", "type": "bool", "label": "Detect date columns",
     "default": True},
    {"name": "dtypes", "type": "text", "label": "Column types",
     "default": "", "placeholder": "id = int64\nname = string"},
]



def run(ctx):
    from flograph import readers

    p = ctx.params
    path = p["path"]
    if not path:
        raise ValueError("no file selected — set 'JSON file' in the node's properties")

    table = readers.read_json(
        ctx, path, layout=p.get("layout", "records"),
        encoding=(p.get("encoding") or "").strip(),
        flatten=p.get("flatten", False), sep=p.get("flatten_sep") or ".",
        nrows=int(p.get("nrows", 0) or 0),
        detect_dates=p.get("convert_dates", True),
        types=readers.column_types(p.get("dtypes")))
    ctx.log(f"loaded {len(table)} rows x {len(table.columns)} columns")
    return table
