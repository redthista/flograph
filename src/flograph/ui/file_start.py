"""Where a Browse… dialog opens.

A file dialog given no start directory opens in the process's working
directory — for flograph, wherever it was launched from, which is nobody's
data. The usual rule, and this one: open on the file the field already
names (selected), else the nearest folder above it that still exists, else
the last folder browsed to from any field, else home.

The disk is asked on a thread. If it doesn't answer, the dialog opens
without it: beside the flow, or in the home folder.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSettings

from flograph import places

from . import in_time

LAST_FOLDER_SETTING = "dialogs/last_folder"


def start_path(current: str = "", *, folder: bool = False,
               place: Optional[places.Place] = None,
               to_write: bool = False) -> str:
    """The path to hand a QFileDialog as its start: a file path selects
    that file (or prefills the name to save as), a folder opens there.
    `place`: where the flow stands, as the file may be beside it."""
    text = (current or "").strip()
    last = str(QSettings("flograph", "flograph").value(
        LAST_FOLDER_SETTING, "") or "")
    found = in_time.ask(text or last, _start, text, folder, place, to_write,
                        last)
    if found and found[0]:
        return found[0]
    if place is not None and not in_time.silent(place.folder):
        return place.folder
    return str(Path.home())


def _start(text: str, folder: bool, place: Optional[places.Place],
           to_write: bool, last: str) -> str:
    text = (places.to_write(text, place) if to_write
            else places.here(text, place).path)
    if text:
        path = Path(text).expanduser()
        if folder:
            if path.is_dir():
                return str(path.absolute())
        elif path.exists() or (path.parent != Path(".")
                               and path.parent.is_dir()):
            return str(path.absolute())
        # A relative path stops before ".": climbing to the working
        # directory is the very place this is here to avoid.
        for parent in path.parents:
            if parent in (Path("."), Path(parent.anchor)):
                break
            if parent.is_dir():
                return str(parent.absolute())
    if last and Path(last).is_dir():
        return last
    return str(Path.home())


def remember(chosen: str) -> None:
    """Note the folder of a path the user picked, for the next empty field."""
    if not chosen:
        return
    for where in in_time.ask(chosen, _folder_of, chosen):
        if where:
            QSettings("flograph", "flograph").setValue(
                LAST_FOLDER_SETTING, where)


def _folder_of(chosen: str) -> str:
    path = Path(chosen)
    where = path if path.is_dir() else path.parent
    return str(where.absolute()) if where.is_dir() else ""
