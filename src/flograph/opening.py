"""Which flow flograph is asked to open, and why one won't open, in words for
whoever asked. No Qt, and nothing slow: the start of the program needs it.
"""
from __future__ import annotations

import os
import zipfile
from typing import Any

from flograph.core import container
from flograph.core.graph import GraphError


#: How a command line says which view a flow opens in, whatever it says itself
VIEWS = {"--app": "app", "--edit": "edit"}


class NotAFlow(GraphError):
    """A file of another kind: a workbook, say."""


def asked_for(args: list[str]) -> str:
    """The file a command line names, with its folder, or "".

    `flograph open FILE` takes any name, to say what is wrong with it. In
    `flograph FILE` only the name of a flow counts: other words there have
    always been left alone.
    """
    if args[:1] == ["open"]:
        named = next((arg for arg in args[1:] if arg not in VIEWS), "")
    else:
        named = next(filter(_named_like_a_flow, args), "")
    return os.path.abspath(named) if named else ""


def view_asked_for(args: list[str]) -> str:
    """"app" or "edit" when a command line says so, or ""."""
    return next((VIEWS[arg] for arg in args if arg in VIEWS), "")


def read(path: str, **how: Any) -> container.ProjectFile:
    """The file of a flow, read but not looked into. `how` as for
    `container.ProjectFile`. Raises OSError, or NotAFlow for a file of another
    kind, before all of it is read."""
    refuse_others(path)
    return container.ProjectFile(path, **how)


def refuse_others(path: str) -> None:
    """Raises NotAFlow for a file of another kind."""
    if not _named_like_a_flow(path) and not _begins_like_a_flow(path):
        raise NotAFlow(f"flograph can't open {_name(path)} as a flow. The "
                       f"name of a flow ends in .flograph, or in .flowf for "
                       f"the steps alone.")


def why_not(path: str, problem: Exception) -> str:
    """Why this file couldn't be opened."""
    if isinstance(problem, NotAFlow):
        return str(problem)
    if isinstance(problem, FileNotFoundError):
        return (f"{_name(path)} isn't there, or this PC can't reach the "
                f"folder it is in:\n\n{os.path.dirname(path)}")
    if isinstance(problem, OSError):
        from flograph.engine.errors import file_words
        return f"{_name(path)} couldn't be opened.\n\n{file_words(problem)}"
    if isinstance(problem, MemoryError):
        problem = GraphError("There isn't enough free memory on this PC for "
                             "what is in it.")
    if isinstance(problem, KeyError):
        problem = GraphError(f"There is no {problem} in it.")
    return f"{_name(path)} couldn't be opened.\n\n{problem}"


def _named_like_a_flow(path: str) -> bool:
    return container.is_project_name(path) or container.is_workflow_name(path)


def _begins_like_a_flow(path: str) -> bool:
    """A flow under another name, as some mail programs hand it on."""
    if container.is_bundle(path):
        try:
            with container.BundleReader(path) as reader:
                return reader.has(container.PROJECT_MEMBER)
        except zipfile.BadZipFile:
            return False
    with container.open_to_read(path) as file:
        return file.read(1) == b"{"


def _name(path: str) -> str:
    return os.path.basename(path) or path
