"""Node execution errors, with tracebacks mapped back to node script lines.

Node code is exec'd under a virtual filename "<node:{id}>", so the standard
traceback machinery can't show source text for those frames — we splice the
node's source lines back in ourselves.

Two things an exception can carry for the user it is meant for:

- `plain = True` on its class says that its message is a whole sentence of
  flograph's own. It is shown as it is, without the name of the class:
  "revenue is text, not numbers", not "NotNumbers: revenue is text, ...".
- `fix` on the exception is what would put it right with one click:
  `{"port": input port, "type_id": a step, "params": {...}, "label": the
  words on the button}`, a step to put in front of that input. Where the port
  is None, it is the only input a table came in by. `fix["or"]` is a second
  way of the same shape, where the data can be read two ways. An exception
  that has `by_hand` says there what to do where no button can be shown.

An exception that shows cells of the data can say which of its words they are
(`core.losses.mark`), and then `NodeError.without_cells` is the message with
`<value>` for each.
"""
from __future__ import annotations

import traceback
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from flograph.core.losses import without_cells
from flograph.core.script import missing_module_hint, node_filename


@dataclass
class NodeError:
    node_id: str
    message: str
    exc_type: str
    formatted_tb: str
    script_line: Optional[int] = None
    #: a step that would put it right, and where: see above. None without one
    fix: Optional[dict[str, Any]] = None
    #: the message for where there are no buttons, if it speaks of them
    by_hand: str = ""
    #: what it says by hand, or else the message, with <value> for each cell.
    #: "" where it doesn't say which they are, and so nobody can tell
    without_cells: str = ""

    @property
    def cancelled(self) -> bool:
        return self.exc_type == "NodeCancelled"


def readonly_input_hint(exc: BaseException) -> Optional[str]:
    """The "you're writing to an input" line for the error numpy raises when
    a node writes through the read-only view it was handed, or None.

    numpy has no copy-on-write, so an array input is guarded by refusing the
    write rather than by duplicating the array (scheduler._read_only_view).
    Refusing is correct but its own message never mentions why the array is
    read-only, which makes it look like a bug in the app rather than the
    thing it is actually reporting.
    """
    if not isinstance(exc, ValueError) or "read-only" not in str(exc):
        return None
    return ("Node inputs are read-only — an array input is shared with the "
            "node upstream, and writing to it would rewrite that node's "
            "cached output and any other branch reading from it. Take a copy "
            "first: arr = arr.copy().")


def memory_error_hint(exc: BaseException) -> Optional[str]:
    """What to actually do about a MemoryError, or None.

    Deliberately says nothing about *which* nodes are heaviest, tempting as
    that is: this runs on a pool thread, and OutputCache is read and written
    from the GUI thread with no lock. Racing it to decorate an error message
    would be a poor trade. The resource monitor already names the heaviest
    nodes in its tooltip, from the thread that owns the cache.
    """
    if not isinstance(exc, MemoryError):
        return None
    # Ordered by who can act on it. Whoever is looking at this may have been
    # handed the flow rather than built it: closing something else needs no
    # knowledge of the app, and "Max rows" is a box on the step that reads
    # the data. The workers setting is builder advice and goes last.
    return ("The machine ran out of memory building this step. Close other "
            "applications and run it again, or work with fewer rows by "
            "setting Max rows on the step that reads the data. If it keeps "
            "happening, lower Settings > General > Nodes to run at once, or "
            "Reset Caches to release results you no longer need.")


def _describe(exc: BaseException, text: Optional[str] = None) -> str:
    """"Type: message", or bare "Type" when there is no message, or bare
    "message" for one of our own (`plain`). `text` is another message for it.

    MemoryError is the reason this exists: it is raised with no arguments, so
    the obvious f-string renders the useless "MemoryError: " -- a colon
    promising detail that never comes.
    """
    text = str(exc) if text is None else text
    if text and getattr(exc, "plain", False):
        return text
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _fix_of(exc: BaseException, inputs: Mapping[str, Any]) -> Optional[dict]:
    """The exception's `fix`, with its port settled, or None if it has none
    or nothing says which input it is for: a button that puts a step in
    front of the wrong table is worse than no button. One that is not whole
    is none either: anybody who writes a step can put one on an error."""
    fix = getattr(exc, "fix", None)
    if not isinstance(fix, dict):
        return None
    type_id, params, label, port = map(
        fix.get, ("type_id", "params", "label", "port"))
    if not (isinstance(type_id, str) and type_id
            and isinstance(label, str) and label.strip()
            and isinstance(params, dict)
            and isinstance(params.get("columns", ""), str)
            and isinstance(port, (str, type(None)))):
        return None
    if port is None:
        tables = [name for name, value in inputs.items()
                  if hasattr(value, "columns")]
        if len(tables) != 1:
            return None
        port = tables[0]
    return {**fix, "port": port}


def _format_traceback(node_id: str, source: str,
                      exc: BaseException) -> tuple[list[str], Optional[int]]:
    virtual = node_filename(node_id)
    source_lines = source.splitlines()
    frames = traceback.extract_tb(exc.__traceback__)

    script_line: Optional[int] = None
    parts = ["Traceback (most recent call last):"]
    for frame in frames:
        parts.append(f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}')
        if frame.filename == virtual:
            script_line = frame.lineno
            if frame.lineno and 0 < frame.lineno <= len(source_lines):
                parts.append(f"    {source_lines[frame.lineno - 1].strip()}")
        elif frame.line:
            parts.append(f"    {frame.line.strip()}")
    return parts, script_line


def build_node_error(node_id: str, source: str, exc: BaseException,
                     inputs: Optional[Mapping[str, Any]] = None) -> NodeError:
    """Extract the node-script line and a readable traceback from an exception
    raised inside a node's run(). `inputs` is what it was given, for the port
    a `fix` belongs to.

    Formatting the traceback allocates -- it splits the source and builds a
    list of strings per frame -- and the exception most in need of a good
    message is the one raised because allocation just failed. If that happens
    here the MemoryError escapes NodeRunnable's `except BaseException`, the
    pool thread dies without emitting `failed`, and the node sits in Running
    forever with the run never finishing. So the traceback is best-effort and
    a minimal NodeError is always produced.
    """
    try:
        parts, script_line = _format_traceback(node_id, source, exc)
    except BaseException:
        parts, script_line = ["Traceback unavailable (out of memory)."], None
    fix = _fix_of(exc, inputs or {})
    if fix is None and getattr(exc, "by_hand", ""):
        exc.fix = None          # no button, so its message can't speak of one
    parts.append(_describe(exc))

    # "No module named 'plotly'" is accurate and useless on its own — say
    # where to get it, since the app can install packages itself
    message = _describe(exc)
    unseen = without_cells(exc)
    unseen = unseen and _describe(exc, unseen)
    hint = (missing_module_hint(exc) or readonly_input_hint(exc)
            or memory_error_hint(exc))
    if hint:
        message = f"{message} — {hint}"
        unseen = unseen and f"{unseen} — {hint}"
        parts.append("")
        parts.append(hint)

    return NodeError(
        node_id=node_id,
        message=message,
        exc_type=type(exc).__name__,
        formatted_tb="\n".join(parts),
        script_line=script_line,
        fix=fix,
        by_hand=str(getattr(exc, "by_hand", "") or ""),
        without_cells=unseen,
    )
