"""PDFBOX-6388 (each object stream is read only once) and PDFBOX-6390 (the
brute-force xref search scans the file only once and hands out each
candidate once)."""

import logging
import zlib

import pytest

from pypdfbox.cos.cos_object_key import COSObjectKey
from pypdfbox.io.random_access_read_buffer import RandomAccessReadBuffer
from pypdfbox.pdfparser import pdf_parser as pdf_parser_module
from pypdfbox.pdfparser.cos_parser import COSParser
from pypdfbox.pdfparser.parse_error import PDFParseError
from pypdfbox.pdfparser.pdf_parser import PDFParser


def _entry(entry_type: int, field2: int, field3: int) -> bytes:
    return bytes([entry_type]) + field2.to_bytes(4, "big") + field3.to_bytes(2, "big")


def _object_stream(number: int, members: list[tuple[int, str]], first=None) -> bytes:  # type: ignore[no-untyped-def]
    header = ""
    body = ""
    for member_number, text in members:
        header += f"{member_number} {len(body)} "
        body += text + "\n"
    data = zlib.compress((header + body).encode("ascii"))
    first = len(header) if first is None else first
    return (
        f"{number} 0 obj\n<< /Type /ObjStm /N {len(members)} /First {first}"
        f" /Filter /FlateDecode /Length {len(data)} >>\nstream\n"
    ).encode("ascii") + data + b"\nendstream\nendobj\n"


def _pdf_with_broken_object_stream() -> bytes:
    """Object stream 1 holds the catalog 2 and the pages 3; object stream 4
    claims the objects 6 to 8 but its /First is out of range; 5 is the xref
    stream."""
    pdf = bytearray(b"%PDF-1.5\n")
    good = len(pdf)
    pdf += _object_stream(
        1,
        [
            (2, "<< /Type /Catalog /Pages 3 0 R >>"),
            (3, "<< /Type /Pages /Kids [] /Count 0 >>"),
        ],
    )
    bad = len(pdf)
    pdf += _object_stream(4, [(6, "1"), (7, "2"), (8, "3")], first=100000)
    xref_offset = len(pdf)
    xref = (
        _entry(0, 0, 0xFFFF)
        + _entry(1, good, 0)
        + _entry(2, 1, 0)
        + _entry(2, 1, 1)
        + _entry(1, bad, 0)
        + _entry(1, xref_offset, 0)
        + _entry(2, 4, 0)
        + _entry(2, 4, 1)
        + _entry(2, 4, 2)
    )
    pdf += (
        f"5 0 obj\n<< /Type /XRef /Size 9 /W [1 4 2] /Root 2 0 R"
        f" /Length {len(xref)} >>\nstream\n"
    ).encode("ascii")
    pdf += xref + f"\nendstream\nendobj\nstartxref\n{xref_offset}\n%%EOF\n".encode(
        "ascii"
    )
    return bytes(pdf)


def _count_reads(monkeypatch) -> list[int]:  # type: ignore[no-untyped-def]
    reads = [0]
    original = pdf_parser_module._read_object_stream_offsets

    def counting(*args):  # type: ignore[no-untyped-def]
        reads[0] += 1
        return original(*args)

    monkeypatch.setattr(pdf_parser_module, "_read_object_stream_offsets", counting)
    return reads


def test_failed_object_stream_is_read_and_logged_once(monkeypatch, caplog) -> None:  # type: ignore[no-untyped-def]
    reads = _count_reads(monkeypatch)
    parser = PDFParser(RandomAccessReadBuffer(_pdf_with_broken_object_stream()))
    document = parser.parse()
    with caplog.at_level(logging.ERROR, logger=pdf_parser_module._LOG.name):
        for number in (6, 7, 8, 6):
            assert document.get_object_from_pool(COSObjectKey(number, 0)).get_object() is None
    assert reads[0] == 1
    logged = [r for r in caplog.records if "could not be parsed" in r.getMessage()]
    assert len(logged) == 1


def test_failed_object_stream_strict_raises_once_then_null(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # Upstream records the stream before reading it, so in strict mode only
    # the first lookup rethrows; later lookups find the empty entry.
    reads = _count_reads(monkeypatch)
    parser = PDFParser(RandomAccessReadBuffer(_pdf_with_broken_object_stream()))
    document = parser.parse()
    parser.set_lenient(False)
    first = document.get_object_from_pool(COSObjectKey(6, 0))
    with pytest.raises(PDFParseError):
        parser._load_compressed_object(4, 0, first)
    second = document.get_object_from_pool(COSObjectKey(7, 0))
    assert parser._load_compressed_object(4, 1, second) is None
    assert reads[0] == 1


def test_missing_member_not_read_again_after_cache_eviction(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # The decoded bytes may leave the LRU cache; the member list stays, so a
    # number the stream does not hold still resolves to null without a read.
    reads = _count_reads(monkeypatch)
    parser = PDFParser(RandomAccessReadBuffer(_pdf_with_broken_object_stream()))
    document = parser.parse()
    catalog = document.get_object_from_pool(COSObjectKey(2, 0)).get_object()
    assert catalog is not None
    assert reads[0] == 1
    parser._objstm_offsets_cache.clear()
    stray = document.get_object_from_pool(COSObjectKey(6, 0))
    assert parser._load_compressed_object(1, 0, stray) is None
    assert reads[0] == 1
    # a real member is read again from the stream
    pages = document.get_object_from_pool(COSObjectKey(3, 0))
    assert parser._load_compressed_object(1, 1, pages) is not None
    assert reads[0] == 2


def _two_xref_tables() -> tuple[bytes, int, int]:
    head = b"%PDF-1.4\n" + b"%" + b"a" * 200 + b"\n"
    first = len(head)
    body = head + b"xref\n0 1\n0000000000 65535 f\r\ntrailer\n<< /Size 1 >>\n"
    second = len(body)
    body += b"xref\n0 1\n0000000000 65535 f\r\ntrailer\n<< /Size 1 >>\n%%EOF\n"
    return body, first, second


def test_bf_search_for_xref_hands_out_each_candidate_once(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    data, first, second = _two_xref_tables()
    searches = [0]
    original = COSParser.bf_search_for_xref_tables

    def counting(self):  # type: ignore[no-untyped-def]
        searches[0] += 1
        return original(self)

    monkeypatch.setattr(COSParser, "bf_search_for_xref_tables", counting)
    parser = COSParser(RandomAccessReadBuffer(data))
    assert parser.bf_search_for_xref(first + 1) == first
    # the used table is gone: the same broken offset now finds the other one
    assert parser.bf_search_for_xref(first + 1) == second
    assert parser.bf_search_for_xref(first + 1) == -1
    assert searches[0] == 1
