import io
import os
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, cast

from pypdfbox.cos import COSArray, COSBase, COSDictionary, COSName, COSStream

from .pd_font import PDFont

if TYPE_CHECKING:
    from pypdfbox.fontbox.cmap import CMap
    from pypdfbox.pdmodel.pd_document import PDDocument
    from pypdfbox.pdmodel.pd_rectangle import PDRectangle

    from .pd_cid_font import PDCIDFont
    from .pd_cid_system_info import PDCIDSystemInfo
    from .pd_font_descriptor import PDFontDescriptor

_DESCENDANT_FONTS: COSName = COSName.get_pdf_name("DescendantFonts")
_ENCODING: COSName = COSName.get_pdf_name("Encoding")
_TO_UNICODE: COSName = COSName.get_pdf_name("ToUnicode")
_BASE_FONT: COSName = COSName.get_pdf_name("BaseFont")
_TYPE: COSName = COSName.TYPE
_SUBTYPE: COSName = COSName.SUBTYPE
_FONT: COSName = COSName.get_pdf_name("Font")

# PDF 32000-1 §9.2.4: composite-font /FontMatrix maps glyph coordinates
# (1000-unit em) into text space (1-unit em). Type 0 fonts inherit this
# default and never override it (the per-glyph metric is always in 1/1000 em).
_DEFAULT_FONT_MATRIX: tuple[float, ...] = (0.001, 0.0, 0.0, 0.001, 0.0, 0.0)

# Lookup table of CIDSystemInfo (Registry, Ordering) -> matching predefined
# UCS2 CMap name. Used by :meth:`PDType0Font.get_cmap_ucs2` to provide a
# /ToUnicode fallback for Adobe predefined CID collections when the font
# dict carries no explicit /ToUnicode CMap. Mirrors upstream PDFBox's
# fallback in ``PDType0Font.readEncoding`` / ``getCMapUCS2``.
_UCS2_CMAP_BY_REGISTRY_ORDERING: dict[tuple[str, str], str] = {
    ("Adobe", "GB1"): "Adobe-GB1-UCS2",
    ("Adobe", "CNS1"): "Adobe-CNS1-UCS2",
    ("Adobe", "Japan1"): "Adobe-Japan1-UCS2",
    ("Adobe", "Korea1"): "Adobe-Korea1-UCS2",
    ("Adobe", "KR"): "Adobe-KR-UCS2",
}

# Predefined CMap names from PDF 32000-1 §9.7.5.2 Table 118 (the two
# Identity collections plus the broader CJK predefined set). Surfaced as
# module-level constants so callers building Type 0 dictionaries don't
# stringly-type the names. Mirrors upstream's ``COSName.IDENTITY_H`` /
# ``COSName.IDENTITY_V`` and the predefined CMap registry the
# ``CMapManager`` consults.
IDENTITY_H: str = "Identity-H"
IDENTITY_V: str = "Identity-V"

# CIDSystemInfo orderings considered "CJK" by upstream's
# ``PDType0Font.readEncoding``. The combination of these orderings under
# the ``Adobe`` registry is what triggers the UCS2 ``*-UCS2`` fallback in
# :meth:`PDType0Font.is_descendant_cjk` / :meth:`get_cmap_ucs2`.
_CJK_ORDERINGS: frozenset[str] = frozenset({"GB1", "CNS1", "Japan1", "Korea1"})


class PDType0Font(PDFont):
    """PDF Type 0 (composite) font. Mirrors PDFBox ``PDType0Font``.

    A composite font references exactly one descendant CIDFont via the
    ``/DescendantFonts`` array and uses a CMap (named in ``/Encoding``)
    to map input character codes to CIDs. The descendant font then maps
    CIDs to glyph metrics and (for Type2/TrueType) glyph indices via
    ``/CIDToGIDMap``.
    """

    SUB_TYPE = "Type0"

    def __init__(self, font_dict: COSDictionary | None = None) -> None:
        super().__init__(font_dict)
        # Lazy caches — populated on first lookup, dropped only by
        # constructing a fresh wrapper. Mutating ``/Encoding`` /
        # ``/ToUnicode`` after parsing requires a new instance.
        self._cmap: CMap | None = None
        self._cmap_loaded: bool = False
        self._to_unicode_cmap: CMap | None = None
        self._to_unicode_cmap_loaded: bool = False
        self._cmap_ucs2: CMap | None = None
        self._cmap_ucs2_loaded: bool = False
        # Codepoints accumulated by :meth:`add_to_subset`; consumed by
        # :meth:`subset` on save. Type 0 fonts subset the descendant
        # CIDFontType2's embedded TrueType program.
        self._subset_codepoints: set[int] = set()
        # Raw GIDs accumulated by :meth:`add_glyphs_to_subset` — these
        # bypass codepoint -> GID resolution and pin the listed glyph
        # indices into the subset directly. Mirrors upstream
        # ``PDType0Font.addGlyphsToSubset(Set<Integer>)`` which forwards
        # to ``PDCIDFontType2Embedder.addGlyphIds``.
        self._subset_glyph_ids: set[int] = set()
        # Marker tracking whether subsetting was requested at construction
        # / load time. ``True`` when this font was built via
        # :meth:`load_ttf` / :meth:`load_otf` with ``embed_subset=True``;
        # ``False`` when subsetting was disabled at load time. Mirrors
        # upstream ``PDType0Font.willBeSubset`` which checks the
        # ``embedder.needsSubset()`` flag rather than the raw codepoint
        # set (a load-time decision, not a per-call lookup).
        self._will_be_subset: bool = False
        # ``True`` only for fonts built by the embedding ``load*`` factories.
        # Upstream's embedding constructor captures ``ttf.getGsubData()`` while
        # the COSDictionary constructor leaves ``GsubData.NO_DATA_FOUND``; the
        # content-stream writers read this flag to make the same distinction.
        self._embedded_from_font_file: bool = False
        # GSUB feature gating — :meth:`set_gsub_features` overrides;
        # :meth:`get_gsub_features` returns the resolved set (defaults to
        # ``["liga"]`` for latin per upstream's ``PDType0Font.applyGsub``
        # default-feature heuristic).
        self._gsub_features: list[str] | None = None

    # ---------- /DescendantFonts ----------

    def get_descendant_font(self) -> PDCIDFont | None:
        """Return the typed ``PDCIDFont`` wrapper for the first
        ``/DescendantFonts`` entry, or ``None`` when absent / malformed.

        A descendant font refers back to its parent Type 0 font, so it is
        never shared or cached across parents — upstream reverted the
        PDFBOX-6175 ``ResourceCache`` pooling for exactly that reason. Like
        upstream's ``descendantFont`` field (built once in the constructor),
        the wrapper is kept on this parent, so its parsed font program and
        ``/W`` widths are not rebuilt per glyph; it is rebuilt when
        ``/DescendantFonts`` now names a different dictionary.
        """
        arr = self._dict.get_dictionary_object(_DESCENDANT_FONTS)
        if not isinstance(arr, COSArray) or arr.size() == 0:
            return None
        first = arr.get_object(0)
        if isinstance(first, COSDictionary):
            cached: tuple[COSDictionary, PDCIDFont | None] | None = getattr(
                self, "_descendant_font_cache", None
            )
            if cached is not None and cached[0] is first:
                return cached[1]
            descendant = PDType0Font._wrap_descendant(first, self)
            self._descendant_font_cache: (
                tuple[COSDictionary, PDCIDFont | None] | None
            ) = (first, descendant)
            return descendant
        return None

    def get_cid_font(self) -> PDCIDFont | None:
        """Alias for :meth:`get_descendant_font`. Mirrors PDFBox's
        ``getCIDFont`` accessor (kept for callers that prefer the
        upstream-Java naming).
        """
        return self.get_descendant_font()

    @staticmethod
    def _wrap_descendant(
        font_dict: COSDictionary, parent: PDType0Font
    ) -> PDCIDFont | None:
        from .pd_cid_font_type0 import PDCIDFontType0
        from .pd_cid_font_type2 import PDCIDFontType2

        sub_type = font_dict.get_name(COSName.SUBTYPE)
        if sub_type == PDCIDFontType0.SUB_TYPE:
            return PDCIDFontType0(font_dict, parent)
        if sub_type == PDCIDFontType2.SUB_TYPE:
            return PDCIDFontType2(font_dict, parent)
        return None

    # ---------- /CIDSystemInfo (descendant) ----------

    def get_cid_system_info(self) -> PDCIDSystemInfo | None:
        """Return the descendant CIDFont's ``/CIDSystemInfo``.

        Mirrors upstream ``PDType0Font.getCIDSystemInfo`` — the parent
        Type0 font does not carry its own ``/CIDSystemInfo``; the entry
        lives on the descendant per PDF 32000-1 §9.7.4.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return None
        return descendant.get_cid_system_info()

    # ---------- /FontDescriptor (descendant fallback) ----------

    def get_font_descriptor(self) -> PDFontDescriptor | None:
        """Return the font descriptor for this composite font.

        Type 0 dictionaries do not carry ``/FontDescriptor`` directly —
        per PDF 32000-1 §9.7.3 the descriptor lives on the descendant
        CIDFont. Falls back to :class:`PDFont.get_font_descriptor` first
        (so a malformed dict that *does* carry one still resolves) before
        consulting the descendant.
        """
        own = super().get_font_descriptor()
        if own is not None:
            return own
        descendant = self.get_descendant_font()
        if descendant is None:
            return None
        return descendant.get_font_descriptor()

    # ---------- /Encoding (raw entry) ----------

    def get_encoding(self) -> COSBase | None:
        """Return the raw ``/Encoding`` entry — a ``COSName`` (predefined
        CMap name) or a ``COSStream`` (embedded CMap), or ``None``.

        Mirrors upstream ``PDType0Font.getEncoding``. Callers that want
        the parsed CMap should use :meth:`get_cmap` instead.
        """
        return self._dict.get_dictionary_object(_ENCODING)

    # ---------- /Encoding (CMap) ----------

    def get_cmap(self) -> CMap | None:
        """Return the encoding CMap parsed from ``/Encoding``.

        Per PDF 32000-1 §9.7.5.2 the entry is either a predefined CMap
        name (e.g. ``/Identity-H``) or a CMap stream. Cached on first
        successful resolution.
        """
        if self._cmap_loaded:
            return self._cmap
        self._cmap_loaded = True
        from pypdfbox.fontbox.cmap import CMapParser

        raw = self._dict.get_dictionary_object(_ENCODING)
        if isinstance(raw, COSName):
            try:
                self._cmap = CMapParser.parse_predefined(raw.name)
            except OSError:
                self._cmap = None
        elif isinstance(raw, COSStream):
            try:
                self._cmap = CMapParser().parse(raw.to_byte_array())
            except (OSError, ValueError):
                self._cmap = None
        else:
            self._cmap = None
        return self._cmap

    # ---------- /ToUnicode (CMap) ----------

    def get_to_unicode_cmap(self) -> CMap | None:
        """Parsed ``/ToUnicode`` CMap, or ``None`` when absent / malformed.
        """
        if self._to_unicode_cmap_loaded:
            return self._to_unicode_cmap
        self._to_unicode_cmap_loaded = True
        from pypdfbox.fontbox.cmap import CMapParser

        raw = self._dict.get_dictionary_object(_TO_UNICODE)
        if isinstance(raw, COSStream):
            try:
                self._to_unicode_cmap = CMapParser().parse(raw.to_byte_array())
            except (OSError, ValueError):
                self._to_unicode_cmap = None
        elif isinstance(raw, COSName):
            # PDF 32000-1 §9.10.3 allows a predefined name (e.g.
            # ``/Identity-H``) as a ``/ToUnicode`` shortcut.
            try:
                self._to_unicode_cmap = CMapParser.parse_predefined(raw.name)
            except OSError:
                self._to_unicode_cmap = None
        else:
            self._to_unicode_cmap = None
        return self._to_unicode_cmap

    # ---------- predefined UCS2 CMap (fallback /ToUnicode) ----------

    def get_cmap_ucs2(self) -> CMap | None:
        """Return the predefined UCS2 ``CID -> Unicode`` CMap matching
        this font's ``/CIDSystemInfo`` (Registry, Ordering), or ``None``.

        Mirrors upstream ``PDType0Font.getCMapUCS2`` — used when the font
        has no ``/ToUnicode`` stream but its descendant uses an Adobe
        predefined CID collection (Adobe-GB1, Adobe-CNS1, Adobe-Japan1,
        Adobe-Korea1, Adobe-KR). The result lets callers convert CIDs
        back to Unicode via the standard Adobe ``*-UCS2`` mapping. Cached
        on first call.
        """
        if self._cmap_ucs2_loaded:
            return self._cmap_ucs2
        self._cmap_ucs2_loaded = True
        info = self.get_cid_system_info()
        if info is None:
            return None
        registry = info.get_registry()
        ordering = info.get_ordering()
        if registry is None or ordering is None:
            return None
        if registry == "Adobe" and ordering == "Identity":
            # Identity collection — no UCS2 fallback CMap exists.
            return None
        cmap_name = _UCS2_CMAP_BY_REGISTRY_ORDERING.get((registry, ordering))
        if cmap_name is None:
            return None
        from pypdfbox.fontbox.cmap import CMapParser

        try:
            self._cmap_ucs2 = CMapParser.parse_predefined(cmap_name)
        except OSError:
            self._cmap_ucs2 = None
        return self._cmap_ucs2

    # ---------- code -> CID / GID ----------

    def code_to_cid(self, code: int) -> int:
        """Map an input character code to a CID through the encoding CMap.

        Mirrors upstream ``PDType0Font.codeToCID`` which delegates to the
        descendant CIDFont's ``codeToCID``. The descendant resolves the
        code against the *parent's* encoding CMap (PDF 32000-1 §9.7.4.3):

        * :class:`PDCIDFontType0` — ``cmap.toCID(code)`` verbatim, so a
          code the CMap maps to CID 0 yields 0 (no fall-through).
        * :class:`PDCIDFontType2` — when the CMap carries *only* Unicode
          mappings (e.g. an Adobe ``*-UCS2`` collection used as
          ``/Encoding``) the first Unicode codepoint of ``toUnicode(code)``
          is returned; otherwise ``cmap.toCID(code)``.

        Both descendant paths return ``cmap.toCID(code)`` unconditionally
        when the CMap has CID mappings — including the ``0`` (`.notdef`)
        result for an unmapped code such as ``0xFFFF`` under a Unicode
        encoding CMap. The previous fall-through to the descendant's own
        ``code_to_cid`` (which echoed the raw code) diverged from PDFBox
        for exactly those unmapped-to-zero codes.
        """
        descendant = self.get_descendant_font()
        if descendant is not None:
            return descendant.code_to_cid(code)
        # No descendant (bare wrapper / malformed dict): resolve directly
        # against the encoding CMap, mirroring the descendant logic.
        cmap = self.get_cmap()
        if cmap is None:
            return int(code)
        return cmap.to_cid(code)

    def code_to_gid(self, code: int) -> int:
        """Map an input character code to a glyph index.

        Resolves code → CID via the encoding CMap, then CID → GID via
        the descendant font's ``/CIDToGIDMap`` (Type2). For Type0/CFF
        descendants the GID equals the CID, mirroring upstream behavior.

        When the descendant TTF carries a GSUB table, the resulting GID
        is run through any active **single-substitution** lookups
        (lookup type 1) for the current GSUB feature set — see
        :meth:`set_gsub_features`. Many-to-one (ligature) lookups are
        applied on a glyph *run* rather than a single glyph, so callers
        that need ligature shaping should use :meth:`apply_gsub_features`
        on the post-``code_to_gid`` GID list.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return self.code_to_cid(code)
        # Mirrors upstream ``PDType0Font.codeToGID`` which delegates to
        # ``descendantFont.codeToGID(code)``. The two descendant flavours
        # carry different CID→GID maps:
        #   * :class:`PDCIDFontType2` exposes ``cid_to_gid`` (the
        #     ``/CIDToGIDMap`` stream / Identity), so feed it the CID.
        #   * :class:`PDCIDFontType0` has no ``/CIDToGIDMap``; its
        #     ``code_to_gid`` resolves the CID through the embedded
        #     CID-keyed CFF charset (CID 40 → charset-index 10, *not*
        #     the identity GID == CID the previous fall-back assumed).
        # Routing the Type0 case through the descendant's own
        # ``code_to_gid`` recovers the charset-mapped GID.
        from .pd_cid_font_type2 import PDCIDFontType2

        if isinstance(descendant, PDCIDFontType2):
            # Upstream delegates the raw code: a non-embedded descendant
            # resolves it through its substitute font (``toUnicode`` ->
            # substitute cmap), an embedded one through code -> CID ->
            # ``/CIDToGIDMap``.
            gid = int(descendant.code_to_gid(code))
        elif callable(cid_to_gid := getattr(descendant, "cid_to_gid", None)):
            gid = int(cid_to_gid(self.code_to_cid(code)))
        else:
            descendant_code_to_gid = getattr(descendant, "code_to_gid", None)
            gid = (
                int(descendant_code_to_gid(code))
                if callable(descendant_code_to_gid)
                else self.code_to_cid(code)
            )

        # GSUB single-substitution — glyph-by-glyph rewrites only.
        gsub = self._get_gsub_table()
        if gsub is not None:
            features = self.get_gsub_features()
            with suppress(Exception):
                gid = int(gsub.get_substitution(gid, None, features))
        return gid

    # ---------- GSUB feature gating ----------

    def set_gsub_features(self, features: Iterable[str] | None) -> None:
        """Override the active GSUB feature tag set for this rendering pass.

        ``features`` is the ordered iterable of OpenType feature tags
        (``"liga"``, ``"dlig"``, ``"calt"``, ``"sups"``, ...) to enable.
        Passing ``None`` reverts to the script-derived default
        (``["liga"]`` for latin) — same behaviour upstream's
        ``PDType0Font.applyGsub`` exhibits when no explicit feature list
        is configured. The ordering is preserved because GSUB applies
        features in the order specified (so a caller can run ``liga``
        before ``sups``, for example).

        ``kern`` is accepted in the list for forward-compatibility but
        is a GPOS feature (positioning, not glyph rewriting) and
        therefore handled by :class:`PDType0Font` GPOS support rather
        than the GSUB pipeline; it is silently ignored at GSUB time.
        """
        if features is None:
            self._gsub_features = None
            return
        # Preserve order, drop duplicates.
        seen: set[str] = set()
        ordered: list[str] = []
        for tag in features:
            t = str(tag)
            if t in seen:
                continue
            seen.add(t)
            ordered.append(t)
        self._gsub_features = ordered

    def get_gsub_features(self) -> list[str]:
        """Return the GSUB feature tags active for this font.

        Defaults are script-derived: ``["liga"]`` for latin scripts (the
        only script we have a default for; other scripts return ``[]``
        which means *no GSUB* — callers should configure features
        explicitly via :meth:`set_gsub_features`). When a previous call
        to :meth:`set_gsub_features` set a custom list, that list wins
        regardless of script.
        """
        if self._gsub_features is not None:
            return list(self._gsub_features)
        # Script-derived default. We resolve the script tag via the
        # GSUB's first-supported-script logic; falling back to "latn"
        # when nothing matches.
        return ["liga"] if self._is_latin_script() else []

    def _is_latin_script(self) -> bool:
        """Return ``True`` when the embedded GSUB advertises latin or
        the table has no script discriminator at all (in which case
        latin defaults are still the safer bet for Type 0 fonts).
        """
        gsub = self._get_gsub_table()
        if gsub is None:
            return True  # no GSUB → harmless default; features won't fire anyway
        try:
            scripts = gsub.get_supported_script_tags()
        except Exception:
            return True
        if not scripts:
            return True
        return any(s in ("latn", "DFLT", "dflt") for s in scripts)

    def _get_gsub_table(self) -> Any | None:
        """Return the descendant TTF's :class:`GlyphSubstitutionTable`,
        or ``None`` when no descendant / no GSUB / parse failure.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return None
        get_ttf = getattr(descendant, "get_true_type_font", None)
        if not callable(get_ttf):
            return None
        try:
            ttf = get_ttf()
        except Exception:
            return None
        if ttf is None:
            return None
        try:
            return ttf.get_gsub()
        except Exception:
            return None

    def apply_gsub_features(self, glyph_ids: list[int]) -> list[int]:
        """Apply the active GSUB feature lookups to a glyph run.

        Mirrors upstream ``PDType0Font.applyGsub`` (exposed in PDFBox
        3.0.x via PDFBOX-5780). Walks every enabled feature's
        :class:`LookupList` in order; for each lookup applies type-1
        (single substitution) and type-4 (ligature) lookups to the
        glyph run. Single substitutions rewrite one GID in place;
        ligature substitutions collapse multi-glyph sequences into one
        ligature GID. Other lookup types (multiple, alternate, context,
        chained, extension, reverse-chaining) are skipped — same set
        upstream skips for the GID-stream-in / GID-stream-out signature.

        Returns a fresh list (input is not mutated).
        """
        if not glyph_ids:
            return []
        gsub = self._get_gsub_table()
        if gsub is None:
            return list(glyph_ids)
        raw = gsub.get_raw_table()
        if raw is None:
            return list(glyph_ids)
        features = self.get_gsub_features()
        if not features:
            return list(glyph_ids)

        glyph_order = list(getattr(gsub, "_glyph_order", []))
        name_to_gid: dict[str, int] = dict(getattr(gsub, "_glyph_name_to_gid", {}))
        if not glyph_order or not name_to_gid:
            return list(glyph_ids)

        feature_indices = self._collect_gsub_feature_indices(raw, features)
        if not feature_indices:
            return list(glyph_ids)

        feature_records = raw.FeatureList.FeatureRecord
        lookups = raw.LookupList.Lookup
        result = list(glyph_ids)
        for fi in feature_indices:
            if fi < 0 or fi >= len(feature_records):
                continue
            for lookup_index in feature_records[fi].Feature.LookupListIndex:
                if lookup_index < 0 or lookup_index >= len(lookups):
                    continue
                lookup = lookups[lookup_index]
                lt = int(lookup.LookupType)
                if lt == 1:
                    result = self._apply_single_run(lookup, result, glyph_order, name_to_gid)
                elif lt == 4:
                    result = self._apply_ligature_run(lookup, result, glyph_order, name_to_gid)
                # Other types skipped (matches upstream applyGsub).
        return result

    @staticmethod
    def _collect_gsub_feature_indices(
        raw: Any, enabled_features: list[str]
    ) -> list[int]:
        """Return feature-record indices for feature tags in
        ``enabled_features``, preserving the caller's order.
        """
        feature_records = raw.FeatureList.FeatureRecord
        # Walk every script's default + per-language feature index list
        # so we don't miss features that live exclusively under a
        # non-default LangSys. Dedup by feature index (multiple
        # LangSys can point at the same FeatureRecord).
        seen: set[int] = set()
        gathered: list[int] = []
        scripts = getattr(raw.ScriptList, "ScriptRecord", None) or []
        for sr in scripts:
            default_ls = getattr(sr.Script, "DefaultLangSys", None)
            lang_records = getattr(sr.Script, "LangSysRecord", None) or []
            lang_systems = [default_ls, *(lsr.LangSys for lsr in lang_records)]
            for ls in lang_systems:
                if ls is None:
                    continue
                req = int(getattr(ls, "ReqFeatureIndex", 0xFFFF))
                if req != 0xFFFF and req not in seen:
                    seen.add(req)
                    gathered.append(req)
                for idx in getattr(ls, "FeatureIndex", None) or []:
                    i = int(idx)
                    if i not in seen:
                        seen.add(i)
                        gathered.append(i)

        def tag_for(fi: int) -> str:
            return str(feature_records[fi].FeatureTag).strip()

        filtered = [fi for fi in gathered if tag_for(fi) in enabled_features]
        filtered.sort(key=lambda fi: enabled_features.index(tag_for(fi)))
        return filtered

    @staticmethod
    def _apply_single_run(
        lookup: Any,
        glyph_ids: list[int],
        glyph_order: list[str],
        name_to_gid: dict[str, int],
    ) -> list[int]:
        """Apply a type-1 (single) substitution lookup across the glyph run."""
        out: list[int] = []
        for gid in glyph_ids:
            new_gid = gid
            if 0 <= gid < len(glyph_order):
                src_name = glyph_order[gid]
                for subtable in lookup.SubTable or []:
                    mapping = getattr(subtable, "mapping", None)
                    if not mapping:
                        continue
                    dst = mapping.get(src_name)
                    if dst is None:
                        continue
                    cand = name_to_gid.get(dst)
                    if cand is not None:
                        new_gid = cand
                        break
            out.append(new_gid)
        return out

    @staticmethod
    def _apply_ligature_run(
        lookup: Any,
        glyph_ids: list[int],
        glyph_order: list[str],
        name_to_gid: dict[str, int],
    ) -> list[int]:
        """Apply a type-4 (ligature) substitution lookup across the glyph run.

        fontTools exposes ligature subtables with a ``ligatures`` dict
        keyed by *first-component glyph name* whose values are a list of
        ``Ligature`` records carrying ``Component`` (trailing component
        glyph names) and ``LigGlyph`` (output glyph name). Walk the run
        left-to-right, longest-match-wins per the OpenType spec.
        """
        out: list[int] = []
        n = len(glyph_ids)
        i = 0
        while i < n:
            gid = glyph_ids[i]
            consumed = 1
            replacement = gid
            if 0 <= gid < len(glyph_order):
                src_name = glyph_order[gid]
                for subtable in lookup.SubTable or []:
                    ligs = getattr(subtable, "ligatures", None)
                    if not ligs:
                        continue
                    candidates = ligs.get(src_name)
                    if not candidates:
                        continue
                    best_len = 0
                    best_lig_name: str | None = None
                    for lig in candidates:
                        comps = list(getattr(lig, "Component", None) or [])
                        end = i + 1 + len(comps)
                        if end > n:
                            continue
                        ok = True
                        for k, comp_name in enumerate(comps):
                            comp_gid = name_to_gid.get(comp_name)
                            if comp_gid is None or glyph_ids[i + 1 + k] != comp_gid:
                                ok = False
                                break
                        if ok and len(comps) >= best_len:
                            best_len = len(comps)
                            best_lig_name = getattr(lig, "LigGlyph", None)
                    if best_lig_name is not None:
                        new_gid = name_to_gid.get(best_lig_name)
                        if new_gid is not None:
                            replacement = new_gid
                            consumed = 1 + best_len
                            break
            out.append(replacement)
            i += consumed
        return out

    # ---------- read_code (PDF 32000-1 §9.7.6.2) ----------

    def read_code(  # type: ignore[override]
        self, input_bytes: bytes, offset: int = 0
    ) -> tuple[int, int]:
        """Read one character code from ``input_bytes`` starting at
        ``offset``. Returns ``(code, bytes_consumed)``.

        Delegates to the active CMap's ``read_code`` when one is parsed;
        otherwise falls back to a single-byte read (Adobe Reader's
        behavior when no CMap is available).

        :raises OSError: if the CMap has no codespace range.
        """
        if offset < 0 or offset >= len(input_bytes):
            return (0, 0)
        cmap = self.get_cmap()
        if cmap is None:
            return (input_bytes[offset] & 0xFF, 1)
        stream = io.BytesIO(bytes(input_bytes[offset:]))
        before = stream.tell()
        code = cmap.read_code(stream)
        consumed = stream.tell() - before
        if consumed == 1:
            min_length = cmap.get_min_code_length()
            max_length = cmap.get_max_code_length()
            if min_length > max_length:
                # PDFBOX-6435: the CMap has no codespace range. Checked here
                # and not in CMap.read_code, which keeps a one-byte fallback
                # for a /ToUnicode CMap without codespace ranges.
                raise OSError(
                    f"Can't read {min_length} bytes into {max_length}-sized buffer"
                )
        if consumed <= 0:
            consumed = 1
        return (code, consumed)

    # ---------- glyph metrics ----------

    def get_glyph_width(self, code: int) -> float:
        """Width of the glyph for ``code`` in 1/1000 em.

        Resolves code → CID, then defers to the descendant CIDFont's
        ``get_glyph_width(cid)``. Returns ``0.0`` when no descendant
        font is present.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return 0.0
        return descendant.get_glyph_width(self.code_to_cid(code))

    # ---------- writing direction ----------

    def is_vertical(self) -> bool:
        """``True`` when the active CMap declares ``/WMode 1`` (vertical
        writing). Defaults to ``False`` for missing CMaps.
        """
        cmap = self.get_cmap()
        if cmap is None:
            return False
        return cmap.get_wmode() == 1

    def is_vertical_writing(self) -> bool:
        """Alias for :meth:`is_vertical`. Mirrors upstream's documented
        synonym ``isVerticalWriting`` (kept for callers that prefer the
        spelled-out name from PDF 32000-1 §9.7.5.2).
        """
        return self.is_vertical()

    def has_explicit_writing_mode(self) -> bool:
        """``True`` when the font's ``/Encoding`` is an embedded CMap
        stream that explicitly carries a ``/WMode`` entry.

        Predefined CMap names (``Identity-H``, ``Identity-V``, ``GBK-EUC-H``,
        ...) carry an *implicit* WMode baked into the CMap's identity.
        Custom CMap streams may or may not declare ``/WMode`` explicitly;
        this helper distinguishes the two cases so callers can decide
        whether to fall back to a heuristic (e.g. inspecting the CMap
        name suffix) or trust the dictionary entry.

        Not present on upstream verbatim — added so vertical-writing
        tooling can branch on whether the CMap stream is authoritative.
        """
        raw = self._dict.get_dictionary_object(_ENCODING)
        if not isinstance(raw, COSStream):
            return False
        wmode_entry = raw.get_dictionary_object(COSName.get_pdf_name("WMode"))
        return wmode_entry is not None

    # ---------- to_unicode ----------

    def to_unicode(self, code: int) -> str | None:  # type: ignore[override]
        """Return the Unicode string for ``code``.

        Tries the ``/ToUnicode`` CMap first, then the encoding CMap's own
        bf-mappings, then the predefined ``*-UCS2`` CMap matched on the
        descendant's ``/CIDSystemInfo`` (Registry, Ordering), and finally
        the embedded TTF's reverse cmap (PDFBOX-5324) when the descendant
        is a CIDFontType2. Mirrors upstream ``PDType0Font.toUnicode``.
        """
        to_unicode_cmap = self.get_to_unicode_cmap()
        if to_unicode_cmap is not None and to_unicode_cmap.has_unicode_mappings():
            mapped = to_unicode_cmap.to_unicode(code)
            if mapped is not None:
                return mapped
        cmap = self.get_cmap()
        if cmap is not None and cmap.has_unicode_mappings():
            mapped = cmap.to_unicode(code)
            if mapped is not None:
                return mapped
        # Predefined Adobe ``*-UCS2`` CMap keyed on the CID — used when
        # the encoding CMap has no unicode bf-mappings of its own; the
        # canonical Identity-H case for CJK fonts that lean on the
        # predefined UCS2 fallback.
        ucs2 = self.get_cmap_ucs2()
        if ucs2 is not None and ucs2.has_unicode_mappings():
            cid = self.code_to_cid(code)
            mapped = ucs2.to_unicode(cid)
            if mapped is not None:
                return mapped
        # PDFBOX-5324 fallback — read the unicode value directly out of
        # the embedded TTF's cmap. Only applies when the descendant is a
        # CIDFontType2 with an embedded program.
        return self._unicode_from_embedded_cmap(code)

    def _unicode_from_embedded_cmap(self, code: int) -> str | None:
        """Reverse-lookup a glyph in the embedded TTF's unicode cmap.

        Mirrors upstream's PDFBOX-5324 fallback: for CIDFontType2
        descendants with an embedded program, walk the unicode cmap
        backwards from GID -> codepoint when no other to_unicode source
        can answer.
        """
        from .pd_cid_font_type2 import PDCIDFontType2

        descendant = self.get_descendant_font()
        if not isinstance(descendant, PDCIDFontType2):
            return None
        ttf = descendant.get_true_type_font()
        if ttf is None:
            return None
        # Resolve the parent character code through the Type0 CMap first.
        # The descendant receives CIDs, not raw character codes; skipping
        # this step breaks embedded-cmap fallback for non-Identity encodings.
        try:
            cid = self.code_to_cid(code)
            if descendant.is_embedded():
                gid = descendant.code_to_gid(code)
            else:
                # PDFBOX-5331 fallback: avoid the descendant's substitute-font
                # GID path and use the CMap-resolved CID directly.
                gid = descendant.code_to_cid(cid)
        except Exception:
            return None
        if gid <= 0:
            return None
        # fontTools' cmap subtable carries a ``cmap`` dict (codepoint ->
        # glyph name). Reverse-walk it for the first codepoint pointing
        # to our glyph name.
        inner = getattr(ttf, "_tt", None)
        if inner is None or "cmap" not in inner:
            return None
        try:
            order = inner.getGlyphOrder()
            if not 0 <= gid < len(order):
                return None
            target_name = order[gid]
            # PDFBOX-6370: a crafted cmap is read with the limited readers
            from pypdfbox.fontbox.ttf._cmap_limits import best_cmap as _best

            best_cmap = _best(inner)
            if not best_cmap:
                return None
            for cp, name in best_cmap.items():
                if name == target_name:
                    return chr(cp)
        except (KeyError, AttributeError):
            return None
        return None

    # ---------- embedding / damage ----------

    def is_embedded(self) -> bool:
        """``True`` when the descendant CIDFont's font program is
        embedded in the file.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return False
        return descendant.is_embedded()

    def is_encoded_via_substitute(self) -> bool:
        """PDFBOX-6292: an Identity CMap without ``/ToUnicode`` over a
        non-embedded CIDFontType2: upstream ``encode()`` returns the
        substitute's GIDs, so the codes need not exist in the PDF.

        Mirrors upstream ``PDType0Font.isEncodedViaSubstitute``.
        """
        from .pd_cid_font_type2 import PDCIDFontType2

        if self.is_embedded():
            return False
        if not isinstance(self.get_descendant_font(), PDCIDFontType2):
            return False
        cmap = self.get_cmap()
        if cmap is None:
            return False
        name = cmap.get_name()
        return (
            name is not None
            and name.startswith("Identity-")
            and not self._dict.contains_key(_TO_UNICODE)
        )

    def is_damaged(self) -> bool:
        """``True`` when the descendant CIDFont's embedded font program
        failed to parse. Mirrors upstream ``PDType0Font.isDamaged`` which
        delegates to the descendant's ``isDamaged`` (the parent dict has
        no embeddable program of its own).
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return False
        return descendant.is_damaged()

    # ---------- /BaseFont / Standard14 ----------

    def get_base_font(self) -> str | None:
        """Return the ``/BaseFont`` (PostScript name) entry.

        Mirrors upstream ``PDType0Font.getBaseFont``. ``get_name`` is the
        PDFBox public-API spelling and forwards to the same value; both
        accessors are kept for callers that prefer the dictionary-key
        spelling.
        """
        return self._dict.get_name_as_string(_BASE_FONT)

    def is_standard14(self) -> bool:
        """Type 0 (composite) fonts are never one of the 14 PDF standard
        fonts. Mirrors upstream ``PDType0Font.isStandard14`` which hard-
        codes ``return false``.
        """
        return False

    # ---------- /Encoding predicates ----------

    def is_cmap_predefined(self) -> bool:
        """``True`` when ``/Encoding`` is one of the predefined CMap names
        (a ``COSName`` rather than an embedded ``COSStream``).

        Mirrors upstream ``PDType0Font.isCMapPredefined`` (the private
        boolean field set by ``readEncoding`` when the encoding entry is
        a ``COSName``). Surfaced publicly so callers reasoning about the
        ``/ToUnicode`` fallback chain (PDFBOX-6022) can branch on the
        same condition upstream branches on.
        """
        raw = self._dict.get_dictionary_object(_ENCODING)
        return isinstance(raw, COSName)

    def is_descendant_cjk(self) -> bool:
        """``True`` when the descendant CIDFont uses one of the four
        Adobe CJK character collections (``Adobe-GB1`` / ``Adobe-CNS1`` /
        ``Adobe-Japan1`` / ``Adobe-Korea1``).

        Mirrors upstream ``PDType0Font.isDescendantCJK`` (the private
        boolean field set by ``readEncoding``). Combined with
        :meth:`is_cmap_predefined` this is the condition under which
        ``toUnicode`` falls back to the ``*-UCS2`` CMap rather than to
        an Identity codepoint (PDFBOX-6022 / §9.10.2).
        """
        info = self.get_cid_system_info()
        if info is None:
            return False
        registry = info.get_registry()
        ordering = info.get_ordering()
        if registry != "Adobe" or ordering is None:
            return False
        return ordering in _CJK_ORDERINGS

    # ---------- glyph paths ----------

    def get_path(self, code: int) -> list[tuple[Any, ...]]:
        """Return the glyph outline for ``code`` in *font units*.

        Mirrors upstream ``PDType0Font.getPath(int code)`` which forwards
        the raw code to the descendant CIDFont's ``getPath(code)``. The
        descendant consults its program (TrueType ``glyf`` for
        :class:`PDCIDFontType2`, CFF ``CharString`` for
        :class:`PDCIDFontType0`, or the substitute of a non-embedded font)
        and returns an empty list when no program is available.
        """
        from .pd_cid_font_type0 import PDCIDFontType0
        from .pd_cid_font_type2 import PDCIDFontType2

        descendant = self.get_descendant_font()
        if descendant is None:
            return []
        if isinstance(descendant, (PDCIDFontType0, PDCIDFontType2)):
            # upstream: descendantFont.getPath(code), raw code (the
            # descendant resolves it, including the substitute-font path)
            return list(descendant.get_path(code))
        get_glyph_path = getattr(descendant, "get_glyph_path", None)
        if not callable(get_glyph_path):
            return []
        return list(get_glyph_path(self.code_to_cid(code)))

    def get_normalized_path(self, code: int) -> list[tuple[Any, ...]]:
        """Return the glyph outline for ``code`` normalized to 1/1000 em.

        Mirrors upstream ``PDType0Font.getNormalizedPath(int)`` which
        forwards to the descendant CIDFont. The descendant scales the
        embedded program's outline by ``1000 / unitsPerEm`` so downstream
        consumers see a single unit system regardless of the font's
        native upem.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return []
        from .pd_cid_font_type0 import PDCIDFontType0
        from .pd_cid_font_type2 import PDCIDFontType2

        if isinstance(descendant, (PDCIDFontType0, PDCIDFontType2)):
            return list(descendant.get_normalized_path(code))
        get_normalized = getattr(descendant, "get_normalized_path", None)
        if not callable(get_normalized):
            return []
        return list(get_normalized(self.code_to_cid(code)))

    def get_hinted_normalized_path(self, code: int, ppem: int) -> Any:
        """Grid-fitted (TrueType-hinted) normalized outline for ``code`` at
        ``ppem``, or ``None`` to use the unhinted path.

        Mirrors upstream ``PDType0Font.getHintedNormalizedPath(int, int)``:
        PDCIDFont's implementation returns ``None`` and only
        :class:`PDCIDFontType2` overrides it, so the dispatch alone gives
        the hinted path for a TrueType-based descendant and ``None`` for a
        CFF-based one.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return None
        getter = getattr(descendant, "get_hinted_normalized_path", None)
        if not callable(getter):
            return None
        return getter(code, ppem)

    # ---------- GSUB / cmap-lookup accessors ----------

    def get_gsub_data(self) -> Any | None:
        """Return the descendant TTF's parsed GSUB table, or ``None``.

        Mirrors upstream ``PDType0Font.getGsubData`` which exposes the
        per-font ``GsubData`` populated at embed time. For read-only
        Type 0 fonts (no embedder) we fall back to the descendant TTF's
        parsed GSUB so callers can still inspect feature lists.
        """
        return self._get_gsub_table()

    def get_cmap_lookup(self) -> Any | None:
        """Return the descendant TTF's unicode-cmap lookup, or ``None``.

        Mirrors upstream ``PDType0Font.getCmapLookup`` which surfaces the
        :class:`CmapLookup` the embedder used to resolve codepoints.
        For read-only Type 0 fonts the lookup is derived from the
        descendant's embedded TrueType program.
        """
        from .pd_cid_font_type2 import PDCIDFontType2

        descendant = self.get_descendant_font()
        if not isinstance(descendant, PDCIDFontType2):
            return None
        ttf = descendant.get_true_type_font()
        if ttf is None:
            return None
        get_unicode = getattr(ttf, "get_unicode_cmap_lookup", None)
        if callable(get_unicode):
            try:
                return get_unicode()
            except Exception:  # defensive: malformed cmap
                return None
        # Fall back to fontTools' best cmap. Reverse map glyph-name -> cp.
        inner = getattr(ttf, "_tt", None)
        if inner is None or "cmap" not in inner:
            return None
        from pypdfbox.fontbox.ttf._cmap_limits import best_cmap

        try:
            return best_cmap(inner)
        except (KeyError, AttributeError):
            return None

    # ---------- /Standard14 width override ----------

    def get_standard14_width(self, code: int) -> float:
        """Type 0 fonts have no Standard14 width table.

        Mirrors upstream ``PDType0Font.getStandard14Width`` which throws
        :class:`UnsupportedOperationException`. Composite fonts derive
        widths from the descendant's ``/W`` array or embedded program,
        not from the AFM-backed Standard14 width path used by
        :class:`PDType1Font`.
        """
        del code
        raise NotImplementedError(
            "PDType0Font does not support Standard14 widths"
        )

    # ---------- has_explicit_width override ----------

    def has_explicit_width(self, code: int) -> bool:
        """``True`` when the descendant CIDFont specifies an explicit
        width for ``code``.

        Overrides :meth:`PDFont.has_explicit_width` — Type 0 fonts carry
        no ``/Widths`` of their own; the lookup goes through the
        descendant's ``/W`` array. Mirrors upstream
        ``PDType0Font.hasExplicitWidth`` which forwards to the
        descendant.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return False
        has = getattr(descendant, "has_explicit_width", None)
        if not callable(has):
            return False
        return bool(has(code))

    # ---------- read_encoding (parsing trigger) ----------

    def read_encoding(self) -> None:
        """Force-parse ``/Encoding`` and prime the UCS2 fallback cache.

        Mirrors upstream's private ``PDType0Font.readEncoding()`` /
        ``fetchCMapUCS2()`` which run from the constructor. pypdfbox is
        lazy by default — calling this method is equivalent to touching
        :meth:`get_cmap` and :meth:`get_cmap_ucs2` once, and exists so
        upstream-style call sites that *expect* the parsing side-effect
        remain straightforward to port.
        """
        # Touching the lazy accessors performs the same work upstream's
        # constructor does eagerly. Errors are swallowed: upstream logs
        # a warning rather than raising on bad encodings.
        with suppress(Exception):
            self.get_cmap()
        with suppress(Exception):
            self.get_cmap_ucs2()

    def fetch_c_map_ucs2(self) -> None:
        """Force-parse the predefined UCS2 fallback CMap.

        Mirrors upstream's private ``PDType0Font.fetchCMapUCS2()``
        (Java line 398) which runs from the constructor when
        ``/Encoding`` is a predefined CMap name (excluding Identity-H/V)
        or the descendant font uses one of the Adobe CJK character
        collections. pypdfbox is lazy by default — this method primes
        :meth:`get_cmap_ucs2`'s cache without surfacing parse errors
        (upstream logs a warning rather than raising).
        """
        with suppress(Exception):
            self.get_cmap_ucs2()

    # ---------- upstream-named accessors (literal camelCase → snake) ----------

    def get_c_map(self) -> CMap | None:
        """Alias for :meth:`get_cmap`. Mirrors upstream
        ``PDType0Font.getCMap()`` (Java line 471) under the literal
        camelCase → snake_case conversion (``getCMap`` → ``get_c_map``).
        Behaviorally identical to :meth:`get_cmap`.
        """
        return self.get_cmap()

    def get_c_map_ucs2(self) -> CMap | None:
        """Alias for :meth:`get_cmap_ucs2`. Mirrors upstream
        ``PDType0Font.getCMapUCS2()`` (Java line 482) under the literal
        camelCase → snake_case conversion. Behaviorally identical.
        """
        return self.get_cmap_ucs2()

    # ---------- /BaseFont (PDFont override) ----------

    def get_name(self) -> str | None:
        """Return the font's PostScript name.

        Overrides :meth:`PDFont.get_name` to mirror upstream
        ``PDType0Font.getName()`` (Java line 651-655) which forwards to
        ``getBaseFont()`` — both return the ``/BaseFont`` entry, so the
        observable behaviour is unchanged. The override exists so callers
        that look up the method on the concrete class find it directly.
        """
        return self.get_base_font()

    # ---------- diagnostics ----------

    def to_string(self) -> str:
        """Return the upstream ``PDType0Font.toString`` representation.

        Mirrors Java line 710-719:

            ``PDType0Font/<DescendantClass>, PostScript name: <BaseFont>``

        Surfaced as a public method (rather than only via :meth:`__repr__`)
        so call sites ported from upstream Java keep their explicit
        ``font.toString()`` invocations.
        """
        descendant = self.get_descendant_font()
        descendant_name = type(descendant).__name__ if descendant is not None else None
        return (
            f"{type(self).__name__}/{descendant_name},"
            f" PostScript name: {self.get_base_font()}"
        )

    def __repr__(self) -> str:
        """Delegates to :meth:`to_string` so REPL / log output matches
        the upstream ``toString`` formatting verbatim.
        """
        return self.to_string()

    # ---------- glyph / metric delegators ----------

    def has_glyph(self, code: int) -> bool:
        """``True`` when the descendant CIDFont reports a non-zero advance
        for the CID resolved from ``code``.

        Mirrors upstream ``PDType0Font.hasGlyph(int)`` — Type 0 has no
        glyph store of its own, so the question is delegated to the
        descendant after CID resolution.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return False
        from .pd_cid_font_type0 import PDCIDFontType0
        from .pd_cid_font_type2 import PDCIDFontType2

        if isinstance(descendant, (PDCIDFontType0, PDCIDFontType2)):
            # upstream PDCIDFontType0/2.hasGlyph take the raw code
            return descendant.has_glyph(code)
        return descendant.has_glyph(self.code_to_cid(code))

    def get_width_from_font(self, code: int) -> float:
        """Glyph advance read directly from the descendant's embedded
        program (rather than the ``/W`` array).

        Mirrors upstream ``PDType0Font.getWidthFromFont`` which forwards
        to the descendant after CID resolution. Returns ``0.0`` when the
        descendant cannot supply a font-derived width (e.g. no embedded
        program, or the descendant is :class:`PDCIDFontType0` with a CFF
        program that lacks the metric).
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return 0.0
        get_wff = getattr(descendant, "get_width_from_font", None)
        if not callable(get_wff):
            return 0.0
        from .pd_cid_font_type0 import PDCIDFontType0
        from .pd_cid_font_type2 import PDCIDFontType2

        if isinstance(descendant, (PDCIDFontType0, PDCIDFontType2)):
            # upstream PDCIDFontType0/2.getWidthFromFont take the raw code
            return float(get_wff(code))
        return float(get_wff(self.code_to_cid(code)))

    def get_displacement(self, code: int) -> tuple[float, float]:
        """Glyph displacement vector ``(dx, dy)`` for ``code`` in em.

        Mirrors upstream ``PDType0Font.getDisplacement`` exactly: when the
        font is vertical, ``dx`` is zero and ``dy`` is the descendant's
        *vertical displacement vector y* (the ``w1y`` component of ``/W2``,
        falling back to the displacement-vector-y of ``/DW2`` — default
        ``-1000`` — for CIDs not covered by ``/W2``) scaled by ``1/1000``.
        Otherwise falls through to the horizontal default ``(width/1000, 0)``.

        Note: the vertical advance is the ``/W2`` ``w1y`` metric via
        :meth:`PDCIDFont.get_vertical_displacement_vector_y`, *not* the
        glyph's ``get_height`` (glyph extent). Upstream's
        ``getVerticalDisplacementVectorY`` resolves ``code -> CID`` itself,
        so we pass the raw ``code`` through.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return (self.get_glyph_width(code) / 1000.0, 0.0)
        if self.is_vertical():
            return (
                0.0,
                descendant.get_vertical_displacement_vector_y(code) / 1000.0,
            )
        return (descendant.get_glyph_width(self.code_to_cid(code)) / 1000.0, 0.0)

    def get_position_vector(self, code: int) -> tuple[float, float]:
        """Position vector ``(v_x, v_y)`` for ``code`` in em (units of
        1/1 em, i.e. already scaled from 1/1000 em).

        Mirrors upstream ``PDType0Font.getPositionVector`` which scales
        the descendant's raw 1/1000-em vector by ``-1/1000`` (negation
        per PDF 32000-1 §9.7.3 Note for vertical writing — the position
        vector is *added* to the origin rather than subtracted).
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return (0.0, 0.0)
        v_x, v_y = descendant.get_position_vector(self.code_to_cid(code))
        return (-v_x / 1000.0, -v_y / 1000.0)

    # ---------- glyph-ID encoding ----------

    def encode_glyph_id(self, glyph_id: int) -> bytes:
        """Encode a glyph index ``glyph_id`` as the two-byte big-endian
        sequence used in Identity-H/Identity-V content streams.

        Mirrors upstream ``PDType0Font.encodeGlyphId(int)`` which forwards
        to the descendant. For TrueType-backed Type 0 fonts under
        Identity-H the GID and CID coincide (``/CIDToGIDMap /Identity``)
        so the descendant's encoding is a plain 2-byte big-endian write
        of the GID, which is what we emit here when the descendant lacks
        a more specialised encoder.
        """
        descendant = self.get_descendant_font()
        if descendant is not None:
            encoder = getattr(descendant, "encode_glyph_id", None)
            if callable(encoder):
                return bytes(encoder(glyph_id))
        return (int(glyph_id) & 0xFFFF).to_bytes(2, "big")

    # ---------- /FontMatrix ----------

    def get_font_matrix(self) -> list[float]:
        """Return the 6-element ``/FontMatrix`` for this composite font.

        PDF 32000-1 §9.2.4 fixes the Type 0 font matrix at
        ``[0.001 0 0 0.001 0 0]`` — composite fonts always express glyph
        metrics in 1/1000 em. Mirrors upstream ``PDType0Font.getFontMatrix``.
        """
        return list(_DEFAULT_FONT_MATRIX)

    # ---------- /FontBBox (descendant fallback) ----------

    def get_bounding_box(self) -> PDRectangle | None:
        """Return the descendant's font bounding box as a
        :class:`PDRectangle`, or ``None`` when no descendant / bbox is
        present. Mirrors upstream ``PDType0Font.getBoundingBox``.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return None
        return descendant.get_bounding_box()

    # ---------- glyph metrics (upstream-named aliases) ----------

    def get_width(self, code: int) -> float:
        """Alias for :meth:`get_glyph_width` — mirrors upstream
        ``PDType0Font.getWidth(int)``."""
        return self.get_glyph_width(code)

    def get_height(self, code: int) -> float:
        """Vertical advance for ``code`` (only meaningful for vertical
        writing). Resolves code → CID then asks the descendant for its
        ``/W2`` entry. Returns ``0.0`` when no descendant or no vertical
        metric is available — mirrors upstream
        ``PDType0Font.getHeight(int)``.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return 0.0
        return descendant.get_height(self.code_to_cid(code))

    def get_average_font_width(self) -> float:
        """Return the descendant CIDFont's mean glyph advance.

        Mirrors upstream ``PDType0Font.getAverageFontWidth`` which
        forwards to the descendant — the parent dict has no ``/Widths``
        of its own.
        """
        descendant = self.get_descendant_font()
        if descendant is None:
            return 0.0
        return descendant.get_average_font_width()

    def get_string_width(self, text: str) -> float:
        """Total advance width of ``text`` in 1/1000 em.

        Mirrors upstream ``PDType0Font.getStringWidth(String)``
        (PDFBOX-6287): per codepoint, the bytes from :meth:`encode` are
        walked through :meth:`read_code`, and :meth:`get_glyph_width` is
        accumulated for each code. The per-codepoint total is cached in
        ``_codepoint_to_width_map``, except for the lenient ``.notdef``
        substitutions that :meth:`encode` itself does not cache (upstream
        throws there), so a later ``/ToUnicode`` or CMap change can still
        resolve them.
        """
        cache = self._codepoint_to_width_map
        encoded_cache = self._codepoint_to_encoding_map
        total = 0.0
        for ch in text:
            code_point = ord(ch)
            code_point_width = cache.get(code_point)
            if code_point_width is None:
                code_point_width = 0.0
                encoded = self.encode(code_point)
                offset = 0
                n = len(encoded)
                while offset < n:
                    code, consumed = self.read_code(encoded, offset)
                    if consumed <= 0:
                        break
                    code_point_width += self.get_glyph_width(code)
                    offset += consumed
                if code_point in encoded_cache:
                    cache[code_point] = code_point_width
            total += code_point_width
        return total

    # ---------- str <-> bytes (encoding via the active CMap) ----------

    def encode(self, text: str | int) -> bytes:
        """Encode either a Python string or a single Unicode codepoint to
        the font's raw byte representation.

        Polymorphic to mirror upstream PDFBox's two ``encode`` overloads:

        * ``encode(String)`` — the public, ``final`` String API used by
          content-stream writers; iterates codepoints and concatenates
          per-codepoint outputs.
        * ``encode(int unicode)`` — the protected single-codepoint API
          implemented per font subclass. ``PDType0Font`` delegates to its
          descendant CIDFont, but we inline the equivalent logic here so
          callers can encode without first materialising a one-character
          string.

        For Identity-H / Identity-V the codepoint *is* the CID and is
        emitted as a 2-byte big-endian sequence. For predefined Adobe
        UCS2-mapped CMaps the encoding cmap's reverse lookup
        (``get_codes_from_unicode``) is consulted. For embedded
        non-Identity CMaps without a reverse mapping the codepoint is
        replaced with the bytes of CID 0 (``.notdef``).

        Per-codepoint results are memoised in the shared
        :attr:`PDFont._codepoint_to_encoding_map` cache (PDFBOX-6287). The lenient
        ``.notdef`` substitutions (where upstream raises instead) are not
        cached, so a later ``/ToUnicode`` or CMap change can still resolve
        them.
        """
        cmap = self.get_cmap()
        # Embedded Identity-keyed fonts (the ones produced by load_ttf /
        # load_otf) emit the embedded program's *glyph id* as the CID, not
        # the raw Unicode codepoint — mirrors upstream PDCIDFontType2.encode
        # (PDCIDFontType2.java:357-407): for an embedded font under an
        # Identity- CMap the CID is ``cmap.getGlyphId(unicode)``. The 2-byte
        # CID is then mapped back to a glyph through /CIDToGIDMap (Identity
        # for a full embed; a remap stream after subsetting). Without this,
        # a freshly embedded font renders the wrong glyphs because the
        # content-stream codes would be Unicode codepoints, not glyph ids.
        use_embedded = self._use_embedded_encode(cmap)
        # A non-embedded CIDFontType2 under an Identity- CMap writes the
        # substitute font's glyph id, and under a predefined "Uni..." CMap
        # the raw Unicode value (PDFBOX-5953, 3.0 branch); delegate to the
        # descendant exactly as upstream's encode(int) does.
        use_predefined = not use_embedded and (
            self._use_substitute_identity_encode(cmap)
            or self._use_predefined_unicode_encode()
        )
        if isinstance(text, int):
            return self._encode_unicode(text, cmap, use_embedded, use_predefined)
        out = bytearray()
        for ch in text:
            out.extend(
                self._encode_unicode(ord(ch), cmap, use_embedded, use_predefined)
            )
        return bytes(out)

    def _encode_unicode(
        self,
        cp: int,
        cmap: CMap | None,
        use_embedded: bool,
        use_predefined: bool,
    ) -> bytes:
        """Encode one codepoint through the shared ``codepointToEncodingMap``
        cache (upstream ``PDType0Font.encode(int)``, PDFBOX-6287)."""
        encoded = self._codepoint_to_encoding_map.get(cp)
        if encoded is not None:
            return encoded
        if use_predefined:
            try:
                encoded = cast("PDCIDFont", self.get_descendant_font()).encode(cp)
            except ValueError:
                # Lenient .notdef substitution (intentional divergence):
                # upstream raises when the substitute has no glyph.
                return (0).to_bytes(2, "big")
        elif use_embedded:
            encoded = self._lookup_embedded_codepoint(cp)
            if encoded is None:
                # Lenient .notdef substitution (intentional divergence).
                return (0).to_bytes(2, "big")
        else:
            encoded = self._lookup_codepoint(cp, cmap)
            if encoded is None:
                return self._notdef_bytes(cmap)
        self._codepoint_to_encoding_map[cp] = encoded
        return encoded

    def _use_embedded_encode(self, cmap: CMap | None) -> bool:
        """``True`` when this font should encode codepoints through the
        embedded descendant program (codepoint -> CID via the embedded TTF
        unicode cmap, with the parent ``/ToUnicode`` fallback), else
        ``False`` (use the predefined-CMap reverse-lookup in
        :meth:`_encode_codepoint`).

        Matches upstream's ``isEmbedded && parent.getCMap().getName()
        .startsWith("Identity-")`` guard in ``PDCIDFontType2.encode``. Only
        an embedded CIDFontType2 under an Identity- parent CMap goes through
        the embedded path. Note the guard is *embedded-ness*, NOT whether the
        embedded program carries a unicode cmap — a symbolic subset font with
        only a ``(3,0)`` cmap (or no cmap at all) still takes this branch and
        relies on the parent ``/ToUnicode`` reverse lookup (the exact path
        upstream ``PDCIDFontType2.encode`` uses when ``cmap == null``).
        """
        if cmap is None:
            return False
        name_getter = getattr(cmap, "get_name", None)
        name = (name_getter() or "") if callable(name_getter) else ""
        if not name.startswith("Identity"):
            return False
        from .pd_cid_font_type2 import PDCIDFontType2

        descendant = self.get_descendant_font()
        if not isinstance(descendant, PDCIDFontType2):
            return False
        try:
            return bool(descendant.is_embedded())
        except Exception:  # defensive: missing /FontFile2 etc.
            return False

    def _use_substitute_identity_encode(self, cmap: CMap | None) -> bool:
        """``True`` for a non-embedded :class:`PDCIDFontType2` descendant
        under an ``Identity-`` CMap: upstream ``PDCIDFontType2.encode``
        then writes ``cmap.getGlyphId(unicode)`` of the substitute font,
        which ``code_to_gid`` reads back as the glyph id (no ``/ToUnicode``)
        or maps through Unicode."""
        if cmap is None:
            return False
        name_getter = getattr(cmap, "get_name", None)
        name = (name_getter() or "") if callable(name_getter) else ""
        if not name.startswith("Identity-"):
            return False
        from .pd_cid_font_type2 import PDCIDFontType2

        descendant = self.get_descendant_font()
        if not isinstance(descendant, PDCIDFontType2):
            return False
        try:
            return not descendant.is_embedded()
        except Exception:  # defensive: malformed descriptor
            return False

    def _use_predefined_unicode_encode(self) -> bool:
        """``True`` for a non-embedded :class:`PDCIDFontType2` descendant
        whose encoding is a predefined ``Uni...`` CMap (not ``Identity-*``)
        with a UCS2 CMap available: the PDFBOX-5953 branch of upstream
        ``PDCIDFontType2.encode``."""
        from .pd_cid_font_type2 import PDCIDFontType2

        descendant = self.get_descendant_font()
        if not isinstance(descendant, PDCIDFontType2):
            return False
        try:
            if descendant.is_embedded():
                return False
            return PDCIDFontType2._is_predefined_unicode_encoding(self)
        except Exception:  # defensive: malformed CMap / descriptor
            return False

    def _encode_embedded_codepoint(self, cp: int, cmap: CMap | None) -> bytes:
        """Encode ``cp`` to its 2-byte CID for an embedded Identity- font.

        Mirrors upstream ``PDCIDFontType2.encode`` (PDCIDFontType2.java
        357-404) for the embedded Identity- branch:

        1. ``cid = cmap.getGlyphId(unicode)`` via the embedded program's
           unicode cmap lookup — when present. A symbolic subset font with
           only a ``(3,0)`` Microsoft-symbol cmap resolves the codepoint
           through that symbol cmap here (the lookup stores the symbol
           ``0xF0xx`` keys verbatim, so the F000 convention is already baked
           into the lookup data — see ``TrueTypeFont.get_unicode_cmap_lookup``).
        2. When that yields ``-1`` / ``0`` (no embedded cmap, or a miss), fall
           back to the parent ``/ToUnicode`` CMap's reverse lookup
           (``getCodesFromUnicode``), which returns the raw descendant byte
           sequence for this codepoint directly.
        3. Only when *both* miss does pypdfbox apply its lenient ``.notdef``
           (CID 0) substitution — a permanent intentional divergence from
           upstream (which raises ``IllegalArgumentException``); see
           CHANGES.md "Active divergences".

        The CID is always emitted as a 16-bit big-endian value
        (``encodeGlyphId``).
        """
        encoded = self._lookup_embedded_codepoint(cp)
        if encoded is None:
            # Lenient .notdef substitution (intentional divergence).
            return (0).to_bytes(2, "big")
        return encoded

    def _lookup_embedded_codepoint(self, cp: int) -> bytes | None:
        """Steps 1-2 of :meth:`_encode_embedded_codepoint`; ``None`` when
        both the embedded cmap and the ``/ToUnicode`` reverse lookup miss."""
        cid = -1
        gid_lookup = self._embedded_cmap_lookup()
        if gid_lookup is not None:
            getter = getattr(gid_lookup, "get_glyph_id", None)
            if callable(getter):
                try:
                    cid = int(getter(cp) or 0)
                except Exception:  # odd cmaps / surrogate inputs
                    cid = -1
        if cid in (-1, 0):
            # Parent /ToUnicode reverse lookup — upstream's ``cmap == null``
            # / lookup-miss fallback. Yields the raw descendant byte sequence.
            to_unicode = self.get_to_unicode_cmap()
            if to_unicode is not None:
                try:
                    codes = to_unicode.get_codes_from_unicode(chr(cp))
                except Exception:  # lenient parsers / odd CMaps
                    codes = None
                if codes is not None:
                    return bytes(codes)
            return None
        return (cid & 0xFFFF).to_bytes(2, "big")

    def _embedded_cmap_lookup(self) -> Any | None:
        """Return the embedded descendant program's unicode cmap lookup, or
        ``None`` when the descendant is not a CIDFontType2 or carries no
        unicode cmap (e.g. a symbolic font with only a ``(3,0)`` cmap that
        does not resolve the requested codepoint, or no cmap at all).
        """
        from .pd_cid_font_type2 import PDCIDFontType2

        descendant = self.get_descendant_font()
        if not isinstance(descendant, PDCIDFontType2):
            return None
        return descendant.get_cmap_lookup()

    def encode_string(self, text: str) -> bytes:
        """Encode a Python string with GSUB-aware ligature substitution.

        Mirrors upstream's public ``PDType0Font.encode(String)`` plus the
        GSUB-application path that runs when the descendant TTF carries a
        ``GSUB`` table. The pipeline is:

        1. Codepoint → CID → GID (via :meth:`code_to_gid`, which already
           applies *single*-substitution lookups in GID space).
        2. Walk the resulting glyph run through
           :meth:`apply_gsub_features` — this layers *ligature* (type 4)
           substitutions on top, collapsing multi-glyph sequences into a
           single ligature glyph (e.g. Devanagari conjuncts, fi/fl in
           latin, alef+lamed in Hebrew).
        3. Emit the post-GSUB GIDs as 2-byte big-endian (CID == GID under
           Identity-H + ``/CIDToGIDMap /Identity``, which is the only
           configuration where GSUB substitution makes sense — non-
           Identity CMaps can't address arbitrary GIDs through their
           codespace).

        Falls back to plain :meth:`encode` when the font has no descendant,
        no embedded TTF, no GSUB, or a non-Identity encoding.
        """
        if not text:
            return b""
        # GSUB only fires for Identity-H Type-2 descendants — non-identity
        # CMaps don't have a 1:1 GID addressing surface, so the post-
        # ligature GIDs would have nowhere to land. Fall through to the
        # plain encode in those cases.
        cmap = self.get_cmap()
        cmap_name = (cmap.get_name() or "") if cmap is not None else ""
        if not cmap_name.startswith("Identity"):
            return self.encode(text)

        gsub = self._get_gsub_table()
        if gsub is None:
            return self.encode(text)

        # Resolve each codepoint to its initial GID through the descendant
        # font (which already runs single-substitution lookups). Then run
        # the run through ligature lookups.
        gids: list[int] = []
        for ch in text:
            cp = ord(ch)
            gids.append(self.code_to_gid(cp))
        substituted = self.apply_gsub_features(gids)

        out = bytearray()
        for gid in substituted:
            out.extend((gid & 0xFFFF).to_bytes(2, "big"))
        return bytes(out)

    @staticmethod
    def _encode_codepoint(cp: int, cmap: CMap | None) -> bytes:
        """Look up the byte sequence for Unicode ``cp`` in ``cmap``.

        Identity-H / -V fall through to the 2-byte big-endian fallback
        (CID == codepoint). For other CMaps the reverse-lookup helper
        ``get_codes_from_unicode`` (PDFBox parity) yields the bytes; on
        miss we emit the bytes of CID 0 (``.notdef``) at the codespace's
        natural byte length.
        """
        encoded = PDType0Font._lookup_codepoint(cp, cmap)
        if encoded is None:
            return PDType0Font._notdef_bytes(cmap)
        return encoded

    @staticmethod
    def _lookup_codepoint(cp: int, cmap: CMap | None) -> bytes | None:
        """Reverse-lookup half of :meth:`_encode_codepoint`; ``None`` when
        only the CID 0 last resort would apply."""
        if cmap is None:
            return cp.to_bytes(2, "big")
        # Try the CMap's own reverse mapping first.
        try:
            codes = cmap.get_codes_from_unicode(chr(cp))
        except Exception:  # defensive: lenient parsers / odd CMaps
            codes = None
        if codes is not None:
            return bytes(codes)
        # Identity CMaps: BMP codepoint == CID, emit big-endian.
        name = cmap.get_name() or ""
        if name in ("Identity-H", "Identity-V") or name.startswith("Identity"):
            return (cp & 0xFFFF).to_bytes(2, "big")
        return None

    @staticmethod
    def _notdef_bytes(cmap: CMap | None) -> bytes:
        """Last resort — the bytes of CID 0 at the codespace's natural length."""
        length = (cmap.code_length_at(0) if cmap is not None else 0) or 2
        return bytes(length)

    def decode(self, data: bytes) -> int:
        """Decode the first character code from ``data``.

        Mirrors upstream ``PDType0Font.read(InputStream)`` /
        ``decode(bytes)`` which both yield a single integer code per
        call. Equivalent to ``read_code(data)[0]``.
        """
        code, _ = self.read_code(data, 0)
        return code

    def decode_one(self, data: bytes, offset: int = 0) -> tuple[int, int]:
        """Decode one character code from ``data`` starting at ``offset``.

        Returns ``(code, bytes_consumed)``. Mirrors :meth:`read_code`'s
        signature but uses the upstream-Java naming for callers that walk
        a buffer one code at a time. ``decode`` (single-int return) and
        :meth:`read_code` remain available for callers with the inverse
        preferences.
        """
        return self.read_code(data, offset)

    # ---------- read (InputStream-shaped wrapper) ----------

    def read(self, source: bytes | bytearray | BinaryIO) -> int:
        """Read one character code from ``source`` and return it.

        Accepts either a raw byte buffer or a binary stream object
        (anything with a ``.read(n)`` method). Mirrors upstream
        ``PDType0Font.read(InputStream)``. Streams are advanced past the
        bytes consumed by the active CMap; bare buffers are read from
        offset 0 only — callers that need mid-buffer offsets should use
        :meth:`read_code` directly.
        """
        if isinstance(source, (bytes, bytearray)):
            return self.decode(bytes(source))
        # File-like: peek up to 4 bytes (the maximum predefined CMap
        # codespace length we support), let read_code consume the right
        # number, and seek back any over-read.
        data = source.read(4)
        if not data:
            return 0
        code, consumed = self.read_code(bytes(data), 0)
        if consumed < len(data):
            with suppress(OSError, AttributeError, ValueError):
                source.seek(-(len(data) - consumed), 1)
        return code

    # ---------- subsetting ----------

    def add_to_subset(self, code_point: int) -> None:
        """Register a Unicode codepoint to keep when :meth:`subset` runs.

        Mirrors upstream ``PDType0Font.addToSubset(int)``. The codepoint
        is the *Unicode* value (not the CID) — :meth:`subset` resolves
        Unicode → GID via the descendant's embedded cmap.
        """
        self._subset_codepoints.add(int(code_point))

    def add_text_to_subset(self, text: str) -> None:
        """Convenience: register every codepoint of ``text``."""
        for ch in text:
            self._subset_codepoints.add(ord(ch))

    def add_glyphs_to_subset(self, glyph_ids: Iterable[int]) -> None:
        """Register raw glyph IDs to keep when :meth:`subset` runs.

        Mirrors upstream ``PDType0Font.addGlyphsToSubset(Set<Integer>)``
        which forwards to ``PDCIDFontType2Embedder.addGlyphIds``. Unlike
        :meth:`add_to_subset`, the IDs are *glyph indices* (after CMap
        and ``/CIDToGIDMap`` resolution) and are pinned into the subset
        directly without going through codepoint -> GID resolution.

        Raises :class:`RuntimeError` when this font was not constructed
        with subsetting enabled — matches upstream's
        ``IllegalStateException("This font was created with subsetting
        disabled")``.
        """
        if not self.will_be_subset():
            raise RuntimeError("This font was created with subsetting disabled")
        for gid in glyph_ids:
            self._subset_glyph_ids.add(int(gid))

    def will_be_subset(self) -> bool:
        """``True`` when this font will be subset on save.

        Mirrors upstream ``PDType0Font.willBeSubset`` which checks the
        embedder's ``needsSubset()`` flag. We track the equivalent state
        as a boolean set by :meth:`load_ttf` / :meth:`load_otf` and
        cleared by :meth:`subset` after the subset bytes are emitted.
        """
        return self._will_be_subset

    def subset(  # type: ignore[override]
        self,
        text_or_codepoints: str | Iterable[int] | None = None,
        *,
        used_chars: Iterable[int] | None = None,
        prefix: str | None = None,
    ) -> bytes:
        """Build a TrueType subset for the descendant CIDFontType2 and
        embed it on save.

        Mirrors upstream ``PDType0Font.subset()``. The descendant's
        ``/FontFile2`` is replaced with the freshly-built subset, and a
        six-letter random tag is prepended to ``/BaseFont`` (on this
        Type 0 font *and* the descendant's font dictionary) and to
        ``/FontName`` on the descendant's descriptor — per
        PDF 32000-1 §9.6.4.

        Raises ``ValueError`` when no descendant CIDFont is present, the
        descendant lacks an embedded TrueType program, or the descendant
        is not a CIDFontType2 (CIDFontType0 wraps CFF, not TTF — those
        subset through a different code path that fontTools does not
        cover via :class:`TTFSubsetter`).
        """
        from pypdfbox.fontbox.ttf import TTFSubsetter

        from .pd_cid_font_type2 import PDCIDFontType2
        from .pd_true_type_font import (
            _deterministic_subset_tag,
            _embed_subset_bytes,
        )

        descendant = self.get_descendant_font()
        if descendant is None:
            raise ValueError(
                "PDType0Font has no descendant CIDFont; cannot subset"
            )
        if not isinstance(descendant, PDCIDFontType2):
            raise ValueError(
                "subset() supports only TrueType-backed Type 0 fonts "
                "(/Subtype /CIDFontType2); got "
                f"{type(descendant).__name__}"
            )

        ttf = descendant.get_true_type_font()
        if ttf is None:
            raise ValueError(
                "descendant CIDFontType2 has no embedded /FontFile2; "
                "cannot subset"
            )

        codepoints = self._collect_subset_codepoints(text_or_codepoints, used_chars)

        subsetter = TTFSubsetter(ttf)
        # The content stream emits each character's *original* glyph id as
        # its 2-byte CID (see :meth:`encode`). Pin those original glyph ids
        # into the subset directly so the GID we encoded survives, then
        # rebuild /CIDToGIDMap to remap original-GID -> renumbered-subset-GID.
        original_gids: set[int] = set()
        cmap_lookup = descendant.get_cmap_lookup()
        if cmap_lookup is not None:
            getter = getattr(cmap_lookup, "get_glyph_id", None)
            if callable(getter):
                for cp in codepoints:
                    try:
                        gid = int(getter(cp) or 0)
                    except Exception:
                        gid = 0
                    if gid:
                        original_gids.add(gid)
        original_gids.update(self._subset_glyph_ids)
        if original_gids:
            subsetter.add_glyph_ids(original_gids)
        else:
            # No resolvable glyphs (e.g. font has no cmap) — fall back to the
            # codepoint-driven subset so we still emit a valid program.
            subsetter.add_all(codepoints)
        # Derive the 6-letter subset prefix deterministically from the input
        # glyph set (mirrors upstream ``TrueTypeEmbedder.getTag(gidToCid)``)
        # so the same text round-trips to the same /BaseFont tag.
        if prefix is not None:
            tag = prefix
        else:
            tag = _deterministic_subset_tag(
                original_gids if original_gids else codepoints
            )
        subsetter.set_prefix(tag)
        subset_bytes = subsetter.to_bytes()

        # new_gid -> old_gid; invert to old_gid -> new_gid for /CIDToGIDMap.
        # Under our encoding the CID written in the content stream IS the
        # old (original) glyph id, so /CIDToGIDMap must map old_gid -> new_gid.
        gid_map = subsetter.get_gid_map()
        old_to_new = {old: new for new, old in gid_map.items()}

        # Embed onto the descendant (where /FontFile2 lives).
        _embed_subset_bytes(descendant, subset_bytes, tag)
        # Rebuild /CIDToGIDMap + /W so the original-GID CIDs in the content
        # stream resolve to the renumbered subset glyphs with correct widths.
        # Mirrors PDCIDFontType2Embedder.buildSubset (CIDToGIDMap + buildWidths).
        self._rebuild_subset_cid_to_gid_map(descendant, old_to_new)
        self._rebuild_subset_widths(descendant, old_to_new, ttf)
        # the descendant wrapper parsed the full program and the old /W; let the next
        # get_descendant_font() build a fresh one over the subset
        self._descendant_font_cache = None
        # Mirror the tag onto our own /BaseFont — per PDF 32000-1 §9.7.6.2
        # the parent and descendant must share the tagged PostScript name.
        from .pd_true_type_font import _BASE_FONT

        current_base = self.get_name()
        if current_base:
            if (
                len(current_base) >= 7
                and current_base[6] == "+"
                and current_base[:6].isalpha()
                and current_base[:6].isupper()
            ):
                new_base = current_base
            else:
                new_base = f"{tag}+{current_base}"
            self.get_cos_object().set_name(_BASE_FONT, new_base)

        # Drop the descendant's parsed-TTF cache so subsequent metric
        # lookups re-read the subset bytes.
        descendant._ttf = None
        self._subset_codepoints.clear()
        self._subset_glyph_ids.clear()
        # Subset has been emitted — clear the flag so a second call
        # (without a new add_to_subset / add_glyphs_to_subset) becomes a
        # no-op rather than re-subsetting the already-subsetted bytes.
        self._will_be_subset = False
        return subset_bytes

    @staticmethod
    def _rebuild_subset_cid_to_gid_map(
        descendant: Any, old_to_new: dict[int, int]
    ) -> None:
        """Replace the descendant's ``/CIDToGIDMap`` with a remap stream.

        After subsetting, glyphs are renumbered, so the original-GID CIDs in
        the content stream must be redirected to the new subset glyph ids.
        Mirrors upstream ``PDCIDFontType2Embedder.buildCIDToGIDMap``: a
        ``2 * (maxCid + 1)`` byte stream of big-endian uint16 new-GIDs indexed
        by CID, zero for unmapped CIDs (.notdef).
        """
        if not old_to_new:
            return
        max_cid = max(old_to_new)
        buf = bytearray(2 * (max_cid + 1))
        for old_gid, new_gid in old_to_new.items():
            buf[2 * old_gid] = (new_gid >> 8) & 0xFF
            buf[2 * old_gid + 1] = new_gid & 0xFF
        stream = COSStream()
        stream.set_raw_data(bytes(buf))
        descendant.get_cos_object().set_item(
            COSName.get_pdf_name("CIDToGIDMap"), stream
        )

    @staticmethod
    def _rebuild_subset_widths(
        descendant: Any, old_to_new: dict[int, int], original_ttf: Any
    ) -> None:
        """Rebuild ``/W`` keyed by CID (= original GID) for the subset.

        The advance for each surviving CID is read from the *original* font's
        hmtx (the CID equals the original glyph id), scaled to 1000-unit text
        space. Mirrors ``PDCIDFontType2Embedder.buildWidths(TreeMap)`` — the
        default-width entries (1000) are dropped and contiguous CIDs are
        grouped into ``c [w...]`` form-1 runs. CID 0 (.notdef) is included.
        """
        from pypdfbox.cos import COSInteger as _COSInteger

        header_getter = getattr(original_ttf, "get_header", None)
        if not callable(header_getter):
            return
        head = header_getter()
        units_per_em = head.get_units_per_em() if head is not None else 1000
        if units_per_em <= 0:
            units_per_em = 1000
        scale = 1000.0 / units_per_em
        advances = list(getattr(original_ttf, "advance_widths", []) or [])

        widths = COSArray()
        inner = COSArray()
        prev = None
        for cid in sorted(old_to_new):
            width = round(advances[cid] * scale) if 0 <= cid < len(advances) else 1000
            if width == 1000:
                prev = None
                continue
            if prev is None or cid != prev + 1:
                inner = COSArray()
                widths.add(_COSInteger.get(int(cid)))
                widths.add(inner)
            inner.add(_COSInteger.get(int(width)))
            prev = cid
        descendant.get_cos_object().set_item(COSName.get_pdf_name("W"), widths)

    def _collect_subset_codepoints(
        self,
        text_or_codepoints: str | Iterable[int] | None,
        used_chars: Iterable[int] | None,
    ) -> set[int]:
        codepoints: set[int] = set(self._subset_codepoints)
        if isinstance(text_or_codepoints, str):
            codepoints.update(ord(ch) for ch in text_or_codepoints)
        elif text_or_codepoints is not None:
            codepoints.update(int(cp) for cp in text_or_codepoints)
        if used_chars is not None:
            codepoints.update(int(cp) for cp in used_chars)
        return codepoints

    # ---------- factories: load_ttf / load_otf ----------

    @classmethod
    def load_ttf(
        cls,
        doc: PDDocument | None,
        source: str | os.PathLike[str] | bytes | bytearray | BinaryIO,
        *,
        embed_subset: bool = True,
    ) -> PDType0Font:
        """Build a Type 0 font wrapping the TrueType file at ``source``.

        Mirrors upstream ``PDType0Font.load(PDDocument, File)``:

        * Reads the TTF bytes and parses them through
          :class:`TrueTypeFont` so glyph metrics / cmap are available.
        * Builds a CIDFontType2 descendant with ``/CIDSystemInfo
          /Registry Adobe /Ordering Identity /Supplement 0`` and the
          full TTF embedded as ``/FontFile2``.
        * Builds a parent Type 0 dictionary with ``/Encoding /Identity-H``
          and links the descendant via ``/DescendantFonts``.
        * Populates ``/W`` from the TTF's hmtx so width queries work
          before any subsetting runs.
        * Wires ``/CIDToGIDMap /Identity`` (the descendant maps CID == GID
          when the TTF cmap is consulted directly via the parent's
          Identity-H encoding — see :meth:`code_to_gid`).
        * When ``embed_subset`` is True (default), the returned font is
          marked for subsetting on save; callers populate the subset via
          :meth:`add_to_subset` before invoking :meth:`subset`.

        ``doc`` is accepted for upstream signature parity. Currently
        unused (the resulting font dictionary is *not* automatically
        registered with the document; callers attach it through
        :class:`PDResources` or by direct dictionary manipulation as
        appropriate to their use case).
        """
        del doc  # signature parity only; unused.
        ttf_bytes = _read_font_bytes(source)
        # Built on ``cls`` so that a subclass loads itself (PDFBOX-6306).
        built = _build_type0_from_ttf(ttf_bytes, fallback_name="EmbeddedTTF")
        font = cls(built.get_cos_object())
        font._will_be_subset = bool(embed_subset)
        font._embedded_from_font_file = True
        return font

    @classmethod
    def load(
        cls,
        doc: PDDocument | None,
        source: str | os.PathLike[str] | bytes | bytearray | BinaryIO,
        embed_subset: bool = True,
    ) -> PDType0Font:
        """Load a TTF / OTF as a Type 0 font.

        Mirrors upstream ``PDType0Font.load(PDDocument, File)`` and its
        ``InputStream`` / ``boolean embedSubset`` overloads. Dispatches
        to :meth:`load_ttf` for the TrueType path; CFF-flavoured OTF
        callers should use :meth:`load_otf` directly (the upstream
        ``load`` overload narrows to ``File`` / ``InputStream`` and the
        OTF distinction is encoded in the file extension upstream).
        """
        return cls.load_ttf(doc, source, embed_subset=embed_subset)

    @classmethod
    def load_vertical(
        cls,
        doc: PDDocument | None,
        source: str | os.PathLike[str] | bytes | bytearray | BinaryIO,
        embed_subset: bool = True,
    ) -> PDType0Font:
        """Load a TTF / OTF as a vertical-writing Type 0 font.

        Mirrors upstream ``PDType0Font.loadVertical(PDDocument, File)``:
        the resulting parent dictionary advertises ``/Encoding
        /Identity-V`` and the descendant's ``vrt2`` / ``vert`` GSUB
        substitutions are activated for vertical metric resolution.

        For pypdfbox the encoding-name swap is the user-visible part;
        per-glyph vertical-substitution lookups are handled by the
        descendant's :meth:`PDCIDFontType2.get_height` path which
        already consults ``/W2`` and the embedded ``vmtx`` (mirrors
        upstream's substitution behaviour).
        """
        del doc  # signature parity only; unused.
        ttf_bytes = _read_font_bytes(source)
        # Built on ``cls`` so that a subclass loads itself (PDFBOX-6306).
        built = _build_type0_from_ttf(ttf_bytes, fallback_name="EmbeddedTTF")
        font = cls(built.get_cos_object())
        font._will_be_subset = bool(embed_subset)
        font._embedded_from_font_file = True
        # Upgrade the encoding to Identity-V so ``is_vertical`` reports
        # the correct writing mode and downstream get_displacement /
        # get_position_vector consult the descendant's vertical metrics.
        font.get_cos_object().set_name(_ENCODING, "Identity-V")
        # Re-prime the lazy CMap cache so subsequent get_cmap() calls
        # see the swapped encoding.
        font._cmap_loaded = False
        font._cmap = None
        return font

    @classmethod
    def load_otf(
        cls,
        doc: PDDocument | None,
        source: str | os.PathLike[str] | bytes | bytearray | BinaryIO,
        *,
        embed_subset: bool = True,
    ) -> PDType0Font:
        """Build a Type 0 font wrapping the OpenType file at ``source``.

        Mirrors upstream ``PDType0Font.loadVertical`` / ``load(PDDocument,
        File)`` for OpenType inputs. For TrueType-flavoured OTF (``glyf``
        outlines wrapped in an SFNT container) the dispatch matches
        :meth:`load_ttf` exactly. CFF-flavoured OTF (``CFF `` outline
        table) is accepted by fontTools, embedded as ``/FontFile2``, and
        treated identically by the descendant — pypdfbox's renderer
        consults fontTools' glyph set in either case.

        ``doc`` is accepted for upstream signature parity (currently unused).
        """
        del doc  # signature parity only; unused.
        otf_bytes = _read_font_bytes(source)
        # Built on ``cls`` so that a subclass loads itself (PDFBOX-6306).
        built = _build_type0_from_ttf(otf_bytes, fallback_name="EmbeddedOTF")
        font = cls(built.get_cos_object())
        font._will_be_subset = bool(embed_subset)
        font._embedded_from_font_file = True
        return font


# ---------- module-level helpers ----------


def _read_font_bytes(
    source: str | os.PathLike[str] | bytes | bytearray | BinaryIO,
) -> bytes:
    """Coerce a font-source argument to raw bytes.

    Accepts a path-like, a byte buffer, or a file-like opened in binary
    mode — mirrors the polymorphic ``File`` / ``InputStream`` / ``byte[]``
    overloads on upstream ``PDType0Font.load``.
    """
    if isinstance(source, (bytes, bytearray)):
        return bytes(source)
    if isinstance(source, (str, os.PathLike)):
        return Path(os.fspath(source)).read_bytes()
    # File-like (BinaryIO) — read to EOF.
    if hasattr(source, "read"):
        data = source.read()
        if isinstance(data, str):
            raise TypeError(
                "load_ttf/load_otf source must yield bytes, not str — "
                "open in binary mode"
            )
        return bytes(data)
    raise TypeError(
        f"load_ttf/load_otf cannot read font bytes from {type(source).__name__}"
    )


def _build_type0_from_ttf(ttf_bytes: bytes, *, fallback_name: str) -> PDType0Font:
    """Construct a fully-wired :class:`PDType0Font` from raw TTF/OTF bytes.

    Builds the descendant CIDFontType2 (with ``/FontFile2``,
    ``/CIDSystemInfo /Identity``, ``/W`` table from ``hmtx``,
    ``/CIDToGIDMap /Identity``), the parent Type 0 dict
    (``/Encoding /Identity-H``, ``/DescendantFonts``), and a synthetic
    ``/FontDescriptor`` populated from the TTF's metric tables. Mirrors
    the bookkeeping upstream's ``TrueTypeEmbedder`` performs before
    handing the assembled dict back to ``PDType0Font.load``.
    """
    from pypdfbox.fontbox.ttf import TrueTypeFont
    from pypdfbox.fontbox.ttf.glyph_table import GlyphTable

    from .pd_cid_font_type2 import PDCIDFontType2
    from .pd_cid_system_info import PDCIDSystemInfo
    from .pd_font_descriptor import PDFontDescriptor

    ttf = TrueTypeFont.from_bytes(ttf_bytes)
    GlyphTable.check_last_glyph(ttf)
    base_font = _ps_name_from_ttf(ttf, fallback_name)

    # --- descendant CIDFontType2 -----------------------------------------
    descendant_dict = COSDictionary()
    descendant_dict.set_item(_TYPE, _FONT)
    descendant_dict.set_name(_SUBTYPE, "CIDFontType2")
    descendant_dict.set_name(_BASE_FONT, base_font)

    sys_info = PDCIDSystemInfo()
    sys_info.set_registry("Adobe")
    sys_info.set_ordering("Identity")
    sys_info.set_supplement(0)
    descendant_dict.set_item(
        COSName.get_pdf_name("CIDSystemInfo"), sys_info.get_cos_object()
    )

    # /CIDToGIDMap /Identity — Identity-H + CIDFontType2 routes
    # ``code → CID → GID`` straight through to the embedded cmap.
    descendant_dict.set_name(COSName.get_pdf_name("CIDToGIDMap"), "Identity")

    # /FontFile2 — embed the unmodified bytes; subset() will rewrite this
    # later if the caller chooses to subset.
    font_file2 = COSStream()
    font_file2.set_raw_data(ttf_bytes)

    descriptor = PDFontDescriptor()
    descriptor.set_font_name(base_font)
    descriptor.set_font_file2(font_file2)
    _populate_descriptor_from_ttf(descriptor, ttf)
    descendant_dict.set_item(
        COSName.get_pdf_name("FontDescriptor"), descriptor.get_cos_object()
    )

    # /W — per-CID horizontal widths in 1/1000 em. Emit form 1
    # (``c [w1 w2 ...]``) covering the contiguous block from CID 0.
    w_array = _build_w_array(ttf)
    descendant_dict.set_item(COSName.get_pdf_name("W"), w_array)

    # Wrap in the typed CIDFont so the cached ttf is available for
    # subsequent metric / subset calls without reparsing.
    descendant = PDCIDFontType2(descendant_dict)
    descendant.set_true_type_font(ttf)

    # --- parent Type 0 ----------------------------------------------------
    parent_dict = COSDictionary()
    parent_dict.set_item(_TYPE, _FONT)
    parent_dict.set_name(_SUBTYPE, "Type0")
    parent_dict.set_name(_BASE_FONT, base_font)
    parent_dict.set_name(_ENCODING, "Identity-H")
    arr = COSArray()
    arr.add(descendant_dict)
    parent_dict.set_item(_DESCENDANT_FONTS, arr)

    # /ToUnicode — map each content-stream code (the original glyph id, which
    # is what encode() emits under Identity-H) back to its Unicode codepoint
    # so text extraction round-trips. Mirrors the embedder's buildToUnicodeCMap
    # but keyed by glyph id (= our CID) rather than CID==GID.
    to_unicode = _build_to_unicode_stream_for_gids(ttf)
    if to_unicode is not None:
        parent_dict.set_item(_TO_UNICODE, to_unicode)

    return PDType0Font(parent_dict)


def _build_to_unicode_stream_for_gids(ttf: Any) -> COSStream | None:
    """Build a ``/ToUnicode`` CMap stream mapping each glyph id to its Unicode
    codepoint via the embedded program's unicode cmap (reverse lookup).

    Under our Identity-H encoding the content-stream code is the original
    glyph id, so the ToUnicode CMap is keyed by glyph id. Returns ``None`` when
    the font has no usable cmap (nothing to map).
    """
    import io as _io

    from .to_unicode_writer import ToUnicodeWriter

    cmap_getter = getattr(ttf, "get_unicode_cmap_subtable", None)
    if not callable(cmap_getter):
        return None
    try:
        cmap = cmap_getter()
    except Exception:  # defensive against malformed cmaps
        cmap = None
    if cmap is None:
        return None
    num_glyphs = ttf.get_number_of_glyphs()
    writer = ToUnicodeWriter()
    added = 0
    for gid in range(1, num_glyphs):
        try:
            codes = cmap.get_char_codes(gid)
        except Exception:  # defensive against odd cmaps
            codes = None
        if codes:
            writer.add(gid, chr(codes[0]))
            added += 1
    if added == 0:
        return None
    buf = _io.BytesIO()
    writer.write_to(buf)
    stream = COSStream()
    stream.set_raw_data(buf.getvalue())
    return stream


def _ps_name_from_ttf(ttf: Any, fallback: str) -> str:
    """Best-effort PostScript name from a parsed TTF/OTF.

    Tries fontTools' ``name`` table (record 6 — PostScript name) before
    falling back to the supplied default. Hardened against malformed
    name tables.
    """
    inner = getattr(ttf, "_tt", None)
    if inner is None:
        return fallback
    try:
        name_table = inner["name"]
    except (KeyError, AttributeError):
        return fallback
    record = (
        name_table.getName(6, 3, 1, 0x409)  # Win Unicode US English
        or name_table.getName(6, 1, 0, 0)  # Mac Roman
        or name_table.getName(6, 0, 3, 0)  # Unicode 2.0
    )
    if record is None:
        return fallback
    try:
        text = record.toUnicode()
    except Exception:  # record.toUnicode may raise on bad encodings
        return fallback
    text = text.strip()
    return text if text else fallback


def _populate_descriptor_from_ttf(
    descriptor: PDFontDescriptor, ttf: Any
) -> None:
    """Copy commonly-required metric fields from ``ttf`` into ``descriptor``.

    Mirrors the field-by-field copy upstream's ``TrueTypeEmbedder``
    performs to satisfy /FontDescriptor's required entries (PDF 32000-1
    §9.8.1, Table 122). The /Flags computation is conservative: bit 3
    (Symbolic) is set so consumers don't try to re-encode through
    StandardEncoding when the embedded cmap should be used directly.
    """
    from pypdfbox.cos import COSArray as _COSArray
    from pypdfbox.cos import COSFloat as _COSFloat
    from pypdfbox.cos import COSInteger as _COSInteger

    head = ttf.get_header()
    units_per_em = head.get_units_per_em() if head is not None else 1000
    if units_per_em <= 0:
        units_per_em = 1000
    scale = 1000.0 / units_per_em

    # /FontBBox from head.xMin/yMin/xMax/yMax, scaled to 1/1000 em.
    if head is not None:
        bbox = _COSArray()
        bbox.add(_COSFloat(float(head.get_x_min()) * scale))
        bbox.add(_COSFloat(float(head.get_y_min()) * scale))
        bbox.add(_COSFloat(float(head.get_x_max()) * scale))
        bbox.add(_COSFloat(float(head.get_y_max()) * scale))
        descriptor.set_font_b_box(bbox)

    hhea = ttf.get_horizontal_header()
    if hhea is not None:
        descriptor.get_cos_object().set_int(
            COSName.get_pdf_name("Ascent"), int(hhea.get_ascender() * scale)
        )
        descriptor.get_cos_object().set_int(
            COSName.get_pdf_name("Descent"), int(hhea.get_descender() * scale)
        )

    # /Flags — bit 3 (Symbolic). Identity-H + embedded cmap means the
    # font is consulted directly without going through a PDF /Encoding,
    # which is exactly what /Flags bit 3 advertises.
    descriptor.set_flags(1 << 2)

    # /ItalicAngle and /StemV are required by Acrobat readers but the
    # exact values are not critical for non-rendering use cases. Use
    # conservative defaults; consumers that care will override.
    descriptor.get_cos_object().set_int(
        COSName.get_pdf_name("ItalicAngle"), 0
    )
    descriptor.get_cos_object().set_int(COSName.get_pdf_name("StemV"), 80)
    # /CapHeight defaults to ascender when no OS/2 table is parsed.
    if hhea is not None:
        descriptor.get_cos_object().set_int(
            COSName.get_pdf_name("CapHeight"), int(hhea.get_ascender() * scale)
        )

    # Suppress unused-import warning for the COSInteger alias (kept
    # available for callers extending this helper).
    _ = _COSInteger


def _build_w_array(ttf: Any) -> COSArray:
    """Return a ``/W`` array (form 1) covering the TTF's hmtx widths.

    Uses ``c [w1 w2 ...]`` with ``c = 0`` and one entry per glyph,
    matching upstream's ``CIDFontType2.buildWidths``. Widths are scaled
    from font units to 1/1000 em.
    """
    from pypdfbox.cos import COSFloat as _COSFloat
    from pypdfbox.cos import COSInteger as _COSInteger

    head = ttf.get_header()
    units_per_em = head.get_units_per_em() if head is not None else 1000
    if units_per_em <= 0:
        units_per_em = 1000
    scale = 1000.0 / units_per_em

    advances = ttf.advance_widths
    inner = COSArray()
    for adv in advances:
        inner.add(_COSFloat(float(adv) * scale))

    out = COSArray()
    out.add(_COSInteger.get(0))
    out.add(inner)
    return out


__all__ = ["IDENTITY_H", "IDENTITY_V", "PDType0Font"]
