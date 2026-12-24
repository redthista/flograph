"""Steps that write to one file at the same time take turns (core.turns).
Branches that each added a sheet to one workbook lost all but one or two."""
import threading

import pandas as pd
import pytest

from flograph.core.script import compile_run
from flograph.core.turns import alone_with
from tests.conftest import FakeContext

SHOPS = ["North", "South", "West", "East"]


@pytest.mark.parametrize("held", [True, False])
@pytest.mark.parametrize("name, settings", [
    ("write_excel", {"mode": "add sheet"}), ("write_text", {"mode": "append"}), ("write_csv", {"mode": "append"})])
def test_nothing_is_lost(registry, tmp_path, name, settings, held):
    if name == "write_excel":
        pytest.importorskip("openpyxl")
    spec, failed = registry.get(f"flograph.io.{name}"), []

    def write(shop, start):
        table = pd.DataFrame({"shop": [shop] * 200, "n": range(200)})
        params = {**spec.default_params(), **settings, "path": str(path)}
        if name == "write_excel":
            params["sheet_name"] = shop
        given = table.to_csv(index=False, header=False) if name == "write_text" else table
        run = compile_run(spec.source, "test-" + name)
        start.wait()
        try:
            run(FakeContext(params), given)
        except Exception as err:
            failed.append(repr(err))

    for turn in range(3):
        path = tmp_path / f"{turn}{'.xlsx' if name == 'write_excel' else '.csv'}"
        if held:
            write("Old", threading.Barrier(1))
        start = threading.Barrier(len(SHOPS))
        steps = [threading.Thread(target=write, args=(shop, start)) for shop in SHOPS]
        for step in steps:
            step.start()
        for step in steps:
            step.join(60)
        assert not failed
        want = {shop: 200 for shop in SHOPS + ["Old"] * held}
        if name == "write_excel":
            assert {shop: len(sheet) for shop, sheet in pd.read_excel(path, sheet_name=None).items()} == want
        else:
            assert {shop: path.read_text().count(shop) for shop in want} == want


@pytest.mark.parametrize("name, ending", [
    ("write_sqlite", ".db"), ("write_json", ".json"), ("write_parquet", ".parquet"), ("write_excel_sheets", ".xlsx")])
def test_all_of_them_wait(registry, tmp_path, name, ending):
    pytest.importorskip({"write_parquet": "pyarrow", "write_excel_sheets": "openpyxl"}.get(name, "sqlite3"))

    class Stopped(Exception):
        pass

    class Context(FakeContext):
        stop = False

        def check_cancelled(self):
            if self.stop:
                raise Stopped

    spec, path = registry.get(f"flograph.io.{name}"), tmp_path / f"out{ending}"
    ctx = Context({**spec.default_params(), "path": str(path)})
    given = {"sheet1" if name == "write_excel_sheets" else "table": pd.DataFrame({"n": [1, 2]})}
    run = compile_run(spec.source, "test-" + name)
    ctx.stop = True
    with alone_with(path, FakeContext()), pytest.raises(Stopped):
        run(ctx, **given)
    assert not path.exists()
    ctx.stop = False
    run(ctx, **given)
    assert path.stat().st_size


def test_one_file_under_two_names(tmp_path, monkeypatch):
    """Windows gives the long name of a file that another step just made."""
    from flograph.core import turns
    monkeypatch.setattr(turns, "_files", {})
    monkeypatch.setattr(turns.os.path, "normcase", str.lower)
    for name in (r"C:\Out\Book.csv", r"\\?\C:\Out\Book.csv", r"\\shop\Out\a.csv", r"\\?\UNC\shop\Out\a.csv"):
        monkeypatch.setattr(turns.os.path, "realpath", lambda path, name=name: name)
        with alone_with(name, FakeContext()):
            pass
    assert set(turns._files) == {r"c:\out\book.csv", r"\\shop\out\a.csv"}


def test_one_that_waits_can_be_stopped(tmp_path):
    class Stopped(Exception):
        pass

    class Context(FakeContext):
        def check_cancelled(self):
            raise Stopped

    path = tmp_path / "out.csv"
    with alone_with(path, FakeContext()):
        with alone_with(tmp_path / "other.csv", Context()):
            pass
        with pytest.raises(Stopped), alone_with(str(path).upper() if path.drive else path, Context()):
            pass
    with pytest.raises(KeyError), alone_with(path, Context()):
        raise KeyError              # a step that fails gives its turn back
    with alone_with(path, Context()):
        pass
