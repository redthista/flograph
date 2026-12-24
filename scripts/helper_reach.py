#!/usr/bin/env python
"""Which of flograph's shared functions each built-in step uses, on record,
and the version each step's own script had.

    python scripts/helper_reach.py        renew the record

A saved result counts as current for as long as the step's own script is the
same. Half the built-in steps do some of their work in shared code, in `core/`
mostly, and a correction made there changes no script: files went on showing
the old number as current, and Run All had nothing to do (flograph issue
#156). So each time such a function changes, somebody has to say whether a
result can change with it. tests/test_helper_reach.py asks, by comparing the
code with the record in tests/data/helper_reach.json.

A step's own script that changes does put its results out of date. Its version
is what tells the user why, and which figures moved. So a script that changes
and keeps its version is asked about too.

The record has one line per function (or class, or constant) that a step's
script leads to, by following names: a hash of its text, and the steps. The
text is hashed as written, without comments, docstrings and blank lines, and
not as a parsed tree, which looks different in each version of Python. A
function called by a name put together while running would be missed. And one
line per step: a hash of its script, made the same way, and its version.

Nothing is imported from flograph, so this works on any copy of the source.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
import tokenize
from collections import defaultdict
from functools import cached_property
from pathlib import Path
from typing import Iterator, Optional

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "flograph"
RECORD = ROOT / "tests" / "data" / "helper_reach.json"

EVERY_STEP = "every step"
#: What the settings, inputs and result of every step pass through. No script
#: names any of it. None: everything in the file.
AROUND_EVERY_STEP = {
    "engine/worker.py": None,
    "engine/frames.py": None,
    "engine/varsubst.py": None,
    "core/bypass.py": None,
    "engine/scheduler.py": ("prepare",),        # and the read-only view
}

WHAT_TO_DO = """\
Shared code that built-in steps work with has changed:

{changed}

A saved result counts as current while the step's own script is the same. So
if a result can change with this, saved files go on showing the old one.
Decide for each function above: can any step now give a different result?

  NO (quicker, tidier, an error message, what is noted down about a run):
      python scripts/helper_reach.py

  YES:
      1. Raise "version" in the script of every step named under it. The step
         io/table is src/flograph/nodes/io/table.py. For "every step": those
         whose results can change.
      2. If the old result was wrong, say so in one sentence in CORRECTIONS,
         in src/flograph/core/corrections.py.
      3. python scripts/helper_reach.py

Either way, commit tests/data/helper_reach.json together with the change.
"""

NO_NEW_VERSION = """\
The scripts of these built-in steps have changed, and their versions have not:

{scripts}

The version is what tells somebody who opens a saved file that an update
changed a figure. Without a new one they read that it was a change of their
own, and are not shown the figures that moved. So for each script above:

      1. Raise "version" in its NODE. (Not again if the version above has
         never been in a release.)
      2. If the old result was wrong, say so in one sentence in CORRECTIONS,
         in src/flograph/core/corrections.py.
      3. python scripts/helper_reach.py

Commit tests/data/helper_reach.json together with the change.
"""

JUST_RENEW = """\
The record of which steps use which shared functions, and of their versions,
is out of date. Nothing to decide about this, it only has to be written again:

      python scripts/helper_reach.py

and tests/data/helper_reach.json committed together with the change.

{stale}
"""

DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
#: a definition: the module it is in, and its name there
Place = tuple[str, str]


class Module:
    """One file: what it defines at the top level, and what it imports."""

    def __init__(self, path: Path, package: Path) -> None:
        self.path = path
        self.file = path.relative_to(package).as_posix()
        dotted = ("flograph", *path.relative_to(package).with_suffix("").parts)
        self.is_package = dotted[-1] == "__init__"
        self.name = ".".join(dotted[:-1] if self.is_package else dotted)

    @cached_property
    def source(self) -> str:
        return self.path.read_text(encoding="utf-8")

    @cached_property
    def tree(self) -> ast.Module:
        return ast.parse(self.source)

    @cached_property
    def defines(self) -> dict[str, list[ast.stmt]]:
        found = defaultdict(list)
        for stmt in self.tree.body:
            for name in _names_made_by(stmt):
                found[name].append(stmt)
        return dict(found)

    @cached_property
    def imports(self) -> dict[str, Place]:
        found = {}
        for stmt in self.tree.body:
            if not isinstance(stmt, DEFINITIONS):
                for node in ast.walk(stmt):
                    found.update(self.imported_by(node))
        return found

    def imported_by(self, node: ast.AST) -> dict[str, Place]:
        """{the name it gets here: (module, its name there)}, with "" for a
        module as a whole."""
        if isinstance(node, ast.Import):
            return {alias.asname: (alias.name, "") for alias in node.names
                    if alias.asname}
        if not isinstance(node, ast.ImportFrom):
            return {}
        source = node.module or ""
        if node.level:
            above = self.name.split(".")
            above = above[:len(above) - node.level + self.is_package]
            source = ".".join([*above, source] if source else above)
        return {alias.asname or alias.name: (source, alias.name)
                for alias in node.names}

    @cached_property
    def _code(self) -> dict[int, str]:
        return _lines_of_code(self.source, self.tree)

    def text(self, name: str) -> str:
        """The code that makes `name`, with the imports it uses: another
        function under the same name is a change too."""
        lines, imported = [], set()
        for stmt in self.defines[name]:
            above = [d.lineno for d in getattr(stmt, "decorator_list", ())]
            lines += [self._code[number] for number
                      in range(min([stmt.lineno, *above]), stmt.end_lineno + 1)
                      if number in self._code]
            imported.update(part.id for part in _parts_that_run(stmt)
                            if isinstance(part, ast.Name)
                            and part.id in self.imports)
        return "\n".join(lines + [f"{used} = {'.'.join(self.imports[used])}"
                                  for used in sorted(imported)])


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _script(module: Module) -> list[str]:
    """[a hash of a step's script, its version]"""
    version = next((value.value for stmt in module.defines.get("NODE", ())
                    for node in ast.walk(stmt) if isinstance(node, ast.Dict)
                    for key, value in zip(node.keys, node.values)
                    if isinstance(key, ast.Constant) and key.value == "version"
                    and isinstance(value, ast.Constant)), "")
    return [_hash("\n".join(text for _, text in sorted(module._code.items()))),
            str(version)]


def _names_made_by(stmt: ast.stmt) -> set[str]:
    """The top-level names a statement makes, or adds to: FUNCTIONS for
    `FUNCTIONS.update(more)`, PICTURES for `PICTURES["UK"] = ...`."""
    names = set()
    todo: list[ast.AST] = [stmt]
    while todo:
        node = todo.pop()
        if isinstance(node, DEFINITIONS):
            names.add(node.name)
            continue
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp,
                             ast.GeneratorExp)):
            continue        # its names are its own
        todo += ast.iter_child_nodes(node)
        if isinstance(node, ast.Expr) or isinstance(
                getattr(node, "ctx", None), ast.Store):
            while node is not None and not isinstance(node, ast.Name):
                node = getattr(node, "value", None) or getattr(node, "func", None)
            if node is not None:
                names.add(node.id)
    return names


def _lines_of_code(source: str, tree: ast.Module) -> dict[int, str]:
    """{line number: its text} without comments, docstrings and blank lines."""
    lines = source.split("\n")
    layout = {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
              tokenize.ENDMARKER}
    code: dict[int, str] = {}
    comments: dict[int, int] = {}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        (row, column), (last_row, _) = token.start, token.end
        if token.type == tokenize.COMMENT:
            comments[row] = column
        elif token.type not in layout:
            # every line of a long text counts, a blank one in it too
            for number in range(row, last_row + 1):
                code[number] = lines[number - 1]
    for node in ast.walk(tree):
        if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            for number in range(node.lineno, node.end_lineno + 1):
                code.pop(number, None)
    return {number: text[:comments.get(number)].rstrip()
            for number, text in code.items()}


def _parts_that_run(stmt: ast.stmt) -> Iterator[ast.AST]:
    """`def total(table: Frame)` does not use Frame."""
    todo: list = [stmt]
    while todo:
        node = todo.pop()
        yield node
        for field, value in ast.iter_fields(node):
            if field not in ("annotation", "returns"):
                todo += [child for child
                         in (value if isinstance(value, list) else [value])
                         if isinstance(child, ast.AST)]


class Source:
    """All of flograph's modules, and what uses what."""

    def __init__(self, package: Path) -> None:
        modules = [Module(path, package) for path in package.rglob("*.py")]
        self.modules = {module.name: module for module in modules}
        self._uses: dict[Place, set[Place]] = {}

    def defined(self, module: str, name: str) -> Optional[Place]:
        """Where a name used in `module` comes from. None for a name that is
        not flograph's."""
        while name and module in self.modules:
            here = self.modules[module]
            if name in here.defines:
                return module, name
            module, name = here.imports.get(name, ("", ""))
        return None

    def used_by(self, module: str, stmts: list[ast.stmt]) -> set[Place]:
        here = self.modules[module]
        parts = [part for stmt in stmts for part in _parts_that_run(stmt)]
        imports = dict(here.imports)
        inside: dict[str, Place] = {}       # imported in the function itself
        for part in parts:
            inside.update(here.imported_by(part))
        imports.update(inside)
        found = set()
        for part in parts:
            if isinstance(part, ast.Name):
                found.add(self.defined(*inside.get(part.id, (module, part.id))))
            elif (isinstance(part, ast.Attribute)
                  and isinstance(part.value, ast.Name)
                  and part.value.id in imports):
                whole = ".".join(filter(None, imports[part.value.id]))
                found.add(self.defined(whole, part.attr))
        return found - {None}

    def reached_from(self, start: set[Place]) -> set[Place]:
        seen: set[Place] = set()
        todo = list(start)
        while todo:
            place = todo.pop()
            if place in seen:
                continue
            seen.add(place)
            if place not in self._uses:
                module, name = place
                self._uses[place] = self.used_by(
                    module, self.modules[module].defines[name])
            todo += self._uses[place]
        return seen


def survey(package: Path) -> dict[str, list[str]]:
    """{"core/sheet/values.py::format_number": [hash, "io/table"],
    "nodes/io/table.py": [hash, "1.7"]}"""
    source = Source(package)
    record = {}
    users: dict[Place, set[str]] = defaultdict(set)
    for module in source.modules.values():
        script = module.path.relative_to(package).with_suffix("")
        if script.parts[0] == "nodes" and not script.name.startswith("_"):
            used = source.used_by(module.name, module.tree.body)
            step = "/".join(script.parts[1:])
            record[module.file] = _script(module)
        elif module.file in AROUND_EVERY_STEP:
            used = {(module.name, name) for name
                    in AROUND_EVERY_STEP[module.file] or module.defines}
            step = EVERY_STEP
        else:
            continue
        for place in source.reached_from(used):
            if place[0] != module.name or step == EVERY_STEP:
                users[place].add(step)
    for (name, defined), steps in users.items():
        record[f"{source.modules[name].file}::{defined}"] = [
            _hash(source.modules[name].text(defined)),
            *([EVERY_STEP] if EVERY_STEP in steps else sorted(steps))]
    return dict(sorted(record.items()))


def changed(then: dict, now: dict) -> str:
    """The functions somebody has to decide about, with their steps."""
    by_steps: dict[str, str] = defaultdict(str)
    for name, (text, *steps) in now.items():
        if "::" in name and name in then and then[name][0] != text:
            by_steps[", ".join(steps)] += f"  {name}\n"
    return "\n".join(f"{names}      used by {steps}"
                     for steps, names in by_steps.items())


def same_version(then: dict, now: dict) -> str:
    """The scripts that changed and kept their version."""
    return "\n".join(f"  {name}, still {entry[1]}" for name, entry in now.items()
                     if "::" not in name and name in then
                     and then[name][0] != entry[0] and then[name][1] == entry[1])


def stale(then: dict, now: dict) -> str:
    """What else the record has wrong."""
    moved = [n for n in now if n in then and now[n][1:] != then[n][1:]]
    lists = {
        "gone, or no longer used by a step": [n for n in then if n not in now],
        "new, or newly used by a step": [n for n in now if n not in then],
        "used by other steps than before": [n for n in moved if "::" in n],
        "of another version than before": [n for n in moved if "::" not in n],
    }
    return "\n".join(
        f"  {what}: {', '.join(names[:8])}"
        + (f" and {len(names) - 8} more" if len(names) > 8 else "")
        for what, names in lists.items() if names)


def problem(then: dict, now: dict) -> str:
    """What to do about it, for somebody whose test run just failed. Empty
    when the record is right."""
    said = []
    if same_version(then, now):
        said.append(NO_NEW_VERSION.format(scripts=same_version(then, now)))
    if changed(then, now):
        said.append(WHAT_TO_DO.format(changed=changed(then, now)))
    if said:
        return "\n".join(said)
    if stale(then, now):
        return JUST_RENEW.format(stale=stale(then, now))
    return ""


def read() -> dict[str, list[str]]:
    return json.loads(RECORD.read_text(encoding="utf-8"))


def main() -> None:
    now = survey(PACKAGE)
    then = read() if RECORD.exists() else {}
    lines = ",\n".join(f"{json.dumps(name)}: {json.dumps(entry)}"
                       for name, entry in now.items())
    RECORD.parent.mkdir(exist_ok=True)
    RECORD.write_text(f"{{\n{lines}\n}}\n", encoding="utf-8")
    print(f"Renewed {RECORD.relative_to(ROOT).as_posix()}: "
          f"{sum('::' in name for name in now)} functions, "
          f"{sum('::' not in name for name in now)} steps.")
    if same_version(then, now):
        print("Changed without a new version, and from now on taken to be "
              "decided about:\n" + same_version(then, now))
    if changed(then, now):
        print("Changed since it was last written, and from now on taken to be "
              "decided about:\n" + changed(then, now))
    if stale(then, now):
        print(stale(then, now))


if __name__ == "__main__":
    main()
