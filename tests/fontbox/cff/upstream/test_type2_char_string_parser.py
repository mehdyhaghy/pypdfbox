"""Port of upstream ``Type2CharStringParserTest`` from
``fontbox/src/test/java/org/apache/fontbox/cff/Type2CharStringParserTest.java``
(PDFBOX-6308: subroutine nesting limit; PDFBOX-6344: fixed point operand;
PDFBOX-6356: subroutine byte limit; PDFBOX-6415: invalid subroutine calls)."""

import pytest

from pypdfbox.fontbox.cff.char_string_command import CharStringCommand
from pypdfbox.fontbox.cff.type2_char_string_parser import Type2CharStringParser

CALLSUBR = 10
RETURN = 11
ENDCHAR = 14
RMOVETO = 21
CALLGSUBR = 29
# operand 100
NUMBER_100 = 239
# operand -107, which is subroutine 0 in an index with less than 1240 subroutines
SUBR_0 = 32
# largest subroutine number with a single byte operand encoding
MAX_SINGLE_BYTE_SUBR = 214
# operand 0
NUMBER_0 = 139

COMMAND_RMOVETO = CharStringCommand.get_instance(RMOVETO)
COMMAND_ENDCHAR = CharStringCommand.get_instance(ENDCHAR)


def _create_subr_chain(length: int) -> list[bytes]:
    """Creates subroutines where each one calls the next one and the last one
    contains the path."""
    # the subroutine numbers must fit the single byte operand encoding
    assert length - 1 <= MAX_SINGLE_BYTE_SUBR
    subrs = [bytes([SUBR_0 + i, CALLSUBR, RETURN]) for i in range(1, length)]
    subrs.append(bytes([NUMBER_100, NUMBER_100, RMOVETO, RETURN]))
    return subrs


def test_fixed_point_operand() -> None:
    # 255 followed by a 16.16 fixed point number: 0x00018000 = 1.5,
    # 0xFFFE8000 = -1.5 (PDFBOX-6344)
    char_string = bytes(
        [255, 0x00, 0x01, 0x80, 0x00, 255, 0xFF, 0xFE, 0x80, 0x00, RMOVETO, ENDCHAR]
    )
    sequence = Type2CharStringParser("test").parse(char_string, [], None, None)
    assert float(sequence[0]) == 1.5
    assert float(sequence[1]) == -1.5


def test_local_subr_calling_itself() -> None:
    loop = bytes([SUBR_0, CALLSUBR])
    local_subr_index = [loop]
    parser = Type2CharStringParser("test")
    with pytest.raises(OSError):
        parser.parse(loop, [], local_subr_index, "test")


def test_global_subr_calling_itself() -> None:
    loop = bytes([SUBR_0, CALLGSUBR])
    global_subr_index = [loop]
    parser = Type2CharStringParser("test")
    with pytest.raises(OSError):
        parser.parse(loop, global_subr_index, None, "test")


def test_subrs_calling_each_other() -> None:
    first = bytes([SUBR_0 + 1, CALLSUBR])
    second = bytes([SUBR_0, CALLSUBR])
    local_subr_index = [first, second]
    parser = Type2CharStringParser("test")
    with pytest.raises(OSError):
        parser.parse(first, [], local_subr_index, "test")


def test_subrs_nested_up_to_limit() -> None:
    local_subr_index = _create_subr_chain(Type2CharStringParser.MAX_SUBR_NESTING)
    char_string = bytes([SUBR_0, CALLSUBR, ENDCHAR])
    sequence = Type2CharStringParser("test").parse(
        char_string, [], local_subr_index, "test"
    )
    assert sequence == [100, 100, COMMAND_RMOVETO, COMMAND_ENDCHAR]


def test_subrs_nested_beyond_limit() -> None:
    local_subr_index = _create_subr_chain(Type2CharStringParser.MAX_SUBR_NESTING + 1)
    char_string = bytes([SUBR_0, CALLSUBR, ENDCHAR])
    parser = Type2CharStringParser("test")
    with pytest.raises(OSError):
        parser.parse(char_string, [], local_subr_index, "test")


def test_subrs_calling_next_twice() -> None:
    # PDFBOX-6356: each subroutine calls the next one twice: 2^149 calls
    # without a limit for the total work; the chain stays within the nesting
    # limit, so only the limit for the total work stops it
    count = Type2CharStringParser.MAX_SUBR_NESTING - 1
    assert count <= MAX_SINGLE_BYTE_SUBR
    local_subr_index = [
        bytes([SUBR_0 + i + 1, CALLSUBR, SUBR_0 + i + 1, CALLSUBR, RETURN])
        for i in range(count)
    ]
    local_subr_index.append(bytes([RETURN]))
    char_string = bytes([SUBR_0, CALLSUBR, ENDCHAR])
    parser = Type2CharStringParser("test")
    with pytest.raises(OSError):
        parser.parse(char_string, [], local_subr_index, "a")


def test_subr_bytes_limit_per_glyph() -> None:
    # PDFBOX-6356: a subroutine using two thirds of the limit
    length = Type2CharStringParser.MAX_SUBR_BYTES * 2 // 3
    subr = bytes([NUMBER_0] * (length - 1) + [RETURN])
    local_subr_index = [subr]
    call_once = bytes([SUBR_0, CALLSUBR, ENDCHAR])
    call_twice = bytes([SUBR_0, CALLSUBR, SUBR_0, CALLSUBR, ENDCHAR])
    parser = Type2CharStringParser("test")
    # the limit applies to each glyph separately
    parser.parse(call_once, [], local_subr_index, "a")
    parser.parse(call_once, [], local_subr_index, "b")
    # calling it twice within one glyph exceeds the limit
    with pytest.raises(OSError):
        parser.parse(call_twice, [], local_subr_index, "c")


@pytest.mark.parametrize(
    "data",
    [bytes([251, 0, 10]), bytes([33, 10]), bytes([10]), bytes([14, 10])],
    ids=["negative_index", "index_too_large", "no_operand", "command_operand"],
)
def test_pdf_box6415(data: bytes) -> None:
    """A subroutine call without an integer operand, or with an index that is
    out of range."""
    with pytest.raises(OSError, match="invalid-subr-test-font"):
        Type2CharStringParser("invalid-subr-test-font").parse(data, [], [b"\x0b"], "")


def test_empty_subroutine() -> None:
    """PDFBOX-6415: an empty subroutine called with no other data on the
    stack."""
    parser = Type2CharStringParser("invalid-subr-test-font")
    # 32 is the operand -107, i.e. subroutine 0
    assert parser.parse(bytes([SUBR_0, CALLSUBR]), [], [b""], "") == []
    assert parser.parse(bytes([SUBR_0, CALLGSUBR]), [b""], None, "") == []
