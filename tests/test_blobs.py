"""How a result is laid out in a project file (engine.blobs): that each comes
back exactly, with pyarrow and without, that a large one is packed on several
threads without keeping hold of any, and that one which can't be read says so
instead of giving part of itself."""
import io
import os
import pickle
import subprocess
import sys
import threading
import types
import zlib
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import flograph
from flograph.engine import blobs
from flograph.engine import cache_persistence as cp
from flograph.engine.frames import arrow_available, normalize_strings
from tests.stored_shapes import NEED_ARROW, SHAPES, look

#: (compression on, large): in pieces, as one zlib stream, large with
#: compression off. A small one with compression off is the second, unpacked.
FORMS = {"pieces": (True, True), "stream": (True, False), "plain": (False, True)}

#: Few enough to be quick. `arrays_apart` sees to it that a column of them is
#: stored apart all the same.
ROWS = 800


@pytest.fixture(autouse=True)
def arrays_apart(monkeypatch):
    monkeypatch.setattr(blobs, "APART", 1 << 10)


def _stored(outputs, form="pieces", watch=None) -> bytes:
    held = io.BytesIO()
    raw, written = cp._store(outputs, held, *FORMS[form], watch)
    assert written == len(held.getvalue())
    assert raw == sum(map(len, blobs.chunks(io.BytesIO(held.getvalue()))))
    return held.getvalue()


def _loaded(stored):
    return blobs.load(stored, cp._OutputsUnpickler)


def _made(name, rows=ROWS):
    try:
        return SHAPES[name](rows)
    except (ImportError, NameError):
        pytest.skip("needs pyarrow to exist at all")


def _helpers():
    return {thread for thread in threading.enumerate()
            if thread.name.startswith("flograph-")}


# ---------------------------------------------------------- it is the same again

@pytest.mark.parametrize("name", SHAPES)
def test_every_shape_comes_back_exactly(name):
    want = look(_made(name))
    for form in FORMS:
        assert look(_loaded(_stored(_made(name), form))) == want, form


@pytest.mark.parametrize("name", ["plain", "nothing", "no rows",
                                  "text for an index", "category"])
def test_so_does_a_very_small_one(name):
    for form in FORMS:
        got = _loaded(_stored(SHAPES[name](8), form))
        assert look(got) == look(SHAPES[name](8)), form


def test_one_of_many_pieces():
    rows = 400_000          # 3 MB a column of numbers, 5 MB of text
    table = pd.DataFrame({
        "n": np.arange(rows), "t": pd.Series(np.arange(rows).astype(str),
                                             dtype="str").add(" and more"),
        "o": pd.Series([1, "a"] * (rows // 2), dtype=object)})
    stored = _stored({"value": table})
    assert stored.startswith(blobs.MAGIC)
    pd.testing.assert_frame_equal(_loaded(stored)["value"], table)


@pytest.mark.parametrize("form", FORMS)
def test_it_can_be_written_to(form):
    back = _loaded(_stored(
        {"value": pd.DataFrame({"a": np.arange(ROWS)}),
         "array": np.zeros(ROWS)}, form))
    back["array"][0] = 5
    back["value"].iloc[0, 0] = 5
    assert back["array"][0] == back["value"].iloc[0, 0] == 5


def test_a_few_rows_do_not_bring_the_whole_table():
    table = SHAPES["plain"](200_000)["value"]
    for form in FORMS:
        assert len(_stored({"value": table.iloc[1000:1010].copy()}, form)) < 5000
        assert len(_stored({"value": table["t"].iloc[1000:1010]}, form)) < 5000


@pytest.mark.parametrize("pack", [bytes, zlib.compress])
def test_what_an_older_flograph_wrote_is_read(pack):
    """As it did, with pyarrow's own pickle of the text."""
    held = io.BytesIO()
    cp._dump(SHAPES["text for an index"](ROWS), held)
    got = _loaded(pack(held.getvalue()))
    assert look(got) == look(SHAPES["text for an index"](ROWS))


def test_a_small_result_asks_nothing_of_who_reads_it():
    """A plain pickle, in one zlib stream, and pandas is all it names: that
    is what an older flograph reads."""
    class Names(pickle.Unpickler):
        def find_class(self, module, name):
            named.append(module)
            return super().find_class(module, name)
    named = []
    stored = _stored(SHAPES["two columns for an index"](8), "stream")
    got = Names(io.BytesIO(zlib.decompress(stored))).load()["value"]
    want = SHAPES["two columns for an index"](8)["value"]
    assert got.to_csv() == want.to_csv()
    assert {module.split(".")[0] for module in named} <= {
        "pandas", "numpy", "builtins"}


def test_while_a_step_is_still_importing_pandas(monkeypatch):
    monkeypatch.setitem(sys.modules, "pandas", types.ModuleType("pandas"))
    for form in FORMS:
        assert _loaded(_stored({"value": "x"}, form)) == {"value": "x"}


# --------------------------------------------------------------- without pyarrow

BARE = """
import io, os, pathlib, sys

class NoArrow:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] == "pyarrow":
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)

sys.meta_path.insert(0, NoArrow())
from tests.stored_shapes import NEED_ARROW, SHAPES, look
import flograph
from flograph.engine import blobs, cache_persistence as cp

blobs.APART = 1 << 10
theirs, ours, rows = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), int(sys.argv[3])
assert os.path.samefile(flograph.__file__, sys.argv[4]), flograph.__file__
for blob in sorted(theirs.iterdir()):
    number, form = blob.name.split("-")
    name = list(SHAPES)[int(number)]
    if name in NEED_ARROW:
        continue
    got = look(cp.normalize_strings(
        blobs.load(blob.read_bytes(), cp._OutputsUnpickler)))
    assert got == look(SHAPES[name](rows)), (name, form)
    with open(ours / blob.name, "wb") as fh:
        cp._store(SHAPES[name](rows), fh, form == "pieces", form != "stream")
assert "pyarrow" not in sys.modules
print("read", len(list(ours.iterdir())))
"""


def _values(value):
    """`look`, whatever holds the text."""
    if isinstance(value, dict):
        return {key: _values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_values(item) for item in value]
    return (value.replace("storage='python', ", "")
            .replace("storage='pyarrow', ", "")
            if isinstance(value, str) else value)


def test_results_go_to_a_pc_without_pyarrow_and_back(tmp_path):
    theirs, ours = tmp_path / "here", tmp_path / "there"
    theirs.mkdir()
    ours.mkdir()
    count = 0
    for number, name in enumerate(SHAPES):
        try:
            outputs = SHAPES[name](ROWS)
        except (ImportError, NameError):
            continue
        for form in FORMS:
            (theirs / f"{number:03}-{form}").write_bytes(_stored(outputs, form))
            count += name not in NEED_ARROW
    here = Path(__file__).parents[1]
    done = subprocess.run(
        [sys.executable, "-c", BARE, str(theirs), str(ours), str(ROWS),
         flograph.__file__],
        capture_output=True, text=True, env=dict(
            os.environ, PYTHONPATH=os.pathsep.join(
                [str(Path(flograph.__file__).parents[1]), str(here)])))
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.split() == ["read", str(count)]

    for blob in ours.iterdir():
        name = list(SHAPES)[int(blob.name.split("-")[0])]
        got = normalize_strings(_loaded(blob.read_bytes()))
        assert _values(look(got)) == _values(look(SHAPES[name](ROWS))), blob.name


@pytest.mark.skipif(not arrow_available(), reason="pyarrow is not installed")
def test_text_of_a_result_is_never_read_out_of_bounds():
    """The figures say where each text starts. A wrong one would have pyarrow
    read memory that is somebody else's."""
    letters = np.frombuffer(b"abcdef", np.uint8)
    good = np.array([0, 3, 6])
    assert list(blobs.stored_text(True, 2, good, letters, None)) == ["abc", "def"]
    for starts in ([0, 3, 9_000_000], [0, 5, 2], [-9, 3, 6]):
        with pytest.raises(Exception):
            blobs.stored_text(True, 2, np.array(starts), letters, None)


# ---------------------------------------------------------------- what can fail

class _FullDisk(io.BytesIO):
    def __init__(self, room):
        super().__init__()
        self.room, self.refused = room, 0

    def write(self, data):
        if self.tell() + len(data) > self.room:
            self.refused += 1
            raise OSError(28, "No space left on device")
        return super().write(data)


def _large():
    return {"value": np.random.default_rng(0).random(1_500_000)}


@pytest.mark.parametrize("room", [0, 10, 500_000, 9_000_000])
def test_a_full_disk_is_said_as_it_is_and_nothing_goes_on(room):
    before, disk = _helpers(), _FullDisk(room)
    with pytest.raises(OSError, match="No space left"):
        cp._store(_large(), disk, True, True)
    assert disk.refused == 1
    assert _helpers() <= before


def test_a_result_that_cannot_be_stored():
    before = _helpers()
    with pytest.raises(Exception, match="lock"):
        _stored({**_large(), "other": threading.Lock()})
    assert _helpers() <= before


def test_no_threads_are_left_behind_by_one_that_can():
    before = _helpers()
    _loaded(_stored(_large()))
    assert _helpers() <= before


def test_a_slow_disk_does_not_fill_the_memory(monkeypatch):
    """Packed pieces wait for their turn, and only so many of them."""
    monkeypatch.setattr(blobs, "PIECE", 1 << 12)
    waiting = []
    real = blobs._Pieces._write_one
    monkeypatch.setattr(blobs._Pieces, "_write_one", lambda self: (
        waiting.append(len(self._waiting)), real(self))[1])
    _stored(_large())
    assert len(waiting) > 2000
    assert max(waiting) <= blobs.THREADS * blobs._WAITING + 1


def test_damaged_bytes_are_refused_before_pickle_sees_any(monkeypatch):
    monkeypatch.setattr(blobs, "PIECE", 1 << 11)
    stored = _stored(SHAPES["plain"](ROWS))
    whole = b"".join(blobs.chunks(io.BytesIO(stored)))
    monkeypatch.setattr(cp, "_OutputsUnpickler", lambda *a, **k: pytest.fail(
        "pickle was given a damaged result"))
    anywhere = np.random.default_rng(3).integers(0, len(stored), 150)
    refused = 0
    # the first record's own figures, the last record, and here and there
    places = {*range(8, 24), *range(len(stored) - 14, len(stored)),
              *anywhere.tolist()}
    for at in places:
        wrong = bytearray(stored)
        wrong[at] ^= 0x15
        try:
            got = b"".join(blobs.chunks(io.BytesIO(bytes(wrong))))
        except blobs.Unreadable:
            refused += 1
            with pytest.raises(blobs.Unreadable):
                _loaded(bytes(wrong))
        else:
            assert got == whole     # a few bits nobody reads, as at the end
    assert refused > len(places) * 0.9


def test_one_cut_short_or_with_something_behind_it(monkeypatch):
    monkeypatch.setattr(blobs, "PIECE", 1 << 11)
    stored = _stored(SHAPES["plain"](ROWS))
    for wrong in (stored[:-1], stored[:-14], stored[:8], stored[:20],
                  stored[:len(stored) // 2], stored + b"x", stored + stored,
                  stored[:7], b"", b"FLOGBLB2" + stored[8:], b"something else"):
        with pytest.raises(blobs.Unreadable):
            _loaded(wrong)
        with pytest.raises(blobs.Unreadable):
            list(blobs.chunks(io.BytesIO(wrong)))


def test_a_stream_cut_short_is_not_taken_for_all_there_is():
    stored = _stored({"value": "word " * 1000}, "stream")
    for wrong in (stored[:-1], stored[:40], stored + b"more"):
        with pytest.raises(blobs.Unreadable):
            list(blobs.chunks(io.BytesIO(wrong)))


def test_an_array_that_claims_to_be_enormous():
    stored = blobs.MAGIC + blobs._HEAD.pack(b"N", 0, 0, 1 << 62)
    stored += blobs._HEAD.pack(b"B", 1, 9, 1 << 62) + zlib.compress(b"x")
    stored += blobs._HEAD.pack(b"E", 0, 0, 0)
    with pytest.raises(Exception):
        _loaded(stored)
