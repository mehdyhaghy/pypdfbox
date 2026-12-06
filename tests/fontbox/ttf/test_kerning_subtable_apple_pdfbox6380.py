"""PDFBOX-6380: Apple ``kern`` subtables are consumed without storing them,
and the Apple table version is 0x00010000."""

import logging
import struct

import pytest

from pypdfbox.fontbox.ttf.kerning_subtable import KerningSubtable
from pypdfbox.fontbox.ttf.ttf_data_stream import MemoryTTFDataStream

_APPLE = 0x00010000


def _format1_subtable(n_glyphs: int, padding: int = 0) -> bytes:
    # StateHeader (10 bytes), then the class table right after it
    state = struct.pack(">HHHHH", 4, 10, 0, 0, 0)
    state += struct.pack(">HH", 3, n_glyphs) + bytes(range(n_glyphs))
    state += b"\x00" * padding
    return struct.pack(">IHH", 8 + len(state), 0x0001, 0) + state


def test_format1_is_consumed_up_to_the_next_subtable() -> None:
    data = _format1_subtable(5, padding=7) + b"NEXT"
    stream = MemoryTTFDataStream(data)
    sub = KerningSubtable()
    sub.read(stream, _APPLE)
    assert stream.get_current_position() == len(data) - 4
    assert stream.read_bytes(4) == b"NEXT"
    assert sub.get_kerning(1, 2) == 0


def test_consume_format1_reads_the_class_table() -> None:
    state = _format1_subtable(6)[8:]
    stream = MemoryTTFDataStream(state)
    KerningSubtable().consume_format1(stream)
    # the class table ends the data
    assert stream.get_current_position() == len(state)


def test_other_formats_are_skipped(caplog: pytest.LogCaptureFixture) -> None:
    data = struct.pack(">IHH", 20, 0x0003, 0) + b"\xaa" * 12 + b"NEXT"
    stream = MemoryTTFDataStream(data)
    with caplog.at_level(logging.DEBUG, logger="pypdfbox.fontbox.ttf.kerning_subtable"):
        KerningSubtable().read(stream, _APPLE)
    assert "Skipped Apple kerning subtable with unsupported format: 3" in caplog.text
    assert stream.read_bytes(4) == b"NEXT"


def test_invalid_length_raises() -> None:
    stream = MemoryTTFDataStream(struct.pack(">IHH", 7, 0x0001, 0))
    with pytest.raises(OSError, match="Invalid kerning subtable length: 7"):
        KerningSubtable().read(stream, _APPLE)


@pytest.mark.parametrize("version", [1, 2, 0x00020000])
def test_versions_other_than_ms_and_apple_raise(version: int) -> None:
    with pytest.raises(ValueError, match="unknown kern table version"):
        KerningSubtable().read(MemoryTTFDataStream(b""), version)
