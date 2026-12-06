"""Legacy text-engine subclass used by ``PDFTextStripper``.

Mirrors ``org.apache.pdfbox.text.LegacyPDFStreamEngine`` (PDFBox 3.0,
``pdfbox/src/main/java/org/apache/pdfbox/text/LegacyPDFStreamEngine.java``).

Upstream marks this class package-private and explicitly states
"DO NOT USE THIS CODE UNLESS YOU ARE WORKING WITH PDFTextStripper. THIS
CODE IS DELIBERATELY INCORRECT". The class exists solely to preserve a
heuristic ``showGlyph`` implementation that ``PDFTextStripper`` historically
depends on.

In pypdfbox, the same heuristics live inside :class:`PDFTextStripper`'s
own ``show_glyph``/``compute_font_height`` to avoid a tangle of mixin
state. This module exposes ``LegacyPDFStreamEngine`` as a thin
``PDFTextStripper`` alias so user code that subclasses
``LegacyPDFStreamEngine`` keeps compiling.
"""

from typing import TYPE_CHECKING, Any, cast

from pypdfbox.contentstream.pdf_stream_engine import PDFStreamEngine

if TYPE_CHECKING:
    from pypdfbox.pdmodel import PDPage
    from pypdfbox.pdmodel.font import PDFont
    from pypdfbox.pdmodel.pd_rectangle import PDRectangle
    from pypdfbox.util.matrix import Matrix


class LegacyPDFStreamEngine(PDFStreamEngine):
    """Legacy heuristics retained for ``PDFTextStripper`` parity.

    The full glyph-positioning logic is hosted in
    :class:`pypdfbox.text.pdf_text_stripper.PDFTextStripper`; the methods
    below mirror upstream's hook surface (``show_glyph``,
    ``compute_font_height``, ``process_text_position``) so that user
    subclasses can intercept the same lifecycle events.
    """

    def __init__(self) -> None:
        super().__init__()
        self._page_rotation: int = 0
        self._page_size: PDRectangle | None = None
        self._translate_matrix: Matrix | None = None
        self._font_height_map: dict[int, float] = {}

    def process_page(self, page: PDPage) -> None:
        """Reset rotation/cropbox bookkeeping and delegate to upstream."""
        self._page_rotation = page.get_rotation()
        self._page_size = page_size = page.get_crop_box()
        llx = page_size.get_lower_left_x()
        lly = page_size.get_lower_left_y()
        if llx == 0 and lly == 0:
            self._translate_matrix = None
        else:
            from pypdfbox.util.matrix import Matrix

            self._translate_matrix = Matrix.get_translate_instance(-llx, -lly)
        super().process_page(page)

    def show_glyph(
        self, text_rendering_matrix: Any, font: Any, code: int, displacement: Any
    ) -> None:
        """Subclasses override to receive glyph events; default is a no-op."""
        return

    def compute_font_height(self, font: PDFont) -> float:
        """Heuristic font height. Mirrors upstream's ``computeFontHeight``."""
        bbox = cast("PDRectangle", font.get_bounding_box())
        if bbox.get_lower_left_y() < -32768:
            bbox.set_lower_left_y(-(bbox.get_lower_left_y() + 65536))
        glyph_height = bbox.get_height() / 2
        font_descriptor = font.get_font_descriptor()
        if font_descriptor is not None:
            cap_height = font_descriptor.get_cap_height()
            if cap_height != 0 and (cap_height < glyph_height or glyph_height == 0):
                glyph_height = cap_height
            ascent = font_descriptor.get_ascent()
            descent = font_descriptor.get_descent()
            if (
                cap_height > ascent
                and ascent > 0
                and descent < 0
                and ((ascent - descent) / 2 < glyph_height or glyph_height == 0)
            ):
                glyph_height = (ascent - descent) / 2
        from pypdfbox.pdmodel.font.pd_type3_font import PDType3Font  # local import

        if isinstance(font, PDType3Font):
            height: float
            # Upstream ``getFontMatrix().transformPoint(0, glyphHeight).y``;
            # pypdfbox returns the matrix as ``[a, b, c, d, e, f]``, so the
            # y of (0, h) is ``d * h + f``.
            fm = font.get_font_matrix()
            height = fm[3] * glyph_height + fm[5]
            return height
        return glyph_height / 1000

    def process_text_position(self, text: Any) -> None:
        """Hook called per glyph; subclasses override to consume."""
        return


__all__ = ["LegacyPDFStreamEngine"]
