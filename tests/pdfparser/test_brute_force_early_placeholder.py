"""Brute-force recovery of object-stream members referenced before the xref
was read.

The parser reads the first object of the file (the linearization probe)
before it parses the cross-reference. When that object is the catalog, its
``/Pages 2 0 R`` puts a placeholder for object 2 in the pool. If the xref
offsets then fail the lenient check, the table is replaced by the
brute-force object offsets, which hold no entry for object-stream members.
Upstream backs every pooled ``COSObject`` with the parser, so the member is
still found through ``bfSearchForObjStreams``. The early placeholder must be
backed the same way; at 1a5a79b8 it was not, ``/Pages`` resolved to null and
text extraction returned an empty string where PDFBox 3.0.8 returns the
page text (archive oracle ``test_filter_shape_oracle.py``).
"""

from __future__ import annotations

from pathlib import Path

from pypdfbox.cos import COSDictionary, COSName, COSStream
from pypdfbox.pdmodel import PDDocument, PDPage
from pypdfbox.text.pdf_text_stripper import PDFTextStripper

_CONTENT = (
    b"BT /F1 12 Tf 100 700 Td (Hello PDF Filter Test) Tj ET\n"
    + b"% padding "
    + (b"P" * 64)
    + b"\n"
)


def _build(tmp_path: Path) -> bytes:
    path = tmp_path / "bare.pdf"
    doc = PDDocument()
    try:
        page = PDPage()
        doc.add_page(page)
        stream = COSStream()
        with stream.create_output_stream(filters=COSName.FLATE_DECODE) as sink:
            sink.write(_CONTENT)
        page.set_contents(stream)
        doc.save(path)
    finally:
        doc.close()
    return path.read_bytes()


def _shifted(tmp_path: Path) -> Path:
    """Wrap the content stream's ``/Filter`` in a one-element array. The two
    extra bytes shift every later object, so the xref offsets fail the
    lenient check and the table is rebuilt by brute force."""
    data = _build(tmp_path)
    # The fixture relies on the default save layout: catalog first, page
    # tree inside an object stream, xref stream.
    assert data.index(b"/Type /Catalog") < data.index(b"/Type /ObjStm")
    patched = data.replace(b"/Filter /FlateDecode", b"/Filter [/FlateDecode]", 1)
    assert patched != data
    out = tmp_path / "array_filter.pdf"
    out.write_bytes(patched)
    return out


def test_catalog_pages_resolves_after_brute_force_rebuild(tmp_path: Path) -> None:
    with PDDocument.load(_shifted(tmp_path)) as doc:
        catalog = doc.get_document_catalog().get_cos_object()
        pages = catalog.get_dictionary_object(COSName.PAGES)
        assert isinstance(pages, COSDictionary)
        assert doc.get_number_of_pages() == 1
        page = doc.get_page(0)
        assert page.get_cos_object().get_dictionary_object(COSName.CONTENTS) is not None
        assert page.get_contents() == _CONTENT


def test_text_extraction_after_brute_force_rebuild(tmp_path: Path) -> None:
    with PDDocument.load(_shifted(tmp_path)) as doc:
        text = PDFTextStripper().get_text(doc)
    assert text.strip() == "Hello PDF Filter Test"
