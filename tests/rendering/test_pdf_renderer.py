import io

import pytest
from PIL import Image

from pypdfbox.pdmodel import PDDocument, PDPage, PDRectangle
from pypdfbox.pdmodel.font import PDFontFactory
from pypdfbox.pdmodel.pd_page_content_stream import PDPageContentStream
from pypdfbox.rendering import PDFRenderer

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _make_doc(width: float = 100.0, height: float = 100.0) -> tuple[PDDocument, PDPage]:
    doc = PDDocument()
    # Replace the default Letter page with a smaller one so test renders
    # are tractable in pixel space.
    while doc.get_number_of_pages() > 0:
        doc.remove_page(0)
    page = PDPage(PDRectangle(0.0, 0.0, width, height))
    doc.add_page(page)
    return doc, page


def _is_close(actual: tuple[int, int, int], expected: tuple[int, int, int], tol: int = 8) -> bool:
    return all(abs(a - e) <= tol for a, e in zip(actual, expected, strict=True))


# ---------------------------------------------------------------------------
# basic surface
# ---------------------------------------------------------------------------


def test_empty_page_renders_white_image_of_right_size() -> None:
    doc, _ = _make_doc(120.0, 80.0)
    renderer = PDFRenderer(doc)
    img = renderer.render_image(0)  # default scale=1.0 → 1px per pt
    assert img.size == (120, 80)
    # All pixels should be white.
    assert img.getpixel((0, 0)) == (255, 255, 255)
    assert img.getpixel((60, 40)) == (255, 255, 255)
    assert img.getpixel((119, 79)) == (255, 255, 255)


def test_render_image_with_dpi_doubles_dimensions_at_144() -> None:
    doc, _ = _make_doc(50.0, 50.0)
    renderer = PDFRenderer(doc)
    img72 = renderer.render_image_with_dpi(0, dpi=72.0)
    img144 = renderer.render_image_with_dpi(0, dpi=144.0)
    assert img72.size == (50, 50)
    assert img144.size == (100, 100)


def test_filled_red_rectangle_lands_inside_bbox() -> None:
    doc, page = _make_doc(100.0, 100.0)
    with PDPageContentStream(doc, page) as cs:
        cs.set_non_stroking_color_rgb(1.0, 0.0, 0.0)
        cs.add_rect(20.0, 20.0, 60.0, 60.0)
        cs.fill()
    renderer = PDFRenderer(doc)
    img = renderer.render_image(0)
    # PDF y-axis points up; PIL y-axis points down.
    # Rect (20,20)-(80,80) in PDF maps to y∈[20,80] in PIL after flip.
    inside = img.getpixel((50, 50))
    outside = img.getpixel((5, 5))
    assert _is_close(inside, (255, 0, 0)), inside
    assert _is_close(outside, (255, 255, 255)), outside


# ---------------------------------------------------------------------------
# anti-aliasing
# ---------------------------------------------------------------------------


def test_diagonal_stroke_produces_antialiased_edge() -> None:
    """An anti-aliased diagonal stroke must show at least one mid-grey
    edge pixel. Use a non-45° slope (10,10)→(90,80) — at exactly 45°
    skia hits pixel centres dead-on and produces solid pixels (which is
    also correct, but breaks the AA-presence test); off-axis slopes
    force any conformant rasterizer to emit partial-coverage pixels."""
    doc, page = _make_doc(100.0, 100.0)
    with PDPageContentStream(doc, page) as cs:
        cs.set_stroking_color_rgb(0.0, 0.0, 0.0)
        cs.set_line_width(1.0)
        cs.move_to(10.0, 10.0)
        cs.line_to(90.0, 80.0)
        cs.stroke()
    renderer = PDFRenderer(doc)
    img = renderer.render_image(0)
    # Sample every pixel — at least one should be mid-grey (not 0 or 255).
    width, height = img.size
    mid_grey_count = 0
    for y in range(height):
        for x in range(width):
            r, g, b = img.getpixel((x, y))
            if r == g == b and 0 < r < 255:
                mid_grey_count += 1
    assert mid_grey_count > 0, "expected antialiased edge pixels but none found"


# ---------------------------------------------------------------------------
# graphics state stack
# ---------------------------------------------------------------------------


def test_q_Q_stack_isolates_fill_color() -> None:
    doc, page = _make_doc(100.0, 100.0)
    with PDPageContentStream(doc, page) as cs:
        # Outer: green rect at (10,10)-(40,40)
        cs.set_non_stroking_color_rgb(0.0, 1.0, 0.0)
        cs.add_rect(10.0, 10.0, 30.0, 30.0)
        cs.fill()
        # Push, change to blue, draw rect at (50,50)-(80,80), pop
        cs.save_graphics_state()
        cs.set_non_stroking_color_rgb(0.0, 0.0, 1.0)
        cs.add_rect(50.0, 50.0, 30.0, 30.0)
        cs.fill()
        cs.restore_graphics_state()
        # After pop, fill colour should revert to green; new rect at (10,60)
        cs.add_rect(10.0, 60.0, 20.0, 20.0)
        cs.fill()
    img = PDFRenderer(doc).render_image(0)
    # Green rect centred around (25, 75) in PIL (y = 100 - 25)
    assert _is_close(img.getpixel((25, 75)), (0, 255, 0))
    # Blue rect around (65, 35) in PIL
    assert _is_close(img.getpixel((65, 35)), (0, 0, 255))
    # Restored-green rect around (20, 30) in PIL
    assert _is_close(img.getpixel((20, 30)), (0, 255, 0))


# ---------------------------------------------------------------------------
# CTM / cm
# ---------------------------------------------------------------------------


def test_cm_translation_shifts_shape_to_new_pixel_position() -> None:
    doc, page = _make_doc(100.0, 100.0)
    with PDPageContentStream(doc, page) as cs:
        cs.set_non_stroking_color_rgb(1.0, 0.0, 0.0)
        # First rect — no transform — at (10,10)-(30,30)
        cs.add_rect(10.0, 10.0, 20.0, 20.0)
        cs.fill()
        # Push, translate by (40, 40), draw same rect (which lands at 50..70)
        cs.save_graphics_state()
        cs.transform(1, 0, 0, 1, 40, 40)
        cs.add_rect(10.0, 10.0, 20.0, 20.0)
        cs.fill()
        cs.restore_graphics_state()
    img = PDFRenderer(doc).render_image(0)
    # Original rect (10..30 in PDF, y flipped → 70..90 in PIL)
    assert _is_close(img.getpixel((20, 80)), (255, 0, 0))
    # Translated rect (50..70 in PDF, y flipped → 30..50 in PIL)
    assert _is_close(img.getpixel((60, 40)), (255, 0, 0))


# ---------------------------------------------------------------------------
# even-odd fill rule
# ---------------------------------------------------------------------------


def test_even_odd_fill_creates_hole_in_self_intersecting_path() -> None:
    """Two nested rectangles painted with f* should produce an annulus
    (hole inside)."""
    doc, page = _make_doc(100.0, 100.0)
    # PDPageContentStream doesn't expose f*/B* directly, so we craft the
    # raw operator stream and assign it as the page contents.
    page_dict = page.get_cos_object()
    from pypdfbox.cos import COSName, COSStream

    contents = COSStream()
    body = (
        b"1 0 0 rg\n"  # red fill
        b"10 10 80 80 re\n"  # outer rect
        b"30 30 40 40 re\n"  # inner rect
        b"f*\n"
    )
    contents.set_raw_data(body)
    page_dict.set_item(COSName.CONTENTS, contents)

    img = PDFRenderer(doc).render_image(0)
    # Outer ring filled red
    assert _is_close(img.getpixel((15, 50)), (255, 0, 0))
    # Inner hole white (background)
    assert _is_close(img.getpixel((50, 50)), (255, 255, 255))
    # Outside the outer rect — also white
    assert _is_close(img.getpixel((5, 5)), (255, 255, 255))


# ---------------------------------------------------------------------------
# image XObject
# ---------------------------------------------------------------------------


def test_jpeg_image_xobject_appears_in_render() -> None:
    doc, page = _make_doc(100.0, 100.0)
    # Build a tiny JPEG payload (10x10 solid red).
    src = Image.new("RGB", (10, 10), (255, 0, 0))
    buf = io.BytesIO()
    src.save(buf, format="JPEG", quality=95)
    jpeg_bytes = buf.getvalue()

    # Construct a minimal PDImageXObject around a COSStream carrying the
    # JPEG bytes with /Filter /DCTDecode.
    from pypdfbox.cos import COSName, COSStream
    from pypdfbox.pdmodel.graphics.image.pd_image_x_object import (
        PDImageXObject,
    )

    stream = COSStream()
    stream.set_item(COSName.TYPE, COSName.get_pdf_name("XObject"))
    stream.set_item(COSName.SUBTYPE, COSName.get_pdf_name("Image"))
    stream.set_item(COSName.FILTER, COSName.get_pdf_name("DCTDecode"))
    stream.set_item(COSName.get_pdf_name("Width"), _cos_int(10))
    stream.set_item(COSName.get_pdf_name("Height"), _cos_int(10))
    stream.set_item(COSName.get_pdf_name("BitsPerComponent"), _cos_int(8))
    stream.set_item(
        COSName.get_pdf_name("ColorSpace"), COSName.get_pdf_name("DeviceRGB")
    )
    stream.set_raw_data(jpeg_bytes)
    image_xobject = PDImageXObject(stream)

    # Register the image on the page and emit a Do for it.
    with PDPageContentStream(doc, page) as cs:
        # PDPageContentStream.draw_image registers + emits the Do.
        cs.draw_image(image_xobject, x=20.0, y=20.0, width=60.0, height=60.0)

    img = PDFRenderer(doc).render_image(0)
    # Centre of the pasted bbox in PIL coords (60 px wide image at PDF
    # (20,20)..(80,80) → PIL y is flipped → 20..80).
    inside = img.getpixel((50, 50))
    assert _is_close(inside, (255, 0, 0), tol=20), inside
    outside = img.getpixel((5, 5))
    assert _is_close(outside, (255, 255, 255)), outside


# ---------------------------------------------------------------------------
# bezier curves
# ---------------------------------------------------------------------------


def test_cubic_bezier_renders_filled_shape() -> None:
    """Path closed via a cubic Bezier — confirm the inside is filled."""
    doc, page = _make_doc(100.0, 100.0)
    with PDPageContentStream(doc, page) as cs:
        cs.set_non_stroking_color_rgb(0.0, 0.5, 0.0)
        # Approximate a circle by 4 cubic Beziers — but we only need one
        # closed shape, so use a teardrop: m, c, l, h, f.
        cs.move_to(50.0, 20.0)
        cs.curve_to(80.0, 20.0, 80.0, 80.0, 50.0, 80.0)
        cs.curve_to(20.0, 80.0, 20.0, 20.0, 50.0, 20.0)
        cs.close_path()
        cs.fill()
    img = PDFRenderer(doc).render_image(0)
    centre = img.getpixel((50, 50))
    assert _is_close(centre, (0, 128, 0), tol=12), centre
    # Far corner should still be white.
    assert _is_close(img.getpixel((5, 5)), (255, 255, 255))


# ---------------------------------------------------------------------------
# colour spaces — gray, cmyk
# ---------------------------------------------------------------------------


def test_gray_and_cmyk_fill_colors_render_correctly() -> None:
    doc, page = _make_doc(100.0, 100.0)
    with PDPageContentStream(doc, page) as cs:
        # Gray 0.5 → mid-grey (~127,127,127)
        cs.set_non_stroking_color_gray(0.5)
        cs.add_rect(10.0, 10.0, 30.0, 30.0)
        cs.fill()
        # CMYK pure cyan (1, 0, 0, 0) → (0, 255, 255)
        cs.set_non_stroking_color_cmyk(1.0, 0.0, 0.0, 0.0)
        cs.add_rect(50.0, 50.0, 30.0, 30.0)
        cs.fill()
    img = PDFRenderer(doc).render_image(0)
    grey_pix = img.getpixel((25, 75))  # PDF (25,25) → PIL (25, 75)
    assert _is_close(grey_pix, (127, 127, 127), tol=5), grey_pix
    cyan_pix = img.getpixel((65, 35))  # PDF (65,65) → PIL (65,35)
    assert _is_close(cyan_pix, (0, 255, 255), tol=5), cyan_pix


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _cos_int(value: int) -> object:
    from pypdfbox.cos import COSInteger

    return COSInteger.get(value)


# ---------------------------------------------------------------------------
# edge cases
# ---------------------------------------------------------------------------


def test_invalid_page_index_raises() -> None:
    doc, _ = _make_doc()
    renderer = PDFRenderer(doc)
    with pytest.raises((IndexError, KeyError)):
        renderer.render_image(99)


# ---------------------------------------------------------------------------
# text rendering — embedded TTF
# ---------------------------------------------------------------------------


def _build_test_ttf() -> bytes:
    """Synthesise a minimal TrueType font with two glyphs (A, B) drawn as
    solid 800x800-em squares. Used by the text-rendering test to confirm
    glyphs land as filled black pixels at the expected page bbox.
    """
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    fb = FontBuilder(1024, isTTF=True)
    fb.setupGlyphOrder([".notdef", "A", "B"])
    fb.setupCharacterMap({0x41: "A", 0x42: "B"})

    def square_glyph() -> object:
        pen = TTGlyphPen(None)
        pen.moveTo((100, 100))
        pen.lineTo((900, 100))
        pen.lineTo((900, 900))
        pen.lineTo((100, 900))
        pen.closePath()
        return pen.glyph()

    glyphs = {
        ".notdef": TTGlyphPen(None).glyph(),
        "A": square_glyph(),
        "B": square_glyph(),
    }
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics(
        {".notdef": (0, 0), "A": (1024, 0), "B": (1024, 0)}
    )
    fb.setupHorizontalHeader(ascent=900, descent=-100)
    fb.setupNameTable({"familyName": "Test", "styleName": "Regular"})
    fb.setupOS2(sTypoAscender=900, usWinAscent=900, usWinDescent=100)
    fb.setupPost()
    buf = io.BytesIO()
    fb.save(buf)
    return buf.getvalue()


def _build_ttf_pdfont() -> object:
    """Wrap the synthesised TTF in a PDTrueTypeFont with a /FontDescriptor
    /FontFile2 pointing at the raw bytes."""
    from pypdfbox.cos import COSDictionary, COSName, COSStream
    from pypdfbox.pdmodel.font.pd_font_descriptor import PDFontDescriptor
    from pypdfbox.pdmodel.font.pd_true_type_font import PDTrueTypeFont

    ttf_bytes = _build_test_ttf()
    font_file2 = COSStream()
    font_file2.set_raw_data(ttf_bytes)

    fd_dict = COSDictionary()
    descriptor = PDFontDescriptor(fd_dict)
    descriptor.set_font_file2(font_file2)

    font_dict = COSDictionary()
    font_dict.set_item(COSName.TYPE, COSName.get_pdf_name("Font"))
    font_dict.set_item(COSName.SUBTYPE, COSName.get_pdf_name("TrueType"))
    font_dict.set_item(
        COSName.get_pdf_name("BaseFont"), COSName.get_pdf_name("TestFont")
    )
    font_dict.set_item(
        COSName.get_pdf_name("FontDescriptor"), descriptor.get_cos_object()
    )
    # Use WinAnsi-ish encoding — A=0x41, B=0x42 are identity so the default
    # works for our two test glyphs.
    font = PDTrueTypeFont(font_dict)
    return font


def test_ttf_text_show_renders_filled_pixels() -> None:
    """Render BT … Tf … Tj 'AB' ET on a 200x100 page and confirm the
    glyph footprints land as non-white pixels in the expected bbox."""
    doc, page = _make_doc(200.0, 100.0)
    font = _build_ttf_pdfont()
    with PDPageContentStream(doc, page) as cs:
        cs.set_non_stroking_color_rgb(0.0, 0.0, 0.0)
        cs.begin_text()
        cs.set_font(font, 50.0)  # 50pt = ~50px at 72 DPI
        cs.new_line_at_offset(20.0, 30.0)
        cs.show_text("AB")
        cs.end_text()
    img = PDFRenderer(doc).render_image(0)
    assert img.size == (200, 100)
    # Count non-white pixels — synthesised TTF squares are pure black, so
    # the glyph footprint should produce a measurable count of dark pixels.
    dark_count = 0
    for y in range(img.size[1]):
        for x in range(img.size[0]):
            r, g, b = img.getpixel((x, y))
            if r < 128 and g < 128 and b < 128:
                dark_count += 1
    # Two ~40x40 squares = ~3200 ideal pixels. Allow huge margin for
    # AA softening and glyph metric variance — anything > 200 confirms
    # real rasterisation happened.
    assert dark_count > 200, f"expected glyph fill, got dark_count={dark_count}"


def test_text_without_embedded_font_program_falls_back_quietly() -> None:
    """A Tf for a Standard 14-style font (no /FontFile*) must NOT crash —
    it falls back to a placeholder rectangle and the page still completes.
    """
    from pypdfbox.cos import COSDictionary, COSName
    from pypdfbox.pdmodel.font.pd_true_type_font import PDTrueTypeFont

    doc, page = _make_doc(100.0, 100.0)
    # Build a TTF font dict with NO /FontDescriptor /FontFile2 — this
    # mimics a Standard 14 reference where no embedded program is shipped.
    font_dict = COSDictionary()
    font_dict.set_item(COSName.TYPE, COSName.get_pdf_name("Font"))
    font_dict.set_item(COSName.SUBTYPE, COSName.get_pdf_name("TrueType"))
    font_dict.set_item(
        COSName.get_pdf_name("BaseFont"), COSName.get_pdf_name("Helvetica")
    )
    font = PDTrueTypeFont(font_dict)

    with PDPageContentStream(doc, page) as cs:
        cs.set_non_stroking_color_rgb(0.0, 0.0, 0.0)
        cs.begin_text()
        cs.set_font(font, 12.0)
        cs.new_line_at_offset(10.0, 50.0)
        cs.show_text("hi")
        cs.end_text()
    # Should not raise.
    img = PDFRenderer(doc).render_image(0)
    assert img.size == (100, 100)


# ---------------------------------------------------------------------------
# Form XObject Do
# ---------------------------------------------------------------------------


def test_form_xobject_do_renders_inner_content() -> None:
    """Place a Form XObject containing a red square at PDF (10..30, 10..30)
    onto a page via Do — the square should appear at PDF (50..70, 50..70)
    after the page-level cm shifts it by (40, 40)."""
    from pypdfbox.cos import COSName, COSStream
    from pypdfbox.pdmodel.graphics.form.pd_form_x_object import PDFormXObject
    from pypdfbox.pdmodel.pd_rectangle import PDRectangle

    doc, page = _make_doc(100.0, 100.0)

    # Build a Form XObject with a red 20x20 square at (10, 10)..(30, 30).
    form_stream = COSStream()
    form_stream.set_raw_data(
        b"1 0 0 rg\n"
        b"10 10 20 20 re\n"
        b"f\n"
    )
    form = PDFormXObject(form_stream)
    form.set_b_box(PDRectangle(0.0, 0.0, 100.0, 100.0))

    # Page contents: translate by (40, 40), then Do the form.
    page_dict = page.get_cos_object()
    contents = COSStream()
    contents.set_raw_data(
        b"q\n"
        b"1 0 0 1 40 40 cm\n"
        b"/Form0 Do\n"
        b"Q\n"
    )
    page_dict.set_item(COSName.CONTENTS, contents)
    # Register the form as Form0 in the page resources. PDPage.get_resources()
    # returns a fresh-but-empty PDResources wrapper when none is attached, so
    # always attach explicitly to make sure mutations land on the page.
    from pypdfbox.pdmodel.pd_resources import PDResources

    resources = PDResources()
    page.set_resources(resources)
    resources.put(
        COSName.get_pdf_name("XObject"),
        COSName.get_pdf_name("Form0"),
        form.get_cos_object(),
    )

    img = PDFRenderer(doc).render_image(0)
    # Form-internal rect at PDF (10,10)-(30,30) shifted by (40,40)
    # → PDF (50,50)-(70,70). PIL y is flipped: (50, 30)-(70, 50).
    inside = img.getpixel((60, 40))
    outside_below = img.getpixel((10, 90))
    assert _is_close(inside, (255, 0, 0)), inside
    assert _is_close(outside_below, (255, 255, 255)), outside_below


# ---------------------------------------------------------------------------
# clip path W
# ---------------------------------------------------------------------------


def test_clip_w_restricts_subsequent_fill_to_clip_region() -> None:
    """Clip to a 20x20 box at (40,40), then fill the entire page red.
    Pixels outside the clip should remain white; pixels inside should be
    red.
    """
    from pypdfbox.cos import COSName, COSStream

    doc, page = _make_doc(100.0, 100.0)

    page_dict = page.get_cos_object()
    contents = COSStream()
    contents.set_raw_data(
        b"40 40 20 20 re\n"
        b"W n\n"  # set clip to that rect, then end-path
        b"1 0 0 rg\n"
        b"0 0 100 100 re\n"
        b"f\n"
    )
    page_dict.set_item(COSName.CONTENTS, contents)

    img = PDFRenderer(doc).render_image(0)
    # Inside clip — PDF (50, 50) → PIL (50, 50)
    assert _is_close(img.getpixel((50, 50)), (255, 0, 0)), img.getpixel((50, 50))
    # Outside clip — top-left, bottom-right
    assert _is_close(img.getpixel((10, 10)), (255, 255, 255)), img.getpixel((10, 10))
    assert _is_close(img.getpixel((80, 80)), (255, 255, 255)), img.getpixel((80, 80))


# ---------------------------------------------------------------------------
# inline image BI / ID / EI
# ---------------------------------------------------------------------------


def test_inline_image_renders_pixels() -> None:
    """A 4x4 raw DeviceRGB inline image scaled into a 40x40 area should
    render the expected solid-red pixels.
    """
    from pypdfbox.cos import COSName, COSStream

    doc, page = _make_doc(100.0, 100.0)

    # 4x4 solid red raster, 8 bpc DeviceRGB.
    pixels = bytes([255, 0, 0]) * (4 * 4)
    page_dict = page.get_cos_object()
    contents = COSStream()
    body = (
        b"q\n"
        b"40 0 0 40 30 30 cm\n"
        b"BI\n"
        b"/W 4\n"
        b"/H 4\n"
        b"/CS /RGB\n"
        b"/BPC 8\n"
        b"ID\n"
        + pixels
        + b"\nEI\n"
        b"Q\n"
    )
    contents.set_raw_data(body)
    page_dict.set_item(COSName.CONTENTS, contents)

    img = PDFRenderer(doc).render_image(0)
    # Image bbox is PDF (30, 30)-(70, 70) → PIL (30, 30)-(70, 70).
    inside = img.getpixel((50, 50))
    outside = img.getpixel((5, 5))
    assert _is_close(inside, (255, 0, 0), tol=20), inside
    assert _is_close(outside, (255, 255, 255)), outside


# ---------------------------------------------------------------------------
# text rendering — embedded Type1 (PFB) and Type1C (CFF) fonts
# ---------------------------------------------------------------------------


def _build_type1c_cff_bytes() -> bytes:
    """Build a tiny in-memory CFF font set with one glyph 'A' drawn as
    a 700x700 unit square at the origin. The bytes returned are exactly
    what a PDF ``/FontFile3 /Subtype /Type1C`` stream carries.
    """
    import io as _io

    from fontTools.fontBuilder import FontBuilder
    from fontTools.misc.psCharStrings import T2CharString
    from fontTools.ttLib import TTFont

    fb = FontBuilder(1000, isTTF=False)
    fb.setupGlyphOrder([".notdef", "A"])
    fb.setupCharacterMap({0x41: "A"})

    def _cs(program: list) -> T2CharString:
        s = T2CharString()
        s.program = program
        return s

    char_strings = {
        ".notdef": _cs([0, "endchar"]),
        # 800-wide square glyph: hmoveto to (0,0); rect outline 700x700.
        "A": _cs(
            [
                800,
                0,
                "hmoveto",
                700,
                "vlineto",
                700,
                "hlineto",
                -700,
                "vlineto",
                "endchar",
            ]
        ),
    }
    fb.setupCFF(
        psName="TestType1C",
        fontInfo={"FullName": "Test Type1C"},
        charStringsDict=char_strings,
        privateDict={},
    )
    fb.setupHorizontalMetrics({".notdef": (0, 0), "A": (800, 0)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupOS2(
        sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200
    )
    fb.setupNameTable({"familyName": "Test", "styleName": "Regular"})
    fb.setupPost()
    buf = _io.BytesIO()
    fb.font.save(buf)
    re_open = TTFont(_io.BytesIO(buf.getvalue()))
    return bytes(re_open.getTableData("CFF "))


def _build_type1_program_with_square_a():
    """Hand-roll a minimal :class:`Type1Font` whose glyph 'A' draws a
    700x700-unit square at the origin. Mirrors the test helper from
    ``test_type1_cff_glyph.py`` — no PFB encoding required."""
    from pypdfbox.fontbox.type1.type1_font import Type1Font

    program = Type1Font()

    class _StubCharString:
        def __init__(self, width: float, commands: list) -> None:
            self.width = width
            self._commands = commands

        def draw(self, pen) -> None:  # pen protocol
            for cmd in self._commands:
                if cmd[0] == "moveTo":
                    pen.moveTo(cmd[1])
                elif cmd[0] == "lineTo":
                    pen.lineTo(cmd[1])
                elif cmd[0] == "closePath":
                    pen.closePath()

    program._charstrings = {
        ".notdef": _StubCharString(0.0, []),
        "A": _StubCharString(
            800.0,
            [
                ("moveTo", (0.0, 0.0)),
                ("lineTo", (700.0, 0.0)),
                ("lineTo", (700.0, 700.0)),
                ("lineTo", (0.0, 700.0)),
                ("closePath",),
            ],
        ),
    }
    program._font_matrix = [0.001, 0.0, 0.0, 0.001, 0.0, 0.0]
    program._units_per_em = 1000
    return program


def _count_dark_pixels(img) -> int:
    dark = 0
    for y in range(img.size[1]):
        for x in range(img.size[0]):
            r, g, b = img.getpixel((x, y))
            if r < 128 and g < 128 and b < 128:
                dark += 1
    return dark


def test_type1c_cff_text_show_renders_filled_pixels() -> None:
    """Embed a synthetic CFF (Type1C) font on /FontFile3 /Subtype /Type1C
    and render an 'A'. The 700x700-unit square glyph must produce a
    measurable footprint of dark pixels."""
    from pypdfbox.cos import COSDictionary, COSName, COSStream
    from pypdfbox.pdmodel.font.pd_font_descriptor import PDFontDescriptor
    from pypdfbox.pdmodel.font.pd_type1c_font import PDType1CFont

    doc, page = _make_doc(200.0, 100.0)

    cff_bytes = _build_type1c_cff_bytes()
    font_file3 = COSStream()
    font_file3.set_raw_data(cff_bytes)
    font_file3.set_name(COSName.SUBTYPE, "Type1C")

    fd_dict = COSDictionary()
    descriptor = PDFontDescriptor(fd_dict)
    descriptor.set_font_file3(font_file3)

    font_dict = COSDictionary()
    font_dict.set_item(COSName.TYPE, COSName.get_pdf_name("Font"))
    font_dict.set_item(COSName.SUBTYPE, COSName.get_pdf_name("Type1"))
    font_dict.set_item(
        COSName.get_pdf_name("BaseFont"), COSName.get_pdf_name("MyEmbeddedType1C")
    )
    font_dict.set_item(
        COSName.get_pdf_name("Encoding"),
        COSName.get_pdf_name("WinAnsiEncoding"),
    )
    font_dict.set_item(
        COSName.get_pdf_name("FontDescriptor"), descriptor.get_cos_object()
    )
    font = PDType1CFont(font_dict)

    with PDPageContentStream(doc, page) as cs:
        cs.set_non_stroking_color_rgb(0.0, 0.0, 0.0)
        cs.begin_text()
        cs.set_font(font, 50.0)
        cs.new_line_at_offset(20.0, 30.0)
        cs.show_text("A")
        cs.end_text()
    img = PDFRenderer(doc).render_image(0)
    assert img.size == (200, 100)
    dark = _count_dark_pixels(img)
    assert dark > 200, f"expected CFF glyph fill, got dark_count={dark}"


def test_type1_pfb_text_show_renders_filled_pixels() -> None:
    """Type1 (PFB) glyph rendering. PFB byte synthesis is non-trivial,
    so the embedded program is injected via ``set_font_program`` and the
    PD font is wired into the renderer's font cache by patching
    ``_resolve_font``."""
    from pypdfbox.cos import COSDictionary, COSName
    from pypdfbox.pdmodel.font.pd_type1_font import PDType1Font

    doc, page = _make_doc(200.0, 100.0)

    font_dict = COSDictionary()
    font_dict.set_item(COSName.TYPE, COSName.get_pdf_name("Font"))
    font_dict.set_item(COSName.SUBTYPE, COSName.get_pdf_name("Type1"))
    font_dict.set_item(
        COSName.get_pdf_name("BaseFont"), COSName.get_pdf_name("MyEmbeddedType1")
    )
    font_dict.set_item(
        COSName.get_pdf_name("Encoding"),
        COSName.get_pdf_name("WinAnsiEncoding"),
    )
    font = PDType1Font(font_dict)
    font.set_font_program(_build_type1_program_with_square_a())

    with PDPageContentStream(doc, page) as cs:
        cs.set_non_stroking_color_rgb(0.0, 0.0, 0.0)
        cs.begin_text()
        cs.set_font(font, 50.0)
        cs.new_line_at_offset(20.0, 30.0)
        cs.show_text("A")
        cs.end_text()

    # Patch the renderer's font resolver so the synthesised Type1 font
    # (with its injected program) is used instead of a fresh PDFontFactory
    # round-trip from the bare /Font dict.
    renderer = PDFRenderer(doc)
    original_resolve = renderer._resolve_font

    def _resolve(font_name):
        result = original_resolve(font_name)
        if isinstance(result, PDType1Font):
            result.set_font_program(font._get_type1_font())
        return result

    renderer._resolve_font = _resolve  # type: ignore[method-assign]
    img = renderer.render_image(0)
    assert img.size == (200, 100)
    dark = _count_dark_pixels(img)
    assert dark > 200, f"expected Type1 glyph fill, got dark_count={dark}"


def test_standard14_no_embedded_program_renders_without_warning(
    caplog,
) -> None:
    """A Type1 font naming a Standard 14 family with a Liberation
    substitute (Helvetica / Times-Roman / Courier and their variants)
    must render without emitting the placeholder-rectangle debug log —
    the bundled Liberation TTF supplies real glyph outlines.

    Wave 1303 replaced the placeholder branch for Helvetica with full
    Liberation substitution; Wave 1305 then added DejaVu Sans for the
    two symbolic Standard 14 names (Symbol / ZapfDingbats). All 14 names
    now resolve to a bundled substitute, so the placeholder debug log
    no longer fires for any Standard 14 reference.
    """
    import logging

    from pypdfbox.cos import COSDictionary, COSName
    from pypdfbox.pdmodel.font.pd_type1_font import PDType1Font

    doc, page = _make_doc(200.0, 100.0)
    font_dict = COSDictionary()
    font_dict.set_item(COSName.TYPE, COSName.get_pdf_name("Font"))
    font_dict.set_item(COSName.SUBTYPE, COSName.get_pdf_name("Type1"))
    font_dict.set_item(
        COSName.get_pdf_name("BaseFont"), COSName.get_pdf_name("Helvetica")
    )
    font = PDType1Font(font_dict)

    with PDPageContentStream(doc, page) as cs:
        cs.set_non_stroking_color_rgb(0.0, 0.0, 0.0)
        cs.begin_text()
        cs.set_font(font, 12.0)
        cs.new_line_at_offset(10.0, 50.0)
        cs.show_text("hello")
        cs.end_text()

    caplog.set_level(logging.DEBUG, logger="pypdfbox.rendering.pdf_renderer")
    img = PDFRenderer(doc).render_image(0)
    assert img.size == (200, 100)  # didn't crash
    # Liberation substitution kicks in — no placeholder log for Helvetica.
    standard14_msgs = [
        r
        for r in caplog.records
        if "Standard 14" in r.getMessage() and "Helvetica" in r.getMessage()
    ]
    assert standard14_msgs == [], (
        "Helvetica should resolve through the bundled Liberation TTF, "
        f"not the placeholder log path: {[r.getMessage() for r in standard14_msgs]}"
    )


def test_standard14_symbol_renders_through_dejavu_substitute(
    caplog,
) -> None:
    """Wave 1305 — Symbol now resolves through the bundled DejaVu Sans
    substitute (Bitstream Vera derivative; DejaVu changes in public
    domain). Rendering must complete without emitting the placeholder-
    rectangle debug log for the Symbol family.
    """
    import logging

    from pypdfbox.cos import COSDictionary, COSName
    from pypdfbox.pdmodel.font.pd_type1_font import PDType1Font

    doc, page = _make_doc(200.0, 100.0)
    font_dict = COSDictionary()
    font_dict.set_item(COSName.TYPE, COSName.get_pdf_name("Font"))
    font_dict.set_item(COSName.SUBTYPE, COSName.get_pdf_name("Type1"))
    font_dict.set_item(
        COSName.get_pdf_name("BaseFont"), COSName.get_pdf_name("Symbol")
    )
    font = PDType1Font(font_dict)

    with PDPageContentStream(doc, page) as cs:
        cs.set_non_stroking_color_rgb(0.0, 0.0, 0.0)
        cs.begin_text()
        cs.set_font(font, 12.0)
        cs.new_line_at_offset(10.0, 50.0)
        cs.show_text("abc")  # Symbol's SymbolEncoding maps these to Greek
        cs.end_text()

    caplog.set_level(logging.DEBUG, logger="pypdfbox.rendering.pdf_renderer")
    img = PDFRenderer(doc).render_image(0)
    assert img.size == (200, 100)
    # DejaVu Sans substitution kicks in — no placeholder log for Symbol.
    standard14_msgs = [
        r
        for r in caplog.records
        if "Standard 14" in r.getMessage() and "Symbol" in r.getMessage()
    ]
    assert standard14_msgs == [], (
        "Symbol should resolve through the bundled DejaVu Sans TTF, "
        f"not the placeholder log path: {[r.getMessage() for r in standard14_msgs]}"
    )


def test_text_matrix_overflow_does_not_stop_the_page() -> None:
    """PDFBOX-6434: later content is still painted."""
    doc, page = _make_doc()
    try:
        with PDPageContentStream(doc, page) as cs:
            cs.begin_text()
            cs.set_font(PDFontFactory.create_default_font(), 12)
            cs.append_raw_commands("3e38 0 0 3e38 0 0 Tm ")
            cs.show_text("ABC")
            cs.end_text()
            cs.set_non_stroking_color(0.0, 0.0, 1.0)
            cs.add_rect(20, 20, 40, 40)
            cs.fill()
        image = PDFRenderer(doc).render_image(0).convert("RGB")
        assert image.getpixel((40, 60)) == (0, 0, 255)
    finally:
        doc.close()
