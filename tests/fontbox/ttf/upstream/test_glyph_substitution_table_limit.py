"""Port of upstream ``GlyphSubstitutionTableLimitTest`` from
``fontbox/src/test/java/org/apache/fontbox/ttf/GlyphSubstitutionTableLimitTest.java``
(PDFBOX-6369: avoid excessive memory use when reading GSUB tables).

Upstream reads the table directly with ``GlyphSubstitutionTable.read``;
pypdfbox decodes GSUB through fontTools, so each table is wrapped in a
minimal font and read with ``TrueTypeFont.get_gsub``.
"""

import tracemalloc

from pypdfbox.fontbox.ttf.glyph_substitution_table import GlyphSubstitutionTable
from pypdfbox.fontbox.ttf.open_type_script import OpenTypeScript
from pypdfbox.fontbox.ttf.true_type_font import TrueTypeFont
from tests.fontbox.ttf._gsub_font import (
    create_shared_ligature_set_gsub,
    create_single_substitution_gsub,
    font_with_gsub,
)


def _read_table(data: bytes) -> GlyphSubstitutionTable:
    table = TrueTypeFont.from_bytes(font_with_gsub(data)).get_gsub()
    assert table is not None
    return table


def test_coverage_with_many_large_ranges() -> None:
    """A coverage table with 100 ranges that each cover all glyph ids, 600
    bytes in total."""
    data = font_with_gsub(create_single_substitution_gsub(1, 100))
    tracemalloc.start()
    try:
        table = TrueTypeFont.from_bytes(data).get_gsub()
        assert table is not None
        table.get_gsub_data()
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # Divergence: upstream keeps the table (its coverage ranges aren't
    # expanded), fontTools would expand 6.5 million glyphs, so pypdfbox
    # considers the table empty. Upstream asserts the script tags are kept.
    assert table.get_supported_script_tags() == set()
    assert peak < 16 * 1024 * 1024, f"{peak} bytes allocated"


def test_many_features_sharing_one_lookup() -> None:
    """20 feature records with different tags, all using the same lookup
    that substitutes all glyph ids."""
    gsub_data = _read_table(create_single_substitution_gsub(20, 1)).get_gsub_data()
    substitutions = 0
    for feature in gsub_data.get_supported_features():
        substitutions += len(
            gsub_data.get_feature(feature).get_all_glyph_ids_for_substitution()
        )
    assert substitutions > 0
    assert substitutions <= 0x10000, f"{substitutions} substitutions"


def test_shared_ligature_sets() -> None:
    """A ligature lookup with 1000 ligature sets that all point to the same
    ligature set with 1000 ligatures, which results in a million ligatures
    when each reference is read."""
    table = _read_table(create_shared_ligature_set_gsub(1000, 1000))
    # the table is considered empty
    assert not table.get_supported_script_tags()
    assert table.get_substitution(5, [OpenTypeScript.INHERITED], ["liga"]) == 5
