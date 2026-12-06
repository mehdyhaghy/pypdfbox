"""PDFBOX-6384: ``calculate_row_length`` without int overflow, and 0 for
non-positive parameters."""

import io

import pytest

from pypdfbox.filter import PredictorOutputStream
from pypdfbox.filter.predictor import Predictor


@pytest.mark.parametrize(
    ("colors", "bpc", "columns"),
    [(0, 8, 4), (1, 0, 4), (1, 8, 0), (-1, -8, 1), (-1, 8, -8), (3, -8, 5)],
)
def test_non_positive_parameters_give_zero(colors: int, bpc: int, columns: int) -> None:
    assert Predictor.calculate_row_length(colors, bpc, columns) == 0


def test_overflowing_product_is_not_wrapped() -> None:
    # was (int) 536870913 * 8 + 7 = 15 -> 1 under Java int arithmetic
    assert Predictor.calculate_row_length(1, 8, 536_870_913) == 536_870_913
    assert Predictor.calculate_row_length(32, 32, 2**31 - 1) == (
        (2**31 - 1) * 1024 + 7
    ) // 8


def test_overflowing_parameters_hit_the_too_high_check() -> None:
    with pytest.raises(OSError, match="Calculated row length is too high: 536870913"):
        PredictorOutputStream(io.BytesIO(), 2, 1, 8, 536_870_913)


def test_negative_colors_and_bits_hit_the_not_positive_check() -> None:
    # (-1 * -8) used to give a positive row length of 1
    with pytest.raises(OSError, match="Calculated row length is not positive: 0"):
        PredictorOutputStream(io.BytesIO(), 2, -1, -8, 1)


def test_regular_row_lengths_unchanged() -> None:
    assert Predictor.calculate_row_length(3, 8, 4) == 12
    assert Predictor.calculate_row_length(1, 1, 9) == 2
    assert Predictor.calculate_row_length(3, 16, 40_000_000) == 240_000_000
