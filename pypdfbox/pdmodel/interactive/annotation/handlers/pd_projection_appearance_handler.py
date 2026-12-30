from typing import TYPE_CHECKING

from .pd_abstract_appearance_handler import PDAbstractAppearanceHandler

if TYPE_CHECKING:
    from ....pd_document import PDDocument
    from ..pd_annotation import PDAnnotation


class PDProjectionAppearanceHandler(PDAbstractAppearanceHandler):
    """Appearance handler for a projection annotation. Mirrors
    ``org.apache.pdfbox.pdmodel.interactive.annotation.handlers.PDProjectionAppearanceHandler``,
    whose three ``generate*Appearance`` methods are not implemented and write
    nothing.
    """

    def __init__(
        self,
        annotation: PDAnnotation,
        document: PDDocument | None = None,
    ) -> None:
        super().__init__(annotation, document)

    def generate_normal_appearance(self) -> None:
        return None

    def generate_rollover_appearance(self) -> None:
        return None

    def generate_down_appearance(self) -> None:
        return None


__all__ = ["PDProjectionAppearanceHandler"]
