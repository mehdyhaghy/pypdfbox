"""PDFBOX-6367 limits for composite ``glyf`` glyphs drawn through fontTools.

Upstream ``GlyphTable.getGlyph`` resolves a composite glyph's components
eagerly. PDFBOX-6367 makes it parse each component glyph only once per
composite glyph and caps the composite depth at the smaller of the ``maxp``
``maxComponentDepth`` and :data:`MAX_COMPONENT_DEPTH`; a component that would
be read deeper than that is left out (upstream logs the ``IOException`` in
``GlyfCompositeDescript.initDescriptions`` and goes on).

pypdfbox draws ``glyf`` glyphs through a fontTools glyph set, whose pens
decompose a composite glyph by drawing each component again for every
reference. A composite glyph whose components reference each other several
times, level after level, therefore takes exponential time, and a deep chain
of composites ends in ``RecursionError``. :class:`LimitedGlyfGlyphSet` wraps
such a glyph set: components deeper than the limit are skipped with the
upstream message, and the work for one top-level glyph is capped at
:data:`MAX_COMPOSITE_WORK` units (one per component plus one per point), the
same bound fontTools puts on flattened composite points. Like upstream's
PDFBOX-6231 guard against wide nested composites, the components past the cap
are left out.

Fonts with a sane composite structure draw exactly as before: every draw is
still done by fontTools, the wrapper only counts and gates them.
"""

from __future__ import annotations

import logging
from typing import Any

LOG = logging.getLogger(__name__)

# The depth declared in the maxp table can be up to 65535, real fonts need a
# few levels (GlyphTable.java MAX_COMPONENT_DEPTH).
MAX_COMPONENT_DEPTH = 16

# Cap on the components plus points drawn for one top-level glyph. A valid
# composite glyph can't have more points (maxp.maxCompositePoints is uint16).
MAX_COMPOSITE_WORK = 0xFFFF


def max_component_depth(font: Any) -> int:
    """``min(maxp.maxComponentDepth, MAX_COMPONENT_DEPTH)`` for a fontTools
    ``TTFont``. A version 0.5 ``maxp`` has no depth, which upstream reads as
    0."""
    try:
        maxp = font["maxp"]
    except Exception:
        return MAX_COMPONENT_DEPTH
    depth = int(getattr(maxp, "maxComponentDepth", 0) or 0)
    return min(depth, MAX_COMPONENT_DEPTH)


class _LimitedGlyfGlyph:
    __slots__ = ("_glyph_set", "_name")

    def __init__(self, glyph_set: LimitedGlyfGlyphSet, name: str) -> None:
        self._glyph_set = glyph_set
        self._name = name

    def __getattr__(self, attr: str) -> Any:
        # width / lsb / height / tsb and friends come from the real glyph.
        return getattr(self._glyph_set._inner[self._name], attr)

    def draw(self, pen: Any) -> None:
        glyph_set = self._glyph_set
        level = glyph_set._level
        if level == 0:
            glyph_set._work = 0
            glyph_set._work_exceeded = False
        elif level > glyph_set._max_depth:
            # Upstream throws from getGlyphData and the composite descript
            # logs it and leaves the component out.
            LOG.error(
                "composite glyph maximum level (%d) reached", glyph_set._max_depth
            )
            return
        if not glyph_set._count_work(self._name):
            return
        glyph_set._level = level + 1
        try:
            glyph_set._inner[self._name].draw(pen)
        finally:
            glyph_set._level = level

    def drawPoints(self, pen: Any) -> None:  # noqa: N802 (fontTools glyph protocol)
        from fontTools.pens.pointPen import (  # type: ignore[import-untyped]
            SegmentToPointPen,
        )

        self.draw(SegmentToPointPen(pen))


class LimitedGlyfGlyphSet:
    """Proxy over a fontTools ``glyf`` glyph set that applies the PDFBOX-6367
    composite limits. Component lookups made by a pen that was given this
    proxy as its glyph set go through the limits too."""

    def __init__(self, inner: Any, max_depth: int | None = None) -> None:
        self._inner = inner
        if max_depth is None:
            max_depth = max_component_depth(getattr(inner, "font", None))
        self._max_depth = max_depth
        self._glyf = getattr(inner, "glyfTable", None)
        self._level = 0
        self._work = 0
        self._work_exceeded = False

    def _count_work(self, name: str) -> bool:
        work = 1
        glyf = self._glyf
        if glyf is not None:
            try:
                glyph = glyf[name]
                if glyph.numberOfContours > 0:
                    work += len(glyph.coordinates)
            except Exception:
                pass
        self._work += work
        if self._work > MAX_COMPOSITE_WORK:
            if not self._work_exceeded:
                self._work_exceeded = True
                LOG.error(
                    "composite glyph draws more than %d components and points, "
                    "aborting at component '%s'",
                    MAX_COMPOSITE_WORK,
                    name,
                )
            return False
        return True

    def __getitem__(self, name: str) -> _LimitedGlyfGlyph:
        # Raise KeyError for an unknown glyph, like the real glyph set.
        if name not in self._inner:
            raise KeyError(name)
        return _LimitedGlyfGlyph(self, name)

    def __contains__(self, name: object) -> bool:
        return name in self._inner

    def __iter__(self) -> Any:
        return iter(self._inner)

    def __len__(self) -> int:
        return len(self._inner)

    def get(self, name: str, default: Any = None) -> Any:
        if name not in self._inner:
            return default
        return self[name]

    def keys(self) -> Any:
        return self._inner.keys()

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._inner, attr)


__all__ = [
    "MAX_COMPONENT_DEPTH",
    "MAX_COMPOSITE_WORK",
    "LimitedGlyfGlyphSet",
    "max_component_depth",
]
