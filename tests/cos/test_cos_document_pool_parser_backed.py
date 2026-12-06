"""``COSDocument.get_object_from_pool`` backs a key the xref does not list
with the parser, as upstream's ``new COSObject(key, parser)`` does: in
lenient mode dereferencing it brute-forces the object from the file."""

from pypdfbox.cos import COSDictionary, COSDocument, COSObjectKey, COSString
from pypdfbox.io import RandomAccessReadBuffer
from pypdfbox.loader import Loader
from pypdfbox.pdfparser.pdf_parser import PDFParser


def unlisted_object_pdf() -> bytes:
    """Objects 1, 2 in the xref; ``4 0 obj (hidden)`` only in the body."""
    pdf = (
        b"%PDF-1.4\n"
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
        b"4 0 obj\n(hidden)\nendobj\n"
    )
    off1 = pdf.index(b"1 0 obj")
    off2 = pdf.index(b"2 0 obj")
    xref_pos = len(pdf)
    pdf += b"xref\n0 3\n0000000000 65535 f \n%010d 00000 n \n%010d 00000 n \n" % (
        off1,
        off2,
    )
    pdf += b"trailer\n<< /Size 3 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref_pos
    return pdf


def test_unlisted_key_resolves_through_brute_force() -> None:
    doc = Loader.load_pdf(unlisted_object_pdf())
    try:
        obj = doc.get_object_from_pool(COSObjectKey(4, 0))
        assert obj.has_loader()
        value = obj.get_object()
        assert isinstance(value, COSString)
        assert value.get_string() == "hidden"
        # Upstream ``getObjectOffset`` records the recovered offset.
        assert COSObjectKey(4, 0) in doc.get_xref_table()
    finally:
        doc.close()


def test_absent_key_and_wrong_generation_resolve_to_none() -> None:
    doc = Loader.load_pdf(unlisted_object_pdf())
    try:
        assert doc.get_object_from_pool(COSObjectKey(9, 0)).get_object() is None
        assert doc.get_object_from_pool(COSObjectKey(4, 1)).get_object() is None
    finally:
        doc.close()


def test_listed_key_keeps_its_xref_loader() -> None:
    doc = Loader.load_pdf(unlisted_object_pdf())
    try:
        catalog = doc.get_object_from_pool(COSObjectKey(1, 0)).get_object()
        assert isinstance(catalog, COSDictionary)
    finally:
        doc.close()


def test_strict_parse_keeps_unlisted_key_unresolved() -> None:
    parser = PDFParser(RandomAccessReadBuffer(unlisted_object_pdf()))
    parser.set_lenient(False)
    doc = parser.parse()
    try:
        obj = doc.get_object_from_pool(COSObjectKey(4, 0))
        assert not obj.has_loader()
        assert obj.get_object() is None
    finally:
        doc.close()


def test_in_memory_document_keeps_placeholder_without_loader() -> None:
    doc = COSDocument()
    try:
        obj = doc.get_object_from_pool(COSObjectKey(7, 0))
        assert not obj.has_loader()
        assert obj.get_object() is None
    finally:
        doc.close()
