"""PDFBOX-6308 / PDFBOX-6356 subroutine limits for the fontTools charstring
interpreters.

pypdfbox builds glyph outlines and advance widths by running fontTools'
charstring interpreters (``T2OutlineExtractor``, ``T2WidthExtractor``,
``T1OutlineExtractor``) instead of upstream's ``Type1CharStringParser`` /
``Type2CharStringParser``. Upstream bounds subroutine use in those parsers
(PDFBOX-6308, PDFBOX-6356); fontTools does not, so a self-recursive or very
deep ``callsubr`` chain would only stop at Python's ``RecursionError``, and
subroutines that call each other repeatedly could run for an exponential
time.

The extractor subclasses here count subroutine calls with the same rules as
the ported parsers and raise :class:`SubrLimitError` (an ``OSError``, as
upstream raises ``IOException``) with the upstream message:

* Type 2 (CFF): ``callsubr`` / ``callgsubr`` may not nest deeper than
  :data:`TYPE2_MAX_SUBR_NESTING` levels.
* Type 1: ``callsubr`` may not nest deeper than
  :data:`TYPE1_MAX_SUBR_NESTING` levels.
* Both: the subroutines called for one glyph may not total more than
  :data:`TYPE2_MAX_SUBR_BYTES` / :data:`TYPE1_MAX_SUBR_BYTES` bytes.

Every fontTools-backed draw / width site goes through the helpers below, so
the limit is enforced in one place. The counters add one Python-level check
per subroutine call and nothing per glyph, so normal fonts are unaffected.
"""

from __future__ import annotations

import contextlib
import logging
from typing import Any

from fontTools.misc import psCharStrings  # type: ignore[import-untyped]
from fontTools.pens.recordingPen import RecordingPen  # type: ignore[import-untyped]

from .type1_char_string_parser import MAX_SUBR_BYTES as TYPE1_MAX_SUBR_BYTES
from .type1_char_string_parser import MAX_SUBR_NESTING as TYPE1_MAX_SUBR_NESTING
from .type2_char_string_parser import MAX_SUBR_BYTES as TYPE2_MAX_SUBR_BYTES
from .type2_char_string_parser import MAX_SUBR_NESTING as TYPE2_MAX_SUBR_NESTING

_log = logging.getLogger(__name__)


class SubrLimitError(OSError):
    """A glyph exceeded the PDFBOX-6308 / PDFBOX-6356 subroutine limits.

    Subclasses ``OSError`` (upstream throws a plain ``IOException``) so the
    pypdfbox wrappers that turn other fontTools failures into an empty
    glyph can let this one propagate the way upstream does."""


def type2_limit_message(font_name: str) -> str:
    """Upstream ``Type2CharStringParser.processSubr`` message."""
    return (
        f"Subroutines are nested more than {TYPE2_MAX_SUBR_NESTING} "
        f"levels deep in font {font_name}"
    )


def type1_limit_message(glyph_name: str, font_name: str) -> str:
    """Upstream ``Type1CharStringParser.processCallSubr`` message."""
    return (
        f"Subroutines are nested more than {TYPE1_MAX_SUBR_NESTING} "
        f"levels deep in glyph '{glyph_name}' of font {font_name}"
    )


def type2_bytes_message(font_name: str) -> str:
    """Upstream ``Type2CharStringParser.processSubr`` byte-limit message
    (PDFBOX-6356)."""
    return (
        f"Subroutines exceed the limit of {TYPE2_MAX_SUBR_BYTES} bytes "
        f"in font {font_name}"
    )


def type1_bytes_message(glyph_name: str, font_name: str) -> str:
    """Upstream ``Type1CharStringParser.processCallSubr`` byte-limit message
    (PDFBOX-6356)."""
    return (
        f"Subroutines exceed the limit of {TYPE1_MAX_SUBR_BYTES} bytes "
        f"in glyph '{glyph_name}' of font {font_name}"
    )


_BYTE_LENGTH_ATTR = "_pypdfbox_subr_byte_length"


def _subr_byte_length(subr: Any) -> int:
    """Byte length of a fontTools subroutine charstring.

    fontTools drops ``bytecode`` once a charstring is decompiled, so the
    length is remembered on the (shared, font-level) subroutine object the
    first time it is seen. A charstring that only ever had a ``program`` is
    compiled into a throwaway copy to measure it."""
    length = getattr(subr, _BYTE_LENGTH_ATTR, None)
    if length is not None:
        return int(length)
    bytecode = getattr(subr, "bytecode", None)
    if bytecode is None:
        program = getattr(subr, "program", None)
        length = 0
        if program:
            try:
                copy = type(subr)(program=list(program))
                copy.compile()
                length = len(copy.bytecode or b"")
            except Exception:
                length = len(program)
    else:
        length = len(bytecode)
    with contextlib.suppress(AttributeError):  # slotted objects
        setattr(subr, _BYTE_LENGTH_ATTR, length)
    return length


class _Type2SubrCounter:
    """Mixin for fontTools Type 2 decompilers: bound the glyph's subroutine
    nesting depth (upstream ``GlyphData.subrNesting``, decremented once a
    subroutine finishes since PDFBOX-6308's follow-up) and the total
    subroutine bytes (upstream ``GlyphData.subrBytes``, PDFBOX-6356)."""

    font_name: str = ""
    subr_nesting: int = 0
    subr_bytes: int = 0

    def reset(self) -> None:
        super().reset()  # type: ignore[misc]
        self.subr_nesting = 0
        self.subr_bytes = 0

    def _call_subr(self, subrs: Any, bias: int, call: Any, index: int) -> None:
        # Upstream checks the depth, then adds the subroutine's length to
        # the byte total, before parsing it.
        if self.subr_nesting >= TYPE2_MAX_SUBR_NESTING:
            raise SubrLimitError(type2_limit_message(self.font_name))
        stack = self.operandStack  # type: ignore[attr-defined]
        if stack and isinstance(stack[-1], int):
            number = stack[-1] + bias
            if not 0 <= number < len(subrs):
                # PDFBOX-6415: a negative index would wrap around to another
                # subroutine in fontTools.
                raise OSError(
                    f"Subroutine index {number} is out of range "
                    f"[0, {len(subrs)}) in font {self.font_name}"
                )
            self.subr_bytes += _subr_byte_length(subrs[number])
            if self.subr_bytes > TYPE2_MAX_SUBR_BYTES:
                raise SubrLimitError(type2_bytes_message(self.font_name))
        self.subr_nesting += 1
        call(index)
        self.subr_nesting -= 1

    def op_callsubr(self, index: int) -> None:
        # Upstream only calls a subroutine when the index is non-empty.
        subrs = self.localSubrs  # type: ignore[attr-defined]
        if subrs:
            self._call_subr(
                subrs,
                self.localBias,  # type: ignore[attr-defined]
                super().op_callsubr,  # type: ignore[misc]
                index,
            )
        else:
            super().op_callsubr(index)  # type: ignore[misc]

    def op_callgsubr(self, index: int) -> None:
        subrs = self.globalSubrs  # type: ignore[attr-defined]
        if subrs:
            self._call_subr(
                subrs,
                self.globalBias,  # type: ignore[attr-defined]
                super().op_callgsubr,  # type: ignore[misc]
                index,
            )
        else:
            super().op_callgsubr(index)  # type: ignore[misc]


class LimitedT2WidthExtractor(_Type2SubrCounter, psCharStrings.T2WidthExtractor):  # type: ignore[misc]
    """``T2WidthExtractor`` with the Type 2 subroutine limit."""


class LimitedT2OutlineExtractor(_Type2SubrCounter, psCharStrings.T2OutlineExtractor):  # type: ignore[misc]
    """``T2OutlineExtractor`` with the Type 2 subroutine limit. With
    ``char_strings`` set, a base or accent glyph that is an accented character
    itself is skipped (PDFBOX-6377)."""

    char_strings: Any = None
    pen: Any

    def op_endchar(self, index: int) -> None:
        if self.char_strings is None or len(self.operandStack) < 4:
            super().op_endchar(index)
            return
        pen = self.pen
        self.pen = _NestedSeacFilterPen(pen, self.char_strings, self.font_name)
        try:
            super().op_endchar(index)
        finally:
            self.pen = pen


class _NestedSeacFilterPen:
    """Passes everything to ``pen`` except components with a nested
    accented character, which would otherwise be drawn recursively."""

    def __init__(self, pen: Any, char_strings: Any, font_name: str) -> None:
        self._pen = pen
        self._char_strings = char_strings
        self._font_name = font_name

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._pen, attr)

    def addComponent(self, name: str, transformation: Any) -> None:  # noqa: N802 (fontTools pen hook)
        if name in self._char_strings:
            recording = RecordingPen()
            draw_type2(self._char_strings[name], recording, self._font_name)
            if any(op == "addComponent" for op, _args in recording.value):
                _log.warning(
                    "invalid SEAC command in a glyph of font %s: nested SEAC "
                    "command in glyph %s not allowed",
                    self._font_name,
                    name,
                )
                return
        self._pen.addComponent(name, transformation)


class LimitedT1OutlineExtractor(psCharStrings.T1OutlineExtractor):  # type: ignore[misc]
    """``T1OutlineExtractor`` with the Type 1 subroutine nesting and byte
    limits."""

    font_name: str = ""
    glyph_name: str = ""
    subr_bytes: int = 0

    def reset(self) -> None:
        super().reset()
        self.subr_bytes = 0

    def op_callsubr(self, index: int) -> None:
        # ``callingStack`` holds the glyph charstring plus every subr being
        # executed, so its length minus one is upstream's ``subrNesting``.
        # Upstream only checks a call whose subr number is in range.
        stack = self.operandStack
        subrs = self.subrs
        if stack and subrs is not None:
            operand = stack[-1]
            if isinstance(operand, int) and 0 <= operand < len(subrs):
                if len(self.callingStack) - 1 >= TYPE1_MAX_SUBR_NESTING:
                    raise SubrLimitError(
                        type1_limit_message(self.glyph_name, self.font_name)
                    )
                self.subr_bytes += _subr_byte_length(subrs[operand])
                if self.subr_bytes > TYPE1_MAX_SUBR_BYTES:
                    raise SubrLimitError(
                        type1_bytes_message(self.glyph_name, self.font_name)
                    )
        super().op_callsubr(index)


def type2_width(
    char_string: Any,
    local_subrs: Any,
    global_subrs: Any,
    nominal_width_x: Any,
    default_width_x: Any,
    font_name: str = "",
) -> float:
    """Run the limited Type 2 width extractor over ``char_string``."""
    extractor = LimitedT2WidthExtractor(
        local_subrs, global_subrs, nominal_width_x, default_width_x
    )
    extractor.font_name = font_name or ""
    extractor.execute(char_string)
    return float(extractor.width)


def draw_type2(
    char_string: Any,
    pen: Any,
    font_name: str = "",
    blender: Any = None,
    char_strings: Any = None,
) -> None:
    """Limited equivalent of fontTools ``T2CharString.draw``. Objects that
    are not fontTools Type 2 charstrings (duck-typed drawables) are drawn
    with their own ``draw``. ``char_strings`` are the font's charstrings by
    glyph name, see :class:`LimitedT2OutlineExtractor`."""
    if not isinstance(char_string, psCharStrings.T2CharString) or isinstance(
        char_string, psCharStrings.T1CharString
    ):
        char_string.draw(pen)
        return
    private = char_string.private
    extractor = LimitedT2OutlineExtractor(
        pen,
        getattr(private, "Subrs", []),
        char_string.globalSubrs,
        private.nominalWidthX,
        private.defaultWidthX,
        private,
        blender,
    )
    extractor.font_name = font_name or ""
    extractor.char_strings = char_strings
    extractor.execute(char_string)
    char_string.width = extractor.width


def draw_type1(
    char_string: Any,
    pen: Any,
    glyph_name: str = "",
    font_name: str = "",
    extractor_class: type | None = None,
) -> float:
    """Limited equivalent of fontTools ``T1CharString.draw``. Returns the
    advance width and stores it on the charstring like fontTools does.
    Objects that are not fontTools Type 1 charstrings (duck-typed
    drawables) are drawn with their own ``draw``."""
    if not isinstance(char_string, psCharStrings.T1CharString):
        char_string.draw(pen)
        return float(getattr(char_string, "width", 0.0) or 0.0)
    cls = extractor_class or LimitedT1OutlineExtractor
    extractor = cls(pen, getattr(char_string, "subrs", None))
    extractor.font_name = font_name or ""
    extractor.glyph_name = glyph_name or ""
    extractor.execute(char_string)
    width = extractor.width
    char_string.width = width
    return float(width or 0.0)


class _LimitedCFFGlyph:
    __slots__ = ("_glyph_set", "_name")

    def __init__(self, glyph_set: LimitedGlyphSet, name: str) -> None:
        self._glyph_set = glyph_set
        self._name = name

    def __getattr__(self, attr: str) -> Any:
        # width / lsb / height / tsb and friends come from the real glyph.
        return getattr(self._glyph_set._inner[self._name], attr)

    def draw(self, pen: Any) -> None:
        inner = self._glyph_set._inner
        draw_type2(
            inner.charStrings[self._name],
            pen,
            self._glyph_set._font_name,
            getattr(inner, "blender", None),
            inner.charStrings,
        )

    def drawPoints(self, pen: Any) -> None:  # noqa: N802 (fontTools glyph protocol)
        from fontTools.pens.pointPen import (  # type: ignore[import-untyped]
            SegmentToPointPen,
        )

        self.draw(SegmentToPointPen(pen))


class LimitedGlyphSet:
    """Proxy over a fontTools CFF/CFF2 glyph set whose glyphs draw through
    :func:`draw_type2`. Component lookups made by a pen that was given this
    proxy as its glyph set are limited too."""

    def __init__(self, inner: Any, font_name: str = "") -> None:
        self._inner = inner
        self._font_name = font_name or ""

    def __getitem__(self, name: str) -> _LimitedCFFGlyph:
        # Raise KeyError for an unknown glyph, like the real glyph set.
        if name not in self._inner:
            raise KeyError(name)
        return _LimitedCFFGlyph(self, name)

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


def limited_glyph_set(glyph_set: Any, font_name: str = "") -> Any:
    """Wrap a fontTools glyph set so CFF-flavored glyphs honor the Type 2
    subroutine limits, and ``glyf`` glyphs the PDFBOX-6367 composite limits
    (:class:`~pypdfbox.fontbox.ttf._composite_limits.LimitedGlyfGlyphSet`).
    Other glyph sets and ``None`` are returned unchanged."""
    from pypdfbox.fontbox.ttf._composite_limits import LimitedGlyfGlyphSet

    if glyph_set is None or isinstance(
        glyph_set, (LimitedGlyphSet, LimitedGlyfGlyphSet)
    ):
        return glyph_set
    if getattr(glyph_set, "charStrings", None) is None:
        if getattr(glyph_set, "glyfTable", None) is not None:
            return LimitedGlyfGlyphSet(glyph_set)
        return glyph_set
    return LimitedGlyphSet(glyph_set, font_name)


__all__ = [
    "TYPE1_MAX_SUBR_BYTES",
    "TYPE1_MAX_SUBR_NESTING",
    "TYPE2_MAX_SUBR_BYTES",
    "TYPE2_MAX_SUBR_NESTING",
    "LimitedGlyphSet",
    "LimitedT1OutlineExtractor",
    "LimitedT2OutlineExtractor",
    "LimitedT2WidthExtractor",
    "SubrLimitError",
    "draw_type1",
    "draw_type2",
    "limited_glyph_set",
    "type1_bytes_message",
    "type1_limit_message",
    "type2_bytes_message",
    "type2_limit_message",
]
