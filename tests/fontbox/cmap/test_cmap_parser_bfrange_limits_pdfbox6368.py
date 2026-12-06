"""PDFBOX-6368: limits on the mappings created from bfrange entries."""

import logging

import pytest

from pypdfbox.fontbox.cmap import CMap, CMapParser
from pypdfbox.fontbox.cmap.cmap_parser import (
    MAX_BFRANGE_MAPPINGS,
    MAX_MAPPINGS_PER_BFRANGE,
    _MappingCounter,
)
from pypdfbox.io import RandomAccessReadBuffer


def test_constants() -> None:
    assert MAX_MAPPINGS_PER_BFRANGE == 0x10000
    assert MAX_BFRANGE_MAPPINGS == 4 * 0x10000


def test_huge_bfrange_is_cut_with_one_warning(caplog: pytest.LogCaptureFixture) -> None:
    data = b"1 beginbfrange\n<00000000> <0001ffff> <00000041>\nendbfrange"
    with caplog.at_level(logging.WARNING):
        cmap = CMapParser().parse(data)
    assert cmap.to_unicode_bytes(bytes([0, 0, 0xFF, 0xFF])) is not None
    assert cmap.to_unicode_bytes(bytes([0, 1, 0, 0])) is None
    assert caplog.text.count("bfrange entry spans 131072 codes, only the first 65536") == 1


def test_total_limit_warns_once(caplog: pytest.LogCaptureFixture) -> None:
    data = "6 beginbfrange\n"
    for i in range(6):
        data += f"<000{i}0000> <000{i}ffff> <0000>\n"
    data += "endbfrange"
    with caplog.at_level(logging.WARNING):
        cmap = CMapParser().parse(data.encode("ascii"))
    assert cmap.to_unicode_bytes(bytes([0, 3, 0xFF, 0xFF])) is not None
    assert cmap.to_unicode_bytes(bytes([0, 4, 0, 0])) is None
    assert caplog.text.count("more than 262144 mappings in bfrange entries") == 1


def test_limit_counts_per_cmap_and_spans_bfrange_blocks() -> None:
    block = "".join(
        f"1 beginbfrange\n<000{i}0000> <000{i}ffff> <0000>\nendbfrange\n" for i in range(5)
    )
    parser = CMapParser()
    for _ in range(2):
        # the counter starts again for each parsed CMap
        cmap = parser.parse(block.encode("ascii"))
        assert cmap.to_unicode_bytes(bytes([0, 3, 0, 0])) is not None
        assert cmap.to_unicode_bytes(bytes([0, 4, 0, 0])) is None


def test_limit_applies_to_the_stream_path_too() -> None:
    # A plain RandomAccessRead subclass goes through the byte-by-byte tokenizer.
    class _Plain(RandomAccessReadBuffer):
        pass

    data = "5 beginbfrange\n" + "".join(
        f"<000{i}0000> <000{i}ffff> <0000>\n" for i in range(5)
    ) + "endbfrange"
    cmap = CMapParser().parse(_Plain(data.encode("ascii")))
    assert cmap.to_unicode_bytes(bytes([0, 3, 0xFF, 0xFF])) is not None
    assert cmap.to_unicode_bytes(bytes([0, 4, 0, 0])) is None


def test_array_form_counts_mappings() -> None:
    counter = _MappingCounter()
    counter.count = MAX_BFRANGE_MAPPINGS - 2
    cmap = CMap()
    CMapParser().add_mapping_frombfrange(
        cmap, bytearray(b"\x00\x01"), [b"\x00A", b"\x00B", b"\x00C"], counter=counter
    )
    assert cmap.to_unicode_bytes(b"\x00\x01") == "A"
    assert cmap.to_unicode_bytes(b"\x00\x02") == "B"
    assert cmap.to_unicode_bytes(b"\x00\x03") is None
    assert counter.count == MAX_BFRANGE_MAPPINGS
    assert counter.limit_reported


def test_array_form_stops_at_code_overflow() -> None:
    cmap = CMap()
    CMapParser().add_mapping_frombfrange(cmap, bytearray(b"\xff"), [b"\x00A", b"\x00B"])
    assert cmap.to_unicode_bytes(b"\xff") == "A"
    # the code didn't wrap around to 0
    assert cmap.to_unicode_bytes(b"\x00") is None


@pytest.mark.parametrize("fast", [True, False], ids=["bytearray", "bytes_like"])
def test_count_form_respects_the_budget(fast: bool) -> None:
    counter = _MappingCounter()
    counter.count = MAX_BFRANGE_MAPPINGS - 3
    cmap = CMap()
    start = bytearray(b"\x00\x00")
    token = bytearray(b"\x00A")
    if not fast:
        # memoryview-backed buffers take the byte-wise loop
        start = memoryview(start)  # type: ignore[assignment]
        token = memoryview(token)  # type: ignore[assignment]
    CMapParser().add_mapping_frombfrange(cmap, start, 10, token, counter)  # type: ignore[arg-type]
    assert cmap.to_unicode_bytes(b"\x00\x02") == "C"
    assert cmap.to_unicode_bytes(b"\x00\x03") is None
    assert counter.count == MAX_BFRANGE_MAPPINGS
    assert counter.limit_reported


@pytest.mark.parametrize(
    ("data", "strict", "ok", "after"),
    [
        (b"\x00\xff", False, True, b"\x01\x00"),
        (b"\x00\xff", True, False, b"\x00\xff"),
        (b"\xff", False, False, b"\xff"),
        (b"\xff", True, False, b"\xff"),
        (b"\xff\xff", False, False, b"\xff\x00"),
        (b"\xfe\xff", False, True, b"\xff\x00"),
    ],
)
def test_increment_overflow_of_the_first_byte(
    data: bytes, strict: bool, ok: bool, after: bytes
) -> None:
    buf = bytearray(data)
    assert CMapParser.increment(buf, len(buf) - 1, strict) is ok
    assert bytes(buf) == after


def test_single_byte_destination_does_not_wrap() -> None:
    cmap = CMapParser().parse(b"1 beginbfrange\n<00> <ff> <f0>\nendbfrange")
    assert cmap.to_unicode_bytes(b"\x0f") == "\xff"
    assert cmap.to_unicode_bytes(b"\x10") is None


def test_identity_bfrange_still_maps_all_codes() -> None:
    cmap = CMapParser().parse(b"1 beginbfrange\n<0000> <ffff> <0000>\nendbfrange")
    assert cmap.to_unicode_bytes(b"\xff\xff") == "￿"
    assert cmap.to_unicode_bytes(b"\x12\x34") == "ሴ"
