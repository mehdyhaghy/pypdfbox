"""Ported from pdfbox/src/test/java/org/apache/pdfbox/pdmodel/interactive/
annotation/PDSquareAnnotationTest.java (PDFBox 3.0.x)."""

from pypdfbox.cos import COSName
from pypdfbox.pdmodel import PDDocument, PDRectangle
from pypdfbox.pdmodel.interactive.annotation import (
    PDAnnotationSquare,
    PDBorderEffectDictionary,
)


def test_create_default_square_annotation() -> None:
    annotation = PDAnnotationSquare()
    assert annotation.get_cos_object().get_item(COSName.TYPE) == COSName.get_pdf_name("Annot")  # type: ignore[attr-defined]
    assert (
        annotation.get_cos_object().get_name(COSName.SUBTYPE)  # type: ignore[attr-defined]
        == PDAnnotationSquare.SUB_TYPE
    )


# createWithAppearance / validateAppearance: skipped — depend on
# PDBorderStyleDictionary, PDColor, PDDeviceRGB, constructAppearances,
# and the appearance-stream content-stream tokeniser, none of which ship
# in pdmodel cluster #5 lite.


def test_create_huge_cloudy_square() -> None:
    """Port of ``createHugeCloudySquare`` (PDFBOX-6386): a cloudy square that
    would need about 160,000 curls gets a plain border."""
    with PDDocument() as document:
        border_effect = PDBorderEffectDictionary()
        border_effect.set_style(PDBorderEffectDictionary.STYLE_CLOUDY)
        border_effect.set_intensity(1)
        annotation = PDAnnotationSquare()
        annotation.set_rectangle(PDRectangle(0, 0, 300000, 300000))
        annotation.set_border_effect(border_effect)

        annotation.construct_appearances(document)

        length = annotation.get_normal_appearance_stream().get_cos_object().get_length()
        assert length < 10000, f"{length} bytes"
