"""Ported from pdfbox/src/test/java/org/apache/pdfbox/pdmodel/interactive/
annotation/PDCircleAnnotationTest.java (PDFBox 3.0.x)."""

from pypdfbox.cos import COSName
from pypdfbox.pdmodel import PDDocument, PDRectangle
from pypdfbox.pdmodel.interactive.annotation import (
    PDAnnotationCircle,
    PDBorderEffectDictionary,
)


def test_create_default_circle_annotation() -> None:
    annotation = PDAnnotationCircle()
    assert annotation.get_cos_object().get_item(COSName.TYPE) == COSName.get_pdf_name("Annot")  # type: ignore[attr-defined]
    assert (
        annotation.get_cos_object().get_name(COSName.SUBTYPE)  # type: ignore[attr-defined]
        == PDAnnotationCircle.SUB_TYPE
    )


def test_create_huge_cloudy_circle() -> None:
    """Port of ``createHugeCloudyCircle`` (PDFBOX-6386): a cloudy circle that
    would need about 100,000 curls gets a plain border."""
    with PDDocument() as document:
        border_effect = PDBorderEffectDictionary()
        border_effect.set_style(PDBorderEffectDictionary.STYLE_CLOUDY)
        border_effect.set_intensity(1)
        annotation = PDAnnotationCircle()
        annotation.set_rectangle(PDRectangle(0, 0, 300000, 300000))
        annotation.set_border_effect(border_effect)

        annotation.construct_appearances(document)

        length = annotation.get_normal_appearance_stream().get_cos_object().get_length()
        assert length < 10000, f"{length} bytes"
