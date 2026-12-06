"""Splitting resets the imported resource keys (``reset_imported_object_keys``)
to ``0 0 R``, like upstream. Fonts behind those references must still resolve
to their own objects, in the split part and in the source document."""

from __future__ import annotations

from pathlib import Path

from pypdfbox.multipdf import Splitter
from pypdfbox.pdmodel import PDDocument
from pypdfbox.text import PDFTextStripper

_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "multipdf"
    / "PDFBOX-5809-509329.pdf"
)


def _font_names(doc: PDDocument) -> list[str]:
    resources = doc.get_page(0).get_resources()
    return [resources.get_font(n).get_name() for n in resources.get_font_names()]


def test_split_keeps_distinct_fonts_and_text() -> None:
    source = PDDocument.load(_FIXTURE)
    try:
        before = _font_names(source)
        assert len(set(before)) == len(before)
        splitter = Splitter()
        splitter.set_split_at_page(2)
        parts = splitter.split(source)
        try:
            assert _font_names(parts[0]) == before
            assert _font_names(source) == before
            stripper = PDFTextStripper()
            stripper.set_start_page(1)
            stripper.set_end_page(1)
            text = stripper.get_text(parts[0])
            assert "Implications \n• An embryonic" in text
        finally:
            for part in parts:
                part.close()
    finally:
        source.close()
