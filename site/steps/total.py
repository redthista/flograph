NODE = {"label": "Revenue", "category": "Viz", "version": "1.0",
        "inputs": [("table", "dataframe")],
        "outputs": [("total", "number")]}


def run(ctx, table):
    return {"total": int(table["revenue"].sum())}
