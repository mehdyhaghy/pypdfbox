"""Compressed full save follows upstream ``COSWriterCompressionPool`` order.

* Keys are minted breadth first from /Root then /Info, so the catalog of a
  fresh document is object 1 and /Info object 2.
* An indirect ``/Length`` that still matches the body stays a reference, so
  the length object survives a second compressed save (PDFBox keeps it too).
* The ObjStm dictionary reads ``/Length /Type /N /Filter /First`` and the
  xref stream ``/Length <trailer keys> /Type /Size /Index /W /Filter``.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

from pypdfbox import Loader
from pypdfbox.cos import COSName, COSObject
from pypdfbox.pdmodel import PDDocument, PDPage
from pypdfbox.pdmodel.common import PDRectangle

_POEMS = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "pdfwriter"
    / "PDFBOX-3110-poems-beads.pdf"
)


def _save(doc: PDDocument) -> bytes:
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _two_page_doc() -> bytes:
    doc = PDDocument()
    try:
        doc.add_page(PDPage(PDRectangle.LETTER))
        doc.add_page(PDPage(PDRectangle.LETTER))
        doc.get_document_information().set_title("Order")
        return _save(doc)
    finally:
        doc.close()


def test_catalog_and_info_numbered_first_breadth_first() -> None:
    data = _two_page_doc()
    assert b"1 0 obj\n<<\n/Type /Catalog" in data
    m = re.search(rb"/Root (\d+) 0 R\n/Info (\d+) 0 R", data)
    assert m is not None
    assert (m.group(1), m.group(2)) == (b"1", b"2")
    # The page tree root comes next, then both pages (breadth first).
    cos = Loader.load_pdf(data)
    try:
        pages = cos.get_catalog().get_item(COSName.PAGES)
        assert isinstance(pages, COSObject)
        assert pages.get_object_number() == 3
        kids = pages.get_object().get_cos_array(COSName.KIDS)
        assert [kids.get(i).get_object_number() for i in range(2)] == [4, 5]
    finally:
        cos.close()


def test_object_stream_and_xref_stream_key_order() -> None:
    data = _two_page_doc()
    objstm = re.search(rb"<<\n(/Length \d+\n/Type /ObjStm[^>]*)>>", data)
    assert objstm is not None
    keys = re.findall(rb"^/(\w+)", objstm.group(1), re.M)
    assert keys == [b"Length", b"Type", b"N", b"Filter", b"First"]
    start = data.rfind(b"obj", 0, data.find(b"/Type /XRef"))
    xref_dict = data[start : data.find(b"stream", start)]
    keys = re.findall(rb"^/(\w+)", xref_dict, re.M)
    assert keys == [
        b"Length",
        b"Root",
        b"Info",
        b"ID",
        b"Type",
        b"Size",
        b"Index",
        b"W",
        b"Filter",
    ]


def test_indirect_length_survives_two_compressed_saves() -> None:
    data = _POEMS.read_bytes()
    for _ in range(2):
        doc = PDDocument(Loader.load_pdf(data))
        try:
            data = _save(doc)
        finally:
            doc.close()
    # Content stream 4 keeps "/Length 5 0 R" and object 5 is still there.
    assert b"4 0 obj\n<<\n/Length 5 0 R\n" in data
    cos = Loader.load_pdf(data)
    try:
        numbers = {k.get_number() for k in cos.get_xref_table()}
        assert {5, 12, 14, 17, 22, 25} <= numbers
    finally:
        cos.close()


def test_changed_length_is_written_direct() -> None:
    doc = PDDocument(Loader.load_pdf(_POEMS.read_bytes()))
    try:
        stream = doc.get_document().get_object_from_pool(
            next(k for k in doc.get_document().get_xref_table() if k.get_number() == 4)
        ).get_object()
        assert isinstance(stream.get_item(COSName.LENGTH), COSObject)
        stream.set_data(b"q Q", None)
        data = _save(doc)
    finally:
        doc.close()
    m = re.search(rb"4 0 obj\n<<\n/Length (\d+)\n", data)
    assert m is not None
    assert int(m.group(1)) == 3
