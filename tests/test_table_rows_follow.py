"""What is typed in a Table beside a row of its input stays with that row
(core/sheet/rows.py): next month's file has a region more, a slicer above
shows two of them, the report before sorts another way. The step's run and
the grid that shows it have to agree each time."""
import json
import random
import re

import pandas as pd
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QUndoStack

from flograph.core import Graph, NodeRegistry, compile_run
from flograph.core.sheet import evaluate_sheet, parse_sheet, sheet_to_dict
from flograph.core.sheet.schema import ColumnSpec
from flograph.engine.cache import OutputCache
from flograph.engine.introspect import merged_linked_sheet
from flograph.ui.spreadsheet.binding import (
    commit_edit, describe_pending, draft_of, set_mode, shown_sheet, submit)
from tests.conftest import FakeContext

REGISTRY = NodeRegistry()
REGISTRY.load_builtins()
TABLE = REGISTRY.get("flograph.io.table")
RUN = compile_run(TABLE.source, "table-rows")


def plain(value):
    """A cell of either side, to compare: 2.0 is 2, and nothing is None."""
    if value is None or value == "" or value != value:
        return None
    return int(value) if isinstance(value, float) and value % 1 == 0 else value


class Flow:
    """A step, the Table it feeds, and what its result is this time."""

    def __init__(self, given: pd.DataFrame, **own) -> None:
        self.graph, self.stack, self.cache = Graph(), QUndoStack(), OutputCache()
        self.source = self.graph.add_node(REGISTRY.instantiate("flograph.io.table"))
        self.table = self.graph.add_node(REGISTRY.instantiate("flograph.io.table"))
        self.graph.connect(self.source.id, "table", self.table.id, "table")
        self.give(given)
        if own:
            self.edit(lambda sheet: self._add(sheet, own))

    @staticmethod
    def _add(sheet, own) -> None:
        for name, cells in own.items():
            sheet.columns.append(ColumnSpec(name))
            for r, row in enumerate(sheet.rows):
                row.append(cells.format(r + 1) if isinstance(cells, str) else cells[r])

    def give(self, given: pd.DataFrame) -> "Flow":
        self.given = given.reset_index(drop=True)
        self.cache.set(self.source.id, {"table": self.given}, 0.01)
        return self

    def known_by(self, columns: str) -> "Flow":
        self.graph.set_param(self.table.id, "known_by", columns)
        return self

    def grid(self):
        return parse_sheet(shown_sheet(self.graph, self.cache, self.table.id)).copy()

    def edit(self, change) -> "Flow":
        sheet = self.grid()
        change(sheet)
        commit_edit(self.graph, self.stack, self.table.id, sheet_to_dict(sheet))
        return self

    def type(self, row: int, column: str, text: str) -> "Flow":
        return self.edit(lambda sheet: sheet.set_cell(row, sheet.column_names().index(column), text))

    def type_again(self, row: int, column: str) -> bool:
        """The text that the cell has, typed in the grid once more. Was that
        an edit?"""
        from flograph.ui.spreadsheet import SheetModel
        model, had = SheetModel(), self.stack.count()
        model.set_sheet(shown_sheet(self.graph, self.cache, self.table.id))
        model.sheet_edited.connect(lambda data: commit_edit(self.graph, self.stack, self.table.id, data))
        at = model.index(row, model.sheet.column_names().index(column))
        assert model.setData(at, model.data(at, Qt.EditRole))
        return self.stack.count() > had

    @property
    def stored(self):
        return parse_sheet(self.table.params["data"])

    def run(self) -> pd.DataFrame:
        self.said = FakeContext(dict(self.table.params))
        return RUN(self.said, table=self.given)

    def column(self, name: str) -> list:
        """What a run sends on in that column, which the grid shows too."""
        sent = [plain(value) for value in self.run()[name]]
        sheet = parse_sheet(merged_linked_sheet(self.graph, self.cache, self.table.id))
        at = sheet.column_names().index(name)
        if len(self.given):
            assert [plain(row[at]) for row in evaluate_sheet(sheet).values] == sent
        return sent

    def beside(self, name: str, *by: str) -> dict:
        """{the text of a row: what is beside it in that column}."""
        by = by or ("Region",)
        return dict(zip(zip(*(self.given[key].astype(str) for key in by)) if len(by) > 1
                        else self.given[by[0]], self.column(name)))


def frame(**columns) -> pd.DataFrame:
    return pd.DataFrame(columns)


def said(flow: Flow, *words) -> bool:
    """One remark, short enough to be kept whole, with these words in it."""
    (line,) = flow.said.losses
    assert all(word in line for word in words) and len(line) <= 300, line
    return True


def kept(flow: Flow, *words) -> bool:
    """No remark, for there is nothing to do. The Log has what is kept."""
    (line,) = [line for line in flow.said.logs if "doesn't have now" in line]
    assert not flow.said.losses and all(word in line for word in words), (flow.said.losses, line)
    return True


def choose(column: str) -> str:
    return f"choose '{column}' under Rows are known by."


REGIONS = frame(Region=["East", "North", "West"], Sales=[100, 200, 300])
BUDGET = {"East": 11, "North": 22, "West": 33}


def budgets(given=REGIONS, **more) -> Flow:
    return Flow(given, Budget=["11", "22", "33"], **more)


# ------------------------------------------------------ the input's rows

NEXT = {
    "one more on top": frame(Region=["Centre", "East", "North", "West"], Sales=[50, 120, 220, 320]),
    "one more at the end": frame(Region=["East", "North", "West", "Zone"], Sales=[120, 220, 320, 50]),
    "one fewer": frame(Region=["East", "West"], Sales=[120, 320]),
    "another order": frame(Region=["West", "East", "North"], Sales=[320, 120, 220]),
    "the same": REGIONS,
    "other figures": REGIONS.assign(Sales=[1, 2, 3]),
    "figures with decimals": REGIONS.assign(Sales=[100.5, 200.0, 300.25])[::-1],
    "a column more": REGIONS.assign(Units=7)[["Units", "Sales", "Region"]][::-1],
    "a column renamed": REGIONS.rename(columns={"Sales": "Net"})[::-1],
    "the regions' column renamed": REGIONS.rename(columns={"Region": "Area"})[::-1],
    "the figures gone": REGIONS[["Region"]][::-1]}


@pytest.mark.parametrize("change", NEXT)
def test_what_is_typed_goes_with_its_row(change):
    flow = budgets(Twice="=[@Budget]*2").give(NEXT[change])
    names = "Area" if "Area" in flow.given else "Region"
    assert flow.beside("Budget", names) == {region: BUDGET.get(region) for region in flow.given[names]}
    assert flow.beside("Twice", names) == {region: 2 * BUDGET.get(region, 0) for region in flow.given[names]}
    assert not flow.said.losses and (change != "one fewer" or kept(flow, "1 value typed in 'Budget'", "'22' beside 'North'"))


def test_a_row_that_is_gone_and_comes_back():
    flow = budgets()
    flow.give(REGIONS[:2])
    assert flow.beside("Budget") == {"East": 11, "North": 22}
    gone = "1 value typed in 'Budget' is for rows that the input doesn't have now, such as '33' beside 'West'. The table keeps it"
    assert kept(flow, gone)
    flow.type(0, "Budget", "12").type(1, "Budget", "")       # an edit doesn't let go of it
    assert flow.beside("Budget") == {"East": 12, "North": None} and kept(flow, gone)
    flow.give(NEXT["one more on top"])
    assert flow.beside("Budget") == {"Centre": None, "East": 12, "North": None, "West": 33} and not flow.said.losses


def test_nothing_at_all_this_month():
    flow = budgets(Share="=B{0}/$B$1", Named="=B{0}/TOP").edit(lambda sheet: sheet.names.update(TOP="$B$1"))
    flow.give(REGIONS[:0])
    assert flow.column("Budget") == [] and kept(flow, "3 values typed in 'Budget'")
    grid = flow.grid()
    assert grid.n_rows == 1 and grid.rows[0][2] == ""        # and not East's beside a blank row
    flow.edit(lambda sheet: setattr(sheet.columns[2], "width", 222))
    flow.type(0, "Budget", "7")
    flow.give(REGIONS)
    assert flow.beside("Budget") == BUDGET and flow.grid().columns[2].width == 222
    assert kept(flow, "1 value typed in 'Budget' is for rows that the input doesn't have now, such as '7'. ")


def test_only_a_file_that_uses_it_is_written_another_way():
    flow = budgets()
    assert set(sheet_to_dict(flow.stored)) == {"version", "columns", "rows", "wired", "known"}
    assert flow.stored.rows == [["East", "100", "11"], ["North", "200", "22"], ["West", "300", "33"]]


# ------------------------------------------------- which row is which

CHOOSE = "choose the columns that name each row under Rows are known by."
ORDERS = frame(Order=[101, 102, 103, 104], Customer=["Ann", "Bob", "Ann", "Cid"],
               State=["open", "open", "open", "open"], Total=[5, 6, 7, 8])


def test_an_order_whose_state_changed():
    now = ORDERS.assign(State=["paid", "open", "open", "paid"], Total=[5, 9, 7, 8]).iloc[[3, 2, 1, 0]]
    for orders in (ORDERS["Order"], ["A-1", "A-2", "A-3", "A-4"]):
        flow = Flow(ORDERS.assign(Order=orders), Note=["a", "b", "c", "d"])
        flow.give(now.assign(Order=list(orders)[::-1]))
        assert flow.column("Note") == ["d", "c", "b", "a"] and not flow.said.losses
        flow.known_by("Order")
        assert flow.column("Note") == ["d", "c", "b", "a"] and not flow.said.losses


def test_only_the_column_that_was_chosen_counts():
    given = frame(Order=[101, 102], Code=["a", "b"], Kind=["x", "x"], State=["open", "sent"])
    flow = Flow(given, Note=["1", "2"]).give(given.assign(Code=["b", "a"], State=["paid", "paid"]))
    assert flow.column("Note") == [1, 2] and not flow.said.losses
    assert flow.known_by("Code").column("Note") == [2, 1] and not flow.said.losses
    flow.known_by("").give(flow.given[::-1])
    assert flow.column("Note") == [2, 1] and not flow.said.losses


def test_another_column_in_the_place_of_one():
    """It says nothing of which row is which, and the others do."""
    given = frame(Region=["East", "North", "West"], Head=["Ann", "Bob", "Cid"], Sales=[1, 2, 3])
    now = frame(Region=["West", "East", "North"], Site=["Rom", "Ulm", "Bonn"], Sales=[3, 4, 5])
    assert budgets(given).give(now).beside("Budget") == BUDGET
    # the same one with another name still does
    twice = given.assign(Region="East")
    flow = budgets(twice).give(twice[::-1].rename(columns={"Head": "Lead"}).assign(Sales=[7, 8, 9]))
    assert flow.column("Budget") == [33, 22, 11] and not flow.said.losses


def test_the_same_customers_in_another_month():
    flow = Flow(frame(Customer=["Ann", "Bob"], Month=["2026-01", "2026-01"], Total=[5, 6]), Note=["a", "b"])
    flow.give(frame(Customer=["Bob", "Ann"], Month=["2026-02", "2026-02"], Total=[7, 8]))
    assert flow.column("Note") == ["b", "a"] and not flow.said.losses


WAYS = {"dates as text, then as dates": (["15/01/2026", "15/02/2026", "15/03/2026"], pd.to_datetime(["2026-01-15", "2026-02-15", "2026-03-15"])),
        "amounts as text, then as numbers": (["1,200.50", "80.00", "9.00"], [1200.5, 80, 9]),
        "numbers, then amounts as text": ([1200.0, 80.0, 9.5], ["1,200.00", "80.00", "9.50"]),
        "dates as text, both times": (["2026-01-15", "2026-02-15", "2026-03-15"], ["15/01/2026", "15/02/2026", "15/03/2026"]),
        "amounts as text, both times": (["1,200.00", "80.00", "9.50"], ["1200", "80", "9.5"]),
        "codes": (["0815", "0816", "0817"], ["0815", "0816", "0817"]),
        "long numbers": ([20260000000000001, 20260000000000002, 20260000000000003], ["20260000000000001", "20260000000000002", "20260000000000003"])}


@pytest.mark.parametrize("way", WAYS)
def test_the_same_cells_written_another_way(way):
    then, now = WAYS[way]
    flow = Flow(frame(Kind=["x"] * 3, Key=then, Net=[1, 2, 3]), Note=["a", "b", "c"])
    flow.give(frame(Kind=["x"] * 3, Key=now, Net=[4, 5, 6])[::-1])
    flow.known_by("Key")
    assert flow.column("Note") == ["c", "b", "a"] and not flow.said.losses
    flow.give(flow.given.assign(Net=[3, 2, 1])).known_by("")
    if "both times" not in way:                 # all the cells are the same
        assert flow.column("Note") == ["c", "b", "a"] and not flow.said.losses


def test_rows_that_are_the_same_stay_in_their_order():
    given = frame(Item=["Pen", "Pen", "Ink"], Qty=[1, 1, 1])
    flow = Flow(given, Note=["a", "b", "c"])
    assert flow.give(given.iloc[[2, 0, 1]]).column("Note") == ["c", "a", "b"] and not flow.said.losses
    # one of the two pens is gone, and nobody can tell which
    assert flow.give(given[1:]).column("Note") == ["a", "c"] and said(flow, "1 row with something of yours", "can't be told from others", "such as 'Pen'", CHOOSE)
    # the table never saw the column that tells them apart
    flow.give(given.assign(Colour=["red", "blue", "red"])[["Colour", "Item", "Qty"]])
    assert flow.column("Note") == ["a", "b", "c"] and not flow.said.losses
    assert flow.give(flow.given.iloc[[2, 1, 0]]).column("Note") == ["c", "a", "b"] and said(flow, "such as 'Pen'", CHOOSE)


def test_rows_that_nothing_tells_apart():
    given = frame(Item=["Pen", "Pen", "Ink"], Qty=[1, 2, 3])
    flow = Flow(given, Note=["a", "b", "c"])
    flow.give(given.assign(Qty=[2, 1, 3]))
    assert flow.column("Note") == ["b", "a", "c"] and not flow.said.losses          # all the cells do
    flow.give(given.assign(Qty=[7, 8, 9])[::-1])
    assert flow.column("Note") == ["c", "a", "b"]
    assert said(flow, "2 rows with something of yours", "can't be told from others", "such as 'Pen'", CHOOSE)
    # typed for the ink, that says nothing of the pens
    flow.type(0, "Note", "C")
    assert flow.column("Note") == ["C", "a", "b"] and said(flow, "2 rows with something of yours", "such as 'Pen'")
    flow.type(1, "Note", "A").type(2, "Note", "B")
    assert flow.column("Note") == ["C", "A", "B"] and not flow.said.losses
    same = Flow(given, Note=["x", "x", "c"]).give(given.assign(Qty=[7, 8, 9])[::-1])
    assert same.column("Note") == ["c", "x", "x"] and said(same, "2 rows with something of yours", "can't be told from others")
    bare = Flow(given, Note=["", "", "c"]).give(given.assign(Qty=[7, 8, 9])[::-1])
    assert bare.column("Note") == ["c", None, None] and not bare.said.losses        # nothing beside them


def test_a_table_of_figures_only():
    given = frame(Low=[1.5, 2.5, 3.5], High=[2.5, 3.5, 9.5])
    flow = Flow(given, Note=["a", "b", "c"])
    assert flow.give(given[::-1]).column("Note") == ["c", "b", "a"] and not flow.said.losses
    assert flow.give(given + 0.25).column("Note") == ["a", "b", "c"] and said(flow, "no column tells which is which", "from the first row on")
    # one row of figures is a total, whatever it says this time
    one = Flow(given[:1], Note=["a"]).give(given[2:])
    assert one.column("Note") == ["a"] and not one.said.losses


def test_a_number_that_names_each_row():
    given = frame(Account=[4711, 5020, 6100, 8000], Net=[1, 2, 3, 4])
    flow = Flow(given, Note=["a", "b", "c", "d"]).known_by("Account")
    flow.give(frame(Account=[4000, 6100, 4711, 5020], Net=[9, 9, 9, 9]))
    assert flow.column("Note") == [None, "c", "a", "b"] and kept(flow, "such as 'd' beside '8000'")
    assert flow.known_by("").column("Note") == [None, "c", "a", "b"] and flow.stored.known == ["Account"]
    # in front of everything a number names something, whatever stands above it
    given = frame(Size=[36, 38, 44], Stock=[7, 7, 2])
    flow = Flow(given, Note=["a", "b", "c"]).give(given[1:])
    assert flow.column("Note") == ["b", "c"] and kept(flow, "1 value typed in 'Note'", "such as 'a' beside '36'")
    # a shop's number and a product's, neither of which does alone
    given = frame(Shop=[1, 1, 2, 2], Product=[7, 8, 7, 8], Net=[1, 2, 3, 4])
    flow = Flow(given, Note=["a", "b", "c", "d"]).give(given.assign(Net=[5, 6, 7, 8]).iloc[[1, 3, 0, 2]])
    assert flow.known_by("Shop, Product").column("Note") == ["b", "d", "a", "c"] and not flow.said.losses


def test_a_running_number_whose_rows_are_other_ones_now():
    """The export numbers its open items anew each time."""
    items = frame(**{"No.": [1, 2, 3, 4]}, Customer=["Acme", "Baker", "Acme", "Cobalt"],
                  Due=pd.to_datetime(["2026-08-03", "2026-08-01", "2026-07-20", "2026-08-02"]), Open=[900.5, 700.5, 400.5, 100.5])
    flow = Flow(items, Paid=["9", "7", "4", "1"])
    assert flow.stored.known == ["No."]
    # the same items, one of them paid in part
    assert flow.give(items.assign(Open=[450.5, 700.5, 400.5, 100.5])).column("Paid") == [9, 7, 4, 1] and not flow.said.losses
    # the first one is settled, and the others have moved up
    new = frame(Customer=["Delta"], Due=[pd.Timestamp("2026-08-09")], Open=[50.5])
    flow.give(pd.concat([items[1:], new]).assign(**{"No.": [1, 2, 3, 4]}))
    assert flow.column("Paid") == [9, 7, 4, 1]
    assert said(flow, "4 rows with something of yours beside them have the same 'No.' as when you typed, and nothing else", "such as '1, Acme")


def test_a_running_number_says_nothing_of_the_row():
    flow = Flow(REGIONS.assign(No=[1, 2, 3])[["No", "Region", "Sales"]], Budget=["11", "22", "33"])
    flow.give(NEXT["one more on top"].assign(No=[1, 2, 3, 4])[["No", "Region", "Sales"]])
    assert flow.beside("Budget") == {"Centre": None, **BUDGET} and not flow.said.losses


def test_blank_cells_in_the_input():
    given = frame(Region=["East", None, "West"], City=["Ost", "Rom", None], Sales=[1, 2, None])
    flow = budgets(given).give(given.assign(Sales=[4, None, 5])[::-1])
    assert flow.column("Budget") == [33, 22, 11] and not flow.said.losses
    # a row with figures alone, such as a total, has no text to know it by
    given = frame(Region=["East", None], Sales=[1, 2])
    flow = Flow(given, Budget=["11", "22"]).give(given.assign(Sales=[3, 4]))
    assert flow.column("Budget") == [11, 22] and said(flow, "1 row with something of yours", "can't be told from others")


# --------------------------------------- the column that names the rows

NAMED_BY = {
    # what the heading says: a number of a thing, and not an amount
    "Invoice No": dict(Customer=["Acme", "Bolt", "Core"], **{"Invoice No": [2041, 2043, 2044]}, Net=[50, 60, 70]),
    "Bestellnummer": dict(Kunde=["Acme", "Bolt", "Core"], Bestellnummer=[9, 4, 17], Betrag=[5, 6, 7]),
    "N\u00ba pedido": dict(Cliente=["Acme", "Bolt", "Core"], **{"N\u00ba pedido": [9, 4, 17]}, Importe=[5, 6, 7]),
    "N\u00b0 de facture": dict(Client=["Acme", "Bolt", "Core"], **{"N\u00b0 de facture": [9, 4, 17]}, Montant=[5, 6, 7]),
    "SKU": dict(Item=["Pens", "Ink", "Pads"], Stock=[4, 90, 12], SKU=["A-1", "A-2", "B-1"]),
    "ticketId": dict(Status=["open", "done", "sent"], ticketId=[7, 9, 12], Hours=[1, 3, 2]),
    # what the cells say, whatever stands above them
    "Column2": dict(Column1=["Acme", "Bolt", "Core"], Column2=["0815", "0816", "0902"], Column3=[50.5, 60.5, 70.5]),
    "Column1": dict(Column1=["Acme", "Bolt", "Core"], Column2=[50, 600, 70], Column3=[1.5, 2.5, 3.5]),
    # a number that only looks like a code is no better than a name: the one further left
    "Spalte1": dict(Spalte1=["Acme", "Bolt", "Core"], Spalte2=[2041, 2043, 2044], Spalte3=[50.5, 60.5, 70.5]),
    "Colonne1": dict(Colonne1=[2041, 2043, 2044], Colonne2=["Acme", "Bolt", "Core"], Colonne3=[50.5, 60.5, 70.5]),
    # a name before a count, a count before a date, a date before a figure
    "Region": dict(Rank=[1, 2, 3], Region=["East", "North", "West"], Sales=[900, 800, 700]),
    "No": dict(No=[1, 2, 3], Day=["2026-01-05", "2026-01-06", "2026-01-07"], Shop=["Rom", "Rom", "Ost"]),
    "Monat": dict(Umsatz=[900, 800, 700], Monat=["Jan", "Feb", "M\u00e4rz"], Wetter=["gut", "gut", "schlecht"]),
    "KW": dict(Stunden=[38, 40, 36], KW=[31, 32, 33]),
    # two of them, where none does alone
    "Order, Line": dict(Order=[7, 7, 8], Line=[1, 2, 1], Item=["Pens", "Ink", "Pens"], Qty=[5, 5, 9]),
    "Region, Item": dict(Region=["East", "East", "West"], Item=["Pens", "Ink", "Pens"], Sales=[1, 2, 9]),
    # of two alike the one further left, and the figure if there is nothing else
    "First": dict(First=["Ann", "Ben", "Cleo"], Second=["x", "y", "z"]),
    "Size": dict(Size=[36, 38, 44], Net=[1.5, 2.5, 3.5]),
    # all the text there is, if some rows are the same in it
    "Name, Team": dict(Name=["Ann", "Ann", "Ben"], Team=["A", "A", "B"], Pay=[1.5, 2.5, 3.5]),
    "": dict(Low=[1.5, 2.5, 3.5], High=[2.5, 3.5, 9.5])}


@pytest.mark.parametrize("known", NAMED_BY)
def test_the_column_that_names_the_rows(known):
    flow = Flow(frame(**NAMED_BY[known]), Note=["", "x", ""])
    assert flow.stored.known == list(filter(None, known.split(", ")))


#: Lists as two people wrote them who didn't know how flograph chooses, with
#: the columns by which they would name a row: what the list is, those columns,
#: and then four of its rows, column by column.
SIXTY_LISTS = """
Open purchase order lines | Order, Line | Order: 4500011300; 4500011307; 4500011307; 4500011349 | Line: 30; 10; 20; 10 | Still to come: 200; 1000; 500; 50 | Due: 2026-10-09; 2026-09-18; 2026-10-21; 2026-09-25
Deliveries expected | Supplier, Goods | Supplier: Ivory Paper; Jarvis Tools; Ivory Paper; Hallam Castings | Goods: Oil drums; Oil drums; Boards; Castings | Expected on: 2026-09-14; 2026-09-18; 2026-09-21; 2026-09-22 | Pallets: 13; 8; 4; 1
Pallets in the cold store | Pallet | Zone: -22; +2; -22; +2 | Since: 2026-07-13; 2026-07-29; 2026-08-17; 2026-09-02 | Kg: 720; 600; 480; 750 | Pallet: 340123450000670057; 340123450000670218; 340123450000670402; 340123450000670563
Work steps | Order, Step | Order: 81403; 81404; 81407; 81407 | Step: 30; 40; 20; 40 | Hours planned: 1.5; 2; 4; 8 | Hours booked: 0; 0; 0; 0
Work packages | WBS | WBS: 1.2.1; 1.2.2; 1.2.3; 1.3.4 | Package: Planning; Purchasing; Building; Testing | Plan: 54500; 6500; 57000; 7000 | Actual: 1939.33; 332.39; 8943.39; 8618.03
Mobile phones | Number | Plan: S; L; M; L | GB used: 29.9; 9; 24; 36.2 | Cost: 20.2; 50.31; 27.85; 57.09 | Number: 07700 900465; 07700 900260; 07700 900588; 07700 900424
Pool car bookings | Car, Day | Car: Zoe; Zoe; Zoe; Transit | Day: 2026-09-07; 2026-09-11; 2026-09-16; 2026-09-21 | Booked by: P. Keller; Y. Reid; C. Jensen; Y. Reid | Trip to: Bristol; Derby; Exeter; Derby
Damage to vehicles | Plate, Happened on | Plate: BX21 KLM; LK23 VAA; LK23 VAA; LK72 OPT | Happened on: 2026-06-29; 2026-07-10; 2026-08-14; 2026-08-14 | What: Mirror; Bumper; Dent door; Bumper | Estimate: 2920; 870; 1360; 330
Rooms | Room | Room: 102; 104; 105; 204 | Tenant: Sandown Tyres; Ingram Optics; Ingram Optics; Redhill Veterinary | Rent per month: 480; 420; 480; 420
Parking spaces | Space | Space: 1; 8; 9; 11 | Let to: Dahl; Vogel; Olsen;  | Rent: 45; 60; 45; 45
Risks | Risk no | Risk no: R11; R13; R05; R03 | Likelihood: 5; 2; 4; 1 | Impact: 3; 5; 2; 1 | Score: 15; 10; 8; 1
Fuel cards | Plate | Fuel card: 7001352; 7001363; 7001440; 7001462 | Plate: KE25 RTY; SD71 MNB; AP22 ZUW; YJ70 DRE | Litres: 219.73; 147.9; 117.84; 82.09 | Cost: 333.77; 224.66; 179; 124.69
Differences after the count | Article | On book: 730; 594; 684; 169 | Counted: 706; 596; 666; 144 | Difference: -24; 2; -18; -25 | Article: Mirror clip; Cam lock; LED strip 1 m; Magnetic catch
Output by line and shift | Line, Shift | Line: Line 1; Line 2; Line 2; Line 3 | Shift: Night; Late; Night; Late | Pieces: 3526; 4636; 3662; 4510 | Scrap: 50; 53; 72; 120
Clothing by colour and size | Style, Colour, Size | Style: Polo Slim; Polo Slim; Hoodie Basic; Hoodie Basic | Colour: navy; navy; black; navy | Size: S; M; S; S | Pieces: 73; 79; 67; 24
Meter readings | Meter | Meter: 48222553; 48228791; 48235029; 48238148 | Where: Flat 2; Flat 4; Lift; Garage | Reading: 86029; 79571; 31421; 4281 | Used: 74; 894; 9; 446
Best sellers | Product | Rank: 4; 9; 16; 17 | Product: Strawberry jam 340 g; Honey clear 500 g; Honey set 500 g; Pear juice 1 l | Sold: 1668; 942; 538; 457 | Turnover: 5754.6; 3249.9; 1856.1; 1576.65
Purchase requests | Number | What: Printer paper; Barcode scanner; Safety shoes; Monitor | Asked for by: Lucy Nowak; Leo Moore; Jonas Marsh; Ben Olsen | Estimate: 35; 120; 2415; 880 | Number: 890; 901; 904; 907
Returns by article and size | Article, Size | Article: Rain jacket Tarn; Fleece Fell; Fleece Fell; Shirt Brook | Size: L; S; M; S | Sold: 35; 72; 64; 122 | Sent back: 3; 6; 1; 0
What is in the tanks | Tank | Tank: T4; T5; T6; T8 | Batch: 2609-66; 2609-63; 2609-40; 2609-68 | Product: Cider; Stout; Wheat beer; Pale ale | Litres: 1410; 5630; 4880; 2060
Keys given out | Key | Door: Garage; Cellar; Main entrance; Office 2 | Key: K017; K030; K035; K040 | Given to: Felix Patel; Grace Reid; Tina Shaw; Grace Clarke | Since: 2025-10-23; 2024-12-30; 2026-06-16; 2025-02-21
Slow movers | Article no | Days without movement: 862; 800; 440; 174 | Value: 17.05; 688.95; 32.83; 238.94 | Article no: 3011085; 3012181; 3011222; 3011496
Stock by warehouse | Warehouse, Article | Warehouse: Main; East; East; Overflow | Article: P-1055; P-1042; P-1204; P-1055 | Qty: 469; 7; 321; 374 | Value: 3886; 45; 321; 3098.86
VAT by country | Country | Country: Germany; Italy; Poland; Spain | VAT %: 19; 22; 23; 21 | Net sales: 57443.49; 3881.6; 22161; 226883.32 | VAT: 10914.26; 853.95; 5097.03; 47645.5
Stock list | Description | Article: 20011; 20181; 20317; 20428 | Description: Mirror clip; Door handle Oslo; Push latch; Magnetic catch | Qty: 41; 51; 341; 4
Anniversaries | Name | Joined: 2006-06-07; 1991-06-24; 2001-07-20; 2016-08-11 | Years: 20; 35; 25; 10 | Name: Henry Schmidt; Zoe Reid; Helen Vogel; Maria Olsen
Hours by person and project | Employee, Project | Employee: Cole, Paul; Cole, Paul; Lopez, Zoe; Lopez, Zoe | Project: Alpha; Cedar; Beacon; Cedar | Hours: 27.25; 32; 14; 21.75
Shop orders not sent yet | Order no | Order no: 100482; 100536; 100537; 100541 | Customer: M. Lang; H. Lang; M. Reid; M. Turner | Items: 4; 2; 7; 3 | Total: 10.08; 11.23; 105.36; 78.46
Spare parts | Part number | Machine: Saw; Packing line; Lathe; Press 1 | Part number: 6262-C2; 6324-A1; 6448-A2; 6479-B0 | In stock: 2; 0; 9; 1 | Minimum: 1; 4; 1; 1
Change requests | CR | Title: Larger lift; Charging points; Sound insulation; Wider ramp | Cost: 9000; 8100; 800; 5000 | State: Asked; Priced; Asked; Priced | CR: CR-015; CR-021; CR-023; CR-025
Phone list | First name, Last name | First name: Karin; Jonas; Henry; Karin | Last name: Clarke; Ivanov; Fischer; Ivanov | Department: Accounts; Sales; Sales; Accounts | Extension: 120; 225; 135; 237
After-school clubs | Day, Club | Day: Tue; Thu; Thu; Fri | Club: Chess; Coding; Drama; Chess | Led by: Mr Birch; Miss Bell; Mr Birch; Mrs Birch | Signed up: 7; 13; 6; 15
Runs this year | Runner | Runner: Kwame James; Emily Harrison; Chloe Smith; Callum Patel | Age group: 50-59; 20-39; 60+; 40-49 | Runs: 19; 12; 8; 6 | Best 5 km: 23:19; 19:38; 28:56; 28:32
Missed appointments | Date, Patient | Date: 2026-09-04; 2026-09-09; 2026-09-11; 2026-09-11 | Time: 09:10; 11:00; 10:20; 10:20 | Patient: George Murphy; Olivia Fraser; Olivia Fraser; Ruth Cook | Rebooked: no; no; yes; no
Repeat prescriptions | Patient, Medicine | Patient: Peter Davies; Priya Edwards; Carys Mensah; Carys Mensah | Medicine: Metformin; Amlodipine; Amlodipine; Metformin | Strength: 500 mg; 5 mg; 10 mg; 850 mg | Tablets: 28; 56; 28; 28
House list | Room | Room: 107; 110; 203; 208 | Type: Twin; Twin; Single; Suite | Rate: 98; 98; 72; 165 | State: occupied; to clean; clean; clean
Minibar | Room, Article | Room: 101; 101; 102; 205 | Article: Chocolate; Juice; Juice; Beer | Qty: 4; 3; 1; 2 | Price: 3.5; 3.9; 3.9; 4.8
Function rooms | Date, Room | Date: 2026-09-26; 2026-10-03; 2026-10-04; 2026-10-04 | Room: Library; Ballroom; Ballroom; Garden room | Occasion: Wedding; Wedding; Company dinner; Christening | Deposit: 0; 250; 250; 250
Subsidy for bus routes | Route | Route: 4; 18; 21; 40 | To: Upton; Netherby; Upton; Netherby | Passengers: 6025; 2405; 7557; 354 | Subsidy: 15000; 12750; 8250; 10500
Garages let by the council | Street, Garage | Street: Beech Grove; Fern Bank; Fern Bank; Mill Lane | Garage: 9; 6; 7; 2 | Rent per month: 48.5; 52; 52; 48.5 | Paid until: ; 2026-04-30; 2026-03-31; 2026-02-28
Village shop price list | Article | Article: Butter; Milk; Coffee; Bleach | Unit: 250 g; 2 l; 200 g; 750 ml | Price: 6.59; 4.09; 4.39; 6.39
Freezer samples | Box, Position | Box: 11; 11; 12; 12 | Position: A3; C4; A2; A3 | Contents: urine; serum; urine; urine | Volume ml: 1.8; 0.5; 1.8; 1
House plants | Room, Plant | Room: Bathroom; Living room; Living room; Bedroom | Plant: Fern; Orchid; Aloe; Orchid | Last watered: 2026-09-07; 2026-09-06; 2026-08-30; 2026-09-01
Kindergarten Gruppen | Nachname, Vorname | Nachname: Schneider; Hofmann; Schwarz; Schwarz | Vorname: Heinz; Moritz; Karl; Moritz | Geburtstag: 2023-05-19; 2023-05-24; 2021-03-25; 2022-08-08 | Mittagessen: ja; nein; ja; ja
Alumnos de la academia | Nombre, Apellidos | Nombre: Diego; Alba; Mateo; Alba | Apellidos: Vázquez; Pérez; Vázquez; Álvarez | Nivel: A2; B1; B1; B2 | Faltas: 1; 1; 1; 0
Réservations du gîte | N° | N°: 1202; 1205; 1220; 1199 | Chambre: Mansarde; Verte; Bleue; Jaune | Nuits: 2; 5; 4; 3 | Solde: 148; 450; 296; 222
Meters in the council's buildings | Meter | Building: Depot; Library; Museum; Town hall | Meter: E51960774; W89553233; W43698613; E88094766 | Reading: 40746; 84076; 41742; 84433 | Used: 3981; 2235; 6029; 583
Lockers in the sixth form corridor | Key no | Form: ; 13A; 12A; 13B | Pupil: ; Ruth Lewis; Priya Young; Wendy Morgan | Locker: 203; 205; 224; 227 | Key no: 1155; 1130; 1234; 1179
Pocket money for chores | Child, Chore | Child: Ella; Tom; Tom; Tom | Chore: Dishes; Dishes; Hoovering; Lawn | Times: 4; 1; 2; 0 | Earned: 2; 0.5; 3; 0
Complaints by ward | Ward | Ward: Abbey; Castle; Priory; St Mary's | Electors: 4541; 4799; 9067; 6723 | Bins missed: 3; 8; 29; 0 | Complaints: 6; 4; 5; 12
Suivi du budget | Libellé | Compte: 60611; 60631; 6135; 6262 | Libellé: Eau; Produits d'entretien; Locations; Téléphone | Budget: 227500; 277500; 80000; 122500 | Dépensé: 88525.02; 92488.54; 28526.19; 16581.66
Arrivals in the next fortnight | Booking | Room type: Single; Twin; Family; Double | Nights: 5; 7; 4; 3 | To pay: 441; 812.7; 392; 348.3 | Booking: R88401; R89331; R89451; R88373
Bar stock at the clubhouse | Drink, Size | Drink: Bitter; Lager; Lager; Cola | Size: keg; keg; can; can | Full: 26; 8; 42; 24 | Price: 7.99; 4; 8.99; 1.9
Weather stations | Station | Station: Reservoir; Low Farm; Ridge; Hut 7 | Rain mm: 43.3; 17.3; 0; 1.1 | Wind max: 40; 44; 17; 42 | Battery V: 12.2; 11.9; 12.6; 12.1
Food bank shelves | Item | Shelf: A1; B1; C1; C1 | Item: Jam; Soup; Biscuits; Pasta | In stock: 14; 125; 70; 47 | Wanted: 100; 80; 40; 60
Golf handicaps | Card number | Player: Khan, Ian; Davies, Carys; Cox, Colin; Hall, Colin | Index: 4.3; 7.6; 13.7; 31.1 | Rounds counted: 12; 4; 18; 8 | Card number: 1013082111; 1031289630; 1005313041; 1096427189
Field trial, wheat | Block, Treatment | Block: I; II; II; IV | Treatment: N50; N50; N100; N100 | Height cm: 20.8; 22.1; 22.3; 20.3 | Moisture %: 25; 17; 29.4; 14.8
Collecting tins | No | No: 3; 26; 7; 28 | Stands at: Red Lion; Butcher; Bakery; Vet | Last emptied: 2026-03-07; 2026-03-08; 2026-03-12; 2026-03-22 | Taken out: 52.41; 37.31; 39.2; 19.6
Physiotherapy waiting list | Hospital no | Place: 2; 6; 21; 24 | Hospital no: H653930; H239679; H493366; H826632 | Weeks waiting: 11; 9; 1; 0 | Priority: routine; soon; routine; soon
Racing pigeons | Ring | Colour: white; red; grizzle; chequer | Sex: H; C; C; H | Races: 4; 2; 8; 5 | Ring: GB25 K 03055; GB24 K 04330; GB26 K 04536; GB26 K 05941
Ticket sales | Show, Ticket | Show: Brass night; Brass night; Panto evening; Comedy club | Ticket: Full; Family; Full; Full | Sold: 12; 36; 18; 40 | Left: 68; 44; 102; 110
Almacén de bebidas | Código | Código: B0010; B0025; B0070; B0075 | Descripción: Agua 0,5 l; Zumo de piña; Sidra; Vermut | Existencias: 270; 242; 394; 216 | Precio: 10.9; 9.5; 8.9; 11.9
"""


def from_text(cells: list) -> list:
    """The cells of a column as a file would give them."""
    if all(re.fullmatch(r"-?(0|[1-9]\d*)", cell) for cell in cells):
        return [*map(int, cells)]
    if all(re.fullmatch(r"-?\d+(\.\d+)?", cell) for cell in cells) and not any(re.match(r"-?0\d", cell) for cell in cells):
        return [*map(float, cells)]
    if all(re.fullmatch(r"(\d{4}-\d\d-\d\d)?", cell) for cell in cells):
        return [*pd.to_datetime(pd.Series(cells).replace("", None))]
    return [cell or None for cell in cells]


@pytest.mark.parametrize("line", SIXTY_LISTS.strip().split("\n"), ids=lambda line: line.split(" | ")[0])
def test_the_column_by_which_a_person_would_name_the_row(line):
    _, known, *columns = line.split(" | ")
    given = {heading: from_text(cells.split("; ")) for heading, cells in (column.split(": ", 1) for column in columns)}
    flow = Flow(frame(**given), Note=["", "x", "", ""])
    assert flow.stored.known == known.split(", ")


FLATS = frame(House=["Mill Lane 1", "Mill Lane 1", "Park Road 7", "Park Road 7"], Flat=[1, 2, 1, 2], **{"Rent per month": [650, 720, 810, 690]})
CLEANED = frame(Building=["Main", "Main", "Annex", "Annex"], Room=[101, 102, 101, 102],
                **{"Last cleaned": pd.to_datetime(["2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04"])})


@pytest.mark.parametrize("given, later, known", [
    # an amount for a time is an amount and no time
    (FLATS, FLATS.assign(**{"Rent per month": [650, 745, 720, 690]}), "House, Flat"),
    (frame(Vendor=["Telekom", "Telekom", "Kline"], Subject=["Lines", "Software", "Lines"], **{"Cost this year": [480, 1200, 300]}),
     frame(Vendor=["Telekom", "Telekom", "Kline"], Subject=["Lines", "Software", "Lines"], **{"Cost this year": [499, 1200, 480]}), "Vendor, Subject"),
    # a number in front of everything names a thing, whatever stands above it
    (frame(Room=[101, 102, 103, 201], Type=["Double", "Double", "Single", "Double"], Status=["clean", "dirty", "clean", "taken"]),
     frame(Room=[101, 102, 103, 201], Type=["Double", "Double", "Single", "Double"], Status=["dirty", "clean", "taken", "clean"]), "Room"),
    # and right behind a name it does so with it, before a date
    (CLEANED, CLEANED.assign(**{"Last cleaned": pd.to_datetime(["2026-09-08", "2026-09-09", "2026-09-10", "2026-09-11"])}), "Building, Room")])
def test_what_changes_next_month_names_no_row(given, later, known):
    flow = Flow(given, Note=[f"n{r}" for r in range(len(given))])
    assert flow.stored.known == known.split(", ")
    assert flow.give(later[::-1]).column("Note") == [f"n{r}" for r in range(len(given))][::-1] and not flow.said.losses


def test_a_numbered_list_of_people_and_a_new_one_among_them():
    """Two share a surname, two a first name, and the numbers are given anew."""
    given = frame(**{"No.": [1, 2, 3, 4]}, Surname=["Adler", "Becker", "Becker", "Conrad"], **{"First name": ["Anna", "Ben", "Carla", "Anna"]})
    flow = Flow(given, Note=["a", "b", "c", "d"])
    assert flow.stored.known == ["Surname", "First name"]
    new = frame(Surname=["Bauer"], **{"First name": ["Ben"]})
    flow.give(pd.concat([given[:1], new, given[1:]]).assign(**{"No.": [1, 2, 3, 4, 5]}))
    assert flow.column("Note") == ["a", None, "b", "c", "d"] and not flow.said.losses


def test_a_figure_or_a_state_names_no_row():
    # two of one kind are taken in their order, whatever becomes of their state
    given = frame(Kind=["Pallet", "Pallet", "Crate"], Status=["ordered", "here", "here"], Pieces=[12, 40, 7])
    flow = Flow(given, Note=["a", "b", "c"])
    assert flow.stored.known == ["Kind"]
    flow.give(given.assign(Status=["here", "gone", "ordered"]))
    assert flow.column("Note") == ["a", "b", "c"]
    # but in front of everything it is what the table is about
    given = frame(Status=["open", "late", "done"], Orders=[12, 4, 31])
    assert Flow(given, Note=["a", "b", "c"]).give(given[::-1]).column("Note") == ["c", "b", "a"]
    # with only those there is no key, and the rows go by place with a remark
    given = frame(Weight=["12 kg", "9.5 kg", "20 kg"], Net=[50.5, 60.5, 70.5], Status=["open", "sent", "late"])
    flow = Flow(given, Note=["a", "b", "c"])
    assert not flow.stored.known
    flow.give(given[::-1].assign(Net=[1.5, 2.5, 3.5]))
    assert flow.column("Note") == ["a", "b", "c"] and said(flow, "no column tells which is which", "choose it under Rows are known by")


def test_a_small_number_in_common_says_nothing():
    """Next week's tours are other ones, and one has eleven stops as well."""
    def tours(day, *numbers):
        return frame(Date=pd.date_range(f"2026-09-{day:02}", periods=4), Tour=["North", "City"] * 2, Stops=numbers)
    flow = Flow(tours(7, 7, 11, 5, 8), Note=["a", "b", "c", "d"]).give(tours(14, 11, 12, 9, 4))
    assert flow.column("Note") == [None] * 4 and kept(flow, "4 values typed in 'Note'")
    flow = Flow(tours(7, 7, 1100, 5, 8), Note=["a", "b", "c", "d"]).give(tours(14, 1100, 12, 9, 4))
    assert flow.column("Note") == [None] * 4 and said(flow, "is new and has the same 'Stops'")


def test_new_numbers_for_everything_and_half_of_the_names_still_there():
    """A list of payments has numbers of its own each time it is made."""
    given = frame(Proposal=["PP-101", "PP-102", "PP-103", "PP-104"], Supplier=["Acme", "Bolt", "Core", "Dale"], Net=[50.5, 60.5, 70.5, 80.5])
    flow = Flow(given, Note=["a", "b", "", ""])
    flow.give(frame(Proposal=["PP-117", "PP-118", "PP-119", "PP-120"], Supplier=["Bolt", "Acme", "Zoll", "Yard"], Net=[1.5, 2.5, 3.5, 4.5]))
    assert flow.column("Note") == [None] * 4
    assert said(flow, "But 'Acme' is still there, with 'PP-118' as 'Proposal' now", "choose that under Rows are known by.")
    assert flow.known_by("Supplier").column("Note") == ["b", "a", None, None] and not flow.said.losses


@pytest.mark.parametrize("heading", ["Revenue", "Umsatz 2026", "Index", "Column2"])
@pytest.mark.parametrize("then, now", [([41250500, 38700120, 22100310], [43100500, 37900120, 23500310]),       # as long as a number of something
                                       ([110, 112, 115], [113, 109, 118]), ([410, 414, 415], [402, 422, 431])])       # as close together
def test_a_budget_goes_with_the_name_and_not_with_a_figure(heading, then, now):
    flow = Flow(frame(Region=["North", "South", "East"], **{heading: then}), Budget=["11", "22", "33"])
    assert flow.stored.known == ["Region"]
    flow.give(frame(Region=["East", "North", "South"], **{heading: now}))
    assert flow.column("Budget") == [33, 11, 22] and not flow.said.losses
    # and if the figure stands in front, at least under a heading that says so
    if heading not in ("Index", "Column2"):
        assert Flow(frame(**{heading: then}, Region=["North", "South", "East"]), Budget=["11", "", ""]).stored.known == ["Region"]


def test_the_column_is_chosen_with_the_first_entry_and_once():
    orders = frame(Order=[101, 102, 103], Shop=["Rom", "Ost", "Bad"], Net=[1.5, 2.5, 3.5])
    flow = Flow(orders, Note=[""] * 3)
    assert not flow.stored.known and "known" not in json.loads(flow.table.params["data"])
    before = flow.table.params["data"], flow.stack.count()
    flow.type(1, "Note", "x")
    assert flow.stored.known == ["Order"] and flow.stack.count() == before[1] + 1
    flow.stack.undo()
    assert flow.table.params["data"] == before[0]
    flow.stack.redo()
    # a better one that comes later isn't taken, nor does this one have to do
    flow.give(orders.assign(Order=[7, 7, 9])[::-1]).type(0, "Note", "y")
    assert flow.stored.known == ["Order"]
    # once it is gone, another one is
    flow = Flow(orders, Note=["x", "", ""]).give(orders.drop(columns="Order")[::-1])
    assert flow.column("Note") == [None, None, "x"] and said(flow, "The input has no 'Order' now, which named its rows", "goes by 'Shop'", "from your next entry on")
    flow.type(0, "Note", "y")
    assert flow.stored.known == ["Shop"] and flow.column("Note") == ["y", None, "x"] and not flow.said.losses


@pytest.mark.parametrize("mark", [lambda sheet: sheet.set_note(1, 2, "ask"), lambda sheet: sheet.set_cell_format(1, 2, {"fill": "#ff0000"}),
                                  lambda sheet: sheet.set_cell(1, 2, "=B2*2"), lambda sheet: sheet.row_heights.update({1: 60})])
def test_a_note_or_a_colour_is_an_entry_as_well(mark):
    flow = Flow(REGIONS, Note=[""] * 3).edit(mark)
    assert flow.stored.known == ["Region"]


def test_the_setting_goes_before_the_column_that_flograph_chose():
    orders = frame(Order=[101, 102, 103], Shop=["Rom", "Ost", "Bad"])
    flow = Flow(orders, Note=["a", "b", "c"]).give(frame(Order=[102, 103, 101], Shop=["Rom", "Ost", "Bad"]))
    assert flow.column("Note") == ["b", "c", "a"]
    assert flow.known_by("Shop").column("Note") == ["a", "b", "c"]
    assert flow.known_by("").column("Note") == ["b", "c", "a"] and not flow.said.losses
    # with one set from the start, nothing is chosen
    assert not Flow(orders).known_by("Shop").type(0, "Order", "101").stored.known


def test_what_a_slicer_hides_counts_when_the_column_is_chosen():
    """In sight the customer tells the two rows apart."""
    orders = frame(Customer=["Acme", "Bolt", "Acme"], Item=["Pens", "Ink", "Ink"])
    flow = Flow(orders, Note=[""] * 3).give(orders[:2]).type(0, "Note", "x")
    assert flow.stored.known == ["Customer", "Item"]
    assert flow.give(orders).column("Note") == ["x", None, None] and not flow.said.losses


def test_a_row_that_was_kept_twice_is_put_together():
    given = frame(Order=[101, 102], Shop=["Rom", "Ost"])
    flow = Flow(given, Note=["a", "b"], Paid=["1", ""])
    # the shop is another one, so by that the order is new, and by the number it isn't
    flow.known_by("Shop").give(given.assign(Shop=["Bad", "Ost"])).type(0, "Note", "c").type(0, "Paid", "")
    assert flow.known_by("Order").column("Note") == ["c", "b"] and flow.column("Paid") == [1, None]
    assert said(flow, "'101' has two values in 'Note'", "'c' counts, as it was typed last. If 'a' is the right one, type it there")
    flow.type(0, "Note", "both")
    assert flow.column("Note") == ["both", "b"] and flow.column("Paid") == [1, None] and not flow.said.losses
    assert flow.stored.n_rows == 2


LATHE = frame(Machine=["Lathe", "Press", "Saw"], Job=["J417", "J399", "J402"])


def jobs(*numbers) -> pd.DataFrame:
    return LATHE.assign(Job=numbers)


@pytest.mark.parametrize("back", [False, True])
def test_of_two_values_the_one_typed_last_counts(back):
    """The key was the job, and the user finds out about the machine."""
    flow = Flow(LATHE, Note=["old", "p", ""]).give(jobs("J440", "J399", "J402"))
    assert flow.stored.known == ["Job"]
    flow.type(0, "Note", "new")
    # both jobs are gone, or the first one is back
    flow.give(jobs("J417" if back else "J500", "J399", "J402")).known_by("Machine")
    for _ in range(2):
        assert flow.column("Note") == ["new", "p", None]
        assert said(flow, "'Lathe' has two values in 'Note'", "'new' counts, as it was typed last. If 'old' is the right one, type it there")
        flow.known_by("").type(2, "Note", "s").type(2, "Note", "").known_by("Machine")       # that settles nothing
    # typed last means typed, and not only seen
    flow.known_by("").type(0, "Note", "newest").known_by("Machine")
    assert flow.column("Note") == ["newest", "p", None] and said(flow, "'newest' counts, as it was typed last")
    assert flow.type_again(0, "Note")
    assert flow.column("Note") == ["newest", "p", None] and not flow.said.losses
    assert "away" not in json.loads(flow.table.params["data"])


def test_a_job_that_is_gone_from_a_machine_that_is_not():
    flow = Flow(LATHE, Note=["a", "b", "c"])
    assert flow.stored.known == ["Job"]
    flow.give(jobs("J440", "J399", "J402"))
    assert flow.column("Note") == [None, "b", "c"]
    assert said(flow, "1 value typed in 'Note'", "'a' beside 'J417'", "But 'Lathe' is still there, with 'J440' as 'Job' now", "choose that under Rows are known by.")
    assert flow.known_by("Machine").column("Note") == ["a", "b", "c"] and not flow.said.losses
    # orders that are done, of customers that are gone as well, are nothing to act on
    orders = frame(Order=["A-1", "A-2", "A-3", "A-4"], Customer=["Acme", "Bolt", "Core", "Dale"])
    flow = Flow(orders, Note=["a", "b", "c", "d"]).give(frame(Order=["A-3", "A-4", "A-5"], Customer=["Core", "Dale", "Acme"]))
    assert flow.column("Note") == ["c", "d", None] and kept(flow, "2 values typed in 'Note'")


def test_what_stayed_so_far_has_the_key():
    """In a file from before, with last month's jobs on record. The machine is
    the same in each row, and that says more than a number does."""
    data = {"version": 2, "wired": ["Machine", "Job"], "columns": [{"name": n} for n in ("Machine", "Job", "Note")],
            "rows": [["Lathe", "J417", "a"], ["Press", "J399", "b"], ["Saw", "J402", ""]]}
    for now, known in ((LATHE, "Job"), (jobs("J440", "J399", "J451"), "Machine"), (jobs("J440", "J399", "J451")[::-1], "Machine")):
        flow = Flow(now)
        flow.table.params["data"] = json.dumps(data)
        flow.type(list(now["Machine"]).index("Saw"), "Note", "c")
        assert flow.stored.known == [known]
        assert flow.beside("Note", "Machine") == {"Lathe": "a", "Press": "b", "Saw": "c"}


def test_another_warehouse_has_other_rows():
    north = frame(Article=["P-1", "P-2", "P-3"], Warehouse="North", Stock=[4, 9, 12])
    south = north.assign(Warehouse="South", Stock=[1, 2, 3])
    flow = Flow(north, Order=["10", "", "30"]).give(south)
    assert flow.column("Order") == [None] * 3
    assert said(flow, "All rows have 'South' in 'Warehouse' now, and had 'North'", "2 values typed in 'Order'", "'10' beside 'P-1", "choose 'Article' under Rows are known by.")
    flow.type(1, "Order", "7")
    assert flow.column("Order") == [None, 7, None] and flow.stored.known == ["Article", "Warehouse"] and not flow.said.losses
    assert flow.give(north).column("Order") == [10, None, 30] and not flow.said.losses
    assert flow.give(pd.concat([south, north])).column("Order") == [None, 7, None, 10, None, 30] and not flow.said.losses
    # with the column chosen by the user they are the same articles
    assert Flow(north, Order=["10", "", "30"]).known_by("Article").give(south).column("Order") == [10, None, 30]
    # a month is another one each time
    months = Flow(north.assign(Month="Jan"), Order=["10", "", "30"]).give(north.assign(Month="Feb"))
    assert months.column("Order") == [10, None, 30] and not months.said.losses


def test_a_second_warehouse_beside_the_first():
    """The article names two rows now, and the warehouse says which is which."""
    north = frame(Article=["P-1", "P-2"], Warehouse="North", Stock=[4, 9])
    flow = Flow(north, Order=["10", "20"]).give(pd.concat([north.assign(Warehouse="South"), north.assign(Stock=[5, 6])]))
    assert flow.column("Order") == [None, None, 10, 20] and not flow.said.losses


def test_a_name_that_is_gone_and_a_new_one_with_something_in_common():
    given = frame(Region=["East", "North", "West"], Manager=["Ann", "Ben", "Cleo"], Sales=[1.5, 2.5, 3.5])
    flow = budgets(given).give(given.assign(Region=["East", "Nord", "West"], Sales=[5.5, 6.5, 7.5]))
    for note in ("", "x"):
        if note:            # typed for West, it settles nothing for North
            flow.type(2, "Budget", "34")
        assert flow.column("Budget")[1] is None
        assert said(flow, "1 value typed in 'Budget'", "'22' beside 'North'", "'Nord' is new and has the same 'Manager' as 'North' had", "type it again there")
    flow.type(1, "Budget", "22")
    assert flow.column("Budget") == [11, 22, 34] and not flow.said.losses
    # with nothing in common it is a new one
    flow = budgets(given).give(given.assign(Region=["East", "Nord", "West"], Manager=["Ann", "Dora", "Cleo"], Sales=[1.5, 7.5, 3.5]))
    assert flow.column("Budget") == [11, None, 33] and kept(flow, "such as '22' beside 'North'")


def test_a_place_in_a_ranking_is_nothing_in_common():
    """Whoever is new has the place of the one who left, each time."""
    given = frame(Rank=[1, 2, 3], Player=["Ann", "Ben", "Cleo"], Points=[9.5, 8.5, 7.5])
    flow = Flow(given, Note=["a", "b", "c"]).give(frame(Rank=[1, 2, 3], Player=["Cleo", "Ann", "Zoe"], Points=[9.1, 8.1, 7.1]))
    assert flow.column("Note") == ["c", "a", None] and kept(flow, "such as 'b' beside 'Ben'")


def test_a_name_in_capitals_is_the_same_name():
    given = frame(Region=["East", "North", "West"], Sales=[1.5, 2.5, 3.5])
    flow = budgets(given).give(given.assign(Region=["WEST", "EAST ", "north"], Sales=[5.5, 6.5, 7.5]))
    assert flow.column("Budget") == [33, 11, 22] and not flow.said.losses
    # but not where the capitals are all that tells two rows apart
    parts = frame(Part=["ab-1", "AB-1", "cd-1"], Stock=[1.5, 2.5, 3.5])
    flow = Flow(parts, Budget=["11", "22", "33"]).give(parts[::-1])
    assert flow.column("Budget") == [33, 22, 11] and not flow.said.losses


def test_a_name_with_nothing_else_as_it_was():
    given = frame(Customer=["Acme", "Bolt", "Core"], Item=["Pens", "Ink", "Pads"], Status=["open", "sent", "late"])
    flow = Flow(given, Note=["a", "b", "c"]).give(frame(Customer=["Bolt", "Acme", "Core"], Item=["Ink", "Rolls", "Pads"], Status=["sent", "new", "open"]))
    assert flow.column("Note") == ["b", "a", "c"]
    assert said(flow, "1 row with something of yours beside it has the same 'Customer'", "and nothing else, such as 'Acme", "It may be another one by now")
    flow.type(0, "Note", "B")
    assert flow.column("Note") == ["B", "a", "c"] and said(flow, "It may be another one by now")
    flow.type(1, "Note", "A")
    assert flow.column("Note") == ["B", "A", "c"] and not flow.said.losses


def test_the_same_typed_again_settles_a_row():
    given = frame(Customer=["Acme", "Bolt", "Core"], Item=["Pens", "Ink", "Pads"], Status=["open", "sent", "late"])
    flow = Flow(given, Note=["a", "b", "c"])
    assert not flow.type_again(0, "Note") and not flow.type_again(1, "Item")            # nothing to settle
    flow.give(given.assign(Item=["Rolls", "Caps", "Pads"], Status=["new", "paid", "late"]))
    flow.column("Note")
    assert said(flow, "2 rows with something of yours", "the same 'Customer'", "such as 'Acme") and not flow.type_again(2, "Note")
    assert flow.type_again(0, "Note") and flow.column("Note") == ["a", "b", "c"]
    assert said(flow, "1 row with something of yours", "such as 'Bolt")
    # and held until Submit
    set_mode(flow.graph, flow.stack, flow.table.id, "submit")
    assert flow.type_again(1, "Note") and describe_pending(flow.table) == "1 change not submitted"
    assert flow.column("Note") == ["a", "b", "c"] and flow.said.losses
    submit(flow.graph, flow.stack, flow.table.id)
    assert flow.column("Note") == ["a", "b", "c"] and not flow.said.losses
    assert set(json.loads(flow.table.params["data"])) == {"version", "columns", "rows", "wired", "known"}


def test_the_remark_names_what_tells_the_rows_apart_with_the_key():
    given = frame(Shop=["Rom", "Ost", "Bad"], Rep=["Ann", "Bob", "Cid"], Stock=[4.5, 5.5, 6.5])
    flow = Flow(given, Note=["a", "b", "c"])
    assert flow.stored.known == ["Shop"]
    # a second one in Rome, and only the rep says which is which
    flow.give(pd.concat([given.assign(Stock=[1.5, 2.5, 3.5]), frame(Shop=["Rom"], Rep=["Bob"], Stock=[7.5])]))
    assert flow.column("Note") == ["a", "b", "c", None]
    assert said(flow, "can't be told from others, such as 'Rom", "Or choose 'Shop' and 'Rep' under Rows are known by.")
    flow.known_by("Shop, Rep")
    assert flow.column("Note") == ["a", "b", "c", None] and not flow.said.losses
    # a number that does it alone is named alone
    flow = Flow(given.assign(Order=["A-1", "A-2", "A-3"]), Note=["a", "b", "c"]).known_by("Shop")
    flow.give(given.assign(Order=["A-1", "A-2", "A-3"], Shop=["Rom", "Rom", "Bad"], Stock=[1.5, 2.5, 3.5]))
    assert flow.run() is not None and said(flow, "choose one more column, such as 'Order', under Rows are known by.")


def test_a_customer_with_another_order_number():
    """Where no heading says what the numbers are. They stay with the others."""
    given = frame(A=["Acme", "Bolt", "Core", "Dale"], B=[2041, 2043, 2044, 2046], C=[50.5, 60.5, 70.5, 80.5])
    flow = Flow(given, Note=["a", "b", "c", "d"])
    assert flow.stored.known == ["A"]
    flow.give(given.assign(B=[2041, 2043, 2047, 2046], C=[1.5, 2.5, 3.5, 4.5]))
    assert flow.column("Note") == ["a", "b", "c", "d"]
    assert said(flow, "1 row with something of yours beside it has the same 'A'", "such as 'Core", "type a value again where it is right. Or choose 'B' under Rows are known by.")
    # figures are other ones each time, and that says nothing
    flow.give(given.assign(B=[2042, 2044, 2045, 2047]))
    assert flow.column("Note") == ["a", "b", "c", "d"] and not flow.said.losses


def test_a_list_to_look_up_in_that_fills_its_column():
    given = frame(Region=["East", "North", "West"], Grade=["B", "A", "B"])
    flow = Flow(given, Code=["A", "B", "C"], Rate=["7", "8", "9"], Found="=VLOOKUP(B{0},$C$1:$D$3,2,FALSE)")
    for now in (given[::-1], pd.concat([given, frame(Region=["Zone"], Grade=["C"])])):
        flow.give(now)
        assert flow.column("Code")[:3] == ["A", "B", "C"] and flow.column("Rate")[:3] == [7, 8, 9]
        assert flow.column("Found") == [{"A": 7, "B": 8, "C": 9}[grade] for grade in now["Grade"]] and not flow.said.losses
    # read in any other way, it is the rows' own
    flow = Flow(given, Budget=["7", "8", "9"], Share="=C{0}/SUM($C$1:$C$3)").give(given[::-1])
    assert flow.column("Budget") == [9, 8, 7] and flow.column("Share") == [pytest.approx(k / 24) for k in (9, 8, 7)]
    # and so it is if a lookup reads that column alone
    flow = Flow(given, Budget=["7", "8", "9"], Most=["=MATCH(MAX([Budget]),[Budget],0)", "", ""]).give(given[::-1])
    assert flow.column("Budget") == [9, 8, 7]


@pytest.mark.parametrize("gone", ["Ann", "Cleo"])
def test_the_first_and_the_last_row_while_another_one_is_out_of_sight(gone):
    """The gap to the leader and to the last one, typed while the row that was
    first, or last, is gone and kept: next month they are other rows again."""
    ranks = lambda *rows: frame(Name=[name for name, _ in rows], Sales=[sales for _, sales in rows])
    flow = Flow(ranks(("Ann", 90), ("Ben", 80), ("Cleo", 70)), Note=["a", "", "c"])
    rows = [("Ben", 95), ("Dan", 60)]
    flow.give(ranks(*rows, ("Cleo", 50)) if gone == "Ann" else ranks(("Ann", 99), *rows))
    flow.edit(lambda sheet: flow._add(sheet, {"Gap": "=B{0}-$B$1", "Over": "=B{0}-$B$3"}))
    for _ in range(2):
        flow.give(ranks(("Dan", 99), ("Eva", 90), ("Ben", 40)))
        assert flow.column("Gap") == [0, -9, -59] and flow.column("Over") == [59, 50, 0]
        flow.type(2, "Note", "b")
    flow.give(ranks(("Eva", 70), ("Ann", 65), ("Dan", 60), ("Cleo", 10)))
    assert flow.column("Note") == [None, "a", None, "c"]
    assert flow.column("Gap")[2] == -10 and flow.column("Over")[2] == 50


@pytest.mark.parametrize("then", [frame(Region=["B", "B", "A"], Sales=[70, 50, 80]),
                                  frame(Region=["B", "A", "C"], Sales=[50, 80, 90])])
def test_an_entry_elsewhere_ends_no_doubt(then):
    """Two rows that said the same: one has changed, or is gone. A note typed
    beside another row leaves the value where it is, and the remark too."""
    flow = Flow(frame(Region=["B", "B", "A"], Sales=[50, 50, 80]), Note=["mine", "", ""]).give(then)
    was = flow.column("Note")
    assert was.count("mine") == 1 and len(flow.said.losses) == 1
    row = list(then["Region"]).index("A")
    for text in ("new", "newer"):
        flow.type(row, "Note", text)
        was[row] = text
        assert flow.column("Note") == was and len(flow.said.losses) == 1
    # one typed in the row itself does
    flow.type(was.index("mine"), "Note", "sure")
    assert flow.column("Note") == ["sure" if text == "mine" else text for text in was] and not flow.said.losses


@pytest.mark.parametrize("cells", [("0", "1000", "5000", "10000"), ("0", "1000", "5000", "")])
def test_a_list_to_look_up_in_by_its_headings(cells):
    """Steps have to stay in their order, whoever stands beside them now."""
    given = frame(Name=["Ann", "Ben", "Cleo", "Dan"], Sales=[12000, 6000, 3000, 500])
    rates = [rate if cell else "" for rate, cell in zip(("1", "2", "3", "5"), cells)]
    flow = Flow(given, From=list(cells), Rate=rates, Got="=INDEX([Rate],MATCH([@Sales],[From]))")
    top = 5 if cells[3] else 3
    assert flow.column("Got") == [top, 3, 2, 1]
    flow.give(frame(Name=["Dan", "Ann", "Cleo", "Ben"], Sales=[13000, 7000, 4000, 800]))
    assert flow.column("Got") == [top, 3, 2, 1] and flow.column("From") == [0, 1000, 5000, *([10000] if cells[3] else [None])]
    with pytest.raises(ValueError, match="'Got' read the list in 'Rate', which has . cells, and the input has only 2 rows now"):
        flow.give(given[:2]).run()


@pytest.mark.parametrize("wired", [{}, {"wired": ["Region", "Sales"]}])
def test_a_file_from_before_a_column_was_chosen(wired):
    data = {"version": 2, "columns": [{"name": n} for n in ("Region", "Sales", "Budget")], **wired,
            "rows": [["East", "100", "11"], ["North", "200", "22"], ["West", "300", "33"]]}
    flow = Flow(REGIONS.assign(Sales=[7, 8, 9]))
    flow.table.params["data"] = json.dumps(data)
    # the rows stand where they stood: nothing is chosen, and nothing said
    assert flow.column("Budget") == [11, 22, 33] and not flow.said.losses and not flow.grid().known
    # they don't, so by the region from now on, and not by place any more
    flow.give(NEXT["one more on top"])
    assert flow.beside("Budget") == {"Centre": None, **BUDGET} and flow.grid().known == ["Region"]
    assert said(flow, "What you typed goes by 'Region' now, and no longer by its place", "from your next entry on", "Rows are known by")
    # a wider column is no entry
    flow.edit(lambda sheet: setattr(sheet.columns[2], "width", 200))
    assert flow.stored.columns[2].width == 200 and not flow.stored.known
    assert flow.beside("Budget") == {"Centre": None, **BUDGET}
    flow.type(0, "Budget", "5")
    assert flow.beside("Budget") == {"Centre": 5, **BUDGET} and not flow.said.losses and flow.stored.known == ["Region"]


def test_a_range_of_some_rows_never_becomes_one_of_all():
    """The first row isn't in it, and is gone with nothing beside it."""
    given = frame(Region=["East", "North", "South", "West"], Sales=[1.5, 2.5, 3.5, 4.5])
    flow = Flow(given, Note=["", "", "", ""], Sum=["", "", "=SUM(B2:B4)", ""]).give(given[1:])
    for more in range(2):
        assert flow.column("Sum") == [None, 10.5, None]
        flow.type(0, "Note", f"x{more}")
    flow.give(pd.concat([frame(Region=["Centre"], Sales=[100.5]), given[1:]]))
    assert flow.column("Sum") == [None, None, 10.5, None] and not flow.said.losses


# ------------------------------------------------ rows are known by ...

def test_the_columns_that_a_table_is_told_to_go_by():
    flow = Flow(ORDERS, Note=["a", "b", "c", "d"]).known_by("Order")
    now = frame(Order=[104, 103, 105, 101], Customer=["Cyd", "Bob", "Ann", "Eve"], State=["paid"] * 4, Total=[1, 2, 3, 4])
    assert flow.give(now).column("Note") == ["d", "c", None, "a"]
    assert kept(flow, "1 value typed in 'Note'", "such as 'b' beside '102'")
    flow.type(2, "Note", "e")                                        # an edit goes by it too
    assert flow.give(ORDERS).column("Note") == ["a", "b", "c", "d"]
    # one that stands twice: in order, and it says so
    flow = Flow(ORDERS, Note=["a", "b", "c", "d"]).known_by("Customer")
    flow.give(ORDERS.assign(State="paid", Total=9)[::-1])
    assert flow.column("Note") == ["d", "a", "b", "c"]
    assert said(flow, "2 rows with something of yours", "can't be told from others", "choose one more column, such as 'Order', under Rows are known by.")
    flow.known_by("Customer, Order")
    assert flow.column("Note") == ["d", "c", "b", "a"] and not flow.said.losses


def test_a_column_to_go_by_that_the_input_does_not_have():
    flow = budgets().known_by("Code").give(REGIONS[::-1])
    with pytest.raises(ValueError, match="Code"):
        flow.run()
    assert [row[2] for row in flow.grid().rows] == ["33", "22", "11"]           # the grid is there to look at
    # the input has it only now, and the table has nothing to compare it with
    coded = REGIONS.assign(Code=["e", "n", "w"], Sales=[7, 8, 9])
    flow.give(coded)
    assert flow.beside("Budget") == BUDGET and said(flow, "no 'Code' on record", "Check them")
    flow.type(0, "Budget", "12").give(coded.assign(Region=["Ost", "Nord", "West"])[::-1])
    assert flow.column("Budget") == [33, 22, 12] and not flow.said.losses


def test_what_a_table_goes_by_is_a_setting_of_the_step():
    spec = TABLE.param("known_by")
    assert (spec.type, spec.label, spec.default, spec.cosmetic, spec.hidden) == ("columns", "Rows are known by", "", False, False)
    flow = budgets()
    flow.graph.nodes[flow.table.id].dirty = False
    flow.known_by("Region")
    assert flow.graph.nodes[flow.table.id].dirty


# ------------------------------------------------------------- formulas

def errors(flow: Flow) -> dict:
    """What the grid shows for the cells it can't work out."""
    from flograph.ui.spreadsheet import SheetModel
    model = SheetModel()
    model.set_sheet(shown_sheet(flow.graph, flow.cache, flow.table.id))
    return {(r, c): model.cell_error(r, c) for r, c in model.problem_cells()}


def test_a_formula_typed_in_one_row_follows_it():
    flow = budgets(Total="=B{0}+C{0}")
    flow.type(1, "Total", "=B2*10+C1")       # North, with East's budget
    now = flow.give(NEXT["one more on top"])
    assert now.beside("Total") == {"Centre": 50, "East": 131, "North": 2211, "West": 353}
    assert [row[-1] for row in now.grid().rows] == ["=B1+C1", "=B2+C2", "=B3*10+C2", "=B4+C4"]
    assert flow.give(NEXT["another order"]).beside("Total") == {"West": 353, "East": 131, "North": 2211}
    flow.type(0, "Budget", "30")
    assert flow.give(REGIONS).beside("Total") == {"East": 111, "North": 2011, "West": 330}


def test_which_formula_a_new_row_gets():
    zone = NEXT["one more at the end"]
    for cells, want in ((["=B1*2", "=B2*2", "5"], 100), (["5", "=B2*2", "=B3*2"], 100), (["11", "22", "=B3*2"], None),
                        (["=B1*2", "=B2*3", ""], None), (["=B1*2", "=B2*2", "=B3*3"], 100)):
        assert Flow(REGIONS, Own=cells).give(zone).beside("Own")["Zone"] == want
    two = Flow(pd.concat([REGIONS, zone[3:]]), Own=["=B1*2", "=B2*2", "=B3*3", "=B4*3"])
    assert two.give(pd.concat([zone, frame(Region=["End"], Sales=[1])])).beside("Own")["End"] is None      # two as frequent
    assert Flow(REGIONS[:1], Own=["=B1*2"]).give(zone).column("Own") == [240, 440, 640, 100]


def test_a_share_of_the_whole_column():
    flow = budgets(Share="=C{0}/SUM(C$1:C$3)*330", Sum="=SUM($B$1:$B$3)", All="=SUM(Every)", Down="=SUM(B$1:B$100)")
    flow.edit(lambda sheet: sheet.names.update(Every="$C$1:$C$3"))
    for rows in (NEXT["one more on top"], NEXT["one more at the end"]):
        flow.give(rows)
        assert flow.beside("Share") == {"East": 55, "North": 110, "West": 165, rows["Region"][0 if rows["Sales"][0] == 50 else 3]: 0}
        assert set(flow.column("Sum")) == set(flow.column("Down")) == {710} and set(flow.column("All")) == {66}
    flow.give(REGIONS[1:])
    assert flow.beside("Share") == {"North": 132, "West": 198} and set(flow.column("All")) == {55}


def test_a_total_from_one_row_down():
    """Down to a row that isn't there yet: it takes in those that come."""
    flow = Flow(REGIONS, Rest=["=SUM(B2:B50)", "", ""], Upto=["", "", "=SUM(B1:B2)"])
    flow.give(NEXT["one more at the end"])
    assert flow.beside("Rest")["East"] == 590 and flow.beside("Upto")["West"] == 340
    below = Flow(REGIONS, Below=["", "", "=B4+1"]).give(NEXT["one more at the end"])
    with pytest.raises(ValueError, match="B5 is outside the table"):    # as B4 was, and not the new row's
        below.run()
    far = Flow(REGIONS, Far="=B{0}+B{0}9").give(NEXT["one more at the end"])
    with pytest.raises(ValueError, match="is outside the table"):
        far.run()
    # from the second row down to its own: which rows are those in another order?
    flow = Flow(REGIONS, Upto=["", "=SUM(B$2:B2)", "=SUM(B$2:B3)"]).give(NEXT["one more on top"])
    assert flow.beside("Upto") == {"Centre": 50 + 120 + 220, "East": None, "North": 220, "West": 540}
    flow.give(NEXT["another order"])
    with pytest.raises(ValueError, match="formulas in 'Upto' read the rows from 'North' to 'West' together"):
        flow.run()


def test_a_running_balance_starts_in_the_first_row():
    flow = Flow(REGIONS, Balance=["=B1", "=C1+B2", "=C2+B3"], Change=["", "=B2-B1", "=B3-B2"])
    flow.give(NEXT["one more on top"])
    assert flow.column("Balance") == [50, 170, 390, 710] and flow.column("Change") == [None, 70, 100, 100]
    assert flow.give(NEXT["another order"]).column("Balance") == [320, 440, 660]
    ahead = Flow(REGIONS, Left=["=B1-B2", "=B2-B3", "=B3"]).give(NEXT["one more on top"])
    assert ahead.column("Left") == [-70, -100, -100, 320]
    # with an opening balance, and that is still so behind a slicer
    flow = Flow(REGIONS, Balance=["1000", "=C1+B2", "=C2+B3"])
    assert flow.give(REGIONS[1:]).column("Balance") == [1000, 1300]
    assert flow.type(0, "Balance", "500").column("Balance") == [500, 800]
    assert flow.give(REGIONS[::-1]).column("Balance") == [500, 700, 800] and not flow.said.losses


def test_a_formula_that_reads_a_certain_row():
    flow = budgets(Against="=C{0}-$C$2")      # against North's
    assert flow.give(NEXT["one more on top"]).beside("Against") == {"Centre": -22, "East": -11, "North": 0, "West": 11}
    flow.give(REGIONS.drop(1))
    with pytest.raises(ValueError, match="formulas in 'Against' read a row that the input doesn't have now: 'North'") as stop:
        flow.run()
    assert set(errors(flow).values()) == {str(stop.value)}
    flow.type(0, "Budget", "13")
    assert flow.give(REGIONS).beside("Against") == {"East": -9, "North": 0, "West": 11}         # as it was


def test_a_formula_that_reads_the_first_row_or_the_last_reads_whichever_that_is():
    ranking = frame(Name=["Ann", "Ben", "Cleo"], Points=[90, 80, 50])
    flow = Flow(ranking, Behind="=$B$1-B{0}", Ahead="=B{0}-$B$3")
    flow.give(frame(Name=["Dora", "Cleo", "Ann", "Ben"], Points=[99, 95, 92, 70]))
    assert flow.column("Behind") == [0, 4, 7, 29] and flow.column("Ahead") == [29, 25, 22, 0]
    # also after an entry, and with those two rows out of sight
    flow.type(1, "Behind", "0").give(flow.given[1:3]).type(1, "Ahead", "1")
    assert flow.column("Behind") == [0, 3] and flow.column("Ahead") == [3, 1]
    assert flow.give(ranking).column("Behind") == [0, 10, 0] and flow.column("Ahead") == [1, 30, 0]
    # in one cell alone it is that row's
    flow = Flow(ranking, Behind=["", "", "=$B$1-B3"]).give(ranking.iloc[[1, 0, 2]])
    assert flow.column("Behind") == [None, None, 40]


def test_a_rate_and_a_list_beside_the_rows_stay_where_they_are():
    given = frame(Region=list("ABCDEF"), Sales=[1, 2, 3, 4, 5, 6])
    flow = Flow(given, Rate=["19", *[""] * 5], Code=["A", "B", *[""] * 4], Value=["7", "8", *[""] * 4],
                Total="=B{0}*$C$1", Named="=B{0}*RATE", Found='=IFERROR(VLOOKUP(A{0},$D$1:$E$2,2,FALSE),0)')
    flow.edit(lambda sheet: sheet.names.update(RATE="$C$1"))
    for now in (given[2:], given[::-1], given[:2]):
        flow.give(now)
        assert flow.column("Total") == flow.column("Named") == [19 * sales for sales in now["Sales"]]
        assert flow.beside("Found") == {region: {"A": 7, "B": 8}.get(region, 0) for region in now["Region"]}
        assert not flow.said.losses
    flow.type(0, "Rate", "20").type(1, "Value", "9")
    flow.give(given)
    assert flow.column("Total") == [20, 40, 60, 80, 100, 120] and flow.column("Value")[:3] == [7, 9, None]
    # one of the two columns is read by the row as well, so both of them go with it
    flow = Flow(given, Code=["A", "B", *[""] * 4], Value=["7", "8", *[""] * 4],
                Found="=IFERROR(VLOOKUP(A{0},$C$1:$D$2,2,FALSE),0)", Mine="=[@Value]+1").give(given.iloc[[2, 0, 1]])
    assert flow.column("Code") == [None, "A", "B"] and flow.column("Found") == [0, 7, 8] and flow.column("Mine") == [1, 8, 9]


def test_a_list_that_is_as_long_as_the_input_for_a_while():
    """It still is a list, with rows below it."""
    given = frame(Region=list("ABCDE"), Sales=[1, 2, 3, 4, 5])
    flow = Flow(given, Rate=["2", "5", "9", "", ""], Out="=B{0}*MAX($C$1:$C$3)", Note=[""] * 5)
    flow.give(frame(Region=["A", "B", "F"], Sales=[1, 2, 6])).type(1, "Note", "x")
    assert flow.give(given[::-1]).column("Rate") == [2, 5, 9, None, None] and flow.column("Out") == [45, 36, 27, 18, 9]
    assert flow.beside("Note")["B"] == "x"


def test_a_rate_typed_while_a_slicer_shows_some_of_the_rows():
    flow = Flow(REGIONS, Rate=[""] * 3, Total=[""] * 3).give(REGIONS[1:])
    flow.edit(lambda sheet: [sheet.set_cell(*cell) for cell in ((0, 2, "3"), (0, 3, "=B1*$C$1"), (1, 3, "=B2*$C$1"))])
    assert flow.column("Total") == [600, 900]
    # in the first cell of the column, as without a slicer
    assert flow.give(REGIONS).column("Rate") == [3, None, None] and flow.column("Total") == [None, 600, 900]
    assert flow.give(REGIONS[2:]).column("Total") == [900]
    flow.give(REGIONS).type(0, "Rate", "4").edit(
        lambda sheet: [sheet.set_cell(r, 3, f"=B{r + 1}*$C$1") for r in range(3)])
    assert flow.give(REGIONS[2:]).column("Total") == [1200] and flow.type(0, "Rate", "5").column("Total") == [1500]
    assert flow.give(REGIONS).column("Rate") == [5, None, None] and flow.column("Total") == [500, 1000, 1500]


# ------------------------------------------- what a second look found

def acme(**more) -> pd.DataFrame:
    return frame(Order=[1000, 1001, 1002], Customer=["Acme", "Acme", "Bolt"], **more)


def test_the_same_orders_with_other_quantities():
    for orders in ([1000, 1001, 1002], [1000, 1007, 1002]):
        given = acme(Boxes=[1, 2, 3]).assign(Order=orders)
        flow = Flow(given, Budget=["10", "20", "30"]).give(given.assign(Boxes=[2, 3, 1]))
        assert flow.column("Budget") == [10, 20, 30] and not flow.said.losses
        assert flow.known_by("Order").column("Budget") == [10, 20, 30] and not flow.said.losses
    shops = frame(Shop=["Main St", "Main St", "Hill"], Staff=[4, 6, 5])
    flow = Flow(shops, Budget=["10", "20", "30"]).give(shops.assign(Staff=[6, 5, 4]))
    # the one with 6 is there again, cell for cell, and 5 and 4 are another shop's now
    assert flow.column("Budget") == [20, 10, 30] and said(flow, "can't be told from others", "Main St", CHOOSE)


def test_the_next_invoices_have_the_numbers_after_these():
    flow = Flow(acme(Net=[50, 50, 70]), Note=["paid", "", ""])
    after = frame(Order=[1001, 1002, 1003], Customer=["Acme", "Bolt", "Core"], Net=[50, 70, 20])
    assert flow.give(after).column("Note") == [None, None, None] and kept(flow, "such as 'paid' beside '1000'")
    flow = Flow(acme(Net=[50, 50, 70]), Note=["paid", "late", "sent"]).give(after)
    assert flow.column("Note") == ["late", "sent", None] and kept(flow, "1 value typed in 'Note'", "such as 'paid' beside '1000'")


def test_another_region_with_the_same_figure():
    given = frame(Region=["East", "East", "West", "West"], Item=["Pens", "Ink", "Pens", "Ink"], Boxes=[1200, 2300, 3100, 5600])
    flow = Flow(given, Budget=["10", "20", "30", "40"])
    flow.give(given.assign(Region=["East", "East", "West", "North"], Item=["Pens", "Ink", "Pens", "Pens"]))
    assert flow.column("Budget") == [10, 20, 30, None] and said(flow, "1 value typed in 'Budget'", "'40' beside 'West, Ink'", "'North, Pens' is new and has the same 'Boxes'", "type it again there")


def test_one_order_gone_and_another_one_come():
    given = frame(Order=[1000, 1016], Customer=["Acme", "Acme"], Net=[28.13, 81.77])
    flow = Flow(given, Note=["paid", ""]).give(given.assign(Order=[1016, 1032], Net=[81.77, 13.34]))
    assert flow.column("Note") == [None, None] and kept(flow, "such as 'paid' beside '1000'")
    assert flow.known_by("Order").column("Note") == [None, None] and kept(flow, "such as 'paid' beside '1000'")


def test_a_budget_that_a_formula_reads_with_a_dollar_sign():
    flow = budgets(Calc=["", "", "=$C$2*2"]).type(0, "Budget", "").type(2, "Budget", "")
    for now in (REGIONS[1:], NEXT["one more on top"], REGIONS[::-1]):
        flow.give(now)
        assert flow.beside("Budget") == {region: 22 if region == "North" else None for region in now["Region"]}
        assert flow.beside("Calc") == {region: 44 if region == "West" else None for region in now["Region"]}
        assert not flow.said.losses
    # and it doesn't go elsewhere because somebody typed the formula
    flow = Flow(REGIONS, Budget=["", "69", ""], Calc=[""] * 3).give(REGIONS[1:]).type(1, "Calc", "=$C$1*2")
    assert flow.beside("Budget") == {"North": 69, "West": None} and flow.beside("Calc") == {"North": None, "West": 138}
    assert flow.give(REGIONS).beside("Budget") == {"East": None, "North": 69, "West": None}


def test_a_formula_that_reads_a_column_with_nothing_in_it_yet():
    flow = Flow(REGIONS, Budget=[""] * 3, Calc=["=$C$3*2", "", ""]).give(NEXT["one more on top"])
    assert flow.type(3, "Budget", "500").beside("Calc") == {"Centre": None, "East": 1000, "North": None, "West": None}
    # typed in West's row, for West's own budget, while East is out of sight
    flow = Flow(REGIONS, Budget=[""] * 3, Calc=[""] * 3).give(REGIONS[1:]).type(1, "Calc", "=C2*2")
    assert flow.column("Calc") == [None, 0] and flow.stored.rows[2][3] == "=C3*2"
    flow.give(REGIONS).type(1, "Budget", "5").type(2, "Budget", "7")
    assert flow.beside("Calc") == {"East": None, "North": None, "West": 14}


def test_a_list_of_rates_that_is_longer_than_the_input():
    given = frame(Region=list("ABCDE"), Sales=[1, 2, 3, 4, 5])
    flow = Flow(given, Rate=["2", "5", "9", "", ""], Out="=B{0}*MAX($C$1:$C$3)")
    assert flow.give(given[2:]).column("Out") == [27, 36, 45] and not flow.said.losses
    flow.give(given[3:])
    with pytest.raises(ValueError, match="formulas in 'Out' read the list in 'Rate', which has 3 cells, .* only 2 rows now. Put the list in a Table of its own") as stop:
        flow.run()
    assert set(errors(flow).values()) == {str(stop.value)}              # and not a figure from half the list
    flow.type(0, "Rate", "3").type(1, "Rate", "4")
    assert flow.give(given).column("Out") == [9, 18, 27, 36, 45] and flow.column("Rate") == [3, 4, 9, None, None]


def test_a_formula_typed_in_one_cell_stays_there():
    given = frame(Region=["East", "North", "West", "South", "Zone"], Sales=[100, 200, 300, 400, 500])
    for seen_before in (False, True):
        flow = Flow(given, Tax=[""] * 5) if seen_before else Flow(given[given["Region"].isin(["North", "South"])], Tax=["", ""])
        flow.give(given[given["Region"].isin(["North", "South"])]).type(1, "Tax", "=B2*0.1")
        assert flow.give(given).beside("Tax") == {"East": None, "North": None, "West": None, "South": 40, "Zone": None}


def test_a_customer_with_one_order_in_sight():
    """The table has only seen that one. It is told what its rows are known by."""
    given = acme(Net=[50, 70, 90])
    flow = Flow(given[:1], Note=["paid"]).known_by("Order")
    assert flow.give(given[1:2]).column("Note") == [None] and kept(flow, "such as 'paid' beside '1000'")
    assert flow.type(0, "Note", "late").give(given).column("Note") == ["paid", "late", None] and not flow.said.losses
    # and by itself it goes by that too
    flow = Flow(given[:1], Note=["paid"]).give(given[1:2])
    assert flow.column("Note") == [None] and kept(flow, "such as 'paid' beside '1000'") and flow.stored.known == ["Order"]


def test_a_change_from_the_row_above_after_another_order():
    given = frame(Region=["East", "North", "West", "South", "Zone"], Sales=[100, 200, 300, 400, 500])
    flow = Flow(given, Change=["", *(f"=B{r}-B{r - 1}" for r in range(2, 6))]).type(1, "Change", "7")
    flow.give(given.iloc[[2, 0, 1, 3, 4]])
    assert flow.column("Change") == [None, -200, 7, 200, 100] and not flow.said.losses
    # the row typed over comes first, where the first cell has its place
    flow.give(given.iloc[[1, 0, 2, 3, 4]])
    assert flow.column("Change") == [None, -100, 200, 100, 100] and said(flow, "'Change'", "such as '7' beside 'North'", "at the top or the end")
    # and it is kept, also when something is typed meanwhile
    flow.type(3, "Change", "9").give(given)
    assert flow.column("Change") == [None, 7, 100, 9, 100] and not flow.said.losses


def test_a_total_of_rows_that_no_longer_stand_together():
    given = frame(Region=["East", "North", "West", "South"], Sales=[100, 200, 300, 400])
    flow = Flow(given, Pair=["=SUM(B1:B2)", "", "", ""])
    assert flow.give(given.iloc[[2, 3, 1, 0]]).beside("Pair")["East"] == 300 and not flow.said.losses
    flow.give(given.iloc[[0, 2, 1, 3]])
    with pytest.raises(ValueError, match="formulas in 'Pair' read the rows from 'East' to 'North'.* apart now") as stop:
        flow.run()
    assert set(errors(flow).values()) == {str(stop.value)}
    assert flow.give(given).column("Pair") == [300, None, None, None]
    # typed while the row between them is out of sight
    flow = Flow(given, Pair=[""] * 4).give(given.iloc[[0, 2, 3]]).type(0, "Pair", "=SUM(B1:B2)")
    assert flow.column("Pair") == [400, None, None]
    flow.give(given)
    with pytest.raises(ValueError, match="read the rows from 'East' to 'West'.* apart now"):
        flow.run()
    # another one reads the row between them together with the first: there
    # is an order of the rows in which each has its own two next to each other
    more = pd.concat([given, frame(Region=["Zone"], Sales=[500])])
    flow = Flow(more, Pair=[""] * 4 + ["=SUM(B1:B2)"]).give(more.iloc[[0, 2, 3]]).type(0, "Pair", "=SUM(B1:B2)")
    assert "#REF!" not in flow.table.params["data"]
    assert flow.column("Pair") == [400, None, None]     # Zone's isn't worked out while it is out of sight
    assert flow.type(1, "Pair", "=SUM(B1:B2)+1").column("Pair") == [400, 401, None]
    flow.give(more)
    with pytest.raises(ValueError, match="formulas in 'Pair' read the rows from 'East' to 'West'.* apart now"):
        flow.run()
    assert flow.give(more.iloc[[1, 0, 2, 3, 4]]).beside("Pair") == {"North": None, "East": 400, "West": 401, "South": None, "Zone": 300}


def test_a_filled_formula_that_no_row_uses_now():
    given = frame(Region=["East", "North", "West", "South", "Zone"], Sales=[100, 200, 300, 400, 500])
    flow = Flow(given, Part="=B{0}/$B$2").type(2, "Part", "7").type(3, "Part", "8").give(given[2:4])
    assert flow.column("Part") == [7, 8] and not errors(flow)
    flow.give(given.iloc[[0, 2, 3]])
    with pytest.raises(ValueError, match="formulas in 'Part' read a row that the input doesn't have now: 'North'") as stop:
        flow.run()
    assert set(errors(flow).values()) == {str(stop.value)}


def test_what_else_hangs_on_a_row_that_nothing_tells_apart():
    given = frame(Region=["East", "East", "West"], Sales=[100.5, 200.5, 300])
    after = pd.concat([frame(Region=["Zone"], Sales=[1.5]), given.assign(Sales=[210.5, 90.5, 300])])
    flow = Flow(given, Calc=["", "", "=B2*2"]).give(after)
    assert flow.column("Calc") == [None, None, None, 181] and said(flow, "1 row with something of yours", "can't be told from others", CHOOSE)
    for change in (lambda sheet: sheet.set_note(1, 2, "ask"), lambda sheet: [sheet.set_cell(r, 2, f"=SUM(B$2:B{r + 1})") for r in (1, 2)], lambda sheet: sheet.set_cell_format(1, 2, {"fill": "#ff0000"}),
                   lambda sheet: sheet.names.update(Second="$B$2")):
        flow = Flow(given, Calc=[""] * 3).edit(change)
        flow.run()
        assert not flow.said.losses
        flow.give(after).run()
        assert said(flow, "1 row with something of yours", "can't be told from others", CHOOSE)


def test_the_last_values_typed_over_a_formula():
    """The new row was left blank for it."""
    given = frame(Region=["East", "North", "West", "South"], Sales=[100, 200, 300, 400])
    flow = Flow(given, Twice="=[@Sales]*2").type(2, "Twice", "5").type(3, "Twice", "6")
    flow.give(pd.concat([given, frame(Region=["Zone"], Sales=[500])]))
    assert flow.beside("Twice") == {"East": 200, "North": 400, "West": 5, "South": 6, "Zone": 1000}


# ------------------------------------------- what a third look found

def orders(*rows) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["Order", "Customer", "Status", "Amount"])


def test_a_list_of_orders_that_grows():
    """Acme's first order is done, and a new one looks as that did."""
    then = orders((1000, "Acme", "open", 50.5), (1001, "Bolt", "open", 70.5))
    now = orders((1000, "Acme", "done", 50.5), (1001, "Bolt", "open", 70.5), (1002, "Acme", "open", 99.5))
    for rows in (now, now[::-1], now.assign(Day="2026-12-01")):
        flow = Flow(then, Note=["paid", ""]).give(rows)
        assert flow.beside("Note", "Order") == {1000: "paid", 1001: None, 1002: None} and not flow.said.losses


@pytest.mark.parametrize("held", [False, True])
def test_orders_week_by_week(held):
    """Through the grid's own model. New ones come, others are done and go,
    and a slicer above shows some of them now and then."""
    from flograph.ui.spreadsheet import SheetModel
    pick_from = random.Random(20261228)
    number, notes = iter(range(1000, 2000)), {}

    def new() -> list:
        return [next(number), pick_from.choice(["Acme", "Bolt", "Core"]), "open", pick_from.randint(100, 9900) / 100]
    rows = [new() for _ in range(6)]
    flow = Flow(orders(*rows), Note=[""] * 6, Net="=ROUND([@Amount]/1.2,2)")
    flow.graph.set_param(flow.table.id, "apply", "submit" if held else "live")
    for week in range(40):
        for row in rows:
            if row[2] != "done" and pick_from.random() < 0.3:
                row[2] = {"open": "sent", "sent": "done"}[row[2]]
        rows = [row for row in rows if row[2] != "done" or pick_from.random() < 0.6]
        rows += [new() for _ in range(pick_from.randint(0, 2) or not rows)]
        if week % 7 == 6:
            rows.reverse()
        seen = [row for row in rows if week % 4 or row[1] == rows[0][1]]
        flow.give(orders(*seen))
        assert flow.beside("Note", "Order") == {row[0]: notes.get(row[0]) for row in seen}
        assert flow.column("Net") == [pytest.approx(row[3] / 1.2, abs=0.006) for row in seen]
        assert not flow.said.losses
        at = pick_from.randrange(len(seen))
        model = SheetModel()
        model.set_sheet(shown_sheet(flow.graph, flow.cache, flow.table.id))
        assert model.setData(model.index(at, 4), f"week {week}")
        commit_edit(flow.graph, flow.stack, flow.table.id, model.sheet_dict())
        if held:
            submit(flow.graph, flow.stack, flow.table.id)
        notes[seen[at][0]] = f"week {week}"


BOXES = frame(Region=["East"] * 3 + ["North"] * 3 + ["West"] * 3, Item=["Ink", "Pads", "Pens"] * 3, Boxes=[1, 2, 4, 10, 20, 40, 100, 200, 400])


def test_a_subtotal_beside_the_last_row_of_each_group():
    """All groups have as many rows, and still none of it is filled down."""
    flow = Flow(BOXES, Sum=["", "", "=SUM(C1:C3)", "", "", "=SUM(C4:C6)", "", "", "=SUM(C7:C9)"])
    flow.give(pd.concat([BOXES[:2], frame(Region=["East"], Item=["Paper"], Boxes=[8]), BOXES[2:]]))
    assert flow.column("Sum") == [None, None, None, 15, None, None, 70, None, None, 700]
    for gone in (3, 4):                     # North's first row, and one in the middle
        flow.give(BOXES.drop(gone))
        with pytest.raises(ValueError, match=f"formulas in 'Sum' read a row that the input doesn't have now: 'North, {BOXES['Item'][gone]}'"):
            flow.run()
    assert flow.give(BOXES).column("Sum") == [None, None, 7, None, None, 70, None, None, 700] and not flow.said.losses


def test_a_difference_beside_every_second_row():
    given = frame(Region=["East", "East", "North", "North", "West", "West"], Kind=["plan", "actual"] * 3, Boxes=[100, 120, 200, 190, 300, 330])
    flow = Flow(given, Over=["", "=C2-C1", "", "=C4-C3", "", "=C6-C5"])
    flow.give(pd.concat([frame(Region=["Centre"] * 2, Kind=["plan", "actual"], Boxes=[50, 60]), given]))
    assert flow.column("Over") == [None, None, None, 20, None, -10, None, 30]
    # sorted by kind, each still has its own two
    assert flow.give(given.iloc[[1, 3, 5, 0, 2, 4]]).column("Over") == [20, -10, 30, None, None, None]
    flow.give(given[given["Kind"] == "actual"])                 # and not East's from North's
    with pytest.raises(ValueError, match="formulas in 'Over' read a row that the input doesn't have now: 'East, plan'"):
        flow.run()
    assert flow.give(given).column("Over") == [None, 20, None, -10, None, 30] and not flow.said.losses


def test_a_bonus_for_two_of_the_regions():
    given = frame(Region=["East", "North", "West", "South", "Coast", "Lakes"], Sales=[100, 200, 300, 400, 500, 600])
    flow = Flow(given, Bonus=["", "=B2*0.1", "", "=B4*0.1", "", ""])
    flow.give(pd.concat([given[::-1], frame(Region=["Zone"], Sales=[700])]))
    assert flow.beside("Bonus") == {region: {"North": 20, "South": 40}.get(region) for region in flow.given["Region"]}


FOUR = frame(Region=["Aden", "Bonn", "Cork", "Eton"], Boxes=[1, 2, 4, 8])


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("key", ["", "Region"])
@pytest.mark.parametrize("turn", [(0, 1), (1, 0)])
def test_formulas_typed_again_after_the_rows_came_apart(turn, key, held):
    """Two of them, one after the other. Each is stored as it was typed, also
    while the other one still stops the step."""
    flow = Flow(FOUR, Sum=["=SUM(B1:B2)", "", "=SUM(B3:B4)*10", ""]).known_by(key)
    flow.graph.set_param(flow.table.id, "apply", "submit" if held else "live")
    flow.give(FOUR.iloc[[0, 2, 1, 3]])
    with pytest.raises(ValueError, match="'Sum' read the rows from 'Aden' to 'Bonn' together, and these are apart now"):
        flow.run()
    before = flow.table.params["data"]
    typed = [(0, "=SUM(B1:B2)"), (1, "=SUM(B3:B4)*10")]         # beside Aden and Cork
    for at in turn:
        flow.type(typed[at][0], "Sum", typed[at][1])
        if held:
            submit(flow.graph, flow.stack, flow.table.id)
        assert "#REF!" not in flow.table.params["data"]
    assert flow.column("Sum") == [5, 100, None, None]
    assert flow.give(FOUR.iloc[[3, 1, 0, 2]]).column("Sum") == [None, None, 5, 100]
    for _ in range(4 if held else 2):
        flow.stack.undo()
    assert flow.table.params["data"] == before and flow.give(FOUR).column("Sum") == [3, None, 120, None]


WAYS_TO = {"typed again": ("=SUM(B1:B3)", ["=SUM(B1:B2)"], 5), "and once more": ("=SUM(B1:B3)", ["=SUM(B1:B2)"] * 2, 5),
           "cleared first": ("=SUM(B1:B3)", ["", "=SUM(B1:B2)"], 5), "cell by cell": ("=SUM(B1:B3)", ["=B1+B2"], 5),
           "it was cell by cell": ("=B1+B2+B3", ["=B1+B2"], 5), "another range": ("=AVERAGE(B2:B3)", ["=AVERAGE(B1:B2)"], 2.5),
           "a number": ("=SUM(B1:B3)", ["7"], 7), "one of its own column": ("=SUM($B$1:$B$3)", ["=SUM([Boxes])-B3"], 5)}


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("way", WAYS_TO)
def test_a_formula_typed_again_after_a_row_is_gone_for_good(way, held):
    was, typed, want = WAYS_TO[way]
    flow = Flow(FOUR, Sum=["", "", "", was]).give(FOUR.drop(1))
    flow.graph.set_param(flow.table.id, "apply", "submit" if held else "live")
    with pytest.raises(ValueError, match="formulas in 'Sum' read a row that the input doesn't have now: 'Bonn'"):
        flow.run()
    for text in typed:
        flow.type(2, "Sum", text)
    if held:
        submit(flow.graph, flow.stack, flow.table.id)
    assert flow.column("Sum") == [None, None, want] and "#REF!" not in flow.table.params["data"]
    assert flow.give(pd.concat([FOUR.drop(1), frame(Region=["Fife"], Boxes=[16])])).column("Sum")[2] == want + 16 * ("[Boxes]" in typed[-1])


def test_a_note_typed_does_not_change_a_formula_out_of_sight():
    """Third's sum is over Aden and Bonn, which the input has the other way
    round now, with a new row below them."""
    given = frame(Region=["Aden", "Bonn", "Third", "Cork"], Boxes=[1, 2, 4, 8])
    after = frame(Region=["Third", "Cork", "Bonn", "Aden", "New"], Boxes=[4, 8, 2, 1, 16])
    for note in ("", "x"):
        flow = Flow(given, Note=[""] * 4, Sum=["", "", "=SUM(B1:B2)", ""]).give(after[1:])
        if note:
            flow.type(0, "Note", note)
        assert flow.give(after).beside("Sum")["Third"] == 3 and flow.beside("Note")["Cork"] == (note or None)


def test_an_entry_beside_two_rows_goes_into_no_other():
    """In sight there are two, and the column has other formulas out of sight."""
    flow = Flow(FOUR, Budget=[""] * 4, Sum=["", "=SUM(B2:B3)", "=B1*7", "=SUM(B3:B4)*2"]).give(FOUR[1:3])
    flow.edit(lambda sheet: [sheet.set_cell(r, 2, str(r + 1)) for r in range(2)])
    flow.give(FOUR)
    assert flow.column("Sum") == [None, 6, 7, 24] and flow.column("Budget") == [None, 1, 2, None]


def test_ranges_that_overlap_with_a_new_row_in_sight_and_others_out_of_sight():
    """The new row stands between two of them in the input, and belongs to
    neither: the rows between which it would are out of sight."""
    given = frame(Region=list("ABICDEFGH"), Sales=[1, 2, 4, 8, 16, 32, 64, 128, 256])
    flow = Flow(given, Note=[""] * 9, Sum=[""] * 9).type(7, "Sum", "=SUM(B1:B5)").type(4, "Sum", "=SUM(B5:B6)")
    flow.give(pd.concat([given[1:4], frame(Region=["New"], Sales=[512]), given.iloc[[5, 7, 8]]])).type(0, "Note", "x")
    assert "#REF!" not in flow.table.params["data"]
    assert flow.give(given).beside("Sum") == {region: {"D": 48, "G": 31}.get(region) for region in given["Region"]}


def test_a_total_typed_while_another_one_stops_leaves_that_one_whole():
    """Both have the row of C, so the rows they are kept in have to suit two."""
    given = frame(Region=list("ABCDEF"), Sales=[1, 2, 4, 8, 16, 32])
    flow = Flow(given, Sum=["", "=SUM(B2:B3)", "", "", "", ""]).give(given.iloc[[5, 2, 4, 0, 1, 3]])
    with pytest.raises(ValueError, match="formulas in 'Sum' read the rows from 'B' to 'C'.* apart now"):
        flow.run()
    flow.type(3, "Sum", "=SUM(B1:B3)")
    assert "#REF!" not in flow.table.params["data"]
    assert flow.give(given.iloc[[0, 1, 2, 5, 4, 3]]).beside("Sum") == {region: {"A": 52, "B": 6}.get(region) for region in "ABCFED"}


def test_an_order_for_any_ranges_that_can_all_stand_together():
    from flograph.core.sheet.rest import _gathered

    def whole(rows: set, order: list) -> bool:
        at = [order.index(row) for row in rows]
        return max(at) - min(at) < len(at)

    chance = random.Random(3)
    for _ in range(300):
        order = [*range(chance.randint(2, 14))]
        ranges = []
        for _ in range(chance.randint(1, 6)):
            first = chance.randrange(len(order))
            ranges.append({*order[first:chance.randint(first + 1, len(order))]})
        chance.shuffle(order)
        after = _gathered(order, ranges)
        assert sorted(after) == sorted(order) and all(whole(rows, after) for rows in ranges)
    # if they can't, the first ones do
    assert all(whole(rows, _gathered([1, 2, 3, 4], [{1, 3}, {3, 4}, {1, 4}])) for rows in ({1, 3}, {3, 4}))


def test_a_new_row_inside_a_range_that_is_out_of_sight():
    """It counts there whether or not something is typed meanwhile, also if
    another range needs the rows in an order of its own."""
    given = frame(Region=list("ABCDE"), Sales=[1, 2, 4, 8, 16])
    new = frame(Region=["New"], Sales=[32])
    seen, whole = (pd.concat(rows) for rows in (
        [given[4:], given[:1], new, given[1:2]], [given[:1], new, given[1:]]))
    flow = Flow(given, Note=[""] * 5, Sum=["=SUM(B4:B5)", "", "=SUM(B1:B2)", "", ""])
    assert flow.give(whole).beside("Sum")["C"] == 35
    flow.give(seen).type(0, "Note", "x")
    assert "#REF!" not in flow.table.params["data"]
    assert flow.give(whole).beside("Sum") == {region: {"A": 24, "C": 35}.get(region) for region in whole["Region"]}


def test_formulas_that_are_filled_down_only_in_what_is_in_sight():
    given = frame(Region=list("ABCDEFGH"), Sales=[1, 2, 4, 8, 16, 32, 64, 128])
    own = ["", "=B2-B1", "=B3-B2", *[""] * 5]
    flow = Flow(given, Note=[""] * 8, Change=own).give(given[:3]).type(0, "Note", "x")
    assert flow.give(given).column("Change") == [None, 1, 2, *[None] * 5]
    # two rows in sight say too little of what the others are to have
    flow = Flow(given, Sum=[""] * 8).give(given[3:5]).edit(
        lambda sheet: [sheet.set_cell(0, 2, "=B1+B2"), sheet.set_cell(1, 2, "=B1*3")])
    assert flow.give(given).column("Sum") == [None, None, None, 24, 24, None, None, None]


def test_a_value_typed_over_a_balance_is_kept_by_any_other_entry():
    """Its row is the first one now, where the balance starts, and the rows
    that were above it are gone with nothing typed beside them."""
    given = frame(Day=[f"{n} May" for n in range(1, 6)], Sum=[1, 2, 3, 4, 5])
    flow = Flow(given, Note=[""] * 5, Balance=["=B1", "158", *(f"=D{r - 1}+B{r}" for r in (3, 4, 5))])
    flow.give(frame(Day=["2 May", "6 May", "3 May"], Sum=[2, 4, 3]))
    for note in ("", "x"):
        if note:
            flow.type(2, "Note", note)
        assert flow.column("Balance") == [2, 6, 9] and said(flow, "What is typed in 'Balance'", "such as '158' beside '2 May'")
    assert flow.give(given).column("Balance") == [1, 158, 161, 165, 170] and flow.column("Note") == [None, None, "x", None, None]


def test_a_balance_goes_on_after_most_of_its_rows_are_gone():
    given = frame(Order=[1000, 1003, 1006, 1009], Customer=["Acme", "Acme", "Core", "Core"], Sum=[82, 72, 11, 48])
    flow = Flow(given, Note=[""] * 4, Balance=["=C1", "=E1+C2", "=E2+C3", "338"])
    flow.give(frame(Order=[1000, 1012], Customer=["Acme", "Bolt"], Sum=[65, 25])).type(1, "Note", "=C$1*2")
    assert flow.column("Balance") == [65, 90] and flow.column("Note") == [None, 130] and not flow.said.losses
    assert flow.give(given).column("Balance") == [82, 154, 165, 338]


def test_the_month_and_the_team_are_other_ones():
    """The region or the name is what a row is known by."""
    months = {"text": ("Jan", "Feb"), "a date": tuple(pd.to_datetime(["2026-11-30", "2026-12-31"]))}
    for then, now in months.values():
        flow = budgets(REGIONS.assign(Month=then)[["Region", "Month", "Sales"]], Over="=[@Sales]-[@Budget]")
        flow.give(NEXT["one more on top"].assign(Month=now)[["Region", "Month", "Sales"]])
        assert flow.beside("Budget") == {"Centre": None, **BUDGET} and flow.beside("Over")["West"] == 287
        assert not flow.said.losses
    # and if it takes two columns, those
    sold = frame(Region=["East", "East", "West", "West"], Item=["Pens", "Ink"] * 2, Month="Jan", Sales=[1, 2, 3, 4])
    after = frame(Region=["East", "West", "West", "Zone", "East"], Item=["Ink", "Pens", "Ink", "Ink", "Pens"], Month="Feb", Sales=[5, 6, 7, 8, 9])
    flow = Flow(sold, Budget=["10", "20", "30", "40"]).give(after)
    assert flow.column("Budget") == [20, 30, 40, None, 10] and not flow.said.losses
    staff = frame(Name=["Ann", "Ben", "Cleo"], Team=["A", "A", "B"], Hours=[38, 40, 36])
    flow = Flow(staff, Wage=["20", "21", "22"]).give(staff.assign(Team=["B", "A", "A"], Hours=[37, 41, 35])[::-1])
    assert flow.beside("Wage", "Name") == {"Ann": 20, "Ben": 21, "Cleo": 22} and not flow.said.losses


def test_a_ticket_is_called_by_its_number():
    given = frame(Ticket=[501, 502, 503], Status=["open", "open", "done"], Hours=[1.5, 2.5, 3.5])
    flow = Flow(given, Who=["Ann", "Ben", ""])
    flow.give(frame(Ticket=[501, 502, 503, 504], Status=["done", "open", "done", "open"], Hours=[4.5, 2.5, 3.5, 0.5]))
    assert flow.column("Who") == ["Ann", "Ben", None, None] and not flow.said.losses
    flow.give(given[1:])
    assert flow.column("Who") == ["Ben", None] and kept(flow, "such as 'Ann' beside '501'")


TOTALS = {"a total": dict(Total=["=SUM([Sales])", "", ""]), "of these rows": dict(Total=["=SUM(B1:B3)*2", "", ""]),
          "two of them": dict(What=["Total", "Mean", ""], Value=["=SUM([Sales])", "=AVERAGE([Sales])", ""]),
          "with one that reads it": dict(What=["Total", "Paid", "Open"], Value=["=SUM([Sales])", "90", "=D1-D2"]),
          "one with its label": dict(What=["Total:", "", ""], Value=["=SUM([Sales])", "", ""])}


@pytest.mark.parametrize("own", TOTALS)
def test_totals_at_the_top_stay_there(own):
    flow = Flow(REGIONS, Note=["a", "b", "c"], **{name: [cell.replace("D", "E" if "What" in TOTALS[own] else "D") for cell in cells] for name, cells in TOTALS[own].items()})
    names, then = [*TOTALS[own]], {name: flow.column(name) for name in TOTALS[own]}
    top = [cell for cell in then[names[-1]] if cell is not None]
    for now in (NEXT["another order"].assign(Sales=[300, 100, 200]), REGIONS[::-1]):
        flow.give(now)
        assert {name: flow.column(name) for name in names} == then and flow.beside("Note") == {"East": "a", "North": "b", "West": "c"} and not flow.said.losses
    # with fewer rows than totals it says so, and they come back
    flow.give(REGIONS[2:])
    if len(top) > 1:
        assert len(flow.column(names[-1])) == 1 and said(flow, f"The totals at the top of 'Value' take {len(top)} rows, and the input has 1 now", "keeps them")
    flow.give(REGIONS)
    assert {name: flow.column(name) for name in names} == then


def test_a_total_typed_behind_a_slicer_stays_at_the_top():
    flow = Flow(REGIONS, Total=[""] * 3).give(REGIONS[1:]).type(0, "Total", "=SUM([Sales])")
    assert flow.column("Total") == [500, None]
    assert flow.give(REGIONS).column("Total") == [600, None, None]
    assert flow.give(REGIONS[2:]).type(0, "Total", "").give(REGIONS).column("Total") == [None] * 3


def test_a_note_or_a_figure_beside_the_first_row_is_no_label():
    flow = Flow(REGIONS, Note=["ask Ann", "", ""], Total=["=SUM([Sales])", "", ""], Budget=["11", "", ""]).give(REGIONS[::-1])
    assert flow.column("Note") == [None, None, "ask Ann"] and flow.column("Total") == [600, None, None] and flow.column("Budget") == [None, None, 11]
    # nor are the notes of all rows, or a budget of which the last row has the rest
    flow = Flow(REGIONS, Note=["a", "b", "c"], Total=["=SUM([Sales])", "=MAX([Sales])", ""]).give(REGIONS[::-1])
    assert flow.column("Note") == ["c", "b", "a"] and flow.column("Total") == [600, 300, None]
    flow = Flow(REGIONS, Note=["a", "b", "c"], Budget=["11", "22", "=SUM([Sales])-D1-D2"]).give(REGIONS[::-1])
    assert flow.column("Note") == ["c", "b", "a"] and flow.column("Budget") == [567, 22, 11]
    # and one that reads its own row goes with it
    flow = Flow(REGIONS, Share=["=B1/SUM([Sales])*6", "", ""]).give(REGIONS[::-1])
    assert flow.column("Share") == [None, None, 1]


def test_a_total_and_a_rate_in_a_cell_of_their_own():
    flow = Flow(REGIONS, Total=["=SUM(B1:B3)", "", ""], Share="=B{0}/$C$1")
    for now in (REGIONS[1:], NEXT["one more on top"], frame(Region=["North", "West", "Zone"], Sales=[210, 310, 80]), REGIONS[::-1], REGIONS):
        total = sum(flow.give(now).given["Sales"])
        assert flow.column("Total") == [total, *[None] * (len(now) - 1)] and not flow.said.losses
        assert flow.column("Share") == [pytest.approx(sales / total) for sales in now["Sales"]]
    # a rate with a word above it
    flow = Flow(REGIONS, Rate=["Rate:", "0.5", ""], Fee="=B{0}*$C$2")
    for now in (REGIONS[::2], NEXT["another order"], NEXT["one more on top"]):
        assert flow.give(now).column("Fee") == [sales / 2 for sales in now["Sales"]] and [row[2] for row in flow.grid().rows][:2] == ["Rate:", "0.5"]
    # it is longer than the input now
    flow.give(REGIONS[:1])
    with pytest.raises(ValueError, match="'Rate'.* a Table of its own"):
        flow.run()


def test_a_slicer_does_not_turn_the_step_amber():
    flow = Flow(SALES, Budget=list("12345"))
    for region in ("North", "East", "West", ""):
        wanted = [n for n, r in zip((1, 2, 3, 4, 5), SALES["Region"]) if region in r]
        assert pick(flow, region).column("Budget") == wanted and not flow.said.losses
        assert not region or kept(flow, "typed in 'Budget'")


def test_an_account_of_two_entries_gets_a_third():
    given = frame(Day=["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"], Text=["rent", "pay", "food", "gas"], Sum=[-50, 80, -20, -10])
    flow = Flow(given[:2], Balance=["=C1", "=D1+C2"])
    assert flow.give(given[:3]).column("Balance") == [-50, 30, 10]
    assert flow.give(given).column("Balance") == [-50, 30, 10, 0] and not flow.said.losses


def test_codes_that_are_numbers_in_one_file_and_text_in_the_next():
    text = frame(Order=["0815", "0816"], Customer=["Acme", "Acme"], Sum=[5, 6])
    numbers = frame(Order=[816, 815], Customer=["Acme", "Acme"], Sum=[6, 9])
    for key in ("Order", ""):
        for then, now, want in ((text, numbers, ["b", "a"]), (numbers, text, ["b", "a"])):
            flow = Flow(then, Note=["a", "b"]).known_by(key).give(now)
            assert flow.column("Note") == want and not flow.said.losses
    # it is called by the column that was chosen, and not by its other text
    flow = Flow(text, Note=["a", "b"]).known_by("Order").give(numbers[1:])
    assert flow.column("Note") == ["a"] and kept(flow, "such as 'b' beside '0816'")
    # 07 and 7 are two codes, so here the zeros count
    flow = Flow(frame(Code=["07", "7"], Net=[1, 2]), Note=["a", "b"]).known_by("Code").give(frame(Code=[7, 8], Net=[3, 4]))
    assert flow.column("Note") == ["b", None] and kept(flow, "such as 'a' beside '07'")


# -------------------------------------------------- the look of the rows

def dressed() -> Flow:
    given = frame(Region=list("ABCDEF"), Sales=[1, 2, 3, 4, 5, 6])
    flow = Flow(given, Note=[""] * 6)

    def dress(sheet) -> None:
        from flograph.core.sheet.outline import Group
        sheet.notes = {(1, 2): "b", (4, 0): "e"}
        sheet.styles = {(3, 1): {"b": True}}
        sheet.row_heights, sheet.hidden_rows, sheet.groups = {5: 60}, {4}, [Group(1, 2)]
        sheet.columns[2].choices = ["yes", "no"]
        sheet.freeze_rows = 3
    return flow.edit(dress)


def look(sheet) -> dict:
    """What goes by row in a grid, each by the text of its row."""
    name = [row[0] for row in sheet.rows]
    return {"notes": {(name[r], c): text for (r, c), text in sheet.notes.items()},
            "styles": {(name[r], c): fmt for (r, c), fmt in sheet.styles.items()},
            "heights": {name[r]: height for r, height in sheet.row_heights.items()},
            "hidden": {name[r] for r in sheet.hidden_rows},
            "groups": [name[g.start:g.end + 1] for g in sheet.groups]}


FULL = {"notes": {("B", 2): "b", ("E", 0): "e"}, "styles": {("D", 1): {"b": True}}, "heights": {"F": 60},
        "hidden": {"E"}, "groups": [["B", "C"]]}


@pytest.mark.parametrize("order", ["ABCDEF", "ZABCDEF", "FEDCBA", "DEFABC", "BXCADEF"])
def test_notes_colours_heights_and_groups_go_along(order):
    flow = dressed().give(frame(Region=list(order), Sales=range(len(order))))
    grid = flow.grid()
    assert {**look(grid), "groups": [sorted(set(g) - {"X"}) for g in look(grid)["groups"]]} == FULL
    assert grid.columns[2].choices == ["yes", "no"]
    assert dressed().give(frame(Region=list("BADC"), Sales=range(4))).grid().groups == []       # parted


def test_an_edit_behind_a_slicer_leaves_the_rest_as_it_is():
    flow = dressed()
    want, all_rows = sheet_to_dict(flow.stored), flow.given
    for pick in ("BD", "E", "ACF"):
        flow.give(all_rows[all_rows["Region"].isin(list(pick))])
        assert set(look(flow.grid())["notes"]) <= set(FULL["notes"])
        flow.edit(lambda sheet: setattr(sheet.columns[2], "width", 100 + len(pick)))
        assert sheet_to_dict(flow.stored)["rows"] == want["rows"]
    flow.type(1, "Note", "x")                # beside C
    flow.give(all_rows)
    assert look(flow.grid()) == FULL and flow.grid().freeze_rows == 3
    assert flow.column("Note") == [None, None, "x", None, None, None]


# --------------------------------------------------- behind a slicer above

SALES = frame(Region=["East", "East", "North", "North", "West"], Sales=[100, 110, 200, 210, 300])


def pick(flow: Flow, region: str = "", given=SALES) -> Flow:
    return flow.give(given[given["Region"].str.contains(region)])


def test_what_is_typed_while_a_slicer_shows_some_of_the_rows():
    flow = Flow(SALES, Budget=list("12345"), Total="=B{0}+C{0}", Top="=MAX([Budget])")
    assert pick(flow, "North").column("Budget") == [3, 4]
    assert kept(flow, "3 values typed in 'Budget'")
    flow.type(0, "Budget", "9999")
    assert flow.column("Total") == [10199, 214]
    pick(flow)
    assert flow.column("Budget") == [1, 2, 9999, 4, 5] and flow.column("Total") == [101, 112, 10199, 214, 305]
    assert not flow.said.losses and flow.stored.rows[0] == ["East", "100", "1", "=B1+C1", "=MAX([Budget])"]


def test_columns_changed_while_a_slicer_shows_some_of_the_rows():
    flow = Flow(SALES, Budget=list("12345"), Total="=B{0}+C{0}")
    flow.type(4, "Total", "=C5*2")
    pick(flow, "North")

    def rename(sheet):
        sheet.rename_column(2, "Target")

    def another_formula(sheet):
        for r in range(sheet.n_rows):
            sheet.set_cell(r, 3, f"=B{r + 1}-C{r + 1}")

    def one_more(sheet):
        sheet.insert_column(2, "Why")
        sheet.set_cell(1, 2, "late")
    pick(flow.edit(rename))
    assert flow.column("Target") == [1, 2, 3, 4, 5] and flow.column("Total") == [101, 112, 203, 214, 10]
    pick(pick(flow, "North").edit(another_formula))
    assert flow.column("Total") == [99, 108, 197, 206, 10]                  # West has one of its own
    pick(pick(flow, "North").edit(one_more))
    assert flow.column("Why") == [None, None, None, "late", None] and flow.column("Total") == [99, 108, 197, 206, 10]
    assert flow.column("Target") == [1, 2, 3, 4, 5]
    pick(pick(flow, "West").edit(lambda sheet: sheet.remove_columns([2])))
    assert list(flow.run().columns) == ["Region", "Sales", "Target", "Total"]
    assert flow.column("Total") == [99, 108, 197, 206, 10]


def test_values_typed_over_all_the_formulas_in_sight():
    # those that are out of sight keep it, and a new row gets it
    after = pd.concat([frame(Region=["South"], Sales=[50]), SALES])
    flow = Flow(SALES, Change=["", "=B2-B1", "=B3-B2", "7", "=B5-B4"], Note=[""] * 5).give(after.iloc[[0, 4]])
    assert flow.type(1, "Note", "x").column("Change") == [None, 7]
    assert flow.give(after).column("Change") == [None, 50, 10, 90, 7, 90]
    flow = pick(Flow(SALES, Total="=B{0}*2"), "West").type(0, "Total", "5")
    assert pick(flow).column("Total") == [200, 220, 400, 420, 5]
    assert pick(flow, "West").type(0, "Total", "6").column("Total") == [6]
    assert pick(flow).column("Total") == [200, 220, 400, 420, 6]


def test_a_formula_of_one_row_typed_behind_a_slicer():
    """With one row in sight it is all there is, and still that row's own."""
    flow = Flow(SALES, Share="=B{0}*2", Own=[""] * 5)
    pick(flow, "West").type(0, "Share", "=B1*3").type(0, "Own", "=B1+7")
    pick(flow, "North").type(1, "Own", "=B1+1000")          # reads the row above it
    assert pick(flow).column("Share") == [200, 220, 400, 420, 900]
    assert flow.column("Own") == [None, None, None, 1200, 307]
    assert flow.give(SALES[::-1]).column("Own") == [307, 1200, None, None, None]
    # in a column that is new as well
    flow = pick(Flow(SALES, Note=list("abcde")), "West")
    flow.edit(lambda sheet: (sheet.insert_column(3, "Tax"), sheet.set_cell(0, 3, "=B1*0.1")))
    assert pick(flow).column("Tax") == [None, None, None, None, 30]


def test_the_first_cells_of_a_column_typed_over_behind_a_slicer():
    """They stay in the first rows, whichever those are."""
    flow = pick(Flow(SALES, Change=["", *(f"=B{r}-B{r - 1}" for r in range(2, 6))]), "West")
    assert flow.type(0, "Change", "5").column("Change") == [5]
    assert pick(flow).column("Change") == [5, 10, 90, 10, 90]
    flow = pick(Flow(SALES, Three=["", "", *(f"=SUM(B{r - 2}:B{r})" for r in range(3, 6))]), "West")
    assert flow.type(0, "Three", "5").column("Three") == [5]
    assert pick(flow).column("Three") == [5, None, 410, 520, 710]


def test_a_formula_copied_back_while_the_row_it_reads_is_out_of_sight():
    """The grid had #REF! for that row, and the table has its place."""
    flow = Flow(SALES, Part="=B{0}/$B$4").type(0, "Part", "7")
    pick(flow, "East").edit(lambda sheet: sheet.set_cell(0, 2, sheet.cell(1, 2).replace("B2", "B1")))
    assert flow.grid().rows[0][2] == "=B1/#REF!" and flow.stored.rows[0][2] == "=B1/$B$4"
    assert pick(flow).column("Part") == [pytest.approx(sales / 210) for sales in SALES["Sales"]]


def test_held_until_submit_behind_a_slicer():
    for way in (submit, lambda *flow: set_mode(*flow, "live")):
        flow = Flow(SALES, Budget=list("12345"), Total="=B{0}+C{0}")
        flow.graph.set_param(flow.table.id, "apply", "submit")
        pick(flow, "North").type(1, "Budget", "7")
        assert describe_pending(flow.table) == "1 change not submitted" and flow.stored.rows[3][2] == "4"
        assert flow.grid().n_rows == 2                                      # the draft has what is in sight
        flow.type(1, "Budget", "4")
        assert not draft_of(flow.table)                                     # typed back
        flow.type(1, "Budget", "8")
        way(flow.graph, flow.stack, flow.table.id)
        assert pick(flow).column("Budget") == [1, 2, 3, 8, 5] and not draft_of(flow.table)
        flow.stack.undo()
        assert flow.stored.rows[3][2] == "4" and draft_of(flow.table)


def test_the_file_changed_as_well_while_the_slicer_was_set():
    flow = Flow(SALES, Budget=list("12345"))
    after = pd.concat([frame(Region=["North"], Sales=[190]), SALES[::-1]])
    pick(flow, "North", after).type(0, "Budget", "6")
    assert pick(flow, "", after).column("Budget") == [6, 5, 4, 3, 2, 1]


def test_the_file_changed_while_an_edit_was_held():
    flow = budgets()
    flow.graph.set_param(flow.table.id, "apply", "submit")
    flow.type(1, "Budget", "23").give(NEXT["one more on top"])
    assert [row[0] for row in flow.grid().rows] == ["East", "North", "West"]    # the edit is still shown as it was made
    assert flow.run()["Budget"].tolist()[1:] == [11, 22, 33]
    submit(flow.graph, flow.stack, flow.table.id)
    assert flow.beside("Budget") == {"Centre": None, "East": 11, "North": 23, "West": 33}


def test_one_of_two_equal_rows_is_gone_and_something_is_typed():
    """The one that is there has the value, so it comes first of the two."""
    given = frame(Region=["North", "East", "North"], Sales=[6, 2, 6])
    flow = Flow(given, Note=["late", "", ""])
    flow.give(frame(Region=["East", "North"], Sales=[2, 6]))
    assert flow.column("Note") == [None, "late"]
    assert flow.type(0, "Note", "ask").column("Note") == ["ask", "late"]
    assert flow.give(given).column("Note") == ["late", "ask", None]


def test_import_input_into_table_says_what_goes(qtbot, registry):
    from flograph.ui.mainwindow import MainWindow
    window = MainWindow(registry)
    window.confirm_close = False
    qtbot.addWidget(window)
    flow, said = budgets(), []
    flow.graph, flow.stack, flow.cache = window.graph, window.undo_stack, window.engine.cache
    data = flow.table.params["data"]
    flow.source, flow.table = (window.graph.add_node(registry.instantiate("flograph.io.table")) for _ in "ab")
    flow.graph.connect(flow.source.id, "table", flow.table.id, "table")
    flow.graph.set_param(flow.table.id, "data", data)
    window.show_status = lambda text, *_: said.append(text)
    for given, beside in ((REGIONS, BUDGET), (REGIONS[:2], {"East": 11, "North": 22})):
        flow.give(given)
        window._import_input_into_table(flow.table.id)
        assert flow.beside("Budget") == beside and not flow.said.losses
    assert "went" not in said[0] and "1 value typed beside rows that aren't there now went" in said[1]
    flow.stack.undo()
    assert flow.give(REGIONS).beside("Budget") == BUDGET


# ------------------------------------------------- the input's own cells

@pytest.mark.parametrize("held", [False, True])
def test_a_cell_of_the_input_that_was_typed_over(held):
    """The next run has the input's again. The row is known by it."""
    flow = budgets()
    flow.graph.set_param(flow.table.id, "apply", "submit" if held else "live")
    flow.edit(lambda sheet: (sheet.set_cell(0, 0, "Est"), sheet.set_cell(0, 2, "12")))
    if held:
        assert flow.grid().rows[0] == ["Est", "100", "12"] and describe_pending(flow.table) == "2 changes not submitted"
        submit(flow.graph, flow.stack, flow.table.id)
    assert flow.stored.rows[0] == ["East", "100", "12"] and "over" not in flow.table.params["data"]
    assert flow.give(NEXT["one more on top"]).beside("Budget") == {"Centre": None, **BUDGET, "East": 12}


def test_a_type_given_to_a_column_of_the_input():
    from flograph.ui.spreadsheet import SheetModel
    flow = budgets(REGIONS.assign(Region=["05/01/2026", "06/01/2026", "07/01/2026"]))
    model = SheetModel(sheet_to_dict(flow.grid()))
    model.set_column_type(0, "date")
    assert model.sheet.rows[0][0] == "2026-01-05"
    commit_edit(flow.graph, flow.stack, flow.table.id, model.sheet_dict())
    assert flow.stored.rows[0][0] == "05/01/2026"


def test_after_the_wire_was_cut_what_is_typed_is_the_tables():
    flow = budgets()
    flow.graph.disconnect(next(iter(flow.graph.connections)))
    flow.edit(lambda sheet: sheet.set_cell(0, 0, "Centre"))
    assert flow.stored.rows[0][0] == "Centre" and "over" not in flow.table.params["data"] and flow.stored.unplugged


# ------------------------------------------------- the wire, cut and drawn

def test_a_step_tried_in_front_that_gave_other_rows():
    from flograph.core.sheet.engine import cut_off, look_on
    flow = dressed().type(1, "Note", "b").type(5, "Note", "f")
    for tried in (flow.given[::-1], flow.given[3:], flow.given[:0]):
        want, stored = sheet_to_dict(flow.grid()), flow.stored
        shown = parse_sheet(merged_linked_sheet(flow.give(tried).graph, flow.cache, flow.table.id))
        cut_off(shown, stored)
        shown = parse_sheet(json.loads(json.dumps(sheet_to_dict(shown))))
        shown.columns[2].width = 150
        look_on(shown)
        flow.table.params["data"] = json.dumps(sheet_to_dict(shown))
        flow.give(frame(Region=list("ABCDEF"), Sales=[1, 2, 3, 4, 5, 6]))
        out = sheet_to_dict(flow.grid())
        assert out["columns"][2].pop("width") == 150
        want["columns"][2].pop("width", None)
        assert out == want


def test_a_step_tried_in_front_that_left_one_row():
    """The table keeps the others, with nothing in them, so that the formula
    in that one row isn't taken for the column's."""
    from flograph.engine.introspect import orphaned_table_sheets
    flow = Flow(REGIONS, Own=["=B1*2", "", ""]).give(REGIONS[:1])
    wire = flow.graph.input_connection(flow.table.id, "table")
    ((_, data),) = orphaned_table_sheets(flow.graph, flow.cache, conn_ids=[wire.id])
    flow.table.params["data"] = data
    assert flow.give(REGIONS).column("Own") == [200, None, None]


# ---------------------------------------------------------- older files

def test_a_file_saved_before_this():
    """It has the input's cells of the last edit, like one of now, unless it
    was typed before the input ran. That one goes by place, and says so."""
    data = {"version": 2, "columns": [{"name": n} for n in ("Region", "Sales", "Budget", "Total")],
            "rows": [["East", "100", "11", "=B1+C1"], ["North", "200", "22", "=B2+C2"], ["West", "300", "33", "=B3+C3"]]}
    flow = Flow(NEXT["one more on top"])
    for more in ({"wired": ["Region", "Sales"]}, {}):
        flow.table.params["data"] = json.dumps(data | more)
        assert flow.beside("Budget") == {"Centre": None, **BUDGET} and flow.column("Total") == [50, 131, 242, 353]
    for more in ({"wired": ["Region", "Sales"]}, {"wired": []}, {}):
        flow.table.params["data"] = json.dumps(data | more | {"rows": [["", "", *row[2:]] for row in data["rows"]]})
        assert flow.give(NEXT["one more on top"]).column("Budget") == [11, 22, 33, None]
        assert flow.column("Total") == [61, 142, 253, 320]
        assert said(flow, "no record of the rows", "Check it")
        assert flow.type(0, "Budget", "12").give(NEXT["another order"]).beside("Budget") == {"West": None, "East": 22, "North": 33}


@pytest.mark.parametrize("wired", [{}, {"wired": ["Day", "Rain"]}])
def test_a_file_saved_before_this_whose_rows_are_all_gone(wired):
    """No day is there any more, so nothing says which column names the rows,
    and all is joined by place, as it was. Now it is said."""
    then, now = (pd.date_range(day, periods=3).strftime("%Y-%m-%d") for day in ("2026-01-05", "2026-01-12"))
    flow = Flow(frame(Day=now, Rain=[1.5, 2.5, 3.5]))
    flow.table.params["data"] = json.dumps({
        "version": 2, "columns": [{"name": n} for n in ("Day", "Rain", "Remark")], **wired,
        "rows": [[day, "10.5", word] for day, word in zip(then, ("rain", "sun", "hail"))]})
    assert flow.column("Remark") == ["rain", "sun", "hail"] and said(flow, "no column tells which is which", "from the first row on")
    flow.give(frame(Day=then, Rain=[1.5, 2.5, 3.5]))
    assert flow.column("Remark") == ["rain", "sun", "hail"] and not flow.said.losses
    # from the first entry on it goes by the day
    flow.type(1, "Remark", "fog").give(frame(Day=now, Rain=[4.5, 5.5, 6.5]))
    assert flow.stored.known == ["Day"] and flow.column("Remark") == [None] * 3
    assert kept(flow, "3 values typed in 'Remark'", "such as 'rain' beside '2026-01-05'")


def test_one_row_typed_before_there_was_an_input():
    flow = Flow(REGIONS[:1])
    flow.table.params["data"] = json.dumps({"version": 2, "columns": [{"name": "Budget"}], "rows": [["7"]]})
    assert flow.column("Budget") == [7] and not flow.said.losses
    assert flow.give(REGIONS).column("Budget") == [7, None, None] and said(flow, "no record of the rows")


def test_quite_another_table():
    flow = budgets().give(frame(Name=["x", "y", "z"], City=["u", "v", "w"], Age=[1, 2, 3]))
    assert flow.column("Budget") == [None] * 3 and kept(flow, "3 values typed in 'Budget'", "such as '11' beside 'East'")
    assert flow.give(REGIONS).beside("Budget") == BUDGET and not flow.said.losses


# --------------------------------------------------------- both ways, and size

def test_the_run_and_the_grid_agree_whatever_comes():
    """`column` compares the two. Here each value says beside which row it
    was typed, for rows that have a name of their own."""
    pick_from = random.Random(20261227)
    names = [f"{a}{b}" for a in "KLMN" for b in "abcd"]
    flow, typed = Flow(frame(Name=names, Net=range(16)), Said=[""] * 16, Twice="=B{0}*2"), {}
    for turn in range(60):
        rows = pick_from.sample(names, pick_from.randint(1, 16))
        if turn % 3:
            rows.sort()
        flow.give(frame(Name=rows, Net=[pick_from.randint(0, 9) for _ in rows]))
        assert flow.beside("Said", "Name") == {name: typed.get(name) for name in rows}
        assert flow.column("Twice") == [2 * net for net in flow.given["Net"]]
        for _ in range(turn % 3):
            at = pick_from.randrange(len(rows))
            typed[rows[at]] = f"{rows[at]} {turn}"
            flow.type(at, "Said", typed[rows[at]])


def slowly(was: list, now: list, key: list, kinds: list) -> tuple:
    """`rows.found` written out, with no care for how long it takes: which
    row each one was, and the ones with a remark."""
    def name(row) -> tuple:
        return tuple(row[c] for c in key)

    came: list = [None] * len(now)
    for same in (lambda row: row, name):
        then = [same(old) for i, old in enumerate(was) if i not in came]
        left = [same(row) for r, row in enumerate(now) if came[r] is None]
        for r, row in [*enumerate(now)][:len(was)]:     # one still in its place, if there are more on one side
            if came[r] is None and r not in came and same(was[r]) == same(row) \
                    and then.count(same(row)) != left.count(same(row)):
                came[r] = r
        for r, row in enumerate(now):
            if came[r] is None:
                came[r] = next((i for i, old in enumerate(was) if i not in came and same(old) == same(row)), None)
    text = [c for c, kind in enumerate(kinds) if kind in ("word", "code")]
    rest = [c for c in text if c not in key and len({row[c] for row in now}) > 1]
    names = [[*map(name, side)] for side in (was, now)]
    doubt = set()
    for r, i in enumerate(came):
        if i is None:
            continue
        old, row = was[i], now[r]
        if any(name(row)) and names[0].count(name(row)) == names[1].count(name(row)) == 1:
            if all(kinds[c] == "word" for c in key) and len(rest) > 1 and all(old[c] != row[c] for c in rest):
                doubt.add(r)
        elif old != row or was.count(row) != now.count(row):
            doubt.add(r)
    return came, doubt


def test_the_matching_against_one_written_out_slowly():
    from flograph.core.sheet.naming import choose
    from flograph.core.sheet.same_rows import found
    from flograph.core.sheet.schema import Sheet
    pick_from = random.Random(20261229)
    make = {"word": lambda k: pick_from.choice(["Acme", "Bolt", "Core", "Dale", "Eddy", "Fox", "Gale", ""]),
            "code": lambda k: f"P-{pick_from.randint(k, k + 1)}", "whole": lambda k: str(pick_from.randint(1, 9)),
            "money": lambda k: f"{pick_from.randint(1, 40) / 4}"}
    doubtful = matched = 0
    for _ in range(3000):
        kinds = pick_from.choices(["word", "code", "whole", "money"], [4, 1, 3, 2], k=pick_from.randint(1, 4))
        was = [[make[kind](k) for kind in kinds] for k in range(pick_from.randint(2, 6))]
        now = [[make[kind](k) if pick_from.random() < 0.2 else cell for kind, cell in zip(kinds, row)]
               for k, row in enumerate(was) if pick_from.random() < 0.85]
        now += [[make[kind](k) for kind in kinds] for k in range(6, 6 + pick_from.randint(0, 2))]
        if pick_from.random() < 0.3:
            pick_from.shuffle(now)
        types = {"whole": "integer", "money": "number"}
        columns = [ColumnSpec(f"C{c}", types.get(kind, "auto")) for c, kind in enumerate(kinds)]
        names = [column.name for column in columns]
        key = choose(names, [column.type for column in columns], was)
        # a column with one value in all rows has a test of its own
        if not now or was == now or not key or any(
                kind in ("word", "code") and len(cells) == 1 for kind, cells in zip(kinds, map(set, zip(*was)))):
            continue
        out = found(Sheet(columns, [[*row] for row in now]),
                    Sheet(columns, [[*row] for row in was], wired=names, known=[names[c] for c in key]))
        assert (out.came, set(out.unsure)) == slowly(was, now, key, kinds), (kinds, key, was, now)
        doubtful += bool(out.unsure)
        matched += len(now) - out.came.count(None)
    assert doubtful > 200 and matched > 4000


def test_the_work_grows_with_the_rows_and_no_faster(monkeypatch):
    """Counted, not timed: how often a formula is read, and a row compared."""
    from flograph.core.sheet import rows
    from flograph.core.sheet.engine import merge_linked_sheet
    from flograph.core.sheet.rest import with_the_rest
    read, cells = [], []
    monkeypatch.setattr(rows, "_well_formed", lambda src, real=rows._well_formed: read.append(src) or real(src))
    monkeypatch.setattr(rows.amounts, "cell", lambda text, real=rows.amounts.cell: cells.append(text) or real(text))
    names = [f"R{n:05}" for n in range(4000)]
    given = [{"name": "Name", "type": "text"}, {"name": "Net", "type": "integer"}]
    data = {"version": 2, "wired": ["Name", "Net"], "columns": [*given, {"name": "Said"}, {"name": "Twice"}],
            "rows": [[name, str(n % 50), f"s{n}", f"=B{n + 1}*2+$B$7"] for n, name in enumerate(names)]}
    stored, shuffled = parse_sheet(data), random.Random(1).sample(names, 4000)
    base = parse_sheet({"columns": given, "rows": [[name, "5"] for name in shuffled]})
    merged = merge_linked_sheet(base, stored)
    assert [row[2] for row in merged.rows] == [f"s{int(name[1:])}" for name in shuffled]
    base.rows = base.rows[:20]
    seen = merge_linked_sheet(base, stored)
    seen.set_cell(3, 2, "new")
    whole = with_the_rest(seen, stored)
    assert whole.n_rows == 4000 and sum(row[2] == "new" for row in whole.rows) == 1
    assert len(read) < 100 and len(cells) < 2500
