NODE = {"label": "Orders", "category": "IO", "version": "1.0",
        "inputs": [], "outputs": [("table", "dataframe")]}
PARAMS = [{"name": "path", "type": "file_open", "label": "CSV file",
           "default": ""}]


def run(ctx):
    import pandas as pd
    table = pd.read_csv(ctx.params["path"], parse_dates=["month"])
    ctx.log(f"{len(table)} rows")
    return {"table": table}
