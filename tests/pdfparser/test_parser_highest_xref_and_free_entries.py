"""Regression tests for two parser/COSDocument parity fixes.

* The parser records ``COSDocument.set_highest_xref_object_number`` once the
  xref table is installed (upstream ``COSParser.parseXref`` and
  ``BruteForceParser.rebuildTrailer`` take the max object number over
  ``document.getXrefTable()``).
* A free xref entry whose ``n g obj`` body is still in the file is not
  counted by ``COSDocument.get_objects_by_type`` unless something
  dereferenced it: upstream's second pass only covers keys that the first
  pass added to the xref table, never unresolved pool references.

Expected values were checked against PDFBox 3.0.8.
"""

from __future__ import annotations

import io

from pypdfbox.cos.cos_name import COSName
from pypdfbox.cos.cos_object_key import COSObjectKey
from pypdfbox.io.random_access_read_buffer import RandomAccessReadBuffer
from pypdfbox.pdfparser.pdf_parser import PDFParser
from pypdfbox.pdfwriter.compress.compress_parameters import CompressParameters
from pypdfbox.pdmodel.pd_document import PDDocument
from pypdfbox.pdmodel.pd_page import PDPage


def _build(*, free3: bool = False, trailing_free: bool = False) -> bytes:
    """1=Catalog, 2=Pages, 3=Page, 4=Page, 5=Info; classic xref table.

    ``free3`` marks object 3 free while its body stays in the file.
    ``trailing_free`` appends a free entry for object 6 (no body)."""
    buf = bytearray(b"%PDF-1.6\n%\xe2\xe3\xcf\xd3\n")
    bodies = {
        1: "<< /Type /Catalog /Pages 2 0 R >>",
        2: "<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
        3: "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
        4: "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
        5: "<< /Title (T) >>",
    }
    offsets: dict[int, int] = {}
    for num, body in bodies.items():
        offsets[num] = len(buf)
        buf.extend(f"{num} 0 obj\n{body}\nendobj\n".encode("latin-1"))
    size = 7 if trailing_free else 6
    xref_off = len(buf)
    buf.extend(f"xref\n0 {size}\n".encode("latin-1"))
    buf.extend(b"0000000000 65535 f \n")
    for num in range(1, 6):
        if free3 and num == 3:
            buf.extend(b"0000000000 00001 f \n")
        else:
            buf.extend(f"{offsets[num]:010d} 00000 n \n".encode("latin-1"))
    if trailing_free:
        buf.extend(b"0000000000 00001 f \n")
    buf.extend(
        f"trailer\n<< /Size {size} /Root 1 0 R /Info 5 0 R >>\n"
        f"startxref\n{xref_off}\n%%EOF\n".encode("latin-1")
    )
    return bytes(buf)


def _parse(data: bytes):
    return PDFParser(RandomAccessReadBuffer(data)).parse()


# ---------- highest xref object number ----------


def test_classic_xref_records_highest_object_number() -> None:
    doc = _parse(_build())
    try:
        assert doc.get_highest_xref_object_number() == 5
    finally:
        doc.close()


def test_trailing_free_entry_does_not_raise_highest() -> None:
    # Free entries never reach the xref table, so /Size 7 with a free
    # object 6 still yields 5 (upstream maxes over xref keys, not /Size).
    doc = _parse(_build(trailing_free=True))
    try:
        assert doc.get_highest_xref_object_number() == 5
    finally:
        doc.close()


def test_free_middle_entry_keeps_highest_from_in_use_keys() -> None:
    doc = _parse(_build(free3=True))
    try:
        assert doc.get_highest_xref_object_number() == 5
    finally:
        doc.close()


def test_brute_force_rebuild_records_highest_object_number() -> None:
    # Break startxref so the lenient parser rebuilds from a brute-force scan.
    data = _build().replace(b"startxref\n", b"startxref\n9")
    doc = _parse(data)
    try:
        assert doc.get_highest_xref_object_number() == 5
    finally:
        doc.close()


def test_xref_stream_document_records_highest_object_number() -> None:
    # Round-trip through a compressed save so the source uses an xref stream.
    src = PDDocument.load(_build())
    out = io.BytesIO()
    try:
        src.save(out, CompressParameters.DEFAULT_COMPRESSION)
    finally:
        src.close()
    doc = _parse(out.getvalue())
    try:
        highest = max(k.get_number() for k in doc.get_xref_table())
        assert doc.is_xref_stream()
        assert doc.get_highest_xref_object_number() == highest
    finally:
        doc.close()


# ---------- free entries and get_objects_by_type ----------


def test_free_entry_not_counted_by_objects_by_type() -> None:
    doc = _parse(_build(free3=True))
    try:
        assert COSObjectKey(3, 0) not in doc.get_xref_table()
        assert len(doc.get_objects_by_type(COSName.PAGE)) == 1
        assert len(doc.get_objects_by_type(COSName.PAGE, COSName.PAGES)) == 2
        # The scan must not have resolved the free slot as a side effect.
        assert COSObjectKey(3, 0) not in doc.get_xref_table()
    finally:
        doc.close()


def test_dereferenced_free_entry_is_recovered_like_upstream() -> None:
    # Upstream's lenient getObjectOffset brute-forces a reference to a free
    # slot whose body is still present, and records it in the xref table;
    # after that the object is counted (PDFBox 3.0.8: 2 pages).
    doc = _parse(_build(free3=True))
    try:
        pages = doc.get_object_from_pool(COSObjectKey(2, 0)).get_object()
        resolved = pages.get_cos_array(COSName.KIDS).get_object(0)
        assert resolved is not None
        assert resolved.get_cos_name(COSName.TYPE) == COSName.PAGE
        assert COSObjectKey(3, 0) in doc.get_xref_table()
        assert len(doc.get_objects_by_type(COSName.PAGE)) == 2
    finally:
        doc.close()


def test_in_memory_document_still_scans_pool() -> None:
    from pypdfbox.cos.cos_dictionary import COSDictionary
    from pypdfbox.cos.cos_document import COSDocument

    with COSDocument() as doc:
        ref = doc.get_object_from_pool(COSObjectKey(1, 0))
        page = COSDictionary()
        page.set_item(COSName.TYPE, COSName.PAGE)
        ref.set_object(page)
        assert doc.get_objects_by_type(COSName.PAGE) == [ref]


# ---------- saving ----------


def _numbers(data: bytes) -> list[int]:
    doc = _parse(data)
    try:
        return sorted(k.get_number() for k in doc.get_xref_table())
    finally:
        doc.close()


def test_full_save_round_trip_with_new_page() -> None:
    for compress in (
        CompressParameters.NO_COMPRESSION,
        CompressParameters.DEFAULT_COMPRESSION,
    ):
        doc = PDDocument.load(_build())
        out = io.BytesIO()
        try:
            doc.add_page(PDPage())
            doc.save(out, compress)
        finally:
            doc.close()
        numbers = _numbers(out.getvalue())
        assert len(numbers) == len(set(numbers))
        reloaded = PDDocument.load(out.getvalue())
        try:
            assert reloaded.get_number_of_pages() == 3
        finally:
            reloaded.close()


def test_incremental_save_does_not_reuse_object_numbers() -> None:
    data = _build()
    doc = PDDocument.load(data)
    out = io.BytesIO()
    try:
        page = PDPage()
        doc.add_page(page)
        doc.get_pages().get_cos_object().set_needs_to_be_updated(True)
        page.get_cos_object().set_needs_to_be_updated(True)
        doc.save_incremental(out)
    finally:
        doc.close()
    saved = out.getvalue()
    assert saved.startswith(data)
    appended = saved[len(data):]
    # The new page gets a fresh number above the original objects.
    assert b"6 0 obj" in appended
    # Untouched originals are not rewritten (only the Pages node is dirty).
    for num in (1, 3, 4, 5):
        assert f"\n{num} 0 obj".encode("latin-1") not in appended
    reloaded = PDDocument.load(saved)
    try:
        assert reloaded.get_number_of_pages() == 3
        assert reloaded.get_document().get_highest_xref_object_number() == 6
    finally:
        reloaded.close()


def test_free_entry_document_saves_and_reloads() -> None:
    for compress in (
        CompressParameters.NO_COMPRESSION,
        CompressParameters.DEFAULT_COMPRESSION,
    ):
        doc = PDDocument.load(_build(free3=True))
        out = io.BytesIO()
        try:
            pages_before = doc.get_number_of_pages()
            doc.save(out, compress)
        finally:
            doc.close()
        reloaded = PDDocument.load(out.getvalue())
        try:
            assert reloaded.get_number_of_pages() == pages_before
        finally:
            reloaded.close()
