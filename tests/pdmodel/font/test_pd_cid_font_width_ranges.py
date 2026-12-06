"""``/W`` ranges stay unexpanded for width lookups (PDFBOX-6319)."""

from pypdfbox.cos import COSArray, COSFloat, COSInteger
from pypdfbox.pdmodel.font.pd_cid_font_type2 import PDCIDFontType2


def _font(*items) -> PDCIDFontType2:
    font = PDCIDFontType2()
    w = COSArray()
    for item in items:
        if isinstance(item, list):
            inner = COSArray()
            for v in item:
                inner.add(COSInteger.get(v))
            w.add(inner)
        elif isinstance(item, float):
            w.add(COSFloat(item))
        else:
            w.add(COSInteger.get(item))
    font.set_w(w)
    return font


def test_single_width_wins_over_covering_range() -> None:
    # Upstream consults the individual widths first, whatever their order
    # in /W relative to the range.
    font = _font(0, 10, 500, 5, [700])
    assert font.get_glyph_width(5) == 700
    assert font.get_glyph_width(6) == 500
    assert font.get_widths()[5] == 700


def test_first_matching_range_wins() -> None:
    font = _font(0, 10, 500, 5, 20, 900)
    assert font.get_glyph_width(5) == 500
    assert font.get_glyph_width(15) == 900
    assert font.get_widths()[5] == 500


def test_huge_range_is_looked_up_but_left_out_of_the_view() -> None:
    font = _font(0, 2**31 - 1, 600, 3, [100])
    assert font.get_glyph_width(10**9) == 600
    assert font.has_glyph(10**9, None)
    assert font.get_widths() == {3: 100.0}


def test_average_counts_each_cid_of_a_range() -> None:
    font = _font(0, 3, 400, 10, [800])
    # (4 * 400 + 800) / 5
    assert font.get_average_font_width() == 480


def test_set_w_drops_old_ranges() -> None:
    font = _font(0, 10, 500)
    assert font.get_glyph_width(4) == 500
    font.set_w(None)
    assert font.get_glyph_width(4) == font.get_default_width()
    font = _font(0, 10, 500)
    font.clear_widths_cache()
    assert font.get_glyph_width(4) == 500
