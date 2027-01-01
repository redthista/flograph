NODE = {"label": "Revenue by month", "category": "Viz", "version": "1.0",
        "inputs": [("table", "dataframe")],
        "outputs": [("figure", "figure")]}


def run(ctx, table):
    import plotly.express as px
    return {"figure": px.line(table, x="month", y="revenue", color="shop")}
