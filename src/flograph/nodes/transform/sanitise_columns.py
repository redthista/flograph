"""Sanitise Columns

Tidy the text in chosen columns in one pass, instead of a chain of String
Manipulation or Expression nodes. Tick the fixes you want: trim the ends,
collapse runs of whitespace, change case, strip non-printable characters,
remove URLs and email addresses, and turn blank cells into real missing values
(or fill missing ones with a value).

Leave *Columns* empty to clean every text column. Numbers, dates and other
non-text columns are left alone, and missing values stay missing unless you
fill them. Fixes run in the order listed; results replace the cell in place.
"""
NODE = {
    "label": "Sanitise Columns",
    "category": "Transform",
    "version": "1.2",
    "inputs": [("table", "dataframe")],
    "outputs": [("table", "dataframe")],
}
PARAMS = [
    {"name": "columns", "type": "columns", "label": "Columns", "default": "",
     "placeholder": "empty = every text column"},
    {"name": "case", "type": "choice", "label": "Case",
     "options": ["keep", "lower", "upper", "title", "capitalize"],
     "default": "keep"},
    {"name": "trim", "type": "bool", "label": "Trim ends", "default": True},
    {"name": "collapse", "type": "bool", "label": "Collapse whitespace to one space",
     "default": True},
    {"name": "nonprintable", "type": "bool",
     "label": "Strip non-printable characters", "default": True},
    {"name": "urls", "type": "bool", "label": "Remove URLs", "default": False},
    {"name": "emails", "type": "bool", "label": "Remove email addresses",
     "default": False},
    {"name": "blank_to_na", "type": "bool",
     "label": "Blank cells become missing", "default": True},
    {"name": "replace_na", "type": "string", "label": "Fill missing with",
     "default": "", "placeholder": "empty = leave missing"},
]

# The last three are the characters themselves, not escapes: pyarrow's regex
# engine writes them \x{200B} and Python's writes them \u200B, and which of
# the two runs depends on whether pyarrow is installed.
_NONPRINTABLE = (r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F"
                 "\u200B-\u200D\uFEFF]")
_URL = r"(?:https?://|www\.)\S+"
_EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"


def run(ctx, table):
    import pandas as pd

    from flograph.core.amounts import whole_text
    from flograph.core.headings import find_all

    p = ctx.params
    names = find_all(table, p["columns"], ctx, each=True)
    text = [at for at in range(table.shape[1])
            if pd.api.types.is_object_dtype(table.iloc[:, at])
            or pd.api.types.is_string_dtype(table.iloc[:, at])]
    # by place: a heading may be there twice
    places = table.columns.get_indexer_for(names).tolist() if names else text
    if len(table):
        if not places:
            raise ValueError("no text columns to clean")
        other = [table.columns[at] for at in places if at not in text]
        if other:
            raise ValueError(f"{str(other[0])!r} is not text, so there is "
                             f"nothing to clean in it. Take it out of Columns")

    result = table.copy(deep=False)
    for at in places:
        ctx.check_cancelled()
        if at not in text:
            continue
        s = whole_text(table.iloc[:, at])
        if p["nonprintable"]:
            s = s.str.replace(_NONPRINTABLE, "", regex=True)
        if p["urls"]:
            s = s.str.replace(_URL, "", regex=True)
        if p["emails"]:
            s = s.str.replace(_EMAIL, "", regex=True)
        if p["collapse"]:
            s = s.str.replace(r"\s+", " ", regex=True)
        if p["trim"] or p["urls"] or p["emails"]:
            s = s.str.strip()
        if p["case"] != "keep":
            s = getattr(s.str, p["case"])()
        if p["blank_to_na"]:
            s = s.mask(s.str.strip() == "", pd.NA)
        if p["replace_na"] != "":
            s = s.fillna(p["replace_na"])
        result.isetitem(at, s)
    ctx.log(f"sanitised {len(places)} column(s)")
    return result
