"""What a web card's page can't do: be written by a cell of a table, read the
files of this PC, or start a run that nobody asked for.

The last two are tried by a real page, in a process of its own: Chromium reads
some of what it needs as it starts, and a page's workers go another way than
the page itself.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from flograph import weblibs
from flograph.core import svgplot
from flograph.core.html import for_script
from flograph.core.script import compile_run
from flograph.ui import webprofile
from tests.conftest import FakeContext

SRC = Path(__file__).resolve().parents[1] / "src"
#: each way out of a page's script, out of a setting in quotes, and into a gap
#: that the step fills in later
CELLS = ["</script><script>window.OUT=1</script>", "<!--<script>",
         "'><img src=x onerror=OUT=1>", '"><img src=x onerror=OUT=1>',
         "/*MODE*/", "/*PICKED*/", "{{{x}}}"]
WEB_VISUALS = {
    "network_graph": ({"source": "name", "target": "other"}, "edges"),
    "sankey_flow": ({"source": "name", "target": "other", "value": "n"},
                    "table"),
    "circle_pack": ({"group_by": "name", "size_by": "n"}, "table"),
    "calendar_heatmap": ({"date": "day", "value": "n"}, "table"),
    "mermaid": ({"mode": "flowchart", "from_col": "name", "to_col": "other"},
                "data"),
    "waffle": ({"label_column": "name", "value_column": "n"}, "table"),
    "show_web": ({}, "data"),
}


# ------------------------------------------------ a cell stays a text

@pytest.mark.parametrize("value", [CELLS, {"a": [1.5, None, True, "Ann & Bo"]},
                                   "\u2028 £ 日本"])
def test_what_is_written_into_a_script_is_read_back_as_it_was(value):
    written = for_script(value)
    assert json.loads(written) == value
    assert "<" not in written and "/*" not in written


@pytest.mark.parametrize("name", WEB_VISUALS)
def test_a_cell_cannot_become_a_part_of_the_page(name, registry, monkeypatch):
    monkeypatch.setattr(weblibs, "markup", lambda *names, **kw: "")
    params, port = WEB_VISUALS[name]
    spec = registry.get(f"flograph.viz.{name}")
    table = pd.DataFrame({
        "name": CELLS, "other": [f"to {cell}" for cell in CELLS],
        "n": range(1, len(CELLS) + 1),
        "day": pd.date_range("2026-01-01", periods=len(CELLS))})

    def page(**more) -> str:
        context = FakeContext(params={**spec.default_params(), **params,
                                      **more})
        outputs = compile_run(spec.source, name)(context, **{port: table})
        return outputs["html" if "html" in outputs else "view"]

    for shown in (page(), page(
            selected=json.dumps(CELLS), on_click="select many")
            if spec.param("selected") else ""):
        for cell in CELLS[:4]:
            assert cell not in shown


def test_what_was_clicked_cannot_either():
    script = svgplot.click_script(CELLS, "select many")
    assert script.count("</script>") == 1 and CELLS[1] not in script


# ------------------------------------------------ its files

def test_the_policy_comes_before_all_that_a_page_holds(tmp_path):
    """And the page is laid out as it would be without one."""
    doctype = '<!DOCTYPE html PUBLIC "-//W3C//DTD HTML 4.0//EN">'
    for given, expected in {
            "<p>hi": "{}<p>hi",
            f"\n {doctype}\n<html>": f"\n {doctype}{{}}\n<html>",
            "\ufeff<!doctype html><p>": "\ufeff<!doctype html>{}<p>",
            # A comment ends sooner than it seems to, and what follows runs.
            "<!-- --!><script>x</script> --><!doctype html>":
                "<!doctype html>{}<!-- --!><script>x</script> --><!doctype "
                "html>"}.items():
        url = webprofile.write_page(tmp_path / "page.html", given)
        assert (tmp_path / "page.html").read_text(
            encoding="utf-8") == expected.format(webprofile._POLICY)
        assert webprofile.may_open(url.toLocalFile())


def test_only_its_own_files_are_for_a_page(tmp_path, monkeypatch):
    monkeypatch.setattr(webprofile, "_pages", set())
    monkeypatch.setattr(weblibs, "store_dir", lambda: tmp_path / "weblibs")
    page = tmp_path / "page.html"
    webprofile.page_url(page)
    store = tmp_path / "weblibs"
    for fine in (page, store / "d3" / "7" / "d3.js"):
        assert webprofile.may_open(str(fine))
    for no in (tmp_path / "other.html", tmp_path, store, "", "//server/x.png",
               f"{store}/../notes.txt", f"{store}-other/d3.js"):
        assert not webprofile.may_open(str(no))


TRIES = '''
import http.server, json, os, sys, threading, time
from pathlib import Path
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
app = QApplication(["x"])
from flograph import weblibs
from flograph.ui.inspector.plotly_view import PlotlyView
from flograph.ui.report.web_preview import PREVIEW_PLOTLY, WebPreview

class Web(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(b"the web")
    def log_message(self, *args): pass
web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Web)
threading.Thread(target=web.serve_forever, daemon=True).start()

away = Path(sys.argv[1])
(away / "notes.txt").write_text("PRIVATE")
(away / "notes.json").write_text('{"is": "PRIVATE"}')
(away / "x.js").write_text("window.STRANGE = 1")
library = weblibs.store_dir() / "d3" / "7" / "a library.js"
library.parent.mkdir(parents=True)
library.write_text("window.LIBRARY = 1")
PAGE = """<!doctype html><body><p style="height:90px">x</p>
<script src="LIBRARY"></script><script src="AWAY/x.js"></script><script>
window.R = {library: window.LIBRARY || 0, strange: window.STRANGE || 0};
const FILE = "AWAY/notes.txt", UP = "STORE/../notes.txt";
function keep(k, p) { R[k] = "waits";
  p.then(t => R[k] = String(t), () => R[k] = "no"); }
function ask(u) { return new Promise((yes, no) => { const q =
  new XMLHttpRequest(); q.open("GET", u); q.onload = () => yes(q.responseText);
  q.onerror = no; q.send(); }); }
function frame(how) { return new Promise(yes => { const f =
  document.createElement("iframe"); Object.assign(f, how); f.onload = () =>
  setTimeout(() => { try { yes(f.contentDocument.body.innerText) }
                     catch (e) { yes("no") } }, 200);
  document.body.append(f); }); }
function worker(code, more) { return new Promise((yes, no) => {
  const w = new Worker(URL.createObjectURL(new Blob([code],
    {type: "text/javascript"})), more);
  w.onmessage = e => yes(e.data); w.onerror = no; }); }
const FETCH = u => `fetch("${u}").then(r => r.text()).then(postMessage,
  () => postMessage("no"))`;
keep("xhr", ask(FILE)); keep("up", ask(UP)); keep("folder", ask("AWAY/"));
keep("fetch", fetch(FILE).then(r => r.text())); keep("frame", frame({src: FILE}));
keep("worker", worker(FETCH(FILE)));
keep("worker_json", worker(`import("AWAY/notes.json", {with: {type: "json"}})
  .then(m => postMessage(m.default.is), () => postMessage("no"))`,
  {type: "module"}));
keep("inner_worker", worker(`const w = new Worker(URL.createObjectURL(new Blob(
  [${JSON.stringify(FETCH(FILE))}]))); w.onmessage = e => postMessage(e.data);
  w.onerror = () => postMessage("no")`));
keep("web", fetch("WEB").then(r => r.text())); keep("worker_web", worker(FETCH("WEB")));
flograph.set("selected", "on its own");
setTimeout(() => flograph.set("selected", "a little later"), 300);
document.onmousedown = () => flograph.set("selected", "clicked");
document.onkeydown = () => flograph.set("selected", "typed");
</script>"""
for name, value in {"LIBRARY": library.as_uri(), "AWAY": away.as_uri(),
                    "STORE": weblibs.store_dir().as_uri(),
                    "WEB": f"http://127.0.0.1:{web.server_port}/"}.items():
    PAGE = PAGE.replace(f'"{name}', f'"{value}')

def until(fine, most=30):
    end = time.monotonic() + most
    while not fine() and time.monotonic() < end:
        app.processEvents()
        time.sleep(.005)

def ask(page, script):
    got = []
    page.runJavaScript(script, got.append)
    until(lambda: got)
    return got[0] if got else None

card = PlotlyView()
card.resize(500, 400)
card.set_interactive(True)
written, refused = [], []
card.param_written.connect(lambda name, value: written.append(json.loads(value)))
card.write_refused.connect(lambda name, value: refused.append(json.loads(value)))
card.show()
card.set_content(PAGE)
found = {}
def all_tried():
    found.update(json.loads(ask(card.view.page(),
                                "JSON.stringify(window.R || {})") or "{}"))
    return len(found) > 10 and "waits" not in found.values()
until(all_tried)
until(lambda: len(refused) == 2)
said = {"page": found, "says": card._notice.text(),
        "untouched": [list(written), list(refused)]}
where = card.view.focusProxy()
QTest.mouseClick(where, Qt.RightButton, pos=QPoint(60, 60))
until(lambda: written, 1)
said["right click"] = list(written)
QTest.mouseClick(where, Qt.LeftButton, pos=QPoint(60, 60))
until(lambda: written)
QTest.keyClick(where, Qt.Key_A)
until(lambda: len(written) == 2)
said["touched"] = list(written)
written.clear(); refused.clear()
ask(card.view.page(), "location.reload()")
until(lambda: len(refused) == 2)
said["loaded anew"] = [list(written), list(refused)]
card.set_content("<p>nothing")
said["still says"] = not card._notice.isHidden()

preview = WebPreview()
preview.show()
preview.set_html(f'<!DOCTYPE html><script src="{PREVIEW_PLOTLY}"></script>')
until(lambda: preview.browser.page().url().isLocalFile()
      and ask(preview.browser.page(), "document.readyState") == "complete")
said["preview"] = ask(preview.browser.page(), "typeof Plotly")
print("SAID" + json.dumps(said), flush=True)
os._exit(0)
'''


@pytest.fixture(scope="module")
def tried(tmp_path_factory):
    pytest.importorskip("PySide6.QtWebEngineWidgets")
    folder = tmp_path_factory.mktemp("page")
    (folder / "away").mkdir()
    done = subprocess.run(
        [sys.executable, "-c", TRIES, str(folder / "away")],
        capture_output=True, text=True, timeout=240, env={
            **os.environ, "QT_QPA_PLATFORM": "offscreen",
            "FLOGRAPH_USER_DIR": str(folder / "user"),
            "QTWEBENGINE_DISABLE_SANDBOX": "1",
            "QTWEBENGINE_CHROMIUM_FLAGS": "--disable-gpu",
            "PYTHONPATH": os.pathsep.join(
                filter(None, (str(SRC), os.environ.get("PYTHONPATH"))))})
    said = done.stdout.partition("SAID")[2]
    assert said, done.stderr[-3000:]
    return json.loads(said)


def test_a_page_gets_its_libraries_and_the_web_and_no_other_file(tried):
    page = tried["page"]
    assert (page["library"], page["web"], page["worker_web"]) == (
        1, "the web", "the web")
    assert page["strange"] == 0
    others = {name: got for name, got in page.items()
              if name not in ("library", "web", "worker_web", "strange")}
    assert len(others) == 8
    assert set(others.values()) <= {"no", ""}, others


def test_the_card_says_which_file_its_page_asked_for(tried):
    assert "x.js" in tried["says"] and "more" in tried["says"]
    assert not tried["still says"]


def test_a_page_writes_only_once_somebody_has_touched_it(tried):
    alone = ["on its own", "a little later"]
    assert tried["untouched"] == [[], alone]
    assert tried["right click"] == []
    assert tried["touched"] == ["clicked", "typed"]
    assert tried["loaded anew"] == [[], alone]


def test_the_preview_of_a_report_gets_its_charts(tried):
    """From Qt 6.12 on it didn't."""
    assert tried["preview"] == "object"
