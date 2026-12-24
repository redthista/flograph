"""Click-a-header-to-sort for the data tables and the Table-node grid.

Two things under test: the dtype sniffing that lets an object column of
date-text or number-text sort as dates or numbers rather than as strings,
and the asc -> desc -> clear click cycle (kept apart from a rename
double-click by a short timer).
"""
import pandas as pd
import pyarrow as pa
import pytest
from PySide6.QtCore import Qt

from flograph.core import dates
from flograph.core import table_sort as core_table_sort
from flograph.ui import table_sort
from flograph.ui.data_table import DataTableView
from flograph.ui.inspector.pandas_model import PandasModel
from flograph.ui.table_sort import HeaderSortCycler, pandas_sort_key


def _column(model, col):
    return [model.data(model.index(r, col), Qt.DisplayRole)
            for r in range(model.rowCount())]


class TestPandasSortKey:
    def test_native_numeric_column_passes_through(self):
        s = pd.Series([3, 1, 2])
        assert pandas_sort_key(s) is s

    @pytest.mark.parametrize("cells, order", [
        (["b", "a", None, "C"], ["a", "b", "C"]),
        (["£3", "£20", "£1"], ["£1", "£3", "£20"]),
        (["10", "9", None], ["9", "10"])])
    @pytest.mark.parametrize("dtype", [
        object, "string", pd.ArrowDtype(pa.string())])
    def test_text_of_any_kind_is_put_in_order(self, cells, order, dtype):
        """An Arrow column of words took itself for numbers, and stayed."""
        frame = pd.DataFrame({"a": pd.Series(cells, dtype=dtype)})
        at = core_table_sort.sort_positions(frame, 0)
        assert frame["a"].iloc[at].dropna().tolist() == order

    def test_object_column_of_number_text_sorts_numerically(self):
        df = pd.DataFrame({"v": ["10", "9", "100", "2"]})
        model = PandasModel(df)
        model.sort(0, Qt.AscendingOrder)
        assert _column(model, 0) == ["2", "9", "10", "100"]

    def test_object_column_of_date_text_sorts_chronologically(self):
        df = pd.DataFrame({"d": ["5 Jan 2024", "12 Mar 2023", "1 Feb 2024"]})
        model = PandasModel(df)
        model.sort(0, Qt.AscendingOrder)
        assert _column(model, 0) == ["12 Mar 2023", "5 Jan 2024", "1 Feb 2024"]

    def test_real_datetime_column_sorts_chronologically(self):
        df = pd.DataFrame({"d": pd.to_datetime(
            ["2024-05-01", "2023-01-01", "2024-01-15"])})
        model = PandasModel(df)
        model.sort(0, Qt.DescendingOrder)
        assert _column(model, 0)[0].startswith("2024-05-01")

    def test_plain_text_sorts_case_insensitively(self):
        df = pd.DataFrame({"t": ["banana", "Apple", "cherry"]})
        model = PandasModel(df)
        model.sort(0, Qt.AscendingOrder)
        assert _column(model, 0) == ["Apple", "banana", "cherry"]

    @pytest.mark.parametrize("cells, order", [
        (["10", "", "9", " ", "100"], ["9", "10", "100", "", " "]),
        (["12 Mar 2024", "", "5 Jan 2024", ""],
         ["5 Jan 2024", "12 Mar 2024", "", ""]),
        (["Jul 2026", "", "Apr 2026"], ["Apr 2026", "Jul 2026", ""]),
        ([""] * 1500 + ["10", "9"], ["9", "10", ""]),
        (["b", "", "A"], ["", "A", "b"]), (["", " "], ["", " "])])
    def test_empty_text_is_no_sign_of_words(self, cells, order):
        model = PandasModel(pd.DataFrame({"v": cells}))
        model.sort(0, Qt.AscendingOrder)
        assert _column(model, 0)[:len(order)] == order

    @pytest.mark.parametrize("order", [
        ["8:05", "9:30", "10:00"], ["8am", "11 am", "1 pm"],
        ["2 days", "10 days"], ["3:20:00", "26:10:00"],
        ["9 days, 1:00:00", "10 days, 0:30:00"], ["9 kg", "10 kg", "100 kg"],
        ["2nd", "3rd", "10th"], ["Jan", "Feb", "Mar", "Apr"],
        ["JANUARY", "FEBRUARY"], ["2 Jan", "10 Jan", "1 Feb"],
        ["Jan 02", "Jan 31", "Feb 01"], ["Thu 8 Jan", "Sun 1 Feb"],
        ["Dec-25", "Jan-26", "Apr-26"], ["2025 Feb", "2025 Apr"],
        ["Q4 2025", "Q1 2026"], ["£30", "£400", "£1,200"],
        ["9%", "50%", "100%"], ["30", "400", "1,200"], ["3,5", "12,25"],
        ["9"] * 40 + ["10", "1,200", "1,300"], ["10 High Street", "9 High Street"],
        ["A10", "A9"], ["10-20", "5-10"], ["10 kg", "9 lb"],
        ["1st", "Lord's"], ["March", "Mason", "May"]])
    def test_what_is_plainly_an_amount_or_a_time_goes_by_it(self, order):
        model = PandasModel(pd.DataFrame({"v": order[::-1]}))
        model.sort(0, Qt.AscendingOrder)
        assert _column(model, 0) == order

    def test_mixed_object_column_below_threshold_stays_textual(self):
        # only half parse as numbers -> sort as text, "10" < "9" lexically
        df = pd.DataFrame({"v": ["10", "9", "abc", "def"]})
        model = PandasModel(df)
        model.sort(0, Qt.AscendingOrder)
        assert _column(model, 0) == ["10", "9", "abc", "def"]


class TestPandasModelSort:
    def test_clear_restores_original_order(self):
        df = pd.DataFrame({"n": [3, 1, 2], "label": ["c", "a", "b"]})
        model = PandasModel(df)
        model.sort(0, Qt.AscendingOrder)
        assert _column(model, 1) == ["a", "b", "c"]
        model.sort(0, None)
        assert _column(model, 1) == ["c", "a", "b"]

    def test_source_frame_is_not_mutated(self):
        df = pd.DataFrame({"n": [3, 1, 2]})
        model = PandasModel(df)
        model.sort(0, Qt.AscendingOrder)
        assert list(df["n"]) == [3, 1, 2]

    def test_dataframe_accessor_reflects_the_sorted_view(self):
        df = pd.DataFrame({"n": [3, 1, 2]})
        model = PandasModel(df)
        model.sort(0, Qt.AscendingOrder)
        assert list(model.dataframe()["n"]) == [1, 2, 3]

    def test_nan_sorts_last_either_direction(self):
        df = pd.DataFrame({"n": [2.0, float("nan"), 1.0]})
        model = PandasModel(df)
        model.sort(0, Qt.AscendingOrder)
        assert _column(model, 0)[-1] == "NaN"
        model.sort(0, Qt.DescendingOrder)
        assert _column(model, 0)[-1] == "NaN"

    def test_duplicate_column_labels_do_not_crash_the_sort(self):
        # a bad join/concat can leave two columns called the same thing;
        # sort_values(by="x") raises on that, so we sort by position.
        df = pd.DataFrame([[3, "a"], [1, "c"], [2, "b"]])
        df.columns = ["x", "x"]
        model = PandasModel(df)
        model.sort(0, Qt.AscendingOrder)
        assert _column(model, 0) == ["1", "2", "3"]
        assert _column(model, 1) == ["c", "b", "a"]   # column 1 rode along

    def test_a_failing_sort_key_leaves_the_rows_untouched(self, monkeypatch):
        df = pd.DataFrame({"v": ["10", "9", "100", "2"]})
        model = PandasModel(df)
        monkeypatch.setattr(
            "flograph.ui.table_sort.pandas_sort_key",
            lambda s: (_ for _ in ()).throw(RuntimeError("boom")))
        model.sort(0, Qt.AscendingOrder)          # must not raise
        assert _column(model, 0) == ["10", "9", "100", "2"]

    def test_huge_text_date_column_sorts_lexically_not_by_parsing(
            self, monkeypatch):
        # the ceiling lives with the key function, which is core now
        monkeypatch.setattr(core_table_sort, "_MAX_TEXT_DATE_ROWS", 3)
        df = pd.DataFrame(
            {"d": ["2024-01-02", "2024-01-01", "2024-01-03", "2024-01-04"]})
        key = pandas_sort_key(df["d"])
        # a plain string key, not a per-element datetime64 parse
        assert not pd.api.types.is_datetime64_any_dtype(key)
        assert pd.api.types.is_string_dtype(key)
        model = PandasModel(df)
        model.sort(0, Qt.AscendingOrder)
        assert _column(model, 0) == [           # ISO text still orders right
            "2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04"]

    def test_pandas_sort_key_never_raises(self, monkeypatch):
        def blow_up(*a, **k):
            raise ValueError("more than one time zone, for one")
        monkeypatch.setattr(dates, "to_dates", blow_up)
        s = pd.Series(["5 Jan 2024", "12 Mar 2023", "1 Feb 2024"])
        key = pandas_sort_key(s)                  # falls back, no exception
        assert list(key) == ["5 jan 2024", "12 mar 2023", "1 feb 2024"]


class TestHeaderSortCycler:
    def _make(self, qtbot):
        view = DataTableView()
        qtbot.addWidget(view)
        view.setModel(PandasModel(
            pd.DataFrame({"n": [3, 1, 2]}), parent=view))
        return view

    def test_three_clicks_cycle_asc_desc_clear(self, qtbot):
        view = self._make(qtbot)
        modes = []
        view._sort_cycler.sortRequested.connect(
            lambda _c, m: modes.append(m))
        header = view.horizontalHeader()
        for _ in range(3):
            with qtbot.waitSignal(view._sort_cycler.sortRequested,
                                  timeout=2000):
                header.sectionClicked.emit(0)
        assert modes == ["asc", "desc", "clear"]
        assert _column(view.model(), 0) == ["3", "1", "2"]  # back to source

    def test_double_click_suppresses_the_sort(self, qtbot):
        view = self._make(qtbot)
        fired = []
        view._sort_cycler.sortRequested.connect(lambda *_: fired.append(1))
        header = view.horizontalHeader()
        header.sectionClicked.emit(0)
        header.sectionDoubleClicked.emit(0)   # arrives before the timer
        qtbot.wait(400)
        assert fired == []

    def test_switching_column_restarts_at_ascending(self, qtbot):
        view = DataTableView()
        qtbot.addWidget(view)
        view.setModel(PandasModel(
            pd.DataFrame({"a": [2, 1], "b": [1, 2]}), parent=view))
        modes = []
        view._sort_cycler.sortRequested.connect(
            lambda _c, m: modes.append(m))
        header = view.horizontalHeader()
        with qtbot.waitSignal(view._sort_cycler.sortRequested):
            header.sectionClicked.emit(0)
        with qtbot.waitSignal(view._sort_cycler.sortRequested):
            header.sectionClicked.emit(1)
        assert modes == ["asc", "asc"]
