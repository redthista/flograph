"""REST Paginate

Pull every page from a paginated JSON API and stack the records into one
DataFrame. Handles the four schemes APIs actually use:

    page        — ?page=1, 2, 3 … until a page comes back empty
    offset      — ?offset=0, 100, 200 … stepping by the records received
    cursor      — read the next token from a field in the body and send it
                  back. If that field holds a whole address, it is followed.
    link_header — follow the RFC 5988 `Link: <…>; rel="next"` header

Set **Records path** to where the array lives in each response
(`data.items`); blank means the body is the array. **Page size**, the param
names, and the cursor field are all configurable. **First offset** is 0 for
most services, and 1 for one that counts its records from 1. Bearer token via
`${env:API_TOKEN}`. Needs the `httpx` package.

Stops at **Max pages** or **Max records** so a runaway API can't fill memory.
If there is more after Max pages, the step says that it left something out.
When the service is busy (429, or 500 and up) the step waits as long as it is
told to, and asks up to two more times.
"""
NODE = {
    "label": "REST Paginate",
    "category": "Connect",
    "version": "1.1",
    "inputs": [],
    "outputs": [("table", "dataframe"), ("pages", "number")],
}
PARAMS = [
    {"name": "url", "type": "string", "label": "URL", "default": "",
     "placeholder": "https://api.example.com/v1/orders"},
    {"name": "strategy", "type": "choice", "label": "Pagination",
     "options": ["page", "offset", "cursor", "link_header"], "default": "page"},
    {"name": "records_path", "type": "string", "label": "Records path",
     "default": "", "placeholder": "data.items  (blank = body is the array)"},
    {"name": "headers", "type": "text", "label": "Headers", "default": "",
     "placeholder": "Accept: application/json"},
    {"name": "bearer_token", "type": "password", "label": "Bearer token",
     "default": "", "placeholder": "${env:API_TOKEN}"},
    {"name": "query_params", "type": "text", "label": "Query params",
     "default": "", "placeholder": "status = open"},
    {"name": "page_param", "type": "string", "label": "Page / offset param",
     "default": "page", "visible_when": {"strategy": ["page", "offset"]}},
    {"name": "start", "type": "int", "label": "Start at", "default": 1,
     "min": 0, "max": 1_000_000, "visible_when": {"strategy": "page"}},
    {"name": "first_offset", "type": "int", "label": "First offset",
     "default": 0, "min": 0, "max": 100_000_000,
     "visible_when": {"strategy": "offset"}},
    {"name": "size_param", "type": "string", "label": "Page-size param",
     "default": "per_page",
     "visible_when": {"strategy": ["page", "offset", "cursor"]}},
    {"name": "page_size", "type": "int", "label": "Page size", "default": 100,
     "min": 1, "max": 10000},
    {"name": "cursor_path", "type": "string", "label": "Next-cursor path",
     "default": "next_cursor", "visible_when": {"strategy": "cursor"}},
    {"name": "cursor_param", "type": "string", "label": "Cursor param",
     "default": "cursor", "visible_when": {"strategy": "cursor"}},
    {"name": "max_pages", "type": "int", "label": "Max pages", "default": 100,
     "min": 1, "max": 100000},
    {"name": "max_records", "type": "int", "label": "Max records (0 = no cap)",
     "default": 0, "min": 0, "max": 100_000_000},
    {"name": "throttle_ms", "type": "int", "label": "Delay between pages (ms)",
     "default": 0, "min": 0, "max": 60000},
    {"name": "timeout", "type": "float", "label": "Timeout (s)", "default": 30.0,
     "min": 0.1, "max": 600.0},
]


def _kv(raw, sep):
    out = {}
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for ch in sep:
            if ch in line:
                k, _, v = line.partition(ch)
                out[k.strip()] = v.strip()
                break
    return out


def _next_address(cursor, at, first):
    """Where the next page is, if that is what the cursor field holds, as
    Django sends it. The token goes along, so it has to be the same server."""
    from urllib.parse import urljoin, urlsplit

    if not isinstance(cursor, str) or not (
            cursor.startswith(("http://", "https://"))
            or cursor.startswith("/") and "?" in cursor):
        return None
    found, own = urlsplit(urljoin(at, cursor)), urlsplit(first)
    if found.netloc != own.netloc:
        raise ValueError(f"the next page is on another server "
                         f"({found.netloc}), which isn't sent your token")
    return found._replace(scheme=own.scheme).geturl()


def run(ctx):
    import httpx

    from flograph import readers, web

    p = ctx.params
    url = (p.get("url") or "").strip()
    if not url:
        raise ValueError("no URL — set 'URL'")
    strategy = p.get("strategy", "page")
    rec_path = (p.get("records_path") or "").strip()
    size = int(p.get("page_size", 100))
    max_pages = int(p.get("max_pages", 100))
    max_records = int(p.get("max_records", 0) or 0)
    throttle = int(p.get("throttle_ms", 0) or 0) / 1000.0

    headers = _kv(p.get("headers"), ":")
    token = (p.get("bearer_token") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    base_params = _kv(p.get("query_params"), "=:")
    sent = p.get("cursor_param" if strategy == "cursor" else "page_param", "")
    cursor_path = p.get("cursor_path", "next_cursor")

    counter = start = int(p.get("start", 1))
    if strategy == "offset":
        counter = int(p.get("first_offset", 0) or 0)
        # Start at was for offsets too, and its 1 left the first record out:
        # but not where records count from 1, as startIndex does.
        if not counter and (start > 1 or start == 1
                            and sent.lower() == "startindex"):
            counter = start
    if strategy in ("page", "offset"):
        ctx.log(f"starts at {sent} {counter}")

    records, pages, last, cursor, total = [], 0, None, None, None
    at, more = url, False
    with httpx.Client(timeout=float(p.get("timeout", 30.0)),
                      follow_redirects=True, headers=headers) as client:
        while True:
            ctx.check_cancelled()
            # One page past the limit is asked for, to know if that was all.
            over = pages == max_pages
            params = dict(base_params)
            if strategy in ("page", "offset"):
                params[sent] = counter
            elif cursor:
                params[sent] = cursor
            if strategy != "link_header":
                params[p.get("size_param", "per_page")] = size

            # An address that was handed over has a query of its own.
            reply = web.send(ctx, client, "GET", at,
                             params=params if at == url else None)
            if reply.status_code == 404 and pages and strategy == "page":
                ctx.log(f"page {pages + 1}: not found, so that was the last")
                break
            body = None if reply.is_error else reply.json()
            got = web.dig(body, rec_path)
            if over and not isinstance(got, list):
                ctx.log(f"stopped at Max pages ({max_pages:,}). Whether there "
                        f"are more, the service didn't say "
                        f"({reply.status_code})")
                break
            if reply.is_error:
                from flograph.core.losses import mark, showing

                snippet = reply.text[:300].replace("\n", " ")
                raise showing(f"page {pages + 1}: {reply.status_code} "
                              f"{mark(snippet)}")
            if not isinstance(got, list):
                raise ValueError(
                    f"page {pages + 1}: no list of records at "
                    f"{rec_path or '(body root)'} — check 'Records path'. "
                    f"{web.where_lists(body)}")

            was, cursor = cursor, (web.dig(body, cursor_path)
                                   if strategy == "cursor" else None)
            if got and got == last and (strategy in ("page", "offset")
                                        or cursor and cursor == was):
                if over or len(got) < size:
                    ctx.log(f"page {pages + 1} is page {pages} again, so its "
                            f"{len(got):,} records were taken as the last")
                    break
                if pages > 1:
                    ctx.lost(f"Page {pages + 1} is page {pages} again, so this "
                             f"step stopped there, with {len(records):,} "
                             f"records. Check that they are all there")
                    break
                raise ValueError(
                    f"page {pages + 1} is the same as page {pages}: the "
                    f"service takes no notice of '{sent}'. Check Pagination "
                    f"and the name of that param. If the service always sends "
                    f"everything, set Max pages to 1")
            link = (reply.links.get("next", {}).get("url")
                    if strategy == "link_header" else None)
            if over:
                more = bool(got or link or cursor and cursor != was)
                break

            pages += 1
            records += got
            last = got
            total = web.total(reply, body) or total
            ctx.log(f"page {pages}: {len(got)} records ({len(records)} total)")
            ctx.progress(min(pages / max_pages, 0.99))
            if max_records and len(records) >= max_records:
                break

            if strategy in ("page", "offset"):
                if not got:
                    break
                # A service may send fewer than it is asked for.
                counter += 1 if strategy == "page" else len(got)
            elif strategy == "cursor":
                if not cursor and pages == 1 and not web.has(body, cursor_path):
                    ctx.log(f"the reply has no '{cursor_path}', so this was "
                            f"taken as the only page. It has: "
                            f"{', '.join(map(str, body))}"
                            if isinstance(body, dict) else
                            f"the reply is a list, without '{cursor_path}', "
                            f"so this was taken as the only page")
                if not cursor or not got and cursor == was:
                    break
                at = _next_address(cursor, str(reply.url), url) or url
            else:
                if not link:
                    break
                at = str(reply.url.join(link))
            web.pause(ctx, throttle)

    ctx.progress(1.0)
    if more:
        ctx.lost(f"Stopped at Max pages ({max_pages:,}): {len(records):,} "
                 f"records were read and there are more. Raise Max pages, or "
                 f"set Max records if you only want some.")
    if max_records:
        records = records[:max_records]
    table = readers.from_records(records)
    ctx.log(f"done — {len(table)} records over {pages} page(s)"
            + (f". The service says there are {total:,}" if total else ""))
    return {"table": table, "pages": int(pages)}
