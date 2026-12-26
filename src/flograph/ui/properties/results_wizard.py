"""Set Up Results…: Group By's results as a grid, a row for each line.

The window writes the very lines a person would type (`core.summarise`), so
the Results box stays the one place they are kept. A row nobody changed goes
back as it was typed. A note, an empty line and a line that can't be read have
a row too, with their text in it: they stay as they are unless somebody
removes them.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Optional

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QDialogButtonBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from flograph.core import headings
from flograph.core.summarise import (
    CALCULATIONS, ROWS, ROWS_HELP, column_of, read_line, write_line,
)
from flograph.core.text_assist import lint_results
from flograph.ui import theme as _theme

_NAME, _HOW, _COLUMN = range(3)


class ResultsWizard(QDialog):
    """`text()` is what OK hands back for the Results box. `sample` is the
    first rows of the table coming in, or only its headings, or None."""

    def __init__(self, params: dict, sample=None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Set Up Results")
        self.resize(760, 560)
        self._sample = sample
        self._columns = list(dict.fromkeys(
            map(str, getattr(sample, "columns", ()))))
        self._by = self._named(params.get("by"))
        #: for each row of the grid the line as it was typed, and what the row
        #: said then: None for a line that is only kept, and for a new row
        self._lines: list[tuple] = []

        layout = QVBoxLayout(self)
        intro = QLabel(
            "Each row is a column of the table that comes out, worked out "
            "for every group. Leave a name empty to use the grey one.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        if not self._columns:
            source = QLabel(
                "The columns coming in aren't known yet: run the step that "
                "feeds this one to choose from them. You can type their "
                "names.")
            source.setObjectName("wizard_source")
            source.setWordWrap(True)
            layout.addWidget(source)

        self.table = QTableWidget(0, 3)
        self.table.setObjectName("wizard_results")
        self.table.setHorizontalHeaderLabels(["Name", "Calculation", "Column"])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(_NAME, QHeaderView.Stretch)
        header.setSectionResizeMode(_HOW, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(_COLUMN, QHeaderView.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        # Tab goes through the boxes and on to the buttons
        self.table.setTabKeyNavigation(False)
        self.table.setFocusPolicy(Qt.NoFocus)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self._buttons = {}
        for name, pressed in (("Add", self.add), ("Remove", self.remove),
                              ("↑ Up", lambda: self.move_row(-1)),
                              ("↓ Down", lambda: self.move_row(1))):
            button = QPushButton(name)
            button.setAutoDefault(False)    # Enter in a name is for OK
            button.clicked.connect(lambda _checked=False, go=pressed: go())
            buttons.addWidget(button)
            self._buttons[name] = button
        buttons.addStretch(1)
        layout.addLayout(buttons)

        layout.addWidget(QLabel("The Results box will read:"))
        self.preview = QPlainTextEdit()
        self.preview.setObjectName("wizard_preview")
        self.preview.setReadOnly(True)
        self.preview.setMaximumHeight(96)
        self.preview.setPlaceholderText(
            "Nothing: one Aggregation of all the Value columns.")
        layout.addWidget(self.preview)
        self.unfinished = QLabel()
        self.unfinished.setObjectName("wizard_unfinished")
        self.unfinished.setWordWrap(True)
        layout.addWidget(self.unfinished)
        self.problems = QLabel()
        self.problems.setObjectName("wizard_problems")
        _theme.set_qss(self.problems, "color: #ef4444;")
        self.problems.setWordWrap(True)
        self.problems.setTextFormat(Qt.PlainText)
        layout.addWidget(self.problems)

        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        self.ok = box.button(QDialogButtonBox.Ok)
        layout.addWidget(box)

        self.table.currentCellChanged.connect(self._show_buttons)
        text = str(params.get("results") or "")
        for line in text.splitlines() if text.strip() \
                else self._one_aggregation(params):
            self._add_line(line)
        if self._lines:
            self.table.selectRow(0)
            self.refresh()
        else:
            self.add()

    # ------------------------------------------------------------- the rows

    def _named(self, setting) -> list[str]:
        """The columns a comma list names, or the names in it as typed."""
        try:
            return [str(name) for name in headings.find_all(
                SimpleNamespace(columns=self._columns), setting, each=True)]
        except ValueError:
            return headings.split(setting)

    def _one_aggregation(self, params: dict) -> list[str]:
        """What the step does now with Results empty, as lines: the way from
        one calculation to several. None where Value columns is empty too."""
        how = str(params.get("agg") or "sum")
        return [write_line(f"{name}_{how}" if name in self._by else name,
                           how, name)
                for name in self._named(params.get("values"))]

    def _add_line(self, line: str) -> None:
        """A row for a line of the box."""
        try:
            result = None if line.lstrip()[:1] in ("", "#") \
                else read_line(line.strip())
        except ValueError:
            result = None
        if result is None:
            self._add_row(line, None, None)
            return
        row = len(self._lines)
        column = result.column
        if self._columns and column:
            try:
                column = str(column_of(self._sample, result))
            except ValueError:
                pass        # said below the grid
        self._add_row(line, None, (result.name if result.named else "",
                                   result.how, column))
        self._lines[row] = line, self._said(row)

    def _add_row(self, typed: str, was: Optional[tuple],
                 now: Optional[tuple]) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self._lines.append((typed, was))
        if now is None:
            kept = QTableWidgetItem(typed)
            kept.setToolTip(typed)
            font = kept.font()
            font.setItalic(True)
            kept.setFont(font)
            self.table.setItem(row, _NAME, kept)
            self.table.setSpan(row, _NAME, 1, 3)
            return
        name, how, column = now
        title = QLineEdit(name)
        what = QComboBox()
        for word, (_pandas, help_) in CALCULATIONS.items():
            what.addItem(f"{word}: {help_}", word)
            if word == "count":
                what.addItem(f"{ROWS}: {ROWS_HELP}", ROWS)
        what.setCurrentIndex(what.findData(how))
        of = QComboBox()
        of.setEditable(True)
        of.setInsertPolicy(QComboBox.NoInsert)
        of.addItems(self._columns)
        of.setCurrentIndex(self._columns.index(column)
                           if column in self._columns else -1)
        of.setEditText(column)
        title.textChanged.connect(self.refresh)
        what.currentIndexChanged.connect(self.refresh)
        of.currentTextChanged.connect(self.refresh)
        for at, cell in ((_NAME, title), (_HOW, what), (_COLUMN, of)):
            self.table.setCellWidget(row, at, cell)
            cell.installEventFilter(self)
        of.lineEdit().installEventFilter(self)

    def _said(self, row: int) -> Optional[tuple]:
        """(name, calculation, column) as a row has them now, or None for a
        line that is only kept."""
        title = self.table.cellWidget(row, _NAME)
        if title is None:
            return None
        how = self.table.cellWidget(row, _HOW).currentData()
        column = self.table.cellWidget(row, _COLUMN).currentText()
        if column not in self._columns:         # typed
            column = column.strip()
        return title.text().strip(), how, "" if how == ROWS else column

    def _line(self, row: int) -> str:
        (typed, was), now = self._lines[row], self._said(row)
        return typed if now == was else write_line(*now)

    def text(self) -> str:
        return "\n".join(map(self._line, range(len(self._lines))))

    # ----------------------------------------------------------- the buttons

    def add(self) -> None:
        row = len(self._lines)
        self._add_row("", None, ("", "sum", ""))
        self.refresh()
        self.table.selectRow(row)
        self.table.cellWidget(row, _NAME).setFocus()

    def remove(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            del self._lines[row]
            self.table.removeRow(row)
            self.table.selectRow(min(row, len(self._lines) - 1))
            self.refresh()

    def move_row(self, step: int) -> None:
        row, to = self.table.currentRow(), self.table.currentRow() + step
        if row < 0 or not 0 <= to < len(self._lines):
            return
        rows = [(*line, self._said(at)) for at, line in enumerate(self._lines)]
        rows[row], rows[to] = rows[to], rows[row]
        self.table.setRowCount(0)
        self._lines = []
        for each in rows:
            self._add_row(*each)
        self.refresh()
        self.table.selectRow(to)

    # ------------------------------------------------------------ following

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Wheel:    # it scrolls, and changes nothing
            QApplication.sendEvent(self.table.viewport(), event)
            return True
        # A click into a row's box makes it the row the buttons are about. It
        # has to be the very cell: with another one current the grid takes the
        # keyboard there, which is a FocusIn again, and so on without end.
        if event.type() == QEvent.FocusIn:
            for row in range(self.table.rowCount()):
                for at in range(3):
                    cell = self.table.cellWidget(row, at)
                    if cell and (cell is obj or cell.isAncestorOf(obj)):
                        self.table.setCurrentCell(row, at)
        return super().eventFilter(obj, event)

    def _show_buttons(self, *_args) -> None:
        row, last = self.table.currentRow(), len(self._lines) - 1
        self._buttons["Remove"].setEnabled(row >= 0)
        self._buttons["↑ Up"].setEnabled(row > 0)
        self._buttons["↓ Down"].setEnabled(0 <= row < last)

    def refresh(self, *_args) -> None:
        """The grey names, the preview and what is wrong with it."""
        unfinished, kept = [], set()
        for row in range(len(self._lines)):
            said = self._said(row)
            if said is None:
                kept.add(row + 1)
                continue
            _name, how, column = said
            of = self.table.cellWidget(row, _COLUMN)
            of.setEnabled(how != ROWS)
            of.lineEdit().setPlaceholderText(
                "" if how == ROWS else "choose a column")
            self.table.cellWidget(row, _NAME).setPlaceholderText(
                ROWS if how == ROWS else f"{how} of {column or '…'}")
            if how != ROWS and not column:
                unfinished.append(row + 1)
        text = self.text()
        self.preview.setPlainText(text)
        for label, lines in (
                (self.unfinished,
                 [f"Row {row}: choose a column, or remove the row."
                  for row in unfinished]),
                (self.problems,
                 [f"Row {found.line}" + (" can't be read and stays as it is"
                                         if found.line in kept else "")
                  + f": {found.message}"
                  for found in lint_results(text, self._sample, self._by)
                  if found.line not in unfinished])):
            label.setText("\n".join(lines))
            label.setVisible(bool(lines))
        self.ok.setEnabled(not unfinished)
        self._show_buttons()


def open_results_wizard(parent: QWidget, graph, stack, sample,
                        node_id: str) -> bool:
    """Open the window on a Group By and write what OK hands back, as one
    undo step. True when anything changed."""
    from ..commands import SetParamCommand

    dialog = ResultsWizard(graph.node(node_id).params, sample, parent)
    accepted, text = dialog.exec() == QDialog.Accepted, dialog.text()
    dialog.deleteLater()
    node = graph.nodes.get(node_id)     # it may be gone meanwhile
    if not accepted or node is None or node.locked \
            or text.splitlines() == node.params["results"].splitlines():
        return False
    stack.push(SetParamCommand(graph, node_id, "results", text, merge=False))
    return True
