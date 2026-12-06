"""Tests for :class:`CoverageTableFormat2`."""

from pypdfbox.fontbox.ttf.table.common.coverage_table_format2 import (
    CoverageTableFormat2,
)
from pypdfbox.fontbox.ttf.table.common.range_record import RangeRecord


def test_glyph_array_built_from_ranges() -> None:
    ranges = (RangeRecord(10, 12, 0), RangeRecord(20, 22, 3))
    table = CoverageTableFormat2(2, ranges)
    assert table.get_glyph_array() == (10, 11, 12, 20, 21, 22)
    assert table.get_size() == 6


def test_inherits_coverage_lookup_semantics() -> None:
    table = CoverageTableFormat2(2, (RangeRecord(10, 12, 0), RangeRecord(20, 22, 3)))
    # Hits land at the flattened index.
    assert table.get_coverage_index(10) == 0
    assert table.get_coverage_index(12) == 2
    assert table.get_coverage_index(20) == 3
    # PDFBOX-6369: a miss is -1 (the ranges are no longer expanded into an
    # array searched with Arrays.binarySearch).
    assert table.get_coverage_index(15) == -1
    assert table.get_coverage_index(0) == -1
    assert table.get_coverage_index(23) == -1


def test_get_range_records_returns_supplied_records() -> None:
    records = (RangeRecord(1, 5, 0), RangeRecord(8, 9, 5))
    table = CoverageTableFormat2(2, records)
    assert table.get_range_records() == records


def test_single_glyph_range() -> None:
    # start == end → exactly one glyph.
    table = CoverageTableFormat2(2, (RangeRecord(42, 42, 0),))
    assert table.get_glyph_array() == (42,)
    assert table.get_coverage_index(42) == 0


def test_to_string_format_matches_upstream() -> None:
    table = CoverageTableFormat2(2, (RangeRecord(1, 3, 0),))
    assert table.to_string() == "CoverageTableFormat2[coverageFormat=2]"


def test_empty_range_list_yields_empty_table() -> None:
    table = CoverageTableFormat2(2, ())
    assert table.get_size() == 0
    assert table.get_glyph_array() == ()
    assert table.get_range_records() == ()


def test_ranges_are_not_expanded() -> None:
    # PDFBOX-6369: 100 ranges each covering every glyph id
    records = tuple(RangeRecord(0, 0xFFFF, 0) for _ in range(100))
    table = CoverageTableFormat2(2, records)
    assert table.get_size() == 100 * 0x10000
    assert table._glyph_array == ()
    # overlapping ranges: the first range covering the glyph wins
    assert table.get_coverage_index(5) == 5
    assert table.get_glyph_id(0x10000 + 7) == 7
    assert table.get_glyph_id(100 * 0x10000 - 1) == 0xFFFF


def test_get_glyph_id_out_of_range() -> None:
    import pytest

    table = CoverageTableFormat2(2, (RangeRecord(10, 12, 0),))
    with pytest.raises(IndexError):
        table.get_glyph_id(3)
    with pytest.raises(IndexError):
        table.get_glyph_id(-1)


def test_empty_and_reversed_ranges_are_skipped() -> None:
    table = CoverageTableFormat2(
        2, (RangeRecord(10, 12, 0), RangeRecord(30, 20, 3), RangeRecord(40, 41, 3))
    )
    assert table.get_size() == 5
    assert table.get_glyph_array() == (10, 11, 12, 40, 41)
    assert table.get_coverage_index(41) == 4
    assert table.get_coverage_index(25) == -1


def test_unsorted_ranges_are_searched_linearly() -> None:
    table = CoverageTableFormat2(2, (RangeRecord(20, 22, 0), RangeRecord(10, 12, 3)))
    assert table.get_coverage_index(21) == 1
    assert table.get_coverage_index(11) == 4
    assert table.get_coverage_index(15) == -1
    assert table.get_glyph_id(3) == 10


def test_get_range_records_as_array_deprecated() -> None:
    import pytest

    from pypdfbox.fontbox.ttf.table.common.coverage_table_format2 import (
        CoverageTableFormat2,
    )
    from pypdfbox.fontbox.ttf.table.common.range_record import RangeRecord

    with pytest.warns(DeprecationWarning, match="3.0"):
        out = CoverageTableFormat2.get_range_records_as_array(
            [RangeRecord(2, 4, 0), RangeRecord(7, 7, 3)]
        )
    assert out == (2, 3, 4, 7)
