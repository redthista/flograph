"""PII Scan

Sweep text columns for personal data — emails, phone numbers, credit-card
numbers, IBANs, US SSNs, IPv4 addresses — and either **flag** where it is or
**redact** it in place. No network, no model: a fixed set of patterns, with
a Luhn check on card numbers so a random 16-digit order id isn't mistaken for
one. Dates and amounts are left alone. It is an aid and no guarantee: a number
written in an unusual way, a name or an address is not found.

Three outputs. **table** is the input, redacted when **Action** is `redact`
(otherwise untouched). **findings** is one row per hit — column, kind, the
matched text (masked), and the row number as the table shows it (counted from
0 where row numbers repeat). **summary** counts hits per column and kind.

Set **Columns** to limit the sweep (blank = every text-like column). A column
of numbers is looked at only when it is named there; the log says which ones
hold numbers long enough to be a card. **Kinds** limits what is reported.
"""
NODE = {
    "label": "PII Scan",
    "category": "Transform",
    "version": "1.1",
    "inputs": [("table", "dataframe")],
    "outputs": [
        ("table", "dataframe"),
        ("findings", "dataframe"),
        ("summary", "dataframe"),
    ],
}
PARAMS = [
    {"name": "action", "type": "choice", "label": "Action",
     "options": ["flag only", "redact"], "default": "flag only"},
    {"name": "columns", "type": "columns", "label": "Columns",
     "default": "", "placeholder": "empty = all text-like columns"},
    {"name": "kinds", "type": "string", "label": "Kinds",
     "default": "",
     "placeholder": "empty = all: email, phone, credit_card, ssn, iban, ipv4"},
    {"name": "placeholder", "type": "string", "label": "Redaction placeholder",
     "default": "[REDACTED:{kind}]",
     "placeholder": "{kind} is filled in"},
]

KINDS = ("email", "phone", "credit_card", "ssn", "iban", "ipv4")

# In this order, and what one of them took is out of reach of the next: a card
# is no phone number with four digits left over. "" is left as it is.
_DAY, _MONTH, _YEAR = r"(?:0?[1-9]|[12]\d|3[01])", r"(?:0?[1-9]|1[0-2])", \
    r"(?:19|20)\d{2}"
_PATTERNS = [
    ("email", r"[\w.%+\-]+(?:'[\w.%+\-]+)*@[\w.\-]+\.[^\W\d_]{2,}"),
    ("iban", r"\b[A-Z]{2}\d{2}(?:[A-Z0-9]{11,30}"
             r"|(?: [A-Z0-9]{4}){2,7}(?: [A-Z0-9]{1,3})?)\b"),
    ("ipv4", r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}"
             r"(?:25[0-5]|2[0-4]\d|1?\d?\d)(?!\d|\.\d)"),
    ("ssn", r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
    ("", rf"(?<!\d)(?:{_YEAR}([\-./]){_MONTH}\1{_DAY}(?!\1?\d)"
         rf"|(?:{_DAY}([\-./]){_MONTH}|{_MONTH}([\-./]){_DAY})[\-./]{_YEAR}"
         rf"(?![\-./]?\d))"),
    ("", rf"(?<!\d)(?<!\d )(?:{_YEAR} {_MONTH} {_DAY}|{_DAY} {_MONTH} {_YEAR})"
         rf"(?! ?\d)"),
    # 16 digits in fours, 15 as American Express has them, or without a gap
    ("credit_card", r"(?<![\d+])(?:\d{4}([ \-])\d{4}\1\d{4}\1\d{4}"
                    r"|3\d{3}([ \-])\d{6}\2\d{5}|[1-9]\d{12,18})(?!\d)"),
    ("credit_card", r"(?<![\d+])[1-9](?:[ \-]?\d){12,18}(?!\d)"),
    # with a country, then as in Britain, then as in America
    ("phone", r"(?<![\w.])(?:\+|00)[1-9]\d{0,2}[ .\-]?(?:\(0\)[ .\-]?)?"
              r"\(?\d{1,4}\)?(?:[ .\-]?\d){5,10}(?!\w)"),
    ("phone", r"(?<![\w.])\(?0[1-37-9]\d{1,4}\)?(?:[ .\-]?\d){5,8}(?!\w)"),
    ("phone", r"(?<![\w.])(?:1[ .\-])?(?:\([2-9]\d{2}\)[ .\-]?"
              r"|[2-9]\d{2}[ .\-])\d{3}[ .\-]\d{4}(?!\w)"),
    ("", r"(?<![\w.])\d+\.\d+(?![\d.])"),
    ("", rf"(?<!\d){_YEAR} ?[ \-/] ?{_YEAR}(?!\d)"),
    # Any other: with a gap somewhere, so that a bare number is none, and not
    # the end of INV-2024-1001.
    ("phone", r"(?<![\w.])(?<![A-Za-z]-)(?:\+\d{1,3}[ .\-]?)?\(?\d{2,4}\)?"
              r"[ .\-]\d{2,4}(?:[ .\-]?\d{1,4})?(?!\d)"),
]


def _luhn_ok(digits):
    total, alt = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _mask(text):
    if len(text) <= 4:
        return "*" * len(text)
    return text[:2] + "*" * (len(text) - 4) + text[-2:]


def _iban_ok(text):
    letters = text.replace(" ", "")
    return int("".join(str(int(c, 36)) for c in letters[4:] + letters[:4])) \
        % 97 == 1


def _checked(kind, hit):
    """`(kind, what of it)`, or None if it only looks like one."""
    import re

    digits = re.sub(r"\D", "", hit)
    if kind == "iban" and " " in hit:
        while hit.count(" ") > 2 and not _iban_ok(hit):
            hit = hit.rpartition(" ")[0]        # the next word, all capitals
        return (kind, hit) if _iban_ok(hit) else None
    if kind == "credit_card" and not (digits[0] != "0" and _luhn_ok(digits)):
        in_fours = re.fullmatch(r"\d{4}(?:[ \-]\d{4}){3}", hit)
        return ("", hit) if in_fours else None
    if kind == "phone":
        gap = re.search(r"\d\D+\d", hit)
        if hit.startswith("00"):
            fits = gap or digits.startswith("0044") and len(digits) == 14
        elif re.match(r"\(?0[1-37-9]", hit) and not gap:
            fits = len(digits) == 11
        else:
            fits = 7 <= len(digits) <= 15
        return (kind, hit) if fits else None
    return kind, hit


def _scan(text, compiled):
    """`[(kind, start, end), ...]` of one text."""
    found = []
    for kind, rx in compiled:
        if kind == "email" and "@" not in text:
            continue
        for m in list(rx.finditer(text)):
            took = _checked(kind, m.group(0))
            if took:
                start, end = m.start(), m.start() + len(took[1])
                text = text[:start] + "\0" * (end - start) + text[end:]
                if took[0]:
                    found.append((took[0], start, end))
    return found


def run(ctx, table):
    import re

    import numpy as np
    import pandas as pd

    from flograph.core import headings
    from flograph.core.amounts import whole_text

    p = ctx.params
    redact = p.get("action") == "redact"
    tmpl = p.get("placeholder") or "[REDACTED:{kind}]"

    wanted = [k.strip().lower() for k in (p.get("kinds") or "").split(",")
              if k.strip()]
    unknown = [k for k in wanted if k not in KINDS]
    if unknown:
        raise ValueError(f"unknown kind(s) {unknown} — pick from "
                         f"{', '.join(KINDS)}")
    kinds = wanted or list(KINDS)

    chosen = headings.find_all(table, p.get("columns"), ctx, each=True)
    # by place: a heading may be there twice
    if chosen:
        cols = table.columns.get_indexer_for(chosen).tolist()
    else:
        cols = [at for at, dtype in enumerate(table.dtypes)
                if dtype == object or pd.api.types.is_string_dtype(dtype)]
        long = [headings.reads(label) for at, label in enumerate(table.columns)
                if at not in cols and _long_numbers(table.iloc[:, at])]
        if long:
            ctx.log(f"Not looked at, as they are numbers: "
                    f"{headings.some(long, 10)}. Name them under Columns to "
                    f"look for card numbers there too.")

    compiled = [(kind, re.compile(rx)) for kind, rx in _PATTERNS]
    labels = table.index if table.index.is_unique else range(len(table))
    out = table.copy(deep=False)
    findings = []

    for at in cols:
        ctx.check_cancelled()
        name = table.columns[at]
        series = whole_text(table.iloc[:, at])
        # each different text once
        codes, each = pd.factorize(series)
        maybe = pd.Series(each, dtype="string").str.contains(r"[@\d]")
        hits, new = {}, list(each)
        for i in np.flatnonzero(maybe.to_numpy(bool)).tolist():
            text = new[i]
            found = [hit for hit in _scan(text, compiled) if hit[0] in kinds]
            if not found:
                continue
            found.sort(key=lambda hit: (kinds.index(hit[0]), hit[1]))
            hits[i] = [(kind, _mask(text[a:b])) for kind, a, b in found]
            for kind, a, b in sorted(found, key=lambda hit: -hit[1]):
                text = text[:a] + tmpl.format(kind=kind) + text[b:]
            new[i] = text
        for row in np.flatnonzero(np.isin(codes, list(hits))):
            findings += [{"column": name, "kind": kind, "match": match,
                          "row": labels[row]}
                         for kind, match in hits[codes[row]]]
        if redact and hits:
            out.isetitem(at, pd.Series(new, dtype="string")
                         .reindex(codes).array)

    findings_df = pd.DataFrame(
        findings, columns=["column", "kind", "match", "row"])
    if findings:
        summary = (findings_df.groupby(["column", "kind"])
                   .size().reset_index(name="hits")
                   .sort_values("hits", ascending=False, ignore_index=True))
    else:
        summary = pd.DataFrame(columns=["column", "kind", "hits"])

    verb = "redacted" if redact else "found"
    ctx.log(f"{verb} {len(findings)} PII hit(s) across {len(cols)} column(s)")
    return {"table": out, "findings": findings_df, "summary": summary}


def _long_numbers(series):
    """Whole numbers of 13 digits or more, as a card has."""
    import pandas as pd

    if not pd.api.types.is_numeric_dtype(series.dtype) \
            or pd.api.types.is_bool_dtype(series.dtype):
        return False
    numbers = series.astype("float64").abs()
    return bool(((numbers >= 1e12) & (numbers % 1 == 0)).any())
