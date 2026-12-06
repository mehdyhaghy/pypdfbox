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
from pypdfbox.fontbox.ttf._cmap_limits import (
    LimitedCmapSubtable,
    best_cmap,
    cmap_subtables,
    install_glyph_name_guard,
    limited_cmap_table,
)
from pypdfbox.fontbox.ttf.true_type_font import TrueTypeFont
from pypdfbox.pdmodel.font.encoding import WinAnsiEncoding
from pypdfbox.pdmodel.font.pd_cid_font_type2_embedder import (
    PDCIDFontType2Embedder,
)
from pypdfbox.pdmodel.font.pd_true_type_font import PDTrueTypeFont
from pypdfbox.pdmodel.font.pd_true_type_font_embedder import PDTrueTypeFontEmbedder
from pypdfbox.pdmodel.font.pd_type0_font import PDType0Font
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
