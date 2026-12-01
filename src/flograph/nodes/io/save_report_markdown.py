"""Save Report Markdown

Save one of the project's report pages as its Markdown — the text in the
page's **Markdown** tab, exactly as written — to a text file whenever this
node runs. Nothing is drawn: an embed stays the `![[Sales Chart]]` it is
in the page, and front matter and `apponly::` lines are kept. For the drawn
page, as HTML or PDF, use **Save Report**.

**Report** picks the page. The node saves again whenever the page's text
changes, and runs after everything the page embeds, so a run that saves
this and the report together saves both from one version of the page. A
chart that fails does not stop it: the text is the same either way.

**Save to** may hold these, filled in when the node runs:

    {page}       the page's title
    {date}       today, as 2026-09-24
    {time}       the time, as 14-05-09
    {datetime}   both

so `reports/{page} {date}.md` keeps one file a day. `${name}` flow
variables work here too. Leave off the extension and `.md` is added; give
it `.txt` (or anything else) and that is kept.

**If the file exists**: Overwrite it, Add a number (`report (2).md`), or
Fail.

**Outputs.** `path` is the file written; `markdown` is the page's text.

The page is read from the flograph window, so a headless run (`flograph
run`) cannot save one; the node fails there and says so.
"""
NODE = {
    "label": "Save Report Markdown",
    "category": "IO",
    "version": "1.0",
    "reads_report": "page",
    "inputs": [],
    "outputs": [("path", "string"), ("markdown", "string")],
}
PARAMS = [
    {"name": "page", "type": "page_ref", "label": "Report", "default": "",
     "ref_kind": "report"},
    {"name": "path", "type": "file_save", "label": "Save to", "default": "",
     "placeholder": "e.g. reports/{page} {date}.md"},
    {"name": "if_exists", "type": "choice", "label": "If the file exists",
     "options": ["Overwrite", "Add a number", "Fail"],
     "default": "Overwrite"},
    {"name": "create_dirs", "type": "bool", "label": "Create folders",
     "default": True},
    # The text does not change when an embed fails, so a failure upstream
    # must not take this node down with it (core.reportlinks.saves_anyway).
    {"name": "if_errors", "type": "choice", "label": "If the report has errors",
     "options": ["Save anyway"], "default": "Save anyway", "hidden": True},
]


def run(ctx):
    from flograph.engine.report_export import export

    p = ctx.params
    result = export(ctx, p.get("page") or "", "Markdown", p.get("path") or "",
                    p.get("if_exists") or "Overwrite",
                    bool(p.get("create_dirs")), False, True)
    ctx.log(f"saved {result.path}")
    return {"path": result.path, "markdown": result.markdown}
