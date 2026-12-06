"""Port of ``org.apache.pdfbox.text.OverlappingTextFilter`` (PDFBOX-6353)."""

from __future__ import annotations

import math
from bisect import bisect_left, insort
from typing import TYPE_CHECKING

from pypdfbox.util.matrix import f32

if TYPE_CHECKING:
    from .text_position import TextPosition

_JavaFloatKey = tuple[int, float, int]


def _java_float_key(value: float) -> _JavaFloatKey:
    """Sort key matching Java's ``Float.compareTo``: ``-0.0`` sorts before
    ``0.0`` and NaN after every other value (``TreeMap<Float, ...>``)."""
    if math.isnan(value):
        return (1, 0.0, 0)
    return (0, value, 0 if math.copysign(1.0, value) < 0 else 1)


class _SortedFloatSet:
    """Minimal ``TreeSet<Float>``: sorted distinct keys with a half-open
    ``[from, to)`` range query."""

    __slots__ = ("_keys",)

    def __init__(self) -> None:
        self._keys: list[_JavaFloatKey] = []

    def add(self, value: float) -> bool:
        key = _java_float_key(value)
        index = bisect_left(self._keys, key)
        if index < len(self._keys) and self._keys[index] == key:
            return False
        self._keys.insert(index, key)
        return True

    def range_indices(self, low: float, high: float) -> range:
        """Indices of the keys in ``[low, high)``; empty when ``low > high``
        (where Java's ``subMap`` / ``subSet`` would throw)."""
        low_key = _java_float_key(low)
        high_key = _java_float_key(high)
        if low_key > high_key:
            return range(0)
        return range(bisect_left(self._keys, low_key), bisect_left(self._keys, high_key))

    def is_empty_range(self, low: float, high: float) -> bool:
        return not self.range_indices(low, high)


class OverlappingTextFilter:
    """Detects text that is drawn more than once at (almost) the same
    position, e.g. Word paints the same character several times with a
    small offset to make it look bold.

    The positions of all text seen so far are kept per Unicode string,
    sorted by x and y, so that each lookup is a range query and not a scan
    of all earlier positions. Positions are page coordinates, so call
    :meth:`clear` before processing a new page.
    """

    __slots__ = ("_character_list_mapping",)

    def __init__(self) -> None:
        # text -> (sorted x keys, {x key: sorted y set})
        self._character_list_mapping: dict[
            str, tuple[list[_JavaFloatKey], dict[_JavaFloatKey, _SortedFloatSet]]
        ] = {}

    def accept(self, text: TextPosition) -> bool:
        """Decide whether ``text`` is kept. Text is rejected if identical
        text was accepted earlier at about the same position. Accepted text
        is recorded, so that later duplicates of it are rejected.

        Returns ``True`` if the text is kept, ``False`` if it duplicates
        earlier text and should be suppressed.
        """
        text_character = text.get_unicode()
        if not text_character:
            # no text to compare, and the tolerance below would divide by zero
            return True
        text_x = f32(text.get_x())
        text_y = f32(text.get_y())
        xs, ys_by_x = self._character_list_mapping.setdefault(text_character, ([], {}))
        # text counts as overlapping if it is within a third of the average
        # character width
        tolerance = f32(f32(f32(text.get_width()) / len(text_character)) / 3.0)

        low_key = _java_float_key(f32(text_x - tolerance))
        high_key = _java_float_key(f32(text_x + tolerance))
        if low_key <= high_key:
            y_low = f32(text_y - tolerance)
            y_high = f32(text_y + tolerance)
            start = bisect_left(xs, low_key)
            end = bisect_left(xs, high_key)
            for index in range(start, end):
                if not ys_by_x[xs[index]].is_empty_range(y_low, y_high):
                    return False
        x_key = _java_float_key(text_x)
        y_set = ys_by_x.get(x_key)
        if y_set is None:
            y_set = ys_by_x[x_key] = _SortedFloatSet()
            insort(xs, x_key)
        y_set.add(text_y)
        return True

    def clear(self) -> None:
        """Forget all text positions seen so far."""
        self._character_list_mapping.clear()


__all__ = ["OverlappingTextFilter"]
