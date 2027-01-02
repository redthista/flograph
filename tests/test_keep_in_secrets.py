"""A password or key typed into a step is saved with the flow. Properties says
so below the setting, and moves it to the Secrets file when asked to."""
import zipfile

import pytest
from PySide6.QtGui import QUndoStack
from PySide6.QtWidgets import (
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QToolButton,
)

from flograph import secrets
from flograph.core import Graph, dotenv, serialization
from flograph.engine import varsubst
from flograph.engine.cache import OutputCache
from flograph.ui.properties.params_panel import ParamsPanel

PASSWORD = "FAKE-7Qz4wTn9"
SQL = "flograph.connect.sql_query"
HTTP = "flograph.connect.http_request"


@pytest.fixture(autouse=True)
def no_real_keys(monkeypatch):
    for name in ("DB_PASSWORD", "API_TOKEN", "X_API_KEY", "PASSWORD"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def made(qtbot, registry, tmp_path):
    class Made:
        graph, stack, env = Graph(), QUndoStack(), tmp_path / ".env"

        def step(self, kind, **params):
            node = self.graph.add_node(registry.instantiate(kind))
            for name, value in params.items():
                self.graph.set_param(node.id, name, value)
            self.panel.set_node(node.id)
            return node

        def line(self, setting):
            line = self.panel._typed_secrets.lines.get(setting)
            return "" if line is None or line.words.isHidden() \
                else line.words.text()

        def button(self, setting):
            line = self.panel._typed_secrets.lines.get(setting)
            return None if line is None or line.button.isHidden() \
                else line.button

    made = Made()
    made.graph.env_path = str(made.env)
    made.panel = ParamsPanel(made.graph, made.stack)
    qtbot.addWidget(made.panel)
    return made


# --------------------------------------------------------------- the file

@pytest.mark.parametrize("value", [
    'a"b', '"both"', 'a\\"b', "'single'", "ends\\", '"', '\\"', " spaces ",
    "a#b", "a=b", "${x}", "pässwörd"])
def test_a_value_comes_back_from_the_file_as_it_was(tmp_path, value):
    path = tmp_path / ".env"
    for _ in range(3):              # each Save of the Secrets window
        dotenv.save(path, {"K": value})
        assert dotenv.load(path) == {"K": value}


def test_adding_one_leaves_the_rest_of_the_file(tmp_path):
    path = tmp_path / "new" / ".env"
    dotenv.add(path, "A", "1")
    assert path.read_bytes() == b"A=1\n"
    path.write_bytes(b"# ours\r\nexport B='x y'\r\n\r\nC=3")
    dotenv.add(path, "A", 'p"w ')
    assert path.read_bytes() == (
        b"# ours\r\nexport B='x y'\r\n\r\nC=3\r\nA=\"p\\\"w \"\r\n")
    assert dotenv.load(path) == {"B": "x y", "C": "3", "A": 'p"w '}


@pytest.mark.parametrize("value", ["two\nlines", "a\u2028b"])
def test_what_takes_two_lines_is_refused(tmp_path, value):
    with pytest.raises(ValueError):
        dotenv.add(tmp_path / ".env", "A", value)
    assert not (tmp_path / ".env").exists()


def test_a_file_that_is_no_text_is_left_alone(tmp_path):
    path = tmp_path / ".env"
    path.write_bytes("A=1".encode("utf-16"))
    with pytest.raises(ValueError):
        dotenv.add(path, "B", "2")
    assert path.read_bytes() == "A=1".encode("utf-16")


# ------------------------------------------------------------ what is one

@pytest.mark.parametrize("kind, setting, value, found", [
    (SQL, "url", f"postgresql://shop:{PASSWORD}@h/db", ["DB_PASSWORD"]),
    (SQL, "url", "postgresql://shop:postgres@h/db", ["DB_PASSWORD"]),
    (SQL, "url", "postgresql://shop:${env:PW}@h/db", []),
    (SQL, "url", "${env:DATABASE_URL}", []),
    (SQL, "url", "sqlite:///./local.db", []),
    (SQL, "query", "select * from users where token = 'abc'", []),
    (HTTP, "url", f"https://a.example/x?api_key={PASSWORD}&p=2", ["API_KEY"]),
    (HTTP, "url", f"https://me:{PASSWORD}@a.example/x", ["WEB_PASSWORD"]),
    (HTTP, "headers", f"Authorization: Bearer {PASSWORD}\n"
                      f"X-API-Key: {PASSWORD}2", ["API_TOKEN", "X_API_KEY"]),
    (HTTP, "headers", "Accept: application/json", []),
    (HTTP, "auth_token", PASSWORD, ["API_TOKEN"]),
    ("flograph.automation.notify", "smtp_password", "hunter2",
     ["SMTP_PASSWORD"]),
    ("flograph.ai.llm_config", "api_key", PASSWORD, ["ANTHROPIC_API_KEY"]),
    ("flograph.io.read_pdf", "password", "1234", ["PASSWORD"]),
    ("flograph.io.read_pdf", "password", "none", []),
    ("flograph.io.read_pdf", "password", "${pdf_password}", []),
])
def test_which_text_is_one_and_what_it_is_called(registry, kind, setting,
                                                 value, found):
    node = registry.instantiate(kind)
    spec = node.spec.param(setting)
    assert [secrets.name_for(node, spec, value, start)
            for start, _end in secrets.typed_into(node, spec, value)] == found


def test_nothing_in_the_library_has_one_to_begin_with(registry):
    for spec in registry.all():
        node = registry.instantiate(spec.type_id)
        assert not any(secrets.typed_into(node, p, p.default)
                       for p in spec.params), spec.type_id


# --------------------------------------------------------- in Properties

def test_it_says_so_and_moves_it_when_asked(made, registry, tmp_path):
    url = f"postgresql://shop:{PASSWORD}@h/db"
    node = made.step(SQL, url=url)
    assert "saved with the flow" in made.line("url")
    made.button("url").click()

    assert node.params["url"] == "postgresql://shop:${env:DB_PASSWORD}@h/db"
    assert dotenv.load(made.env) == {"DB_PASSWORD": PASSWORD}
    assert not made.line("url") and made.button("url") is None
    # the step is given just what was typed
    given, _ = varsubst.resolve(made.graph, node.id, OutputCache())
    assert given["url"] == url
    # and the flow holds it no longer
    for name in ("flow.flograph", "flow.flowf"):
        serialization.save(made.graph, tmp_path / name)
        data = (tmp_path / name).read_bytes()
        if zipfile.is_zipfile(tmp_path / name):
            held = zipfile.ZipFile(tmp_path / name)
            data = b"".join(held.read(each) for each in held.namelist())
        assert b"DB_PASSWORD" in data and PASSWORD.encode() not in data


def test_ctrl_z_puts_it_back_in_one_step(made):
    node = made.step(HTTP, auth="bearer", auth_token=PASSWORD)
    made.button("auth_token").click()
    assert node.params["auth_token"] == "${env:API_TOKEN}"
    assert made.stack.count() == 1
    made.stack.undo()
    assert node.params["auth_token"] == PASSWORD
    assert made.line("auth_token")
    assert dotenv.load(made.env) == {"API_TOKEN": PASSWORD}
    made.button("auth_token").click()       # the same one again
    assert node.params["auth_token"] == "${env:API_TOKEN}"
    assert dotenv.load(made.env) == {"API_TOKEN": PASSWORD}


def test_two_in_one_setting_go_together(made):
    node = made.step(HTTP, headers=f"Accept: text/html\nAuthorization: Bearer "
                                   f"{PASSWORD}\nX-API-Key: {PASSWORD}2")
    assert made.line("headers").startswith("These keys are")
    made.button("headers").click()
    assert node.params["headers"] == (
        "Accept: text/html\nAuthorization: Bearer ${env:API_TOKEN}\n"
        "X-API-Key: ${env:X_API_KEY}")
    assert dotenv.load(made.env) == {"API_TOKEN": PASSWORD,
                                     "X_API_KEY": f"{PASSWORD}2"}


def test_another_password_gets_a_name_of_its_own(made, monkeypatch):
    dotenv.save(made.env, {"DB_PASSWORD": "FAKE-other-1"})
    monkeypatch.setenv("DB_PASSWORD_2", "FAKE-other-2")
    # asked for, and not on this PC yet: it isn't this one
    made.step(SQL, url="postgresql://x:${env:DB_PASSWORD_3}@h/db")
    node = made.step(SQL, url=f"postgresql://shop:{PASSWORD}@h/db")
    made.button("url").click()
    assert "${env:DB_PASSWORD_4}" in node.params["url"]
    assert dotenv.load(made.env) == {"DB_PASSWORD": "FAKE-other-1",
                                     "DB_PASSWORD_4": PASSWORD}
    # the same database in another step: one place to change it in
    again = made.step(SQL, url=f"postgresql://shop:{PASSWORD}@h/two")
    made.button("url").click()
    assert "${env:DB_PASSWORD_4}" in again.params["url"]


def test_it_stays_where_it_is_when_the_file_cannot_take_it(made, monkeypatch):
    said = []
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda _parent, _title, text: said.append(text))
    made.env.write_bytes("A=1".encode("utf-16"))
    node = made.step(SQL, url=f"postgresql://shop:{PASSWORD}@h/db")
    made.button("url").click()
    assert PASSWORD in node.params["url"] and made.line("url")
    assert len(said) == 1 and PASSWORD not in said[0]
    assert made.stack.count() == 0


def test_a_variable_has_the_line_and_no_button(made):
    """Nothing is filled in there, so a reference would stay one."""
    made.step("flograph.util.variables",
              assignments=f"db_password = {PASSWORD}")
    assert "Tools ▸ Secrets" in made.line("assignments")
    assert made.button("assignments") is None


def test_it_turns_up_while_typing_and_the_keyboard_stays(made, qtbot):
    made.panel.resize(420, 600)
    made.panel.show()
    node = made.step(SQL)

    def box():
        widget = made.panel.tree.itemWidget(made.panel._rows["url"], 1)
        return widget if isinstance(widget, QLineEdit) \
            else widget.findChild(QLineEdit)
    plain = box()
    made.panel.activateWindow()
    plain.setFocus()
    qtbot.keyClicks(plain, "postgresql://h/db")
    made.panel.flush_pending()
    assert not made.line("url") and box() is plain      # nothing made anew
    plain.clear()
    qtbot.keyClicks(plain, f"postgresql://shop:{PASSWORD}@h")
    qtbot.waitUntil(lambda: bool(made.line("url")), timeout=5000)
    assert made.panel.window().focusWidget() is box()
    qtbot.keyClicks(box(), "/db")
    made.panel.flush_pending()
    assert node.params["url"] == f"postgresql://shop:{PASSWORD}@h/db"


def test_a_password_box_shows_the_name_and_not_dots(made, qtbot):
    made.step(HTTP, auth="bearer", auth_token="${env:API_TOKEN}")
    box = made.panel.findChild(QLineEdit, "param_auth_token")
    reveal = made.panel.findChild(QToolButton, "param_auth_token_reveal")
    assert box.echoMode() == QLineEdit.Normal and not reveal.isEnabled()
    box.clear()
    qtbot.keyClicks(box, "FAKE")
    assert box.echoMode() == QLineEdit.Password and reveal.isEnabled()
    reveal.click()
    assert box.echoMode() == QLineEdit.Normal


def test_ordinary_settings_are_as_they_were(made):
    made.step(SQL, url="sqlite:///./local.db", query="select 1")
    rows = made.panel._rows
    assert type(made.panel.tree.itemWidget(rows["url"], 1)) is QLineEdit
    assert not made.panel.findChildren(QPushButton, "param_query_keep")
    assert made.panel.tree.itemWidget(rows["query"], 1).findChild(
        QPlainTextEdit) is not None
