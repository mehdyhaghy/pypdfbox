"""Regressions for PDFBOX-6371 / 6373 / 6374: page reuse after ``clear``
and reads that hit EOF before the requested length."""

from __future__ import annotations

from pypdfbox.io import MemoryUsageSetting, RandomAccessReadBuffer, ScratchFile
from pypdfbox.io.random_access_read_view import RandomAccessReadView
from pypdfbox.io.sequence_random_access_read import SequenceRandomAccessRead

PAGE_SIZE = 4096


def test_cleared_pages_are_reused_without_growing() -> None:
    # PDFBOX-6371: a buffer limited to three pages can be refilled after clear.
    scratch_file = ScratchFile(MemoryUsageSetting.setup_main_memory_only(3 * PAGE_SIZE))
    try:
        buf = scratch_file.create_buffer()
        for _ in range(2):
            for _ in range(3):
                buf.write_bytes(bytes(PAGE_SIZE))
            assert buf.length() == 3 * PAGE_SIZE
            buf.clear()
        assert buf.length() == 0
    finally:
        scratch_file.close()


def test_buffer_read_into_stops_at_eof() -> None:
    # PDFBOX-6373: a short read returns the bytes read, never adds -1.
    rarb = RandomAccessReadBuffer(b"0123456789")
    rarb.seek(4)
    out = bytearray(20)
    assert rarb.read_into(out) == 6
    assert bytes(out[:6]) == b"456789"
    assert rarb.read_into(out) == -1


def test_sequence_over_short_view_returns_actual_count() -> None:
    # PDFBOX-6374: the view claims 100 bytes but its source holds 10.
    view = RandomAccessReadView(RandomAccessReadBuffer(b"0123456789"), 0, 100)
    seq = SequenceRandomAccessRead([view])
    out = bytearray(20)
    assert seq.read_into(out) == 10
    assert bytes(out[:10]) == b"0123456789"
    assert seq.get_position() == 10


def test_sequence_short_view_then_next_reader() -> None:
    view = RandomAccessReadView(RandomAccessReadBuffer(b"abc"), 0, 5)
    seq = SequenceRandomAccessRead([view, RandomAccessReadBuffer(b"xyz")])
    out = bytearray(4)
    assert seq.read_into(out) == 3
    assert bytes(out[:3]) == b"abc"


def test_read_write_buffer_appends_at_every_chunk_multiple() -> None:
    # PDFBOX-6389: seeking to a size that is an exact chunk multiple must
    # append, not overwrite the start of the last chunk.
    from pypdfbox.io.random_access_read_write_buffer import RandomAccessReadWriteBuffer

    for size in (4, 8, 12):
        with RandomAccessReadWriteBuffer(4) as rw:
            data = bytes(range(1, size + 1))
            rw.write(data)
            rw.seek(size)
            rw.write(b"\x63")
            rw.seek(0)
            out = bytearray(size + 1)
            rw.read_fully(out)
            assert bytes(out) == data + b"\x63"
