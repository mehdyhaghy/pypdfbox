"""PDFBOX-6356 limit on the total subroutine bytes per glyph, enforced on the
fontTools-backed charstring interpreters that draw glyphs and read widths.

Upstream limits the bytes in ``Type1CharStringParser`` /
``Type2CharStringParser``; pypdfbox interprets glyphs with fontTools, so
``fontbox/cff/_subr_limits.py`` applies the same rule there.
"""

import pytest
from fontTools.misc.psCharStrings import T1CharString, T2CharString

from pypdfbox.fontbox.cff import _subr_limits
from pypdfbox.fontbox.cff._subr_limits import SubrLimitError, _subr_byte_length
from pypdfbox.fontbox.cff.type1_char_string_parser import MAX_SUBR_BYTES as T1_BYTES
from pypdfbox.fontbox.cff.type2_char_string_parser import MAX_SUBR_BYTES as T2_BYTES
from tests.fontbox.cff.test_subr_limits_fonttools_pdfbox6308 import (
    CALLSUBR,
    ENDCHAR,
    RETURN,
    T2_SUBR_0,
    _font,
    _type1_font,
)

NUMBER_0 = 139


def test_limits_are_the_upstream_values() -> None:
    assert T1_BYTES == 1 << 20
    assert T2_BYTES == 1 << 20
    assert _subr_limits.TYPE1_MAX_SUBR_BYTES == T1_BYTES
    assert _subr_limits.TYPE2_MAX_SUBR_BYTES == T2_BYTES


def test_type2_subrs_calling_next_twice_stop() -> None:
    # Each subr calls the next one twice: 2^149 calls without the byte limit,
    # and the chain stays within the nesting limit.
    count = _subr_limits.TYPE2_MAX_SUBR_NESTING - 1
    subrs = [
        bytes([T2_SUBR_0 + i + 1, CALLSUBR, T2_SUBR_0 + i + 1, CALLSUBR, RETURN])
        for i in range(count)
    ]
    subrs.append(bytes([RETURN]))
    font = _font(glyphs={"A": bytes([T2_SUBR_0, CALLSUBR, ENDCHAR])}, local_subrs=subrs)
    msg = rf"Subroutines exceed the limit of {T2_BYTES} bytes in font T"
    with pytest.raises(SubrLimitError, match=msg):
        font.get_path("A")


def test_type2_bytes_are_counted_per_glyph(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_subr_limits, "TYPE2_MAX_SUBR_BYTES", 30)
    subr = bytes([NUMBER_0] * 19 + [RETURN])  # 20 bytes
    font = _font(
        glyphs={
            "A": bytes([T2_SUBR_0, CALLSUBR, ENDCHAR]),
            "B": bytes([T2_SUBR_0, CALLSUBR, ENDCHAR]),
            "C": bytes([T2_SUBR_0, CALLSUBR, T2_SUBR_0, CALLSUBR, ENDCHAR]),
        },
        local_subrs=[subr],
    )
    # the limit applies to each glyph separately, and the subr keeps its
    # length after fontTools decompiles it
    font.get_path("A")
    font.get_path("B")
    with pytest.raises(OSError, match="exceed the limit of 30 bytes"):
        font.get_path("C")
    with pytest.raises(OSError, match="exceed the limit of 30 bytes"):
        font.get_width("C")
    assert font.get_width("A") == 0.0


def test_type1_subrs_calling_next_twice_stop() -> None:
    count = 64
    subrs = [
        T1CharString(program=[i, "callsubr", i, "callsubr", "return"])
        for i in range(1, count + 1)
    ]
    subrs.append(T1CharString(program=["return"]))
    glyph = T1CharString(program=[0, 500, "hsbw", 0, "callsubr", "endchar"], subrs=subrs)
    font = _type1_font({"a": glyph})
    msg = rf"Subroutines exceed the limit of {T1_BYTES} bytes in glyph 'a' of font T1"
    with pytest.raises(SubrLimitError, match=msg):
        font.get_path("a")


def test_type1_bytes_are_counted_per_glyph(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_subr_limits, "TYPE1_MAX_SUBR_BYTES", 30)
    # 20 bytes of bytecode: 18 single byte zeros, then a zero and return
    subr = T1CharString(bytecode=bytes([NUMBER_0] * 19 + [RETURN]))
    subrs = [subr]
    once = T1CharString(program=[0, 500, "hsbw", 0, "callsubr", "endchar"], subrs=subrs)
    twice = T1CharString(
        program=[0, 500, "hsbw", 0, "callsubr", 0, "callsubr", "endchar"], subrs=subrs
    )
    font = _type1_font({"a": once, "c": twice})
    assert font.get_width("a") == 500.0
    assert font.get_width("a") == 500.0
    with pytest.raises(OSError, match="exceed the limit of 30 bytes in glyph 'c'"):
        font.get_path("c")


def test_subr_byte_length() -> None:
    t2 = T2CharString(bytecode=bytes([NUMBER_0, NUMBER_0, RETURN]))
    assert _subr_byte_length(t2) == 3
    t2.decompile()
    assert t2.bytecode is None
    # remembered from before decompilation
    assert _subr_byte_length(t2) == 3
    # program-only charstrings are measured by compiling a copy
    t1 = T1CharString(program=[0, 0, "return"])
    assert _subr_byte_length(t1) == 3
    assert t1.bytecode is None
    assert _subr_byte_length(T1CharString()) == 0
