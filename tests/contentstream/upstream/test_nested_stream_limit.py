"""Tests ported from upstream PDFBox 3.0
``pdfbox/src/test/java/org/apache/pdfbox/contentstream/NestedStreamLimitTest.java``
(PDFBOX-6361, 3.0 branch, unreleased 3.0.9).

Streams that call other streams several times multiply the work with each
level, although the nesting depth is limited. Without a limit for the work,
these documents don't finish. Upstream runs each test with a 60 second
``@Timeout``; pytest has no built-in timeout, so the tests simply have to
finish.
"""

from pypdfbox.cos import COSArray, COSDictionary, COSFloat, COSInteger, COSName
from pypdfbox.pdmodel import PDDocument, PDPage, PDRectangle, PDResources
from pypdfbox.pdmodel.common.pd_stream import PDStream
from pypdfbox.pdmodel.graphics.form.pd_form_x_object import PDFormXObject
from pypdfbox.rendering import PDFRenderer
from pypdfbox.text import PDFTextStripper

DEPTH = 20
FAN_OUT = "AAAA"


def _create_padding(count: int) -> str:
    return "1 w " * count


# Cheap operators in each nested stream, so that the limit is reached after a
# few thousand glyphs or forms, and not only after millions of them, which
# takes long on slow machines.
PADDING = _create_padding(200)


def _create_array(*values: float) -> COSArray:
    array = COSArray()
    for value in values:
        array.add(COSFloat(value))
    return array


def _create_stream(doc: PDDocument, content: str) -> PDStream:
    stream = PDStream(doc)
    with stream.create_output_stream() as os:
        os.write(content.encode("ascii"))
    return stream


def _create_type3_font(doc: PDDocument, next_font: COSDictionary | None) -> COSDictionary:
    """Creates a Type 3 font with the glyph "A". The glyph shows four "A" of
    the given font, or fills a rectangle if there is none."""
    font = COSDictionary()
    font.set_item(COSName.TYPE, COSName.FONT)
    font.set_item(COSName.SUBTYPE, COSName.get_pdf_name("Type3"))
    font.set_item(
        COSName.get_pdf_name("FontMatrix"), _create_array(0.001, 0, 0, 0.001, 0, 0)
    )
    font.set_item(COSName.get_pdf_name("FontBBox"), _create_array(0, 0, 1000, 1000))
    font.set_int(COSName.get_pdf_name("FirstChar"), ord("A"))
    font.set_int(COSName.get_pdf_name("LastChar"), ord("A"))
    font.set_item(COSName.get_pdf_name("Widths"), _create_array(1000))

    differences = COSArray()
    differences.add(COSInteger.get(ord("A")))
    differences.add(COSName.get_pdf_name("A"))
    encoding = COSDictionary()
    encoding.set_item(COSName.get_pdf_name("Differences"), differences)
    font.set_item(COSName.get_pdf_name("Encoding"), encoding)

    glyph = (
        "0 0 1000 1000 re f"
        if next_font is None
        else "BT /N 1000 Tf (" + FAN_OUT + ") Tj ET"
    )
    char_procs = COSDictionary()
    char_procs.set_item(
        COSName.get_pdf_name("A"),
        _create_stream(doc, "1000 0 0 0 1000 1000 d1 " + PADDING + glyph).get_cos_object(),
    )
    font.set_item(COSName.get_pdf_name("CharProcs"), char_procs)

    if next_font is not None:
        fonts = COSDictionary()
        fonts.set_item(COSName.get_pdf_name("N"), next_font)
        resources = COSDictionary()
        resources.set_item(COSName.FONT, fonts)
        font.set_item(COSName.RESOURCES, resources)
    return font


def test_type3_glyph_fan_out() -> None:
    """Port of ``testType3GlyphFanOut``: each glyph of a Type 3 font shows
    four glyphs of the next Type 3 font."""
    with PDDocument() as doc:
        page = PDPage()
        doc.add_page(page)
        font: COSDictionary | None = None
        for _ in range(DEPTH - 1, -1, -1):
            font = _create_type3_font(doc, font)
        fonts = COSDictionary()
        fonts.set_item(COSName.get_pdf_name("F0"), font)
        resources = COSDictionary()
        resources.set_item(COSName.FONT, fonts)
        page.set_resources(PDResources(resources))
        page.set_contents(_create_stream(doc, "BT /F0 12 Tf (A) Tj ET"))

        assert PDFRenderer(doc).render_image_with_dpi(0, 10) is not None


def test_form_fan_out() -> None:
    """Port of ``testFormFanOut``: each form XObject draws the next form
    XObject four times."""
    with PDDocument() as doc:
        page = PDPage()
        doc.add_page(page)
        form: PDFormXObject | None = None
        for _ in range(DEPTH - 1, -1, -1):
            content = "0 0 1 1 re f" if form is None else "/N Do /N Do /N Do /N Do"
            outer = PDFormXObject(_create_stream(doc, PADDING + content))
            outer.set_b_box(PDRectangle(10, 10))
            if form is not None:
                form_resources = PDResources()
                form_resources.put(COSName.get_pdf_name("N"), form)
                outer.set_resources(form_resources)
            form = outer
        resources = PDResources()
        resources.put(COSName.get_pdf_name("X0"), form)
        page.set_resources(resources)
        page.set_contents(_create_stream(doc, "/X0 Do"))

        assert PDFTextStripper().get_text(doc) is not None
