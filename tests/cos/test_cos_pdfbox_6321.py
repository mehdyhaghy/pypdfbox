"""PDFBOX-6321 regressions in ``pypdfbox.cos``."""

from pypdfbox.cos import COSArray, COSInteger, COSName, COSObject, COSString


def test_name_string_list_skips_other_types() -> None:
    arr = COSArray(
        [
            COSName.get_pdf_name("A"),
            COSString("s"),
            COSInteger.get(1),
            COSObject(1, 0, resolved=COSName.get_pdf_name("B")),
        ]
    )
    assert arr.to_cos_name_string_list() == ["A", "B"]


def test_string_string_list_skips_other_types() -> None:
    arr = COSArray(
        [
            COSString("a"),
            COSName.get_pdf_name("N"),
            COSObject(1, 0, resolved=COSString("b")),
        ]
    )
    assert arr.to_cos_string_string_list() == ["a", "b"]


def test_parse_hex_ignores_leading_and_trailing_whitespace() -> None:
    assert COSString.parse_hex(" 3432 ").get_string() == "42"
    assert COSString.parse_hex("\t414243\n").get_bytes() == b"ABC"
