"""PDFBOX-6353: ``OverlappingTextFilter`` shared by the text stripper and
the marked-content extractor."""

from __future__ import annotations

import random

from pypdfbox.text.overlapping_text_filter import OverlappingTextFilter
from pypdfbox.text.text_position import TextPosition
from pypdfbox.util.matrix import f32


def _tp(text: str, x: float, y: float, width: float = 6.0) -> TextPosition:
    return TextPosition(text=text, x=x, y=y, font_size=12.0, width=width)


def test_exact_repaint_is_rejected() -> None:
    f = OverlappingTextFilter()
    assert f.accept(_tp("A", 10.0, 10.0))
    assert not f.accept(_tp("A", 10.0, 10.0))


def test_different_text_is_kept() -> None:
    f = OverlappingTextFilter()
    assert f.accept(_tp("A", 10.0, 10.0))
    assert f.accept(_tp("B", 10.0, 10.0))


def test_window_is_half_open() -> None:
    # tolerance = 6 / 1 / 3 = 2: a recorded origin at x - 2 matches,
    # one at x + 2 does not ([from, to) like Java's subMap / subSet).
    f = OverlappingTextFilter()
    assert f.accept(_tp("A", 8.0, 10.0))
    assert not f.accept(_tp("A", 10.0, 10.0))
    g = OverlappingTextFilter()
    assert g.accept(_tp("A", 12.0, 10.0))
    assert g.accept(_tp("A", 10.0, 10.0))
    h = OverlappingTextFilter()
    assert h.accept(_tp("A", 10.0, 12.0))
    assert h.accept(_tp("A", 10.0, 10.0))


def test_rejected_text_is_not_recorded() -> None:
    f = OverlappingTextFilter()
    assert f.accept(_tp("A", 10.0, 10.0))
    assert not f.accept(_tp("A", 11.5, 10.0))
    # 13 is outside the window of 10; it would hit 11.5 if that had been kept
    assert f.accept(_tp("A", 13.0, 10.0))


def test_empty_text_is_always_kept() -> None:
    f = OverlappingTextFilter()
    for _ in range(3):
        assert f.accept(_tp("", 10.0, 10.0))


def test_zero_width_never_matches() -> None:
    f = OverlappingTextFilter()
    assert f.accept(_tp("A", 10.0, 10.0, width=0.0))
    assert f.accept(_tp("A", 10.0, 10.0, width=0.0))


def test_tolerance_uses_average_character_width() -> None:
    # "ab" at width 12 -> tolerance 12 / 2 / 3 = 2
    f = OverlappingTextFilter()
    assert f.accept(_tp("ab", 10.0, 10.0, width=12.0))
    assert not f.accept(_tp("ab", 11.9, 10.0, width=12.0))
    assert f.accept(_tp("ab", 12.5, 10.0, width=12.0))


def test_clear_forgets_positions() -> None:
    f = OverlappingTextFilter()
    assert f.accept(_tp("A", 10.0, 10.0))
    f.clear()
    assert f.accept(_tp("A", 10.0, 10.0))


def test_matches_linear_scan_randomized() -> None:
    rng = random.Random(6353)
    for _ in range(40):
        f = OverlappingTextFilter()
        kept: list[tuple[str, float, float]] = []
        for _ in range(rng.randint(1, 200)):
            text = rng.choice(["a", "b", "ab"])
            x = rng.randint(0, 30) * 0.5
            y = rng.randint(0, 30) * 0.5
            width = rng.choice([3.0, 6.0, 12.0])
            tol = f32(f32(width / len(text)) / 3.0)
            lo_x, hi_x = f32(x - tol), f32(x + tol)
            lo_y, hi_y = f32(y - tol), f32(y + tol)
            expected = not any(
                t == text and lo_x <= kx < hi_x and lo_y <= ky < hi_y for t, kx, ky in kept
            )
            assert f.accept(_tp(text, x, y, width)) == expected
            if expected:
                kept.append((text, x, y))
