"""Steps as text: what copying them puts on the clipboard, and what the docs on
flograph.org hand over for a node, by its Copy button or by a drag.
"""
from __future__ import annotations

import json
import math
from typing import Any, Optional

#: what the text of copied steps is known by
KEY = "flograph_clipboard"


def read(text: str) -> Optional[dict]:
    """The steps in `text`, or None where it is some other text."""
    if KEY not in text:
        return None
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) and KEY in payload else None


def plain_step(payload: dict, registry: Any) -> Optional[str]:
    """The type of the step, if `payload` is one built-in step and nothing
    else: no code, no settings, no name. That is the same as one out of the
    library, wherever the text came from, so it needs no question."""
    steps = payload.get("nodes")
    if (any(value for name, value in payload.items()
            if name not in (KEY, "nodes"))
            or not isinstance(steps, list) or len(steps) != 1
            or not isinstance(steps[0], dict)
            or set(steps[0]) != {"id", "type", "pos"}):
        return None
    kind, at = steps[0]["type"], steps[0]["pos"]
    if not (isinstance(kind, str) and isinstance(steps[0]["id"], str)
            and isinstance(at, list) and len(at) == 2
            and all(type(x) in (int, float) and math.isfinite(x)
                    for x in at)):
        return None
    spec = registry.maybe_get(kind)
    return kind if spec is not None and spec.builtin else None
