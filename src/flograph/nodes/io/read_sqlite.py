"""Read SQLite

Load rows from a SQLite database file as a DataFrame — either a whole
table or the result of a SQL query (stdlib sqlite3 — no server needed).

In table mode a blank table name fails with the list of tables in the
database. Column types take one `column = dtype` per line; lines
starting with # are ignored.

**Parse dates** reads the columns you name in the flow's date order, the whole
column one way. Whole numbers like 20261005 are the days they spell, and other
numbers are seconds since 1970. A cell that is no date is left blank, and a
date that can't be in that order stops the step.

**Max rows** keeps the first N, for building a flow against a slice of
something large. In table mode it becomes a `LIMIT` and the rest is never
fetched; in query mode the SQL is yours, so the rows are trimmed after it
runs — put a `LIMIT` in the query itself to make the query cheaper too.
"""
NODE = {
    "label": "Read SQLite",
    "category": "IO",
    "version": "1.1",
    "inputs": [],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "path", "type": "file_open", "label": "Database file", "default": ""},
    {"name": "source", "type": "choice", "label": "Read from",
     "options": ["query", "table"], "default": "query"},
    {"name": "query", "type": "text", "label": "SQL query",
     "default": "", "placeholder": "SELECT * FROM my_table"},
    {"name": "table", "type": "string", "label": "Table (table mode)",
     "default": "", "placeholder": "table name"},
    {"name": "index_col", "type": "string", "label": "Index column",
     "default": "", "placeholder": "column name"},
    {"name": "parse_dates", "type": "string", "label": "Parse dates",
     "default": "", "placeholder": "comma separated columns"},
    {"name": "dtypes", "type": "text", "label": "Column types",
     "default": "", "placeholder": "id = int64\nname = string"},
    {"name": "nrows", "type": "int", "label": "Max rows (0 = all)",
     "default": 0, "min": 0},
]


def run(ctx):
    import sqlite3

    from flograph import readers

    p = ctx.params
    path = p["path"]
    if not path:
        raise ValueError("no database selected — set 'Database file' in the node's properties")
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
            query = (p.get("query") or "").strip()
            if not query:
                raise ValueError("no SQL query given")

        cursor = conn.execute(query)
        if cursor.description is None:
            raise ValueError("this SQL gives no table back — start it with "
                             "SELECT")
        table = readers.from_rows(cursor.fetchall(),
                                  [column[0] for column in cursor.description])
    if nrows and len(table) > nrows:
        # Query mode: the SQL is the user's, and wrapping somebody else's
        # statement in a subquery to bolt a LIMIT on breaks as soon as it is
        # anything but a plain SELECT. Trim after instead, and say so — add
        # your own LIMIT to make the query itself cheaper.
        table = table.head(nrows).copy()
        ctx.log(f"trimmed to the first {nrows} rows")
    table = readers.set_types(ctx, table, readers.column_types(p.get("dtypes")))
    table = readers.dates(ctx, table, p.get("parse_dates"), since_1970=True)
    table = readers.set_index(ctx, table, p.get("index_col"))
    ctx.log(f"loaded {len(table)} rows x {len(table.columns)} columns")
    return table
