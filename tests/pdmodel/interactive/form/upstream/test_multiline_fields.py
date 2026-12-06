"""Upstream port of ``MultilineFieldsTest``.

Source: ``pdfbox/src/test/java/org/apache/pdfbox/pdmodel/interactive/form/MultilineFieldsTest.java``
(PDFBox 3.0.x).

The ``fillFields`` test is rendering-comparison driven and the same
non-fatal note as :doc:`test_alignment` applies. ``testMultilineAuto``
(PDFBOX-3812) and ``testMultilineBreak`` (PDFBOX-3835) compare
``/AP``-stream font sizes and line counts — those are deterministic
and translate cleanly to pypdfbox.
"""

import pathlib

from pypdfbox.cos import COSName, COSNumber, COSString
from pypdfbox.pdfparser import PDFStreamParser
from pypdfbox.pdmodel import PDDocument
from pypdfbox.pdmodel.interactive.form.pd_field import PDField

_FIXTURE_DIR = (
    pathlib.Path(__file__).resolve().parent.parent.parent.parent.parent
    / "fixtures"
    / "pdmodel"
    / "interactive"
    / "form"
)
_TEST_VALUE = (
    "Lorem ipsum dolor sit amet, consetetur sadipscing elitr, "
    "sed diam nonumy eirmod tempor invidunt ut labore et dolore "
    "magna aliquyam"
)


def _font_size_from_appearance(field: PDField) -> float:
    """Mirror upstream ``getFontSizeFromAppearanceStream``: walk the
    widget's normal-appearance stream and return the size operand of the
    first ``Tf`` operator.

    Upstream tightens the match to ``/Helv``; pypdfbox's appearance
    generator emits the alias the resources dict registers (``/F0`` for
    a fresh Helvetica resource), so the wider match keeps parity with
    the regenerated stream.
    """
    from pypdfbox.pdfparser.pdf_stream_parser import Operator

    widget = field.get_widgets()[0]
    ap = widget.get_normal_appearance_stream()
    if ap is None:
        return 0.0
    parser = PDFStreamParser.from_content_stream(ap)
    tokens = parser.parse()
    for i, tok in enumerate(tokens):
        if (
            isinstance(tok, Operator)
            and tok.get_name() == "Tf"
            and i >= 2
            and isinstance(tokens[i - 2], COSName)
            and isinstance(tokens[i - 1], COSNumber)
        ):
            return float(tokens[i - 1].float_value())
    return 0.0


def _text_lines_from_appearance(field: PDField) -> list[str]:
    """Mirror upstream ``getTextLinesFromAppearanceStream``: collect
    every COSString token from the widget's normal-appearance stream."""
    widget = field.get_widgets()[0]
    ap = widget.get_normal_appearance_stream()
    if ap is None:
        return []
    parser = PDFStreamParser.from_content_stream(ap)
    tokens = parser.parse()
    return [t.get_string() for t in tokens if isinstance(t, COSString)]


def test_fill_fields() -> None:
    """Upstream: ``fillFields``."""
    with PDDocument.load(_FIXTURE_DIR / "MultilineFields.pdf") as doc:
        acro_form = doc.get_document_catalog().get_acro_form()
        for name in (
            "AlignLeft",
            "AlignMiddle",
            "AlignRight",
            "AlignLeft-Border_Small",
            "AlignMiddle-Border_Small",
            "AlignRight-Border_Small",
            "AlignLeft-Border_Medium",
            "AlignMiddle-Border_Medium",
            "AlignRight-Border_Medium",
            "AlignLeft-Border_Wide",
            "AlignMiddle-Border_Wide",
            "AlignRight-Border_Wide",
        ):
            field = acro_form.get_field(name)
            field.set_value(_TEST_VALUE)
            assert field.get_value() == _TEST_VALUE


def test_multiline_auto() -> None:
    """Upstream: ``testMultilineAuto`` (PDFBOX-3812, PDFBOX-6345).

    Asserts that re-setting the value preserves the font size on each
    of the four field shapes (fixed-size multiline / single-line /
    auto-scaled multiline / auto-scaled single-line). The fixed-size
    variants must match to within 0.001; auto-scale single-line is
    upstream-tolerated to 0.025 because picking the auto size involves
    measuring the new value.
    """
    with PDDocument.load(_FIXTURE_DIR / "PDFBOX3812-acrobat-multiline-auto.pdf") as doc:
        acro_form = doc.get_document_catalog().get_acro_form()

        field_multiline = acro_form.get_field("Multiline")
        font_size_multiline = _font_size_from_appearance(field_multiline)

        field_singleline = acro_form.get_field("Singleline")
        font_size_singleline = _font_size_from_appearance(field_singleline)

        field_multi_auto = acro_form.get_field("MultilineAutoscale")
        font_size_multi_auto = _font_size_from_appearance(field_multi_auto)

        field_single_auto = acro_form.get_field("SinglelineAutoscale")
        font_size_single_auto = _font_size_from_appearance(field_single_auto)

        field_multiline.set_value("Multiline - Fixed", regenerate_appearance=True)
        field_singleline.set_value("Singleline - Fixed", regenerate_appearance=True)
        field_multi_auto.set_value("Multiline - auto", regenerate_appearance=True)
        field_single_auto.set_value("Singleline - auto", regenerate_appearance=True)

        assert (
            abs(_font_size_from_appearance(field_multiline) - font_size_multiline)
            < 0.001
        )
        assert (
            abs(_font_size_from_appearance(field_singleline) - font_size_singleline)
            < 0.001
        )
        assert (
            abs(_font_size_from_appearance(field_multi_auto) - font_size_multi_auto)
            < 0.001
        )
        assert (
            abs(_font_size_from_appearance(field_single_auto) - font_size_single_auto)
            < 0.025
        )

        # PDFBOX-6345: a manual approach shows that this specific text should
        # be able to be wrapped at size 12, but it calculated 11 before the
        # change.
        field_multi_auto.set_value(
            "Lorem ipsum dolor sit amet, consetetur sadipscing elitr, "
            "sed diam nonumy eirmod tempor invidunt ut labore et dolore magna aliquyam erat, sed "
            "diam voluptua. At vero eos et accusam et justo duo dolores et ea rebum. "
            "Stet clita kasd "
            "gubergren, no sea takimata sanctus est Lorem ipsum dolor sit amet."
            "Stet clita kasd gubergren, no sea takimata sanctus est Lorem ipsum dolor sit amet. "
            "Lorem ipsum dol",
            regenerate_appearance=True,
        )
        assert (
            abs(_font_size_from_appearance(field_multi_auto) - font_size_multi_auto)
            < 0.001
        )
        # Upstream's rendering comparison against a reference PNG is skipped:
        # rendering differs between Java2D and pypdfbox's rasterizer.


def test_multiline_break() -> None:
    """Upstream: ``testMultilineBreak`` (PDFBOX-3835).

    Asserts that the line count and per-line character count of the
    regenerated appearance match the original Acrobat-saved wrap
    exactly. Wave 1375 restored the strict parity assertion after the
    wrap engine was upgraded to use real per-glyph widths plus the
    PDFBOX-5049 / PDFBOX-6082 force-split fallback for words wider than
    the rect.
    """
    with PDDocument.load(_FIXTURE_DIR / "PDFBOX-3835-input-acrobat-wrap.pdf") as doc:
        acro_form = doc.get_document_catalog().get_acro_form()

        field_input = acro_form.get_field("filled")
        field_value = field_input.get_value()
        assert field_value

        acrobat_lines = _text_lines_from_appearance(field_input)

        # Re-set the same value to force regeneration.
        field_input.set_value(field_value, regenerate_appearance=True)
        pdfbox_lines = _text_lines_from_appearance(field_input)

        assert len(pdfbox_lines) == len(acrobat_lines), (
            "Number of lines generated by pypdfbox shall match Acrobat: "
            f"acrobat={acrobat_lines!r} pypdfbox={pdfbox_lines!r}"
        )
        for i, (acrobat_line, pdfbox_line) in enumerate(
            zip(acrobat_lines, pdfbox_lines, strict=False)
        ):
            assert len(pdfbox_line) == len(acrobat_line), (
                f"Line {i}: number of characters generated by pypdfbox "
                f"shall match Acrobat: acrobat={acrobat_line!r} "
                f"pypdfbox={pdfbox_line!r}"
            )
