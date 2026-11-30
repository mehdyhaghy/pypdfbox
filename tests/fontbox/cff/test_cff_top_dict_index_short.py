"""PDFBOX-6328: a Top DICT INDEX with fewer entries than the Name INDEX.

Upstream added an explicit check to ``CFFParser``. pypdfbox parses CFF
through fontTools, which already fails on this input; these tests pin
that the failure still surfaces the way upstream's does.
"""

import struct

import pytest

from pypdfbox.fontbox.cff.cff_parser import CFFParser


def _index(items: list[bytes]) -> bytes:
    if not items:
        return struct.pack(">H", 0)
    offsets = [1]
    for item in items:
        offsets.append(offsets[-1] + len(item))
    return struct.pack(">HB", len(items), 1) + bytes(offsets) + b"".join(items)


# header, Name INDEX with two fonts, Top DICT INDEX with one (empty) entry,
# empty String INDEX and Global Subr INDEX
_DATA = bytes([1, 0, 4, 1]) + _index([b"A", b"B"]) + _index([b""]) + _index([]) + _index([])


class _Headers:
    def __init__(self) -> None:
        self.error: str | None = None

    def set_error(self, message: str) -> None:
        self.error = message


def test_parse_raises_os_error() -> None:
    with pytest.raises(OSError):
        CFFParser().parse(_DATA)


def test_parse_first_sub_font_ros_sets_error() -> None:
    headers = _Headers()
    CFFParser().parse_first_sub_font_ros(_DATA, headers)
    assert headers.error
