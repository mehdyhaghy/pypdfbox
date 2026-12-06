import pytest

from pypdfbox.cos import (
    COSArray,
    COSBoolean,
    COSDictionary,
    COSFloat,
    COSInteger,
    COSName,
    COSNull,
    COSString,
)
from pypdfbox.io import RandomAccessReadBuffer
from pypdfbox.pdfparser import PDFParseError
from pypdfbox.pdfparser.pdf_stream_parser import Operator, PDFStreamParser


def parser(data: bytes) -> PDFStreamParser:
    return PDFStreamParser(RandomAccessReadBuffer(data))


def tokens(data: bytes) -> list[object]:
    return list(parser(data).tokens())


# ---------- basic operands + operators ----------


def test_single_operator_with_operands() -> None:
    toks = tokens(b"100 200 m")
    assert len(toks) == 3
    assert isinstance(toks[0], COSInteger) and toks[0].value == 100
    assert isinstance(toks[1], COSInteger) and toks[1].value == 200
    assert isinstance(toks[2], Operator) and toks[2].name == "m"


def test_begin_end_text_block() -> None:
    toks = tokens(b"BT /F1 12 Tf (hello) Tj ET")
    assert [type(t).__name__ for t in toks] == [
        "Operator",
        "COSName",
        "COSInteger",
        "Operator",
        "COSString",
        "Operator",
        "Operator",
    ]
    assert isinstance(toks[0], Operator) and toks[0].name == "BT"
    assert toks[1] is COSName.get_pdf_name("F1")
    assert isinstance(toks[2], COSInteger) and toks[2].value == 12
    assert isinstance(toks[3], Operator) and toks[3].name == "Tf"
    assert isinstance(toks[4], COSString) and toks[4].get_bytes() == b"hello"
    assert isinstance(toks[5], Operator) and toks[5].name == "Tj"
    assert isinstance(toks[6], Operator) and toks[6].name == "ET"


def test_numeric_and_name_operands_mixed() -> None:
    toks = tokens(b"0.5 0.5 0.5 /Pattern cs /P1 scn")
    assert isinstance(toks[0], COSFloat) and toks[0].value == 0.5
    assert isinstance(toks[3], COSName) and toks[3].get_name() == "Pattern"
    assert isinstance(toks[4], Operator) and toks[4].name == "cs"
    assert isinstance(toks[5], COSName) and toks[5].get_name() == "P1"
    assert isinstance(toks[6], Operator) and toks[6].name == "scn"


def test_literal_and_hex_string_operands() -> None:
    toks = tokens(b"(plain) Tj <48656C6C6F> Tj")
    assert isinstance(toks[0], COSString) and toks[0].get_bytes() == b"plain"
    assert isinstance(toks[1], Operator) and toks[1].name == "Tj"
    assert isinstance(toks[2], COSString) and toks[2].get_bytes() == b"Hello"
    assert isinstance(toks[3], Operator) and toks[3].name == "Tj"


def test_array_operand() -> None:
    toks = tokens(b"[(a) -2 (b)] TJ")
    assert isinstance(toks[0], COSArray)
    items = toks[0].to_list()
    assert isinstance(items[0], COSString) and items[0].get_bytes() == b"a"
    assert isinstance(items[1], COSInteger) and items[1].value == -2
    assert isinstance(items[2], COSString) and items[2].get_bytes() == b"b"
    assert isinstance(toks[1], Operator) and toks[1].name == "TJ"


def test_dict_operand() -> None:
    toks = tokens(b"<< /A 1 >> def")
    assert isinstance(toks[0], COSDictionary)
    assert toks[0].get_int("A") == 1
    assert isinstance(toks[1], Operator) and toks[1].name == "def"


def test_unterminated_dictionary_recovers_partial_at_eof() -> None:
    # Upstream PDFBox's content-stream parser inherits BaseParser's lenient
    # dictionary parse: a dictionary truncated at EOF (no closing ``>>``)
    # yields the name/value pairs gathered so far, not a parse error
    # (oracle: StreamParserFuzzProbe ``unbalanced_dict_open``, wave 1528).
    p = parser(b"q << /A 1 /B 2")
    toks = p.parse()
    assert len(toks) == 2
    assert isinstance(toks[0], Operator) and toks[0].name == "q"
    assert isinstance(toks[1], COSDictionary)
    assert toks[1].get_int("A") == 1
    assert toks[1].get_int("B") == 2


def test_unterminated_array_recovers_partial_at_eof() -> None:
    # Same leniency for arrays: a content stream ending mid-array (no closing
    # ``]``) yields the elements gathered so far (oracle:
    # StreamParserFuzzProbe ``unbalanced_array_open``, wave 1528).
    p = parser(b"q [1 2 3")
    toks = p.parse()
    assert len(toks) == 2
    assert isinstance(toks[0], Operator) and toks[0].name == "q"
    assert isinstance(toks[1], COSArray)
    assert [e.value for e in toks[1]] == [1, 2, 3]


def test_apostrophe_text_show_operator() -> None:
    toks = tokens(b"(line) '")
    assert isinstance(toks[0], COSString)
    assert isinstance(toks[1], Operator) and toks[1].name == "'"


def test_quote_text_show_operator() -> None:
    toks = tokens(b'5 10 (line) "')
    assert isinstance(toks[0], COSInteger) and toks[0].value == 5
    assert isinstance(toks[1], COSInteger) and toks[1].value == 10
    assert isinstance(toks[2], COSString)
    assert isinstance(toks[3], Operator) and toks[3].name == '"'


def test_boolean_and_null_operands() -> None:
    toks = tokens(b"true false null Tj")
    assert toks[0] is COSBoolean.TRUE
    assert toks[1] is COSBoolean.FALSE
    assert toks[2] is COSNull.NULL
    assert isinstance(toks[3], Operator) and toks[3].name == "Tj"


def test_b_star_and_f_star_operators() -> None:
    toks = tokens(b"B* f* n")
    ops = [t for t in toks if isinstance(t, Operator)]
    assert len(ops) == len(toks)
    assert [op.name for op in ops] == ["B*", "f*", "n"]


def test_d0_and_d1_type3_operators() -> None:
    toks = tokens(b"100 0 d0 100 200 0 0 800 800 d1")
    # d0 operator carries the embedded '0' digit per PDFBox readOperator quirk.
    assert any(isinstance(t, Operator) and t.name == "d0" for t in toks)
    assert any(isinstance(t, Operator) and t.name == "d1" for t in toks)


def test_uppercase_i_operator_throws_and_closes() -> None:
    # Upstream PDFStreamParser ``case 'I'`` reads EXACTLY two raw bytes and
    # compares the pair to ``ID``. ``"I "`` (I + space) != ``ID`` so the parser
    # closes itself and raises IOException — it does NOT degrade ``I`` into a
    # standalone operator. Verified against the PDFBox 3.0.7 source
    # (PDFStreamParser.java ``case 'I'``). Wave 1574 convergence fix.
    parser = PDFStreamParser.from_bytes(b"I Q")
    with pytest.raises(PDFParseError):
        parser.parse_next_token()
    assert parser.is_closed()


def test_id_followed_by_nonspace_starts_inline_image_data() -> None:
    # Wave 1517 (PDFBOX-1751): readOperator terminates the operator the instant
    # the buffer reads exactly "ID", even when the next byte is non-whitespace.
    # So "IDx..." is the inline-image-data operator ID whose payload runs to EI
    # (here EOF, no EI) — NOT a regular operator named "IDx". Verified against
    # the live PDFBox 3.0.7 jar by InlineImageFuzzProbe.
    toks = tokens(b"IDx Q")
    assert len(toks) == 1
    assert isinstance(toks[0], Operator) and toks[0].name == "ID"


def test_close_bracket_returns_cosnull() -> None:
    # Stray ']' becomes COSNull.NULL (matches upstream PDFBox).
    toks = tokens(b"]")
    assert toks == [COSNull.NULL]


# ---------- inline images ----------


def test_inline_image_basic() -> None:
    # Per PDFBox: when ``BI`` is parsed it consumes the parameter dict and
    # the trailing ``ID``-data block, and the resulting ``BI`` operator
    # carries both ``image_parameters`` and ``image_data`` — the
    # intermediate ``ID`` token is absorbed.
    raw = b"BI /W 10 /H 1 /BPC 8 ID\n0123456789\nEI Q"
    toks = tokens(raw)
    assert isinstance(toks[0], Operator) and toks[0].name == "BI"
    params = toks[0].image_parameters
    assert isinstance(params, COSDictionary)
    assert params.get_int("W") == 10
    assert params.get_int("H") == 1
    assert params.get_int("BPC") == 8
    # Captured bytes are everything from the byte after the ``ID``-newline
    # separator up to (but not including) the terminating ``EI``. The LF
    # immediately before ``EI`` is part of the image data.
    assert toks[0].image_data == b"0123456789\n"
    assert isinstance(toks[1], Operator) and toks[1].name == "Q"


def test_inline_image_payload_can_contain_ei_bytes() -> None:
    # 'EI' embedded in the image bytes must NOT terminate the segment;
    # the real terminator is 'EI' followed by whitespace + plausible op.
    raw = b"BI /W 5 /H 1 /BPC 8 ID\n12EI5EI Q"
    toks = tokens(raw)
    assert isinstance(toks[0], Operator) and toks[0].name == "BI"
    assert toks[0].image_data == b"12EI5"
    assert isinstance(toks[1], Operator) and toks[1].name == "Q"


def test_inline_image_premature_eof_keeps_trailing_bytes() -> None:
    # PDFBOX-6351: unterminated inline image data keeps its last two bytes.
    toks = tokens(b"BI /W 6 /H 1 /BPC 8 ID\nabcdef")
    assert isinstance(toks[0], Operator) and toks[0].name == "BI"
    assert toks[0].image_data == b"abcdef"


def test_inline_image_premature_eof_after_ei_drops_ei() -> None:
    # A trailing ``EI`` at EOF is the terminator, not image data.
    toks = tokens(b"BI /W 3 /H 1 /BPC 8 ID\nabcEI")
    assert toks[0].image_data == b"abc"


def test_inline_image_single_byte_premature_eof() -> None:
    # Upstream writes the EOF marker (-1) through
    # ``ByteArrayOutputStream.write(int)``, which keeps the low 8 bits.
    toks = tokens(b"BI /W 1 /H 1 /BPC 8 ID\nx")
    assert toks[0].image_data == b"x\xff"


def test_nested_bi_raises() -> None:
    with pytest.raises(PDFParseError):
        tokens(b"BI /W 1 BI")


# ---------- whitespace & comments ----------


def test_comments_between_tokens() -> None:
    raw = b"100 % first coord\n 200 % second\n m"
    toks = tokens(raw)
    assert len(toks) == 3
    assert isinstance(toks[0], COSInteger) and toks[0].value == 100
    assert isinstance(toks[1], COSInteger) and toks[1].value == 200
    assert isinstance(toks[2], Operator) and toks[2].name == "m"


def test_extra_whitespace_between_tokens() -> None:
    toks = tokens(b"   1\t2\r\n3   m\n")
    assert [type(t).__name__ for t in toks] == [
        "COSInteger",
        "COSInteger",
        "COSInteger",
        "Operator",
    ]


def test_empty_stream_yields_no_tokens() -> None:
    assert tokens(b"") == []
    assert tokens(b"   \n  ") == []


def test_parse_returns_full_token_list() -> None:
    p = parser(b"q 1 0 0 1 0 0 cm Q")
    out = p.parse()
    names = [t.name for t in out if isinstance(t, Operator)]
    assert names == ["q", "cm", "Q"]


def test_parse_next_token_returns_none_at_eof() -> None:
    p = parser(b"q")
    assert isinstance(p.parse_next_token(), Operator)
    assert p.parse_next_token() is None


# ---------- numeric quirks ----------


def test_isolated_plus_returns_null() -> None:
    # PDFBOX-5906 — isolated '+' yields COSNull.
    toks = tokens(b"+ Tj")
    assert toks[0] is COSNull.NULL
    assert isinstance(toks[1], Operator) and toks[1].name == "Tj"


def test_double_negative_collapses() -> None:
    # PDFBox quirk: a double negative consumes the second '-' but keeps
    # the first sign — so ``--5`` parses as ``-5`` (not ``+5``). Matches
    # Adobe Reader behaviour per the upstream comment.
    toks = tokens(b"--5 Tj")
    assert isinstance(toks[0], COSInteger) and toks[0].value == -5


def test_dash_inside_number_dropped() -> None:
    # PDFBOX-4064 — internal '-' is silently discarded.
    toks = tokens(b"1-2 Tj")
    assert isinstance(toks[0], COSInteger) and toks[0].value == 12


# ---------- alternate constructors / lifecycle ----------


def test_from_bytes_constructor_parses_same_as_buffer() -> None:
    raw = b"100 200 m"
    via_factory = PDFStreamParser.from_bytes(raw).parse()
    via_buffer = parser(raw).parse()
    assert len(via_factory) == len(via_buffer) == 3
    assert isinstance(via_factory[2], Operator) and via_factory[2].name == "m"
    assert isinstance(via_buffer[2], Operator) and via_buffer[2].name == "m"


def test_close_is_idempotent_and_marks_closed() -> None:
    p = PDFStreamParser.from_bytes(b"q Q")
    assert not p.is_closed()
    p.parse()
    p.close()
    assert p.is_closed()
    # Second close must be a no-op, not raise.
    p.close()
    assert p.is_closed()


def test_is_closed_initially_false_after_construction() -> None:
    p = parser(b"q Q")
    assert p.is_closed() is False


# ---------- public wrappers for upstream private helpers ----------


def test_read_operator_returns_keyword_string() -> None:
    # Public mirror of upstream's private ``readOperator()`` — returns the
    # raw keyword text without singleton-wrapping it as an Operator.
    p = parser(b"  cm 1 0 0 1 0 0")
    kw = p.read_operator()
    assert kw == "cm"


def test_read_operator_picks_up_d0_type3_quirk() -> None:
    # Type 3 glyph operator ``d0`` carries the embedded digit per the
    # PDFBox readOperator quirk — the public wrapper preserves that.
    p = parser(b"d0 100 0 d1")
    assert p.read_operator() == "d0"


def test_has_no_following_bin_data_public_alias_matches_private() -> None:
    # The public wrapper must behave identically to the private helper
    # and must preserve the read cursor (PDFBox's heuristic rewinds).
    p = parser(b"      Q     ")
    pos_before = p.get_position()
    public = p.has_no_following_bin_data()
    pos_after = p.get_position()
    assert pos_before == pos_after
    # ``Q`` followed by whitespace is one of the recognised operator
    # tokens, so the probe must report "no binary follows".
    assert public is True


def test_has_no_following_bin_data_detects_binary_payload() -> None:
    # A high-bit byte mid-probe must trip the heuristic.
    p = parser(b"\xff\xfe\xfd\xfc\xfb\xfa\xf9\xf8\xf7\xf6")
    assert p.has_no_following_bin_data() is False


# ---------- Operator.to_string parity ----------


def test_operator_to_string_matches_repr_and_str() -> None:
    # Java's ``toString()`` is the canonical string form. ``to_string``
    # is a snake_case alias exposed for ports of upstream callers that
    # spell the call explicitly; it must agree with both ``str`` and
    # ``repr`` on the ``"PDFOperator{<name>}"`` shape.
    op = Operator.get_operator("Tj")
    assert op.to_string() == "PDFOperator{Tj}"
    assert op.to_string() == str(op)
    assert op.to_string() == repr(op)


def test_operator_to_string_for_inline_image_operators() -> None:
    bi = Operator.get_operator("BI")
    id_op = Operator.get_operator("ID")
    assert bi.to_string() == "PDFOperator{BI}"
    assert id_op.to_string() == "PDFOperator{ID}"


def test_operator_to_string_after_image_data_attached() -> None:
    # Image bytes participate in equality but never in ``toString`` —
    # mirror upstream which prints the keyword only.
    op = Operator("ID")
    op.set_image_data(b"\x00\x01\x02")
    assert op.to_string() == "PDFOperator{ID}"
