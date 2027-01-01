"""What a flow needs installed (AC2): the Python packages its nodes import
and the web libraries its visuals load, and which this machine is missing.

Nothing declares either. The imports are in each node's own code — a
forked or custom node carries its code in the file, a library node's is
its script — and a visual asks for a web library by calling
`weblibs.markup("d3")`. Both are read here from the source text, parsed
and never run. Some of flograph's own steps import nothing themselves: which
package reads a workbook is up to their settings and the file
(`modules_by_setting`). Qt-free.

The hard part is honest: an import name is not a package name (`import
sklearn` is `pip install scikit-learn`). An installed module names its own
package; a missing one is looked up in a table of the common mismatches,
and otherwise the import name is offered as a guess and marked as one.
"""
from __future__ import annotations

import ast
import functools
import importlib.metadata
import importlib.util
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from .readers import _BY_SUFFIX as _EXCEL_BY_SUFFIX
from .readers import _EXCEL as _EXCEL_MODULES

#: Import names that are not the name you install. Only mismatches: pip
#: ignores case, so `yaml` is here and `requests` is not.
PACKAGE_FOR_IMPORT = {
    "attr": "attrs",
    "bs4": "beautifulsoup4",
    "Crypto": "pycryptodome",
    "cv2": "opencv-python",
    "dataikuapi": "dataiku-api-client",
    "dateutil": "python-dateutil",
    "discord": "discord.py",
    "docx": "python-docx",
    "dotenv": "python-dotenv",
    "duckdb_engine": "duckdb-engine",
    "fitz": "PyMuPDF",
    "gi": "PyGObject",
    "jwt": "PyJWT",
    "ldap": "python-ldap",
    "magic": "python-magic",
    "mysql": "mysql-connector-python",
    "MySQLdb": "mysqlclient",
    "odf": "odfpy",
    "OpenSSL": "pyOpenSSL",
    "PIL": "Pillow",
    "pptx": "python-pptx",
    "psycopg2": "psycopg2-binary",
    "python_calamine": "python-calamine",
    "pythoncom": "pywin32",
    "pywintypes": "pywin32",
    "serial": "pyserial",
    "skimage": "scikit-image",
    "sklearn": "scikit-learn",
    "slugify": "python-slugify",
    "snowflake": "snowflake-connector-python",
    "telegram": "python-telegram-bot",
    "usb": "pyusb",
    "win32api": "pywin32",
    "win32com": "pywin32",
    "wx": "wxPython",
    "yaml": "PyYAML",
    "zmq": "pyzmq",
}

#: The packages flograph's own steps use that are called what they are
#: imported as. Known, where the name of any other would be a guess.
_SAME_NAME = frozenset({
    "cx_Oracle", "duckdb", "fastparquet", "html5lib", "httpx", "lxml",
    "matplotlib", "openpyxl", "oracledb", "plotly", "polars", "psycopg",
    "pyarrow", "pymysql", "pyodbc", "pyxlsb", "rapidfuzz", "sqlalchemy",
    "xlrd", "xlsxwriter",
})

#: Exceptions whose handler makes an import optional: the node carries on
#: without the module, so a missing one is worth knowing, not a failure.
_OPTIONAL_CATCHES = {"ImportError", "ModuleNotFoundError", "Exception",
                     "BaseException"}

#: The web-library calls a node makes: `markup("d3")`, `require("echarts")`.
_WEBLIB_CALLS = {"markup", "require"}

PACKAGE = "package"
WEBLIB = "web library"


@dataclass
class Need:
    """One thing a flow needs installed."""
    kind: str                  # PACKAGE or WEBLIB
    name: str                  # what to install: a pip name, or a web library
    module: str = ""           # the import it was read from (packages only)
    certain: bool = True       # False: the package name is a guess
    optional: bool = False     # every use has a fallback if it is missing
    installed: bool = False
    nodes: list = field(default_factory=list)   # labels of the nodes using it

    @property
    def missing(self) -> bool:
        return not self.installed


# ------------------------------------------------------------ reading code

class _Imports(ast.NodeVisitor):
    """Top-level module names imported, each with whether every import of
    it sits inside a `try` that carries on without it."""

    def __init__(self) -> None:
        self.found: dict[str, bool] = {}
        self._guarded = 0

    def _add(self, module: str) -> None:
        top = module.split(".")[0]
        if not top:
            return
        optional = self._guarded > 0
        self.found[top] = self.found.get(top, True) and optional

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._add(alias.name)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level == 0 and node.module:   # not a relative import
            self._add(node.module)

    def visit_Try(self, node) -> None:
        guards = any(_catches_import_error(h) for h in node.handlers)
        self._guarded += guards
        for child in node.body:
            self.visit(child)
        self._guarded -= guards
        for child in [*node.handlers, *node.orelse, *node.finalbody]:
            self.visit(child)

    visit_TryStar = visit_Try


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:                  # a bare except:
        return True
    types = (handler.type.elts if isinstance(handler.type, ast.Tuple)
             else [handler.type])
    return any(isinstance(t, ast.Name) and t.id in _OPTIONAL_CATCHES
               or isinstance(t, ast.Attribute) and t.attr in _OPTIONAL_CATCHES
               for t in types)


def _parse(source: str) -> Optional[ast.AST]:
    try:
        return ast.parse(source or "")
    except (SyntaxError, ValueError):
        return None


def imports_in(source: str) -> dict[str, bool]:
    """{top-level module: optional} for every third-party import in
    `source`. The standard library, flograph and relative imports are left
    out. Code that does not parse imports nothing."""
    tree = _parse(source)
    if tree is None:
        return {}
    visitor = _Imports()
    visitor.visit(tree)
    stdlib = getattr(sys, "stdlib_module_names", frozenset())
    return {name: optional for name, optional in visitor.found.items()
            if name not in stdlib and name not in ("flograph", "__future__")}


def web_libraries_in(source: str) -> list[str]:
    """Web libraries `source` asks for: the string arguments of each
    `markup(...)` / `require(...)` call made through `flograph.weblibs`.
    Only calls count — a library named in a docstring or a comment is an
    example, not a use."""
    tree = _parse(source)
    if tree is None:
        return []
    direct: set[str] = set()       # names imported from flograph.weblibs
    modules: set[str] = set()      # names the weblibs module is bound to
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "flograph.weblibs":
            direct.update(a.asname or a.name for a in node.names
                          if a.name in _WEBLIB_CALLS)
        elif isinstance(node, ast.ImportFrom) and node.module == "flograph":
            modules.update(a.asname or a.name for a in node.names
                           if a.name == "weblibs")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "flograph.weblibs":
                    modules.add(alias.asname or "flograph.weblibs")
    names: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            hit = func.id in direct
        elif isinstance(func, ast.Attribute) and func.attr in _WEBLIB_CALLS:
            hit = ast.unparse(func.value) in modules
        else:
            hit = False
        if not hit:
            continue
        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                    and arg.value not in names:
                names.append(arg.value)
    return names


# ------------------------------------------------------ naming the package

def package_for(module: str, installed_names=None) -> tuple[str, bool]:
    """(package to install, whether that name is known rather than guessed)
    for an import. `installed_names` is `packages_distributions()`, passed
    in so a scan reads it once."""
    if installed_names is None:
        installed_names = importlib.metadata.packages_distributions()
    dists = installed_names.get(module)
    if dists:
        return dists[0], True
    if module in PACKAGE_FOR_IMPORT:
        return PACKAGE_FOR_IMPORT[module], True
    return module, module in _SAME_NAME


def _importable(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


# ----------------------------------------------- what the settings decide

#: What a step needs that its own code doesn't say: several modules where any
#: one of them will do, the one to install first.
Ways = tuple[str, ...]

_DATAIKU, _HTTP = ("dataikuapi",), ("httpx",)
_SKLEARN, _PLOTLY = ("sklearn",), ("plotly",)


def _excel(chosen: Any, name: Any = "") -> list[Ways]:
    """As `readers.excel_engine` goes about it."""
    own = _EXCEL_BY_SUFFIX.get(_ending(name), "openpyxl")
    ways = (("calamine", own) if chosen in (None, "", "auto", "polars")
            else (chosen,))
    return [tuple(_EXCEL_MODULES.get(way, way) for way in ways)]


def _write_excel(params: dict) -> list[Ways]:
    chosen = params.get("engine") or "auto"
    if chosen == "auto":
        chosen = "odf" if _ending(params.get("path")) == ".ods" else None
    return [(chosen,) if chosen else ("openpyxl", "xlsxwriter")]


def _parquet(chosen: Any) -> list[Ways]:
    return [("pyarrow", "fastparquet") if chosen in (None, "", "auto")
            else (chosen,)]


def _csv(chosen: Any) -> list[Ways]:
    return [(chosen,)] if chosen in ("polars", "pyarrow") else []


def _any_file(params: dict) -> list[Ways]:
    """Read File, which goes by the name of the file unless told."""
    kind = params.get("format") or "auto"
    if kind == "auto":
        kind = {".parquet": "parquet", ".pq": "parquet", **dict.fromkeys(
            (".xlsx", ".xlsm", *_EXCEL_BY_SUFFIX), "excel")}.get(
                _ending(params.get("path")), "")
    polars = params.get("engine") == "polars"
    ways = [("polars",)] if polars and kind != "sqlite" else []
    if kind == "excel":
        ways += _excel(params.get("excel_engine"), params.get("path"))
    elif kind == "parquet" and not polars:
        ways += _parquet(params.get("parquet_engine"))
    elif not polars:
        ways += _csv(params.get("csv_engine"))
    return ways


def _database(params: dict) -> list[Ways]:
    """The driver an address asks for: postgresql://, mysql+pymysql://. An
    address that is kept in a variable says nothing."""
    said = re.match(r"(\w+)(?:\+(\w+))?://", str(params.get("url") or ""))
    if said is None:
        return []
    kind, driver = said[1].lower(), (said[2] or "").lower()
    module = _DRIVERS.get(driver or kind, driver)
    return [(module,)] if module else []


#: The module of a driver, or of the one a kind of database has when the
#: address names none. SQLite comes with Python.
_DRIVERS = {
    "cx_oracle": "cx_Oracle", "duckdb": "duckdb_engine",
    "mariadb": "MySQLdb", "mssql": "pyodbc", "mysql": "MySQLdb",
    "mysqlconnector": "mysql", "mysqldb": "MySQLdb", "oracle": "cx_Oracle",
    "postgresql": "psycopg2", "pysqlite": "", "sqlite": "",
}


def _ending(name: Any) -> str:
    return os.path.splitext(str(name or ""))[1].lower()


_BY_SETTING: dict[str, Callable[[dict], list[Ways]]] = {
    "ai.llm_classify": lambda p: [_HTTP],
    "ai.llm_enrich": lambda p: [_HTTP],
    "ai.llm_extract": lambda p: [_HTTP],
    "connect.dataiku_action": lambda p: [_DATAIKU],
    "connect.dataiku_source": lambda p: [_DATAIKU, *(
        _parquet("auto") if p.get("operation") == "download file"
        and p.get("parse") == "parquet" else ())],
    "connect.dataiku_upload": lambda p: [_DATAIKU, *(
        _parquet("auto") if p.get("format") == "parquet" else
        [("openpyxl",)] if p.get("format") == "xlsx" else ())],
    "connect.sql_query": _database,
    "connect.sql_write": _database,
    "io.read_csv": lambda p: _csv(p.get("engine")),
    "io.read_csv_dict": lambda p: _csv(p.get("engine")),
    "io.read_csv_folder": lambda p: _csv(p.get("engine")),
    "io.read_excel": lambda p: _excel(p.get("engine"), p.get("path")),
    "io.read_excel_folder": lambda p: _excel(
        p.get("engine"), p.get("include_pattern")),
    "io.read_file": _any_file,
    "io.read_html": lambda p: [("lxml", "html5lib")],
    "io.read_parquet": lambda p: _parquet(p.get("engine")),
    "io.read_parquet_folder": lambda p: _parquet(p.get("engine")),
    "io.write_excel": _write_excel,
    "io.write_excel_sheets": lambda p: [("openpyxl",)],
    "io.write_parquet": lambda p: _parquet(p.get("engine")),
    "ml.correlation_matrix": lambda p: [_PLOTLY],
    "ml.cross_validation": lambda p: [_SKLEARN],
    "ml.kmeans_clustering": lambda p: [_SKLEARN, _PLOTLY],
    "ml.model_evaluation": lambda p: [_PLOTLY],
    "ml.outlier_detection": lambda p: (
        [_SKLEARN] if p.get("method") == "isolation forest" else []),
    "ml.train_model": lambda p: [_SKLEARN],
}


def modules_by_setting(type_id: str, params: dict) -> list[Ways]:
    """What a step of flograph's needs beyond what its own code imports, going
    by its settings. Each entry is one need, and lists the modules of which
    any one will do."""
    rule = _BY_SETTING.get(str(type_id).removeprefix("flograph."))
    return rule(params or {}) if rule else []


# ------------------------------------------------------------- the scan

@functools.lru_cache(maxsize=1024)
def _scan(source: str) -> tuple:
    """(imports, web libraries) of one source, kept: a library node's
    script is the same text in every flow, and parsing the whole library
    costs a quarter of a second."""
    return tuple(imports_in(source).items()), tuple(web_libraries_in(source))


def requirements_of(nodes: Iterable, *,
                    weblib_installed: Optional[Callable[[str], bool]] = None,
                    importable: Callable[[str], bool] = _importable,
                    skip: Iterable[str] = (),
                    name_installed: bool = True) -> list[Need]:
    """Everything the nodes of a flow need, missing things first.

    `nodes` are the graph's node instances. `skip` names packages to leave
    out — flograph's own dependencies, which are there if flograph is
    running. A package used by several nodes is one row naming them all,
    optional only if every one of them can do without it.

    Each module is looked for once, however many nodes import it: with all of
    a large flow's nodes it used to take a third of a second at opening.

    `name_installed` asks each *installed* module which package it came
    from. That reads every installed package's metadata — a sixth of a
    second — so the check made on opening a file, which only counts what is
    missing, turns it off; a missing module has no metadata to ask anyway.
    """
    if weblib_installed is None:
        from . import weblibs
        weblib_installed = weblibs.is_installed
    skipped = {s.lower().replace("_", "-") for s in skip}
    is_there = functools.lru_cache(maxsize=None)(importable)
    lazily: dict = {}

    def installed_names() -> dict:
        if "names" not in lazily:
            lazily["names"] = (importlib.metadata.packages_distributions()
                               if name_installed else {})
        return lazily["names"]

    needs: dict[tuple, Need] = {}

    def note(key, make, label, optional):
        need = needs.get(key)
        if need is None:
            need = needs[key] = make()
            need.optional = optional
        else:
            need.optional = need.optional and optional
        if label not in need.nodes:
            need.nodes.append(label)

    for node in nodes:
        spec = getattr(node, "spec", None)
        if spec is None or getattr(spec, "broken", False):
            continue
        modules, libraries = _scan(node.source or "")
        label = getattr(node, "label", "") or spec.label
        settled = [_first_there(ways, is_there) for ways in modules_by_setting(
            getattr(node, "type_id", ""), getattr(node, "params", {}))]
        for module, optional in (*modules, *((m, False) for m in settled)):
            there = is_there(module)
            name, certain = package_for(
                module, installed_names() if there else {})
            if name.lower().replace("_", "-") in skipped \
                    or module.lower().replace("_", "-") in skipped:
                continue
            note((PACKAGE, name.lower()),
                 lambda: Need(PACKAGE, name, module=module, certain=certain,
                              installed=there),
                 label, optional)
        for library in libraries:
            note((WEBLIB, library),
                 lambda: Need(WEBLIB, library,
                              installed=bool(weblib_installed(library))),
                 label, False)
    return sorted(needs.values(),
                  key=lambda n: (n.installed, n.optional, n.kind,
                                 n.name.lower()))


def _first_there(ways: Ways, is_there: Callable[[str], bool]) -> str:
    return next(filter(is_there, ways), ways[0])


def missing(needs: Iterable[Need], include_optional: bool = False) -> list[Need]:
    """The needs this machine can't meet — required ones unless asked."""
    return [n for n in needs
            if n.missing and (include_optional or not n.optional)]
