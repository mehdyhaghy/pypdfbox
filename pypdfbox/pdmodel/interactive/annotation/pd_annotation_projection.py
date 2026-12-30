from typing import TYPE_CHECKING

from pypdfbox.cos import COSDictionary

from .pd_annotation_markup import PDAnnotationMarkup

if TYPE_CHECKING:
    from pypdfbox.pdmodel.pd_document import PDDocument

    from .handlers.pd_appearance_handler import PDAppearanceHandler


class PDAnnotationProjection(PDAnnotationMarkup):
    """
    Projection annotation (``/Subtype /Projection``), valid only in PDF 2.0.
    Mirrors
    ``org.apache.pdfbox.pdmodel.interactive.annotation.PDAnnotationProjection``.
    """

    SUB_TYPE: str = "Projection"

    def __init__(self, annotation_dict: COSDictionary | None = None) -> None:
        super().__init__(annotation_dict)
        self._custom_appearance_handler: PDAppearanceHandler | None = None
        if annotation_dict is None:
            self._set_subtype(self.SUB_TYPE)

    # ---------- appearance construction ----------

    def set_custom_appearance_handler(
        self, appearance_handler: PDAppearanceHandler | None
    ) -> None:
        """Set a custom appearance handler for generating the appearance
        streams of the annotation. ``None`` restores the default handler."""
        self._custom_appearance_handler = appearance_handler

    def construct_appearances(self, document: PDDocument | None = None) -> None:
        """Generate the projection annotation appearances. The default handler
        writes nothing, as upstream."""
        if self._custom_appearance_handler is not None:
            self._custom_appearance_handler.generate_appearance_streams()
            return
        from .handlers.pd_projection_appearance_handler import PDProjectionAppearanceHandler

        PDProjectionAppearanceHandler(self, document).generate_appearance_streams()


__all__ = ["PDAnnotationProjection"]
