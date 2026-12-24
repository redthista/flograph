"""Train Model

Teach a model to predict one column from the others, and hand the trained
model on as a value — wire **model** into Predict to use it on new rows.

Name the **Target** — the column to predict. **Feature columns** are what it
learns from; leave them empty to use every other number column. Text columns
have to be turned into numbers first (One-Hot Encode or Label Encode), and
gaps filled (Missing Values) — the node says so rather than guessing.
Amounts held as text need Convert Types in front.

**Task**: *regression* predicts a quantity (a price, a count); *classification*
predicts a class (churned or not, a product type). *auto* reads the target:
text or true/false is classification, numbers are regression.

**Algorithm**: *random forest* and *gradient boosting* are strong first
choices that need no scaling; *linear*, *ridge* and *lasso* (regression) and
*logistic* (classification) are simple and explainable, and do best on
scaled features. **Trees** sets how many trees the forest or boosting uses.

**metrics** scores the model on the rows it learned from — a flattering
number. For an honest one, train on a Train/Test Split's **train** rows and
score the **test** rows with Predict and Model Evaluation. **importances**
ranks the features by how much the model leans on them.

Needs scikit-learn (Tools ▸ Manage Packages…).
"""
NODE = {
    "label": "Train Model",
    "category": "ML",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("model", "object"), ("metrics", "dataframe"),
                ("importances", "dataframe")],
}
PARAMS = [
    {"name": "target_column", "type": "columns", "label": "Target",
     "default": "", "multi": False},
    {"name": "feature_columns", "type": "columns", "label": "Feature columns",
     "default": "", "placeholder": "empty = every other number column"},
    {"name": "task", "type": "choice", "label": "Task",
     "options": ["auto", "regression", "classification"], "default": "auto"},
    {"name": "algorithm", "type": "choice", "label": "Algorithm",
     "options": ["random forest", "gradient boosting", "linear", "ridge",
                 "lasso", "logistic"], "default": "random forest"},
    {"name": "trees", "type": "int", "label": "Trees",
     "default": 100, "min": 1, "max": 5000,
     "visible_when": {"algorithm": ["random forest", "gradient boosting"]}},
    {"name": "seed", "type": "int", "label": "Seed", "default": 0},
]


def _features(ctx, table, setting, target):
    """The number columns to go by, and the table with those as plain numbers.
    Amounts held as text stop here, with the fix."""
    from flograph.core.amounts import is_number, look, ready, value_columns
    from flograph.core.headings import find_all

    columns = find_all(table, setting, ctx)
    if target in columns:
        raise ValueError(f"'{target}' is the target — it can't also be a "
                         "feature")
    if not columns:
        once = table.loc[:, ~table.columns.duplicated(keep=False)]
        found = [c for c in value_columns(once, [target], ctx, flags=True)
                 if is_number(once[c])]
        # An object column of numbers was never taken by itself before. One
        # with blanks would stop a step that worked, so it is only named.
        left = [c for c in found if once[c].dtype == object
                and once[c].isna().any()]
        if left:
            ctx.log(f"Left out, as they have blanks: "
                    f"{', '.join(map(str, left))}. Name the columns to use "
                    f"them.")
        columns = [c for c in found if c not in left]
        if not columns and len(table):
            raise ValueError("no numeric feature columns — name them in "
                             "'Feature columns', or encode text columns first")
    words = [str(c) for c in columns if not is_number(table[c])
             and look(table[c]).kind in ("words", "numbers")]
    if words:
        raise ValueError(
            f"feature columns {words} aren't numbers — encode them first "
            "with One-Hot Encode or Label Encode")
    return columns, ready(table, columns, "fit", ctx=ctx)


def _target(ctx, y, name, task):
    """What to predict: numbers as numbers, however they are held. Text is a
    class for each different value, unless a quantity was asked for."""
    from pandas.api.types import infer_dtype

    from flograph.core.amounts import amounts, is_number, look

    if infer_dtype(y, skipna=True) == "boolean":
        return y.astype(bool) if y.dtype == object else y
    kind = look(y).kind
    if is_number(y) or task == "regression":
        return amounts(y, name, "fit", ctx, plain=kind == "plain")
    if task == "auto" and kind in ("plain", "marked") and y.astype(
            str).str.contains(r"\d[.,]\d").any():
        return amounts(y, name, "fit", ctx)         # 9.50 is no class
    if kind in ("plain", "marked", "mixed"):
        ctx.log(f"'{name}' is text, so every different value in it is a "
                f"class. To predict an amount, turn it into numbers first "
                f"with Convert Types.")
    return y


def run(ctx, table):
    from flograph.core import mlkit
    from flograph.core.headings import find, heading_text

    p = ctx.params
    if not str(p["target_column"]).strip():
        raise ValueError("no target — set 'Target' to the column to predict")
    target = find(table, str(p["target_column"]))
    rows = table[table[target].notna()]
    if len(rows) < 2:
        raise ValueError(f"'{target}' has fewer than two values to learn from")

    columns, rows = _features(ctx, rows, p["feature_columns"], target)
    x = mlkit.matrix(rows, columns)
    # The model keeps the headings, and takes them only as text.
    x.columns = columns = list(map(heading_text, columns))
    y = _target(ctx, rows[target], target, p["task"])
    task = mlkit.resolve_task(p["task"], y)
    model = mlkit.build_model(task, p["algorithm"], p["seed"], p["trees"])

    ctx.progress(0.1)
    model.fit(x, y)
    ctx.progress(0.9)
    scores = mlkit.metrics(task, y, model.predict(x))
    ctx.log(f"{p['algorithm']} {task} on {len(rows)} rows × "
            f"{len(columns)} feature(s); training "
            + ", ".join(f"{k} {v:.3g}" for k, v in scores.items()))
    return {"model": model,
            "metrics": mlkit.metrics_frame(scores),
            "importances": mlkit.importances(model, columns)}
