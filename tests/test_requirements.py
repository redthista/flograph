"""What a flow needs installed (AC2): read from the nodes' own code."""
from types import SimpleNamespace

from flograph import requirements as req
from flograph.core import NodeRegistry
from flograph.ui.requirements_dialog import flow_needs

SOURCE = '''
import os, json
import pandas as pd
from sklearn.cluster import KMeans
from . import sibling
from flograph.core import Graph
try:
    import polars
except ImportError:
    polars = None


def run(ctx):
    import requests
    try:
        import pyarrow
    except Exception:
        pass
    import pyarrow.parquet
'''


class TestImports:

    def test_third_party_imports_and_nothing_else(self):
        found = req.imports_in(SOURCE)
        assert set(found) == {"pandas", "sklearn", "polars", "requests",
                              "pyarrow"}

    def test_one_with_a_fallback_is_optional(self):
        found = req.imports_in(SOURCE)
        assert found["polars"] is True
        assert found["requests"] is False
        # guarded once, needed outright once: it is needed
        assert found["pyarrow"] is False

    def test_a_try_for_something_else_is_no_fallback(self):
        source = "try:\n    import thing\nexcept KeyError:\n    pass\n"
        assert req.imports_in(source) == {"thing": False}

    def test_code_that_does_not_parse_needs_nothing(self):
        assert req.imports_in("def (:") == {}


class TestWebLibraries:

    def test_markup_inside_an_f_string(self):
        source = ('from flograph.weblibs import markup\n'
                  'def run(ctx):\n'
                  '    return f"<head>{markup(\'d3\')}'
                  '{markup(\'echarts\', mode=\'inline\')}</head>"\n')
        assert req.web_libraries_in(source) == ["d3", "echarts"]

    def test_through_the_module(self):
        source = ('from flograph import weblibs\n'
                  'weblibs.require("leaflet")\n'
                  'import flograph.weblibs as w\n'
                  'w.markup("mermaid", "leaflet")\n')
        assert req.web_libraries_in(source) == ["leaflet", "mermaid"]

    def test_an_example_in_a_docstring_or_comment_is_not_a_use(self):
        source = ('"""\n    from flograph.weblibs import markup\n'
                  '    head = markup("echarts")\n"""\n'
                  '# markup("d3")\n')
        assert req.web_libraries_in(source) == []

    def test_a_markup_of_somebody_elses_is_not_ours(self):
        assert req.web_libraries_in('def markup(x):\n    pass\n'
                                    'markup("d3")\n') == []


class TestNamingThePackage:

    def test_an_installed_module_names_its_own(self):
        assert req.package_for("yaml", {"yaml": ["PyYAML"]}) == ("PyYAML", True)

    def test_a_known_mismatch(self):
        assert req.package_for("sklearn", {}) == ("scikit-learn", True)

    def test_otherwise_it_is_a_guess(self):
        assert req.package_for("zzq_nowhere", {}) == ("zzq_nowhere", False)


def _node(label, source, broken=False):
    return SimpleNamespace(label=label, source=source,
                           spec=SimpleNamespace(label=label, broken=broken))


class TestAFlow:

    def test_one_row_per_thing_naming_every_node(self):
        nodes = [
            _node("Cluster", "import sklearn\nimport zzq_nowhere\n"),
            _node("Score", "from sklearn import metrics\nimport pandas\n"),
            _node("Fast path",
                  "try:\n    import polars\nexcept ImportError:\n    pass\n"),
            _node("Circles", "from flograph.weblibs import markup\n"
                             "markup('d3')\nmarkup('echarts')\n"),
            _node("Gone", "import broken_thing\n", broken=True),
        ]
        needs = req.requirements_of(
            nodes, weblib_installed=lambda name: name == "d3",
            importable=lambda module: False, skip={"pandas"})
        by_name = {n.name: n for n in needs}
        assert "pandas" not in by_name, "flograph's own are skipped"
        assert "broken_thing" not in by_name, "a broken node has no code"
        sklearn = by_name["scikit-learn"]
        assert sklearn.nodes == ["Cluster", "Score"]
        assert sklearn.module == "sklearn" and sklearn.missing
        assert by_name["zzq_nowhere"].certain is False
        assert by_name["polars"].optional
        assert by_name["d3"].installed and by_name["d3"].kind == req.WEBLIB
        assert by_name["echarts"].missing

    def test_missing_things_come_first_and_optional_ones_wait(self):
        nodes = [_node("A", "import aaa_there\nimport zzz_gone\n"
                            "try:\n    import mmm_maybe\n"
                            "except ImportError:\n    pass\n")]
        needs = req.requirements_of(
            nodes, weblib_installed=lambda name: True,
            importable=lambda module: module == "aaa_there")
        assert [n.name for n in needs] == ["zzz_gone", "mmm_maybe", "aaa_there"]
        assert [n.name for n in req.missing(needs)] == ["zzz_gone"]
        assert [n.name for n in req.missing(needs, include_optional=True)] == [
            "zzz_gone", "mmm_maybe"]

    def test_a_real_visual_names_its_library(self, registry):
        """A library node's own script is read, not just forked code."""
        node = registry.instantiate("flograph.viz.mermaid")
        needs = req.requirements_of([node], weblib_installed=lambda n: False)
        assert any(n.kind == req.WEBLIB and n.name == "mermaid" for n in needs)


class TestWhatTheSettingsDecide:
    """Some steps import nothing themselves: what they need goes by their
    settings and the name of the file."""

    @staticmethod
    def _needs(step, there=(), **params):
        node = SimpleNamespace(
            label=step, source="", type_id=f"flograph.{step}", params=params,
            spec=SimpleNamespace(label=step, broken=False))
        return {n.name: n.installed for n in req.requirements_of(
            [node], weblib_installed=lambda name: True,
            importable=lambda module: module in there, name_installed=False)}

    def test_a_workbook(self):
        def needs(there=(), **params):
            return self._needs("io.read_excel", there, **params)

        assert needs(path="a.xlsx") == {"python-calamine": False}
        assert needs({"openpyxl"}, path="a.xlsx") == {"openpyxl": True}
        assert needs({"python_calamine"}, path="a.xlsx") == {
            "python-calamine": True}
        # openpyxl can't read these
        assert needs({"openpyxl"}, path="a.xls") == {"python-calamine": False}
        assert needs({"xlrd"}, path="A.XLS") == {"xlrd": True}
        assert needs({"openpyxl"}, path="a.xls", engine="xlrd") == {
            "xlrd": False}
        assert needs(path="a.ods", engine="odf") == {"odfpy": False}

    def test_a_parquet_file_takes_either(self):
        for step in ("io.read_parquet", "io.write_parquet",
                     "io.read_parquet_folder"):
            assert self._needs(step, engine="auto") == {"pyarrow": False}
            assert self._needs(step, {"fastparquet"}, engine="auto") == {
                "fastparquet": True}
            assert self._needs(step, {"pyarrow"}, engine="fastparquet") == {
                "fastparquet": False}
        assert self._needs("io.read_parquet_folder", engine="polars") == {
            "polars": False}

    def test_a_csv_needs_nothing_until_it_is_told(self):
        for step in ("io.read_csv", "io.read_csv_folder", "io.read_csv_dict"):
            for engine in ("auto", "c", "python"):
                assert self._needs(step, engine=engine) == {}
            assert self._needs(step, engine="pyarrow") == {"pyarrow": False}
        assert self._needs("io.read_csv_folder", engine="polars") == {
            "polars": False}

    def test_a_step_that_reads_any_file(self):
        def needs(there=(), **params):
            return set(self._needs("io.read_file", there, **params))

        assert needs(path="a.csv") == set()
        assert needs(path="a.csv", csv_engine="pyarrow") == {"pyarrow"}
        assert needs(path="a.pq") == {"pyarrow"}
        assert needs({"openpyxl"}, path="a.xlsx") == {"openpyxl"}
        assert needs(path="a.txt", format="excel") == {"python-calamine"}
        assert needs(path="a.db", engine="polars", format="sqlite") == set()
        assert needs(path="a.json", engine="polars") == {"polars"}
        # the box of a kind this file isn't of says nothing
        assert needs(path="a.csv", parquet_engine="fastparquet") == set()
        assert needs() == set()

    def test_a_workbook_that_is_written(self):
        def needs(there=(), **params):
            return self._needs("io.write_excel", there, **params)

        assert needs(path="a.xlsx") == {"openpyxl": False}
        assert needs({"xlsxwriter"}, engine="auto") == {"xlsxwriter": True}
        assert needs({"openpyxl"}, engine="xlsxwriter") == {
            "xlsxwriter": False}
        assert needs({"openpyxl"}, path="a.ods") == {"odfpy": False}

    def test_a_database(self):
        def needs(url):
            return set(self._needs("connect.sql_query", url=url))

        assert needs("${env:DATABASE_URL}") == set()
        assert needs("sqlite:///sales.db") == set()
        assert needs("postgresql://pc/sales") == {"psycopg2-binary"}
        assert needs("postgresql+psycopg://pc/sales") == {"psycopg"}
        assert needs("mysql+pymysql://pc/sales") == {"pymysql"}
        assert needs("mssql://pc/sales") == {"pyodbc"}

    def test_steps_that_get_it_from_a_helper(self):
        assert self._needs("ml.train_model") == {"scikit-learn": False}
        assert self._needs("ml.outlier_detection", method="IQR") == {}
        assert self._needs("ml.outlier_detection",
                           method="isolation forest") == {
                               "scikit-learn": False}
        assert self._needs("ai.llm_classify") == {"httpx": False}
        assert set(self._needs("connect.dataiku_upload", format="xlsx")) == {
            "dataiku-api-client", "openpyxl"}

    def test_every_step_named_here_is_one(self):
        """With the settings it comes with, and with every one of the choices
        it offers."""
        registry = NodeRegistry()
        registry.load_builtins()
        for step in req._BY_SETTING:
            spec = registry.get(f"flograph.{step}")
            params = spec.default_params()
            for param in spec.params:
                for choice in getattr(param, "options", None) or [None]:
                    asked = params if choice is None else {
                        **params, param.name: choice}
                    for ways in req.modules_by_setting(spec.type_id, asked):
                        assert ways and all(
                            isinstance(way, str) and way
                            and req.package_for(way, {})[1] for way in ways)

    def test_the_names_are_known_and_no_guess(self):
        node = SimpleNamespace(
            label="Draw", source="import plotly\n", type_id="user.draw",
            params={}, spec=SimpleNamespace(label="Draw", broken=False))
        [need] = req.requirements_of([node], importable=lambda module: False)
        assert need.certain


def test_each_module_is_looked_for_once():
    asked = []
    nodes = [_node(f"Step {n}", "import sklearn\nimport zzq_nowhere\n")
             for n in range(20)]
    req.requirements_of(nodes, weblib_installed=lambda name: True,
                        importable=lambda module: asked.append(module))
    assert sorted(asked) == ["sklearn", "zzq_nowhere"]


def test_a_flow_that_draws_with_matplotlib_says_so():
    """Manage Packages won't remove it, but it doesn't come with flograph."""
    graph = SimpleNamespace(nodes={"a": _node(
        "Draw", "import matplotlib.figure\nimport pandas\nimport psutil\n")})
    assert [need.name for need in flow_needs(graph)] == ["matplotlib"]
