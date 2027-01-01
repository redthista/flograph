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

And `about` on it says what it is about, for `NodeError.about`: a column, a
password, a file. The libraries' own errors are known by their class and by what
they carry (`_about`).

An exception that shows cells of the data can say which of its words they are
(`core.losses.mark`), and then `NodeError.without_cells` is the message with
`<value>` for each.

The name of a class says nothing to who reads the message, so it is left out as
well where the words were written for them (`_own_words`), and a few
errors of the libraries about files and columns are put in words here
(`_in_words`): a node's script is part of its fingerprint, and a better sentence
in there would make every saved flow run again.
"""
from __future__ import annotations

import opcode
import os
import re
import sys
import traceback
from dataclasses import dataclass, field
from itertools import takewhile
from typing import Any, Mapping, Optional

from flograph.core.headings import some
from flograph.core.losses import mark, showing, without_cells
from flograph.core.script import (NodeScriptError, missing_module_hint,
                                  node_filename)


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
    #: what it is about, for whoever offers help: {"kind": ..., "name": which},
    #: {} where that isn't known. Never guessed from the message. The kinds are
    #:   file        isn't there. "why" is "empty" for a folder with no files
    #:   folder      to write a file into, isn't there
    #:   held        can't be opened: another program has it, or it isn't allowed
    #:   unreadable  is there, and is not what the step takes it for
    #:   column      isn't in the table
    #:   numbers     are needed, and the column of that name holds text
    #:   secret      isn't in the .env file of this PC
    #:   package     isn't installed, by the name it is imported by
    #:   server      "why": it is "unreachable", "silent", or refuses the "login"
    #:   memory      ran out
    #: A file goes by the name the flow has for it, and "path" is where it was
    #: looked for on this PC
    about: dict[str, str] = field(default_factory=dict)

    @property
    def cancelled(self) -> bool:
        return self.exc_type == "NodeCancelled"


def _says(words: str, **about: str) -> ValueError:
    """`losses.showing`, with what it is about."""
    error = showing(words)
    error.about = about
    return error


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


def _frames(exc: BaseException) -> list:
    """The traceback of `exc`, a piece per call, the one that raised it last."""
    out, tb = [], exc.__traceback__
    while tb is not None:
        out.append(tb)
        tb = tb.tb_next
    return out


def _module(tb) -> str:
    return str(tb.tb_frame.f_globals.get("__name__", ""))


#: flograph and its packs, by the first part of a module's or a class's name
_OURS = ("flograph", "flograph_packs")

#: Of errors about files and packages, those with a sentence in them. They are
#: raised with a path or a name alone too, FileNotFoundError(path), and that
#: says nothing without the name of the class.
_MORE_THAN_A_PATH = re.compile(
    r"""['":—] | ['"]|^(?!.*(?:[\\/]|\.\w+$)).* """)


def _own_words(exc: BaseException) -> Optional[str]:
    """The message, if flograph, a pack or a step's own script raised this,
    and so wrote it for whoever reads it. None for any other.

    Python raises the same classes for a slip: int("x") gives a ValueError
    too, and there the name is part of what it says. So the last thing that
    ran has to be a `raise`. That is read from the byte code, because a
    bundled app has no source lines to look at.
    """
    frames, text = _frames(exc), str(exc)
    if not frames or not text.strip():
        return None
    code, at = frames[-1].tb_frame.f_code, frames[-1].tb_lasti
    ours = (code.co_filename.startswith(node_filename("")[:-1])
            or _module(frames[-1]).split(".")[0] in _OURS)
    if not ours or not (0 <= at < len(code.co_code) and code.co_code[at]
                        == opcode.opmap.get("RAISE_VARARGS")):
        return None
    if type(exc) in (ValueError, TypeError, RuntimeError) \
            or type(exc).__module__.split(".")[0] in _OURS:
        return text
    if (type(exc).__module__ == "builtins" and exc.args == (text,)
            and isinstance(exc, (OSError, ImportError))
            and _MORE_THAN_A_PATH.search(text)):
        return text
    return None


def _in_words(exc: BaseException,
              inputs: Mapping[str, Any]) -> Optional[ValueError]:
    """What a library's error about a file or a column means, as an error
    that says so (`losses.showing`), or None for any other.

    Paths are marked like cells: the assistant is told no folders.
    """
    # pandas before 3.1 says "does not exist" of any JSON file it can't open.
    if isinstance(exc, FileNotFoundError) and exc.filename is None \
            and isinstance(exc.__cause__, OSError):
        exc = exc.__cause__
    if isinstance(exc, OSError) and exc.filename is not None:
        return _about_a_file(exc)
    kind, text = type(exc).__name__, str(exc)
    # One of the files of a folder: which one is the first thing to know.
    file = getattr(exc, "in_file", "")
    of = f"{mark(file)}: " if file else ""
    about = {"kind": "unreadable", **({"name": file} if file else {})}
    if found := re.fullmatch(
            r"Cannot save file into a non-existent directory: '(.*)'", text):
        return _says(f"There is no folder {mark(found[1])}. Make it first, "
                     f"or choose another.", kind="folder",
                     path=os.path.abspath(found[1]))
    if kind == "EmptyDataError":
        return _says(f"{of}There is nothing to read in the file. It is "
                     f"empty, or all of it is skipped.", **about)
    if kind == "ParserError" and (found := re.search(
            r"Expected (\d+) fields in line (\d+), saw (\d+)", text)):
        there, line, seen = found.groups()
        return _says(
            f"{of}Line {line} of the file has {seen} values, and there "
            f"{'is 1 column' if there == '1' else f'are {there} columns'}. "
            f"A value with a separator in it has to stand in quotes. If there "
            f"are lines above the headings, skip those.", **about)
    if kind == "CalamineError" and "Cannot detect file format" in text \
            or "Excel file format cannot be determined" in text \
            or kind == "BadZipFile" and any(_module(tb).startswith(
                ("openpyxl", "pandas.io.excel")) for tb in _frames(exc)):
        return _says(f"{of}This is not an Excel file, whatever its name "
                     f"says, or it has a password.", **about)
    if isinstance(exc, KeyError):
        return _no_such_column(exc, inputs)
    return None


def _about_a_file(exc: OSError) -> Optional[ValueError]:
    """A file or a folder that isn't there, or can't be opened."""
    path, onto = exc.filename, exc.filename2
    denied = isinstance(exc, (IsADirectoryError, PermissionError))
    if not isinstance(path, (str, bytes, os.PathLike)):
        return None                     # the number of an open file
    # A file put in the place of another: that one is held or may not be
    # changed, or its folder is missing. Only in error 32 Windows means the
    # file that is moved.
    if onto is not None and (denied and getattr(exc, "winerror", 0) != 32
                             or isinstance(exc, FileNotFoundError)
                             and os.path.exists(path)):
        path = onto
    path = os.fsdecode(path)
    about = {"name": path, "path": os.path.abspath(path)}
    if isinstance(exc, FileNotFoundError):
        folder = os.path.dirname(os.path.abspath(path))
        if not os.path.isdir(folder):
            return _says(f"There is no folder {mark(folder)}. If a file is "
                         f"to be read from it, choose the file again. If "
                         f"one is to be written, make the folder first.",
                         kind="file", **about)
        return _says(f"File not found: {mark(path)}. Put it back, or choose "
                     f"it again.", kind="file", **about)
    # Windows says "permission denied" of a folder opened as a file, and
    # of one that may not be listed: this holds for both.
    if denied and os.path.isdir(path):
        return _says(f"This is a folder: {mark(path)}. If a file is wanted "
                     f"here, choose one. If not, check that you may open "
                     f"the folder.", kind="unreadable", **about)
    if isinstance(exc, PermissionError):
        return _says(
            f"{mark(path)} can't be opened. If it is open in another program, "
            f"such as Excel, close it there. If not, check that you may read "
            f"and change it.", kind="held", **about)
    return None


def file_words(exc: OSError) -> str:
    """Why a file could not be read or written, for a message box."""
    return str(_about_a_file(exc) or exc)


def _no_such_column(exc: KeyError,
                    inputs: Mapping[str, Any]) -> Optional[ValueError]:
    """pandas says no more than the name of a column that isn't there. Which
    ones are is the next question, answered where it is certain that a table
    was asked for a column, and which table."""
    name = exc.args[0] if len(exc.args) == 1 else None
    tables = [value for value in inputs.values()
              if hasattr(value, "columns") and hasattr(value, "iloc")]
    asked = (_table_asked(exc, name)
             if isinstance(name, str) and len(tables) == 1 else None)
    if asked is None or name in asked.columns:
        return None
    # In single quotes the assistant is told it if it is a known column. Two
    # kinds of quotes in one name are too much for the rule that sees to that.
    said = mark(repr(name)) if "'" in name else f"'{name}'"
    has = mark(some([str(column) for column in asked.columns], 30))
    which = ("that came in" if asked.columns.equals(tables[0].columns)
             else "it was looked for in")
    return _says(f"KeyError: {said}. The table {which} has no column "
                 f"of that name. It has: {has}", kind="column", name=name)


def _table_asked(exc: KeyError, name: str):
    """The table that pandas looked in for a column `name`, or None where it
    may have looked for something else: a row, a group, or a value in a list
    of prices. pandas raises the same error for all of them, so this is read
    from what its own functions held when it did."""
    frames = [tb.tb_frame for tb in reversed(_frames(exc))]
    inside = list(takewhile(lambda frame: str(frame.f_globals.get(
        "__name__", "")).startswith("pandas."), frames))
    if not inside:
        return None                     # a dictionary's key, say

    def tables(within):
        kind = sys.modules["pandas"].DataFrame
        return ((frame.f_locals, held) for frame in within
                if isinstance(held := frame.f_locals.get("self"), kind))

    looked = next((frame.f_locals["self"] for frame in inside
                   if frame.f_code.co_name == "get_loc"), None)
    if looked is not None:
        # Among the names along the top, or down the side? A row that `apply`
        # hands out has the names along the top of its table.
        asked = next((table for _, table in tables(frames)
                      if looked.equals(table.columns)), None)
    else:
        # sort_values(name), groupby([name])
        asked = next((table for given, table in tables(inside)
                      if given.get("axis") not in (1, "columns")
                      and any(_is_or_holds(value, name)
                              for value in given.values())), None)
    if asked is not None:
        # pivot_table cuts its table down before it looks. The table it was
        # given says more, and has no such column either.
        for _, table in tables(inside):
            if (name not in table.columns
                    and asked.columns.isin(table.columns).all()):
                asked = table
    return asked


def _is_or_holds(value: Any, name: str) -> bool:
    if isinstance(value, (list, tuple)):
        return any(isinstance(one, str) and one == name for one in value)
    return isinstance(value, str) and value == name


# ------------------------------------------------------- what it is about

#: What Python and its libraries call it when a server doesn't answer, by the
#: names of their classes and base classes: none of them need be installed.
#: Behind an HTTPError there is one that did.
_SERVER = {"TimeoutException": "silent", "Timeout": "silent",
           "TimeoutError": "silent", "NetworkError": "unreachable",
           "ConnectionError": "unreachable", "gaierror": "unreachable",
           "HTTPError": "", "URLError": "unreachable"}


def _about(exc: BaseException, inputs: Mapping[str, Any],
           files: Mapping[str, str]) -> dict[str, str]:
    """`NodeError.about`: from the error, or from the one it was made of."""
    try:
        for one in (exc, exc.__cause__):
            if one is None:
                break
            about = (_whole(getattr(one, "about", None)) or _of_this_pc(one)
                     or _whole(getattr(_in_words(one, inputs), "about", None)))
            if about:
                return _as_the_flow_names_it(about, files)
    except Exception:           # as for the words: not worth losing it over
        pass
    return {}


def _whole(about: Any) -> dict[str, str]:
    """Anybody who writes a step can put one on an error."""
    whole = isinstance(about, dict) and about.get("kind") and all(
        isinstance(text, str) for pair in about.items() for text in pair)
    return dict(about) if whole else {}


def _of_this_pc(exc: BaseException) -> dict[str, str]:
    """A package, memory or a server, by the class of the error."""
    if isinstance(exc, MemoryError):
        return {"kind": "memory"}
    if isinstance(exc, ModuleNotFoundError) and exc.name:
        return {"kind": "package", "name": exc.name.split(".")[0]}
    if type(exc) is FileNotFoundError and len(exc.args) == 1:
        return {"kind": "file"}         # a sentence, and no field to go by
    why = _why_no_server(exc)
    if not why:
        return {}
    try:                                # httpx, and requests much the same
        host = exc.request.url.host
    except Exception:
        host = ""
    return {"kind": "server", "why": why, **({"name": host} if host else {})}


def _why_no_server(exc: BaseException) -> str:
    """As in `NodeError.about`, and "" if it isn't that."""
    orig = getattr(exc, "orig", None)
    if type(exc).__module__.startswith("sqlalchemy") and orig is not None:
        # It has a statement unless it never came to that.
        if (getattr(exc, "statement", "") is not None
                or type(exc).__name__ not in ("OperationalError",
                                              "InterfaceError")
                or type(orig).__module__.split(".")[0] == "sqlite3"):
            return ""
        code = str(getattr(orig, "sqlstate", "") or next(iter(orig.args), ""))
        if code[:2] == "28" and len(code) == 5 or code in ("1045", "18456"):
            return "login"
        return _why_no_server(orig) or "unreachable"
    if _own_words(exc) is not None:
        return ""               # a step that gave up of its own accord
    return next((_SERVER[kind.__name__] for kind in type(exc).__mro__
                 if kind.__name__ in _SERVER), "")


def _as_the_flow_names_it(about: dict[str, str],
                          files: Mapping[str, str]) -> dict[str, str]:
    """A file may stand somewhere else here than the flow says
    (`places.settle`). One that the step writes isn't one that is missing."""
    if about["kind"] not in ("file", "folder", "held", "unreadable"):
        return about
    path = about.get("path", "")
    if about["kind"] == "folder":
        return next(({**about, "name": where} for where, name in files.items()
                     if not name and _same(os.path.dirname(
                         os.path.abspath(where)), path)), about)
    if "name" not in about:
        read = [path for path, name in files.items() if name]
        if len(read) != 1:
            return about
        path = read[0]
    for where, name in files.items():
        if path and _same(where, path):
            if not name:
                return _of_a_written_one(about, path)
            return {**about, "name": name, "path": path}
    return about


def _of_a_written_one(about: dict[str, str], path: str) -> dict[str, str]:
    folder = os.path.dirname(os.path.abspath(path))
    if about["kind"] == "file" and not os.path.isdir(folder):
        return {"kind": "folder", "name": path, "path": folder}
    return about if about["kind"] == "held" else {}


def _same(one: str, other: str) -> bool:
    return os.path.normcase(one) == os.path.normcase(other)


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


def _traceback_or_none(node_id: str, source: str,
                       exc: BaseException) -> tuple[list[str], Optional[int]]:
    """`_format_traceback`, which must not cost the error it is of.

    Formatting the traceback allocates -- it splits the source and builds a
    list of strings per frame -- and the exception most in need of a good
    message is the one raised because allocation just failed. If that happens
    here the MemoryError escapes NodeRunnable's `except BaseException`, the
    pool thread dies without emitting `failed`, and the node sits in Running
    forever with the run never finishing. So the traceback is best-effort and
    a minimal NodeError is always produced.
    """
    try:
        return _format_traceback(node_id, source, exc)
    except BaseException:
        return ["Traceback unavailable (out of memory)."], None


def build_script_error(node_id: str, source: str,
                       exc: NodeScriptError) -> NodeError:
    """The error of a step whose script never got as far as its run(): with
    the line it stopped at, where the script itself is what failed."""
    cause, parts, line = exc.__cause__, [], None
    if isinstance(cause, SyntaxError) \
            and cause.filename == node_filename(node_id):
        line = cause.lineno
    elif cause is not None:
        parts, line = _traceback_or_none(node_id, source, cause)
    module = getattr(exc, "module", "").split(".")[0]
    return NodeError(node_id=node_id, message=str(exc),
                     exc_type="NodeScriptError",
                     formatted_tb="\n".join([*parts, str(exc)]),
                     script_line=line,
                     about={"kind": "package", "name": module} if module
                     else {})


def build_node_error(node_id: str, source: str, exc: BaseException,
                     inputs: Optional[Mapping[str, Any]] = None,
                     files: Optional[Mapping[str, str]] = None) -> NodeError:
    """Extract the node-script line and a readable traceback from an exception
    raised inside a node's run(). `inputs` is what it was given, for the port
    a `fix` belongs to. `files` is {where each file it was to read is on this
    PC: the name the flow has for it}, with "" for one it was to write."""
    parts, script_line = _traceback_or_none(node_id, source, exc)
    fix = _fix_of(exc, inputs or {})
    if fix is None and getattr(exc, "by_hand", ""):
        exc.fix = None          # no button, so its message can't speak of one
    message = _describe(exc)
    parts.append(message)       # a traceback ends as Python ends it
    unseen = without_cells(exc)
    try:
        said, words = _own_words(exc), None
        # Where `folders.read_files` had to raise an error of its own, all it
        # says is the file's name and the words of the library's.
        file = getattr(exc.__cause__, "in_file", None)
        if said is None:
            words = _in_words(exc, inputs or {})
        elif file and said.startswith(f"{file}: "):
            words = _in_words(exc.__cause__, inputs or {})
    except Exception:           # better words are not worth losing it over
        said = words = None
    if words is not None:
        message, unseen = str(words), without_cells(words)
    elif said is not None:
        message = said
    else:
        unseen = unseen and _describe(exc, unseen)

    # "No module named 'plotly'" is accurate and useless on its own — say
    # where to get it, since the app can install packages itself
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
        about=_about(exc, inputs or {}, files or {}),
    )
