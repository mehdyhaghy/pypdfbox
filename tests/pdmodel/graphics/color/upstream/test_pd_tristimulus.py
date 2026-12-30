"""Port of ``PDTristimulusTest.java`` (PDFBOX-6422)."""

import pytest

from pypdfbox.cos import COSArray, COSBase, COSDictionary, COSInteger, COSName, COSObject
from pypdfbox.pdmodel.graphics.color.pd_cie_dictionary_based_color_space import (
    PDCIEDictionaryBasedColorSpace,
)
from pypdfbox.pdmodel.graphics.color.pd_color_space import PDColorSpace
from pypdfbox.pdmodel.graphics.color.pd_tristimulus import PDTristimulus

_X = COSName.get_pdf_name("X")
_ONE = COSInteger.get(1)
_TWO = COSInteger.get(2)
_THREE = COSInteger.get(3)
_WHITE_POINT = COSName.get_pdf_name("WhitePoint")
_BLACK_POINT = COSName.get_pdf_name("BlackPoint")


class _CIESpace(PDCIEDictionaryBasedColorSpace):
    """The concrete CIE spaces do not extend the dictionary-based class here,
    so its accessors are checked with a minimal subclass."""

    def get_name(self) -> str:
        return "CIE"

    def get_number_of_components(self) -> int:
        return 3

    def get_initial_color(self) -> None:  # type: ignore[override]
        return None

    def to_rgb(self, value: list[float]) -> list[float]:
        return value


def _array(*elements: COSBase) -> COSArray:
    array = COSArray()
    for element in elements:
        array.add(element)
    return array


def _values(tristimulus: PDTristimulus) -> tuple[float, float, float]:
    return (tristimulus.get_x(), tristimulus.get_y(), tristimulus.get_z())


def _create(kind: str, key: COSName, value: COSArray) -> COSArray:
    dictionary = COSDictionary()
    dictionary.set_item(key, value)
    return _array(COSName.get_pdf_name(kind), dictionary)


def test_missing_and_invalid_values_are_zero() -> None:
    assert _values(PDTristimulus(_array())) == (0, 0, 0)
    assert _values(PDTristimulus(_array(_ONE))) == (1, 0, 0)
    assert _values(PDTristimulus(_array(_X, _ONE, _TWO))) == (0, 1, 2)


def test_indirect_values() -> None:
    array = _array(COSObject(1, 0, resolved=_ONE), _TWO, _THREE)
    assert _values(PDTristimulus(array)) == (1, 2, 3)


@pytest.mark.parametrize("kind", ["CalGray", "CalRGB", "Lab"])
@pytest.mark.parametrize(
    "values",
    [(), (_ONE, _ONE), (_X, _ONE, _ONE)],
    ids=["empty", "short", "not_a_number"],
)
def test_invalid_whitepoint_uses_default(
    kind: str, values: tuple[COSBase, ...]
) -> None:
    array = _create(kind, _WHITE_POINT, _array(*values))
    assert PDColorSpace.create(array).get_white_point() == [1, 1, 1]
    assert _values(_CIESpace(array).get_whitepoint()) == (1, 1, 1)


@pytest.mark.parametrize("kind", ["CalGray", "CalRGB", "Lab"])
def test_invalid_black_point_uses_default(kind: str) -> None:
    array = _create(kind, _BLACK_POINT, _array(_X, _ONE, _ONE))
    assert PDColorSpace.create(array).get_black_point() == [0, 0, 0]
    assert _values(_CIESpace(array).get_black_point()) == (0, 0, 0)


@pytest.mark.parametrize("kind", ["CalGray", "CalRGB", "Lab"])
def test_valid_whitepoint_is_kept(kind: str) -> None:
    array = _create(kind, _WHITE_POINT, _array(_ONE, _TWO, _THREE))
    assert PDColorSpace.create(array).get_white_point() == [1, 2, 3]
    assert _values(_CIESpace(array).get_whitepoint()) == (1, 2, 3)


def test_to_string() -> None:
    assert str(PDTristimulus(_array(_ONE, _X))) == "PDTristimulus{1.0, 0.0, 0.0}"
