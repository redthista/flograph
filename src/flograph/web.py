"""Asking a web service: patience, and finding the records in a reply.

Shared by HTTP Request and REST Paginate, so that both wait the same way
when a service says "slow down". Beside folders.py: no Qt, and httpx is
imported inside the functions.
"""
from __future__ import annotations

import time
from typing import Any, Iterator, Optional

#: no single wait is longer than this, whatever the service asks for
LONGEST_WAIT = 60.0


def send(ctx, client, method: str, url: str, *, retries: int = 2, **request):
    """One request, sent again up to `retries` times while the service is
    busy (429, or any 5xx) or can't be reached. It waits as long as the
    reply's Retry-After says, else 1, 2, 4 seconds. The last reply is
    returned whatever its status; a connection that never came raises."""
    import httpx

    # httpx puts `params` in place of the query the address itself has
    request["params"] = (httpx.URL(url).params.merge(request["params"])
                         if request.get("params") else None)
    for attempt in range(retries + 1):
        last = attempt == retries
        wait = min(2.0 ** attempt, LONGEST_WAIT)
        try:
            reply = client.request(method, url, **request)
        except httpx.TransportError as exc:
            if last:
                raise
            said = f"no answer ({exc or type(exc).__name__})"
        else:
            busy = reply.status_code == 429 or reply.status_code >= 500
            if last or not busy:
                return reply
            said = f"the service said {reply.status_code}"
            asked = _retry_after(reply.headers.get("Retry-After"))
            if asked is not None:
                wait = min(asked, LONGEST_WAIT)
        ctx.log(f"{said}: trying again in {wait:g} s")
        pause(ctx, wait)


def pause(ctx, seconds: float) -> None:
    """Wait, while Stop goes on working."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        ctx.check_cancelled()
        time.sleep(min(left, 0.1))
    ctx.check_cancelled()


def _retry_after(text: Optional[str]) -> Optional[float]:
    """Retry-After in seconds: it is a number, or a date."""
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime

    try:
        until = parsedate_to_datetime(text)
        return max(0.0, (until - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def dig(body: Any, path: str) -> Any:
    """What is at `data.items` in a reply, or None."""
    for part in path.split(".") if path else ():
        body = body.get(part) if isinstance(body, dict) else None
    return body


def has(body: Any, path: str) -> bool:
    """Whether a reply has the field at all, even with nothing in it."""
    *above, name = path.split(".")
    holder = dig(body, ".".join(above))
    return isinstance(holder, dict) and name in holder


def total(reply, body: Any) -> Optional[int]:
    """How many records there are, where a reply says so."""
    said = [reply.headers.get("X-Total-Count")]
    if isinstance(body, dict):
        said += [body.get(name) for name in ("total", "total_count",
                                             "totalCount")]
    for value in said:
        if isinstance(value, (int, str)) and str(value).isdigit():
            return int(value)
    return None


def lists(body: Any, path: str = "") -> Iterator[tuple[str, list]]:
    """Every list in a reply with the path that leads to it, the nearest
    first. It doesn't look inside the lists."""
    if isinstance(body, dict):
        inside = [(f"{path}.{key}" if path else str(key), value)
                  for key, value in body.items()]
        yield from ((at, value) for at, value in inside
                    if isinstance(value, list))
        for at, value in inside:
            yield from lists(value, at)


def find_list(body: Any, path: str) -> tuple[Optional[list], str]:
    """The records in a reply, and where they were. With no `path` that is
    the reply itself, else the first list of objects at its top level, else
    (None, ""). A record by itself is a list of one, and a field with nothing
    in it, as null, is an empty one. A path that leads to neither is an error
    that says where the lists are."""
    if path:
        found = dig(body, path)
        if isinstance(found, list):
            return found, path
        if _is_record(found):
            return [found], path
        if not found and has(body, path):
            return [], path
        raise ValueError(f"there is no list at {path!r}. {where_lists(body)}")
    if isinstance(body, list):
        return body, ""
    for at, found in lists(body):
        if "." not in at and found and isinstance(found[0], dict):
            return found, at
    return ([body] if _is_record(body) else None), ""


def _is_record(found: Any) -> bool:
    """Whether an object is a record, and not what the records come in: that
    has a list of objects in it, or an empty one, or says 0 and null."""
    return isinstance(found, dict) and any(found.values()) and not any(
        not rows or isinstance(rows[0], dict) for _, rows in lists(found))


def where_lists(body: Any) -> str:
    """One sentence on where a reply keeps its lists, for a message."""
    if isinstance(body, list):
        return "The reply itself is the list, so leave the path empty"
    found = [f"{at} ({len(rows):,})" for at, rows in lists(body)]
    if found:
        return "The reply has lists at: " + ", ".join(found[:10])
    names = list(body) if isinstance(body, dict) else []
    return ("The reply has no list in it"
            + (f", only: {', '.join(map(str, names[:10]))}" if names else ""))
