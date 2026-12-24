"""No cell of the user's data goes to the AI service in an error message.

The rule. Below All my data, an error goes out with `<value>` for each cell it
shows, for a piece of one, and for a number that was made of one. flograph's
own errors say which of their words are cells (`core.losses.mark`), so all the
rest of them goes: the kind of fault, the column, the step and the advice. Of
any other error, whatever may be a cell is left out: what is in quotes and
each number and date, unless it is a column's name or one of the step's
settings as the model is shown them. A known password or key goes at no level,
nor what is left of one that was cut short.

An error of a built-in step that shows a cell belongs in `STEPS`.
"""
import json
import re
import time

import pandas as pd
import pytest
from PySide6.QtGui import QUndoStack

from flograph.core import ai_disclosure as disc
from flograph.core import losses
from flograph.core.ai_disclosure import Disclosure
from flograph.core.graph import Graph
from flograph.core.node import NodeStatus
from flograph.engine.cache import OutputCache
from flograph.engine.context import CancellationToken
from flograph.engine.errors import build_node_error
from flograph.engine.worker import NodeRunnable, WorkerSignals
from flograph.flo.tools import Toolbox

BELOW = (disc.STRUCTURE, disc.SCHEMA, disc.PROFILE)

#: What the column `v` holds. No cell, no word of one and no number that can
#: be made of one is the word or the number of any message.
COLUMNS = {
    "two ways": ["19,917", "978", "41,223", "55512"],
    "marks": ["£7,431.91", "£88,112.40", "£31.77", "£5,002.13"],
    "shares": ["71.5%", "n/a", "88.25%", "93.75%"],
    "zeros": ["00471", "912.25", "7733.5", "18.75"],
    "units": ["771.5 kg", "884.25", "993.5", "112.75"],
    "words": ["Haversham", "Quillfeather", "Penrose", "Haversham"],
    "quotes": ["O'Brien Mews 1407", "it's 'Merlin' again", "Kestrel, 'Osprey'",
               "'Falcon"],
    "blanks": ["", None, "Haversham", "£7,431.91"],
    "numbers": [7431.91, 46118., 46119.25, 46001.],
    "other way": ["04/25/2026", "03/17/2026", "04/13/2026", "05/19/2026"],
    "both ways": ["25/04/2026", "04/26/2026", "13/02/2026", "03/19/2026"],
    "no year": ["25-Apr", "17-Mar", "Haversham", "19-May"],
    "zones": ["2026-04-03T10:17:00+03:30", "2026-04-13T10:18:00",
              "2026-05-17T11:12:13Z", "2026-06-17"],
}

#: (the step, its settings, the port that gets the column, the other tables)
STEPS = [
    *(("transform.convert_types", {"columns": "v", "to": to}, "table", {})
      for to in ("float", "int", "datetime", "timedelta", "category")),
    *(("transform.group_by", {"by": "town", "agg": agg, "values": "v"},
       "table", {}) for agg in ("sum", "max")),
    ("transform.sort", {"by": "v"}, "table", {}),
    *(("transform.filter_rows", {"conditions": f"v {what}"}, "table", {})
      for what in ("> 50", "> 50%", "> 2026-04-20")),
    ("transform.conditional_column", {"rules": "v > 50 => big\n=> small"},
     "table", {}),
    ("transform.expression", {"expressions": "new = v * 2"}, "table", {}),
    ("transform.expression", {"expressions": "new = v.max()"}, "table", {}),
    *(("transform.join", {"on": "v"}, "left", {"right": right})
      for right in ([4711., 4712.], pd.to_datetime(["2026-01-02"] * 2))),
    ("transform.asof_join", {"left_on": "v", "right_on": "v"}, "left",
     {"right": pd.to_datetime(["2026-01-02", "2026-01-03"])}),
    ("transform.diff_tables", {"keys": "id"}, "new", {"old": [1., 2.]}),
    ("transform.diff_tables", {"keys": "v"}, "new", {"old": [4711., 4712.]}),
    ("transform.crosstab", {"rows": "town", "cols": "one", "values": "v",
                            "agg": "sum"}, "table", {}),
    *(("transform.date_part", {"column": "v", "part": part}, "table", {})
      for part in ("year", "hour")),
    ("transform.period_comparison", {"date_column": "v", "measure": "id"},
     "table", {}),
    ("transform.period_comparison", {"date_column": "day", "measure": "v"},
     "table", {}),
    ("transform.complete_date_range", {"date_column": "v", "step": "day"},
     "table", {}),
    ("transform.numeric_binning",
     {"column": "v", "method": "custom edges", "edges": "0, 5"}, "table", {}),
    ("transform.transpose", {"header_column": "v"}, "table", {}),
    ("viz.card", {"column": "v", "aggregation": "Sum"}, "table", {}),
    ("viz.show_plotly", {"kind": "bar", "x": "id", "y": "v"}, "table", {}),
    ("viz.slope_chart", {"label_column": "id", "period_column": "one",
                         "value_column": "v"}, "table", {}),
    ("viz.bump_chart", {"label_column": "town", "period_column": "day",
                        "value_column": "v"}, "table", {}),
    ("viz.tile_map", {"region_column": "v", "value_column": "id"},
     "table", {}),
    ("viz.gantt", {"task": "town", "start": "v", "duration": "id"},
     "table", {}),
    ("viz.gantt", {"task": "town", "start": "day", "duration": "v"},
     "table", {}),
    ("viz.gantt", {"task": "v", "start": "day", "duration": "id",
                   "depends_on": "v"}, "table", {}),
    ("ml.model_evaluation", {"actual_column": "id", "predicted_column": "v",
                             "task": "regression"}, "table", {}),
]


def _table(cells):
    rows = range(len(cells))
    return pd.DataFrame({
        "id": [float(i + 1) for i in rows], "one": "Merganser",
        "town": [("Lindqvist", "Marchetti", "Okafor")[i % 3] for i in rows],
        "day": pd.date_range("2026-03-07", periods=len(cells)), "v": cells})


def _pieces(cells) -> set[str]:
    """The cells, their words, and their numbers however they are written."""
    out = set()
    for cell in [*map(str, cells), "Merganser", "Lindqvist", "Marchetti",
                 "Okafor"]:
        out |= {cell, *re.findall(r"[^\W\d_]{4,}", cell),
                *re.findall(r"\d[\d.,/:-]*\d", cell)}
    for piece in [*out]:
        plain = piece.replace(",", "").strip("£%")
        if re.fullmatch(r"[\d.]+", plain):
            out |= {plain, plain.lstrip("0"), f"{float(plain):g}"}
        if re.fullmatch(r"\d+,\d+", piece):
            out |= {piece.replace(",", ".")}
    return {piece for piece in out - {"None", "again"} if len(piece) > 2}


def _shown(pieces, text) -> list[str]:
    return sorted(piece for piece in pieces if re.search(
        rf"(?<![\w.,]){re.escape(piece)}(?!\w)", text))


def _fail(node, given):
    """Run a step by itself: its error, and all else it said."""
    failed, said, signals = [], [], WorkerSignals()
    signals.failed.connect(lambda _node, error: failed.append(error))
    run = NodeRunnable(node.id, node.source, node.params, given,
                       list(node.spec.outputs), CancellationToken(), signals)
    signals.logged.connect(lambda _node, line, _stream: said.append(line))
    run.run()
    return failed[0] if failed else None, [*said, *run.lost.lines()]


@pytest.fixture(scope="module")
def library():
    from flograph.core.registry import NodeRegistry

    registry = NodeRegistry()
    registry.load_builtins()
    return registry


def _told(registry, graph, node, level) -> str:
    """What the model gets to read of the error."""
    box = Toolbox(graph, registry, QUndoStack(), disclosure=Disclosure(
        level, known_columns=["id", "one", "town", "day", "v"]))
    flow = box._tool_describe_flow()
    return next(n["error"] for n in flow["nodes"] if "error" in n)


@pytest.mark.parametrize("held", COLUMNS)
@pytest.mark.parametrize("dtype", [object, "string", "category"])
def test_no_cell_goes_out_in_an_error(library, held, dtype):
    cells = pd.Series(COLUMNS[held], dtype=object)
    if held != "numbers":
        cells = cells.astype(dtype)
    elif dtype is not object:
        cells = cells.astype(float)
    pieces, on_screen = _pieces(COLUMNS[held]), set()
    for type_id, settings, port, others in STEPS:
        graph = Graph()
        node = graph.add_node(library.instantiate(f"flograph.{type_id}"))
        assert {*settings} <= {spec.name for spec in node.spec.params}
        node.params.update(settings)
        given = {spec.name: None for spec in node.spec.inputs}
        given |= {name: _table(right) for name, right in others.items()}
        error, said = _fail(node, {**given, port: _table(cells)})
        assert losses.unmarked("".join(said)) == "".join(said)
        if error is None:
            continue
        for text in (error.message, error.by_hand, error.formatted_tb):
            assert losses.unmarked(text) == text
        graph.set_status(node.id, NodeStatus.ERROR, error.message, error)
        for level in BELOW:
            told = _told(library, graph, node, level)
            assert not _shown(pieces, told), (type_id, error.message)
            # and by the strict rule, for an error that can't say its cells
            strict = Disclosure(level, known_columns=["v"]).error_text(
                error.message)
            if type_id not in ("viz.tile_map", "viz.gantt"):
                # those two have them without quotes
                assert not _shown(pieces, strict), (type_id, error.message)
        if _shown(pieces, error.message):
            on_screen.add(type_id)
            assert error.without_cells, (type_id, error.message)
            told = _told(library, graph, node, disc.SCHEMA)
            assert told == error.without_cells[:500]
            assert losses.UNSHOWN in told and (
                "v" in re.findall(r"\w+", told)
                or type_id in ("viz.gantt", "viz.slope_chart"))
    # it did try: these columns stop at least so many steps with a cell shown
    assert len(on_screen) >= 5, on_screen


def _sheet(formula=""):
    """A Table with a date that is written the other way round."""
    return json.dumps({"version": 2, "columns": [
        {"name": "v", "type": "text" if formula else "date"},
        {"name": "n", "type": "text", "formula": formula}],
        "rows": [["04/25/2026", ""]]})


@pytest.mark.parametrize("type_id, settings, given, told", [
    ("io.table", {"data": _sheet()}, {}, "'v' has '<value>', which can't be"),
    ("viz.goal_card", {}, {"value": "Haversham 04/25/2026"},
     "ValueError: 'value' isn't a number: '<value>'"),
    ("viz.goal_card", {}, {"value": 1, "comparison": "O'Haversham"},
     "ValueError: 'comparison' isn't a number: \"<value>\""),
    ("ml.one_hot_encode", {"columns": "v", "handle_unknown": "error"},
     {"table": pd.DataFrame({"v": ["Haversham", "n"]}), "encoder": {
         "kind": "flograph.onehot", "columns": {"v": ["n"]}}},
     "ValueError: 'v' has values the encoder never saw: <value>"),
    ("connect.http_request", {"url": "http://x.test/a"}, {},
     "ValueError: GET http://x.test/a → 500: <value>"),
    ("connect.rest_paginate", {"url": "http://x.test/a"}, {},
     "ValueError: page 1: 500 <value>"),
])
def test_nor_from_steps_that_take_no_column(library, monkeypatch, type_id,
                                            settings, given, told):
    import httpx

    from flograph import web

    monkeypatch.setattr(web, "send", lambda *a, **k: httpx.Response(
        500, text="Haversham owes 7,431.91 since 04/25/2026"))
    graph = Graph()
    node = graph.add_node(library.instantiate(f"flograph.{type_id}"))
    node.params.update(settings)
    error, _said = _fail(node, {
        **{spec.name: None for spec in node.spec.inputs}, **given})
    pieces = ["Haversham", "7,431.91", "04/25/2026", "2026-04-25"]
    assert _shown(pieces, error.message)
    graph.set_status(node.id, NodeStatus.ERROR, error.message, error)
    for level in BELOW:
        assert not _shown(pieces, _told(library, graph, node, level))
    assert _told(library, graph, node, disc.SCHEMA).startswith(told)


def test_what_is_left_still_says_what_to_do(library):
    graph = Graph()
    node = graph.add_node(library.instantiate("flograph.transform.group_by"))
    node.params.update(by="town", agg="sum", values="v")
    table = _table(COLUMNS["marks"])
    error, _said = _fail(node, {"table": table})
    assert "£" in error.message and error.fix
    graph.set_status(node.id, NodeStatus.ERROR, error.message, error)
    # by hand, since there is no button in a chat
    assert _told(library, graph, node, disc.SCHEMA) == (
        "'v' is text, not numbers, such as '<value>'. Put a Convert Types "
        "step in front of this one, with Thousands mark \",\".")
    assert "£7,431.91" in _told(library, graph, node, disc.FULL)
    assert "'v'" not in _told(library, graph, node, disc.STRUCTURE)


def test_an_old_error_is_not_told_for_a_new_message(library):
    """A status that something else set is read by the strict rule."""
    graph = Graph()
    node = graph.add_node(library.instantiate("flograph.transform.sort"))
    error = build_node_error(node.id, "", losses.showing("'v' has 'x'"))
    graph.set_status(node.id, NodeStatus.ERROR, error.message, error)
    assert node.error is error
    graph.set_status(node.id, NodeStatus.ERROR, "'v' has 'Haversham'")
    assert node.error is None
    assert _told(library, graph, node, disc.SCHEMA) == "'v' has '<value>'"


# ------------------------------------------------------- errors of libraries

STRANGE = ["Haversham", "O'Brien Mews", "it's 'Merlin' again", "'Falcon",
           'say "Osprey"', "Kestrel, 'Osprey', \"Merlin\"", "Falcon's",
           "Osprey\\", "Merlin\nOsprey", "7,431.91", "17 April 2031",
           "April 17, 2031 at Mews", "2031-04-17 10:17", "£88,112.40 Mews",
           "1 234 567", "Haversham…"]


def _library_errors(cell):
    """What pandas and Python say of this cell."""
    table = pd.DataFrame({"v": [cell, "b"], "n": [1, 2]})
    twice = pd.concat([table, table])
    yield lambda: float(cell)
    yield lambda: int(cell)
    yield lambda: table["v"].astype(float)
    yield lambda: pd.to_numeric(table["v"])
    yield lambda: pd.to_datetime(table["v"], format="%d/%m/%Y")
    yield lambda: pd.to_datetime(pd.Series([cell]), format="ISO8601")
    yield lambda: pd.Timestamp(cell)
    yield lambda: pd.Timedelta(cell)
    yield lambda: pd.to_timedelta(table["v"])
    yield lambda: __import__("datetime").datetime.strptime(cell, "%Y")
    yield lambda: __import__("datetime").datetime.fromisoformat(cell)
    yield lambda: __import__("decimal").Decimal(cell)
    yield lambda: table[cell]
    yield lambda: table[["v", cell]]
    yield lambda: table[[cell]]
    yield lambda: table.drop(columns=[cell, "v"])
    yield lambda: table.set_index("v").loc[[cell + "x", cell]]
    yield lambda: table.set_index("v", verify_integrity=True).loc[cell + "x"]
    yield lambda: twice.set_index("v", verify_integrity=True)
    yield lambda: table.merge(twice, on="v", validate="one_to_one")
    yield lambda: table["v"].astype("category").cat.set_categories(
        ["b"]).fillna(cell)
    yield lambda: {}[(cell, 7431.91)]
    yield lambda: [].index(cell)


@pytest.mark.parametrize("cell", STRANGE)
def test_no_cell_goes_out_in_the_words_of_a_library(cell):
    pieces = {p for p in _pieces([cell]) if p[0] not in "'\""}
    pieces |= {"April"} if "April" in cell else set()
    shown = 0
    for call in _library_errors(cell):
        try:
            call()
        except Exception as exc:                        # noqa: BLE001
            error = build_node_error("x", "", exc)
            assert not error.without_cells
        else:
            continue
        shown += bool(_shown(pieces, error.message))
        for level in BELOW:
            told = Disclosure(level, known_columns=["v", "n"]).error_text(
                error.message)
            assert not _shown(pieces, told), error.message
            assert told.startswith(error.exc_type)
    assert shown >= 5


@pytest.mark.parametrize("said, told", [
    ("ValueError: could not convert string to float: \"O'Brien Mews 14\"",
     "ValueError: could not convert string to float: \"<value>\""),
    ("KeyError: 'price'", "KeyError: 'price'"),
    ("KeyError: \"['Haversham', 'price'] not in index\"",
     "KeyError: ['<value>', 'price'] not in index"),
    ("the price's gone: 2024 sales on line 14 isn't 7431.91 in float64",
     "the price's gone: 2024 sales on line 14 isn't <value> in float64"),
    ("due 17 April 2031, not May 3", "due <value>, not <value>"),
    ("the boys' club can't be read", "the boys' club can't be read"),
    ("'Haversham' isn't in 'price', which has 'it's 'new' Mews' there",
     "'<value>' isn't in 'price', which has '<value>' there"),
    ("limit of 250 rows, 251 found", "limit of 250 rows, <value> found"),
    ("'Haversham and so on", "'<value>'"),
    ("2023 is 7431.2023, due 2023-05-17", "2023 is <value>, due <value>"),
    ("'Match' is 'any of'", "'Match' is 'any of'"),
])
def test_the_strict_rule(said, told):
    disclosure = Disclosure(disc.SCHEMA, known_columns=[
        "price", "2024 sales", "2023"])
    assert disclosure.error_text(
        said, settings=[{"limit": 250}, ["Match", ["any of"]]]) == told


def test_a_very_long_error_is_looked_through_quickly():
    many = [f"O'Haversham {i}" for i in range(50_000)]
    for said in (f"KeyError: {str(many) + ' not in index'!r}",
                 "'" * 200_000, "7" * 200_000, "Haversham's 7, " * 20_000):
        started = time.perf_counter()
        told = Disclosure(disc.SCHEMA, known_columns=map(str, range(3000))
                          ).error_text(f"ValueError: '{said}")
        assert "Haversham" not in told
        assert time.perf_counter() - started < 5


# --------------------------------------------------------------------- keys

KEY = "Quartz9XyLm42Pq7VbZz8Rk3Wn6Tj5Hd2Gf4Sa"      # made up


@pytest.mark.parametrize("level", [*BELOW, disc.FULL])
@pytest.mark.parametrize("marked", [True, False])
def test_no_part_of_a_known_key_that_was_cut_goes_out(level, marked):
    """An error shows 40 characters of a cell, and a key may begin at any."""
    disclosure = Disclosure(level, known_columns=["note"])
    disclosure.learn_secrets([KEY])
    for before in range(0, 41):
        cells = losses.examples(pd.Series([f"{'x' * before} {KEY} there"]))
        error = losses.showing(f"'note' has {losses.mark(cells)} in it.")
        told = disclosure.error_text(
            str(error), losses.without_cells(error) if marked else "")
        left = told.replace("note", "").replace("there", "")
        assert not any(KEY[at:at + 3] in left for at in range(len(KEY) - 2))
        assert f" {KEY[0]}" not in left


def test_a_key_pasted_into_the_chat_is_hidden_when_cut_too():
    disclosure = Disclosure(disc.FULL)
    disclosure.learn_secrets([KEY])
    told = disclosure.typed_text(f"why 'sent with {KEY[:28]}…'? Quartz is a rock")
    assert KEY[:4] not in told.replace("Quartz is a rock", "")
    assert told.endswith("…'? Quartz is a rock")


# -------------------------------------------------------------------- charts

def test_the_series_of_a_chart_are_named_only_after_columns():
    import plotly.graph_objects as go

    chart = go.Figure([go.Bar(y=[1], name="Haversham"),
                       go.Bar(y=[1], name="price"), go.Bar(y=[1])])
    for level in BELOW:
        out = Disclosure(level, known_columns=["price"]).describe(chart)
        assert "Haversham" not in str(out)
    names = [t["name"] for t in Disclosure(
        disc.SCHEMA, known_columns=["price"]).describe(chart)["traces"]]
    assert names == ["<value>", "price", ""]
    assert "Haversham" in str(Disclosure(disc.FULL).describe(chart))


# ------------------------------------------- a hidden column at All my data

PLAIN = "ValueError: could not convert string to float: 'Haversham'"


class Told:
    """A step that stopped, after a table, and what the model gets to read of
    that at All my data with these columns hidden."""

    def __init__(self, registry, type_id, settings, port, others, table):
        self.registry, self.graph = registry, Graph()
        self.cache = OutputCache()
        self.above = self.graph.add_node(
            registry.instantiate("flograph.io.table"))
        self.cache.set(self.above.id, {"table": table}, 0.0)
        self.node = self.graph.add_node(
            registry.instantiate(f"flograph.{type_id}"))
        self.node.params.update(settings)
        self.graph.connect(self.above.id, "table", self.node.id, port)
        given = {spec.name: None for spec in self.node.spec.inputs}
        given |= {name: _table(right) for name, right in others.items()}
        self.error, _ = _fail(self.node, {**given, port: table})
        if self.error is not None:
            self.graph.set_status(self.node.id, NodeStatus.ERROR,
                                  self.error.message, self.error)

    def stop(self, message):
        """Stop as code does that is none of flograph's."""
        self.graph.set_status(self.node.id, NodeStatus.ERROR, message)
        return self

    def box(self, *hidden):
        box = Toolbox(self.graph, self.registry, QUndoStack(),
                      cache=self.cache, disclosure=Disclosure(
                          disc.FULL, disc.Privacy(disc.FULL, {
                              name: disc.ColumnRule(disc.HIDDEN)
                              for name in hidden})))
        box.begin_turn("why does it stop?")
        return box

    def __call__(self, *hidden):
        flow = self.box(*hidden)._tool_describe_flow()
        return next(n["error"] for n in flow["nodes"] if "error" in n)


@pytest.mark.parametrize("held", COLUMNS)
@pytest.mark.parametrize("name", ["v", "api_key"])
def test_no_cell_of_a_column_that_stays_here(library, held, name):
    """One that is Hidden, or whose name says that it holds passwords."""
    hidden, tried = [name] if name == "v" else [], 0
    table = _table(COLUMNS[held]).rename(columns={"v": name})
    pieces = _pieces(COLUMNS[held]) - {"Merganser", "Lindqvist", "Marchetti",
                                       "Okafor"}
    for type_id, settings, port, others in STEPS:
        settings = {key: re.sub(r"\bv\b", name, value)
                    for key, value in settings.items()}
        told = Told(library, type_id, settings, port, others, table)
        if told.error is None:
            continue
        assert not _shown(pieces, told(*hidden)), told.error.message
        tried += bool(_shown(pieces, told.error.message))
        if name == "v" and "'v'" in told.error.message:
            # about v, and the hidden column is another: as it is
            assert told("town") == told()
            assert _shown(pieces, told()) or not _shown(
                pieces, told.error.message[:500])
    assert tried >= 5


def test_the_words_of_a_library_in_a_step_that_a_hidden_column_comes_into(
        library):
    step = ("transform.sort", {"by": "id"}, "table", {})
    told = Told(library, *step, _table(["Haversham"])).stop(PLAIN)
    assert told() == PLAIN
    assert told("v") == PLAIN.replace("Haversham", losses.UNSHOWN)
    told.cache.set(told.above.id, {"table": _table([1.])[["id", "town"]]}, 0.)
    told.cache.set("elsewhere", {"table": _table([1.])}, 0.)
    assert told("v") == PLAIN                  # v doesn't come into this one
    told.stop("KeyError: 'v'")
    assert "'v'" not in told("v")
    told.stop(PLAIN).cache.forget(told.above.id)
    assert told("v") != PLAIN                  # what came in is not known


def test_the_series_of_a_chart_of_a_hidden_column(library):
    import plotly.graph_objects as go

    chart = go.Figure([go.Bar(y=[1], name="Haversham"),
                       go.Bar(y=[1], name="id")])
    told = Told(library, "viz.show_plotly", {"kind": "bar", "x": "id",
                                             "y": "id"}, "table", {},
                _table(["Haversham"]))
    told.cache.set(told.node.id, {"figure": chart}, 0.0)

    def names(*hidden):
        box = told.box(*hidden)
        return [t["name"] for t in box._tool_get_output(
            box.handle(told.node.id), "figure")["traces"]]
    assert names() == ["Haversham", "id"]
    assert names("v") == [losses.UNSHOWN, "id"]
