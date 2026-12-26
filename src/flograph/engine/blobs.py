"""How a result is laid out in a project file, and text that opens anywhere.

A result is stored as a pickle. For most of them that is all there is to it:
the pickle as it is, or as one zlib stream when compression is on. Packing one
stream is one thread's work, though, and took 9 s for a table of 700 MB, and
reading it back needed the table twice over in memory. So a large result is
the same pickle in another wrapping: its arrays are handed over apart from it
(protocol 5), and everything is cut in pieces that are packed on several
threads.

    FLOGBLB1                                        the first eight bytes
    kind | codec | packed size | raw size | data    and so on
    ...
    E                                               the end

It being the pickle flograph has always written, there is no list here of
which tables are safe to store this way. Which form a blob has is told from
its first bytes and never from the manifest: a pickle starts with 0x80, and a
zlib stream can't start with an "F". An older flograph stops at that "F", and
takes it for what it takes any result that won't load: the step runs again.

The other half is text. Where pyarrow is installed pandas holds text in it,
and its own pickle of that opens only where pyarrow is as well. That took in
every table there is, since its headings are text. `text_apart` and
`text_plain` write it so that it doesn't matter who opens the file.
"""
from __future__ import annotations

import io
import os
import pickle
import struct
import zlib
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from typing import IO, Any, Callable, Iterator, Optional

from .frames import _target_dtype, arrow_available

MAGIC = b"FLOGBLB1"

#: kind, codec, size of the data that follows, size of it unpacked
_HEAD = struct.Struct("<cBIQ")
_PICKLE = b"P"      # a piece of the pickle
_ARRAY = b"N"       # an array of so many bytes starts; no data of its own
_PIECE = b"B"       # a piece of that array
_END = b"E"

_AS_IS, _ZLIB = 0, 1

PIECE = 1 << 20
#: An array under this stays in the pickle, where it costs nothing extra.
APART = 1 << 16
#: Half the cores, so that a save leaves some for the window and a run.
THREADS = min(8, max(2, (os.cpu_count() or 2) // 2))
#: Packed pieces waiting for their turn to be written, per thread. A slow disk
#: would otherwise collect the whole result in memory.
_WAITING = 4


class Unreadable(ValueError):
    """The bytes of a stored result are damaged, or in a form this flograph
    doesn't know."""


# -------------------------------------------------------------------- writing

class _Pieces:
    """What the pickler writes into, and hands its arrays to.

    Everything goes to `fh` from the calling thread and in the order it came;
    the threads only pack."""

    def __init__(self, fh: Any, pool: ThreadPoolExecutor, level: int,
                 watch: Any) -> None:
        self._fh = fh
        self._pool = pool
        self._level = level
        self._watch = watch
        self._held = bytearray()        # of the pickle, less than a piece yet
        self._waiting: "deque[tuple[bytes, int, Optional[Future]]]" = deque()
        fh.write(MAGIC)
        self.raw_bytes = 0
        self.out_bytes = len(MAGIC)

    def write(self, data: Any) -> None:
        view = pickle.PickleBuffer(data).raw()
        self._saw(view)
        if view.nbytes < PIECE:
            self._held += view
            if len(self._held) >= PIECE:
                self._cut_held()
        else:
            self._cut_held()
            self._cut(_PICKLE, view)

    def array(self, buffer: pickle.PickleBuffer) -> bool:
        """The pickler's buffer_callback. True keeps the array in the pickle."""
        try:
            view = buffer.raw()
        except BufferError:
            return True         # not in one stretch of memory
        if view.nbytes < APART:
            return True
        self._saw(view)
        self._cut_held()
        self._add(_ARRAY, view.nbytes)
        self._cut(_PIECE, view)
        return False

    def finish(self) -> None:
        self._cut_held()
        self._add(_END, 0)
        while self._waiting:
            self._write_one()

    def _saw(self, view: memoryview) -> None:
        self.raw_bytes += view.nbytes
        if self._watch is not None:
            self._watch.feed(view)

    def _cut_held(self) -> None:
        if self._held:
            held, self._held = self._held, bytearray()
            self._cut(_PICKLE, memoryview(held))

    def _cut(self, kind: bytes, view: memoryview) -> None:
        for at in range(0, view.nbytes, PIECE):
            piece = view[at:at + PIECE]
            self._add(kind, piece.nbytes,
                      self._pool.submit(zlib.compress, piece, self._level))

    def _add(self, kind: bytes, raw: int,
             packing: "Optional[Future]" = None) -> None:
        self._waiting.append((kind, raw, packing))
        while len(self._waiting) > THREADS * _WAITING:
            self._write_one()

    def _write_one(self) -> None:
        kind, raw, packing = self._waiting.popleft()
        codec, data = ((_AS_IS, b"") if packing is None
                       else (_ZLIB, packing.result()))
        self._fh.write(_HEAD.pack(kind, codec, len(data), raw))
        self._fh.write(data)
        self.out_bytes += _HEAD.size + len(data)


def dump(outputs: Any, fh: Any, pickler: Callable[..., pickle.Pickler],
         level: int, watch: Any = None) -> tuple[int, int]:
    """Write `outputs` to `fh` in pieces. Returns `(raw bytes, bytes written)`.

    Whatever the pickler or the disk raises comes out as it is, with nothing
    written after it and the threads gone; what is in `fh` by then is for the
    caller to take out again. `watch` sees every byte before it is packed."""
    pool = ThreadPoolExecutor(THREADS, thread_name_prefix="flograph-save")
    try:
        pieces = _Pieces(fh, pool, level, watch)
        pickler(pieces, buffer_callback=pieces.array).dump(outputs)
        pieces.finish()
    finally:
        pool.shutdown(cancel_futures=True)
    return pieces.raw_bytes, pieces.out_bytes


# -------------------------------------------------------------------- reading

def _records(read: "Callable[[int], Any]") -> "Iterator[tuple]":
    """`(kind, codec, data, raw size)` for each record after the first eight
    bytes, up to the end. Raises Unreadable unless they add up: every array
    has all its pieces, and the end is there with nothing behind it."""
    missing = 0         # of the array that has started
    while True:
        head = read(_HEAD.size)
        if len(head) < _HEAD.size:
            raise Unreadable("a stored result is cut short")
        kind, codec, size, raw = _HEAD.unpack(head)
        data = read(size)
        if len(data) != size:
            raise Unreadable("a stored result is cut short")
        if kind == _PIECE:
            missing -= raw
        if missing < 0 or (missing and kind != _PIECE):
            raise Unreadable("a stored result doesn't add up")
        if kind == _END:
            if read(1):
                raise Unreadable("a stored result goes on past its end")
            return
        if kind == _ARRAY:
            missing = raw
        elif kind not in (_PICKLE, _PIECE):
            raise Unreadable(f"a stored result has an unknown part ({kind!r})")
        yield kind, codec, data, raw


def _inflated(inflate: Callable, data: Any) -> bytes:
    try:
        return inflate(data)
    except zlib.error as exc:
        raise Unreadable(str(exc)) from exc


def _unpacked(codec: int, data: Any, raw: int) -> Any:
    if codec == _ZLIB:
        data = _inflated(zlib.decompress, data)
    elif codec != _AS_IS:
        raise Unreadable(f"a stored result is packed in an unknown way ({codec})")
    if len(data) != raw:
        raise Unreadable("a stored result doesn't add up")
    return data


def _unpack_into(place: memoryview, codec: int, data: Any) -> None:
    place[:] = _unpacked(codec, data, len(place))


def _reader(data: bytes) -> "Callable[[int], memoryview]":
    """`read` for bytes in memory, without copying any."""
    view, at = memoryview(data), 0

    def read(size: int) -> memoryview:
        nonlocal at
        part = view[at:at + size]
        at += size
        return part
    return read


def load(data: bytes, unpickler: Callable[..., pickle.Unpickler]) -> Any:
    """What a stored result was, whichever form it is in. Raises if it can't
    be read, before pickle is given any of it when it is in pieces."""
    if data[:len(MAGIC)] != MAGIC:
        if data[:1] != b"\x80":
            data = _inflated(zlib.decompress, data)     # and let the other go
        return unpickler(io.BytesIO(data)).load()

    import numpy as np
    read = _reader(data)
    read(len(MAGIC))
    records = list(_records(read))
    with ThreadPoolExecutor(THREADS, "flograph-load") as pool:
        pickled, arrays, filling = [], [], []
        for kind, codec, piece, raw in records:
            if kind == _ARRAY:
                # new memory of its own: a result can be written to in place
                arrays.append(np.empty(raw, np.uint8))
                at = 0
            elif kind == _PIECE:
                filling.append(pool.submit(
                    _unpack_into, memoryview(arrays[-1])[at:at + raw],
                    codec, piece))
                at += raw
            else:
                pickled.append(pool.submit(_unpacked, codec, piece, raw))
        # Each array has to be whole before pickle is given it: what is made
        # from one may look inside it at once.
        for job in filling:
            job.result()
        pickled = b"".join(job.result() for job in pickled)
    return unpickler(io.BytesIO(pickled), buffers=arrays).load()


def chunks(fh: IO[bytes]) -> "Iterator[Any]":
    """The unpacked bytes of a stored result, a stretch at a time and in
    order, for searching one without loading it. Raises Unreadable for what
    it can't read, and never leaves such a part out without a word."""
    data = fh.read(len(MAGIC))
    if data[:1] == b"\x80":
        while data:
            yield data
            data = fh.read(PIECE)
    elif data == MAGIC:
        for _kind, codec, packed, raw in _records(fh.read):
            if packed:
                yield _unpacked(codec, packed, raw)
    else:
        stream = zlib.decompressobj()
        while data:
            yield _inflated(stream.decompress, data)
            data = fh.read(PIECE)
        if not stream.eof or stream.unused_data:
            raise Unreadable("a stored result is cut short, or goes on past "
                             "its end")


# ----------------------------------------------------------------------- text

def _held_by_arrow(dtype: Any) -> Any:
    """The same text dtype with pyarrow to hold it, or None if it can't: there
    is none here, or one too old for pandas."""
    if not arrow_available():
        return None
    try:
        return _target_dtype(dtype)
    except ImportError:
        return None


def is_sound(text: Any) -> bool:
    """Whether text that pyarrow holds is text all through.

    pandas takes it from a Parquet file as it is, also where some cells aren't
    UTF-8. `stored_text` refuses those, so they may not be written its way: the
    whole result would be gone when the project is opened again. pyarrow's own
    pickle keeps them."""
    import pyarrow as pa
    try:
        text.__arrow_array__().validate(full=True)
    except pa.ArrowInvalid:
        return False
    return True


def text_apart(text: Any) -> tuple:
    """How a large result has a column of text that pyarrow holds: as
    pyarrow's own three stretches of memory, for `stored_text`."""
    import numpy as np
    import pyarrow as pa
    held = text.__arrow_array__()
    parts = held.chunks if isinstance(held, pa.ChunkedArray) else [held]
    if len(parts) != 1:
        parts = [pa.concat_arrays(parts) if parts
                 else pa.array([], pa.large_string())]
    column = parts[0].cast(pa.large_string())
    count, first = len(column), column.offset
    _, starts, letters = column.buffers()
    if count:
        starts = np.frombuffer(starts, np.int64)[first:first + count + 1]
        # A few rows cut from a long column still have all of it behind them.
        letters = np.frombuffer(letters or b"", np.uint8)[starts[0]:starts[-1]]
        starts = starts - starts[0] if starts[0] else starts
    else:
        starts, letters = np.zeros(1, np.int64), np.empty(0, np.uint8)
    filled = None
    if column.null_count:
        filled = pickle.PickleBuffer(np.packbits(
            column.is_valid().to_numpy(zero_copy_only=False),
            bitorder="little"))
    return stored_text, (isinstance(text.dtype.na_value, float), count,
                         pickle.PickleBuffer(starts),
                         pickle.PickleBuffer(letters), filled)


def stored_text(nan_blanks: bool, count: int, starts: Any, letters: Any,
                filled: Any) -> Any:
    """The column of text `text_apart` took apart: held by pyarrow again, or
    the same text without it. Saved results name this function, so it has to
    stay here under this name and go on taking these."""
    import numpy as np
    import pandas as pd
    dtype = pd.StringDtype("python", na_value=np.nan if nan_blanks else pd.NA)
    by_arrow = _held_by_arrow(dtype)
    if by_arrow is not None:
        import pyarrow as pa
        column = pa.LargeStringArray.from_buffers(
            count, pa.py_buffer(starts), pa.py_buffer(letters),
            None if filled is None else pa.py_buffer(filled))
        column.validate(full=True)      # a wrong start would read elsewhere
        return pd.array(column, dtype=by_arrow)
    letters = bytes(letters)
    starts = np.frombuffer(starts, np.int64).tolist()
    text = np.empty(count, object)
    text[:] = [letters[a:b].decode() for a, b in zip(starts, starts[1:])]
    if filled is not None:
        text[np.unpackbits(np.frombuffer(filled, np.uint8), count=count,
                           bitorder="little") == 0] = dtype.na_value
    return pd.array(text, dtype=dtype)


def text_plain(text: Any) -> tuple:
    """The same for a small result, which an older flograph is to read as
    well: nothing in it but what pandas has. `text_again` is what puts it back
    into pyarrow."""
    import pandas as pd
    return pd.array, (text.to_numpy(dtype=object), pd.StringDtype(
        "python", na_value=text.dtype.na_value))


def text_again(values: Any, dtype: Any = None, copy: bool = True) -> Any:
    """What is called for the `pd.array` of `text_plain` when a result is read
    here. Without it a table's headings, its index and its categories would
    come back held another way than they went in."""
    import pandas as pd
    return pd.array(values, dtype=_held_by_arrow(dtype) or dtype, copy=copy)
