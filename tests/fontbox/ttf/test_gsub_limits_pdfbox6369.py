"""PDFBOX-6369: limits on the entries created when reading GSUB tables and
on the substitutions extracted from them."""

import logging

import pytest

from pypdfbox.fontbox.ttf.glyph_substitution_table import (
    BYTES_PER_SUBSTITUTION,
    ENTRIES_PER_BYTE,
    MIN_ENTRIES,
    GlyphSubstitutionTable,
    _EntryLimitError,
)
from pypdfbox.fontbox.ttf.gsub import (
    FeatureRecord,
    FeatureTable,
    GlyphSubstitutionDataExtractor,
    LangSysTable,
    LookupTable,
    LookupTypeSingleSubstFormat1,
)
from pypdfbox.fontbox.ttf.gsub.glyph_substitution_data_extractor import (
    DEFAULT_MAX_ENTRIES,
)
from pypdfbox.fontbox.ttf.gsub.script_table import ScriptTable
from pypdfbox.fontbox.ttf.true_type_font import TrueTypeFont
from pypdfbox.fontbox.ttf.ttf_data_stream import RandomAccessReadDataStream
from pypdfbox.io import RandomAccessReadBuffer
from tests.fontbox.ttf._gsub_font import (
    create_shared_ligature_set_gsub,
    create_single_substitution_gsub,
    font_with_gsub,
)


def test_constants() -> None:
    assert MIN_ENTRIES == 0x10000
    assert ENTRIES_PER_BYTE == 4
    assert BYTES_PER_SUBSTITUTION == 2
    assert DEFAULT_MAX_ENTRIES == 0x10000


@pytest.mark.parametrize(
    ("length", "entries", "substitutions"),
    [(0, 0x10000, 0x10000), (100_000, 400_000, 0x10000), (200_000, 800_000, 100_000)],
)
def test_max_entries_and_substitutions(length: int, entries: int, substitutions: int) -> None:
    table = GlyphSubstitutionTable()
    table.set_length(length)
    assert table.get_max_entries() == entries
    assert table.get_max_substitutions() == substitutions


def test_read_count_raises_past_the_limit() -> None:
    table = GlyphSubstitutionTable()
    table._max_entries = 5
    data = RandomAccessReadDataStream(RandomAccessReadBuffer(b"\x00\x03\x00\x03"))
    assert table.read_count(data) == 3
    with pytest.raises(_EntryLimitError, match="more than 5 entries"):
        table.read_count(data)


def test_check_entry_limits() -> None:
    table = GlyphSubstitutionTable()
    assert table.check_entry_limits(create_single_substitution_gsub(20, 1)) is None
    assert table.check_entry_limits(create_shared_ligature_set_gsub(1000, 1000)) == (
        "more than 65536 entries"
    )
    assert table.check_entry_limits(create_single_substitution_gsub(1, 100)) == (
        "more than 65536 entries in its coverage ranges"
    )
    # a table the ported readers can't walk is left to fontTools
    assert table.check_entry_limits(b"\x00\x01") is None


def test_shared_ligature_sets_warn(caplog: pytest.LogCaptureFixture) -> None:
    font = TrueTypeFont.from_bytes(font_with_gsub(create_shared_ligature_set_gsub(1000, 1000)))
    with caplog.at_level(logging.WARNING):
        table = font.get_gsub()
    assert table is not None
    assert "GSUB table is considered empty, more than 65536 entries" in caplog.text
    assert table.get_supported_feature_tags() == []
    assert table.get_raw_table() is None
    # fontTools never decompiled the table
    assert "GSUB" not in font._tt.tables


def test_small_ligature_table_is_read() -> None:
    font = TrueTypeFont.from_bytes(font_with_gsub(create_shared_ligature_set_gsub(3, 2)))
    table = font.get_gsub()
    assert table is not None
    assert table.get_supported_script_tags() == {"latn"}
    assert table.get_supported_feature_tags() == ["liga"]


def _single_lookup(start: int, count: int) -> LookupTable:
    sub = LookupTypeSingleSubstFormat1(
        delta_glyph_id=1, coverage_table=tuple(range(start, start + count))
    )
    return LookupTable(lookup_type=1, sub_tables=(sub,))


def test_extractor_stops_at_the_limit(caplog: pytest.LogCaptureFixture) -> None:
    records = [
        FeatureRecord(feature_tag="aaaa", feature_table=FeatureTable(lookup_list_indices=(0,))),
        FeatureRecord(feature_tag="bbbb", feature_table=FeatureTable(lookup_list_indices=(1,))),
    ]
    lookups = [_single_lookup(0, 6), _single_lookup(100, 6)]
    script = ScriptTable(default_lang_sys_table=LangSysTable(feature_indices=(0, 1)))
    with caplog.at_level(logging.WARNING):
        data = GlyphSubstitutionDataExtractor(10).get_gsub_data_for_script(
            "latn", script, records, lookups
        )
    assert "more than 10 GSUB substitutions, the remaining ones are ignored" in caplog.text
    assert data.is_feature_supported("aaaa")
    # the feature that hit the limit is left out
    assert not data.is_feature_supported("bbbb")


def test_extractor_extracts_a_shared_feature_once() -> None:
    records = [
        FeatureRecord(feature_tag="liga", feature_table=FeatureTable(lookup_list_indices=(0,)))
    ]
    lookups = [_single_lookup(0, 6)]
    lang_sys = LangSysTable(feature_indices=(0,))
    script = ScriptTable(
        default_lang_sys_table=lang_sys,
        lang_sys_tables={"DEU ": lang_sys, "ENG ": lang_sys, "TRK ": lang_sys},
    )
    # 4 language systems x 6 substitutions would exceed a limit of 10
    extractor = GlyphSubstitutionDataExtractor(10)
    data = extractor.get_gsub_data_for_script("latn", script, records, lookups)
    assert len(data.get_feature("liga").get_all_glyph_ids_for_substitution()) == 6
    assert extractor._entries == 6


def test_extractor_default_limit() -> None:
    assert GlyphSubstitutionDataExtractor()._max_entries == 0x10000
