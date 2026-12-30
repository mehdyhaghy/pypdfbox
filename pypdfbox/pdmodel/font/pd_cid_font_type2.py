import logging
import threading
from typing import TYPE_CHECKING, Any, cast

from pypdfbox.cos import COSDictionary, COSName, COSStream
from pypdfbox.fontbox.ttf import OTFParser, TrueTypeFont, TTFParser
from pypdfbox.pdmodel.pd_rectangle import PDRectangle

from .pd_cid_font import PDCIDFont

if TYPE_CHECKING:
    from pypdfbox.fontbox.cid_font_mapping import CIDFontMapping
    from pypdfbox.fontbox.ttf.open_type_font import OpenTypeFont
    from pypdfbox.pdmodel.common.pd_stream import PDStream
    from pypdfbox.pdmodel.pd_resource_cache import PDResourceCache

    from .pd_type0_font import PDType0Font

_LOG = logging.getLogger(__name__)

_CID_TO_GID_MAP: COSName = COSName.get_pdf_name("CIDToGIDMap")
_IDENTITY: COSName = COSName.get_pdf_name("Identity")
_OPEN_TYPE: str = "OpenType"

# Default TrueType units-per-em — matches upstream's fallback when the
# font program is missing or could not be parsed (PDF coordinate space
# is 1000-unit, the actual em is recovered from the embedded /head when
# the program is available).
_DEFAULT_UNITS_PER_EM: int = 1000


def _safe_font_name(ttf: TrueTypeFont) -> str | None:
    """``ttf.getName()`` that never raises."""
    try:
        return ttf.get_name()
    except Exception:
        return None


# Bundled last-resort substitutes, keyed by the descriptor style key. A
# PDType0Font builds a fresh descendant wrapper per call, so the parsed
# program is shared here instead of being re-loaded per glyph.
_LAST_RESORT_CACHE: dict[str, TrueTypeFont | None] = {}
_LAST_RESORT_LOCK = threading.Lock()


def _bundled_last_resort(descriptor: Any) -> TrueTypeFont | None:
    """Return the bundled last-resort font best matching ``descriptor``
    (mirrors the last-resort leg of upstream ``FontMapperImpl.getCIDFont``),
    parsed once and cached. Never raises."""
    try:
        from pypdfbox.fontbox import liberation_loader

        key = liberation_loader.descriptor_to_key(descriptor)
    except Exception:
        return None
    with _LAST_RESORT_LOCK:
        if key in _LAST_RESORT_CACHE:
            return _LAST_RESORT_CACHE[key]
        font: TrueTypeFont | None = None
        try:
            path = liberation_loader.ensure_font(descriptor)
            if path is not None:
                font = TrueTypeFont.from_bytes(path.read_bytes())
        except Exception:
            _LOG.exception("bundled last-resort substitute load failed")
            font = None
        _LAST_RESORT_CACHE[key] = font
        return font


# (substitute name, base font) pairs already reported, so the fresh
# descendant wrapper PDType0Font builds per call doesn't log per glyph.
_WARNED_FALLBACKS: set[tuple[str | None, str | None]] = set()


def _warn_fallback(ttf: TrueTypeFont, base_font: str | None) -> None:
    key = (_safe_font_name(ttf), base_font)
    if key in _WARNED_FALLBACKS:
        return
    _WARNED_FALLBACKS.add(key)
    _LOG.warning(
        "Using fallback font %s for CID-keyed TrueType font %s", key[0], base_font
    )


def _unicode_cmap_lookup(ttf: TrueTypeFont) -> Any:
    """``ttf.getUnicodeCmapLookup(false)`` that never raises."""
    try:
        return ttf.get_unicode_cmap_lookup(False)
    except Exception:
        return None



def _program_name(ttf: Any) -> str:
    """PostScript name of a fontTools-backed program, for limit messages."""
    try:
        return str(ttf.get_name() or "")
    except Exception:
        return ""

class PDCIDFontType2(PDCIDFont):
    """CIDFontType2 — TrueType-based CIDFont. Mirrors PDFBox ``PDCIDFontType2``.

    Wraps the dictionary surface, CID width tables, ``/CIDToGIDMap``
    interpretation, and embedded ``/FontFile2`` access. Renderer-facing
    glyph paths are extracted via fontTools' glyph-set draw protocol on
    the embedded TTF.
    """

    SUB_TYPE = "CIDFontType2"

    def __init__(
        self,
        font_dict: COSDictionary | None = None,
        true_type_font: TrueTypeFont | PDResourceCache | Any | None = None,
        resource_cache: PDResourceCache | None = None,
    ) -> None:
        """Mirror upstream trunk's two constructors (PDFBOX-6175):
        ``PDCIDFontType2(COSDictionary, ResourceCache)`` and
        ``PDCIDFontType2(COSDictionary, TrueTypeFont, ResourceCache)``.
        A resource cache passed in the second position is taken as the
        two-argument form. The descendant no longer knows its parent
        Type 0 font."""
        from pypdfbox.pdmodel.pd_resource_cache import PDResourceCache

        from .pd_font import PDFont

        if isinstance(true_type_font, PDResourceCache):
            if resource_cache is not None:
                raise TypeError(
                    "PDCIDFontType2: resource cache passed twice"
                )
            resource_cache = true_type_font
            true_type_font = None
        elif isinstance(true_type_font, PDFont):
            raise TypeError(
                "PDCIDFontType2: expected a TrueTypeFont or a resource cache "
                f"as the second argument, got {type(true_type_font).__name__} "
                "(the parent Type 0 font is no longer passed to the "
                "descendant, PDFBOX-6175)"
            )
        super().__init__(font_dict, resource_cache)
        self._cid_to_gid_cache: tuple[int, ...] | None = None
        self._cid_to_gid_cache_loaded = False
        # Embedded ``/FontFile2`` parsed lazily on first glyph access.
        # ``None`` means "not yet attempted"; ``False`` means "tried,
        # no /FontFile2 or parse failed". When ``true_type_font`` is
        # supplied (e.g. by ``PDCIDFontType2Embedder.get_cid_font`` which
        # reuses the already-parsed embedded program), seed the cache so
        # the lazy parse short-circuits.
        self._ttf: TrueTypeFont | None | bool = (
            true_type_font if true_type_font is not None else None
        )
        # Memoised bounding box — mirrors upstream's ``fontBBox`` field
        # so a single resolve runs once per instance even when callers
        # ask for the bbox repeatedly.
        self._font_bbox: PDRectangle | None | bool = False
        # Cache of CIDs for which we already issued a "no mapping" warning
        # so repeated codeToGID calls don't spam the log. Mirrors upstream
        # ``noMapping`` (line 61): ``Set<Integer>`` initialised in the
        # constructor and consulted on the non-embedded /ToUnicode fallback.
        self._no_mapping: set[int] = set()
        # Substitute program for a NON-embedded (or damaged) descendant,
        # resolved lazily through the FontMappers registry. ``None`` means
        # "not yet attempted"; ``False`` means "tried, nothing found".
        # Mirrors the ``findFontOrSubstitute()`` leg of upstream's
        # constructor, which stores the substitute in the ``ttf`` field.
        self._substitute_ttf: TrueTypeFont | None | bool = None
        # PDFBOX-6293: substitute is CID-keyed with a different ROS: this
        # font's CIDs are meaningless in it, resolve glyphs via Unicode
        # instead (only when ordering is identity). Upstream's final
        # ``isForeignCIDSubstitute`` field, computed lazily here because the
        # substitute is resolved lazily. ``None`` means "not yet computed".
        self._foreign_cid_substitute: bool | None = None
        # PDFBOX-6288 / PDFBOX-5384: upstream ``hasEqualName`` (computed
        # lazily against the lazily resolved substitute; ``None`` means
        # "not yet computed") and ``warnedOnce``.
        self._has_equal_name: bool | None = None
        self._warned_once = False

    def get_subtype(self) -> str | None:
        return self.SUB_TYPE

    # ---------- /CIDToGIDMap interpretation ----------

    def set_cid_to_gid_map(self, value: COSStream | str | None) -> None:
        super().set_cid_to_gid_map(value)
        self.clear_cid_to_gid_map_cache()

    def cid_to_gid(self, cid: int) -> int:
        """Map a CID to a TrueType glyph ID.

        Mirrors the CID -> GID half of the *embedded* branch of upstream
        ``PDCIDFontType2.codeToGID``. The non-embedded substitute-font
        branch needs the character code (it goes through ``toUnicode``) and
        lives in :meth:`code_to_gid`:

        1. When ``/CIDToGIDMap`` is a stream, its big-endian ``uint16`` values
           map CID → GID; an out-of-range CID resolves to GID 0.
        2. When the embedded program is an OpenType font with PostScript
           (CFF) outlines, the CID *is* the GID (Identity ordering) and is
           returned unbounded.
        3. Otherwise (plain TrueType, ``/Identity`` map or absent) the CID is
           the GID **only while it addresses a real glyph** — a CID at or
           beyond the program's glyph count resolves to GID 0, matching
           upstream's ``cid < ttf.getNumberOfGlyphs() ? cid : 0`` guard.
        """
        if cid < 0:
            return 0
        mapping = self._get_cid_to_gid_map_values()
        if mapping is not None:
            return mapping[cid] if cid < len(mapping) else 0
        # No explicit stream map → /Identity (or absent). Upstream still
        # bounds the CID against the embedded program before treating it as
        # a GID; an OTF-with-CFF descendant is the one exception (CID == GID
        # for its charset, returned unbounded).
        otf = self.get_open_type_font()
        if otf is not None:
            try:
                if otf.is_post_script():
                    return int(cid)
            except Exception:  # defensive: malformed CFF table
                pass
        ttf = self.get_true_type_font()
        if ttf is None:
            # No parseable program to bound against — fall back to the raw
            # CID (the substitute-font / non-embedded path resolves the GID
            # elsewhere; here we have nothing better than the identity value).
            return int(cid)
        try:
            num_glyphs = ttf.get_number_of_glyphs()
        except Exception:  # defensive: malformed maxp table
            return int(cid)
        return int(cid) if cid < num_glyphs else 0

    def code_to_gid(self, code: int, parent: PDType0Font | None) -> int:
        """Return the GID for the character ``code``.

        Mirrors upstream trunk ``PDCIDFontType2.codeToGID(int, PDType0Font)``
        (including PDFBOX-6251):

        * **Embedded** program: ``code -> CID`` through the parent's encoding
          CMap (:meth:`code_to_cid`), then ``CID -> GID`` through
          ``/CIDToGIDMap`` (:meth:`cid_to_gid`).
        * **Not embedded** (or damaged): the glyph is selected in the
          substitute font located through :class:`FontMappers`. When the
          substitute is the very same font (equal name, or one a prefix of
          the other ignoring ``,`` and ``-``) and the encoding CMap has an
          ``Identity`` ordering with no ``/CIDToGIDMap`` stream, the code is
          the GID (PDFBOX-6288 / PDFBOX-5384); with a ``/CIDToGIDMap``
          stream, that map is used (PDFBOX-5612). Otherwise the code is
          translated to Unicode through the parent (``/ToUnicode`` or the
          predefined UCS2 CMap) and looked up in the substitute's ``cmap``;
          with no Unicode mapping, or a CFF-based OpenType substitute
          (PDFBOX-6251), the CID is used as the GID (PDFBOX-2599). A
          CID-keyed ``Identity``-ordered substitute from another character
          collection keeps the Unicode lookup (PDFBOX-6293): this font's
          CIDs are meaningless in it.

        For a bare descendant (no parent font) the code is the CID.
        """
        if self.is_embedded():
            return self.cid_to_gid(self.code_to_cid(code, parent))
        ttf = self._get_substitute_font()
        if parent is None or ttf is None:
            # pypdfbox: no parent to translate the code through, or no
            # substitute program at all (upstream always has one): the CID
            # is the best GID available.
            return self.cid_to_gid(self.code_to_cid(code, parent))
        # The conforming reader shall select glyphs by translating characters
        # from the encoding specified by the predefined CMap to one of the
        # encodings in the TrueType font's 'cmap' table. The means by which
        # this is accomplished are implementation-dependent. Omit the
        # CID2GID mapping if the embedded font is replaced by an external
        # font.
        cid2gid = self._get_cid_to_gid_map_values()
        name = self.get_base_font()
        has_equal_name = self._is_equal_name(ttf)
        cmap = parent.get_cmap()
        if (
            cid2gid is None
            and cmap is not None
            and cmap.get_ordering() == "Identity"
            and has_equal_name
        ):
            # PDFBOX-6288, PDFBOX-5384: treat CID as GID for missing fonts if
            # we have the correct font.
            if not self._warned_once:
                _LOG.warning(
                    "Using non-embedded CID2GID identity for font %s / %s",
                    name,
                    _safe_font_name(ttf),
                )
                self._warned_once = True
            return code if code < ttf.get_number_of_glyphs() else 0
        if (
            cid2gid is not None
            and not self.is_damaged()
            and name is not None
            and has_equal_name
        ):
            # Acrobat allows non-embedded GIDs. PDFBOX-5612: should happen
            # only if it's really the same font.
            if not self._warned_once:
                _LOG.warning("Using non-embedded GIDs in font %s", name)
                self._warned_once = True
            cid = self.code_to_cid(code, parent)
            return cid2gid[cid] if 0 <= cid < len(cid2gid) else 0
        # fallback to the ToUnicode CMap, test with PDFBOX-1422 and PDFBOX-2560
        unicode = parent.to_unicode(code)
        if unicode is None:
            if code not in self._no_mapping:
                # keep track of which warnings have been issued, so we don't
                # log multiple times
                self._no_mapping.add(code)
                _LOG.warning(
                    "Failed to find a character mapping for %d in %s",
                    code,
                    self.get_base_font(),
                )
            # Acrobat is willing to use the CID as a GID, even when the font
            # isn't embedded, see PDFBOX-2599
            return self.code_to_cid(code, parent)
        if (
            self._is_substitute_open_type_post_script(ttf)
            and not self._is_foreign_cid_substitute()
        ):
            # "Identity" is the default for CFF-based OpenTypeFonts (as in
            # the embedded case). PDFBOX-6251.
            return self.code_to_cid(code, parent)
        if len(unicode.encode("utf-16-be")) > 2:
            _LOG.warning(
                "Trying to map multi-byte character using 'cmap', result will be poor"
            )
        # a non-embedded font always has a cmap (otherwise FontMapper won't
        # load it)
        lookup = _unicode_cmap_lookup(ttf)
        if lookup is None:
            return 0
        return int(lookup.get_glyph_id(ord(unicode[0])))

    def code_to_cid(self, code: int, parent: PDType0Font | None) -> int:
        """Map a character ``code`` to a CID via the parent's encoding CMap.

        Mirrors upstream trunk ``PDCIDFontType2.codeToCID(int, PDType0Font)``
        exactly: when the
        parent's encoding CMap carries *only* Unicode mappings (e.g. an
        Adobe ``*-UCS2`` collection used directly as ``/Encoding``) the
        first Unicode codepoint of ``toUnicode(code)`` is returned;
        otherwise ``cmap.toCID(code)`` is returned verbatim — including
        the ``0`` (`.notdef`) result for an unmapped code such as
        ``0xFFFF`` under a Unicode encoding CMap. When there is no parent /
        the parent carries no encoding CMap (a bare wrapper, as in unit
        tests) the code passes through unchanged.
        """
        if parent is None:
            return int(code)
        cmap = parent.get_cmap()
        if cmap is None:
            return int(code)
        if not cmap.has_cid_mappings() and cmap.has_unicode_mappings():
            unicode_str = cmap.to_unicode(code)
            if unicode_str:
                return ord(unicode_str[0])
        return cmap.to_cid(code)

    def _code_to_gid(self, code: int, parent: PDType0Font | None) -> int:
        """Renderer-facing hook mirroring ``PDTrueTypeFont._code_to_gid``."""
        return self.code_to_gid(code, parent)

    def has_cid_to_gid_map(self) -> bool:
        return self._get_cid_to_gid_map_values() is not None

    def clear_cid_to_gid_map_cache(self) -> None:
        self._cid_to_gid_cache = None
        self._cid_to_gid_cache_loaded = False

    def get_cid_to_gid_map_bytes(self) -> bytes | None:
        """Return the raw decoded bytes of the ``/CIDToGIDMap`` stream,
        or ``None`` when the entry is absent or set to the name
        ``/Identity``.

        Mirrors upstream ``PDCIDFontType2.getCIDToGIDMap`` which yields
        the stream payload (callers iterate as big-endian ``uint16``
        GIDs). The parent's :meth:`PDCIDFont.get_cid_to_gid_map` still
        exposes the raw COS entry (``COSStream | str | None``) for
        callers that need to round-trip the dictionary verbatim.
        """
        raw = self._raw_cid_to_gid_entry()
        if isinstance(raw, COSStream):
            return raw.to_byte_array()
        return None

    def is_identity_cid_to_gid_map(self) -> bool:
        """``True`` when ``/CIDToGIDMap`` is the name ``/Identity`` *or*
        is absent — the spec defaults an unset entry to ``/Identity``.
        Mirrors upstream ``PDCIDFontType2.isIdentityCIDToGIDMap``."""
        raw = self._raw_cid_to_gid_entry()
        if raw is None:
            return True
        if isinstance(raw, COSName):
            return raw.name == "Identity"
        if isinstance(raw, str):
            return raw == "Identity"
        return False

    def _raw_cid_to_gid_entry(self) -> Any:
        """Read the ``/CIDToGIDMap`` entry from the underlying dict
        without coercion — used by the upstream-named accessors that
        each interpret it differently."""
        return self._dict.get_dictionary_object(_CID_TO_GID_MAP)

    def _get_cid_to_gid_map_values(self) -> tuple[int, ...] | None:
        if self._cid_to_gid_cache_loaded:
            return self._cid_to_gid_cache
        raw = self._raw_cid_to_gid_entry()
        if raw is None:
            self._cid_to_gid_cache = None
        elif isinstance(raw, COSName):
            # /Identity -> identity mapping (None signals "use cid as gid").
            self._cid_to_gid_cache = None
        elif isinstance(raw, COSStream):
            data = raw.to_byte_array()
            usable = len(data) - (len(data) % 2)
            self._cid_to_gid_cache = tuple(
                int.from_bytes(data[i : i + 2], "big")
                for i in range(0, usable, 2)
            )
        else:
            self._cid_to_gid_cache = None
        self._cid_to_gid_cache_loaded = True
        return self._cid_to_gid_cache

    # ---------- embedded TTF program ----------

    def _get_font_program_stream(self) -> PDStream | None:
        descriptor = self.get_font_descriptor()
        if descriptor is None:
            return None
        for getter in (
            descriptor.get_font_file2,
            descriptor.get_font_file3,
            descriptor.get_font_file,
        ):
            stream = getter()
            if stream is not None:
                return stream
        return None

    def get_true_type_font(self) -> TrueTypeFont | None:
        """Return the parsed :class:`TrueTypeFont` for this font's
        embedded program, or ``None`` if no embedded program exists or
        it cannot be parsed. Result is cached on the instance.

        Mirrors upstream ``PDCIDFontType2`` program probing. Tries
        ``/FontFile2`` first (the canonical form per PDF 32000-1
        §9.6.2 Table 122), then ``/FontFile3`` (embedded OTF), then the
        legacy ``/FontFile`` slot Acrobat accepts for malformed Type2
        descendants (PDFBOX-2599).
        """
        if self._ttf is not None:
            return self._ttf if isinstance(self._ttf, TrueTypeFont) else None

        program_stream = self._get_font_program_stream()
        if program_stream is None:
            self._ttf = False
            return None
        try:
            raw = program_stream.to_byte_array()
            # Route through the OTTO-sniffing parser (mirrors upstream's
            # ``getParser(...)`` in the constructor) so an embedded OpenType
            # ``/FontFile3`` (``OTTO`` magic, CFF outlines) is parsed into an
            # :class:`OpenTypeFont` and populates the ``otf`` slot. A plain
            # ``TrueTypeFont.from_bytes`` would always yield the base
            # :class:`TrueTypeFont`, leaving ``is_open_type_post_script`` /
            # the CFF outline path permanently unreachable (the glyf outline
            # extraction returns an empty path for a CFF-only program).
            self._ttf = self.get_parser(raw, is_embedded=True).parse_embedded(
                raw
            )
        except Exception:
            _LOG.exception("failed to parse font program for %s", self.get_base_font())
            self._ttf = False
            return None
        return self._ttf

    def get_open_type_font(self) -> TrueTypeFont | None:
        """Return the embedded program as an :class:`OpenTypeFont` when
        the parsed program *is* one and its outlines are supported,
        otherwise ``None``.

        Mirrors upstream's private ``otf`` field (PDCIDFontType2.java
        line 54) and the constructor logic that populates it (lines
        91-93 / 148-149): ``otf`` is non-null only when the parsed font
        is an :class:`OpenTypeFont` *and* its outlines are supported
        (CFF/CFF2-without-CFF1 is rejected upstream as unsupported).
        Pypdfbox lacks a public Java accessor for this field, but the
        rendering layer needs the same probe to decide between the
        ``glyf`` and CFF outline paths — exposing it as a getter keeps
        callers from re-implementing the upstream selection.
        """
        from pypdfbox.fontbox.ttf.open_type_font import (
            OpenTypeFont,
        )

        ttf = self.get_true_type_font()
        if ttf is None or not isinstance(ttf, OpenTypeFont):
            return None
        try:
            if not ttf.is_supported_otf():
                return None
        except Exception:
            return None
        return ttf

    def get_cmap_lookup(self) -> Any:
        """Return the embedded program's unicode cmap lookup, or ``None``.

        Mirrors upstream's private ``cmap`` field (PDCIDFontType2.java
        line 58) populated by ``ttf.getUnicodeCmapLookup(false)`` in the
        constructor (line 152). Used by upstream's :meth:`encode` and the
        non-embedded ``codeToGID`` fallback to translate unicode
        codepoints into TrueType glyph IDs. The lookup is the
        non-strict variant — Acrobat tolerates Mac/Roman or symbol cmaps
        so we follow the same liberal probing.

        Result is *not* cached on the instance — :class:`TrueTypeFont`
        already memoises the chosen subtable, and re-asking is cheap.
        """
        ttf = self.get_true_type_font()
        if ttf is None:
            return None
        getter = getattr(ttf, "get_unicode_cmap_lookup", None)
        if not callable(getter):
            return None
        try:
            return getter(False)  # mirror Java boolean
        except Exception:
            return None

    def get_no_mapping(self) -> set[int]:
        """Return the mutable set of character codes for which no
        unicode-to-GID mapping was found.

        Mirrors upstream's private ``noMapping`` field (PDCIDFontType2.java
        line 61) — a deduplication set that prevents the
        ``codeToGID`` non-embedded fallback from logging the same
        "Failed to find a character mapping" warning multiple times for
        the same code. Exposed so test harnesses (and the rendering
        layer's own logging path) can inspect / reset it.
        """
        return self._no_mapping

    def set_true_type_font(self, ttf: TrueTypeFont | None) -> None:
        """Inject a pre-parsed :class:`TrueTypeFont`. Used by callers
        that already have the font program in hand (avoids a redundant
        re-parse) and by tests that bypass ``/FontFile2``."""
        self._ttf = ttf if ttf is not None else False
        # Bounding box is derived from the TTF head table — invalidate
        # the memoised value when the program changes.
        self._font_bbox = False

    @staticmethod
    def get_parser(
        data: bytes | bytearray, is_embedded: bool = True
    ) -> TTFParser:
        """Return the parser to use for an embedded font program.

        Mirrors upstream private ``PDCIDFontType2.getParser`` — peeks the
        first four bytes of ``data`` and returns an :class:`OTFParser`
        for the OpenType ``OTTO`` magic, otherwise a :class:`TTFParser`.
        The PDF descriptor doesn't disambiguate ``/FontFile2`` payloads
        between TrueType and OpenType-with-CFF, so we sniff the SFNT
        version tag the way fontTools' SFNT loader does.

        ``is_embedded`` is forwarded to the parser so it can apply the
        relaxed checks PDFBox enables for embedded SFNTs (missing
        ``hhea``/``hmtx`` etc. become warnings instead of errors).
        """
        tag = bytes(data[:4]) if data else b""
        if tag == b"OTTO":
            return OTFParser(is_embedded=is_embedded)
        return TTFParser(is_embedded=is_embedded)

    def is_embedded(self) -> bool:
        """``True`` when the font carries a usable embedded font program.

        Mirrors upstream ``PDCIDFontType2.isEmbedded``: the program is
        looked up in ``/FontFile2``, then ``/FontFile3``, then the legacy
        ``/FontFile``, and counts as embedded only when it parses (and, for
        an OpenType program, when its outlines are supported). A damaged
        program is not embedded; the substitute font is used instead. A
        program injected through the constructor or
        :meth:`set_true_type_font` counts as embedded.
        """
        ttf = self.get_true_type_font()
        return ttf is not None and self._is_usable_program(ttf)

    @staticmethod
    def _is_usable_program(ttf: TrueTypeFont) -> bool:
        """``False`` for an OpenType program whose outlines are not
        supported (CFF2), which upstream treats as damaged."""
        from pypdfbox.fontbox.ttf.open_type_font import OpenTypeFont

        if not isinstance(ttf, OpenTypeFont):
            return True
        try:
            return bool(ttf.is_supported_otf())
        except Exception:
            return False

    def is_damaged(self) -> bool:
        """``True`` when the descriptor advertises an embedded font
        program but the program could not be parsed.

        Mirrors upstream ``PDCIDFontType2.isDamaged``. Returns ``False``
        when the font is not embedded (nothing to parse, nothing
        damaged) and ``False`` when the parse succeeded.
        """
        if self._get_font_program_stream() is None:
            return False
        if self._ttf is not None and self._ttf is not False:
            # injected program (constructor / set_true_type_font)
            return not self._is_usable_program(self._ttf)  # type: ignore[arg-type]
        # Force the lazy parse and check whether it surfaced a usable program.
        ttf = self.get_true_type_font()
        return ttf is None or not self._is_usable_program(ttf)

    # ---------- glyph metrics from the embedded program ----------

    def get_width_from_font(self, code: int, parent: PDType0Font | None) -> float:
        """Glyph advance for the character ``code`` read directly from the
        font program (embedded, or the substitute for a non-embedded font),
        in 1/1000 em.

        Mirrors upstream trunk ``PDCIDFontType2.getWidthFromFont(int,
        PDType0Font)``. Resolves
        ``code`` to a GID via :meth:`code_to_gid`, asks the program's
        ``hmtx`` table for the advance, then scales by
        ``1000 / unitsPerEm`` so the result is in PDF text-space units.
        Returns ``0.0`` when no program is available.
        """
        ttf = self._resolve_program()
        if ttf is None:
            return 0.0
        try:
            gid = self.code_to_gid(code, parent)
            advance = ttf.get_advance_width(gid)
            units_per_em = ttf.get_units_per_em()
        except Exception:
            return 0.0
        if units_per_em <= 0:
            return 0.0
        return float(advance) * 1000.0 / float(units_per_em)

    def _get_height_for_cid(self, cid: int) -> float:
        """Vertical extent of glyph ``cid`` in 1/1000 em; backs
        :meth:`PDCIDFont.get_height` ``(code, parent)``.

        Mirrors upstream trunk ``PDCIDFontType2.getHeight(int,
        PDType0Font)``. Reads
        ``yMax - yMin`` from the embedded ``glyf`` table for the
        resolved GID, scaled by ``1000 / unitsPerEm``. Falls back to
        the parent's ``/W2`` lookup when no embedded program is
        available.
        """
        ttf = self.get_true_type_font()
        if ttf is None:
            return super()._get_height_for_cid(cid)
        try:
            gid = self.cid_to_gid(cid)
        except Exception:
            return super()._get_height_for_cid(cid)
        if gid <= 0:
            return super()._get_height_for_cid(cid)
        units_per_em = ttf.get_units_per_em()
        if units_per_em <= 0:
            return 0.0
        inner = getattr(ttf, "_tt", None)
        if inner is None or "glyf" not in inner:
            return 0.0
        try:
            order = inner.getGlyphOrder()
            if not 0 <= gid < len(order):
                return 0.0
            name = order[gid]
            glyph = inner["glyf"][name]
            y_min = int(getattr(glyph, "yMin", 0))
            y_max = int(getattr(glyph, "yMax", 0))
        except (KeyError, AttributeError):
            return 0.0
        return float(y_max - y_min) * 1000.0 / float(units_per_em)

    def get_font_matrix(self) -> list[float]:
        """Return the 6-element font matrix mapping glyph space to text
        space (``[1/upem 0 0 1/upem 0 0]`` for TrueType).

        Mirrors upstream ``PDCIDFontType2.getFontMatrix``. Falls back to
        a 1000-unit em (``1/1000``) when no embedded program is
        available — that matches PDF 32000-1's default for fonts with
        no explicit matrix and keeps callers from dividing by zero.
        """
        ttf = self.get_true_type_font()
        if ttf is not None:
            try:
                upem = ttf.get_units_per_em()
            except Exception:
                upem = _DEFAULT_UNITS_PER_EM
            if upem <= 0:
                upem = _DEFAULT_UNITS_PER_EM
        else:
            upem = _DEFAULT_UNITS_PER_EM
        scale = 1.0 / float(upem)
        return [scale, 0.0, 0.0, scale, 0.0, 0.0]

    def get_bounding_box(self) -> PDRectangle | None:
        """Return the font's bounding box.

        Mirrors upstream ``PDCIDFontType2.getBoundingBox``. Memoises the
        result on first call (matching upstream's ``fontBBox`` field),
        delegating the actual resolve to :meth:`generate_bounding_box`
        which encodes the descriptor-first / TTF-fallback ordering.
        """
        if self._font_bbox is not False:
            return self._font_bbox  # type: ignore[return-value]
        bbox = self.generate_bounding_box()
        self._font_bbox = bbox
        return bbox

    def generate_bounding_box(self) -> PDRectangle | None:
        """Resolve the font's bounding box from the descriptor or
        embedded TTF.

        Mirrors upstream private ``PDCIDFontType2.generateBoundingBox``:
        prefer the descriptor's ``/FontBBox`` when present and *not*
        all-zero, otherwise fall back to the embedded TTF's ``head``
        table. Returns ``None`` when neither source is available — the
        upstream signature throws ``IOException`` on a missing program,
        but pypdfbox treats absent metrics as soft-null (callers know to
        skip layout for bbox-less fonts).
        """
        descriptor = self.get_font_descriptor()
        if descriptor is not None:
            bbox = descriptor.get_font_bounding_box()
            if bbox is not None and (
                float(bbox.lower_left_x) != 0.0
                or float(bbox.lower_left_y) != 0.0
                or float(bbox.upper_right_x) != 0.0
                or float(bbox.upper_right_y) != 0.0
            ):
                return PDRectangle(
                    float(bbox.lower_left_x),
                    float(bbox.lower_left_y),
                    float(bbox.upper_right_x),
                    float(bbox.upper_right_y),
                )
        ttf = self._resolve_program()
        if ttf is not None:
            try:
                x_min, y_min, x_max, y_max = ttf.get_font_bbox()
            except Exception:
                return super().get_bounding_box()
            return PDRectangle(
                float(x_min),
                float(y_min),
                float(x_max),
                float(y_max),
            )
        return super().get_bounding_box()

    def has_glyph(self, code: int, parent: PDType0Font | None) -> bool:
        """``True`` when the character ``code`` resolves to a
        non-``.notdef`` glyph.

        Mirrors upstream trunk ``PDCIDFontType2.hasGlyph(int, PDType0Font)``
        (``codeToGID(code, parent) != 0``) against the embedded program or
        the substitute; falls back to the base ``/W``/``/DW`` advance
        heuristic when no font program is available at all.
        """
        if self._resolve_program() is not None:
            try:
                return self.code_to_gid(code, parent) > 0
            except Exception:
                pass
        return super().has_glyph(code, parent)

    def get_glyph_path(self, cid: int) -> list[tuple[Any, ...]]:
        """Glyph outline for ``cid`` in *font units*.

        Resolves ``cid`` to a GID via :meth:`cid_to_gid`, then draws the
        TTF glyph through fontTools' glyph-set draw protocol into the
        same ``("moveto", x, y)`` / ``("lineto", x, y)`` /
        ``("curveto", x1, y1, x2, y2, x3, y3)`` / ``("closepath",)``
        format used by the Type1/CFF code path. Returns ``[]`` when no
        embedded program is available or the glyph cannot be drawn.
        """
        ttf = self.get_true_type_font()
        if ttf is None:
            return []
        try:
            gid = self.cid_to_gid(cid)
        except Exception:
            return []
        return self._draw_glyph(ttf, gid)

    @staticmethod
    def _draw_glyph(ttf: TrueTypeFont, gid: int) -> list[tuple[Any, ...]]:
        """Draw glyph ``gid`` of ``ttf`` into the shared path-command
        format, in font units. Returns ``[]`` when it cannot be drawn."""
        from pypdfbox.fontbox.cff._subr_limits import (
            SubrLimitError,
            limited_glyph_set,
        )

        try:
            glyph_name = ttf._tt.getGlyphName(gid)
            # CFF-flavored programs draw through the PDFBOX-6308 limited
            # Type 2 interpreter, ``glyf`` ones through the PDFBOX-6367
            # composite limits.
            glyph_set = limited_glyph_set(
                ttf._tt.getGlyphSet(), _program_name(ttf)
            )
            glyph = glyph_set[glyph_name]
        except Exception:
            return []
        from pypdfbox.fontbox.type1.type1_font import _make_path_pen

        # Pass the glyph set so a composite glyph (numberOfContours < 0,
        # e.g. an accented ``eacute`` = ``e`` + ``acute``) decomposes
        # through its component lookups; without it fontTools' BasePen
        # raises TypeError on the None glyph set and the composite
        # outline is dropped (renders blank).
        pen = _make_path_pen(glyph_set)
        try:
            glyph.draw(pen)
        except SubrLimitError:
            # Upstream's CFF charstring parser throws IOException here.
            raise
        except Exception:
            return []
        return list(pen.commands)

    def get_normalized_path(
        self, code: int, parent: PDType0Font | None
    ) -> list[tuple[Any, ...]]:
        """Glyph outline for the character ``code`` normalized to 1/1000 em.

        Mirrors upstream trunk ``PDCIDFontType2.getNormalizedPath(int,
        PDType0Font)`` which
        scales the embedded program's outline by ``1000 / unitsPerEm`` so
        downstream consumers (text extraction, structure tagging) get a
        single unit system regardless of the font program's native upem.
        The program is the embedded one, or the substitute for a
        non-embedded font. Returns ``[]`` when no program is available, the
        glyph cannot be drawn, or the path is empty (matches upstream's
        ``new GeneralPath()`` empty fallback).

        Two outline sources, exactly as upstream:

        * **OpenType-PostScript** (``/FontFile3`` ``OTTO`` with CFF
          outlines) → the CFF Type 2 charstring path via
          :meth:`get_path_from_outlines`. Upstream does *not* apply the
          notdef-suppression quirk on this branch.
        * **TrueType ``glyf``** → :meth:`get_path`; on this branch Acrobat
          draws no notdef for substitute (non-embedded) fonts
          (PDFBOX-2372).

        The previous port called :meth:`get_glyph_path` unconditionally,
        which returns the empty ``glyf`` outline for an OTF-with-CFF
        descendant — so the normalized path for a CIDFontType0C-flavoured
        CIDFontType2 came back empty. Routing through ``getPath`` (the
        upstream call) fixes that.
        """
        ttf = self._resolve_program()
        if ttf is None:
            return []
        if self.is_open_type_post_script():
            # CFF outline branch — no notdef suppression upstream.
            path = self.get_path_from_outlines(code, parent)
            if not path:
                return []
        else:
            try:
                gid = self.code_to_gid(code, parent)
            except Exception:
                return []
            # Acrobat draws no notdef for substitute (non-embedded) fonts.
            if gid == 0 and not self.is_embedded():
                return []
            path = self.get_path(code, parent)
            if not path:
                return []
        units_per_em = ttf.get_units_per_em()
        if units_per_em <= 0 or units_per_em == 1000:
            return path
        scale = 1000.0 / float(units_per_em)
        scaled: list[tuple[Any, ...]] = []
        for cmd in path:
            if len(cmd) <= 1:
                # ("closepath",) — no coordinates to scale.
                scaled.append(cmd)
                continue
            head = cmd[0]
            coords = tuple(float(v) * scale for v in cmd[1:])
            scaled.append((head, *coords))
        return scaled

    def get_hinted_normalized_path(
        self, code: int, ppem: int, parent: PDType0Font | None
    ) -> list[tuple[Any, ...]] | None:
        """Grid-fitted (TrueType-hinted) outline for ``code`` at ``ppem``,
        normalized to the 1000-unit square, or ``None`` when hinting does
        not apply and the caller should use :meth:`get_normalized_path`.

        Mirrors upstream trunk ``PDCIDFontType2.getHintedNormalizedPath(int,
        int, PDType0Font)`` (PDFBOX-3293): only an embedded descendant with TrueType outlines
        can hint. The commands use the same ``("moveto", x, y)`` shape as
        :meth:`get_normalized_path`.
        """
        if not self.is_embedded():
            return None
        ttf = self.get_true_type_font()
        if ttf is None or self.is_open_type_post_script():
            return None
        try:
            gid = self.code_to_gid(code, parent)
        except Exception:
            return None
        if gid == 0:
            return None
        hinted = ttf.get_hinted_path(gid, ppem)
        if hinted is None:
            return None
        from fontTools.pens.recordingPen import (  # type: ignore[import-untyped]
            replayRecording,
        )

        from pypdfbox.fontbox.type1.type1_font import _make_path_pen

        pen = _make_path_pen(None)
        replayRecording(list(getattr(hinted, "value", hinted)), pen)
        path: list[tuple[Any, ...]] = list(pen.commands)
        units_per_em = ttf.get_units_per_em()
        if units_per_em <= 0 or units_per_em == 1000:
            return path
        scale = 1000.0 / float(units_per_em)
        return [
            cmd if len(cmd) <= 1 else (cmd[0], *(float(v) * scale for v in cmd[1:]))
            for cmd in path
        ]

    # ---------- glyph-ID encoding ----------

    def encode_glyph_id(self, glyph_id: int) -> bytes:
        """Encode a glyph index as the two-byte big-endian sequence
        used in Identity-H / Identity-V content streams.

        Mirrors upstream ``PDCIDFontType2.encodeGlyphId(int glyphId)``:
        CIDs in a TrueType-backed Type0 font are always 2-byte (16-bit)
        on the wire. Wider GIDs are masked to 16 bits — matching the
        Java cast ``(byte)(glyphId >> 8 & 0xff)`` / ``(byte)(glyphId &
        0xff)``.
        """
        gid = int(glyph_id) & 0xFFFF
        return bytes((gid >> 8 & 0xFF, gid & 0xFF))

    # ---------- glyph-path entry points (upstream-named aliases) ----------

    def get_path(
        self, code: int, parent: PDType0Font | None
    ) -> list[tuple[Any, ...]]:
        """Glyph outline for ``code`` in *font units*.

        Mirrors upstream trunk ``PDCIDFontType2.getPath(int, PDType0Font)``. Routes through
        :meth:`get_path_from_outlines` when the program (embedded, or the
        substitute for a non-embedded font) is an OpenType wrapper carrying
        CFF (PostScript) outlines, and otherwise draws the glyph
        :meth:`code_to_gid` selects. Returns ``[]`` when no program is
        available or the glyph cannot be drawn, matching upstream's
        ``new GeneralPath()`` empty fallback.
        """
        if self.is_open_type_post_script():
            path = self.get_path_from_outlines(code, parent)
            return path if path is not None else []
        ttf = self._resolve_program()
        if ttf is None:
            return []
        try:
            gid = self.code_to_gid(code, parent)
        except Exception:
            return []
        return self._draw_glyph(ttf, gid)

    def get_path_from_outlines(
        self, code: int, parent: PDType0Font | None
    ) -> list[tuple[Any, ...]] | None:
        """Outline path for ``code`` from a CFF/CFF2 OpenType program.

        Mirrors upstream private ``PDCIDFontType2.getPathFromOutlines``.
        Resolves ``code`` to a GID via :meth:`code_to_gid`, then asks the
        CFF Type 2 charstring engine for its path. Returns ``None`` when
        the program is not OpenType-PostScript or the charstring cannot
        be materialised — callers (``getPath`` / ``getNormalizedPath``)
        substitute an empty path. Exposed as protected (rather than
        private) because the rendering layer needs to reproduce the
        upstream branching.
        """
        ttf = self._resolve_program()
        if ttf is None or not self.is_open_type_post_script():
            return None
        try:
            gid = self.code_to_gid(code, parent)
        except Exception:
            return None
        # OpenType-PostScript programs expose Type 2 charstrings via the
        # CFF table; pypdfbox routes through fontTools' glyph-set draw
        # protocol exactly the way the TrueType path does — the glyph
        # set abstracts the outline format away.
        from pypdfbox.fontbox.cff._subr_limits import (
            SubrLimitError,
            limited_glyph_set,
        )

        try:
            glyph_name = ttf._tt.getGlyphName(gid)
            glyph_set = limited_glyph_set(
                ttf._tt.getGlyphSet(), _program_name(ttf)
            )
            glyph = glyph_set[glyph_name]
        except Exception:
            return None
        from pypdfbox.fontbox.type1.type1_font import _make_path_pen

        # Pass the glyph set so a composite glyph decomposes through its
        # component lookups (see get_glyph_path); without it fontTools'
        # BasePen raises TypeError and the composite outline is dropped.
        pen = _make_path_pen(glyph_set)
        try:
            glyph.draw(pen)
        except SubrLimitError:
            # PDFBOX-6308: upstream ``Type2CharString`` parsing throws
            # IOException, which ``getPath`` propagates.
            raise
        except Exception:
            return None
        commands = list(pen.commands)
        return commands if commands else None

    # ---------- unicode -> bytes encoding ----------

    def encode(self, unicode_codepoint: int, parent: PDType0Font | None) -> bytes:
        """Encode a single unicode codepoint as the descendant byte
        sequence for a Type 0 content stream.

        Mirrors upstream trunk ``PDCIDFontType2.encode(int, PDType0Font)``.
        Resolution
        order matches upstream:

        1. Embedded font + Identity-H/V parent CMap → resolve via the
           TTF unicode cmap (``cmap.getGlyphId``);
        2. Embedded font + predefined parent CMap → resolve through the
           parent's UCS-2 CMap (CID → unicode → CID);
        3. Fall back to the parent's ``/ToUnicode`` CMap, returning the
           raw byte sequence it carries for the unicode string;
        4. Non-embedded font under a predefined ``Uni...`` (not
           ``Identity-``) parent CMap → the code is the Unicode value itself
           (PDFBOX-5953, 3.0 branch);
        5. Other non-embedded fonts → resolve via the substitute font's
           unicode cmap.

        Raises ``ValueError`` (mirrors upstream's
        ``IllegalArgumentException``) when no glyph can be located —
        the caller should never see GID 0 for unicode it knows the font
        covers.
        """
        from pypdfbox.pdmodel.font.pd_type0_font import (
            PDType0Font,
        )

        cid: int = -1
        embedded = self.is_embedded()

        if embedded:
            ttf = self.get_true_type_font()
            cmap_subtable = (
                ttf.get_unicode_cmap_subtable() if ttf is not None else None
            )
            parent_cmap_name: str | None = None
            if isinstance(parent, PDType0Font):
                parent_cmap = parent.get_cmap()
                if parent_cmap is not None:
                    parent_cmap_name = getattr(parent_cmap, "name", None)
            if parent_cmap_name is not None and parent_cmap_name.startswith(
                "Identity-"
            ):
                if cmap_subtable is not None:
                    cid = cmap_subtable.get_glyph_id(unicode_codepoint)
            elif isinstance(parent, PDType0Font):
                ucs2 = parent.get_cmap_ucs2()
                if ucs2 is not None:
                    cid = ucs2.to_cid(unicode_codepoint)

            if cid in (-1, 0):
                # Fall back to the parent's /ToUnicode CMap, which (if
                # present) yields the raw byte sequence for this
                # unicode codepoint directly.
                if isinstance(parent, PDType0Font):
                    to_unicode_cmap = parent.get_to_unicode_cmap()
                    if to_unicode_cmap is not None:
                        codes = to_unicode_cmap.get_codes_from_unicode(
                            chr(unicode_codepoint)
                        )
                        if codes is not None:
                            return bytes(codes)
                if cid == -1:
                    cid = 0
        elif self._is_predefined_unicode_encoding(parent):
            # PDFBOX-5953: predefined "Uni...-UCS2/UTF16" CMaps use the raw
            # UTF-16BE Unicode value as their codespace/code by definition
            # (see e.g. the UniGB-UTF16-H resource, whose begincidchar
            # entries map codes that are themselves Unicode code points).
            # Writing the substituted font's own glyph index here instead (as
            # done below for the general case) produces a code that decodes
            # to a wrong character once the CID/Unicode round trip in
            # code_to_gid or PDType0Font.to_unicode is applied to it.
            if unicode_codepoint > 0xFFFF:
                # PDFBOX-6419: a supplementary code point is a surrogate pair
                # in a UTF-16 CMap and can't be written with a UCS-2 one;
                # encode_glyph_id would keep only its low 16 bits.
                cmap_name = parent.get_cmap().get_name()  # type: ignore[union-attr]
                if cmap_name is not None and "UTF16" in cmap_name:
                    return chr(unicode_codepoint).encode("utf-16-be")
                raise ValueError(
                    f"U+{unicode_codepoint:04X} can't be encoded with {cmap_name}"
                )
            cid = unicode_codepoint
        else:
            # a non-embedded font always has a cmap (otherwise we wouldn't
            # load it)
            substitute = self._resolve_program()
            lookup = (
                _unicode_cmap_lookup(substitute) if substitute is not None else None
            )
            if lookup is None:
                raise ValueError(
                    f"No glyph for U+{unicode_codepoint:04X} in font "
                    f"{self.get_base_font()}"
                )
            cid = int(lookup.get_glyph_id(unicode_codepoint))

        if cid == 0:
            raise ValueError(
                f"No glyph for U+{unicode_codepoint:04X} in font "
                f"{self.get_base_font()}"
            )
        return self.encode_glyph_id(cid)

    @staticmethod
    def _is_predefined_unicode_encoding(parent: Any) -> bool:
        """PDFBOX-5953 guard: the parent's encoding CMap is a predefined
        ``Uni...`` CMap (not ``Identity-*``) and the parent has a UCS2
        CMap."""
        if parent is None:
            return False
        cmap = parent.get_cmap()
        if cmap is None:
            return False
        name = cmap.get_name() or ""
        return (
            not name.startswith("Identity-")
            and name.startswith("Uni")
            and parent.get_cmap_ucs2() is not None
        )

    # ---------- font lookup / substitution ----------

    def _get_substitute_font(self) -> TrueTypeFont | None:
        """Return the substitute program used when the font program is not
        embedded (or is damaged), or ``None`` for an embedded font or when no
        substitute can be found. Result is cached.

        Mirrors the ``findFontOrSubstitute()`` leg of upstream's constructor
        (the result lands in upstream's ``ttf`` field). The active
        :class:`FontMappers` singleton is asked first
        (:meth:`find_font_or_substitute`); the default pypdfbox mapper has no
        CID font scanner and answers ``None``, so, like
        :class:`PDTrueTypeFont`, the bundled last-resort font is used then,
        which keeps the substitute deterministic on any machine. Never
        raises.
        """
        if self._substitute_ttf is not None:
            return (
                self._substitute_ttf
                if isinstance(self._substitute_ttf, TrueTypeFont)
                else None
            )
        if self.is_embedded():
            self._substitute_ttf = False
            return None
        from .pd_true_type_font import _adapt_substitute_to_true_type_font

        adapted: TrueTypeFont | None = None
        mapping = self.find_font_or_substitute()
        if mapping is not None:
            font = (
                mapping.get_font()
                if mapping.is_cid_font()
                else mapping.get_true_type_font()
            )
            if font is not None:
                adapted = _adapt_substitute_to_true_type_font(font)
            if adapted is not None and mapping.is_fallback():
                _warn_fallback(adapted, self.get_base_font())
        if adapted is None:
            adapted = _bundled_last_resort(self.get_font_descriptor())
            if adapted is not None:
                _warn_fallback(adapted, self.get_base_font())
        self._substitute_ttf = adapted if adapted is not None else False
        return adapted

    def _resolve_program(self) -> TrueTypeFont | None:
        """Return the program behind glyph and metric resolution: the
        embedded font program when usable, otherwise the substitute
        (:meth:`_get_substitute_font`). Mirrors upstream's single ``ttf``
        field, which holds the embedded program or the substitute.
        """
        if self.is_embedded():
            return self.get_true_type_font()
        return self._get_substitute_font()

    @staticmethod
    def _is_substitute_open_type_post_script(ttf: TrueTypeFont) -> bool:
        """Upstream ``otf != null && otf.isPostScript()`` for a substitute
        program: a supported OpenType font with CFF outlines."""
        from pypdfbox.fontbox.ttf.open_type_font import OpenTypeFont

        if not isinstance(ttf, OpenTypeFont):
            return False
        try:
            return bool(ttf.is_supported_otf()) and bool(ttf.is_post_script())
        except Exception:
            return False

    def _is_equal_name(self, ttf: TrueTypeFont) -> bool:
        """Upstream's ``hasEqualName`` field, set by private
        ``initNameEquality()`` (PDFBOX-6288 / PDFBOX-5384): the
        ``/BaseFont`` and the program's name are equal, or one is a prefix
        of the other once ``,`` and ``-`` are removed (e.g. ``Arial`` /
        ``ArialMT``, ``Tahoma,Bold`` / ``Tahoma-Bold``). Cached."""
        if self._has_equal_name is not None:
            return self._has_equal_name
        equal = False
        name = self.get_base_font()
        ttf_name = _safe_font_name(ttf)
        if name is not None and ttf_name is not None:
            if name == ttf_name:
                equal = True
            else:
                name = name.replace(",", "").replace("-", "")
                ttf_name = ttf_name.replace(",", "").replace("-", "")
                equal = ttf_name.startswith(name) or name.startswith(ttf_name)
                if not equal and not self.is_embedded():
                    _LOG.debug("name: %s, ttfName: %s not equal", name, ttf_name)
        self._has_equal_name = equal
        return equal

    def _is_foreign_cid_substitute(self) -> bool:
        """Upstream's ``isForeignCIDSubstitute`` field (PDFBOX-6293):
        ``!isEmbedded && isForeignCIDFont(otf)``. Cached."""
        if self._foreign_cid_substitute is None:
            foreign = False
            if not self.is_embedded():
                substitute = self._get_substitute_font()
                if substitute is not None and self._is_substitute_open_type_post_script(
                    substitute
                ):
                    foreign = self._is_foreign_cid_font(substitute)
            self._foreign_cid_substitute = foreign
        return self._foreign_cid_substitute

    def _is_foreign_cid_font(self, substitute: TrueTypeFont | None) -> bool:
        """Mirrors upstream private ``isForeignCIDFont(OpenTypeFont)``
        (PDFBOX-6293): the substitute is a CID-keyed OpenType/CFF font with
        an ``Identity`` ordering whose Registry/Ordering differ from this
        font's ``/CIDSystemInfo``."""
        from pypdfbox.fontbox.cff.cff_cid_font import CFFCIDFont

        if substitute is None:
            return False
        try:
            if not substitute.is_post_script():
                return False
            cff = cast("OpenTypeFont", substitute).get_cff()
        except Exception:
            return False
        if cff is not None and not isinstance(cff, CFFCIDFont):
            # tolerate an upstream-shaped wrapper exposing ``get_font``
            get_font = getattr(cff, "get_font", None)
            cff = get_font() if callable(get_font) else None
        if not isinstance(cff, CFFCIDFont):
            return False
        ros = self.get_cid_system_info()
        return cff.get_ordering() == "Identity" and (
            ros is None
            or ros.get_registry() != cff.get_registry()
            or ros.get_ordering() != cff.get_ordering()
        )

    def find_font_or_substitute(self) -> CIDFontMapping | None:
        """Locate the embedded :class:`TrueTypeFont` or — failing that —
        a substitute via the global :class:`FontMappers` registry.

        Mirrors upstream private ``PDCIDFontType2.findFontOrSubstitute``.
        Used when the descriptor lacks an embedded program: PDFBox asks
        the FontMappers registry for a matching CID font (preferred) or
        a name-keyed TrueType substitute. Returns the
        :class:`CIDFontMapping` so callers can both inspect whether the
        match was a fallback and reach the underlying font program.

        Returns ``None`` when no FontMapper override is registered and
        the bundled :class:`DefaultFontMapper` declines to substitute
        — pypdfbox's default mapper has no on-disk CID font scanner, so
        fail-soft is the right behaviour (callers fall back to GID 0 /
        notdef rather than throwing).
        """
        from pypdfbox.fontbox.font_mappers import FontMappers

        try:
            mapper = FontMappers.instance()
        except Exception:
            return None
        get_cid_font = getattr(mapper, "get_cid_font", None)
        if not callable(get_cid_font):
            return None
        try:
            return cast(
                "CIDFontMapping | None",
                get_cid_font(
                    self.get_base_font() or "",
                    self.get_font_descriptor(),
                    self.get_cid_system_info(),
                ),
            )
        except Exception:
            return None

    # ---------- OpenType wrapper predicates ----------

    def is_open_type_post_script(self) -> bool:
        """``True`` when the font program (embedded, or the substitute for a
        non-embedded font) is an OpenType file with PostScript (CFF/CFF2)
        outlines.

        Mirrors upstream's ``otf != null && otf.isPostScript()`` guard
        used to decide between the TrueType ``glyf`` outline path and
        the CFF Type 2 charstring outline path inside ``getPath`` /
        ``getNormalizedPath``. Exposed as a predicate so callers that
        reproduce the upstream branching can ask the question directly
        instead of duck-typing the parsed program.
        """
        ttf = self._resolve_program()
        if ttf is None:
            return False
        is_post_script = getattr(ttf, "is_post_script", None)
        if not callable(is_post_script):
            return False
        try:
            return bool(is_post_script())
        except Exception:
            return False


__all__ = ["PDCIDFontType2"]
