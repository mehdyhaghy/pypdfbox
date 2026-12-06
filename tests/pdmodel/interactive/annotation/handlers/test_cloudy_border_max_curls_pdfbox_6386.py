"""PDFBOX-6386: cloudy borders that would need more than ``MAX_CURLS``
curls get a plain border instead."""

import math
from typing import Any

import pytest

from pypdfbox.cos import COSStream
from pypdfbox.pdmodel.interactive.annotation.handlers.cloudy_border import (
    CloudyBorder,
)
from pypdfbox.pdmodel.interactive.annotation.pd_appearance_content_stream import (
    PDAppearanceContentStream,
)
from pypdfbox.pdmodel.interactive.annotation.pd_appearance_stream import (
    PDAppearanceStream,
)
from pypdfbox.pdmodel.pd_rectangle import PDRectangle


def _border(rect: PDRectangle, intensity: float = 1.0) -> tuple[CloudyBorder, dict[str, int]]:
    stream = PDAppearanceContentStream(PDAppearanceStream(COSStream()))
    border = CloudyBorder(stream, intensity, 0.0, rect)
    calls = {"curve_to": 0, "line_to": 0}
    for name in calls:
        original = getattr(border, name)

        def counted(*args: Any, _name: str = name, _original: Any = original) -> Any:
            calls[_name] += 1
            return _original(*args)

        setattr(border, name, counted)
    return border, calls


def test_max_curls_constant() -> None:
    assert CloudyBorder.MAX_CURLS == 10000


def test_huge_rectangle_gets_plain_border() -> None:
    border, calls = _border(PDRectangle(0, 0, 300000, 300000))
    border.create_cloudy_rectangle(None)
    assert calls["curve_to"] == 0
    assert calls["line_to"] > 0


def test_normal_rectangle_keeps_curls() -> None:
    border, calls = _border(PDRectangle(0, 0, 500, 500))
    border.create_cloudy_rectangle(None)
    assert calls["curve_to"] > 0


def test_huge_ellipse_gets_plain_border() -> None:
    border, calls = _border(PDRectangle(0, 0, 300000, 300000))
    border.create_cloudy_ellipse(None)
    # the basic ellipse is drawn with arcs only, no cloud curls
    plain, plain_calls = _border(PDRectangle(0, 0, 300000, 300000), intensity=0.0)
    plain.create_cloudy_ellipse(None)
    assert calls == plain_calls


def test_normal_ellipse_keeps_curls() -> None:
    border, calls = _border(PDRectangle(0, 0, 500, 500))
    border.create_cloudy_ellipse(None)
    plain, plain_calls = _border(PDRectangle(0, 0, 500, 500), intensity=0.0)
    plain.create_cloudy_ellipse(None)
    assert calls["curve_to"] > plain_calls["curve_to"]


@pytest.mark.parametrize(
    ("factor", "curled"), [(9999, True), (10001, False)], ids=["below", "above"]
)
def test_polygon_curl_limit_boundary(factor: int, curled: bool) -> None:
    # polygon cloud radius = 4 * intensity + line width / 2 = 4
    advance = 2 * math.cos(math.radians(34)) * 4
    length = advance * factor
    border, calls = _border(PDRectangle(0, 0, length, 10))
    border.create_cloudy_polygon([[0.0, 0.0], [length, 0.0]])
    if curled:
        assert calls["curve_to"] > 0
    else:
        assert calls["curve_to"] == 0
        assert calls["line_to"] == 1


def test_draw_basic_polygon_moves_then_lines() -> None:
    border, calls = _border(PDRectangle(0, 0, 10, 10))
    border.draw_basic_polygon([(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 0.0)])
    assert calls == {"curve_to": 0, "line_to": 3}

