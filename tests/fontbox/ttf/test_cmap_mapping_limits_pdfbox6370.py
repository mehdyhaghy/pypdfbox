"""PDFBOX-6370: limits on the mappings of cmap subtables."""

import logging
import struct

import pytest

from pypdfbox.fontbox.ttf import cmap_subtable as cmap_subtable_module
from pypdfbox.fontbox.ttf.cmap_subtable import (
    CmapSubtable,
    _count_subtable_mappings,
    cmap_exceeds_mapping_limit,
)
from pypdfbox.fontbox.ttf.true_type_font import TrueTypeFont
from pypdfbox.fontbox.ttf.ttf_data_stream import RandomAccessReadDataStream
from tests.fontbox.ttf._composite_font import create_font

_MAX = 0x110000


def _format4_body(seg_count: int) -> bytes:
    body = struct.pack(">HHHH", seg_count * 2, 0, 0, 0)
    body += struct.pack(">H", 65534) * seg_count + struct.pack(">H", 0)
    body += struct.pack(">H", 0) * seg_count
    body += b"".join(struct.pack(">H", i) for i in range(seg_count))
    body += struct.pack(">H", 0) * seg_count
    return body


def _cmap(subtable: bytes, platform: int = 3, encoding: int = 1) -> bytes:
    return struct.pack(">HHHHI", 0, 1, platform, encoding, 12) + subtable


def _format4_cmap(seg_count: int) -> bytes:
    body = _format4_body(seg_count)
    return _cmap(struct.pack(">HHH", 4, 6 + len(body), 0) + body)


def _format12_cmap(groups: list[tuple[int, int, int]]) -> bytes:
    body = b"".join(struct.pack(">III", *g) for g in groups)
    return _cmap(struct.pack(">HHIII", 12, 0, 16 + len(body), 0, len(groups)) + body, 3, 10)


def _font_with_cmap(cmap: bytes) -> bytes:
    base = create_font(1, 1, 1)
    count = struct.unpack(">H", base[4:6])[0]
    tables = {}
    for i in range(count):
        tag, _checksum, offset, length = struct.unpack(">4sIII", base[12 + 16 * i : 28 + 16 * i])
        tables[tag.decode("ascii")] = base[offset : offset + length]
    tables["cmap"] = cmap
    tags = sorted(tables)
    out = struct.pack(">IHHHH", 0x10000, len(tags), 0, 0, 0)
    offset = 12 + 16 * len(tags)
    for tag in tags:
        out += tag.encode("ascii") + struct.pack(">III", 0, offset, len(tables[tag]))
        offset += (len(tables[tag]) + 3) & ~3
    for tag in tags:
        out += tables[tag] + b"\x00" * ((-len(tables[tag])) % 4)
    return out


def test_max_mappings() -> None:
    assert cmap_subtable_module._MAX_MAPPINGS == _MAX


def test_format4_warns(caplog: pytest.LogCaptureFixture) -> None:
    sub = CmapSubtable()
    with caplog.at_level(logging.WARNING):
        sub.process_subtype4(RandomAccessReadDataStream(_format4_body(18)), 100)
    assert "Format 4 cmap has more than 1114112 mappings" in caplog.text
    assert sub.get_glyph_id(0) == 16


def test_format4_at_the_limit_maps_all_segments() -> None:
    sub = CmapSubtable()
    sub.process_subtype4(RandomAccessReadDataStream(_format4_body(17)), 100)
    assert sub.get_glyph_id(0) == 16


def test_format8_overlapping_groups(caplog: pytest.LogCaptureFixture) -> None:
    data = b"\x00" * 8192 + struct.pack(">I", 2)
    data += struct.pack(">III", 0, 0x10FFFE, 0) + struct.pack(">III", 0, 0x10FFFF, 5)
    sub = CmapSubtable()
    with caplog.at_level(logging.WARNING):
        sub.process_subtype8(RandomAccessReadDataStream(data), 10)
    assert "Format 8 cmap has more than 1114112 mappings" in caplog.text
    assert sub.get_glyph_id(9) == 9
    assert sub.get_glyph_id(0x10FFFF) == 0


@pytest.mark.parametrize("fmt", [12, 13])
def test_format12_and_13_warn(fmt: int, caplog: pytest.LogCaptureFixture) -> None:
    data = struct.pack(">I", 2)
    data += struct.pack(">III", 0, 0x10FFFE, 1) + struct.pack(">III", 0, 0x10FFFF, 2)
    sub = CmapSubtable()
    with caplog.at_level(logging.WARNING):
        getattr(sub, f"process_subtype{fmt}")(RandomAccessReadDataStream(data), 10)
    assert f"Format {fmt} cmap has more than 1114112 mappings" in caplog.text


def test_count_subtable_mappings() -> None:
    assert _count_subtable_mappings(_format4_cmap(3), 12) == 3 * 65535
    groups = [(0, 9, 0), (5, 20, 0), (3, 4, 0), (30, 29, 0)]
    # groups that aren't sorted by end code are skipped like the readers do
    assert _count_subtable_mappings(_format12_cmap(groups), 12) == 10 + 16
    fmt2 = struct.pack(">HHH", 2, 0, 0) + struct.pack(">H", 8) + b"\x00" * 510
    fmt2 += struct.pack(">HHhH", 0, 7, 0, 0) + struct.pack(">HHhH", 0, 9, 0, 0)
    assert _count_subtable_mappings(_cmap(fmt2), 12) == 16


def test_cmap_exceeds_mapping_limit() -> None:
    assert not cmap_exceeds_mapping_limit(_format4_cmap(17))
    assert cmap_exceeds_mapping_limit(_format4_cmap(18))
    assert cmap_exceeds_mapping_limit(
        _format12_cmap([(0, 0x10FFFE, 0), (0x10FFFF, 0x10FFFF, 0)] + [(0, 5, 0)])
    ) is False
    # truncated tables aren't reported
    assert not cmap_exceeds_mapping_limit(b"\x00\x00\x00\x05")
    assert not cmap_exceeds_mapping_limit(b"")


def test_font_with_overlapping_format4_segments() -> None:
    """fontTools would map the 65535 codes of all 8000 segments, the ported
    reader stops after 17 segments like upstream."""
    font = TrueTypeFont.from_bytes(_font_with_cmap(_format4_cmap(8000)))
    lookup = font.get_unicode_cmap_lookup()
    assert lookup is not None
    assert lookup.get_glyph_id(0) == 16
    assert lookup.get_glyph_id(9) == 25
    assert "cmap" not in font._tt.tables
    # the result is cached
    assert font.get_unicode_cmap_lookup() is lookup


def test_font_with_valid_cmap_uses_fonttools() -> None:
    font = TrueTypeFont.from_bytes(_font_with_cmap(_format4_cmap(2)))
    lookup = font.get_unicode_cmap_lookup()
    assert lookup is not None
    # fontTools read the table
    assert "cmap" in font._tt.tables


def test_font_with_overlapping_cmap_without_unicode_subtable() -> None:
    body = _format4_body(18)
    cmap = _cmap(struct.pack(">HHH", 4, 6 + len(body), 0) + body, 1, 0)
    font = TrueTypeFont.from_bytes(_font_with_cmap(cmap))
    with pytest.raises(OSError, match="does not contain a Unicode cmap"):
        font.get_unicode_cmap_lookup()
    lookup = font.get_unicode_cmap_lookup(is_strict=False)
    assert lookup is not None
    assert lookup.get_platform_id() == 1
    assert lookup.get_glyph_id(0) == 16
