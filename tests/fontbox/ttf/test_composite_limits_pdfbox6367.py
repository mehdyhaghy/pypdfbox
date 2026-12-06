"""PDFBOX-6367 composite glyph limits on the fontTools glyph-set draw paths.

pypdfbox draws ``glyf`` glyphs through fontTools pens that decompose a
composite by drawing each component again per reference, so the upstream
fonts of ``CompositeGlyphLimitTest`` would take exponential time (fan-out) or
end in ``RecursionError`` (deep chain). ``limited_glyph_set`` wraps the glyph
set with the upstream depth cap and a work cap.
"""

import logging
import time

import pytest
from fontTools.pens.recordingPen import DecomposingRecordingPen, RecordingPen

from pypdfbox.fontbox.cff._subr_limits import limited_glyph_set
from pypdfbox.fontbox.ttf._composite_limits import (
    MAX_COMPONENT_DEPTH,
    MAX_COMPOSITE_WORK,
    LimitedGlyfGlyphSet,
    max_component_depth,
)
from pypdfbox.fontbox.ttf.true_type_font import TrueTypeFont
from pypdfbox.pdmodel.font.pd_true_type_font import _draw_glyph_by_gid
from tests.fontbox.ttf._composite_font import create_font


def _font(depth: int, fan_out: int, max_depth: int) -> TrueTypeFont:
    return TrueTypeFont.from_bytes(create_font(depth, fan_out, max_depth))


def _draw(ttf: TrueTypeFont, gid: int) -> list[tuple[str, tuple]]:
    glyph_set = limited_glyph_set(ttf._tt.getGlyphSet())
    assert isinstance(glyph_set, LimitedGlyfGlyphSet)
    pen = DecomposingRecordingPen(glyph_set)
    glyph_set[ttf._tt.getGlyphOrder()[gid]].draw(pen)
    return pen.value


def _triangles(value: list[tuple[str, tuple]]) -> int:
    return sum(1 for op, _args in value if op == "moveTo")


def test_constants() -> None:
    assert MAX_COMPONENT_DEPTH == 16
    assert MAX_COMPOSITE_WORK == 0xFFFF


def test_max_component_depth_is_capped() -> None:
    assert max_component_depth(_font(2, 1, 0xFFFF)._tt) == 16
    assert max_component_depth(_font(2, 1, 3)._tt) == 3


@pytest.mark.parametrize(("depth", "fan_out"), [(1, 1), (3, 2), (16, 1)])
def test_composites_within_the_limits_draw_fully(depth: int, fan_out: int) -> None:
    ttf = _font(depth, fan_out, depth)
    assert _triangles(_draw(ttf, depth + 1)) == fan_out**depth
    # same outline as the unwrapped fontTools glyph set
    inner = ttf._tt.getGlyphSet()
    pen = DecomposingRecordingPen(inner)
    inner[ttf._tt.getGlyphOrder()[depth + 1]].draw(pen)
    assert _draw(ttf, depth + 1) == pen.value


def test_repeated_components_are_bounded(caplog: pytest.LogCaptureFixture) -> None:
    # 4^15 triangles without a limit
    ttf = _font(15, 4, 15)
    start = time.monotonic()
    with caplog.at_level(logging.ERROR):
        value = _draw(ttf, 16)
    assert time.monotonic() - start < 30
    assert 0 < _triangles(value) < MAX_COMPOSITE_WORK
    assert "aborting at component" in caplog.text
    # the next glyph gets a fresh budget
    assert _triangles(_draw(ttf, 3)) == 16


def test_deep_chain_stops_at_the_depth_limit(caplog: pytest.LogCaptureFixture) -> None:
    # the triangle sits 20000 levels down: upstream leaves the components
    # past level 16 out, so nothing is drawn
    ttf = _font(20000, 1, 0xFFFF)
    with caplog.at_level(logging.ERROR):
        assert _draw(ttf, 20001) == []
    assert "composite glyph maximum level (16) reached" in caplog.text


@pytest.mark.parametrize(("depth", "drawn"), [(16, 1), (17, 0)])
def test_depth_limit_boundary(depth: int, drawn: int) -> None:
    assert _triangles(_draw(_font(depth, 1, 0xFFFF), depth + 1)) == drawn


@pytest.mark.parametrize(("max_depth", "drawn"), [(2, 1), (1, 0)])
def test_maxp_depth_limits_too(max_depth: int, drawn: int) -> None:
    # glyph 3 -> glyph 2 (level 1) -> glyph 1 (level 2)
    assert _triangles(_draw(_font(2, 1, max_depth), 3)) == drawn


def test_glyph_set_wrapping() -> None:
    ttf = _font(2, 1, 2)
    inner = ttf._tt.getGlyphSet()
    wrapped = limited_glyph_set(inner)
    assert isinstance(wrapped, LimitedGlyfGlyphSet)
    assert limited_glyph_set(wrapped) is wrapped
    name = ttf._tt.getGlyphOrder()[3]
    assert name in wrapped
    assert len(wrapped) == len(inner)
    assert wrapped[name].width == inner[name].width
    assert wrapped.get("missing") is None
    with pytest.raises(KeyError):
        wrapped["missing"]
    # a plain pen records the component reference like fontTools
    pen = RecordingPen()
    wrapped[name].draw(pen)
    assert pen.value[0][0] == "addComponent"


def test_pd_true_type_font_path_is_bounded() -> None:
    ttf = _font(20000, 1, 0xFFFF)
    assert _draw_glyph_by_gid(ttf, 20001) == []
    ttf = _font(15, 4, 15)
    start = time.monotonic()
    assert _draw_glyph_by_gid(ttf, 16) != []
    assert time.monotonic() - start < 30
