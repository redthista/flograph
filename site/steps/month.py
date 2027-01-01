NODE = {"label": "By month", "category": "Transform", "version": "1.0",
        "inputs": [("table", "dataframe")],
        "outputs": [("table", "dataframe")]}


def run(ctx, table):
    groups = table.groupby(["shop", "month"], as_index=False)
    return {"table": groups["revenue"].sum()}
