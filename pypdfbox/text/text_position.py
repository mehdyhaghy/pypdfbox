import math
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pypdfbox.pdmodel.font import PDFont


def _create_diacritics() -> dict[int, str]:
    """Build the non-decomposing diacritic remap table.

    Mirrors upstream's private static ``createDiacritics()`` helper
    (``TextPosition.java`` line 125). These code points are visually
    diacritic-like characters that Unicode NFKC normalisation does not
    map to a combining mark — so the text-stripper has to remap them
    explicitly when merging a diacritic onto its base glyph.

    Identical key set to upstream; preserved here so any future
    re-syncs stay diffable.
    """
    return {
        0x0060: "̀",
        0x02CB: "̀",
        0x0027: "́",
        0x02B9: "́",
        0x02CA: "́",
        0x005E: "̂",
        0x02C6: "̂",
        0x007E: "̃",
        0x02C9: "̄",
        0x00B0: "̊",
        0x02BA: "̋",
        0x02C7: "̌",
        0x02C8: "̍",
        0x0022: "̎",
        0x02BB: "̒",
        0x02BC: "̓",
        0x0486: "̓",
        0x055A: "̓",
        0x02BD: "̔",
        0x0485: "̔",
        0x0559: "̔",
        0x02D4: "̝",
        0x02D5: "̞",
        0x02D6: "̟",
        0x02D7: "̠",
        0x02B2: "̡",
        0x02CC: "̩",
        0x02B7: "̫",
        0x02CD: "̱",
        0x005F: "̲",
        0x204E: "͙",
    }


_DIACRITICS: dict[int, str] = _create_diacritics()

# ``TextPosition.is_diacritic`` per character (Unicode categories are fixed).
_IS_DIACRITIC: dict[str, bool] = {}


@dataclass
class TextPosition:
    """One decoded glyph (or a hand-built run) with its origin in user space.

    Mirrors the conceptual shape of ``org.apache.pdfbox.text.TextPosition``
    in lite form. Upstream's ``TextPosition`` carries glyph-level
    displacement vectors, font metrics, transformation matrices, and
    Unicode mapping state; this lite port keeps just enough to support
    single-column text extraction:

    - ``text``       — the decoded characters as Python ``str``
    - ``x`` / ``y``  — text origin in user space (post-Tm, pre-Trm scaling)
    - ``font_size``  — current font size as set by ``Tf``
    - ``font_name``  — resource name from ``Tf`` (e.g. ``"F0"``), or
                       ``None`` if no font was active when the text was
                       emitted. This remains the resource alias for
                       compatibility with earlier pypdfbox builds.
    - ``font``       — resolved ``PDFont`` wrapper, when page resources
                       and the current font APIs can provide one.
    - ``resolved_font_name`` — the font dictionary's ``/BaseFont`` name
                       (typically the PostScript name), when available.
    - ``width`` / ``width_of_space`` — user-space width metadata used as
                       the foundation for later glyph-aware extraction.
    - ``dir``        — text direction in degrees (0/90/180/270), default 0.
    - ``rotation``   — page rotation in degrees (0/90/180/270), default 0.
    - ``page_width`` / ``page_height`` — page extents in user space; used
                       by upstream's directional accessors when text is
                       rendered on a rotated page.
    - ``text_matrix``— optional 6-element text matrix snapshot.
    - ``font_size_in_pt`` — explicit font size in points, when known
                       (matches upstream ``getFontSizeInPt()``); falls
                       back to :attr:`font_size` when unset.

    Glyph metrics, character codes, and full text-state matrices are
    intentionally simplified (see ``CHANGES.md`` for the deferred surface).
    """

    text: str
    x: float
    y: float
    font_size: float
    font_name: str | None = None
    font: PDFont | None = None
    resolved_font_name: str | None = None
    width: float = 0.0
    width_of_space: float = 0.0
    char_spacing: float = 0.0
    word_spacing: float = 0.0
    dir: float = 0.0
    rotation: float = 0.0
    page_width: float = 0.0
    page_height: float = 0.0
    text_matrix: list[float] | None = None
    font_size_in_pt: float | None = None
    # Device-space glyph height of the run (upstream ``maxHeight`` — the
    # font bounding box / cap height scaled to device space, NOT the full
    # font size). ``0.0`` means "unknown": the height accessors then fall
    # back to :attr:`font_size`, preserving the prior lite behaviour for
    # synthetic TextPositions constructed without a real font. The stripper
    # threads the true value (via ``_compute_font_height``) so the
    # line-grouping vertical-overlap test matches Apache PDFBox.
    height: float = 0.0
    # Real per-glyph advances (user space) for the glyphs in this run, when
    # the lite stripper could thread them from the font's /Widths. ``None``
    # when only the run-level average width is known (malformed font, or a
    # subdivided sub-run). Mirrors upstream's per-glyph displacement array;
    # consumed by :meth:`get_individual_widths` and the by-area splitter.
    individual_widths: list[float] | None = None
    # True when this run was emitted while an ``/ActualText`` span was open.
    # Lite plumbing (upstream keeps the equivalent ``actualText`` state on
    # the stripper itself): upstream ``PDFTextStripper.processTextPosition``
    # bypasses the duplicate-overlapping-text filter for such glyphs — they
    # are always shown and never recorded in ``characterListMapping`` — and
    # the lite dedup pass needs the span membership on the position because
    # it runs after the page walk.
    in_actual_text_span: bool = False
    # Device-space glyph geometry as upstream's ``TextPosition`` holds it:
    # the translation of the (cropbox-adjusted) text rendering matrix and the
    # ``endX`` / ``endY`` end point. Upstream derives ``getX`` / ``getY`` /
    # ``getWidth`` and their ``DirAdj`` variants from these four values; the
    # stripper's line, word and sort logic reads them through the same
    # formulas. ``None`` for positions built without them (e.g. by hand),
    # in which case :attr:`x` / :attr:`y` / :attr:`width` stand in.
    device_x: float | None = None
    device_y: float | None = None
    device_end_x: float | None = None
    device_end_y: float | None = None
    # The ``Tf`` font size (upstream ``getFontSize``), as opposed to
    # :attr:`font_size`, which carries the matrix-scaled size.
    tf_font_size: float | None = None
    # Upstream ``fromActualText`` (PDFBOX-6281): True only for the span's
    # first glyph, the one whose unicode was replaced by the ``/ActualText``
    # string. The stripper then takes that text as is: no visual reordering
    # in ``normalizeAdd`` and no ``normalizeWord`` for a word it starts.
    from_actual_text: bool = False

    if TYPE_CHECKING:
        # Attached lazily by the stripper on hot paths; not dataclass fields
        # at runtime (declared here for the type checker only).
        _run_id: int = field(init=False)
        _java_geometry: tuple[float, ...] = field(init=False)

    # ------------------------------------------------------------------
    # Decoded text
    # ------------------------------------------------------------------

    def get_unicode(self) -> str:
        """Upstream calls the decoded characters ``unicode``; we expose the
        same accessor name on top of the dataclass for API familiarity."""
        return self.text

    def set_unicode(self, value: str) -> None:
        """Replace the decoded characters.

        Mirrors upstream's package-private ``setUnicode``: used when the
        caller has post-processed the decoded text (e.g. NFKC
        normalisation, glyph-list remapping) and wants the corrected
        string visible through subsequent :meth:`get_unicode` calls.
        """
        self.text = value

    def get_character(self) -> str:
        """Upstream alias for the decoded characters.

        ``TextPosition.getCharacter()`` predates the rename to
        ``getUnicode()`` and is still part of the public surface.
        """
        return self.text

    def get_visible_text(self) -> str:
        """Visible decoded text. Lite alias for :meth:`get_unicode`."""
        return self.get_unicode()

    def get_character_codes(self) -> list[int]:
        """Internal PDF character codes for the glyphs in this run.

        Upstream returns the ``int[]`` captured at decode time. The lite
        port doesn't track raw character codes (decoding goes straight
        from byte stream to Unicode via ``/ToUnicode`` / ``/Differences``)
        so we approximate with the Unicode code points of the decoded
        text. Callers that depend on the *original* PDF code values
        should treat this as best-effort — see ``CHANGES.md``.
        """
        return [ord(ch) for ch in self.text]

    def is_from_actual_text(self) -> bool:
        """Whether this position's unicode was replaced by an
        ``/ActualText`` string. Mirrors upstream ``isFromActualText``
        (PDFBOX-6281)."""
        return self.from_actual_text

    def set_from_actual_text(self, from_actual_text: bool) -> None:
        """Mark this position as carrying ``/ActualText``. Mirrors upstream
        ``setFromActualText`` (PDFBOX-6281)."""
        self.from_actual_text = from_actual_text

    def get_visually_ordered_unicode(self) -> str:
        """Same as :meth:`get_unicode` but reversed when the run contains
        right-to-left text.

        Mirrors upstream's ``getVisuallyOrderedUnicode``: PDF Arabic and
        Hebrew runs are emitted in logical order (the order a typist
        enters them); some downstream consumers want them in visual order
        (the order they appear left-to-right on the rendered page). When
        any code point in the run has bidirectional class ``R`` (Hebrew /
        general RTL) or ``AL`` (Arabic letters) we return the string
        reversed; otherwise we return it unchanged. A single-codepoint
        string is returned as-is even if RTL — there's nothing to
        reorder.
        """
        text = self.text
        if len(text) <= 1:
            return text
        for ch in text:
            if unicodedata.bidirectional(ch) in ("R", "AL"):
                return text[::-1]
        return text

    # ------------------------------------------------------------------
    # Coordinates
    # ------------------------------------------------------------------

    def get_x(self) -> float:
        return self.x

    def get_y(self) -> float:
        return self.y

    def get_end_x(self) -> float:
        """X coordinate of the run's right edge."""
        return self.x + self.width

    def get_end_y(self) -> float:
        """Y coordinate of the run's top edge (cap-height approximation)."""
        return self.y + self.font_size * 0.7

    # ------------------------------------------------------------------
    # Font / scale
    # ------------------------------------------------------------------

    def get_font_size(self) -> float:
        return self.font_size

    def get_font_size_in_pt(self) -> float:
        """Font size in typographic points.

        Upstream's ``getFontSizeInPt()`` returns the rendered size after
        the current transformation matrix has been applied. In lite mode
        we don't track CTM, so we fall back to the explicit
        :attr:`font_size_in_pt` if set, otherwise to the unscaled
        :attr:`font_size`.
        """
        if self.font_size_in_pt is not None:
            return self.font_size_in_pt
        return self.font_size

    def get_font_name(self) -> str | None:
        return self.font_name

    def get_font(self) -> PDFont | None:
        return self.font

    def get_resolved_font_name(self) -> str | None:
        return self.resolved_font_name

    def get_width(self) -> float:
        return self.width

    def get_width_of_space(self) -> float:
        return self.width_of_space

    def get_x_scale(self) -> float:
        """Horizontal scale derived from the text matrix; defaults to 1.0.

        PDFBox delegates to ``Matrix.getScalingFactorX()``, which is the
        magnitude of the transformed X basis vector. Reading only the
        raw ``a`` slot would report ``0`` for 90-degree rotated text even
        though the glyph scale is still non-zero.
        """
        if self.text_matrix is not None and len(self.text_matrix) >= 2:
            a = float(self.text_matrix[0])
            b = float(self.text_matrix[1])
            return math.hypot(a, b)
        return 1.0

    def get_y_scale(self) -> float:
        """Vertical scale derived from the text matrix; defaults to 1.0."""
        if self.text_matrix is not None and len(self.text_matrix) >= 4:
            c = float(self.text_matrix[2])
            d = float(self.text_matrix[3])
            return math.hypot(c, d)
        return 1.0

    # ------------------------------------------------------------------
    # Direction / rotation
    # ------------------------------------------------------------------

    def get_dir(self) -> float:
        """Text direction in degrees (0/90/180/270)."""
        return self.dir

    def get_rotation(self) -> float:
        """Page rotation in degrees (0/90/180/270)."""
        return self.rotation

    def get_page_width(self) -> float:
        """Page width in user-space units."""
        return self.page_width

    def get_page_height(self) -> float:
        """Page height in user-space units."""
        return self.page_height

    def get_x_rot(self, rotation: float) -> float:
        """Return the X starting coordinate adjusted by ``rotation``.

        Mirrors upstream's private ``getXRot(float)`` helper
        (``TextPosition.java`` line 293). Only 0 / 90 / 180 / 270 are
        supported by upstream — any other angle returns ``0`` to match.

        In the lite port we don't carry a full ``Matrix``; we use
        ``self.x`` / ``self.y`` as the translate components (the values a
        ``Tm`` operator would store in slots 4/5 of the text matrix) so
        the helper can be exercised in isolation.
        """
        if rotation == 0.0:
            return self.x
        if rotation == 90.0:
            return self.y
        if rotation == 180.0:
            return self.page_width - self.x
        if rotation == 270.0:
            return self.page_height - self.y
        return 0.0

    # Underscored private alias retained for callers that adopted the
    # wave-1260 spelling. Both names dispatch to the same body.
    _get_x_rot = get_x_rot

    def get_y_lower_left_rot(self, rotation: float) -> float:
        """Return the Y position with origin in the lower-left,
        adjusted by ``rotation``.

        Mirrors upstream's private ``getYLowerLeftRot(float)`` helper
        (``TextPosition.java`` line 356). Returns ``0`` for unsupported
        angles to match upstream behavior.
        """
        if rotation == 0.0:
            return self.y
        if rotation == 90.0:
            return self.page_width - self.x
        if rotation == 180.0:
            return self.page_height - self.y
        if rotation == 270.0:
            return self.x
        return 0.0

    _get_y_lower_left_rot = get_y_lower_left_rot

    def get_width_rot(self, rotation: float) -> float:
        """Return the run width along the axis implied by ``rotation``.

        Mirrors upstream's private ``getWidthRot(float)`` helper
        (``TextPosition.java`` line 426). Upstream computes
        ``|endX - tx|`` for 0/180 and ``|endY - ty|`` for 90/270 — in
        the lite port the run is anchored at ``(self.x, self.y)`` and
        :attr:`width` already represents the magnitude along the
        text-direction axis, so the helper returns ``self.width``
        regardless of axis.
        """
        # Mirrors upstream's branch on rotation; the lite port's width
        # is already direction-agnostic so both axes resolve the same.
        if rotation in (90.0, 270.0):
            return self.width
        return self.width

    _get_width_rot = get_width_rot

    def get_x_dir_adj(self) -> float:
        """Direction-adjusted X.

        Upstream rotates the run's origin into a non-rotated frame so
        that downstream sorting can treat all pages as if they were
        portrait. We apply the same rotation about the page rectangle
        when :attr:`dir` is non-zero, otherwise return :attr:`x`.
        """
        d = self.dir % 360.0
        if d == 0.0:
            return self.x
        if d == 90.0:
            return self.y
        if d == 180.0:
            return self.page_width - self.x
        if d == 270.0:
            return self.page_height - self.y
        # Generic fallback: rotate about page center.
        rad = math.radians(d)
        return self.x * math.cos(rad) + self.y * math.sin(rad)

    # Upstream PDFBox spells this ``getXDirAdj``; expose a snake_case
    # alias matching the upstream name for porting parity.
    def get_x_directional_adj(self) -> float:
        """Alias for :meth:`get_x_dir_adj`."""
        return self.get_x_dir_adj()

    def get_y_dir_adj(self) -> float:
        """Direction-adjusted Y.

        See :meth:`get_x_dir_adj`. Upstream returns a Y measured from the
        rotated frame's top edge.
        """
        d = self.dir % 360.0
        if d == 0.0:
            return self.y
        if d == 90.0:
            return self.page_width - self.x
        if d == 180.0:
            return self.page_height - self.y
        if d == 270.0:
            return self.x
        rad = math.radians(d)
        return -self.x * math.sin(rad) + self.y * math.cos(rad)

    def get_y_directional_adj(self) -> float:
        """Alias for :meth:`get_y_dir_adj`."""
        return self.get_y_dir_adj()

    def get_width_dir_adj(self) -> float:
        """Direction-adjusted run width."""
        return self.width

    def get_height(self) -> float:
        """Maximum height of all characters in this run.

        Upstream tracks ``maxHeight`` separately from the font size — it is
        the font bounding box (or cap height) scaled to device space, which
        is typically ~0.5–0.7× the font size. When the stripper threaded a
        real height (:attr:`height` non-zero) it is returned verbatim;
        otherwise we fall back to ``font_size`` for synthetic positions
        built without a font. See ``CHANGES.md``.
        """
        return self.height if self.height else self.font_size

    def get_height_dir(self) -> float:
        """Directional height. Returns the threaded :attr:`height` when
        known, else ``font_size`` (the lite fallback)."""
        return self.height if self.height else self.font_size

    # ------------------------------------------------------------------
    # Geometry
    # ------------------------------------------------------------------

    def contains(self, other: TextPosition) -> bool:
        """Return True if ``self`` and ``other`` horizontally overlap.

        Mirrors upstream's overlap check used in
        ``suppressDuplicateOverlappingText`` — two runs overlap when one
        starts before the other ends along the X axis on the same line.
        """
        if other is None:
            return False
        # Different baselines never overlap in the lite model.
        if abs(self.y - other.y) > 0.5 * max(self.font_size, other.font_size, 1.0):
            return False
        a_start = self.x
        a_end = self.x + self.width
        b_start = other.x
        b_end = other.x + other.width
        return not (a_end <= b_start or b_end <= a_start)

    def completely_contains(self, other: TextPosition) -> bool:
        """Return True when ``other``'s bounding box fits entirely inside
        ``self``'s bounding box.

        Mirrors upstream's ``completelyContains``: a strict containment
        check used by glyph-collision detection (the laxer
        :meth:`contains` allows fractional X overlap). The bounding box
        is ``(x, y) -> (x + width, y + height)`` in user space, where
        ``height`` is :meth:`get_height_dir`. ``None`` is never
        contained.
        """
        if other is None:
            return False
        this_left = self.x
        this_right = self.x + self.width
        other_left = other.x
        other_right = other.x + other.width
        if this_left > other_left or other_right > this_right:
            return False
        this_top = self.y
        this_bottom = self.y + self.get_height_dir()
        other_top = other.y
        other_bottom = other.y + other.get_height_dir()
        return not (this_top > other_top or other_bottom > this_bottom)

    # ------------------------------------------------------------------
    # Per-character widths
    # ------------------------------------------------------------------

    def get_individual_widths(self) -> list[float]:
        """Per-character widths.

        Returns the real per-glyph advances threaded from the font's
        ``/Widths`` (:attr:`individual_widths`) when available — mirroring
        upstream's one-displacement-per-glyph array. Falls back to evenly
        distributing :attr:`width` across the decoded characters when only
        the run-level width is known (malformed font / subdivided sub-run).
        Returns an empty list when there is no text.
        """
        if self.individual_widths is not None:
            return list(self.individual_widths)
        n = len(self.text)
        if n == 0:
            return []
        per_char = self.width / n
        return [per_char] * n

    # ------------------------------------------------------------------
    # Diacritic handling
    # ------------------------------------------------------------------

    def contains_diacritic(self) -> bool:
        """True when the text starts with a Unicode combining mark."""
        if not self.text:
            return False
        return unicodedata.combining(self.text[0]) != 0

    def is_diacritic(self) -> bool:
        """True when the text is a single diacritic character.

        Mirrors upstream's public ``isDiacritic`` (``TextPosition.java``
        line 808). Upstream requires the decoded text to be exactly one
        character, excludes U+30FC (the Katakana-Hiragana prolonged sound
        mark — PDFBOX-3833, which is not a real combining diacritic), and
        then classifies by Java's ``Character.getType``: a diacritic is a
        ``NON_SPACING_MARK`` (Unicode ``Mn``), ``MODIFIER_SYMBOL``
        (``Sk``), or ``MODIFIER_LETTER`` (``Lm``).

        The previous lite implementation used
        ``unicodedata.combining(c) != 0`` over every character, which
        diverged from upstream both ways: it missed the modifier
        symbols/letters (``Sk``/``Lm``, e.g. U+02C6 ``ˆ``, U+0060 grave
        accent, U+00B0 ``°``) that drive the ``DIACRITICS`` remap table because
        their combining class is 0, and it accepted multi-character runs
        and combining *spacing* marks (``Mc``) that upstream rejects.
        """
        text = self.text
        if len(text) != 1:
            return False
        result = _IS_DIACRITIC.get(text)
        if result is None:
            # PDFBOX-3833: U+30FC (ー) is a prolonged sound mark, not a
            # real combining diacritic; treating it as one mis-merges it
            # onto an overlapping neighbour.
            result = text != "ー" and unicodedata.category(text) in ("Mn", "Sk", "Lm")
            _IS_DIACRITIC[text] = result
        return result

    def merge_diacritic(
        self,
        diacritic: TextPosition,
        normalizer: Callable[[str], str] | None = None,
    ) -> None:
        """Merge a diacritic ``TextPosition`` into ``self``.

        Mirrors upstream behavior of attaching a combining mark to the
        preceding base glyph. Mutates ``self`` by appending the
        diacritic's decoded text and extending the run width.

        ``normalizer`` is invoked with the concatenated text and may
        return a normalized form (e.g. ``unicodedata.normalize("NFC",
        text)``). When ``None`` we leave the concatenation as-is to
        preserve the decomposed sequence — matching upstream's
        ``GlyphList`` parameterization, which is opt-in.
        """
        merged = self.text + diacritic.text
        if normalizer is not None:
            merged = normalizer(merged)
        self.text = merged
        self.width = self.width + diacritic.width

    def insert_diacritic(self, i: int, diacritic: TextPosition) -> None:
        """Insert ``diacritic`` after the character at index ``i``.

        Mirrors upstream's private ``insertDiacritic(int, TextPosition)``
        helper (``TextPosition.java`` line 753). Upstream maintains
        per-glyph widths in a parallel array and inserts the diacritic
        with width ``0`` immediately after the base glyph; the lite port
        doesn't track per-glyph widths but exposes the same hook so
        ported callers (e.g. ``PDFTextStripper.handleDiacritic``) keep
        the same call shape.

        The inserted character is run through :meth:`combine_diacritic`
        first so non-combining presentation forms are mapped to their
        combining counterparts before being attached.
        """
        if i < 0:
            i = 0
        if i > len(self.text):
            i = len(self.text)
        combined = self.combine_diacritic(diacritic.text)
        # Unicode combining diacritics always go after the base
        # character, regardless of logical / presentation order.
        self.text = self.text[: i + 1] + combined + self.text[i + 1 :]

    # Underscored alias kept for callers that adopted the wave-1260
    # spelling. Both names dispatch to the same body.
    _insert_diacritic = insert_diacritic

    @staticmethod
    def combine_diacritic(s: str) -> str:
        """Map a diacritic character to its combining form.

        Mirrors upstream's private ``combineDiacritic(String)`` helper
        (``TextPosition.java`` line 793). When the first code point is
        listed in the non-decomposing remap table we substitute the
        combining counterpart directly; otherwise we fall back to NFKC
        normalisation and strip any leading/trailing whitespace, exactly
        as upstream's ``Normalizer.normalize(str, NFKC).trim()`` does.
        """
        if not s:
            return s
        cp = ord(s[0])
        if cp in _DIACRITICS:
            return _DIACRITICS[cp]
        return unicodedata.normalize("NFKC", s).strip()

    # Underscored alias preserved for prior wave callers.
    _combine_diacritic = combine_diacritic

    @staticmethod
    def create_diacritics() -> dict[int, str]:
        """Return the non-decomposing diacritic remap table.

        Mirrors upstream's private static ``createDiacritics()`` factory
        (``TextPosition.java`` line 125). Returns a fresh copy of the
        same set of code-point → combining-mark mappings used for
        ``combine_diacritic``; callers may mutate the returned dict
        without affecting the module-level cache.
        """
        return dict(_DIACRITICS)

    # ------------------------------------------------------------------
    # Matrix
    # ------------------------------------------------------------------

    def get_text_matrix(self) -> list[float] | None:
        """Return the stored 6-element text matrix, if any."""
        return self.text_matrix

    # ------------------------------------------------------------------
    # Value-based equality (upstream parity)
    # ------------------------------------------------------------------

    # Subset of fields used by upstream ``TextPosition.equals`` /
    # ``hashCode``. Per the PDFBOX-4701 comment in upstream, the decoded
    # ``unicode`` text is intentionally excluded — it is mutated in
    # place by ``mergeDiacritic`` and would otherwise break the
    # equals/hash contract for keys already inserted into a ``HashSet``.
    _EQ_FIELDS: tuple[str, ...] = (
        "x",
        "y",
        "width",
        "font_size",
        "font_size_in_pt",
        "page_width",
        "page_height",
        "rotation",
        "width_of_space",
        "font_name",
        "resolved_font_name",
        "font",
    )

    def equals(self, other: object) -> bool:
        """Value-based equality on the upstream-stable subset of fields.

        Mirrors ``org.apache.pdfbox.text.TextPosition.equals`` (and its
        explicit comment ``do not compare mutable fields (PDFBOX-4701)``).
        Returns ``True`` only when ``other`` is also a
        :class:`TextPosition` and every field listed in
        :attr:`_EQ_FIELDS` is equal — the decoded :attr:`text` is
        deliberately excluded so post-construction mutation (e.g. via
        :meth:`merge_diacritic`) does not change a position's identity
        in a hashed container.

        The dataclass-generated ``__eq__`` remains in place for plain
        ``==`` comparisons (it compares *all* fields, including the
        decoded text) — :meth:`equals` is the upstream-parity entry
        point for callers porting Java code that depends on the
        narrower contract.
        """
        if other is self:
            return True
        if not isinstance(other, TextPosition):
            return False
        for name in self._EQ_FIELDS:
            if getattr(self, name) != getattr(other, name):
                return False
        # Element-wise compare of the optional text matrix list.
        return self.text_matrix == other.text_matrix

    def __hash__(self) -> int:
        """Hash on the same upstream-stable subset used by :meth:`equals`.

        The dataclass decorator would otherwise leave ``__hash__`` as
        ``None`` (because we keep ``eq=True`` for the all-field
        comparison), making :class:`TextPosition` unhashable. We restore
        hashability by producing a tuple-hash over the immutable subset
        — sufficient for use as a dict key or set member while
        preserving the PDFBOX-4701 invariant that mutating decoded text
        doesn't move a position in a hashed container.
        """
        tm = tuple(self.text_matrix) if self.text_matrix is not None else None
        return hash(
            (
                self.x,
                self.y,
                self.width,
                self.font_size,
                self.font_size_in_pt,
                self.page_width,
                self.page_height,
                self.rotation,
                self.width_of_space,
                self.font_name,
                self.resolved_font_name,
                id(self.font) if self.font is not None else 0,
                tm,
            )
        )

    def hash_code(self) -> int:
        """Return ``hash(self)``.

        Mirrors upstream's ``hashCode()`` (``TextPosition.java`` line 972).
        Python uses :py:meth:`__hash__` for the same role; this method
        is the explicit upstream-named entry point for ported code that
        calls ``textPosition.hashCode()``.
        """
        return self.__hash__()

    # ------------------------------------------------------------------
    # String representation
    # ------------------------------------------------------------------

    def to_string(self) -> str:
        """Return the human-readable form of this position.

        Mirrors upstream's ``toString()`` (``TextPosition.java`` line 840),
        which returns the decoded characters. Python prefers
        :py:meth:`__str__`; this method is exposed so direct ports of
        Java callers continue to read naturally.
        """
        return self.get_unicode()

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.text


__all__ = ["TextPosition"]
