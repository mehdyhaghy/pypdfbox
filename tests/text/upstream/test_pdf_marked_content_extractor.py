"""Port of ``pdfbox/src/test/java/org/apache/pdfbox/text/PDFMarkedContentExtractorTest.java``
(added on the 3.0 branch with PDFBOX-6353)."""

from __future__ import annotations

from pypdfbox import PDDocument, PDPage
from pypdfbox.cos import COSName
from pypdfbox.pdmodel.documentinterchange.markedcontent import PDMarkedContent
from pypdfbox.pdmodel.font import PDFontFactory, Standard14Fonts
from pypdfbox.pdmodel.pd_page_content_stream import PDPageContentStream
from pypdfbox.text import PDFMarkedContentExtractor
from pypdfbox.text.text_position import TextPosition


def _add_page(doc: PDDocument, text: str, close_marked_content: bool) -> None:
    page = PDPage()
    doc.add_page(page)
    cs = PDPageContentStream(doc, page)
    try:
        cs.begin_marked_content(COSName.P)
        cs.begin_text()
        cs.set_font(
            PDFontFactory.create_default_font(Standard14Fonts.FontName.HELVETICA.value), 12
        )
        cs.new_line_at_offset(100, 700)
        cs.show_text(text)
        cs.end_text()
        if close_marked_content:
            cs.end_marked_content()
    finally:
        cs.close()


def _get_text(marked_content: PDMarkedContent) -> str:
    sb: list[str] = []
    for content in marked_content.get_contents():
        if isinstance(content, TextPosition):
            sb.append(content.get_unicode())
        elif isinstance(content, PDMarkedContent):
            sb.append(_get_text(content))
    return "".join(sb)


def test_same_text_on_several_pages_with_reused_instance() -> None:
    """Text at the same position as identical text on an earlier page must
    not be suppressed as an overlapping duplicate when one extractor
    instance processes several pages."""
    doc = PDDocument()
    try:
        _add_page(doc, "Header", True)
        _add_page(doc, "Header", True)

        extractor = PDFMarkedContentExtractor()
        for page in doc.get_pages():
            extractor.process_page(page)

        marked_contents = extractor.get_marked_contents()
        assert len(marked_contents) == 2
        assert _get_text(marked_contents[0]) == "Header"
        assert _get_text(marked_contents[1]) == "Header"
    finally:
        doc.close()


def test_unclosed_marked_content_does_not_span_pages() -> None:
    """Marked content left open at the end of a page must not swallow the
    marked content of the next page when one extractor instance processes
    several pages."""
    doc = PDDocument()
    try:
        _add_page(doc, "First", False)
        _add_page(doc, "Second", True)

        extractor = PDFMarkedContentExtractor()
        for page in doc.get_pages():
            extractor.process_page(page)

        marked_contents = extractor.get_marked_contents()
        assert len(marked_contents) == 2
        assert _get_text(marked_contents[0]) == "First"
        assert _get_text(marked_contents[1]) == "Second"
    finally:
        doc.close()
