"""Read Excel

Load a sheet from an Excel workbook (.xlsx, .xls, .xlsb, .ods) into a
DataFrame. **Engine** auto reads with calamine where it is installed, and
otherwise with openpyxl; both give the same table.

Sheet takes a name, a 0-based index, or * to load every sheet stacked
into one table with a leading `sheet` column. The sheets' columns are lined
up by heading, and the log says which sheets lack one. Columns takes names or
Excel letter ranges (e.g. `A:C,F`). Column types take one
`column = dtype` per line; lines starting with # are ignored.

**Parse dates** reads the columns you name in the flow's date order, the whole
column one way; cells that are dates in the workbook stay as they are. A cell
that is no date is left blank, and a date that can't be in that order stops
the step. **Columns**, **Parse dates** and **Index column** find a heading by
how it reads, so spaces round it don't matter, and nor does it whether 2025 is
a number or text. Put a heading that has a comma in it in quotes:
`region, "Net, GBP"`.

A code that is a number in some cells and the same digits as text in others is
text in all of them, so that 4000 is one code.
"""
NODE = {
    "label": "Read Excel",
    "category": "IO",
    "version": "1.1",
    "inputs": [],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "path", "type": "file_open", "label": "Excel file", "default": ""},
    {"name": "sheet_name", "type": "string", "label": "Sheet",
     "default": "0", "placeholder": "name, 0-based index, or * for all"},
    {"name": "header", "type": "bool", "label": "First row is header",
     "default": True},
    {"name": "skiprows", "type": "int", "label": "Skip rows at start",
     "default": 0, "min": 0},
    {"name": "nrows", "type": "int", "label": "Max rows (0 = all)",
     "default": 0, "min": 0},
    {"name": "columns", "type": "string", "label": "Columns",
     "default": "", "placeholder": "names or ranges like A:C,F; empty = all"},
    {"name": "index_col", "type": "string", "label": "Index column",
     "default": "", "placeholder": "name or 0-based position"},
    {"name": "na_values", "type": "string", "label": "Extra missing values",
     "default": "", "placeholder": "comma separated, e.g. -, n/a, ?"},
    {"name": "parse_dates", "type": "string", "label": "Parse dates",
     "default": "", "placeholder": "comma separated columns"},
    {"name": "dtypes", "type": "text", "label": "Column types",
     "default": "", "placeholder": "id = int64\nname = string"},
    {"name": "decimal", "type": "string", "label": "Decimal mark",
     "default": "."},
    {"name": "thousands", "type": "string", "label": "Thousands mark",
     "default": "", "placeholder": "none"},
    {"name": "engine", "type": "choice", "label": "Engine",
     "options": ["auto", "openpyxl", "calamine", "xlrd", "pyxlsb", "odf"],
     "default": "auto"},
]



def run(ctx):
    from flograph import readers

    p = ctx.params
    path = p["path"]
    if not path:
        raise ValueError("no file selected — set 'Excel file' in the node's properties")

    sheet = readers.sheet_of(p.get("sheet_name"))
    sheets = readers.read_excel(ctx, path, sheet=sheet, engine=p.get("engine"),
                                **readers.excel_settings(p))
    names, tables = zip(*sheets)
    many = sheet is None
    table = readers.stack(ctx, tables, [f"sheet {name}" for name in names],
                          added={"sheet": names} if many else None,
                          parse_dates=p.get("parse_dates"),
                          index=p.get("index_col"))
    ctx.log(f"loaded {len(table)} rows x {len(table.columns)} columns from "
            + (f"{len(names)} sheet(s): {', '.join(names)}" if many
               else f"sheet {str(sheet)!r}"))
    return table
