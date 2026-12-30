"""Port of upstream ``Type1CharStringSeacTest`` from
``fontbox/src/test/java/org/apache/fontbox/cff/Type1CharStringSeacTest.java``
(PDFBOX-6377: a base or accent glyph of a SEAC command that has a SEAC command
itself is rejected)."""

from typing import Any

import pytest

from pypdfbox.fontbox.cff.type1_char_string import Type1CharString

FONT_NAME = "SeacTestFont"

# StandardEncoding codes
CODE_A = 65
CODE_B = 66
CODE_ACUTE = 194

# accent offset used in all SEAC calls
ADX = 200
ADY = 300


class _MapReader:
    """Glyphs are registered after creation because each Type1CharString needs
    a reference to its reader."""

    def __init__(self) -> None:
        self._glyphs: dict[str, Type1CharString] = {}

    def put(self, *glyphs: Type1CharString) -> None:
        for glyph in glyphs:
            self._glyphs[glyph.get_name()] = glyph

    def get_type1_char_string(self, name: str) -> Type1CharString:
        if name not in self._glyphs:
            raise OSError(f"glyph {name} not found")
        return self._glyphs[name]


class _CountingCharString(Type1CharString):
    """Counts how often its path was requested, to make sure that the outline
    of a nested SEAC glyph is never used."""

    def __init__(self, font: _MapReader, glyph_name: str, sequence: list[Any]) -> None:
        super().__init__(font, FONT_NAME, glyph_name, sequence)
        self.path_count = 0

    def get_path(self) -> list[tuple[Any, ...]]:
        self.path_count += 1
        return super().get_path()


def _square(size: int) -> list[Any]:
    """A closed square, starting at the left side bearing."""
    return [
        0, 500, "hsbw",
        0, 0, "rmoveto",
        size, 0, "rlineto",
        0, size, "rlineto",
        -size, 0, "rlineto",
        "closepath",
        "endchar",
    ]  # fmt: skip


def _seac(base_code: int, accent_code: int) -> list[Any]:
    return [0, 500, "hsbw", 0, ADX, ADY, base_code, accent_code, "seac", "endchar"]


def _count_subpaths(path: list[tuple[Any, ...]]) -> int:
    return sum(command[0] == "closepath" for command in path)


def _bounds(path: list[tuple[Any, ...]]) -> tuple[float, float, float, float]:
    xs = [v for command in path for v in command[1::2]]
    ys = [v for command in path for v in command[2::2]]
    return min(xs), min(ys), max(xs), max(ys)


ACCENT_BOUNDS = pytest.approx((ADX, ADY, ADX + 10, ADY + 10))


def test_valid_seac() -> None:
    reader = _MapReader()
    base = _CountingCharString(reader, "A", _square(100))
    accent = _CountingCharString(reader, "acute", _square(10))
    aacute = Type1CharString(reader, FONT_NAME, "Aacute", _seac(CODE_A, CODE_ACUTE))
    reader.put(base, accent, aacute)

    path = aacute.get_path()

    assert _count_subpaths(path) == 2
    assert _bounds(path) == pytest.approx((0, 0, ADX + 10, ADY + 10))
    assert aacute.get_width() == 500
    assert base.path_count == 1
    assert accent.path_count == 1


def test_nested_seac_in_base() -> None:
    reader = _MapReader()
    b = _CountingCharString(reader, "B", _square(50))
    nested_base = _CountingCharString(reader, "A", _seac(CODE_B, CODE_ACUTE))
    accent = _CountingCharString(reader, "acute", _square(10))
    aacute = Type1CharString(reader, FONT_NAME, "Aacute", _seac(CODE_A, CODE_ACUTE))
    reader.put(b, nested_base, accent, aacute)

    path = aacute.get_path()

    # only the accent is in the path
    assert _count_subpaths(path) == 1
    assert _bounds(path) == ACCENT_BOUNDS
    # the nested glyph was not rendered and did not pull in its own components
    assert nested_base.path_count == 0
    assert b.path_count == 0
    assert accent.path_count == 1


def test_nested_seac_in_accent() -> None:
    reader = _MapReader()
    base = _CountingCharString(reader, "A", _square(100))
    b = _CountingCharString(reader, "B", _square(50))
    nested_accent = _CountingCharString(reader, "acute", _seac(CODE_B, CODE_B))
    aacute = Type1CharString(reader, FONT_NAME, "Aacute", _seac(CODE_A, CODE_ACUTE))
    reader.put(base, b, nested_accent, aacute)

    path = aacute.get_path()

    # only the base is in the path
    assert _count_subpaths(path) == 1
    assert _bounds(path) == pytest.approx((0, 0, 100, 100))
    assert base.path_count == 1
    assert nested_accent.path_count == 0
    assert b.path_count == 0


def test_nested_seac_in_base_and_accent() -> None:
    reader = _MapReader()
    b = _CountingCharString(reader, "B", _square(50))
    nested_base = _CountingCharString(reader, "A", _seac(CODE_B, CODE_B))
    nested_accent = _CountingCharString(reader, "acute", _seac(CODE_B, CODE_B))
    aacute = Type1CharString(reader, FONT_NAME, "Aacute", _seac(CODE_A, CODE_ACUTE))
    reader.put(b, nested_base, nested_accent, aacute)

    assert aacute.get_path() == []
    assert aacute.get_width() == 500
    assert nested_base.path_count == 0
    assert nested_accent.path_count == 0
    assert b.path_count == 0


def test_seac_referencing_itself() -> None:
    reader = _MapReader()
    self_ref = _CountingCharString(reader, "A", _seac(CODE_A, CODE_ACUTE))
    accent = _CountingCharString(reader, "acute", _square(10))
    reader.put(self_ref, accent)

    path = self_ref.get_path()

    # only the accent is in the path, the glyph itself is not appended
    assert _count_subpaths(path) == 1
    assert _bounds(path) == ACCENT_BOUNDS
    # only the call from this test
    assert self_ref.path_count == 1


def test_seac_cycle() -> None:
    reader = _MapReader()
    a = _CountingCharString(reader, "A", _seac(CODE_B, CODE_ACUTE))
    b = _CountingCharString(reader, "B", _seac(CODE_A, CODE_ACUTE))
    accent = _CountingCharString(reader, "acute", _square(10))
    reader.put(a, b, accent)

    path_a = a.get_path()
    path_b = b.get_path()

    assert _count_subpaths(path_a) == 1
    assert _count_subpaths(path_b) == 1
    assert _bounds(path_a) == ACCENT_BOUNDS
    assert _bounds(path_b) == ACCENT_BOUNDS
    # each glyph was only rendered by the direct call from this test
    assert a.path_count == 1
    assert b.path_count == 1
