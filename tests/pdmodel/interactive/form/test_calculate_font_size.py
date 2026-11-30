"""Auto font size for a ``/DA`` size of 0: port of upstream
``AppearanceGeneratorHelper.calculateFontSize`` (3.0 branch, PDFBOX-6345).

Expected sizes were checked against PDFBox 3.0.8. For multiline fields 3.0.8
still subtracts the content rect's lower-left x from its width a second time
(fixed in PDFBOX-6345); the tests note where that matters.
"""

import re

import pytest

from pypdfbox.cos import COSArray, COSDictionary, COSFloat, COSInteger, COSName
from pypdfbox.pdmodel.font.pd_font_factory import PDFontFactory
from pypdfbox.pdmodel.font.standard14_fonts import Standard14Fonts
from pypdfbox.pdmodel.interactive.form import PDAcroForm, PDAppearanceGenerator
from pypdfbox.pdmodel.interactive.form.appearance_generator_helper import (
    AppearanceGeneratorHelper,
)
from pypdfbox.pdmodel.interactive.form.pd_combo_box import PDComboBox
from pypdfbox.pdmodel.interactive.form.pd_text_field import PDTextField
from pypdfbox.pdmodel.pd_rectangle import PDRectangle

_RECT = COSName.get_pdf_name("Rect")
_DA = COSName.get_pdf_name("DA")
_AP = COSName.get_pdf_name("AP")
_N = COSName.get_pdf_name("N")
_BS = COSName.get_pdf_name("BS")
_W = COSName.get_pdf_name("W")
_MK = COSName.get_pdf_name("MK")
_R = COSName.get_pdf_name("R")

_HELV = PDFontFactory.create_default_font(Standard14Fonts.HELVETICA)
_LONG = "word " * 40


def _rect(w: float, h: float) -> COSArray:
    return COSArray([COSFloat(0), COSFloat(0), COSFloat(w), COSFloat(h)])


def _text_field(w: float, h: float, multiline: bool = False) -> PDTextField:
    tf = PDTextField(PDAcroForm())
    tf.get_cos_object().set_item(_RECT, _rect(w, h))
    tf.get_cos_object().set_string(_DA, "/Helv 0 Tf 0 g")
    if multiline:
        tf.set_multiline(True)
    return tf


def _tf_size(field) -> float:
    widget_cos = field.get_widgets()[0].get_cos_object()
    n = widget_cos.get_dictionary_object(_AP).get_dictionary_object(_N)
    body = n.create_input_stream().read().decode("latin-1")
    m = re.search(r"/\S+ (-?[\d.]+) Tf", body)
    assert m is not None, body
    return float(m.group(1))


def _set_value(field, value: str) -> None:
    PDAppearanceGenerator().set_appearance_value(field, value)


def test_multiline_long_text_shrinks_to_fit() -> None:
    tf = _text_field(150, 40, multiline=True)
    _set_value(tf, _LONG)
    assert _tf_size(tf) == 6


def test_multiline_short_text_uses_default_size() -> None:
    tf = _text_field(150, 40, multiline=True)
    _set_value(tf, "short")
    assert _tf_size(tf) == 12


def test_multiline_line_breaks_count_as_lines() -> None:
    tf = _text_field(80, 120, multiline=True)
    _set_value(tf, "a\nb\nc\nd\ne")
    assert _tf_size(tf) == 12
    tf = _text_field(80, 40, multiline=True)
    _set_value(tf, "a\nb\nc\nd\ne")
    assert _tf_size(tf) < 12


def test_multiline_width_is_not_reduced_twice() -> None:
    # PDFBOX-6345: content rect 59 x 26. With the width reduced a second
    # time by its lower-left x (2), as in PDFBox 3.0.8, one more line wraps
    # and the size drops to 5.
    text = "word " * 12
    tf = _text_field(63, 30, multiline=True)
    _set_value(tf, text)
    assert _tf_size(tf) == 6
    assert PDAppearanceGenerator._calculate_font_size(_HELV, text, True, 57, 26) == 5


def test_single_line_border_width_widens_padding() -> None:
    tf = _text_field(200, 20)
    bs = COSDictionary()
    bs.set_item(_W, COSInteger.get(3))
    tf.get_widgets()[0].get_cos_object().set_item(_BS, bs)
    _set_value(tf, "hello")
    # padding max(1, 3): content height 20 - 12 = 8
    assert _tf_size(tf) == pytest.approx(8.6486)


def test_single_line_rotated_widget_uses_rotated_bbox() -> None:
    tf = _text_field(20, 200)
    mk = COSDictionary()
    mk.set_item(_R, COSInteger.get(90))
    tf.get_widgets()[0].get_cos_object().set_item(_MK, mk)
    _set_value(tf, "hello")
    # the appearance bbox is 200 x 20, as for an unrotated 200 x 20 field
    assert _tf_size(tf) == pytest.approx(17.2973)


def test_combo_box_sizes_its_value() -> None:
    form = PDAcroForm()
    cb = PDComboBox(form)
    cb.get_cos_object().set_item(_RECT, _rect(40, 20))
    cb.get_cos_object().set_string(_DA, "/Helv 0 Tf 0 g")
    cb.set_options(["a rather long option"])
    cb.set_value("a rather long option")
    form.set_fields([cb])
    form.refresh_appearances()
    expected = PDAppearanceGenerator._calculate_font_size(
        _HELV, "a rather long option", False, 36, 16
    )
    assert expected < 12
    assert _tf_size(cb) == pytest.approx(expected, abs=1e-4)


def test_too_small_widget_falls_back_to_minimum() -> None:
    # upstream writes "0 Tf" (or a negative size); pypdfbox uses 4
    assert PDAppearanceGenerator._calculate_font_size(_HELV, "x", False, 10, 0) == 4
    assert PDAppearanceGenerator._calculate_font_size(_HELV, "x", False, 10, -3) == 4


def test_helper_sizes_the_current_value() -> None:
    from pypdfbox.pdmodel.pd_resources import PDResources

    form = PDAcroForm()
    dr = PDResources()
    dr.put(COSName.get_pdf_name("Helv"), _HELV)
    form.set_default_resources(dr)
    tf = PDTextField(form)
    tf.get_cos_object().set_item(_RECT, _rect(150, 40))
    tf.get_cos_object().set_string(_DA, "/Helv 0 Tf 0 g")
    tf.set_multiline(True)
    helper = AppearanceGeneratorHelper(tf)
    helper._value = _LONG
    assert helper.calculate_font_size(_HELV, PDRectangle(2, 2, 148, 38)) == 6


@pytest.mark.parametrize(
    ("w", "h", "border", "expected"),
    [
        (100, 60, None, 60.5405),
        (100, 20, None, 17.2973),
        (200, 150, 3, 149.1892),
        (60, 10, None, 6.4865),
    ],
    ids=["tall", "one_row", "border3", "short"],
)
def test_list_box_sizes_by_height_like_upstream(w, h, border, expected) -> None:
    # Upstream PDListBox sizes an empty value, so only the content height
    # counts. Values checked against PDFBox 3.0.8.
    from pypdfbox.pdmodel.interactive.form.pd_list_box import PDListBox

    form = PDAcroForm()
    lb = PDListBox(form)
    lb.get_cos_object().set_item(_RECT, _rect(w, h))
    lb.get_cos_object().set_string(_DA, "/Helv 0 Tf 0 g")
    if border is not None:
        bs = COSDictionary()
        bs.set_item(_W, COSInteger.get(border))
        lb.get_widgets()[0].get_cos_object().set_item(_BS, bs)
    lb.set_options(["alpha", "beta", "gamma", "a much longer option label"])
    lb.set_value("beta")
    form.set_fields([lb])
    form.refresh_appearances()
    assert _tf_size(lb) == pytest.approx(expected, abs=1e-4)
