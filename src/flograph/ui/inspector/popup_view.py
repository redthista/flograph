"""PopupView: a non-modal window showing one node's cached output for one
port, live-updating as the node re-runs. Multiple can be open at once, for
the same or different nodes — opened from the canvas's node context menu."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QVBoxLayout, QWidget

from flograph.core import Graph
from flograph.engine import ExecutionEngine

from .view_for import view_for


class PopupView(QDialog):
    def __init__(self, graph: Graph, engine: ExecutionEngine,
                 node_id: str, port_name: str, parent=None) -> None:
        super().__init__(parent, Qt.Window)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self._graph = graph
        self._engine = engine
        self._node_id = node_id
        self._port_name = port_name
        self._current_widget: Optional[QWidget] = None

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(4, 4, 4, 4)

        engine.node_succeeded.connect(self._on_node_ran)
        engine.node_failed.connect(self._on_node_ran)
        graph.events.dirty_changed.connect(self._on_dirty_changed)
        graph.events.node_removed.connect(self._on_node_removed)
        self.destroyed.connect(self._disconnect)

        self._refresh()
        self.resize(640, 480)

    def _disconnect(self, *_args) -> None:
        for sig, slot in (
            (self._engine.node_succeeded, self._on_node_ran),
            (self._engine.node_failed, self._on_node_ran),
            (self._graph.events.dirty_changed, self._on_dirty_changed),
            (self._graph.events.node_removed, self._on_node_removed),
        ):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def _refresh(self) -> None:
        # Last-ditch guard: WA_DeleteOnClose destruction is deferred, so an
        # event already in flight (dirty_changed/node_succeeded firing from
        # a reentrant event-loop pump, e.g. a WebEngine chart rendering) can
        # reach here after this dialog's C++ side — and its layout — is
        # already gone, before _disconnect() has had a chance to run.
        import shiboken6
        if not shiboken6.isValid(self):
            return
        # outputs_for, not entry.outputs: a popped-out view is one node the
        # user explicitly opened, so it is worth loading back off disk if the
        # project has not needed it until now.
        outputs = self._engine.cache.outputs_for(self._node_id)
        value = outputs.get(self._port_name)
        # A Show Table puts the look it gives its table on a `style` output
        # beside it, the one its card and tile read; the window reads it too.
        style = outputs.get("style") if self._port_name != "style" else None
        if self._current_widget is not None:
            self._layout.removeWidget(self._current_widget)
            self._current_widget.deleteLater()
        self._current_widget = view_for(value, style=style)
        self._layout.addWidget(self._current_widget)
        node = self._graph.nodes.get(self._node_id)
        stale = bool(node and node.dirty and value is not None)
        self.setWindowTitle(
            f"{node.label if node else '?'} — {self._port_name}"
            + ("  [STALE]" if stale else ""))

    def whose_table(self) -> tuple:
        """What the table in here is called in a file, whose it is, and the
        page it is on."""
        node = self._graph.nodes.get(self._node_id)
        return node.label if node else self._port_name, node, ""

    def _on_node_ran(self, node_id: str, *_args) -> None:
        if node_id == self._node_id:
            self._refresh()

    def _on_dirty_changed(self, node_id: str, _dirty: bool) -> None:
        if node_id == self._node_id:
            self._refresh()

    def _on_node_removed(self, node_id: str) -> None:
        if node_id == self._node_id:
            import shiboken6
            if shiboken6.isValid(self):
                self.close()
