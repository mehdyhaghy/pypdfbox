"""PDFBOX-6321: an invalid ASCIIHex nibble decodes as 0, not -1."""

import io

import pytest

from pypdfbox.cos import COSDictionary
from pypdfbox.filter.ascii_hex_decode import ASCIIHexDecode


def _decode(data: bytes) -> bytes:
    out = io.BytesIO()
    ASCIIHexDecode().decode(io.BytesIO(data), out, COSDictionary(), 0)
    return out.getvalue()


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"X3>", b"\x03"),
        (b"2X", b"\x20"),
        (b"XX", b"\x00"),
        (b"4Z 41>", b"\x40\x41"),
        (b"G>", b"\x00"),  # odd trailing bad nibble before EOD
        (b"zz7a", b"\x00\x7a"),
    ],
    ids=["bad_hi", "bad_lo", "both_bad", "bad_then_valid", "bad_eod", "lowercase"],
)
def test_bad_nibble_counts_as_zero(data: bytes, expected: bytes) -> None:
    assert _decode(data) == expected
