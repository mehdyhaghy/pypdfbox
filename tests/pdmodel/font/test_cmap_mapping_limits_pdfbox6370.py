"""PDFBOX-6370: the pdmodel paths that read the cmap through fontTools stop
at the mapping limit too. fontTools takes about a minute on a format 4 cmap
with 8000 overlapping segments; each path here must finish in well under a
second (the bound is generous for slow machines)."""

import io
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont

from pypdfbox.cos import COSDictionary
from pypdfbox.fontbox.font_format import FontFormat
from pypdfbox.fontbox.ttf._cmap_limits import (
    LimitedCmapSubtable,
    best_cmap,
    cmap_subtables,
    install_glyph_name_guard,
    install_limited_cmap,
    limited_cmap_table,
)
from pypdfbox.fontbox.ttf.true_type_font import TrueTypeFont
from pypdfbox.fontbox.ttf.ttf_subsetter import TTFSubsetter
from pypdfbox.pdmodel.font.encoding import WinAnsiEncoding
from pypdfbox.pdmodel.font.file_system_font_provider import FileSystemFontProvider
from pypdfbox.pdmodel.font.fs_font_info import FSFontInfo
from pypdfbox.pdmodel.font.pd_cid_font_type2_embedder import (
    PDCIDFontType2Embedder,
)
from pypdfbox.pdmodel.font.pd_true_type_font import PDTrueTypeFont
from pypdfbox.pdmodel.font.pd_true_type_font_embedder import PDTrueTypeFontEmbedder
from pypdfbox.pdmodel.font.pd_type0_font import PDType0Font
from pypdfbox.pdmodel.font.true_type_embedder import TrueTypeEmbedder
from pypdfbox.pdmodel.pd_document import PDDocument
from tests.fontbox.ttf.test_cmap_mapping_limits_pdfbox6370 import (
    _font_with_cmap,
    _format4_cmap,
)

_LIMIT_SECONDS = 10.0
_LIB_SANS = (
    Path(__file__).parents[2] / "fixtures" / "fontbox" / "ttf" / "LiberationSans-Regular.ttf"
)


@pytest.fixture(scope="module")
def crafted() -> bytes:
    return _font_with_cmap(_format4_cmap(8000))


@pytest.fixture(scope="module")
def sane() -> bytes:
    return _font_with_cmap(_format4_cmap(2))


@contextmanager
def _fast() -> Iterator[None]:
    start = time.perf_counter()
    yield
    assert time.perf_counter() - start < _LIMIT_SECONDS


def _guarded(data: bytes) -> TTFont:
    tt = TTFont(io.BytesIO(data), lazy=True)
    install_glyph_name_guard(tt)
    return tt


def test_best_cmap_of_crafted_font(crafted: bytes) -> None:
    tt = _guarded(crafted)
    with _fast():
        cmap = best_cmap(tt)
        order = tt.getGlyphOrder()
    assert cmap is not None
    # the ported reader stops after 17 segments: code 0 maps to glyph 16
    assert cmap[0] == order[16]
    assert cmap[9] == order[25]
    assert "cmap" not in tt.tables
    assert best_cmap(tt) is cmap


def test_cmap_subtables_of_crafted_font(crafted: bytes) -> None:
    tt = _guarded(crafted)
    with _fast():
        subtables = cmap_subtables(tt)
    assert len(subtables) == 1
    sub = subtables[0]
    assert isinstance(sub, LimitedCmapSubtable)
    assert (sub.platformID, sub.platEncID) == (3, 1)
    assert sub.cmap is best_cmap(tt)


def test_glyph_order_of_crafted_font_matches_true_type_font(crafted: bytes) -> None:
    font = TrueTypeFont.from_bytes(crafted)
    with _fast():
        order = font._tt.getGlyphOrder()
        lookup = font.get_unicode_cmap_lookup()
    assert lookup is not None
    # the glyph named after code 0 is the glyph the limited lookup gives
    assert order[lookup.get_glyph_id(0)] == "uni0000"


def test_sane_font_keeps_fonttools_results(sane: bytes) -> None:
    tt = _guarded(sane)
    plain = TTFont(io.BytesIO(sane), lazy=True)
    assert limited_cmap_table(tt) is None
    assert best_cmap(tt) == plain["cmap"].getBestCmap()
    assert tt.getGlyphOrder() == plain.getGlyphOrder()
    assert cmap_subtables(tt) == list(tt["cmap"].tables)


def test_font_without_cmap_raises_key_error(sane: bytes) -> None:
    tt = _guarded(sane)
    del tt["cmap"]
    with pytest.raises(KeyError):
        best_cmap(tt)


def test_type0_embedded_cmap_fallback(crafted: bytes) -> None:
    with _fast():
        font = PDType0Font.load(None, crafted)
        text = font._unicode_from_embedded_cmap(16)
    assert text == "\x00"


def test_type0_cmap_lookup_fallback(
    crafted: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    font = PDType0Font.load(None, crafted)
    descendant = font.get_descendant_font()
    tt = _guarded(crafted)

    class _NoLookup:
        _tt = tt

    monkeypatch.setattr(descendant, "get_true_type_font", lambda: _NoLookup())
    with _fast():
        lookup = font.get_cmap_lookup()
    assert lookup is best_cmap(tt)


def test_true_type_font_extract_cmap_table(crafted: bytes) -> None:
    with _fast():
        font = PDTrueTypeFont.load(None, crafted)
        gid = font.code_to_gid(0x30)
    assert gid == 64


def test_embedders(crafted: bytes) -> None:
    tt = _guarded(crafted)
    tt_embedder = object.__new__(PDTrueTypeFontEmbedder)
    tt_embedder._ttf = tt
    cid_embedder = object.__new__(PDCIDFontType2Embedder)
    cid_embedder._ttf = tt
    with _fast():
        unicode_cmap = tt_embedder._get_unicode_cmap()
        reverse = cid_embedder._get_unicode_cmap_reverse()
        gid = cid_embedder._get_glyph_id(9)
    assert unicode_cmap[0] == 16
    assert reverse[16][0] == 0
    assert gid == 25
    assert "cmap" not in tt.tables


def test_embedder_installs_glyph_name_guard() -> None:
    if not _LIB_SANS.exists():
        pytest.skip(f"Bundled font missing: {_LIB_SANS}")
    tt = TTFont(str(_LIB_SANS))
    PDTrueTypeFontEmbedder(PDDocument(), COSDictionary(), tt, WinAnsiEncoding.INSTANCE)
    assert "_getGlyphNamesFromCmap" in vars(tt)


def test_install_limited_cmap_leaves_sane_font_alone(sane: bytes) -> None:
    tt = TTFont(io.BytesIO(sane), lazy=True)
    assert install_limited_cmap(tt) is False
    assert "cmap" not in tt.tables


def test_install_limited_cmap_replaces_crafted_table(crafted: bytes) -> None:
    tt = TTFont(io.BytesIO(crafted), lazy=True)
    with _fast():
        assert install_limited_cmap(tt) is True
        order = tt.getGlyphOrder()
    subtables = tt["cmap"].tables
    assert [(s.platformID, s.platEncID, s.format) for s in subtables] == [(3, 1, 4)]
    assert subtables[0].cmap[0] == order[16]
    assert subtables[0].cmap[9] == order[25]


def test_ttf_subsetter_of_crafted_font(crafted: bytes) -> None:
    subsetter = TTFSubsetter(TrueTypeFont.from_bytes(crafted))
    subsetter.add_all([0, 9])
    subsetter.set_prefix("ABCDEF")
    subsetter.force_invisible(9)
    with _fast():
        out = subsetter.to_bytes()
        cmap_table = subsetter.build_cmap_table()
    assert cmap_table is not None
    tt = TTFont(io.BytesIO(out))
    assert tt.getBestCmap() == {0: "uni0000", 9: "uni0009"}


def test_ttf_subsetter_output_unchanged_for_normal_font(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Both builds stamp the current second into the head table.
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    if not _LIB_SANS.exists():
        pytest.skip(f"Bundled font missing: {_LIB_SANS}")
    import fontTools.subset as ft_subset

    ttf = TrueTypeFont.from_bytes(_LIB_SANS.read_bytes())
    subsetter = TTFSubsetter(ttf)
    subsetter.add_all([ord(c) for c in "Hello"])
    out = subsetter.to_bytes()
    # the same fontTools run without the guard
    tt = TTFont(io.BytesIO(_LIB_SANS.read_bytes()))
    options = ft_subset.Options()
    options.notdef_outline = True
    options.recalc_bounds = True
    options.recalc_timestamp = False
    options.canonical_order = True
    options.glyph_names = True
    options.legacy_kern = True
    options.name_IDs = ["*"]
    options.name_legacy = True
    options.name_languages = ["*"]
    options.hinting = True
    options.layout_features = []
    options.drop_tables += ["DSIG", "BASE", "JSTF", "GDEF", "GSUB", "GPOS"]
    plain = ft_subset.Subsetter(options=options)
    plain.populate(unicodes=[ord(c) for c in "Hello"], glyphs=[], gids=[0])
    plain.subset(tt)
    buf = io.BytesIO()
    tt.save(buf)
    assert out == buf.getvalue()


class _CapturingEmbedder(TrueTypeEmbedder):
    def _create_font_descriptor(self, ttf):  # type: ignore[no-untyped-def]
        # the crafted font has no OS/2 table
        return None

    def build_subset(self, ttf_subset, tag, gid_to_cid):  # type: ignore[no-untyped-def]
        self.subset_bytes = ttf_subset.read()


def test_true_type_embedder_subset_of_crafted_font(crafted: bytes) -> None:
    embedder = _CapturingEmbedder(
        PDDocument(), COSDictionary(), TTFont(io.BytesIO(crafted)), True
    )
    embedder.add_to_subset(0)
    embedder.add_to_subset(9)
    with _fast():
        embedder.subset()
    tt = TTFont(io.BytesIO(embedder.subset_bytes))
    assert set(tt.getBestCmap()) == {0, 9}


def test_fs_font_info_guards_loaded_font(crafted: bytes, tmp_path: Path) -> None:
    file = tmp_path / "Crafted.ttf"
    file.write_bytes(crafted)
    info = FSFontInfo(
        file=file,
        font_format=FontFormat.TTF,
        post_script_name="Crafted",
        cid_system_info=None,
        us_weight_class=0,
        s_family_class=0,
        ul_code_page_range1=0,
        ul_code_page_range2=0,
        mac_style=0,
        panose=None,
        parent=None,
        font_hash="",
        last_modified=0,
    )
    for tt in (info._load_truetype(), info.read_true_type_font("Crafted", file)):
        assert "_getGlyphNamesFromCmap" in vars(tt)
        with _fast():
            order = tt.getGlyphOrder()
            cmap = best_cmap(tt)
        assert cmap is not None
        assert cmap[0] == order[16]
        assert "cmap" not in tt.tables
        tt.close()


def test_file_system_font_provider_scan_installs_guard(crafted: bytes) -> None:
    provider = object.__new__(FileSystemFontProvider)
    tt = TTFont(io.BytesIO(crafted), lazy=True)
    with _fast():
        provider._add_ttf_metadata(Path("Crafted.ttf"), tt)
    assert "_getGlyphNamesFromCmap" in vars(tt)
    assert "cmap" not in tt.tables
