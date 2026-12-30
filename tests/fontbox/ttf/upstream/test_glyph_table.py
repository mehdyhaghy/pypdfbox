"""Port of upstream ``GlyphTableTest`` from
``fontbox/src/test/java/org/apache/fontbox/ttf/GlyphTableTest.java``
(PDFBOX-6398: a font whose glyph data is damaged must be rejected while it is
loaded, so that a fallback font can be used instead)."""

import pytest

from pypdfbox.fontbox.ttf.ttf_parser import TTFParser
from pypdfbox.io.random_access_read_buffer import RandomAccessReadBuffer
from tests.fontbox.ttf._composite_font import create_triangle_font


def test_intact_font() -> None:
    font = TTFParser(True).parse(RandomAccessReadBuffer(create_triangle_font(False, 2)))
    try:
        table = font.get_glyph_table()
        assert table is not None
        glyph = table.get_glyph(1)
        assert glyph is not None
        assert glyph.get_path()
    finally:
        font.close()


@pytest.mark.parametrize("empty_glyphs", [0, 2])
def test_damaged_last_glyph(empty_glyphs: int) -> None:
    """The empty glyphs at the end are skipped, the last glyph with an outline
    is read."""
    data = create_triangle_font(True, empty_glyphs)
    with pytest.raises(OSError, match="The glyph table is damaged, glyph 2 can't be read"):
        TTFParser(True).parse(RandomAccessReadBuffer(data))
