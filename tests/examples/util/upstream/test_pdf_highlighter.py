"""Port of ``examples/src/test/java/org/apache/pdfbox/examples/util/TestPDFHighlighter.java``
(added on the 3.0 branch with PDFBOX-6363)."""

from __future__ import annotations

import io
import re
import time

from pypdfbox.examples.util.pdf_highlighter import PDFHighlighter
from pypdfbox.pdmodel.font import PDFontFactory, Standard14Fonts
from pypdfbox.pdmodel.pd_document import PDDocument
from pypdfbox.pdmodel.pd_page import PDPage
from pypdfbox.pdmodel.pd_page_content_stream import PDPageContentStream

TEXT = "Hello C++ abc a.c aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa!"


def _highlight(*words: str) -> str:
    xml = io.StringIO()
    doc = PDDocument()
    try:
        page = PDPage()
        doc.add_page(page)
        cs = PDPageContentStream(doc, page)
        try:
            cs.begin_text()
            cs.set_font(
                PDFontFactory.create_default_font(Standard14Fonts.FontName.HELVETICA.value), 10
            )
            cs.new_line_at_offset(20, 700)
            cs.show_text(TEXT)
            cs.end_text()
        finally:
            cs.close()
        PDFHighlighter().generate_xml_highlight(doc, list(words), xml)
    finally:
        doc.close()
    found = [
        f"{m.group(1)}:{m.group(2)}"
        for m in re.finditer(r"<loc pg=0 pos=(\d+) len=(\d+)>", xml.getvalue())
    ]
    return "[" + ", ".join(found) + "]"


def test_search_words_are_literal() -> None:
    """PDFBOX-6363: search words must be matched literally, not interpreted
    as regular expressions."""
    # regex metacharacters must not raise re.error
    assert _highlight("C++") == "[6:3]"
    assert _highlight("[abc") == "[]"
    assert _highlight("++") == "[7:2]"
    assert _highlight("*c") == "[]"
    # "." must only match a literal dot, not any character
    assert _highlight("a.c") == "[14:3]"
    # matching is still case-insensitive
    assert _highlight("hELLO") == "[0:5]"
    assert _highlight("hello", "c++") == "[0:5, 6:3]"


def test_no_catastrophic_backtracking() -> None:
    """PDFBOX-6363: a search word with nested quantifiers must not cause
    catastrophic backtracking."""
    # upstream: assertTimeoutPreemptively(Duration.ofSeconds(10), ...)
    start = time.monotonic()
    assert _highlight("((a+)+)+z") == "[]"
    assert time.monotonic() - start < 10
