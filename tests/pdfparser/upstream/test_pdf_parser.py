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

import pathlib
import zlib

import pytest

from pypdfbox.cos.cos_object_key import COSObjectKey
from pypdfbox.loader import Loader
from pypdfbox.pdfparser import cos_parser as cos_parser_module
from pypdfbox.pdfparser import pdf_parser as pdf_parser_module
from pypdfbox.pdmodel.pd_document import PDDocument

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
