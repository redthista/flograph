"""Model Evaluation

How good are the predictions? Compare what actually happened with what the
model said.

Wire one table holding both — Predict's **table** on your test rows is
exactly that — and name the **Actual column** and **Predicted column**. Or
wire the two as series into **actual** and **predicted**.

*Regression* reports MAE (the typical miss), RMSE (the typical miss, with
big misses counting extra), MSE and R² (1 is perfect, 0 is no better than
guessing the average); the figure plots predicted against actual, where a
perfect model sits on the diagonal. *Classification* reports accuracy and
precision / recall / F1 averaged over the classes (**Average**: *macro*
counts every class the same, *weighted* by how common it is), and the
figure is the confusion matrix — **counts** is the same as a table, actual
classes down the side, predictions across. **Normalize** shows each row as
shares of that actual class, which makes a weak class stand out.

*auto* reads the actual values: text or true/false is classification. If one
side holds numbers and the other holds them as text, the step stops, and
offers to put Convert Types in front.
"""
NODE = {
    "label": "Model Evaluation",
    "category": "ML",
    "version": "1.1",
    # an interactive Plotly chart: hover a point or a cell for its numbers
    "card": "webview",
    "inputs": [("table", "dataframe", {"optional": True,
                                       "suggest": ["flograph.ml.predict"]}),
               ("actual", "any", {"optional": True}),
               ("predicted", "any", {"optional": True})],
    # the figure first: a card draws its node's first output
    "outputs": [("figure", "object"), ("metrics", "dataframe"),
                ("counts", "dataframe")],
}
PARAMS = [
    {"name": "actual_column", "type": "columns", "label": "Actual column",
     "default": "", "multi": False},
    {"name": "predicted_column", "type": "columns", "label": "Predicted column",
     "default": "prediction", "multi": False},
    {"name": "task", "type": "choice", "label": "Task",
     "options": ["auto", "regression", "classification"], "default": "auto"},
    {"name": "multi_class", "type": "choice", "label": "Average",
     "options": ["macro", "weighted"], "default": "macro"},
    {"name": "normalize", "type": "bool", "label": "Normalize", "default": False},
    {"name": "width", "type": "int", "label": "Width",
     "default": 420, "min": 260, "max": 4000, "cosmetic": True},
    {"name": "height", "type": "int", "label": "Height",
     "default": 380, "min": 200, "max": 4000, "cosmetic": True},
    {"name": "scale", "type": "int", "label": "Scale %",
     "default": 100, "min": 25, "max": 400, "cosmetic": True},
]


def _as_series(value, what):
    import pandas as pd

    if isinstance(value, pd.DataFrame):
        if value.shape[1] != 1:
            raise ValueError(f"'{what}' got a table with {value.shape[1]} "
                             "columns — wire one column, or use 'table'")
        return value.iloc[:, 0]
    if isinstance(value, pd.Series):
        return value
    return pd.Series(list(value))


def _numbers(ctx, cells, column, port, both_text):
    """One side of a regression. Digits held as text are read only when both
    sides hold them so; else one side was converted and the other forgotten."""
    from flograph.core.amounts import NotNumbers, amounts, look

    try:
        return amounts(cells, column, "fit", ctx,
                       plain=both_text and look(cells).kind == "plain")
    except NotNumbers as exc:
        exc.fix = {**exc.fix, "port": port} if exc.fix and port else None
        exc.reword(lambda said: f"{said} Or set Task to classification to "
                   f"compare the two as labels.")
        raise


def _labels(cells, other):
    """One side of a classification, written the way the other side has it:
    1 and 1.0 are one label, and so are true and 1 beside numbers."""
    import pandas as pd
    from pandas.api.types import infer_dtype

    from flograph.core.amounts import is_number

    numbers = [is_number(s) for s in (cells, other)]
    truth = [infer_dtype(s, skipna=True) == "boolean" for s in (cells, other)]
    if cells.dtype == other.dtype or not any(numbers) or all(truth):
        return cells
    if all(numbers):
        cells = pd.to_numeric(cells) + 0
    return cells.astype("object").map(str, na_action="ignore").str.replace(
        r"^(-?\d+)\.0+$", r"\1", regex=True)


def run(ctx, table=None, actual=None, predicted=None):
    import pandas as pd
    from pandas.api.types import infer_dtype

    from flograph.core import mlkit
    from flograph.core.amounts import is_number, look
    from flograph.core.headings import find

    p = ctx.params
    port_a = port_b = "table"
    if actual is not None and predicted is not None:
        # Convert Types can only go in front of a table.
        (a, port_a), (b, port_b) = (
            (value.columns[0], port) if isinstance(value, pd.DataFrame)
            and value.shape[1] == 1 else (port, None)
            for port, value in (("actual", actual), ("predicted", predicted)))
        y = _as_series(actual, "actual").reset_index(drop=True)
        yhat = _as_series(predicted, "predicted").reset_index(drop=True)
        if len(y) != len(yhat):
            raise ValueError(f"actual has {len(y)} values, predicted "
                             f"{len(yhat)} — they must line up")
    elif table is not None:
        a, b = str(p["actual_column"]), str(p["predicted_column"])
        if not a.strip() or not b.strip():
            raise ValueError("set 'Actual column' and 'Predicted column'")
        a, b = find(table, a), find(table, b)
        y, yhat = table[a], table[b]
    else:
        raise ValueError("wire a table with both columns, or both 'actual' "
                         "and 'predicted'")

    if not len(y):
        ctx.log("no rows to compare")
        return {"metrics": mlkit.metrics_frame({}),
                "figure": mlkit.scatter_figure([], title="No rows"),
                "counts": pd.DataFrame(columns=["actual"])}

    numbers = [is_number(s) and infer_dtype(s, skipna=True) != "boolean"
               for s in (y, yhat)]
    amounts_as_text = [look(s).kind in ("plain", "marked", "mixed")
                       for s in (y, yhat)]
    task = p["task"]
    if task == "auto":
        task = ("regression" if numbers[0] or
                (numbers[1] and amounts_as_text[0]) else "classification")
        if all(amounts_as_text):
            ctx.log(f"'{a}' and '{b}' are text, so they are compared as "
                    f"labels. To compare amounts, turn both into numbers "
                    f"first with Convert Types.")
    if task == "regression":
        y, yhat = (_numbers(ctx, s, column, port, not any(numbers))
                   for s, column, port in ((y, a, port_a), (yhat, b, port_b)))
    else:
        y, yhat = _labels(y, yhat), _labels(yhat, y)

    both = y.notna().to_numpy() & yhat.notna().to_numpy()
    y, yhat = y[both], yhat[both]
    if not len(y):
        raise ValueError("no rows with both an actual and a predicted value")
    scores = mlkit.metrics(task, y, yhat, p["multi_class"])

    if task == "classification":
        labels, counts = mlkit.confusion(y, yhat)
        shown = counts.div(counts.sum(axis=1).replace(0, 1), axis=0) \
            if p["normalize"] else counts
        fig = mlkit.heatmap(shown.to_numpy(), labels, labels,
                            colorscale="Blues", zmin=0,
                            fmt=".2f" if p["normalize"] else ".0f",
                            title="Confusion matrix", xlabel="predicted",
                            ylabel="actual")
        table_out = shown.reset_index()
        table_out.columns = ["actual"] + [str(c) for c in labels]
    else:
        lo = float(min(y.min(), yhat.min()))
        hi = float(max(y.max(), yhat.max()))
        fig = mlkit.scatter_figure(
            [dict(x=y.astype(float).tolist(), y=yhat.astype(float).tolist(),
                  name="rows", marker=dict(size=7, opacity=0.75),
                  hovertemplate="actual %{x:.4g}<br>predicted %{y:.4g}"
                                "<extra></extra>")],
            title=f"Predicted vs actual (R² {scores['R2']:.3f})",
            xlabel="actual", ylabel="predicted", diagonal=(lo, hi))
        table_out = pd.DataFrame(columns=["actual"])

    ctx.log(f"{task} over {len(y)} rows: "
            + ", ".join(f"{k} {v:.3g}" for k, v in scores.items()))
    return {"metrics": mlkit.metrics_frame(scores), "figure": fig,
            "counts": table_out}
