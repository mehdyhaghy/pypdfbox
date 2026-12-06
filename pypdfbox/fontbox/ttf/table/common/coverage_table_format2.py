"""OpenType Coverage Table — Format 2 (range-based).

Mirrors ``org.apache.fontbox.ttf.table.common.CoverageTableFormat2``
(upstream ``CoverageTableFormat2.java``).
"""

import bisect
import warnings
from collections.abc import Sequence

from .coverage_table_format1 import CoverageTableFormat1
from .range_record import RangeRecord

_INTEGER_MAX_VALUE = 0x7FFFFFFF


class CoverageTableFormat2(CoverageTableFormat1):
    """Coverage table — format 2 (range records).

    PDFBOX-6369: the ranges aren't expanded into a glyph array, as each
    range record can cover 65536 glyphs. The coverage index of a glyph is
    its position in the concatenation of all ranges.
    """

    def __init__(
        self, coverage_format: int, range_records: Sequence[RangeRecord]
    ) -> None:
        super().__init__(coverage_format, ())
        records = tuple(range_records)
        self._range_records: tuple[RangeRecord, ...] = records
        starts: list[int] = []
        ends: list[int] = []
        indices: list[int] = []
        index = 0
        is_sorted = True
        for record in records:
            start = record.start_glyph_id
            end = record.end_glyph_id
            if end < start or index + end - start + 1 > _INTEGER_MAX_VALUE:
                # empty range, or the indices would overflow
                continue
            if starts and start <= ends[-1]:
                # the specification requires sorted ranges without overlaps
                is_sorted = False
            starts.append(start)
            ends.append(end)
            indices.append(index)
            index += end - start + 1
        self._start_glyph_ids: tuple[int, ...] = tuple(starts)
        self._end_glyph_ids: tuple[int, ...] = tuple(ends)
        self._start_indices: tuple[int, ...] = tuple(indices)
        self._size = index
        self._sorted = is_sorted

    def get_range_records(self) -> tuple[RangeRecord, ...]:
        """Mirror ``getRangeRecords()``."""
        return self._range_records

    def get_coverage_index(self, gid: int) -> int:
        """Mirror ``getCoverageIndex(int)``: the position of ``gid`` in the
        concatenation of all ranges, or -1 when no range covers it."""
        starts = self._start_glyph_ids
        ends = self._end_glyph_ids
        if self._sorted:
            # the range starting at or before the glyph
            rng = bisect.bisect_right(starts, gid) - 1
            if rng >= 0 and gid <= ends[rng]:
                return self._start_indices[rng] + gid - starts[rng]
            return -1
        for rng, start in enumerate(starts):
            if start <= gid <= ends[rng]:
                return self._start_indices[rng] + gid - start
        return -1

    def get_glyph_id(self, index: int) -> int:
        """Mirror ``getGlyphId(int)``; raises ``IndexError`` (upstream
        ``ArrayIndexOutOfBoundsException``) for an index outside the
        ranges."""
        if index < 0 or index >= self._size:
            raise IndexError(index)
        # the range starting at or before the index
        rng = bisect.bisect_right(self._start_indices, index) - 1
        return self._start_glyph_ids[rng] + index - self._start_indices[rng]

    def get_size(self) -> int:
        """Mirror ``getSize()``."""
        return self._size

    def get_glyph_array(self) -> tuple[int, ...]:
        """Mirror ``getGlyphArray()``: the glyph ids of all ranges, created
        with each call."""
        glyph_array: list[int] = []
        for start, end in zip(self._start_glyph_ids, self._end_glyph_ids, strict=True):
            glyph_array.extend(range(start, end + 1))
        return tuple(glyph_array)

    @staticmethod
    def get_range_records_as_array(
        range_records: Sequence[RangeRecord],
    ) -> tuple[int, ...]:
        """Flatten every range into its inclusive glyph ids (deprecated).

        Upstream removed the private ``getRangeRecordsAsArray`` in
        PDFBOX-6369 because a crafted table can expand to millions of
        entries. pypdfbox 2.x keeps it with a :class:`DeprecationWarning`;
        3.0 will remove it. Use :meth:`get_glyph_array` instead.
        """
        warnings.warn(
            "CoverageTableFormat2.get_range_records_as_array() is deprecated "
            "and will be removed in pypdfbox 3.0 (PDFBOX-6369)",
            DeprecationWarning,
            stacklevel=2,
        )
        glyph_ids: list[int] = []
        for record in range_records:
            glyph_ids.extend(range(record.start_glyph_id, record.end_glyph_id + 1))
        return tuple(glyph_ids)

    def to_string(self) -> str:
        """Mirror ``toString()``.

        Format: ``CoverageTableFormat2[coverageFormat=<n>]`` — upstream
        does not list the range records here, matching by design.
        """
        return f"CoverageTableFormat2[coverageFormat={self.get_coverage_format()}]"

    def __str__(self) -> str:
        return self.to_string()


__all__ = ["CoverageTableFormat2"]
