"""Ported from ``PDCIDFontWidthsTest.java`` (PDFBOX-6319): a
``c_first c_last w`` range in ``/W`` is not expanded per CID."""

from pypdfbox.cos import (
    COSArray,
    COSDictionary,
    COSFloat,
    COSInteger,
    COSName,
    COSString,
)
from pypdfbox.pdmodel.font.pd_type0_font import PDType0Font


def _type0_font(*w) -> PDType0Font:
    system_info = COSDictionary()
    system_info.set_string(COSName.get_pdf_name("Registry"), "Adobe")
    system_info.set_string(COSName.get_pdf_name("Ordering"), "Identity")
    system_info.set_int(COSName.get_pdf_name("Supplement"), 0)
    cid_font = COSDictionary()
    cid_font.set_item(COSName.TYPE, COSName.get_pdf_name("Font"))
    cid_font.set_item(COSName.SUBTYPE, COSName.get_pdf_name("CIDFontType2"))
    cid_font.set_name(COSName.get_pdf_name("BaseFont"), "Test")
    cid_font.set_item(COSName.get_pdf_name("CIDSystemInfo"), system_info)
    cid_font.set_int(COSName.get_pdf_name("DW"), 1000)
    widths = COSArray()
    for item in w:
        widths.add(item)
    cid_font.set_item(COSName.get_pdf_name("W"), widths)
    descendants = COSArray()
    descendants.add(cid_font)
    font = COSDictionary()
    font.set_item(COSName.TYPE, COSName.get_pdf_name("Font"))
    font.set_item(COSName.SUBTYPE, COSName.get_pdf_name("Type0"))
    font.set_name(COSName.get_pdf_name("BaseFont"), "Test")
    font.set_item(COSName.get_pdf_name("Encoding"), COSName.get_pdf_name("Identity-H"))
    font.set_item(COSName.get_pdf_name("DescendantFonts"), descendants)
    return PDType0Font(font)


def test_range_up_to_integer_max_value_is_not_expanded() -> None:
    font = _type0_font(COSInteger.get(0), COSInteger.get(2**31 - 1), COSInteger.get(500))
    assert font.get_width(0x4E00) == 500
    assert font.has_explicit_width(0xFFFF)
    assert font.get_average_font_width() == 500


def test_reversed_range_is_ignored() -> None:
    font = _type0_font(
        COSInteger.get(5), COSInteger.get(1), COSFloat(250.0), COSString("x")
    )
    assert font.get_width(3) == 1000
    assert not font.has_explicit_width(3)
