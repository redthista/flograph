"""Cross-Validation

A fairer score than one split: cut the rows into **Folds** parts, train on
all but one, score the one left out, and repeat until every part has been
the test once. The spread of the scores says how much luck was in any
single one.

Set the **Target**, **Feature columns**, **Task** and **Algorithm** just as
in Train Model — run two of these side by side with different algorithms to
choose between them before training the one you keep. Amounts held as text
need Convert Types in front.

**Score** picks what is measured (*auto* is R² for regression, accuracy for
classification). **scores** has one row per fold with every metric;
**summary** has the mean and spread of each. Classification folds keep each
class's share (stratified), so no fold misses a class.

Needs scikit-learn (Tools ▸ Manage Packages…).
"""
NODE = {
    "label": "Cross-Validation",
    "category": "ML",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [("scores", "dataframe"), ("summary", "dataframe")],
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
    {"name": "folds", "type": "int", "label": "Folds",
     "default": 5, "min": 2, "max": 50},
    {"name": "scoring", "type": "choice", "label": "Score",
     "options": ["auto", "R2", "RMSE", "MAE", "MSE", "accuracy", "precision",
                 "recall", "F1"], "default": "auto"},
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
    import pandas as pd

    from flograph.core import mlkit
    from flograph.core.headings import find

    p = ctx.params
    if not str(p["target_column"]).strip():
        raise ValueError("no target — set 'Target' to the column to predict")
    target = find(table, str(p["target_column"]))
    rows = table[table[target].notna()]
    columns, rows = _features(ctx, rows, p["feature_columns"], target)
    x = mlkit.matrix(rows, columns).to_numpy()
    y = _target(ctx, rows[target], target, p["task"])
    task = mlkit.resolve_task(p["task"], y)
    folds = int(p["folds"])
    if len(rows) < folds:
        raise ValueError(f"{len(rows)} rows can't make {folds} folds")

    scoring = p["scoring"]
    if scoring == "auto":
        scoring = "accuracy" if task == "classification" else "R2"
    expected = mlkit.metrics(task, [0, 1], [0, 1]).keys()
    if scoring not in expected:
        raise ValueError(f"{scoring!r} isn't a {task} score — pick one of: "
                         + ", ".join(expected))

    selection = mlkit.sklearn_module("sklearn.model_selection")
    if task == "classification":
        there = y.value_counts()        # a category has a 0 for each unused one
        smallest = int(there[there > 0].min())
        if smallest < folds:
            raise ValueError(f"the rarest class has {smallest} row(s) — "
                             f"fewer than {folds} folds; lower 'Folds'")
        splitter = selection.StratifiedKFold(folds, shuffle=True,
                                             random_state=int(p["seed"]))
    else:
        splitter = selection.KFold(folds, shuffle=True,
                                   random_state=int(p["seed"]))

    labels = y.to_numpy()
    records = []
    for i, (train, test) in enumerate(splitter.split(x, labels), 1):
        ctx.check_cancelled()
        model = mlkit.build_model(task, p["algorithm"], p["seed"], p["trees"])
        model.fit(x[train], labels[train])
        scores = mlkit.metrics(task, labels[test], model.predict(x[test]))
        records.append({"fold": i, "rows": len(test), **scores})
        ctx.progress(i / folds)

    per_fold = pd.DataFrame(records)
    metric_cols = [c for c in per_fold.columns if c not in ("fold", "rows")]
    summary = pd.DataFrame({
        "metric": metric_cols,
        "mean": [per_fold[c].mean() for c in metric_cols],
        "std": [per_fold[c].std(ddof=0) for c in metric_cols],
        "min": [per_fold[c].min() for c in metric_cols],
        "max": [per_fold[c].max() for c in metric_cols],
    })
    # the chosen score first, so it is the row a Card picks up
    summary = pd.concat([summary[summary.metric == scoring],
                         summary[summary.metric != scoring]],
                        ignore_index=True)
    ctx.log(f"{folds}-fold {p['algorithm']} {task}: {scoring} "
            f"{per_fold[scoring].mean():.3g} ± {per_fold[scoring].std(ddof=0):.3g}")
    return {"scores": per_fold, "summary": summary}
