"""Port of ``PageDrawerTest.java``."""

from typing import Any

from PIL import Image, ImageDraw

from pypdfbox.cos import COSArray, COSName
from pypdfbox.pdmodel.common.pd_stream import PDStream
from pypdfbox.pdmodel.graphics.color.pd_color import PDColor
from pypdfbox.pdmodel.graphics.color.pd_pattern import PDPattern
from pypdfbox.pdmodel.graphics.image.lossless_factory import LosslessFactory
from pypdfbox.pdmodel.graphics.pattern import PDShadingPattern
from pypdfbox.pdmodel.pd_document import PDDocument
from pypdfbox.pdmodel.pd_page import PDPage
from pypdfbox.pdmodel.pd_page_content_stream import PDPageContentStream
from pypdfbox.pdmodel.pd_rectangle import PDRectangle
from pypdfbox.pdmodel.pd_resources import PDResources
from pypdfbox.rendering.pdf_renderer import PDFRenderer

_BLUE = (0, 0, 255)
_YELLOW = (255, 255, 0)
_RED = (255, 0, 0)
_WHITE = (255, 255, 255)


def test_null_shading() -> None:
    """PDFBOX-6420: a pattern without a shading paints nothing."""
    with PDDocument() as doc:
        page = PDPage()
        doc.add_page(page)
        resources = PDResources()
        page.set_resources(resources)
        pattern_name = resources.add(PDShadingPattern())
        color = PDColor([], pattern_name, PDPattern(None))
        with PDPageContentStream(doc, page) as cs:
            cs.set_non_stroking_color(color)
            cs.add_rect(100, 100, 200, 200)
            cs.fill()
            cs.set_stroking_color(color)
            cs.set_line_width(20)
            cs.move_to(100, 400)
            cs.line_to(300, 400)
            cs.stroke()
        image = PDFRenderer(doc).render_image(0).convert("RGB")
        assert image.getpixel((200, 792 - 200)) == _WHITE
        assert image.getpixel((200, 792 - 400)) == _WHITE


def test_get_scaled_image_override() -> None:
    """The downscaling of an image that is drawn much smaller than its size
    can be replaced by overriding ``PDFRenderer.get_scaled_image``."""
    calls: list[str] = []
    received_pixels: list[Any] = []

    class _Renderer(PDFRenderer):
        def get_scaled_image(
            self, pd_image: Any, image: Image.Image, width: int, height: int
        ) -> Image.Image:
            calls.append(f"{image.width}x{image.height}->{width}x{height}")
            received_pixels.append(image.getpixel((500, 500)))
            received_pixels.append(image.getpixel((50, 500)))
            return Image.new("RGB", (width, height), _RED)

    with PDDocument() as doc:
        # blue image with a thick yellow diagonal cross
        source = Image.new("RGB", (1000, 1000), _BLUE)
        draw = ImageDraw.Draw(source)
        draw.line((0, 0, 999, 999), fill=_YELLOW, width=100)
        draw.line((0, 999, 999, 0), fill=_YELLOW, width=100)
        image_object = LosslessFactory.create_from_image(doc, source)
        for _ in range(3):
            page = PDPage()
            doc.add_page(page)
            with PDPageContentStream(doc, page) as cs:
                cs.draw_image(image_object, 100, 100, 100, 50)

        # default implementation: the downscaled cross is drawn
        default_image = PDFRenderer(doc).render_image(0).convert("RGB")
        assert default_image.getpixel((150, 667)) == _YELLOW
        assert default_image.getpixel((105, 667)) == _BLUE
        assert default_image.getpixel((194, 667)) == _BLUE

        renderer = _Renderer(doc)
        for i in range(3):
            image = renderer.render_image(i).convert("RGB")
            # the image returned by the overriding method is drawn
            assert image.getpixel((150, 667)) == _RED
            # outside of the image nothing changes
            assert image.getpixel((50, 50)) == _WHITE
        assert calls == ["1000x1000->100x50"] * 3
        assert received_pixels == [_YELLOW, _BLUE] * 3


def test_uncolored_tiling_pattern_ignores_colors_and_images() -> None:
    """Only the color given with the pattern is used in its cell, and of the
    images only stencil masks are painted (PDFBOX-6409)."""
    with PDDocument() as doc:
        page = PDPage()
        doc.add_page(page)
        resources = PDResources()
        page.set_resources(resources)
        cell = PDStream(doc)
        with cell.create_output_stream() as out:
            out.write(
                b"1 0 0 rg 0 0 50 50 re f "
                b"q 50 0 0 50 50 50 cm BI /W 1 /H 1 /BPC 8 /CS /G ID \x00 EI Q"
            )
        dictionary = cell.get_cos_object()
        dictionary.set_int("PatternType", 1)
        dictionary.set_int("PaintType", 2)
        dictionary.set_int("TilingType", 1)
        dictionary.set_int("XStep", 100)
        dictionary.set_int("YStep", 100)
        dictionary.set_item("BBox", PDRectangle(0, 0, 100, 100).get_cos_array())
        resources.put(
            COSName.get_pdf_name("Pattern"), COSName.get_pdf_name("P0"), dictionary
        )
        pattern_space = COSArray()
        pattern_space.add(COSName.get_pdf_name("Pattern"))
        pattern_space.add(COSName.get_pdf_name("DeviceRGB"))
        resources.put(
            COSName.get_pdf_name("ColorSpace"),
            COSName.get_pdf_name("CS0"),
            pattern_space,
        )
        contents = PDStream(doc)
        with contents.create_output_stream() as out:
            out.write(b"/CS0 cs 0 0 1 /P0 scn 0 0 200 200 re f")
        page.set_contents(contents)
        image = PDFRenderer(doc).render_image(0).convert("RGB")
        assert image.getpixel((25, 792 - 25)) == _BLUE
        assert image.getpixel((75, 792 - 75)) == _WHITE
