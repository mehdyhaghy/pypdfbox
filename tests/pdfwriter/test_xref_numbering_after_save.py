"""Object numbering of a save: the xref stream's own entry and the
document's highest xref object number afterwards.

Upstream PDFBox 3.0.8 (PDFBOX-6176) pre-assigns the xref stream's key in
``COSWriter.doWriteXRefInc`` and lists the stream in its own table, so
``/Size`` is the xref stream's number + 1. At the end of a full
``COSWriter.write`` it calls ``setHighestXRefObjectNumber(number)``, and the
next save numbers new objects past it. The compression pool stamps the key
of every object it numbers, so a re-save keeps those numbers.
"""

import io
import re
from pathlib import Path

from pypdfbox.loader import Loader
from pypdfbox.pdfwriter.compress import CompressParameters
from pypdfbox.pdmodel import PDDocument, PDPage

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_UNENCRYPTED = _FIXTURES / "pdfwriter" / "unencrypted.pdf"
_HYBRID = _FIXTURES / "pdfparser" / "hybrid_xrefstm.pdf"
_ACROFORM = _FIXTURES / "pdfwriter" / "acroform.pdf"


def _save(doc: PDDocument, params: CompressParameters) -> bytes:
    buf = io.BytesIO()
    doc.save(buf, params)
    return buf.getvalue()


def _startxref(data: bytes) -> int:
    tail = data[data.rindex(b"startxref") :].split()
    return int(tail[1])


def _xref_listing(data: bytes) -> tuple[dict[tuple[int, int], int], int]:
    saved = Loader.load_pdf(data)
    try:
        table = {
            (k.object_number, k.generation_number): v
            for k, v in saved.get_xref_table().items()
        }
        return table, saved.get_trailer().get_long("Size")
    finally:
        saved.close()


def test_compressed_save_lists_xref_stream_itself() -> None:
    doc = PDDocument.load(_UNENCRYPTED)
    try:
        doc.add_page(PDPage())
        data = _save(doc, CompressParameters.DEFAULT_COMPRESSION)
        highest = doc.get_document().get_highest_xref_object_number()
    finally:
        doc.close()
    table, size = _xref_listing(data)
    top = max(n for n, _g in table)
    # The xref stream is the highest object and its row points at itself.
    assert table[(top, 0)] == _startxref(data)
    assert size == top + 1
    assert highest == top


def test_compressed_save_of_new_document() -> None:
    doc = PDDocument()
    try:
        doc.add_page(PDPage())
        data = _save(doc, CompressParameters.DEFAULT_COMPRESSION)
        highest = doc.get_document().get_highest_xref_object_number()
    finally:
        doc.close()
    table, size = _xref_listing(data)
    # catalog, pages, page, object stream, xref stream
    assert sorted(table) == [(1, 0), (2, 0), (3, 0), (4, 0), (5, 0)]
    assert table[(5, 0)] == _startxref(data)
    assert size == 6
    assert highest == 5


def test_uncompressed_save_sets_highest_xref_object_number() -> None:
    doc = PDDocument()
    try:
        doc.add_page(PDPage())
        _save(doc, CompressParameters.NO_COMPRESSION)
        assert doc.get_document().get_highest_xref_object_number() == 3
    finally:
        doc.close()


def test_second_compressed_save_numbers_past_first() -> None:
    doc = PDDocument.load(_UNENCRYPTED)
    try:
        first = _save(doc, CompressParameters.DEFAULT_COMPRESSION)
        after_first = doc.get_document().get_highest_xref_object_number()
        first_table, _ = _xref_listing(first)
        assert after_first == max(n for n, _g in first_table)
        doc.add_page(PDPage())
        second = _save(doc, CompressParameters.DEFAULT_COMPRESSION)
    finally:
        doc.close()
    second_table, _ = _xref_listing(second)
    added = set(second_table) - set(first_table)
    # New page, new object stream and xref stream: all above the first save.
    assert len(added) == 3
    assert min(n for n, _g in added) == after_first + 1


def test_new_document_resave_keeps_numbers() -> None:
    doc = PDDocument()
    try:
        doc.add_page(PDPage())
        _save(doc, CompressParameters.DEFAULT_COMPRESSION)
        doc.add_page(PDPage())
        data = _save(doc, CompressParameters.DEFAULT_COMPRESSION)
    finally:
        doc.close()
    table, size = _xref_listing(data)
    # 1-3 keep their numbers, the new page is 6, then object and xref stream.
    assert sorted(table) == [(1, 0), (2, 0), (3, 0), (6, 0), (7, 0), (8, 0)]
    assert size == 9


def test_incremental_save_after_full_save_does_not_reuse_numbers() -> None:
    source = _UNENCRYPTED.read_bytes()
    doc = PDDocument.load(source)
    try:
        original = doc.get_document().get_highest_xref_object_number()
        _save(doc, CompressParameters.DEFAULT_COMPRESSION)
        doc.add_page(PDPage())
        doc.get_document_catalog().get_pages().get_cos_object().set_needs_to_be_updated(True)
        buf = io.BytesIO()
        doc.save_incremental(buf)
    finally:
        doc.close()
    data = buf.getvalue()
    assert data.startswith(source)
    original_table, _ = _xref_listing(source)
    appended = data[len(source) :]
    written = {int(m.group(1)) for m in re.finditer(rb"(\d+) 0 obj", appended)}
    new_numbers = written - {n for n, _g in original_table}
    # The added page gets a fresh number past everything the origin owns.
    assert new_numbers
    assert min(new_numbers) > original
