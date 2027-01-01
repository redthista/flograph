"""HtmlView (aka PlotlyView): renders any HTML in an embedded QWebEngineView,
shared by the webview canvas card and dashboard tiles. It accepts whatever a
node's run() returns — a raw HTML string, or any object with `to_html()`
(Plotly) or `_repr_html_()` (folium, Altair, pandas Styler, …) — so a visual
node can be built from *any* Python library. The webview is created lazily on
first content — Chromium is heavy and the import can be missing on trimmed
PySide6 installs — and the page loads from a temp file, not setHtml: a
self-contained Plotly page embeds all of plotly.js (~3 MB) and setHtml caps
content at 2 MB.

When Chromium fails, it fails *silently*: a page that will not load, and a
page whose renderer process is killed, both leave a blank white rectangle
that is indistinguishable from a node returning an empty chart. So the view
watches for both and says which happened — and a dead renderer is reloaded
once first, because one lost to a momentary squeeze comes back."""
from __future__ import annotations

import uuid
import weakref
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from flograph.core import html as core_html
from flograph.core.chart_grid import DEFAULT_DIRECTION
from flograph.ui import theme as _theme  # noqa: E402

RUN_PROMPT = "Run the graph to see the view here."
NO_WEBENGINE = ("Qt WebEngine is not available — install the full PySide6 "
                "package (Tools > Manage Packages) to display web views.")
LOAD_FAILED = ("This view's page did not load. The HTML is written to a temp "
               "file and handed to Qt WebEngine, so a failure here is "
               "Chromium's rather than the node's — re-run the node to try "
               "again.")
ASKED_FOR_A_FILE = ("This view asked for {what} on this PC. flograph doesn't "
                    "let it: a page could send on what it finds. A picture can "
                    "be put into the page itself.")
RENDERER_GONE = ("Qt WebEngine gave up on this view: {why}. It was reloaded "
                 "once and went again. A very large chart or a machine short "
                 "of memory are the usual causes.")

#: Plotly's own default look: white paper, a pale blue-grey plot area. A
#: figure still wearing it was never styled by its node -- no template
#: chosen, no chart rules, no Plotly Style -- so it is the one kind a card
#: may re-dress for a dark theme (see `themed_for_display`).
_PLOTLY_DEFAULT_PAPER = "white"
_PLOTLY_DEFAULT_PLOT = "#E5ECF6"


def _wears_default_look(fig) -> bool:
    layout = getattr(fig, "layout", None)
    if layout is None or not hasattr(fig, "update_layout"):
        return False
    try:
        if (layout.paper_bgcolor is not None
                or layout.plot_bgcolor is not None
                or layout.font.color is not None):
            return False                 # the node chose its own colours
        base = layout.template.layout
        return (str(base.paper_bgcolor) == _PLOTLY_DEFAULT_PAPER
                and str(base.plot_bgcolor).upper() == _PLOTLY_DEFAULT_PLOT)
    except Exception:                    # not a plotly figure after all
        return False


def themed_for_display(content):
    """`content` as a card should draw it under the current theme.

    Display only, never the node's output: in a dark theme, a Plotly figure
    on Plotly's default look is drawn from a *copy* re-dressed in
    ``plotly_dark`` on the card's own colour, so it is not a white sheet in a
    dark window. Everything else -- an explicit template, chart rules, a
    Plotly Style, raw HTML, a light theme -- is handed back untouched. The
    cached figure, Open in Browser, reports and exports keep the node's own
    look, and nothing here can make a node run again.
    """
    if not _theme.is_dark():
        return content
    if isinstance(content, (list, tuple)):
        themed = [themed_for_display(item) for item in content]
        return content if all(a is b for a, b in zip(themed, content)) \
            else type(content)(themed)
    if not _wears_default_look(content):
        return content
    import plotly.graph_objects as go
    import plotly.io as pio
    card = _theme.color("canvas", "NODE_BODY").name()
    copy = go.Figure(content)
    for name in ("_flograph_config", "_flograph_post_script"):
        if hasattr(content, name):
            setattr(copy, name, getattr(content, name))
    copy.update_layout(template=pio.templates["plotly_dark"],
                       paper_bgcolor=card, plot_bgcolor=card)
    return copy


#: every live view, so a theme switch can re-dress what they show
_VIEWS: "weakref.WeakSet" = weakref.WeakSet()


def _on_theme_changed() -> None:
    for view in list(_VIEWS):
        try:
            view.restyle()
        except RuntimeError:             # its C++ side is already gone
            pass


_theme.on_change(_on_theme_changed)


#: Chromium's word for why a page's process went away, keyed by
#: QWebEnginePage.RenderProcessTerminationStatus. Plain ints, so the message
#: can be built and tested without importing WebEngine.
TERMINATION = {
    0: "the renderer exited normally",
    1: "the renderer exited abnormally",
    2: "the renderer crashed",
    3: "the renderer was killed",
}


def termination_reason(status, code) -> str:
    """Why a page's renderer stopped, in words, for the card to show.

    A webview whose renderer dies goes *blank* and says nothing — the widget
    is still there, the page behind it is not. That is indistinguishable
    from "the node produced an empty chart" unless the view says so, which
    is the whole reason this text exists.
    """
    return (f"{TERMINATION.get(int(status), 'the renderer stopped')} "
            f"(exit code {int(code)})")

_plotly_tmp = None  # TemporaryDirectory for the HTML, cleaned at exit


def _plotly_html_path(token: str):
    import tempfile
    global _plotly_tmp
    if _plotly_tmp is None:
        _plotly_tmp = tempfile.TemporaryDirectory(prefix="flograph-plotly-")
    return Path(_plotly_tmp.name) / f"{token}.html"


# The coercion itself lives in flograph.core.html: the same function has to
# answer for the embedded view and for "Open in Browser", or the two would
# drift into showing different pages. Re-exported here because the canvas,
# the dashboard and the report all import it from this module.
to_html = core_html.to_html
STACK_ITEM_HEIGHT = core_html.STACK_ITEM_HEIGHT


class PlotlyView(QWidget):
    #: (param name, JSON payload) written by the page itself via
    #: `flograph.set(...)` — only ever emitted once set_interactive(True) has
    #: been called. Raw and unvetted: the host owns the node, so the host
    #: decides what the node allows (flograph.core.bridge.accept).
    param_written = Signal(str, str)
    #: the same, from a page nobody has clicked or typed in yet
    write_refused = Signal(str, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # The page-writes-back channel, off until a host turns it on: a
        # channel per web view is not free and an ordinary chart has nothing
        # to say. The receiver outlives the QWebEngineView, which set_content
        # destroys and rebuilds to give back a big chart's memory.
        self._interactive = False
        self._receiver = None
        # per-instance file token: a canvas card and a dashboard tile showing
        # the same node must not race on one HTML file
        self._token = uuid.uuid4().hex
        self.view = None  # the QWebEngineView, once built
        # the file currently in front of the view, so a page whose renderer
        # died can be reloaded without waiting for the next run
        self._path = None
        self._retried = False
        self._loaded = False    # that file, by the view (see has_drawn)
        # (columns, rows, direction) for a stacked list — see
        # core.chart_grid. The host sets it from the node's own params.
        self._grid = (0, 0, DEFAULT_DIRECTION)
        self._content = None   # last content, so set_grid can re-render
        # whether what is shown was re-dressed for the theme, so a switch
        # re-renders only views whose look depends on it
        self._themed = False
        _VIEWS.add(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._layout = layout

        self.prompt = RUN_PROMPT    # while there is nothing to show
        placeholder = QLabel(self.prompt)
        placeholder.setAlignment(Qt.AlignCenter)
        placeholder.setWordWrap(True)
        _theme.set_qss(placeholder, "color: palette(mid);")
        layout.addWidget(placeholder, 1)
        self.placeholder = placeholder
        #: the files its page asked for and didn't get, and what says so
        self._refused: list[str] = []
        self._notice = None

    def _ensure_view(self):
        if self.view is not None:
            return self.view
        try:
            from PySide6.QtWebEngineCore import QWebEngineSettings

            from ..webprofile import guard, new_view
            view = new_view()
        except ImportError:
            return None
        if self._notice is None and guard() is not None:
            self._notice = QLabel()
            self._notice.setTextFormat(Qt.PlainText)
            self._notice.setWordWrap(True)
            self._notice.setContentsMargins(8, 4, 8, 4)
            self._notice.hide()
            self._layout.addWidget(self._notice)
            guard().refused.connect(self._on_refused)
        # content is loaded from a local temp file (see set_content), and Qt
        # WebEngine's default local-content sandbox blocks that file from
        # fetching remote subresources — so a folium/Leaflet map or any
        # library relying on a CDN script tag would load the page but never
        # run the script it points to.
        view.settings().setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls,
            True)
        view.hide()
        # A page that fails to load, or whose renderer Chromium kills, leaves
        # a blank white rectangle and no clue whose fault it was. Both are
        # said out loud instead.
        view.loadFinished.connect(self._on_load_finished)
        view.page().renderProcessTerminated.connect(self._on_renderer_gone)
        self._layout.insertWidget(0, view, 1)
        self.view = view
        if self._interactive:
            self._install_bridge(view)
        return view

    def set_interactive(self, interactive: bool) -> None:
        """Let this view's page write back (see flograph.core.bridge).

        Called by the host from the node's spec. Applied to a view that
        already exists as well as to the next one built, so toggling it —
        editing a node's code to add NODE['interactive'] — takes effect
        without rebuilding the card.
        """
        interactive = bool(interactive)
        if interactive == self._interactive:
            return
        self._interactive = interactive
        if interactive and self.view is not None:
            self._install_bridge(self.view)

    def _install_bridge(self, view) -> None:
        from flograph.ui.web_bridge import BridgeReceiver, install
        if self._receiver is None:
            self._receiver = BridgeReceiver(self)
            self._receiver.param_written.connect(self.param_written)
            self._receiver.write_refused.connect(self.write_refused)
        install(view, self._receiver)

    def set_grid(self, columns: int = 0, rows: int = 0,
                 direction: str = DEFAULT_DIRECTION) -> None:
        """How a *list* of figures should be arranged: 0 means work it out.

        Re-renders immediately from the content already on show — a param
        change evicts the node's cache, so waiting for a run would leave
        the old arrangement up (see FigureView.set_grid).
        """
        grid = (columns, rows, direction)
        if grid == self._grid:
            return
        self._grid = grid
        if isinstance(self._content, (list, tuple)) and self._content:
            self.set_content(self._content)

    def set_prompt(self, text: str) -> None:
        """What to say in the place of the view until there is one."""
        if self.placeholder.text() == self.prompt:
            self.placeholder.setText(text)
        self.prompt = text

    def set_content(self, content) -> None:
        """Render freshly computed content (or None) into the embedded webview
        — a raw HTML string, or any object with to_html()/_repr_html_(). Call
        from the GUI thread only."""
        self._content = content
        shown = themed_for_display(content)
        self._themed = shown is not content
        html = to_html(shown, *self._grid)
        if html is None:
            if self.view is not None:
                # Drop the renderer, not just the page. A renderer's heap
                # stays at its peak even after navigating it away, so the
                # only way to give back the memory a big chart took is to
                # destroy the view; _ensure_view rebuilds it lazily when the
                # next content arrives.
                self._drop_view()
            self._path = None
            self._forget_refused()
            self.placeholder.setText(self.prompt)
            self.placeholder.show()
            return
        view = self._ensure_view()
        if view is None:
            self.placeholder.setText(NO_WEBENGINE)
            self.placeholder.show()
            return
        # the page's own colour before (and around) what it draws: the card's
        # for a chart re-dressed for a dark theme, so it does not flash
        # white while loading; Chromium's white for everything else, which
        # is what HTML that sets no background was written against
        page = getattr(view, "page", None)
        if callable(page):
            from PySide6.QtGui import QColor
            page().setBackgroundColor(
                _theme.color("canvas", "NODE_BODY") if self._themed
                else QColor("white"))
        from ..webprofile import write_page
        path = _plotly_html_path(self._token)
        url = write_page(path, html)
        self._path = path
        self._forget_refused()
        # new content gets its own retry: one bad chart having killed the
        # renderer must not spend the next one's second chance
        self._retried = False
        self._loaded = False
        view.load(url)
        self.placeholder.hide()
        view.show()

    def restyle(self) -> None:
        """The theme changed: re-render, but only a figure whose look comes
        from the theme (one on Plotly's default) -- reloading every web view
        on a switch would be slow for nothing."""
        if self._content is None:
            return
        if self._themed or themed_for_display(self._content) \
                is not self._content:
            self.set_content(self._content)

    def _drop_view(self) -> None:
        """Take the webview out and let it go."""
        view = self.view
        self.view = None
        if view is None:
            return
        self._layout.removeWidget(view)
        view.hide()
        view.deleteLater()

    def has_drawn(self) -> bool:
        """Whether there is something to see: a page is loaded before what is
        on it has been drawn, and until then it is one colour all over."""
        if self.view is None or self.view.isHidden():
            return True                 # words stand in its place
        if not self._loaded:
            return False
        picture = self.view.grab().toImage().convertToFormat(
            QImage.Format_RGB32)
        pixels = bytes(picture.constBits())
        return pixels != pixels[:4] * (len(pixels) // 4)

    def _on_refused(self, page: str, file: str) -> None:
        """Somebody's page asked for a file it doesn't get. What was made for
        this PC alone would otherwise be short of a picture and not say why."""
        if self._path is None or Path(page) != self._path or (
                file in self._refused):
            return
        self._refused.append(file)
        name = self._refused[0].replace("\\", "/").rstrip("/").split("/")[-1]
        others = len(self._refused) - 1
        self._notice.setText(ASKED_FOR_A_FILE.format(
            what=f"the file {name[:60]}" + (
                f" and {others} more" if others else "")))
        self._notice.show()

    def _forget_refused(self) -> None:
        self._refused.clear()
        if self._notice is not None:
            self._notice.hide()

    def _fail(self, message: str) -> None:
        """Put a reason where the page should have been."""
        if self.view is not None:
            self.view.hide()
        self.placeholder.setText(message)
        self.placeholder.show()

    def _on_load_finished(self, ok: bool) -> None:
        self._loaded = True
        if not ok:
            self._fail(LOAD_FAILED)
            return
        self.placeholder.hide()
        if self.view is not None:
            self.view.show()

    def _reload(self) -> None:
        """Build a fresh view and put the same file back in front of it."""
        from ..webprofile import page_url
        self._drop_view()
        view = self._ensure_view()
        if view is None:
            return
        self._loaded = False
        view.load(page_url(self._path))
        self.placeholder.hide()
        view.show()

    def _on_renderer_gone(self, status, code) -> None:
        """Chromium killed the page's process.

        The widget survives it; the page does not, so what is left is a
        blank rectangle that will never paint again. Rebuild it and reload
        the same file **once** — a renderer lost to a momentary squeeze
        comes back, and that is the common case. A second death on the same
        content is reported rather than retried, or a page that kills the
        renderer every time would loop forever.
        """
        why = termination_reason(status, code)
        if self._retried or self._path is None:
            self._fail(RENDERER_GONE.format(why=why))
            return
        self._retried = True
        self._reload()

    # historical name — callers still push output via set_figure()
    set_figure = set_content

    def set_zoom(self, factor: float) -> None:
        """Chromium zooms natively (and stays crisp) — callers drive this
        instead of scaling the widget through a graphics transform."""
        if self.view is not None:
            self.view.setZoomFactor(factor)


# neutral name for the generalized any-HTML view; PlotlyView stays as the
# historical alias used across the canvas and dashboard imports
HtmlView = PlotlyView
