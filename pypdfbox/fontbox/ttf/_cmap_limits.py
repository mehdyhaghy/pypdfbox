"""PDFBOX-6370 guard for code that reads a ``cmap`` table through fontTools.

fontTools decodes every code of every segment or group of a cmap subtable.
A crafted subtable whose segments or groups overlap maps the same codes over
and over again: a format 4 table with 8000 overlapping segments takes about a
minute. Upstream stops a subtable at :data:`~.cmap_subtable._MAX_MAPPINGS`
mappings. :func:`limited_cmap_table` pre-scans the raw table and, when a
subtable is over the limit, reads the table with the ported readers, which
stop there. Fonts with a sane ``cmap`` keep going through fontTools, so their
results don't change.

:func:`cmap_subtables` and :func:`best_cmap` give the fontTools view of the
table (``platformID`` / ``platEncID`` / ``cmap`` of each subtable, and
``getBestCmap``) on either path. fontTools also decodes the ``cmap`` table to
name the glyphs of a font whose ``post`` table has no glyph names;
:func:`install_glyph_name_guard` makes it name them from the limited table.
"""

from __future__ import annotations

import logging
import weakref
from typing import Any, cast

from .cmap_table import CmapTable

LOG = logging.getLogger(__name__)

# fontTools ``_c_m_a_p.table__c_m_a_p.getBestCmap`` preference order
_BEST_CMAP_PREFERENCES: tuple[tuple[int, int], ...] = (
    (3, 10),
    (0, 6),
    (0, 4),
    (3, 1),
    (0, 3),
    (0, 2),
    (0, 1),
    (0, 0),
)

# fontTools TTFont -> (limited CmapTable or None, subtable views or None)
_CACHE: weakref.WeakKeyDictionary[Any, list[Any]] = weakref.WeakKeyDictionary()


class _GlyphCount:
    """The part of ``TrueTypeFont`` that ``CmapTable.read`` uses."""

    __slots__ = ("_count",)

    def __init__(self, count: int) -> None:
        self._count = count

    def get_number_of_glyphs(self) -> int:
        return self._count


class LimitedCmapSubtable:
    """fontTools-style view (``platformID``, ``platEncID``, ``cmap``) of a
    subtable read by the ported readers."""

    __slots__ = ("cmap", "platEncID", "platformID")

    def __init__(self, platform_id: int, encoding_id: int, cmap: dict[int, str]) -> None:
        self.platformID = platform_id
        self.platEncID = encoding_id
        self.cmap = cmap


def _cache_entry(tt: Any) -> list[Any]:
    install_glyph_name_guard(tt)
    try:
        entry = _CACHE.get(tt)
    except TypeError:  # not weakly referenceable, e.g. a test double
        return [_read_limited(tt), None]
    if entry is None:
        entry = [_read_limited(tt), None]
        _CACHE[tt] = entry
    return entry


def _read_limited(tt: Any) -> CmapTable | None:
    reader: Any = getattr(tt, "reader", None)
    tables = getattr(reader, "tables", None) if reader is not None else None
    if tables is None or tables.get("cmap") is None:
        return None
    if "cmap" in getattr(tt, "tables", {}):
        # fontTools already decoded the table
        return None
    from .cmap_subtable import cmap_exceeds_mapping_limit

    try:
        raw = bytes(reader["cmap"])
    except Exception:
        return None
    if not cmap_exceeds_mapping_limit(raw):
        return None
    from .ttf_data_stream import RandomAccessReadDataStream

    try:
        num_glyphs = int(tt["maxp"].numGlyphs) if "maxp" in tt else 0
    except Exception:
        num_glyphs = 0
    table = CmapTable()
    table.set_tag(CmapTable.TAG)
    table.set_offset(0)
    table.set_length(len(raw))
    try:
        table.read(cast("Any", _GlyphCount(num_glyphs)), RandomAccessReadDataStream(raw))
    except (OSError, EOFError) as exc:
        # upstream fails reading the font, here the cmap is left out
        LOG.warning("cmap table could not be read: %s", exc)
        table.set_cmaps([])
    return table


def limited_cmap_table(tt: Any) -> CmapTable | None:
    """The ``cmap`` table of the fontTools font ``tt`` read by the ported
    readers, which stop at the mapping limit, when one of its subtables has
    more mappings than there are codes (PDFBOX-6370); ``None`` otherwise,
    then fontTools can read the table. The result is cached per font."""
    return cast("CmapTable | None", _cache_entry(tt)[0])


def cmap_subtables(tt: Any) -> list[Any]:
    """The subtables of the ``cmap`` table of ``tt`` in directory order, as
    fontTools subtables or, over the mapping limit, as
    :class:`LimitedCmapSubtable` views. Raises ``KeyError`` when ``tt`` has
    no ``cmap`` table, like ``tt["cmap"]``."""
    entry = _cache_entry(tt)
    table = entry[0]
    if table is None:
        return list(tt["cmap"].tables)
    if entry[1] is None:
        order = tt.getGlyphOrder()
        count = len(order)
        views = []
        for sub in table.get_cmaps():
            cmap = {
                code: order[gid]
                for code, gid in sub._character_code_to_glyph_id.items()
                if 0 <= gid < count
            }
            views.append(
                LimitedCmapSubtable(
                    sub.get_platform_id(), sub.get_platform_encoding_id(), cmap
                )
            )
        entry[1] = views
    return cast("list[Any]", entry[1])


def _is_unicode(platform_id: int, encoding_id: int) -> bool:
    # fontTools ``CmapSubtable.isUnicode``
    return platform_id == 0 or (platform_id == 3 and encoding_id in (0, 1, 10))


def _glyph_names_from_limited_cmap(tt: Any, table: CmapTable) -> None:
    """fontTools ``TTFont._getGlyphNamesFromCmap`` over the limited table."""
    num_glyphs = tt.getGlyphCount()
    order = [f"glyph{i:05d}" for i in range(num_glyphs)]
    if order:
        order[0] = ".notdef"
    tt.glyphOrder = order
    dmap_codepoints: set[int] = set()
    first_code: dict[int, int] = {}
    if "DMAP" in tt:
        for sub in tt["DMAP"].tables:
            if sub.isUnicode():
                dmap_codepoints.update(sub.cmap)
    for sub in table.get_cmaps():
        if not _is_unicode(sub.get_platform_id(), sub.get_platform_encoding_id()):
            continue
        for code, gid in sub._character_code_to_glyph_id.items():
            if code in dmap_codepoints or not 0 <= gid < num_glyphs:
                continue
            known = first_code.get(gid)
            if known is None or code < known:
                first_code[gid] = code
    if "DMAP" in tt:
        for sub in tt["DMAP"].tables:
            if not sub.isUnicode():
                continue
            for code, name in sub.cmap.items():
                if name.startswith("glyph") and name[5:].isdigit():
                    gid = int(name[5:])
                elif name == ".notdef":
                    gid = 0
                else:
                    continue
                known = first_code.get(gid)
                if 0 <= gid < num_glyphs and (known is None or code < known):
                    first_code[gid] = code
    use_count: dict[str, int] = {}
    for gid in range(num_glyphs):
        first = first_code.get(gid)
        if first is None:
            continue
        name = tt._makeGlyphName(first)
        uses = use_count[name] = use_count.get(name, 0) + 1
        if uses > 1:
            name = f"{name}.alt{uses - 1}"
        order[gid] = name
    tt.tables.pop("DMAP", None)
    tt.glyphOrder = order


def install_glyph_name_guard(tt: Any) -> None:
    """Make the fontTools font ``tt`` name its glyphs from the limited
    ``cmap`` table when the ``post`` table has no glyph names and a
    ``cmap`` subtable is over the mapping limit (PDFBOX-6370). Other fonts
    keep the fontTools naming."""
    method = getattr(type(tt), "_getGlyphNamesFromCmap", None)
    try:
        if method is None or "_getGlyphNamesFromCmap" in vars(tt):
            return
    except TypeError:
        return
    ref = weakref.ref(tt)

    def guarded() -> None:
        font = ref()
        if font is None:
            return
        table = limited_cmap_table(font)
        if table is None:
            method(font)
        else:
            _glyph_names_from_limited_cmap(font, table)

    tt._getGlyphNamesFromCmap = guarded


def best_cmap(tt: Any) -> dict[int, str] | None:
    """``tt["cmap"].getBestCmap()`` guarded by the PDFBOX-6370 mapping limit:
    the code -> glyph name map of the preferred Unicode subtable, ``None``
    when there is none. Raises ``KeyError`` when ``tt`` has no ``cmap``
    table."""
    if limited_cmap_table(tt) is None:
        return cast("dict[int, str] | None", tt["cmap"].getBestCmap())
    subtables = cmap_subtables(tt)
    for platform_id, encoding_id in _BEST_CMAP_PREFERENCES:
        for sub in subtables:
            if sub.platformID == platform_id and sub.platEncID == encoding_id:
                return cast("dict[int, str]", sub.cmap)
    return None


def install_limited_cmap(tt: Any) -> bool:
    """Replace the ``cmap`` table of the fontTools font ``tt`` by one built
    from the limited table when a subtable is over the mapping limit
    (PDFBOX-6370), so that code which decodes ``tt["cmap"]`` itself, such
    as the fontTools subsetter, stops at the limit too. Each subtable keeps
    its platform and encoding; it is written as format 4, or as format 12
    when it maps a code above U+FFFF. Also installs the glyph name guard.
    Returns ``True`` when the table was replaced; a font with a sane
    ``cmap`` is left alone."""
    if limited_cmap_table(tt) is None:
        return False
    from fontTools.ttLib import newTable  # type: ignore[import-untyped]
    from fontTools.ttLib.tables._c_m_a_p import (  # type: ignore[import-untyped]
        CmapSubtable as FontToolsSubtable,
    )

    table = newTable("cmap")
    table.tableVersion = 0
    table.tables = []
    for view in cmap_subtables(tt):
        cmap = dict(view.cmap)
        sub = FontToolsSubtable.newSubtable(
            12 if cmap and max(cmap) > 0xFFFF else 4
        )
        sub.platformID = view.platformID
        sub.platEncID = view.platEncID
        sub.language = 0
        sub.cmap = cmap
        table.tables.append(sub)
    tt["cmap"] = table
    return True


__all__ = [
    "LimitedCmapSubtable",
    "best_cmap",
    "cmap_subtables",
    "install_glyph_name_guard",
    "install_limited_cmap",
    "limited_cmap_table",
]
