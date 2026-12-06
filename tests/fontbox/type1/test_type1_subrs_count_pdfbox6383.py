"""PDFBOX-6383: a declared ``/Subrs`` count larger than the binary segment is
reduced to that length instead of preallocating a huge list.

Covers both Type 1 parse paths: the ported ``Type1Parser`` (used by
``Type1Font.create_with_segments``) and the fontTools-delegated
``Type1Font.from_bytes`` whose PostScript ``array`` operator would otherwise
build ``[None] * n``.
"""

import contextlib
import logging
import tracemalloc

import pytest

from pypdfbox.fontbox.type1.type1_font import Type1Font
from pypdfbox.fontbox.type1.type1_parser import Type1Lexer, Type1Parser

_SEGMENT1 = (
    b"%!FontType1-1.0: Test\n"
    b"12 dict begin\n"
    b"/FontName /Test def\n"
    b"/FontType 1 def\n"
    b"/FontMatrix [0.001 0 0 0.001 0 0] readonly def\n"
    b"/FontBBox {0 0 1000 1000} readonly def\n"
    b"/PaintType 0 def\n"
)


def _encrypt(plain: bytes, r: int) -> bytes:
    out = bytearray()
    for p in plain:
        c = p ^ (r >> 8)
        out.append(c)
        r = ((c + r) * 52845 + 22719) & 0xFFFF
    return bytes(out)


def _private_body(subrs_count: int) -> bytes:
    # .notdef: 0 0 hsbw endchar; subr 0: return (lenIV 4)
    glyph = _encrypt(b"abcd" + bytes([139, 139, 13, 14]), 4330)
    subr = _encrypt(b"abcd" + bytes([11]), 4330)
    return (
        b"abcddup /Private 8 dict dup begin\n"
        b"/RD{string currentfile exch readstring pop}executeonly def\n"
        b"/ND{noaccess def}executeonly def\n"
        b"/NP{noaccess put}executeonly def\n"
        b"/lenIV 4 def\n"
        b"/Subrs " + str(subrs_count).encode() + b" array\n"
        b"dup 0 5 RD " + subr + b" NP\n"
        b"ND\n"
        b"2 index /CharStrings 1 dict dup begin\n"
        b"/.notdef 8 RD " + glyph + b" ND\n"
        b"end\nend\nreadonly put\nnoaccess put\n"
        b"dup/FontName get exch definefont pop\n"
        b"mark currentfile closefile\n"
    )


def _pfa(subrs_count: int, encoding: bytes = b"/Encoding StandardEncoding def\n") -> bytes:
    segment2 = _encrypt(_private_body(subrs_count), 55665)
    return (
        _SEGMENT1
        + encoding
        + b"currentdict end\ncurrentfile eexec\n"
        + segment2
        + b"\n"
        + (b"0" * 64 + b"\n") * 8
        + b"cleartomark\n"
    )


def test_parse_binary_reduces_subrs_count(caplog: pytest.LogCaptureFixture) -> None:
    cipher = _encrypt(_private_body(10_000_000), 55665)
    parser = Type1Parser()
    with caplog.at_level(logging.WARNING):
        parser.parse_binary(cipher)
    subrs = parser.font_dict["Private"]["Subrs"]
    assert len(subrs) == len(cipher) - 4
    assert subrs[0] == bytes([11])
    assert "Subrs count 10000000 reduced to the length of the binary segment" in caplog.text


def test_parse_keeps_a_plausible_subrs_count(caplog: pytest.LogCaptureFixture) -> None:
    cipher = _encrypt(_private_body(3), 55665)
    parser = Type1Parser()
    with caplog.at_level(logging.WARNING):
        parser.parse_binary(cipher)
    assert len(parser.font_dict["Private"]["Subrs"]) == 3
    assert "reduced" not in caplog.text


def test_parse_reduces_subrs_count() -> None:
    cipher = _encrypt(_private_body(2_000_000_000), 55665)
    parser = Type1Parser()
    parser.parse(_SEGMENT1 + b"currentdict end\ncurrentfile eexec\n", cipher)
    subrs = parser.font_dict["Private"]["Subrs"]
    assert len(subrs) == len(cipher) - 4
    assert subrs[0] == bytes([11])


def test_create_with_segments_reduces_subrs_count() -> None:
    cipher = _encrypt(_private_body(2_000_000_000), 55665)
    font = Type1Font.create_with_segments(
        _SEGMENT1 + b"currentdict end\ncurrentfile eexec\n", cipher
    )
    assert len(font.get_subrs_array()) <= len(cipher)


def test_read_subrs_without_a_binary_segment_is_not_capped() -> None:
    # The token-level helper can be driven without parsing a binary segment;
    # there is no length to bound the count by then.
    parser = Type1Parser()
    parser._lexer = Type1Lexer(b"5 array def")
    parser.read_subrs(4)
    assert parser.font_dict["Private"]["Subrs"] == [b""] * 5


def test_from_bytes_does_not_preallocate_a_huge_array(
    caplog: pytest.LogCaptureFixture,
) -> None:
    data = _pfa(2_000_000_000)
    tracemalloc.start()
    try:
        with caplog.at_level(logging.WARNING), contextlib.suppress(Exception):
            Type1Font.from_bytes(data)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert "Subrs count 2000000000 reduced" in caplog.text
    assert peak < 50 * 1024 * 1024


@pytest.mark.parametrize("count", [1, 1000], ids=["one", "within_font"])
def test_from_bytes_keeps_a_plausible_subrs_count(
    count: int, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        try:
            font = Type1Font.from_bytes(_pfa(count))
        except Exception:
            assert count > 1
            font = None
    assert "reduced" not in caplog.text
    if font is not None:
        assert len(font.get_subrs_array()) == 1
        assert font.get_width(".notdef") == 0.0


def test_from_bytes_keeps_a_custom_encoding_array() -> None:
    encoding = (
        b"/Encoding 256 array\n0 1 255 {1 index exch /.notdef put} for\n"
        b"dup 65 /A put\nreadonly def\n"
    )
    font = Type1Font.from_bytes(_pfa(1, encoding))
    assert font.get_encoding()[65] == "A"

