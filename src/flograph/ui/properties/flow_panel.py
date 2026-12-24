"""What is set for the flow as a whole. It stands in the Properties panel
where a step's settings are, while no step is selected.

So far that is one thing: which way round the flow's dates are written (see
core/dates.py). The Tools menu has the same two choices.
"""
from __future__ import annotations

from PySide6.QtGui import QUndoStack
from PySide6.QtWidgets import QLabel, QRadioButton, QVBoxLayout, QWidget

from flograph.core import Graph
from flograph.core.dates import DAY, MONTH

from ..commands import SetDateOrderCommand
from ..controls import follow_order

DATES = "Dates written like 03/04/2026 are"
ORDERS = {DAY: "3 April (day first)", MONTH: "4 March (month first)"}
ABOUT_DATES = (
    "How every step in this flow reads a date such as 03/04/2026 when it is "
    "text. A step where you chose a date format keeps to that. The order is "
    "saved in the file, so the figures are the same on any PC.")


def order_of(graph: Graph) -> str:
    """The flow's order: day first where it has none, as the steps have it."""
    return MONTH if graph.date_order == MONTH else DAY


def choose_order(graph: Graph, stack: QUndoStack, order: str) -> None:
    if order != order_of(graph):
        stack.push(SetDateOrderCommand(graph, order))


class FlowPanel(QWidget):
    def __init__(self, graph: Graph, undo_stack: QUndoStack,
                 parent=None) -> None:
        super().__init__(parent)
        from ..settings_dialog import wrapped_tooltip
        self._graph = graph
        tip = wrapped_tooltip(ABOUT_DATES)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 12, 4, 0)
        layout.setSpacing(4)
        layout.addWidget(QLabel("<b>This flow</b>"))
        about = QLabel(DATES)
        about.setWordWrap(True)
        about.setToolTip(tip)
        layout.addWidget(about)
        self.choices = {}
        for order, text in ORDERS.items():
            choice = self.choices[order] = QRadioButton(text)
            choice.setToolTip(tip)
            choice.clicked.connect(lambda _checked=False, order=order:
                                   choose_order(graph, undo_stack, order))
            layout.addWidget(choice)
        layout.addStretch(1)
        follow_order(graph, self)
        self.date_order_changed()

    def date_order_changed(self) -> None:
        self.choices[order_of(self._graph)].setChecked(True)
