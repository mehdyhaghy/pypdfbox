"""PDFBOX-6346: each page gets exactly the article slots its beads need."""

from __future__ import annotations

from pypdfbox import PDDocument, PDPage
from pypdfbox.pdmodel.font import PDFontFactory, Standard14Fonts
from pypdfbox.pdmodel.interactive.pagenavigation import PDThreadBead
from pypdfbox.pdmodel.pd_page_content_stream import PDPageContentStream
from pypdfbox.pdmodel.pd_rectangle import PDRectangle
from pypdfbox.text import PDFTextStripper


def _page(
    doc: PDDocument, words: list[tuple[str, float, float]], beads: list[PDRectangle]
) -> PDPage:
    page = PDPage()
    font = PDFontFactory.create_default_font(Standard14Fonts.FontName.HELVETICA.value)
    cs = PDPageContentStream(doc, page)
    try:
        for text, x, y in words:
            cs.begin_text()
            cs.set_font(font, 12)
            cs.new_line_at_offset(x, y)
            cs.show_text(text)
            cs.end_text()
    finally:
        cs.close()
    if beads:
        thread_beads = []
        for rect in beads:
            bead = PDThreadBead()
            bead.set_rectangle(rect)
            thread_beads.append(bead)
        page.set_thread_beads(thread_beads)
    doc.add_page(page)
    return page


def _stripper() -> PDFTextStripper:
    stripper = PDFTextStripper()
    stripper.set_line_separator("\n")
    stripper.set_page_end("\n")
    stripper.set_article_start("[")
    stripper.set_article_end("]")
    return stripper


def test_slots_shrink_then_grow_across_pages() -> None:
    doc = PDDocument()
    try:
        two = [PDRectangle(40, 650, 240, 750), PDRectangle(340, 250, 540, 350)]
        _page(doc, [("one", 50, 700), ("two", 350, 300)], two)
        _page(doc, [("three", 50, 700)], [PDRectangle(40, 650, 240, 750)])
        _page(doc, [("four", 50, 700)], [])
        _page(doc, [("five", 50, 700), ("six", 350, 300)], two)
        assert _stripper().get_text(doc) == (
            "[][one][][two][]\n[][three][]\n[four]\n[][five][][six][]\n"
        )
    finally:
        doc.close()


def test_bead_free_page_after_bead_page_has_one_slot() -> None:
    doc = PDDocument()
    try:
        _page(doc, [("one", 50, 700)], [PDRectangle(40, 650, 240, 750)])
        _page(doc, [("two", 50, 700)], [])
        stripper = _stripper()
        assert stripper.get_text(doc) == "[][one][]\n[two]\n"
        assert len(stripper.get_characters_by_article()) == 1
    finally:
        doc.close()
