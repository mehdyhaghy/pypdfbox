"""Default :class:`FontMapper` implementation — scans system fonts.

Mirrors ``org.apache.pdfbox.pdmodel.font.FontMapperImpl`` (PDFBox 3.0,
``pdfbox/src/main/java/org/apache/pdfbox/pdmodel/font/FontMapperImpl.java``
lines 47-763).

The mapper takes a :class:`FontProvider` (default
:class:`FileSystemFontProvider`) and answers three questions:

* :meth:`get_true_type_font` — locate a TrueType font by PostScript name.
* :meth:`get_font_box_font` — locate any FontBox font by name.
* :meth:`get_cid_font` — locate a CID-keyed font, possibly with
  character-collection-aware substitution.

Substitution table mirrors upstream's hard-coded Standard 14 ->
system-font mapping (Java line 62-102): Courier -> Courier New /
Liberation Mono / Nimbus Mono L, etc.

Scoring (:meth:`_get_font_matches`) preserves upstream's logic for
Panose / weight-class / family-class matching with the same point
values — this is the part that matters for parity with PDF.js and
Acrobat behaviour on legacy documents.
"""

import heapq
import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from pypdfbox.fontbox.cid_font_mapping import CIDFontMapping
from pypdfbox.fontbox.font_format import FontFormat
from pypdfbox.fontbox.font_mapper import FontMapper
from pypdfbox.fontbox.font_mapping import FontMapping

from .font_cache import FontCache
from .font_match import FontMatch

if TYPE_CHECKING:
    from pypdfbox.fontbox.font_info import FontInfo
    from pypdfbox.fontbox.font_provider import FontProvider

    from .pd_cid_system_info import PDCIDSystemInfo
    from .pd_font_descriptor import PDFontDescriptor

_LOG = logging.getLogger(__name__)


def _post_script_names(post_script_name: str) -> set[str]:
    """Alternative spellings of *post_script_name*.

    Mirrors upstream ``getPostScriptNames`` (Java line 188-199): include
    the verbatim name and the hyphen-stripped form (e.g. ``"Arial-Black"``
    -> ``"ArialBlack"``).
    """
    return {post_script_name, post_script_name.replace("-", "")}


def get_post_script_names(post_script_name: str) -> set[str]:
    """Public spelling of :func:`_post_script_names`.

    Mirrors upstream private ``getPostScriptNames`` (Java line 188-199).
    """
    return _post_script_names(post_script_name)


# Canonical Standard 14 -> system-font substitution table. Mirrors
# upstream FontMapperImpl constructor (Java line 62-102).
_STANDARD14_SUBSTITUTES: dict[str, list[str]] = {
    "Courier": [
        "CourierNew",
        "CourierNewPSMT",
        "LiberationMono",
        "Cousine-Regular",
        "NimbusMonL-Regu",
    ],
    "Courier-Bold": [
        "CourierNewPS-BoldMT",
        "CourierNew-Bold",
        "LiberationMono-Bold",
        "Cousine-Bold",
        "NimbusMonL-Bold",
    ],
    "Courier-Oblique": [
        "CourierNewPS-ItalicMT",
        "CourierNew-Italic",
        "LiberationMono-Italic",
        "Cousine-Italic",
        "NimbusMonL-ReguObli",
    ],
    "Courier-BoldOblique": [
        "CourierNewPS-BoldItalicMT",
        "CourierNew-BoldItalic",
        "LiberationMono-BoldItalic",
        "Cousine-BoldItalic",
        "NimbusMonL-BoldObli",
    ],
    "Helvetica": [
        "ArialMT",
        "Arial",
        "LiberationSans",
        "Arimo-Regular",
        "NimbusSanL-Regu",
    ],
    "Helvetica-Bold": [
        "Arial-BoldMT",
        "Arial-Bold",
        "LiberationSans-Bold",
        "Arimo-Bold",
        "NimbusSanL-Bold",
    ],
    "Helvetica-Oblique": [
        "Arial-ItalicMT",
        "Arial-Italic",
        "Helvetica-Italic",
        "LiberationSans-Italic",
        "Arimo-Italic",
        "NimbusSanL-ReguItal",
    ],
    "Helvetica-BoldOblique": [
        "Arial-BoldItalicMT",
        "Helvetica-BoldItalic",
        "LiberationSans-BoldItalic",
        "Arimo-BoldItalic",
        "NimbusSanL-BoldItal",
    ],
    "Times-Roman": [
        "TimesNewRomanPSMT",
        "TimesNewRoman",
        "TimesNewRomanPS",
        "LiberationSerif",
        "Tinos-Regular",
        "NimbusRomNo9L-Regu",
    ],
    "Times-Bold": [
        "TimesNewRomanPS-BoldMT",
        "TimesNewRomanPS-Bold",
        "TimesNewRoman-Bold",
        "LiberationSerif-Bold",
        "Tinos-Bold",
        "NimbusRomNo9L-Medi",
    ],
    "Times-Italic": [
        "TimesNewRomanPS-ItalicMT",
        "TimesNewRomanPS-Italic",
        "TimesNewRoman-Italic",
        "LiberationSerif-Italic",
        "Tinos-Italic",
        "NimbusRomNo9L-ReguItal",
    ],
    "Times-BoldItalic": [
        "TimesNewRomanPS-BoldItalicMT",
        "TimesNewRomanPS-BoldItalic",
        "TimesNewRoman-BoldItalic",
        "LiberationSerif-BoldItalic",
        "Tinos-BoldItalic",
        "NimbusRomNo9L-MediItal",
    ],
    "Symbol": [
        "Symbol",
        "SymbolMT",
        "StandardSymL",
    ],
    "ZapfDingbats": [
        "ZapfDingbatsITCbyBT-Regular",
        "ZapfDingbatsITC",
        "Dingbats",
        "MS-Gothic",
        "DejaVuSans",
    ],
}


# Acrobat alias names that the upstream constructor folds into the
# substitute table. Mirrors the exact key set of upstream
# ``Standard14Fonts.ALIASES`` (Standard14Fonts.java line 72-115) as iterated
# by ``Standard14Fonts.getNames()`` in ``FontMapperImpl()`` (Java line
# 106-114). We pin the upstream key set here verbatim instead of driving the
# loop off :meth:`Standard14Fonts.get_all_names` because pypdfbox's alias map
# carries extra hyphenated spellings (e.g. ``Arial-Bold``,
# ``CourierNew-Bold``) that upstream does *not* register — folding those in
# would diverge from PDFBox, which leaves them with an empty substitute list.
_STANDARD14_ALIAS_NAMES: tuple[str, ...] = (
    "CourierCourierNew",
    "CourierNew",
    "CourierNew,Italic",
    "CourierNew,Bold",
    "CourierNew,BoldItalic",
    "Arial",
    "Arial,Italic",
    "Arial,Bold",
    "Arial,BoldItalic",
    "TimesNewRoman",
    "TimesNewRoman,Italic",
    "TimesNewRoman,Bold",
    "TimesNewRoman,BoldItalic",
    "Symbol,Italic",
    "Symbol,Bold",
    "Symbol,BoldItalic",
    "Times",
    "Times,Italic",
    "Times,Bold",
    "Times,BoldItalic",
    "ArialMT",
    "Arial-ItalicMT",
    "Arial-BoldMT",
    "Arial-BoldItalicMT",
)


def _descriptor_attr(font_descriptor: Any, name: str) -> Any | None:
    """Call the zero-arg accessor *name* on *font_descriptor*, tolerating
    descriptor stand-ins that lack it (returns ``None``)."""
    getter = getattr(font_descriptor, name, None)
    if not callable(getter):
        return None
    return getter()


def _descriptor_panose(font_descriptor: Any) -> Any | None:
    """Return the descriptor's ``PDPanoseClassification`` or ``None``.

    Mirrors upstream ``fontDescriptor.getPanose().getPanose()`` guarded
    by the ``getPanose() != null`` check.
    """
    pd_panose = _descriptor_attr(font_descriptor, "get_panose")
    if pd_panose is None:
        return None
    try:
        return pd_panose.get_panose()
    except (AttributeError, IndexError):
        return None


class FontMapperImpl(FontMapper):
    """Default FontMapper backed by a pluggable :class:`FontProvider`.

    Mirrors upstream Java class (line 47-763).
    """

    def __init__(self) -> None:
        # Upstream constructor (Java line 59-134) populates the
        # substitute table, then loads the bundled
        # ``LiberationSans-Regular.ttf`` as a last-resort fallback. We
        # mirror the substitute table and defer the last-resort load to
        # :meth:`_get_last_resort_font` so we don't fail import time.
        self._lock = threading.RLock()
        self._font_provider: FontProvider | None = None
        self._font_info_by_name: dict[str, FontInfo] = {}
        # Map of PostScript name -> ordered substitutes (lowercase keys).
        self._substitutes: dict[str, list[str]] = {}
        for canonical, names in _STANDARD14_SUBSTITUTES.items():
            self._substitutes[canonical.lower()] = list(names)
        # Acrobat also uses alternative names for Standard 14 fonts, which we
        # map to those above; these include names such as "Arial" and
        # "TimesNewRoman". Mirrors upstream constructor (Java line 106-114):
        # for every Standard-14 alias whose substitute list is still empty,
        # adopt the canonical mapped font's substitutes.
        from .standard14_fonts import Standard14Fonts

        for base_name in _STANDARD14_ALIAS_NAMES:
            if not self._get_substitutes(base_name):
                mapped = Standard14Fonts.get_mapped_font_name(base_name)
                if mapped is not None:
                    self._substitutes[base_name.lower()] = list(
                        self._get_substitutes(mapped)
                    )
        # Legacy single-slot cache (kept for backwards-compat with code
        # that pokes ``impl._last_resort_font = sentinel`` for tests).
        self._last_resort_font: Any | None = None
        # Descriptor-keyed cache (e.g. ``"Sans-Regular"``,
        # ``"Mono-Bold"``) — populated lazily by
        # :meth:`_get_last_resort_font` via :mod:`liberation_loader`.
        self._last_resort_by_key: dict[str, Any] = {}
        # Parallel cache: descriptor key -> resolved Path. Useful for
        # tests + diagnostics — the FontBox font itself (a fontTools
        # ``TTFont``) doesn't carry a stable name attribute.
        self._last_resort_paths: dict[str, Any] = {}

    # ---------- FontProvider plumbing ----------

    def set_provider(self, font_provider: FontProvider) -> None:
        """Replace the active :class:`FontProvider`.

        Mirrors upstream ``setProvider`` (Java line 145-149).
        """
        with self._lock:
            self._font_info_by_name = self._create_font_info_by_name(
                font_provider.get_font_info()
            )
            self._font_provider = font_provider

    def get_provider(self) -> FontProvider:
        """Return the active :class:`FontProvider`, initialising on demand.

        Mirrors upstream ``getProvider`` (Java line 154-161).
        """
        with self._lock:
            if self._font_provider is None:
                from .file_system_font_provider import FileSystemFontProvider

                self.set_provider(FileSystemFontProvider(FontCache()))
            assert self._font_provider is not None
            return self._font_provider

    def get_font_cache(self) -> FontCache:
        """Return the singleton :class:`FontCache`.

        Mirrors upstream ``getFontCache`` (Java line 167-170).
        """
        provider = self.get_provider()
        cache = getattr(provider, "get_cache", None)
        if callable(cache):
            return cast("FontCache", cache())
        return FontCache()

    # ---------- substitute table ----------

    def add_substitute(self, match: str, replace: str) -> None:
        """Add a top-priority substitute for *match*.

        Mirrors upstream ``addSubstitute`` (Java line 207-211).
        """
        with self._lock:
            self._substitutes.setdefault(match.lower(), []).append(replace)

    def add_substitutes(self, match: str, replacements: list[str]) -> None:
        """Bulk-register substitute names for *match*.

        Mirrors upstream private ``addSubstitutes`` (Java line 213-217).
        """
        with self._lock:
            self._substitutes.setdefault(match.lower(), []).extend(replacements)

    def get_substitutes(self, post_script_name: str) -> list[str]:
        """Public spelling of :meth:`_get_substitutes`.

        Mirrors upstream private ``getSubstitutes`` (Java line 221-226).
        """
        return self._get_substitutes(post_script_name)

    def _get_substitutes(self, post_script_name: str) -> list[str]:
        """Return substitutes for *post_script_name* in priority order.

        Mirrors upstream ``getSubstitutes`` (Java line 221-226).
        """
        key = post_script_name.replace(" ", "").lower()
        return self._substitutes.get(key, [])

    # ---------- internal: index ----------

    @staticmethod
    def get_post_script_names(post_script_name: str) -> set[str]:
        """Return alternative spellings of *post_script_name*.

        Mirrors upstream private ``getPostScriptNames`` (Java line 188-199).
        """
        return _post_script_names(post_script_name)

    def is_fallback_font_loaded(self) -> bool:
        """Return ``True`` once at least one bundled last-resort font is cached.

        Companion accessor to :meth:`_get_last_resort_font`. Wave 1376
        wired the bundled Arimo / Tinos / Cousine TTFs through the descriptor-keyed
        cache (:attr:`_last_resort_by_key`); this method exposes whether
        any of them have been resolved during the lifetime of this
        mapper. The legacy single-slot ``_last_resort_font`` is also
        checked so callers that explicitly seed the cache (tests, custom
        subclasses) flip the flag too.
        """
        return (
            self._last_resort_font is not None
            or bool(self._last_resort_by_key)
        )

    @staticmethod
    def create_font_info_by_name(
        font_info_list: Any,
    ) -> dict[str, FontInfo]:
        """Public spelling of :meth:`_create_font_info_by_name`.

        Mirrors upstream private ``createFontInfoByName`` (Java line 172-183).
        """
        return FontMapperImpl._create_font_info_by_name(font_info_list)

    @staticmethod
    def _create_font_info_by_name(
        font_info_list: Any,
    ) -> dict[str, FontInfo]:
        """Build a lowercase PostScript-name -> :class:`FontInfo` map.

        Mirrors upstream ``createFontInfoByName`` (Java line 172-183).
        """
        result: dict[str, FontInfo] = {}
        for info in font_info_list:
            for name in _post_script_names(info.get_post_script_name()):
                result[name.lower()] = info
        return result

    # ---------- public FontMapper API ----------

    def get_true_type_font(
        self,
        base_font: str,
        font_descriptor: PDFontDescriptor | None,
    ) -> FontMapping[Any] | None:
        """Locate a TTF font by name; fall back via descriptor.

        Mirrors upstream ``getTrueTypeFont`` (Java line 314-335).
        """
        ttf = self._find_font(FontFormat.TTF, base_font)
        if ttf is not None:
            return FontMapping(ttf, is_fallback=False)
        fallback_name = self._get_fallback_font_name(font_descriptor)
        ttf = self._find_font(FontFormat.TTF, fallback_name)
        if ttf is None:
            ttf = self._get_last_resort_font(font_descriptor)
        return FontMapping(ttf, is_fallback=True) if ttf is not None else None

    def get_open_type_font(
        self,
        base_font: str,
        font_descriptor: PDFontDescriptor | None,
    ) -> FontMapping[Any] | None:
        """Locate an OpenType font by name; fall back via descriptor."""
        otf = self._find_font(FontFormat.OTF, base_font)
        if otf is not None:
            return FontMapping(otf, is_fallback=False)
        fallback_name = self._get_fallback_font_name(font_descriptor)
        otf = self._find_font(FontFormat.OTF, fallback_name)
        if otf is None:
            otf = self._get_last_resort_font(font_descriptor)
        return FontMapping(otf, is_fallback=True) if otf is not None else None

    def get_font_box_font(
        self,
        base_font: str,
        font_descriptor: PDFontDescriptor | None,
    ) -> FontMapping[Any] | None:
        """Locate any FontBox font by name; fall back via descriptor.

        Mirrors upstream ``getFontBoxFont`` (Java line 343-364).
        """
        font = self._find_font_box_font(base_font)
        if font is not None:
            return FontMapping(font, is_fallback=False)
        fallback_name = self._get_fallback_font_name(font_descriptor)
        font = self._find_font_box_font(fallback_name)
        if font is None:
            font = self._get_last_resort_font(font_descriptor)
        return FontMapping(font, is_fallback=True) if font is not None else None

    def get_cid_font(
        self,
        base_font: str,
        font_descriptor: PDFontDescriptor | None,
        cid_system_info: PDCIDSystemInfo | None,
    ) -> CIDFontMapping | None:
        """Locate a CID font with optional character-collection substitution.

        Mirrors upstream ``getCIDFont`` (Java line 495-548).
        """
        otf1 = self._find_font(FontFormat.OTF, base_font)
        if otf1 is not None:
            return CIDFontMapping(otf1, None, False)
        ttf = self._find_font(FontFormat.TTF, base_font)
        if ttf is not None:
            return CIDFontMapping(None, ttf, False)
        if cid_system_info is not None and font_descriptor is not None:
            registry = cid_system_info.get_registry()
            ordering = cid_system_info.get_ordering()
            collection = f"{registry}-{ordering}"
            if collection in {
                "Adobe-GB1",
                "Adobe-CNS1",
                "Adobe-Japan1",
                "Adobe-Korea1",
            }:
                queue = self._get_font_matches(font_descriptor, cid_system_info)
                if queue:
                    best = heapq.heappop(queue)
                    font = best.info.get_font()
                    if font is not None:
                        return CIDFontMapping(None, font, True)
                # pypdfbox extension (no upstream counterpart): try the
                # opt-in Noto Sans CJK auto-downloader. Returns ``None``
                # unless the user opted in via ``pypdfbox[cjk]`` + the
                # ``PYPDFBOX_CJK_AUTODOWNLOAD`` env var, so default
                # behaviour matches PDFBox (.notdef glyphs).
                fetched = self._try_fetch_noto_cjk(cast("str", ordering))
                if fetched is not None:
                    return CIDFontMapping(None, fetched, True)
        last = self._get_last_resort_font(font_descriptor)
        return CIDFontMapping(None, last, True) if last is not None else None

    def _try_fetch_noto_cjk(self, ordering: str) -> Any | None:
        """Resolve *ordering* through :mod:`pypdfbox.fontbox.cjk_loader`.

        Returns the parsed FontBox font, or ``None`` if auto-download is
        disabled, the ordering has no Noto Sans CJK equivalent, the
        download failed, or the provider could not load the resulting
        file. The loader itself is the gatekeeper for the env-var
        opt-in — we just need to feed the resulting path back through
        the active :class:`FontProvider` so the rest of the mapper
        stays uniform.
        """
        from pypdfbox.fontbox.cjk_loader import ensure_language

        path = ensure_language(ordering)
        if path is None:
            return None
        provider = self.get_provider()
        scan = getattr(provider, "scan_fonts", None)
        if not callable(scan):
            return None
        try:
            scan([path])
        except OSError as ex:
            _LOG.warning(
                "pypdfbox: scan of fetched Noto CJK font %s failed: %s",
                path,
                ex,
            )
            return None
        # Refresh the local name index so newly-scanned fonts are
        # reachable through the standard lookup path.
        self.set_provider(provider)
        # Search the freshly-indexed names for any font whose
        # PostScript name matches the file we just fetched. Falling
        # back to the first NotoSans*-Regular ensures the lookup
        # succeeds even if the upstream PostScript name drifts.
        stem = path.stem  # e.g. ``NotoSansJP-Regular``
        for key, info in self._font_info_by_name.items():
            if key.lower() == stem.lower():
                font = info.get_font()
                if font is not None:
                    return font
        for key, info in self._font_info_by_name.items():
            if key.lower().startswith("notosans") and "regular" in key.lower():
                font = info.get_font()
                if font is not None:
                    return font
        return None

    # ---------- internal: lookup ----------

    def find_font_box_font(self, post_script_name: str | None) -> Any | None:
        """Public spelling of :meth:`_find_font_box_font`.

        Mirrors upstream private ``findFontBoxFont`` (Java line 371-392).
        """
        return self._find_font_box_font(post_script_name)

    def find_font(
        self, font_format: FontFormat, post_script_name: str | None
    ) -> Any | None:
        """Public spelling of :meth:`_find_font`.

        Mirrors upstream private ``findFont`` (Java line 399-461).
        """
        return self._find_font(font_format, post_script_name)

    def get_font(
        self, font_format: FontFormat, post_script_name: str
    ) -> FontInfo | None:
        """Public spelling of :meth:`_get_font`.

        Mirrors upstream private ``getFont`` (Java line 466-486).
        """
        return self._get_font(font_format, post_script_name)

    def _find_font_box_font(self, post_script_name: str | None) -> Any | None:
        """Try PFB, then TTF, then OTF for *post_script_name*.

        Mirrors upstream ``findFontBoxFont`` (Java line 371-392).
        """
        if post_script_name is None:
            return None
        t1 = self._find_font(FontFormat.PFB, post_script_name)
        if t1 is not None:
            return t1
        ttf = self._find_font(FontFormat.TTF, post_script_name)
        if ttf is not None:
            return ttf
        return self._find_font(FontFormat.OTF, post_script_name)

    def _find_font(
        self, font_format: FontFormat, post_script_name: str | None
    ) -> Any | None:
        """Locate a font matching *post_script_name* in *font_format*.

        Mirrors upstream ``findFont`` (Java line 399-461). Walks the
        substitute table and Windows-name variants.
        """
        if post_script_name is None:
            return None
        self.get_provider()  # ensure initialised
        info = self._get_font(font_format, post_script_name)
        if info is not None:
            return info.get_font()
        info = self._get_font(font_format, post_script_name.replace("-", ""))
        if info is not None:
            return info.get_font()
        for substitute_name in self._get_substitutes(post_script_name):
            info = self._get_font(font_format, substitute_name)
            if info is not None:
                return info.get_font()
        info = self._get_font(font_format, post_script_name.replace(",", "-"))
        if info is not None:
            return info.get_font()
        if "," in post_script_name:
            short = post_script_name[: post_script_name.index(",")]
            info = self._get_font(font_format, short)
            if info is not None:
                return info.get_font()
        info = self._get_font(font_format, post_script_name + "-Regular")
        if info is not None:
            return info.get_font()
        return None

    def _get_font(
        self, font_format: FontFormat, post_script_name: str
    ) -> FontInfo | None:
        """Look up *post_script_name* in the index, stripped of subset tag.

        Mirrors upstream ``getFont`` (Java line 466-486).
        """
        index = post_script_name.find("+")
        if index > -1:
            post_script_name = post_script_name[index + 1 :]
        info = self._font_info_by_name.get(post_script_name.lower())
        if info is not None and info.get_format() is font_format:
            return info
        return None

    # ---------- internal: scoring ----------

    def get_font_matches(
        self,
        font_descriptor: PDFontDescriptor,
        cid_system_info: PDCIDSystemInfo | None,
    ) -> list[FontMatch]:
        """Public spelling of :meth:`_get_font_matches`.

        Mirrors upstream private ``getFontMatches`` (Java line 557-651).
        """
        return self._get_font_matches(font_descriptor, cid_system_info)

    @staticmethod
    def probably_barcode_font(font_descriptor: PDFontDescriptor) -> bool:
        """Heuristic to skip barcode fonts during fallback scoring.

        Mirrors upstream ``probablyBarcodeFont`` (Java line 653-667).
        """
        try:
            ff = font_descriptor.get_font_family() or ""
        except AttributeError:
            ff = ""
        try:
            fn = font_descriptor.get_font_name() or ""
        except AttributeError:
            fn = ""
        return (
            ff.startswith("Code")
            or "barcode" in ff.lower()
            or fn.startswith("Code")
            or "barcode" in fn.lower()
        )

    @staticmethod
    def is_char_set_match(
        cid_system_info: PDCIDSystemInfo,
        info: FontInfo,
    ) -> bool:
        """Public spelling of :meth:`_is_charset_match`.

        Mirrors upstream private ``isCharSetMatch`` (Java line 673-722).
        """
        return FontMapperImpl._is_charset_match(cid_system_info, info)

    @staticmethod
    def print_matches(queue: list[FontMatch]) -> FontMatch | None:
        """Debug helper — log the queue contents and return the best match.

        Mirrors upstream private ``printMatches`` (Java line 747-762).
        Java version prints to ``System.out``; we route through the module
        logger so test runs stay quiet.
        """
        if not queue:
            return None
        best = queue[0]
        _LOG.debug("-------")
        for match in sorted(queue):
            _LOG.debug(
                "%s %s",
                match.info.get_post_script_name(),
                getattr(match, "score", 0),
            )
        return best

    def _get_font_matches(
        self,
        font_descriptor: PDFontDescriptor,
        cid_system_info: PDCIDSystemInfo | None,
    ) -> list[FontMatch]:
        """Return scored matches as a heap (highest score first).

        Mirrors upstream ``getFontMatches`` (3.0 branch). pypdfbox uses a
        Python list managed via :mod:`heapq`; :class:`FontMatch` defines
        ``__lt__`` so the heap pops the highest score first. Positive
        scores indicate matches for certain attributes, negative scores
        indicate mismatches, zero is neutral.
        """
        self.get_provider()
        queue: list[FontMatch] = []
        for info in self._font_info_by_name.values():
            # filter by CIDSystemInfo, if given
            if cid_system_info is not None and not self._is_charset_match(
                cid_system_info, info
            ):
                continue
            match = FontMatch(info)
            # PDFBOX-6251 (committed under PDFBOX-6249): avoid
            # DroidSansFallback unless requested, because latin glyphs are
            # not properly supported.
            if info.get_post_script_name() == "DroidSansFallback" and not (
                _descriptor_attr(font_descriptor, "get_font_family")
                == "DroidSansFallback"
                or _descriptor_attr(font_descriptor, "get_font_name")
                == "DroidSansFallback"
            ):
                continue
            # Panose is the most reliable
            fd_panose = _descriptor_panose(font_descriptor)
            info_panose = info.get_panose()
            if fd_panose is not None and info_panose is not None:
                if not self._score_panose(
                    match, font_descriptor, fd_panose, info, info_panose
                ):
                    continue
            else:
                self._score_weight(match, font_descriptor, info)
            heapq.heappush(queue, match)
        return queue

    @staticmethod
    def _score_panose(
        match: FontMatch,
        font_descriptor: PDFontDescriptor,
        panose: Any,
        info: FontInfo,
        info_panose: Any,
    ) -> bool:
        """Score *match* by comparing the descriptor's Panose with the font's.

        Mirrors the Panose branch of upstream ``getFontMatches``. Returns
        ``False`` when the candidate must be skipped (PDFBOX-4268: a
        barcode font while not searching for one), ``True`` otherwise.
        """
        if panose.get_family_kind() != info_panose.get_family_kind():
            return True
        post_script_name = info.get_post_script_name() or ""
        if (
            panose.get_family_kind() == 0
            and (
                "barcode" in post_script_name.lower()
                or post_script_name.startswith("Code")
            )
            and not FontMapperImpl.probably_barcode_font(font_descriptor)
        ):
            # PDFBOX-4268: ignore barcode font if we aren't searching for one.
            return False
        # serifs
        serif = panose.get_serif_style()
        info_serif = info_panose.get_serif_style()
        if serif == info_serif:
            # exact match
            match.score += 2
        elif 2 <= serif <= 5 and 2 <= info_serif <= 5:
            # cove (serif)
            match.score += 1
        elif 11 <= serif <= 13 and 11 <= info_serif <= 13:
            # sans-serif
            match.score += 1
        elif serif != 0 and info_serif != 0:
            # mismatch
            match.score -= 1
        # weight
        weight = info_panose.get_weight()
        weight_class = info.get_weight_class_as_panose()
        if abs(weight - weight_class) > 2:
            # inconsistent data in system font, usWeightClass wins
            weight = weight_class
        if panose.get_weight() == weight:
            # exact match
            match.score += 2
        elif panose.get_weight() > 1 and weight > 1:
            dist = abs(panose.get_weight() - weight)
            match.score += 1 - dist * 0.5
        return True

    @staticmethod
    def _score_weight(
        match: FontMatch,
        font_descriptor: PDFontDescriptor,
        info: FontInfo,
    ) -> None:
        """Score *match* by descriptor weight vs ``OS/2.usWeightClass``.

        Mirrors the non-Panose weight branches of upstream
        ``getFontMatches`` (used when either side lacks a Panose
        classification). PDFBOX-6249: when the descriptor carries no
        weight information, a regular weight (400) is preferred.
        """
        try:
            fd_weight = float(font_descriptor.get_font_weight() or 0)
        except (AttributeError, TypeError, ValueError):
            fd_weight = 0.0
        info_weight = info.get_weight_class()
        if fd_weight > 0 and info_weight > 0:
            # usWeightClass is pretty reliable
            dist = abs(fd_weight - info_weight)
            match.score += 1 - (dist / 100) * 0.5
        elif info_weight > 0:
            # no weight information in the descriptor: prefer a regular weight
            match.score += 1 - (abs(info_weight - 400) / 100) * 0.5

    @staticmethod
    def _is_charset_match(
        cid_system_info: PDCIDSystemInfo,
        info: FontInfo,
    ) -> bool:
        """Return ``True`` if *info*'s character set matches *cid_system_info*.

        Mirrors upstream ``isCharSetMatch`` (3.0 branch). Only applies to
        Adobe-GB1, Adobe-CNS1, Adobe-Japan1 and Adobe-Korea1, as per the
        PDF spec.
        """
        ordering = cid_system_info.get_ordering()
        if not ordering:
            return False
        info_cid = info.get_cid_system_info()
        if info_cid is not None:
            if (
                info_cid.get_registry() == cid_system_info.get_registry()
                and info_cid.get_ordering() == ordering
            ):
                return True
            if info_cid.get_ordering() != "Identity":
                return False
            # PDFBOX-6249: Adobe-Identity-0 fonts (Noto CJK, Source Han)
            # never match a ROS by name; fall through to the code page bits
        code_page_range = info.get_code_page_range()
        jis_japan = 1 << 17
        chinese_simplified = 1 << 18
        korean_wansung = 1 << 19
        chinese_traditional = 1 << 20
        korean_johab = 1 << 21
        post_script_name = info.get_post_script_name()
        if post_script_name is not None:
            if post_script_name == "MalgunGothic-Semilight":
                # PDFBOX-4793 and PDF.js 10699: This font has only Korean,
                # but has bits 17-21 set.
                code_page_range &= ~(
                    jis_japan | chinese_simplified | chinese_traditional
                )
            if post_script_name.startswith("NotoSans"):
                suffix = post_script_name[8:]
                if suffix.startswith(
                    ("HK", "TC", "CJKsc", "CJKtc", "CJKhk", "KR", "CJKkr")
                ):
                    # PDFBOX-6249: These fonts have bit 17 set.
                    code_page_range &= ~jis_japan
                if suffix.startswith(("JP", "CJKjp", "KR", "CJKkr")):
                    # PDFBOX-6249: These fonts have at least one chinese
                    # bit set.
                    code_page_range &= ~(chinese_simplified | chinese_traditional)
        if ordering == "GB1":
            return (code_page_range & chinese_simplified) == chinese_simplified
        if ordering == "CNS1":
            return (code_page_range & chinese_traditional) == chinese_traditional
        if ordering == "Japan1":
            return (code_page_range & jis_japan) == jis_japan
        if ordering == "Korea1":
            return (
                (code_page_range & korean_wansung) == korean_wansung
                or (code_page_range & korean_johab) == korean_johab
            )
        return False

    # ---------- internal: fallback ----------

    @staticmethod
    def get_fallback_font_name(
        font_descriptor: PDFontDescriptor | None,
    ) -> str:
        """Public spelling of :meth:`_get_fallback_font_name`.

        Mirrors upstream private ``getFallbackFontName`` (Java line 231-307).
        """
        return FontMapperImpl._get_fallback_font_name(font_descriptor)

    @staticmethod
    def _get_fallback_font_name(
        font_descriptor: PDFontDescriptor | None,
    ) -> str:
        """Pick a Standard 14 family by descriptor flags.

        Mirrors upstream ``getFallbackFontName`` (Java line 231-307).
        """
        if font_descriptor is None:
            return "Times-Roman"
        is_bold = False
        try:
            name = font_descriptor.get_font_name()
            if name is not None:
                lower = name.lower()
                is_bold = (
                    "bold" in lower or "black" in lower or "heavy" in lower
                )
        except AttributeError:
            pass
        if font_descriptor.is_fixed_pitch():
            return _stylise("Courier", is_bold, font_descriptor.is_italic())
        if font_descriptor.is_serif():
            base = "Times"
            if is_bold and font_descriptor.is_italic():
                return f"{base}-BoldItalic"
            if is_bold:
                return f"{base}-Bold"
            if font_descriptor.is_italic():
                return f"{base}-Italic"
            return f"{base}-Roman"
        return _stylise("Helvetica", is_bold, font_descriptor.is_italic())

    def _get_last_resort_font(
        self,
        font_descriptor: PDFontDescriptor | None = None,
    ) -> Any | None:
        """Load and cache the bundled last-resort font, if available.

        Mirrors upstream's eager load in the constructor (Java line
        117-133). pypdfbox defers the load so missing fonts don't break
        import. Wave 1376 extends the upstream behaviour: instead of
        always returning ``LiberationSans-Regular``, the descriptor
        flags pick the closest bundled family + weight via
        :func:`liberation_loader.ensure_font`. ``font_descriptor=None``
        still resolves to Sans-Regular (matches upstream).

        Resolution path:

        1. Descriptor-keyed cache check — repeated lookups for the same
           descriptor style are free.
        2. Legacy single-slot cache (``self._last_resort_font``) — kept
           so tests that seed the cache via attribute assignment
           continue to work.
        3. :func:`liberation_loader.ensure_font` -> bundled TTF path.
        4. Feed the path through the active provider's ``scan_fonts``
           (mirrors :meth:`_try_fetch_noto_cjk` plumbing) and look up
           the freshly-indexed FontBox font.
        """
        # 1. Descriptor-keyed cache.
        from pypdfbox.fontbox import liberation_loader

        key = liberation_loader.descriptor_to_key(font_descriptor)
        cached = self._last_resort_by_key.get(key)
        if cached is not None:
            self._last_resort_font = cached
            return cached
        # 2. Legacy single-slot — preserves the pre-1376 test idiom
        # ``impl._last_resort_font = sentinel`` for tests that don't
        # care about per-descriptor dispatch.
        if self._last_resort_font is not None and font_descriptor is None:
            return self._last_resort_font

        path = liberation_loader.ensure_font(font_descriptor)
        if path is None:
            return None
        font = self._load_bundled_path(path)
        if font is None:
            return None
        self._last_resort_by_key[key] = font
        self._last_resort_paths[key] = path
        self._last_resort_font = font
        return font

    def _load_bundled_path(self, path: Any) -> Any | None:
        """Feed *path* through the active provider's ``scan_fonts``.

        Mirrors the plumbing in :meth:`_try_fetch_noto_cjk` so newly
        bundled / fetched fonts surface through the standard provider
        index. Returns the parsed FontBox font, or ``None`` if the
        provider can't ingest the path or no matching name appears in
        the refreshed index.
        """
        provider = self.get_provider()
        scan = getattr(provider, "scan_fonts", None)
        if not callable(scan):
            return None
        try:
            scan([path])
        except OSError as ex:
            _LOG.warning(
                "pypdfbox: scan of bundled font %s failed: %s",
                path,
                ex,
            )
            return None
        # Refresh the local name index so the freshly-scanned font is
        # reachable through the standard lookup path.
        self.set_provider(provider)
        stem = path.stem  # e.g. ``Arimo-Regular``
        info = self._font_info_by_name.get(stem.lower())
        if info is not None:
            font = info.get_font()
            if font is not None:
                return font
        # Some families publish the Regular variant's PostScript name
        # *without* the ``-Regular`` suffix (e.g. Liberation:
        # ``LiberationSans-Regular.ttf`` -> ``LiberationSans``). Strip
        # the suffix and retry.
        if stem.lower().endswith("-regular"):
            short = stem[: -len("-Regular")].lower()
            info = self._font_info_by_name.get(short)
            if info is not None:
                font = info.get_font()
                if font is not None:
                    return font
        # Final defensive fallback: locate the freshly-indexed
        # :class:`FSFontInfo` whose backing path matches ``path`` (the
        # provider may have stored it under an unexpected name). This
        # also keeps the lookup deterministic when the dict iteration
        # order would otherwise pick a different bundled variant.
        for candidate in self._font_info_by_name.values():
            cand_file = getattr(candidate, "file", None)
            if cand_file is not None and Path(str(cand_file)) == path:
                font = candidate.get_font()
                if font is not None:
                    return font
        return None


def _stylise(base: str, is_bold: bool, is_italic: bool) -> str:
    """Append ``-Bold``/``-Oblique``/``-BoldOblique`` to *base* per flags."""
    if is_bold and is_italic:
        return f"{base}-BoldOblique"
    if is_bold:
        return f"{base}-Bold"
    if is_italic:
        return f"{base}-Oblique"
    return base


__all__ = ["FontMapperImpl"]
