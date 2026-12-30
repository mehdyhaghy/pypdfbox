"""Ported from ``org.apache.pdfbox.io.RandomAccessReadPeekRewindTest``.

Compares the readers with an array, doing random reads, peeks, rewinds and
seeks, which cross the borders of their chunks, pages, buffers and readers.
"""

import io
import random
from collections.abc import Callable
from pathlib import Path

import pytest

from pypdfbox.io import (
    RandomAccessRead,
    RandomAccessReadBuffer,
    RandomAccessReadBufferedFile,
)
from pypdfbox.io.non_seekable_random_access_read_input_stream import (
    NonSeekableRandomAccessReadInputStream,
)
from pypdfbox.io.random_access_read_view import RandomAccessReadView
from pypdfbox.io.random_access_read_write_buffer import RandomAccessReadWriteBuffer
from pypdfbox.io.sequence_random_access_read import SequenceRandomAccessRead

LENGTH = 10000
OPERATIONS = 2000
DATA = random.Random(LENGTH).randbytes(LENGTH)


def _file(tmp_path: Path) -> RandomAccessRead:
    path = tmp_path / "data.bin"
    path.write_bytes(DATA)
    return RandomAccessReadBufferedFile(path)


def _read_write_buffer(tmp_path: Path) -> RandomAccessRead:
    reader = RandomAccessReadWriteBuffer(1000)
    reader.write_bytes(DATA[:3000])
    reader.write_bytes(DATA[3000:])
    reader.seek(0)
    return reader


def _sequence(tmp_path: Path) -> RandomAccessRead:
    parts = (DATA[:3000], DATA[3000:3001], DATA[3001:])
    return SequenceRandomAccessRead([RandomAccessReadBuffer(part) for part in parts])


READERS: dict[str, tuple[Callable[[Path], RandomAccessRead], bytes, bool]] = {
    "buffer": (lambda _: RandomAccessReadBuffer(DATA), DATA, True),
    "read-write-buffer": (_read_write_buffer, DATA, True),
    "file": (_file, DATA, True),
    "view": (
        lambda _: RandomAccessReadView(RandomAccessReadBuffer(DATA), 100, LENGTH - 150, True),
        DATA[100 : LENGTH - 50],
        True,
    ),
    "sequence": (_sequence, DATA, True),
    "non-seekable": (
        lambda _: NonSeekableRandomAccessReadInputStream(io.BytesIO(DATA)),
        DATA,
        False,
    ),
}


@pytest.mark.parametrize("seed", range(5))
@pytest.mark.parametrize("kind", READERS)
def test_peek_and_rewind(kind: str, seed: int, tmp_path: Path) -> None:
    create, data, seekable = READERS[kind]
    with create(tmp_path) as reader:
        _check(reader, data, seekable, seed)


def _check(reader: RandomAccessRead, data: bytes, seekable: bool, seed: int) -> None:
    rng = random.Random(seed)
    position = 0
    # a reader that can't seek can only rewind what was read since the last rewind
    rewindable = 0
    for i in range(OPERATIONS):
        context = f"seed {seed}, operation {i}, position {position}"
        operation = rng.randrange(6 if seekable else 5)
        if operation <= 1:
            # single bytes, as the parsers read
            for _ in range(1 + rng.randrange(3 if operation == 0 else 300)):
                expected = data[position] if position < len(data) else -1
                assert reader.peek() == expected, context
                assert reader.read() == expected, context
                if expected != -1:
                    position += 1
                    rewindable += 1
        elif operation == 2:
            count = rng.randrange(min(position if seekable else rewindable, 2048) + 1)
            reader.rewind(count)
            position -= count
            rewindable = 0
        elif operation == 3:
            buffer = bytearray(1 + rng.randrange(5000))
            read = reader.read_into(buffer)
            if position == len(data):
                assert read == -1, context
            else:
                # fewer bytes than asked may be read, at the end of a chunk or reader
                assert 0 < read <= min(len(buffer), len(data) - position), context
                assert buffer[:read] == data[position : position + read], context
                position += read
                rewindable += read
        elif operation == 4:
            # a reader that can't seek only knows the end after trying to read beyond it
            if seekable or position < len(data):
                assert reader.is_eof() == (position >= len(data)), context
        else:
            position = rng.randrange(len(data) + 1)
            reader.seek(position)
        assert reader.get_position() == position, context
