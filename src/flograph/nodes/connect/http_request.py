"""HTTP Request

Call a REST or JSON HTTP API and bring the response into the flow. One
request; for a paginated endpoint use **REST Paginate**.

Outputs: **json** (parsed body, or None if it isn't JSON), **text** (the raw
body), **status** (the code), and **table** — the response shaped into a
DataFrame when it's a list of objects, or the list found at **JSON path**
(`data.items`) inside the body. A single object is one row. A path that leads
nowhere stops the step and says where the lists are. With no path the first
list of objects is taken, and the log says which others there are.

**Query params** are added to those the URL has already; where both name the
same one, the setting counts.

**Auth** covers the common cases without a plugin: a bearer token, HTTP
basic, or a custom header (`X-API-Key`). Put secrets in a `.env` file and
reference them — `${env:API_TOKEN}` — so nothing sensitive is saved in the
project. When the service is busy (429, or 500 and up) or can't be reached,
the step waits as long as it is told to, or else 1, 2, 4 seconds, and asks
again up to **Retries** times; a 4xx/5xx that survives that raises with the
status and the first of the body. Needs the `httpx` package.
"""
NODE = {
    "label": "HTTP Request",
    "category": "Connect",
    "version": "1.1",
    "inputs": [
        ("body", "any", {"optional": True}),
        ("query", "any", {"optional": True}),
    ],
    "outputs": [
        ("json", "any"),
        ("text", "string"),
        ("status", "number"),
        ("table", "dataframe"),
    ],
}
PARAMS = [
    {"name": "method", "type": "choice", "label": "Method",
     "options": ["GET", "POST", "PUT", "PATCH", "DELETE"], "default": "GET"},
    {"name": "url", "type": "string", "label": "URL",
     "default": "", "placeholder": "https://api.example.com/v1/orders"},
    {"name": "query_params", "type": "text", "label": "Query params",
     "default": "", "placeholder": "limit = 100\nsince = 2026-01-01"},
    {"name": "headers", "type": "text", "label": "Headers",
     "default": "", "placeholder": "Accept: application/json"},
    {"name": "auth", "type": "choice", "label": "Auth",
     "options": ["none", "bearer", "basic", "header"], "default": "none"},
    {"name": "auth_token", "type": "password", "label": "Bearer token",
     "default": "", "placeholder": "${env:API_TOKEN}",
     "visible_when": {"auth": "bearer"}},
    {"name": "auth_user", "type": "string", "label": "Username",
     "default": "", "visible_when": {"auth": "basic"}},
    {"name": "auth_pass", "type": "password", "label": "Password",
     "default": "", "placeholder": "${env:API_PASSWORD}",
     "visible_when": {"auth": "basic"}},
    {"name": "auth_header_name", "type": "string", "label": "Header name",
     "default": "X-API-Key", "visible_when": {"auth": "header"}},
    {"name": "auth_header_value", "type": "password", "label": "Header value",
     "default": "", "placeholder": "${env:API_KEY}",
     "visible_when": {"auth": "header"}},
    {"name": "body_mode", "type": "choice", "label": "Body",
     "options": ["none", "json", "form", "raw"], "default": "none"},
    {"name": "body", "type": "text", "label": "Body content",
     "default": "", "placeholder": '{"name": "widget"}  — or key=value lines for form',
     "visible_when": {"body_mode": ["json", "form", "raw"]}},
    {"name": "json_path", "type": "string", "label": "JSON path (for table)",
     "default": "", "placeholder": "data.items"},
    {"name": "timeout", "type": "float", "label": "Timeout (s)",
     "default": 30.0, "min": 0.1, "max": 600.0},
    {"name": "retries", "type": "int", "label": "Retries",
     "default": 2, "min": 0, "max": 10},
]


def _kv_lines(raw, sep_chars="=:"):
    out = {}
    for lineno, line in enumerate((raw or "").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for ch in sep_chars:
            if ch in line:
                k, _, v = line.partition(ch)
                out[k.strip()] = v.strip()
                break
        else:
            raise ValueError(f"line {lineno}: expected 'key = value', got {line!r}")
    return out


def _records(ctx, resp, parsed, path):
    """The records for the table, saying what was not taken."""
    from flograph import web
    from flograph.core.losses import mark, showing

    if path and parsed is None and resp.text.strip() not in ("", "null"):
        raise showing(f"the reply isn't JSON, so there is nothing at "
                      f"{path!r} in it: {mark(repr(resp.text[:200]))}")
    if path and not parsed:
        return []                       # nothing at all, as after a DELETE
    lists = [(at, rows) for at, rows in web.lists(parsed) if rows]
    if path and not web.has(parsed, path) and isinstance(parsed, dict) \
            and not lists:
        # Some services leave the field out when there is nothing in it.
        ctx.lost(f"The table is empty, because the reply has no {path!r}. It "
                 f"has: {', '.join(map(str, list(parsed)[:10]))}. If there "
                 f"should be records, check JSON path.")
        return []
    records, where = web.find_list(parsed, path)
    others = ", ".join(f"{at} ({len(rows):,})" for at, rows in lists[:10]
                       if at != where and isinstance(rows[0], dict))
    if not path and others:
        ctx.log((f"the table is made from {where} ({len(records):,}). The "
                 f"reply also has {others}" if records else
                 f"the table is empty. The reply has {others}")
                + ": set JSON path to take that")
    if records and isinstance(web.dig(parsed, where), dict):
        ctx.log("the reply is a single object, so the table has one row")
        return records
    total = web.total(resp, parsed)
    if records and ("next" in resp.links or total and total > len(records)):
        ctx.log((f"the reply says {total:,} in all and holds "
                 f"{len(records):,}" if total else "the reply has a next page")
                + ". REST Paginate reads every page")
    return records or []


def run(ctx, body=None, query=None):
    import httpx
    import pandas as pd

    from flograph import readers, web

    p = ctx.params
    url = (p.get("url") or "").strip()
    if not url:
        raise ValueError("no URL — set 'URL'")
    method = p.get("method", "GET")

    headers = _kv_lines(p.get("headers"), ":")
    params = _kv_lines(p.get("query_params"), "=:")
    if isinstance(query, dict):
        params.update({str(k): str(v) for k, v in query.items()})

    auth = p.get("auth", "none")
    httpx_auth = None
    if auth == "bearer":
        headers["Authorization"] = f"Bearer {p.get('auth_token', '').strip()}"
    elif auth == "basic":
        httpx_auth = (p.get("auth_user", ""), p.get("auth_pass", ""))
    elif auth == "header":
        name = (p.get("auth_header_name") or "X-API-Key").strip()
        headers[name] = p.get("auth_header_value", "").strip()

    req = {"headers": headers, "params": params}
    mode = p.get("body_mode", "none")
    if body is not None and mode == "none":
        mode = "json"
    if mode == "json":
        import json as _json
        payload = body
        if payload is None:
            text = (p.get("body") or "").strip()
            payload = _json.loads(text) if text else {}
        elif isinstance(payload, pd.DataFrame):
            payload = payload.to_dict("records")
        req["json"] = payload
    elif mode == "form":
        req["data"] = (body if isinstance(body, dict)
                       else _kv_lines(p.get("body"), "=:"))
    elif mode == "raw":
        req["content"] = (p.get("body") or "").encode()

    timeout = float(p.get("timeout", 30.0))
    retries = int(p.get("retries", 2))

    with httpx.Client(timeout=timeout, follow_redirects=True,
                      auth=httpx_auth) as client:
        resp = web.send(ctx, client, method, url, retries=retries, **req)

    text = resp.text
    try:
        parsed = resp.json()
    except ValueError:
        parsed = None

    if resp.is_error:
        from flograph.core.losses import mark, showing

        snippet = text[:300].replace("\n", " ")
        raise showing(f"{method} {url} → {resp.status_code}: {mark(snippet)}")

    table = readers.from_records(
        _records(ctx, resp, parsed, (p.get("json_path") or "").strip()))

    ctx.log(f"{method} {url} → {resp.status_code}, {len(table)} rows")
    return {"json": parsed, "text": text, "status": int(resp.status_code),
            "table": table}
