"""Colour-byte quantisation matches Java, not Python's half-to-even round.

Expected bytes were checked against the PDFBox 3.0.8 jar (``pdfbox-app
render`` at 72 DPI):

* fill / stroke colours go through ``java.awt.Color(float, float, float)``,
  ``(int) (v * 255 + 0.5)`` in single precision, so ``0.7`` gives 179
  (``0.7f * 255f`` is exactly ``178.5`` in float);
* shading colours go through ``ShadingContext.convertToRGB``,
  ``(int) (v * 255)`` (truncation), so ``0.5`` gives 127 and ``0.25`` 63;
* the image transfer function (``PageDrawer.applyTransferFunction``) also
  truncates: ``(int) (f.eval(x) * 255)``.
"""

from __future__ import annotations

import pytest

from pypdfbox.cos import COSArray, COSDictionary, COSFloat, COSInteger, COSName
from pypdfbox.pdmodel.common.function import PDFunction
from pypdfbox.rendering.pdf_renderer import (
    PDFRenderer,
    _clamp_byte,
    _java_round,
    _rgb_bytes,
    _trunc_byte,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0.3, 77),
        (0.7, 179),
        (0.1, 26),
        (0.9, 230),
        (0.15, 38),
        (0.5, 128),
        (0.0, 0),
        (1.0, 255),
        (-0.2, 0),
        (1.5, 255),
    ],
)
def test_clamp_byte_matches_java_color_float_constructor(
    value: float, expected: int
) -> None:
    assert _clamp_byte(value) == expected


def test_rgb_bytes_jar_fill_sample() -> None:
    # ``0.3 0.7 0.15 rg`` renders as (77, 179, 38) in the jar.
    assert _rgb_bytes(0.3, 0.7, 0.15) == (77, 179, 38)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0.5, 127), (0.25, 63), (1.0, 255), (0.0, 0), (-1.0, 0), (2.0, 255)],
)
def test_trunc_byte_matches_shading_convert_to_rgb(
    value: float, expected: int
) -> None:
    assert _trunc_byte(value) == expected


def test_shading_function_output_truncates() -> None:
    assert PDFRenderer._function_output_to_rgb([0.5], "DeviceGray") == (127, 127, 127)
    assert PDFRenderer._function_output_to_rgb([0.25, 0.0, 0.0], "DeviceRGB") == (
        63,
        0,
        0,
    )


def test_java_round_is_half_up() -> None:
    assert _java_round(76.5) == 77
    assert _java_round(127.5) == 128
    assert _java_round(178.5) == 179
    assert _java_round(0.4999) == 0


def test_image_transfer_function_truncates_like_jar() -> None:
    # Type 2 function with N=1.7 on an 8-bit gray ramp; values from the jar.
    fn_dict = COSDictionary()
    fn_dict.set_item(COSName.get_pdf_name("FunctionType"), COSInteger.get(2))
    domain = COSArray()
    domain.add(COSInteger.get(0))
    domain.add(COSInteger.get(1))
    fn_dict.set_item(COSName.get_pdf_name("Domain"), domain)
    c0 = COSArray()
    c0.add(COSInteger.get(0))
    c1 = COSArray()
    c1.add(COSInteger.get(1))
    fn_dict.set_item(COSName.get_pdf_name("C0"), c0)
    fn_dict.set_item(COSName.get_pdf_name("C1"), c1)
    fn_dict.set_item(COSName.get_pdf_name("N"), COSFloat(1.7))
    fn = PDFunction.create(fn_dict)
    jar = {7: 0, 13: 1, 17: 2, 21: 3, 100: 51, 128: 79, 200: 168, 254: 253, 255: 255}
    for value, expected in jar.items():
        assert PDFRenderer._apply_transfer_to_byte(value, fn, 0) == expected
