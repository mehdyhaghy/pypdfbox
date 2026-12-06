"""Port of upstream ``CompositeGlyphLimitTest`` from
``fontbox/src/test/java/org/apache/fontbox/ttf/CompositeGlyphLimitTest.java``
(PDFBOX-6367: parse each component glyph once per composite glyph and limit
the composite depth)."""

from pypdfbox.fontbox.ttf.glyph_data import GlyphData
from pypdfbox.fontbox.ttf.ttf_parser import TTFParser
from pypdfbox.io.random_access_read_buffer import RandomAccessReadBuffer
from tests.fontbox.ttf._composite_font import create_font


def _get_top_glyph(font_data: bytes, depth: int) -> GlyphData | None:
    font = TTFParser(True).parse(RandomAccessReadBuffer(font_data))
    try:
        table = font.get_glyph_table()
        assert table is not None
        return table.get_glyph(depth + 1)
    finally:
        font.close()


def test_repeated_components() -> None:
    """Each composite glyph references the next one four times, 15 levels
    deep, which results in 4^15 glyph parses if the components are parsed
    again for each reference."""
    depth = 15
    glyph = _get_top_glyph(create_font(depth, 4, depth), depth)
    assert glyph is not None
    description = glyph.get_description()
    assert description.is_composite()
    # upstream: ((GlyfCompositeDescript) description).getComponentCount();
    # the fontTools-backed description exposes the decoded glyph instead
    assert len(description._glyph.components) == 4


def test_deep_composite_chain() -> None:
    """A chain of composite glyphs that is much deeper than any real font
    needs, with a maximum depth in the maxp table that allows it."""
    depth = 20000
    glyph = _get_top_glyph(create_font(depth, 1, 0xFFFF), depth)
    assert glyph is not None
    assert glyph.get_description().is_composite()
