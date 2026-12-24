"""Why there is nothing to show where a result is wanted: on a dashboard tile,
or where a report names a step.

A step that never ran asks for a Run. One that stopped, or that waits for one
that did, asked for that in vain: the user has just run the flow, and another
Run ends the same way. So those name the step to look at.
"""
from __future__ import annotations

from collections import deque
from typing import Optional

from flograph.core.app_facts import failed

WHERE = "The Model tab shows why."


def stopped_step(graph, node) -> Optional[object]:
    """The step that keeps this one from having a result: itself, or the
    nearest above it that failed. Not one behind a step that is up to date or
    frozen, which has something to give all the same."""
    if node is None:
        return None
    seen, queue = {node.id}, deque([node])
    while queue:
        step = queue.popleft()
        if failed(step):
            return step
        for above in map(graph.nodes.get, graph.predecessors(step.id)):
            if above is not None and above.id not in seen \
                    and above.dirty and not above.frozen:
                seen.add(above.id)
                queue.append(above)
    return None
