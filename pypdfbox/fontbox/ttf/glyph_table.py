from typing import TYPE_CHECKING, Any

from .glyf_composite_descript import GlyfCompositeDescript
from .glyf_simple_descript import GlyfSimpleDescript
from .glyph_data import GlyphData
from .ttf_data_stream import MemoryTTFDataStream
from .ttf_table import TTFTable

if TYPE_CHECKING:
    from .true_type_font import TrueTypeFont
    from .ttf_data_stream import TTFDataStream


class GlyphTable(TTFTable):
    """``glyf`` — required TrueType table holding glyph outlines.

    Mirrors ``org.apache.fontbox.ttf.GlyphTable`` at the public-method
    level. Internally the per-glyph payload is parsed by ``fontTools``
    (``TTFont["glyf"]``) rather than by a hand-rolled
    ``GlyfSimpleDescript`` / ``GlyfCompositeDescript`` / ``GlyphRenderer``
    chain — we hand the parsing to the (MIT-licensed) library and only
    wrap the lookup surface.

    A :class:`GlyphTable` is constructed lazily on demand by
    :meth:`pypdfbox.fontbox.ttf.TrueTypeFont.get_glyph` — direct
    instantiation by callers is unusual.
    """

    TAG: str = "glyf"

    def __init__(self) -> None:
        super().__init__()
        self._glyf_table: Any | None = None  # fontTools ``_g_l_y_f`` instance
        self._glyph_order: list[str] = []
        self._num_glyphs: int = 0
        self._units_per_em: int = 1000
        # Cache of materialised :class:`GlyphData` views keyed by gid.
        # Mirrors upstream's ``glyphs[]`` array — populated lazily via
        # ``get_glyph``. Upstream caps the cache at 100 entries to keep
        # memory bounded for huge fonts; we do the same.
        self._glyphs: list[GlyphData | None] | None = None
        self._cached: int = 0
        # ``hmtx`` view, used to fetch each glyph's left-side bearing. Upstream
        # ``GlyphTable.getGlyphData`` threads ``hmtx.getLeftSideBearing(gid)``
        # into ``GlyphData.initData``, which makes the simple-glyph x-coordinate
        # accumulator start at the LSB instead of the glyf-stored xMin — i.e. an
        # x-shift of ``(leftSideBearing - xMin)`` baked into the outline. See
        # :class:`GlyphData` for the application.
        self._hmtx: Any | None = None

    # ---- upstream constants (public for callers that mirror Java) ----
    MAX_CACHE_SIZE: int = 5000
    MAX_CACHED_GLYPHS: int = 100

    # ---- bridge from fontTools-backed TrueTypeFont ----

    def _bind(self, ttf: TrueTypeFont) -> None:
        """Wire this table to a fontTools-parsed font.

        The pypdfbox :class:`TrueTypeFont` does not stream-read tables in
        the upstream sense — fontTools has already parsed the SFNT — so
        we expose a private ``_bind`` shortcut instead of overriding
        :meth:`TTFTable.read`. Called by ``TrueTypeFont.get_glyph``.
        """
        self._glyf_table = ttf._tt["glyf"]
        self._glyph_order = list(ttf._tt.getGlyphOrder())
        self._num_glyphs = ttf.get_number_of_glyphs()
        self._units_per_em = ttf.get_units_per_em()
        # Cache the hmtx view so ``get_glyph`` can thread the per-gid LSB into
        # each :class:`GlyphData`, mirroring upstream ``getGlyphData``.
        try:
            self._hmtx = ttf.get_horizontal_metrics()
        except Exception:  # hmtx is optional/defensive
            self._hmtx = None
        if self._num_glyphs < self.MAX_CACHE_SIZE:
            self._glyphs = [None] * self._num_glyphs
        else:
            self._glyphs = None
        self.initialized = True

    @staticmethod
    def check_last_glyph(ttf: TrueTypeFont) -> None:
        """Read the last glyph that has an outline, so that a font whose glyph
        data is damaged is rejected while it is loaded and a fallback font can
        be used instead (PDFBOX-6398).

        fontTools reads the ``glyf`` table lazily and only then notices bad
        offsets. This reads the end of ``glyf`` from the font file, without
        decoding the whole table.

        :raises OSError: if the last glyph with an outline can't be read.
        """
        reader = getattr(getattr(ttf, "_tt", None), "reader", None)
        tables = getattr(reader, "tables", None)
        if reader is None or tables is None:
            return
        if any(tag not in tables for tag in ("glyf", "head", "loca", "maxp")):
            # reported as missing table by the parser
            return
        head = reader["head"]
        maxp = reader["maxp"]
        loca = reader["loca"]
        if len(head) < 52 or len(maxp) < 6:
            return
        # indexToLocFormat: 0 for offsets divided by 2 in 16 bits, else 32 bits
        width, factor = (2, 2) if head[50:52] == b"\0\0" else (4, 1)
        num_glyphs = int.from_bytes(maxp[4:6], "big")
        gid = min(num_glyphs, len(loca) // width - 1) - 1
        if gid < 0:
            return
        end = loca[(gid + 1) * width : (gid + 2) * width]
        while gid >= 0 and loca[gid * width : (gid + 1) * width] == end:
            gid -= 1
        if gid < 0:
            return
        offset = int.from_bytes(loca[gid * width : (gid + 1) * width], "big") * factor
        entry = tables["glyf"]
        if offset == entry.length:
            # no outline, PDFBOX-5917
            return
        try:
            if offset > entry.length:
                raise EOFError(f"offset {offset} is outside of the glyph table")
            reader.file.seek(entry.offset + offset)
            data = MemoryTTFDataStream(reader.file.read(entry.length - offset))
            number_of_contours = data.read_signed_short()
            for _ in range(4):  # bounding box
                data.read_signed_short()
            if number_of_contours >= 0:
                GlyfSimpleDescript(number_of_contours, data, 0)
            else:
                # The component glyphs are not checked, like upstream, which
                # only logs those it can't read.
                GlyfCompositeDescript(data)
        except (OSError, EOFError) as exc:
            msg = f"The glyph table is damaged, glyph {gid} can't be read"
            raise OSError(msg) from exc

    # ---- accessors mirroring upstream surface ----

    def get_glyph(self, gid: int) -> GlyphData | None:
        """Return the :class:`GlyphData` for ``gid``.

        Returns ``None`` for out-of-range gids. Glyphs with no outline
        (zero-length glyf entries — typical for ``.notdef`` aliases or
        whitespace) come back as a non-``None`` empty :class:`GlyphData`
        with a zero bounding box, matching upstream's PDFBOX-5135 fix
        where composite-glyph resolution can't tolerate ``None`` here.
        """
        if gid < 0 or gid >= self._num_glyphs:
            return None
        if self._glyphs is not None and self._glyphs[gid] is not None:
            return self._glyphs[gid]
        if self._glyf_table is None:
            return None
        glyph_name = self._glyph_order[gid]
        # Upstream ``getGlyphData`` passes ``hmtx.getLeftSideBearing(gid)`` to
        # ``GlyphData.initData``; the simple-glyph descript then accumulates x
        # from the LSB rather than the glyf-stored xMin. We thread the same LSB
        # so :class:`GlyphData` can reproduce the x-shift.
        left_side_bearing: int | None = None
        if self._hmtx is not None:
            try:
                left_side_bearing = self._hmtx.get_left_side_bearing(gid)
            except Exception:  # defensive, mirror "no shift"
                left_side_bearing = None
        glyph = GlyphData(
            glyf_table=self._glyf_table,
            glyph_name=glyph_name,
            units_per_em=self._units_per_em,
            left_side_bearing=left_side_bearing,
        )
        if (
            self._glyphs is not None
            and self._glyphs[gid] is None
            and self._cached < self.MAX_CACHED_GLYPHS
        ):
            self._glyphs[gid] = glyph
            self._cached += 1
        return glyph

    def get_glyph_data(self, gid: int) -> GlyphData | None:
        """Return the :class:`GlyphData` for ``gid`` (alias for :meth:`get_glyph`).

        Upstream's private ``getGlyphData(int, int)`` performs the
        actual outline parsing — work that fontTools handles for us
        directly when :class:`GlyphData` materialises against the parsed
        ``_g_l_y_f`` table. Callers porting upstream code that reaches
        for the private accessor (e.g. composite-glyph resolvers) get a
        thin public alias here that returns the same cached glyph as
        :meth:`get_glyph`.
        """
        return self.get_glyph(gid)

    def get_glyphs(self) -> list[GlyphData]:
        """Return all glyphs in glyph-ID order.

        Upstream exposes the underlying mutable ``GlyphData[]`` array;
        Python doesn't have a type-distinguishable array, so we
        materialise every glyph once and return the list. Use
        :meth:`get_glyph` for sparse access on large fonts.
        """
        result: list[GlyphData] = []
        for gid in range(self._num_glyphs):
            g = self.get_glyph(gid)
            if g is None:
                # Pad with an empty placeholder so list indices line up
                # with gids — should never happen for well-formed fonts.
                result.append(GlyphData())
            else:
                result.append(g)
        return result

    def set_glyphs(self, glyphs_value: list[GlyphData] | None) -> None:
        """Replace the cached glyph list.

        Mirrors upstream's ``setGlyphs(GlyphData[])``. Primarily used by
        subsetters that rebuild the glyph array externally.
        """
        if glyphs_value is None:
            self._glyphs = None
            self._cached = 0
            return
        self._glyphs = list(glyphs_value)
        self._cached = sum(1 for g in self._glyphs if g is not None)

    # ---- TTFTable override (delegates to ``_bind``) ----

    def read(self, ttf: TrueTypeFont, data: TTFDataStream) -> None:
        """Populate this table from ``ttf``.

        The legacy ``data`` parameter is unused — the SFNT bytes have
        already been consumed by fontTools when ``ttf`` was constructed,
        so we just bind to the parsed ``glyf`` table.
        """
        self._bind(ttf)


__all__ = ["GlyphTable"]
