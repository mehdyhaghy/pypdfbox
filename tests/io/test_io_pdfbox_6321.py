"""PDFBOX-6321 regressions in ``pypdfbox.io``."""

import io
import logging
from pathlib import Path

import pytest

from pypdfbox.io import (
    RandomAccessReadBuffer,
    RandomAccessReadMemoryMapped,
    RandomAccessReadView,
)
from pypdfbox.io.random_access_read_memory_mapped_file import (
    RandomAccessReadMemoryMappedFile,
)
from pypdfbox.io.sequence_random_access_read import SequenceRandomAccessRead


class _FailingClose(RandomAccessReadBuffer):
    def __init__(self, data: bytes, message: str) -> None:
        super().__init__(io.BytesIO(data))
        self.message = message
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1
        super().close()
        raise OSError(self.message)


def test_sequence_close_closes_every_reader_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    first = _FailingClose(b"abc", "first failed")
    second = _FailingClose(b"def", "second failed")
    third = RandomAccessReadBuffer(io.BytesIO(b"ghi"))
    seq = SequenceRandomAccessRead([first, second, third])
    # every failure is logged, the first one is raised after closing all readers
    with caplog.at_level(logging.WARNING), pytest.raises(OSError, match="first failed"):
        seq.close()
    assert "second failed" in caplog.text
    assert first.close_calls == 1
    assert second.close_calls == 1
    assert third.is_closed()
    assert seq.is_closed()
    assert "Error closing RandomAccessRead" in caplog.text


def test_sequence_rejects_list_of_only_empty_readers() -> None:
    with pytest.raises(ValueError, match="Empty list"):
        SequenceRandomAccessRead([RandomAccessReadBuffer(io.BytesIO(b""))])


def test_view_rewind_before_start_raises_and_keeps_position() -> None:
    parent = RandomAccessReadBuffer(io.BytesIO(bytes(range(20))))
    view = RandomAccessReadView(parent, 5, 10)
    view.read()
    view.read()
    with pytest.raises(OSError, match="Invalid rewind parameter 3 at position 2"):
        view.rewind(3)
    assert view.get_position() == 2
    view.rewind(2)
    assert view.get_position() == 0
    assert view.read() == 5
    view.close()
    parent.close()


def test_available_never_negative() -> None:
    buf = RandomAccessReadBuffer(io.BytesIO(b"abc"))
    buf.seek(3)
    assert buf.available() == 0
    buf.close()


@pytest.mark.parametrize(
    "cls", [RandomAccessReadMemoryMapped, RandomAccessReadMemoryMappedFile]
)
def test_memory_mapped_create_view_on_closed_raises(
    cls: type, tmp_path: Path
) -> None:
    p = tmp_path / "data.bin"
    p.write_bytes(b"0123456789")
    source = cls(p)
    source.close()
    with pytest.raises(OSError, match="already closed"):
        source.create_view(0, 1)
