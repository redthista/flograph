"""A big table is put in order on a thread of its own: reading 200,000 amounts
written as text held the window for most of a second. Until that is done the
rows stay as they are, and what was asked for last is what they end up in."""
from __future__ import annotations

import threading

import pandas as pd
import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication, QMainWindow

from flograph.core import dates, table_sort
from flograph.core.graph import Graph
from flograph.core.table_format import parse_rules
from flograph.ui.data_table import DataTableView
from flograph.ui.inspector import pandas_model
from flograph.ui.inspector.pandas_model import PandasModel
from flograph.ui.report.layout_job import wait_idle

UP, DOWN = Qt.AscendingOrder, Qt.DescendingOrder
TABLE = pd.DataFrame({
    "due": ["03/04/2026", "01/02/2026", "02/03/2026", "", None],
    "paid": ["£1,200", "£30", None, "£400", ""]})
DUE = ["01/02/2026", "02/03/2026", "03/04/2026"]     # in either date order
PAID = ["£30", "£400", "£1,200"]


class Reading:
    """Every column read for a sort: what for, on which thread, in which date
    order. While `go` is held back, so is the reading."""

    def __init__(self):
        self.go, self.columns = threading.Event(), []
        self.go.set()

    def __call__(self, series):
        self.columns.append((series.name, threading.current_thread()
                             is threading.main_thread(), dates.order()))
        assert self.go.wait(20)
        return table_sort.pandas_sort_key(series)


@pytest.fixture
def reading(monkeypatch):
    monkeypatch.setattr(pandas_model, "SORT_AT_ONCE_ROWS", 2)
    read = Reading()
    monkeypatch.setattr("flograph.ui.table_sort.pandas_sort_key", read)
    yield read
    read.go.set()
    wait_idle()
    QApplication.processEvents()


@pytest.fixture
def within(qtbot):
    """A table in a window that shows this flow."""
    windows = []

    def _within(graph):
        window = QMainWindow()
        windows.append(window)
        window.graph = graph
        qtbot.addWidget(window)
        view = DataTableView()
        window.setCentralWidget(view)
        window.show()
        return view
    yield _within
    windows.clear()


def column(model, col, rows=None):
    return [model.index(r, col).data()
            for r in range(model.rowCount() if rows is None else rows)]


def in_order(qtbot, model):
    qtbot.waitUntil(lambda: not model.is_sorting(), timeout=20_000)


def test_the_rows_stay_until_they_are_in_order(qtbot, reading):
    model = PandasModel(TABLE)
    before = column(model, 1)
    reading.go.clear()
    with qtbot.assertNotEmitted(model.modelReset):
        model.sort(1, UP)
    assert model.is_sorting() and column(model, 1) == before
    reading.go.set()
    in_order(qtbot, model)
    assert column(model, 1, 3) == PAID
    assert column(model, 0, 3) == ["01/02/2026", "", "03/04/2026"]
    assert list(TABLE["paid"])[0] == "£1,200"          # the flow's own table
    assert [main for _, main, _ in reading.columns] == [False]


def test_a_small_table_is_in_order_at_once(reading, monkeypatch):
    monkeypatch.setattr(pandas_model, "SORT_AT_ONCE_ROWS", len(TABLE))
    model = PandasModel(TABLE)
    model.sort(1, UP)
    assert not model.is_sorting() and column(model, 1, 3) == PAID


@pytest.mark.parametrize("asked, col, want", [
    ([(1, UP), (1, DOWN)], 1, PAID[::-1]),
    ([(1, UP), (0, UP), (1, DOWN), (0, DOWN)], 0, DUE[::-1]),
    ([(1, UP), (1, None)], 0, ["03/04/2026", "01/02/2026", "02/03/2026"]),
    ([(1, UP), (1, None), (0, UP)], 0, DUE),
])
def test_what_was_asked_for_last_counts(qtbot, reading, asked, col, want):
    model = PandasModel(TABLE)
    reading.go.clear()
    for each in asked:
        model.sort(*each)
    reading.go.set()
    in_order(qtbot, model)
    wait_idle()
    QApplication.processEvents()
    assert column(model, col, 3) == want
    assert len(reading.columns) <= 2        # not one after another for each


def test_one_that_cannot_be_put_in_order_stays_as_it_is(
        qtbot, reading, monkeypatch):
    def boom(_series):
        raise RuntimeError("boom")
    monkeypatch.setattr("flograph.ui.table_sort.pandas_sort_key", boom)
    model = PandasModel(TABLE)
    before = column(model, 1)
    model.sort(1, UP)
    in_order(qtbot, model)
    assert column(model, 1) == before


def test_a_table_that_is_gone_by_then(qtbot, reading):
    view = DataTableView()
    qtbot.addWidget(view)
    model = PandasModel(TABLE, parent=view)
    view.setModel(model)
    reading.go.clear()
    model.sort(1, UP)
    view.setModel(None)
    model.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    reading.go.set()
    assert wait_idle()
    QApplication.processEvents()


class TestTheDateOrder:
    MONTHS = pd.DataFrame({"due": ["03/04/2026", "02/05/2026", "04/03/2026"]})
    BY_DAY = ["04/03/2026", "03/04/2026", "02/05/2026"]
    BY_MONTH = ["02/05/2026", "03/04/2026", "04/03/2026"]

    def test_changed_after_the_sort(self, qtbot, reading, within):
        graph = Graph()
        model = PandasModel(self.MONTHS, parent=within(graph))
        model.sort(0, UP)
        in_order(qtbot, model)
        assert column(model, 0) == self.BY_DAY
        graph.set_date_order("month")
        assert column(model, 0) == self.BY_DAY and model.is_sorting()
        in_order(qtbot, model)
        assert column(model, 0) == self.BY_MONTH

    def test_changed_while_it_sorts(self, qtbot, reading, within):
        graph = Graph()
        model = PandasModel(self.MONTHS, parent=within(graph))
        reading.go.clear()
        model.sort(0, UP)
        qtbot.waitUntil(lambda: bool(reading.columns))
        graph.set_date_order("month")
        shown = []
        model.modelReset.connect(lambda: shown.append(column(model, 0)))
        reading.go.set()
        in_order(qtbot, model)
        QApplication.processEvents()
        assert shown == [self.BY_MONTH]         # never in the order before
        assert [order for _, _, order in reading.columns] == ["day", "month"]
        graph.set_date_order("day")
        in_order(qtbot, model)
        assert column(model, 0) == self.BY_DAY

    def test_an_order_it_says_nothing_of(self, qtbot, reading, within):
        graph = Graph()
        model = PandasModel(TABLE, parent=within(graph))
        reading.go.clear()
        model.sort(1, UP)
        graph.set_date_order("month")
        reading.go.set()
        in_order(qtbot, model)
        QApplication.processEvents()
        assert column(model, 1, 3) == PAID and len(reading.columns) == 1

    def test_with_a_sort_rule(self, qtbot, reading, within):
        graph = Graph()
        view = within(graph)
        model = PandasModel(self.MONTHS, parent=view,
                            rules=parse_rules("due sort desc"))
        view.setModel(model)
        in_order(qtbot, model)
        assert column(model, 0) == self.BY_DAY[::-1]
        graph.set_date_order("month")
        in_order(qtbot, model)
        assert column(model, 0) == self.BY_MONTH[::-1]


class TestOnTheView:
    @pytest.fixture
    def view(self, within):
        return within(Graph())

    def test_it_says_so_when_that_takes_a_while(self, qtbot, reading, view):
        model = PandasModel(TABLE, parent=view)
        view.setModel(model)
        reading.go.clear()
        view._sort_requested(1, "asc")
        assert not view._sort_note.isVisible()      # may be done in a moment
        qtbot.waitUntil(view._sort_note.isVisible)
        assert view.rect().contains(view._sort_note.geometry())
        reading.go.set()
        qtbot.waitUntil(view._sort_note.isHidden)
        assert column(model, 1, 3) == PAID

    @pytest.mark.parametrize("instead", [
        lambda view: view.setModel(None),
        lambda view: view.setModel(PandasModel(TABLE[:1], parent=view)),
        lambda view: view._sort_requested(1, "clear")])
    def test_and_no_longer_than_it_does(self, qtbot, reading, view, instead):
        view.setModel(PandasModel(TABLE, parent=view))
        reading.go.clear()
        view._sort_requested(1, "asc")
        qtbot.waitUntil(view._sort_note.isVisible)
        instead(view)
        assert view._sort_note.isHidden()

    def test_the_columns_fit_the_rows_it_opens_with(
            self, qtbot, reading, view):
        long = "x" * 40
        table = pd.DataFrame({"n": range(200, 0, -1),
                              "v": [""] * 199 + [long]})
        view.setModel(PandasModel(table, parent=view,
                                  rules=parse_rules("n sort asc")))
        before = view.columnWidth(1)
        in_order(qtbot, view.model())
        assert view.columnWidth(1) > before

    def test_the_totals_and_groups_come_along(self, qtbot, reading, view):
        table = pd.DataFrame({"team": ["b", "a", "b", "a"],
                              "paid": [4.0, 3.0, 1.0, 2.0]})
        rules = parse_rules("group by team\npaid total sum")
        model = PandasModel(table, parent=view, rules=rules)
        view.setModel(model)
        paid = model.columnCount() - 1
        model.sort(paid, UP)
        in_order(qtbot, model)
        asked = PandasModel(table.sort_values("paid"), rules=rules)
        assert [column(model, c) for c in range(paid + 1)] == [
            column(asked, c) for c in range(paid + 1)]


@pytest.mark.parametrize("dtype", ["object", "str", "string", "category",
                                   "string[pyarrow]"])
def test_many_rows_of_any_kind_of_text(qtbot, dtype):
    size = pandas_model.SORT_AT_ONCE_ROWS + 1
    cells = [f"£{n:,}" for n in range(size, 0, -1)]
    cells[5:7] = None, "n/a"
    table = pd.DataFrame({"paid": pd.Series(cells, dtype=dtype)})
    model = PandasModel(table)
    model.sort(0, UP)
    assert model.is_sorting() and column(model, 0, 2) == cells[:2]
    in_order(qtbot, model)
    small = table_sort.sorted_frame(table, "paid")
    assert list(model.dataframe().index) == list(small.index)
    if dtype != "category":
        assert column(model, 0, 3) == ["£1", "£2", "£3"]


@pytest.mark.parametrize("rows", [0, 1])
def test_no_rows_or_one(rows):
    model = PandasModel(TABLE[:rows])
    model.sort(1, UP)
    assert not model.is_sorting() and model.rowCount() == rows


class TestTotalsOfText:
    """What a total such as `due total max` reads of a big table is read on
    that thread too: 200,000 timestamps held the window for 0.8 s."""
    PAID = pd.DataFrame({
        "due": ["03/04/2026 10:15", "05/02/2026 09:00", "01/06/2026 08:30",
                "02/03/2026 07:45"],
        "team": ["b", "a", "b", "a"], "n": [3, 1, 2, 4]})
    LAST, LAST_BY_MONTH = "01/06/2026 08:30", "05/02/2026 09:00"

    @pytest.fixture
    def read(self, reading, monkeypatch):
        """As `reading`, of the text that is read for totals."""
        from flograph.core import table_totals

        seen, fit = Reading(), table_totals._fit

        def _fit(series, how, column=""):
            if series.name == "due":
                seen(series.astype(object)[:0].rename("due"))
            return fit(series, how, column)
        monkeypatch.setattr(table_totals, "_fit", _fit)
        yield seen
        seen.go.set()

    @staticmethod
    def totals(model):
        return [special.values.get("due") for special in
                map(model.special_at, range(model.rowCount())) if special]

    def comes(self, qtbot, model, want):
        qtbot.waitUntil(lambda: self.totals(model) == want, timeout=20_000)

    def test_it_is_blank_until_then(self, qtbot, read):
        read.go.clear()
        model = PandasModel(self.PAID, rules=parse_rules(
            "due total max\nn total sum"))
        assert self.totals(model) == [None]
        assert model.special_at(4).values["n"] == 10     # no text to read
        assert not model.is_sorting()
        shown = []
        model.dataChanged.connect(
            lambda first, last: shown.append((first.row(), last.row())))
        with qtbot.assertNotEmitted(model.modelReset):   # nothing scrolls
            read.go.set()
            self.comes(qtbot, model, [self.LAST])
        assert shown == [(0, 4)]
        assert [main for _, main, _ in read.columns] == [False]

    def test_with_the_rows_in_another_order(self, qtbot, read):
        model = PandasModel(self.PAID, rules=parse_rules(
            "due total max\ngroup team\nsubtotal below\nn sort asc"))
        in_order(qtbot, model)
        by_group = [t for t in self.totals(model) if t]
        assert by_group == ["02/03/2026 07:45", self.LAST, self.LAST]
        assert len(read.columns) == 1
        model.sort(2, DOWN)
        in_order(qtbot, model)
        assert column(model, 2, 3) == ["", "4", "1"]
        assert [t for t in self.totals(model) if t] == by_group
        assert model.toggle_group(0)                # reads nothing again
        assert len(read.columns) == 2
        assert not any(main for _, main, _ in read.columns)

    def test_a_group_folded_and_rules_changed_meanwhile(self, qtbot, read):
        read.go.clear()
        model = PandasModel(self.PAID, rules=parse_rules(
            "due total max\ngroup team"))
        assert model.toggle_group(0)
        read.go.set()
        self.comes(qtbot, model, [self.LAST, "02/03/2026 07:45", self.LAST])
        assert model.special_at(0).collapsed
        read.go.clear()
        model.set_rules(parse_rules("due total min\ngroup team"))
        model.set_rules(parse_rules("n total sum\ngroup team"))
        model.set_rules(parse_rules("due total min\ngroup team\n"))
        read.go.set()
        self.comes(qtbot, model, ["03/04/2026 10:15", "05/02/2026 09:00",
                                  "05/02/2026 09:00"])
        assert not any(main for _, main, _ in read.columns)

    @pytest.mark.parametrize("rules", ["due total max",
                                       "due total max\nn sort asc"])
    @pytest.mark.parametrize("at_once", [True, False])
    def test_it_goes_by_the_flows_date_order(
            self, qtbot, reading, monkeypatch, within, rules, at_once):
        """Without a sort beside it, it stayed as it was read first."""
        if at_once:
            monkeypatch.setattr(pandas_model, "SORT_AT_ONCE_ROWS", 4)
        graph = Graph()
        model = PandasModel(self.PAID, parent=within(graph),
                            rules=parse_rules(rules))
        self.comes(qtbot, model, [self.LAST])
        for order, want in [("month", self.LAST_BY_MONTH),
                            ("day", self.LAST), ("month", self.LAST_BY_MONTH)]:
            QApplication.processEvents()
            graph.set_date_order(order)
            self.comes(qtbot, model, [want])

    def test_the_order_changed_while_it_reads(self, qtbot, read, within):
        graph = Graph()
        read.go.clear()
        model = PandasModel(self.PAID, parent=within(graph),
                            rules=parse_rules("due total max"))
        qtbot.waitUntil(lambda: bool(read.columns))
        graph.set_date_order("month")
        shown = []
        model.dataChanged.connect(lambda *_: shown.append(self.totals(model)))
        read.go.set()
        self.comes(qtbot, model, [self.LAST_BY_MONTH])
        assert shown == [[self.LAST_BY_MONTH]]

    def test_a_table_that_is_gone_by_then(self, qtbot, read):
        read.go.clear()
        model = PandasModel(self.PAID, rules=parse_rules("due total max"))
        model.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        read.go.set()
        assert wait_idle()
        QApplication.processEvents()
