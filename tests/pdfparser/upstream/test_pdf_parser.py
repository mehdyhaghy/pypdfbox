"""
Ported from
pdfbox/src/test/java/org/apache/pdfbox/pdfparser/TestPDFParser.java
(Apache PDFBox 3.0.x).

The upstream suite drives ``Loader.loadPDF`` on a large set of corner-case
PDFs that live under a ``target/pdfs`` directory and are downloaded as part
of the upstream Maven build (PDFBOX-3208, PDFBOX-3783, PDFBOX-3947, etc.).
These fixtures aren't shipped with pypdfbox, so the corresponding tests are
explicitly skipped here; the small set whose fixtures live under
``pdfbox/src/test/resources`` (the package-local ``MissingCatalog.pdf``) is
ported in full.
"""

import io
import pathlib
import zlib

import pytest

from pypdfbox.cos.cos_object_key import COSObjectKey
from pypdfbox.loader import Loader
from pypdfbox.pdfparser import cos_parser as cos_parser_module
from pypdfbox.pdfparser import pdf_parser as pdf_parser_module
from pypdfbox.pdfwriter.compress import CompressParameters
from pypdfbox.pdmodel.encryption.access_permission import AccessPermission
from pypdfbox.pdmodel.encryption.standard_protection_policy import StandardProtectionPolicy
from pypdfbox.pdmodel.font.pd_type1_font import PDType1Font
from pypdfbox.pdmodel.font.standard14_fonts import Standard14Fonts
from pypdfbox.pdmodel.pd_document import PDDocument
from pypdfbox.pdmodel.pd_page import PDPage
from pypdfbox.pdmodel.pd_page_content_stream import PDPageContentStream
from pypdfbox.text.pdf_text_stripper import PDFTextStripper

_FIXTURES = pathlib.Path(__file__).parent.parent.parent / "fixtures" / "pdfparser"


def test_pdf_parser_missing_catalog() -> None:
    """PDFBOX-3060: parser should rebuild a trailer for a file with a
    missing ``/Catalog`` entry and load without raising.
    """
    doc = Loader.load_pdf(_FIXTURES / "MissingCatalog.pdf")
    try:
        # No exception is the upstream success criterion.
        assert doc is not None
    finally:
        doc.close()


# The remaining upstream tests (testPDFBox3208, testPDFBox3940, testPDFBox3783,
# testPDFBox3785, testPDFBox3947, testPDFBox3948, testPDFBox3949, testPDFBox3950,
# testPDFBox3951, testPDFBox3964, testPDFBox3977, testParseGenko, testPDFBox4338,
# testPDFBox4339, testPDFBox4153, testPDFBox4490, testPDFBox5025) all consume
# fixtures from upstream's ``target/pdfs`` directory that pypdfbox does not
# ship. They are intentionally skipped — porting them requires bundling those
# corpora, which is out of scope.
pytestmark_external_corpus = pytest.mark.skip(
    reason="upstream target/pdfs corpus not bundled with pypdfbox"
)


@pytestmark_external_corpus
def test_pdfbox_3208() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-3208 — /Info recovery during trailer rebuild."""


@pytestmark_external_corpus
def test_pdfbox_3940() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-3940 — /Info recovery for file without modification date."""


@pytestmark_external_corpus
def test_pdfbox_3783() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-3783 — parse file with trailing trash after %%EOF."""


@pytestmark_external_corpus
def test_pdfbox_3785() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-3785 / PDFBOX-3957 — truncated multi-revision file page count."""


@pytestmark_external_corpus
def test_pdfbox_3947() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-3947 — broken object stream."""


@pytestmark_external_corpus
def test_pdfbox_3948() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-3948 — object stream with unexpected newlines."""


@pytestmark_external_corpus
def test_pdfbox_3949() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-3949 — incomplete object stream."""


@pytestmark_external_corpus
def test_pdfbox_3950() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-3950 — truncated file with missing pages, rendering."""


@pytestmark_external_corpus
def test_pdfbox_3951() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-3951 — truncated file page count."""


@pytestmark_external_corpus
def test_pdfbox_3964() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-3964 — broken file page count."""


@pytestmark_external_corpus
def test_pdfbox_3977() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-3977 — /Info recovery via brute force."""


@pytestmark_external_corpus
def test_parse_genko() -> None:  # pragma: no cover - external corpus fixture
    """genko_oc_shiryo1.pdf regression."""


@pytestmark_external_corpus
def test_pdfbox_4338() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-4338 — ArrayIndexOutOfBoundsException regression."""


@pytestmark_external_corpus
def test_pdfbox_4339() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-4339 — NullPointerException regression."""


@pytestmark_external_corpus
def test_pdfbox_4153() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-4153 — outline parsing regression."""


@pytestmark_external_corpus
def test_pdfbox_4490() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-4490 — page count regression."""


@pytestmark_external_corpus
def test_pdfbox_5025() -> None:  # pragma: no cover - external corpus fixture
    """PDFBOX-5025 — ``74191endobj`` regression."""


def _write_xref_entry(xref: bytearray, entry_type: int, field2: int, field3: int) -> None:
    xref.append(entry_type)
    xref += (field2 & 0xFFFFFFFF).to_bytes(4, "big")
    xref += (field3 & 0xFFFF).to_bytes(2, "big")


def _create_object_stream_pdf(missing_objects: int) -> bytes:
    """Port of upstream ``createObjectStreamPDF``: object stream 1 holds the
    catalog 2, the pages 3 and a 100000-byte string 4; the xref stream 5
    marks ``missing_objects`` further objects as members of stream 1."""
    objects = [
        "<< /Type /Catalog /Pages 3 0 R >>",
        "<< /Type /Pages /Kids [] /Count 0 >>",
        "(" + "a" * 100000 + ")",
    ]
    header = ""
    body = ""
    for i, obj in enumerate(objects):
        header += f"{i + 2} {len(body)} "
        body += obj + "\n"
    compressed = zlib.compress((header + body).encode("ascii"))

    pdf = bytearray(b"%PDF-1.5\n")
    object_stream_offset = len(pdf)
    pdf += (
        f"1 0 obj\n<< /Type /ObjStm /N {len(objects)} /First {len(header)}"
        f" /Filter /FlateDecode /Length {len(compressed)} >>\nstream\n"
    ).encode("ascii")
    pdf += compressed
    pdf += b"\nendstream\nendobj\n"

    xref_offset = len(pdf)
    size = 6 + missing_objects
    xref = bytearray()
    _write_xref_entry(xref, 0, 0, 0xFFFF)
    _write_xref_entry(xref, 1, object_stream_offset, 0)
    for i in range(len(objects)):
        _write_xref_entry(xref, 2, 1, i)
    _write_xref_entry(xref, 1, xref_offset, 0)
    for _ in range(missing_objects):
        _write_xref_entry(xref, 2, 1, 0)
    pdf += (
        f"5 0 obj\n<< /Type /XRef /Size {size} /W [1 4 2] /Root 2 0 R"
        f" /Length {len(xref)} >>\nstream\n"
    ).encode("ascii")
    pdf += xref
    pdf += f"\nendstream\nendobj\nstartxref\n{xref_offset}\n%%EOF\n".encode(
        "ascii"
    )
    return bytes(pdf)


def test_objects_missing_in_object_stream(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Translation of upstream ``testObjectsMissingInObjectStream``
    (PDFBOX-6388). Upstream bounds the bytes allocated while 1000 objects
    the object stream does not hold are looked up; here the object stream
    reads are counted instead: the stream is read once."""
    reads = [0]
    original = pdf_parser_module._read_object_stream_offsets

    def counting(*args):  # type: ignore[no-untyped-def]
        reads[0] += 1
        return original(*args)

    monkeypatch.setattr(pdf_parser_module, "_read_object_stream_offsets", counting)
    missing_objects = 1000
    with PDDocument.load(_create_object_stream_pdf(missing_objects)) as doc:
        assert doc.get_number_of_pages() == 0
        cos_document = doc.get_document()
        for i in range(6, 6 + missing_objects):
            assert cos_document.get_object_from_pool(COSObjectKey(i, 0)).get_object() is None
    assert reads[0] == 1


def _create_broken_prev_chain_pdf(sections: int, comment_length: int) -> bytes:
    """Port of upstream ``createBrokenPrevChainPDF``: a comment of
    ``comment_length`` bytes and a chain of ``sections`` xref tables whose
    /Prev offsets point one byte behind the start of the previous table."""
    pdf = bytearray(b"%PDF-1.4\n%" + b"a" * comment_length + b"\n")
    catalog = len(pdf)
    pdf += b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
    pages = len(pdf)
    pdf += b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
    previous = len(pdf)
    pdf += (
        f"xref\n0 3\n0000000000 65535 f\r\n{catalog:010d} 00000 n\r\n"
        f"{pages:010d} 00000 n\r\ntrailer\n<< /Size 3 /Root 1 0 R >>\n"
    ).encode("ascii")
    for _ in range(1, sections):
        offset = len(pdf)
        pdf += (
            "xref\n0 1\n0000000000 65535 f\r\ntrailer\n<< /Size 3 /Root 1 0 R"
            f" /Prev {previous + 1} >>\n"
        ).encode("ascii")
        previous = offset
    pdf += f"startxref\n{previous}\n%%EOF\n".encode("ascii")
    return bytes(pdf)


def test_broken_prev_chain(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Translation of upstream ``testBrokenPrevChain`` (PDFBOX-6390).
    Upstream bounds the bytes read from the source; here the brute-force
    searches for xref tables and streams are counted instead: the file is
    searched once, not once per broken /Prev offset."""
    cls = cos_parser_module.COSParser
    searches = {"tables": 0, "streams": 0}
    tables = cls.bf_search_for_xref_tables
    streams = cls.bf_search_for_xref_streams

    def counting_tables(self):  # type: ignore[no-untyped-def]
        searches["tables"] += 1
        return tables(self)

    def counting_streams(self):  # type: ignore[no-untyped-def]
        searches["streams"] += 1
        return streams(self)

    monkeypatch.setattr(cls, "bf_search_for_xref_tables", counting_tables)
    monkeypatch.setattr(cls, "bf_search_for_xref_streams", counting_streams)
    with PDDocument.load(_create_broken_prev_chain_pdf(1000, 100000)) as doc:
        assert doc.get_number_of_pages() == 0
    assert searches == {"tables": 1, "streams": 1}


def _create_encrypted_pdf(
    key_length: int, with_info: bool, compression: CompressParameters
) -> bytes:
    with PDDocument() as doc:
        if with_info:
            doc.get_document_information().set_title("Secret title")
        page = PDPage()
        doc.add_page(page)
        with PDPageContentStream(doc, page) as cs:
            cs.begin_text()
            cs.set_font(PDType1Font(Standard14Fonts.FontName.HELVETICA), 12)
            cs.new_line_at_offset(100, 700)
            cs.show_text("Secret text")
            cs.end_text()
        policy = StandardProtectionPolicy("owner", "user", AccessPermission())
        policy.set_encryption_key_length(key_length)
        doc.protect(policy)
        out = io.BytesIO()
        doc.save(out, compression)
        return out.getvalue()


@pytest.mark.parametrize("password", ["user", "owner"])
@pytest.mark.parametrize("with_info", [False, True], ids=["no-info", "info"])
@pytest.mark.parametrize("key_length", [128, 256])
def test_rebuild_trailer_of_encrypted_document(
    key_length: int, with_info: bool, password: str
) -> None:
    """PDFBOX-6396: an encrypted document whose startxref is missing is still
    decrypted after the trailer was rebuilt, also without the optional /Info."""
    pdf = _create_encrypted_pdf(key_length, with_info, CompressParameters.NO_COMPRESSION)
    assert b"trailer" in pdf
    assert (b"/Info" in pdf) is with_info
    broken = pdf.replace(b"startxref", b"startxxef")
    with PDDocument.load(broken, password) as doc:
        assert doc.is_encrypted()
        assert PDFTextStripper().get_text(doc).strip() == "Secret text"
        if with_info:
            assert doc.get_document_information().get_title() == "Secret title"


@pytest.mark.parametrize("key_length", [128, 256])
def test_rebuild_trailer_of_encrypted_document_with_xref_stream(key_length: int) -> None:
    """PDFBOX-6396: the trailer is rebuilt from the xref stream dictionary."""
    pdf = _create_encrypted_pdf(key_length, True, CompressParameters.DEFAULT_COMPRESSION)
    assert b"/XRef" in pdf
    assert b"trailer" not in pdf
    broken = pdf.replace(b"startxref", b"startxxef")
    with PDDocument.load(broken, "user") as doc:
        assert doc.is_encrypted()
        assert PDFTextStripper().get_text(doc).strip() == "Secret text"
        assert doc.get_document_information().get_title() == "Secret title"


def _create_prev_loop_pdf() -> bytes:
    """A PDF with an incremental update which replaces the catalog, the pages,
    the page and its content with objects of generation 1. The /Prev entry of
    the first trailer points to the second xref table, so that the two
    revisions point to each other."""
    placeholder = b"PREV------"
    pdf = bytearray(b"%PDF-1.4\n")
    xref_offsets = [0, 0]
    for generation, text in enumerate((b"Old text", b"New text")):
        g = generation
        content = b"BT /F1 12 Tf 100 700 Td (%b) Tj ET" % text
        bodies = [
            b"<< /Type /Catalog /Pages 2 %d R >>" % g,
            b"<< /Type /Pages /Kids [3 %d R] /Count 1 >>" % g,
            b"<< /Type /Page /Parent 2 %d R /MediaBox [0 0 612 792] /Contents 4 %d R"
            b" /Resources << /Font << /F1 5 0 R >> >> >>" % (g, g),
            b"<< /Length %d >>\nstream\n%b\nendstream" % (len(content), content),
        ]
        if generation == 0:
            bodies.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        offsets = []
        for number, body in enumerate(bodies, 1):
            offsets.append(len(pdf))
            pdf += b"%d %d obj\n%b\nendobj\n" % (number, g, body)
        xref_offsets[generation] = len(pdf)
        pdf += b"xref\n0 6\n0000000000 65535 f\r\n" if generation == 0 else b"xref\n1 4\n"
        for offset in offsets:
            pdf += b"%010d %05d n\r\n" % (offset, g)
        prev = placeholder if generation == 0 else b"%d" % xref_offsets[0]
        pdf += b"trailer\n<< /Size 6 /Root 1 %d R /Prev %b >>\nstartxref\n%d\n%%%%EOF\n" % (
            g,
            prev,
            xref_offsets[generation],
        )
    # leading zeros keep the offsets of the second revision unchanged
    return bytes(pdf).replace(placeholder, b"%010d" % xref_offsets[1])


@pytest.mark.parametrize("startxref", [b"startxref", b"startxxef"], ids=["loop", "lost"])
def test_rebuild_trailer_uses_newest_trailer_without_info(startxref: bytes) -> None:
    pdf = _create_prev_loop_pdf().replace(b"startxref", startxref)
    assert b"/Info" not in pdf
    with PDDocument.load(pdf) as doc:
        assert PDFTextStripper().get_text(doc).strip() == "New text"
