"""Ported from ``fontbox/src/test/java/org/apache/fontbox/ttf/TestCMapSubtable.java``.

Both upstream cases require font binaries that PDFBox's Maven build
downloads on demand into ``target/fonts``. The fonts are **not** part of
the Apache-2.0-licensed source tree and we cannot redistribute them
under pypdfbox's Apache-2.0 license:

* ``NotoSansSC-Regular.otf`` (PDFBOX-5328) — Noto Sans SC ships under the
  SIL Open Font License 1.1 (incompatible with re-licensing under
  Apache-2.0; we'd have to ship a separate LICENSE/NOTICE per font).
  Upstream pulls it from
  ``https://issues.apache.org/jira/secure/attachment/13036376/NotoSansSC-Regular.otf``
  at build time (see ``fontbox/pom.xml``).
* ``ipag.ttf`` (PDFBOX-4106) — distributed under the IPA Font License,
  which permits redistribution only as the original archive (not as a
  single file extracted out of ``ipag00303.zip``). Upstream downloads it
  from ``https://moji.or.jp/wp-content/ipafont/IPAfont/ipag00303.zip``.

Both fixtures stay out of the repository. The skip reasons below name the
licensing blocker so future audits don't re-open this question. Synthetic
equivalents covering the same code paths live in
``tests/fontbox/ttf/test_cmap_subtable.py``
(see ``test_format_6_multiple_char_codes_to_same_glyph_returns_sorted_list``
which exercises the same multi-encoding ``get_char_codes`` path that the
PDFBOX-5328 test pins down).

The PDFBOX-6370 overlapping-group cases build their subtables in memory
and are ported below.
"""

import struct

import pytest

from pypdfbox.fontbox.ttf.cmap_subtable import CmapSubtable
from pypdfbox.fontbox.ttf.ttf_data_stream import RandomAccessReadDataStream, TTFDataStream


@pytest.mark.skip(
    reason="PDFBOX-5328 needs NotoSansSC-Regular.otf (SIL OFL 1.1) — "
    "cannot redistribute under Apache-2.0; upstream downloads it at "
    "build time, see fontbox/pom.xml"
)
def test_pdfbox_5328() -> None:
    """Multiple character codes must resolve to the same gid (PDFBox-5328).

    Ported from ``TestCMapSubtable#testPDFBox5328()``.
    """


@pytest.mark.skip(
    reason="PDFBOX-4106 needs ipag.ttf (IPA Font License — archive-only "
    "redistribution); upstream downloads ipag00303.zip at build time, "
    "see fontbox/pom.xml"
)
def test_vertical_substitution() -> None:
    """Vertical substitution flips selected gids (PDFBox-4106).

    Ported from ``TestCMapSubtable#testVerticalSubstitution()``.
    """


def _create_data_stream(data: bytes) -> TTFDataStream:
    return RandomAccessReadDataStream(data)


def test_format13_overlapping_groups() -> None:
    """Two format 13 groups for all character codes, the second one starts
    again at 0. The second group exceeds the number of character codes and is
    ignored (PDFBOX-6370)."""
    data = struct.pack(">I", 2)  # numGroups
    data += struct.pack(">III", 0, 0x10FFFE, 1)  # start, end, glyphID
    data += struct.pack(">III", 0, 0x10FFFF, 2)
    cmap_subtable = CmapSubtable()
    cmap_subtable.process_subtype13(_create_data_stream(data), 10)
    assert cmap_subtable.get_glyph_id(0) == 1
    assert cmap_subtable.get_glyph_id(0x10FFFF) == 0


def test_format12_overlapping_groups() -> None:
    """Same as :func:`test_format13_overlapping_groups` for format 12."""
    data = struct.pack(">I", 2)  # numGroups
    data += struct.pack(">III", 0, 0x10FFFE, 0)  # start, end, startGlyphID
    data += struct.pack(">III", 0, 0x10FFFF, 5)
    cmap_subtable = CmapSubtable()
    cmap_subtable.process_subtype12(_create_data_stream(data), 10)
    assert cmap_subtable.get_glyph_id(0) == 0
    assert cmap_subtable.get_glyph_id(9) == 9


def test_format4_overlapping_segments() -> None:
    """18 format 4 segments that all map the codes 0 to 65534. 17 of them map
    1114095 codes, the 18th exceeds the number of character codes and is
    ignored (PDFBOX-6370)."""
    seg_count = 18
    data = struct.pack(">HHHH", seg_count * 2, 0, 0, 0)
    data += struct.pack(">H", 65534) * seg_count  # endCode
    data += struct.pack(">H", 0)  # reservedPad
    data += struct.pack(">H", 0) * seg_count  # startCode
    data += b"".join(struct.pack(">H", i) for i in range(seg_count))  # idDelta
    data += struct.pack(">H", 0) * seg_count  # idRangeOffset
    cmap_subtable = CmapSubtable()
    cmap_subtable.process_subtype4(_create_data_stream(data), 100)
    assert cmap_subtable.get_glyph_id(0) == 16
