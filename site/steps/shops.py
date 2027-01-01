NODE = {"label": "Shops", "category": "Transform", "version": "1.0",
        "inputs": [("table", "dataframe")],
        "outputs": [("table", "dataframe")]}
PARAMS = [{"name": "ticked", "type": "text", "label": "Ticked",
           "default": "Harbour\nOld Town\nStation\nUniversity"}]


def run(ctx, table):
    ticked = ctx.params["ticked"].splitlines()
    return {"table": table[table["shop"].isin(ticked)]}
