from typing import TYPE_CHECKING, cast

from pypdfbox.cos import COSArray, COSDictionary, COSFloat, COSName, COSNumber
from pypdfbox.pdmodel.pd_rectangle import PDRectangle

from .pd_annotation_line import PDAnnotationLine
from .pd_annotation_markup import PDAnnotationMarkup
from .pd_border_effect_dictionary import PDBorderEffectDictionary
from .pd_border_style_dictionary import PDBorderStyleDictionary

if TYPE_CHECKING:
    from pypdfbox.cos import COSBase
    from pypdfbox.pdmodel.pd_document import PDDocument

    from .handlers.pd_appearance_handler import PDAppearanceHandler

_DA: COSName = COSName.get_pdf_name("DA")
_Q: COSName = COSName.get_pdf_name("Q")
_DS: COSName = COSName.get_pdf_name("DS")
_RC: COSName = COSName.get_pdf_name("RC")
_IT: COSName = COSName.get_pdf_name("IT")
_CL: COSName = COSName.get_pdf_name("CL")
_LE: COSName = COSName.get_pdf_name("LE")
_BS: COSName = COSName.get_pdf_name("BS")
_BE: COSName = COSName.get_pdf_name("BE")
_RD: COSName = COSName.get_pdf_name("RD")


class PDAnnotationFreeText(PDAnnotationMarkup):
    """
    FreeText annotation — ``/Subtype /FreeText``. Mirrors
    ``org.apache.pdfbox.pdmodel.interactive.annotation.PDAnnotationFreeText``.

    A free-text annotation displays text directly on the page rather than
    in a popup (PDF 32000-1:2008 §12.5.6.6). Exposes ``/DA``, ``/Q``,
    ``/DS``, ``/RC``, ``/IT``, ``/CL``, ``/LE``, ``/BS``, ``/BE`` and
    ``/RD``. Appearance generation is deferred. ``/BE`` is exposed through
    :class:`PDBorderEffectDictionary`.
    """

    SUB_TYPE: str = "FreeText"

    # ---------- /Q justification constants (Table 174) ----------

    JUSTIFICATION_LEFT: int = 0
    JUSTIFICATION_CENTER: int = 1
    JUSTIFICATION_RIGHT: int = 2

    #: Upstream-shaped ``Q_*`` aliases (mirroring the ``QUADDING_*`` family
    #: on ``PDVariableText``). Acrobat docs and the FreeText spec both refer
    #: to ``Q`` values as "left/center/right justified"; expose them under
    #: that exact name so call-sites that use the spec language compile.
    Q_LEFT_JUSTIFIED: int = 0
    Q_CENTERED: int = 1
    Q_RIGHT_JUSTIFIED: int = 2

    #: ``QUADDING_*`` aliases mirroring ``PDVariableText`` so the constants
    #: used by upstream's ``getQ`` documentation resolve from this class
    #: too. Same numeric values as ``Q_*`` and ``JUSTIFICATION_*``.
    QUADDING_LEFT: int = 0
    QUADDING_CENTERED: int = 1
    QUADDING_RIGHT: int = 2

    # ---------- /IT intent constants (Table 174) ----------

    IT_FREE_TEXT: str = "FreeText"
    IT_FREE_TEXT_PLAIN: str = IT_FREE_TEXT
    IT_FREE_TEXT_CALLOUT: str = "FreeTextCallout"
    IT_FREE_TEXT_TYPE_WRITER: str = "FreeTextTypeWriter"

    def __init__(self, annotation_dict: COSDictionary | None = None) -> None:
        super().__init__(annotation_dict)
        self._custom_appearance_handler: PDAppearanceHandler | None = None
        if annotation_dict is None:
            self._set_subtype(self.SUB_TYPE)

    @staticmethod
    def _numeric_array_prefix(array: COSArray, count: int) -> list[float] | None:
        if array.size() < count:
            return None
        values: list[float] = []
        for index in range(count):
            entry = array.get_object(index)
            if not isinstance(entry, COSNumber):
                return None
            values.append(float(entry.float_value()))
        return values

    # ---------- /DA (default appearance string) ----------

    def get_default_appearance(self) -> str | None:
        return self._dict.get_string(_DA)

    def set_default_appearance(self, default_appearance: str | None) -> None:
        self._dict.set_string(_DA, default_appearance)

    # ---------- /Q (quadding / justification) ----------

    def get_q(self) -> int:
        """Default per spec is ``0`` (left-justified)."""
        return self._dict.get_int(_Q, self.JUSTIFICATION_LEFT)

    def set_q(self, q: int) -> None:
        self._dict.set_int(_Q, int(q))

    # ---------- /DS (default style string) ----------

    def get_default_style_string(self) -> str | None:
        return self._dict.get_string(_DS)

    def set_default_style_string(self, default_style_string: str | None) -> None:
        self._dict.set_string(_DS, default_style_string)

    # ---------- /RC (rich-text contents) ----------

    def get_rich_contents(self) -> str | None:
        return self._dict.get_string(_RC)

    def set_rich_contents(self, rich_contents: str | None) -> None:
        self._dict.set_string(_RC, rich_contents)

    # ---------- /IT (intent) ----------

    def get_intent(self) -> str | None:
        return self._dict.get_name_as_string(_IT)

    def set_intent(self, intent: str | None) -> None:
        if intent is None:
            self._dict.remove_item(_IT)
            return
        self._dict.set_name(_IT, intent)

    def is_free_text_plain(self) -> bool:
        """Return ``True`` when ``/IT`` is ``FreeText`` (the plain text-box
        comment variant). Mirrors ``IT_FREE_TEXT``.
        """
        return self.get_intent() == self.IT_FREE_TEXT

    def is_free_text_callout(self) -> bool:
        """Return ``True`` when ``/IT`` is ``FreeTextCallout``.

        Per the spec, ``/CL`` (callout line) and ``/LE`` (line ending) are
        only meaningful when the intent is ``FreeTextCallout``; this
        predicate is the canonical guard.
        """
        return self.get_intent() == self.IT_FREE_TEXT_CALLOUT

    def is_free_text_type_writer(self) -> bool:
        """Return ``True`` when ``/IT`` is ``FreeTextTypeWriter`` —
        click-to-type / typewriter behaviour.
        """
        return self.get_intent() == self.IT_FREE_TEXT_TYPE_WRITER

    # ---------- /CL (callout line) ----------

    def get_callout_line(self) -> list[float] | None:
        """Return the ``/CL`` callout-line coordinates.

        4 floats ``[x1, y1, x2, y2]`` for a 2-segment knee, or 6 floats
        ``[x1, y1, x2, y2, x3, y3]`` for a 3-segment knee. Returns
        ``None`` when ``/CL`` is absent or malformed.
        """
        value = self._dict.get_dictionary_object(_CL)
        if isinstance(value, COSArray):
            size = value.size()
            if size >= 6:
                return self._numeric_array_prefix(value, 6)
            if size >= 4:
                return self._numeric_array_prefix(value, 4)
        return None

    def set_callout_line(self, coords: list[float] | None) -> None:
        """Set ``/CL``. Accepts 4 or 6 floats; ``None`` clears the entry."""
        if coords is None:
            self._dict.remove_item(_CL)
            return
        arr = COSArray([COSFloat(float(c)) for c in coords])
        self._dict.set_item(_CL, arr)

    def get_callout(self) -> list[float] | None:
        """Return the raw ``/CL`` float array, matching upstream ``getCallout``.

        Unlike :meth:`get_callout_line`, this does not normalize the result
        to the spec's 4- or 6-coordinate shapes. PDFBox delegates to
        ``COSArray.toFloatArray()``, so extra or non-numeric entries are
        preserved by the COS conversion rules.
        """
        value = self._dict.get_dictionary_object(_CL)
        if isinstance(value, COSArray):
            return value.to_float_array()
        return None

    def set_callout(self, callout: list[float] | None) -> None:
        """Upstream-named alias for :meth:`set_callout_line`."""
        self.set_callout_line(callout)

    # ---------- /LE (line ending style) ----------

    def get_line_ending(self) -> str:
        """Default per spec is ``None``.

        Upstream ``getLineEndingStyle`` reads ``/LE`` via
        ``getNameAsString(COSName.LE, "None")``, so a ``COSString`` value is
        decoded too.
        """
        name: str | None = self._dict.get_name_as_string(_LE, PDAnnotationLine.LE_NONE)
        return cast("str", name)

    def set_line_ending(self, le: str | None) -> None:
        """Set ``/LE``; ``None`` clears the explicit entry."""
        self._dict.set_name(_LE, le)

    def get_line_ending_style(self) -> str:
        """Upstream-named alias for :meth:`get_line_ending`."""
        return self.get_line_ending()

    def set_line_ending_style(self, style: str | None) -> None:
        """Upstream-named alias for :meth:`set_line_ending`."""
        self.set_line_ending(style)

    # ---------- /BS (border style dictionary) ----------

    def get_border_style(self) -> PDBorderStyleDictionary | None:
        value = self._dict.get_dictionary_object(_BS)
        if isinstance(value, COSDictionary):
            return PDBorderStyleDictionary(value)
        return None

    def set_border_style(
        self, bs: PDBorderStyleDictionary | COSDictionary | None
    ) -> None:
        if bs is None:
            self._dict.remove_item(_BS)
            return
        self._dict.set_item(
            _BS,
            cast(
                "COSBase | None",
                bs.get_cos_object() if hasattr(bs, "get_cos_object") else bs,
            ),
        )

    # ---------- /BE (border effect dictionary) ----------

    def get_border_effect(self) -> PDBorderEffectDictionary | None:
        """Return the ``/BE`` border-effect dictionary wrapped in
        :class:`PDBorderEffectDictionary`. Mirrors upstream
        ``getBorderEffect()``. Returns ``None`` when ``/BE`` is absent."""
        value = self._dict.get_dictionary_object(_BE)
        if isinstance(value, COSDictionary):
            return PDBorderEffectDictionary(value)
        return None

    def set_border_effect(
        self, be: PDBorderEffectDictionary | COSDictionary | None
    ) -> None:
        """Set ``/BE`` from a :class:`PDBorderEffectDictionary` or a raw
        ``COSDictionary``. Mirrors upstream ``setBorderEffect(PDBorderEffectDictionary)``."""
        if be is None:
            self._dict.remove_item(_BE)
            return
        self._dict.set_item(
            _BE,
            cast(
                "COSBase | None",
                be.get_cos_object() if hasattr(be, "get_cos_object") else be,
            ),
        )

    # ---------- /RD (rectangle differences) ----------

    def get_rectangle_differences(self) -> list[float] | None:
        """Return the 4-element ``[left, top, right, bottom]`` ``/RD``
        differences, or ``None`` when unset."""
        value = self._dict.get_dictionary_object(_RD)
        if isinstance(value, COSArray) and value.size() >= 4:
            return self._numeric_array_prefix(value, 4)
        return None

    def set_rectangle_differences(self, diffs: list[float] | None) -> None:
        if diffs is None:
            self._dict.remove_item(_RD)
            return
        arr = COSArray([COSFloat(float(d)) for d in diffs])
        self._dict.set_item(_RD, arr)

    def get_rect_differences(self) -> list[float]:
        """Upstream-named accessor for ``/RD``.

        PDFBox returns an empty ``float[]`` when ``/RD`` is absent; keep the
        existing ``get_rectangle_differences`` ``None`` default for backward
        compatibility and expose the upstream default here.
        """
        return self.get_rectangle_differences() or []

    # ---------- /RD as PDRectangle (upstream singular accessors) ----------

    def get_rect_difference(self) -> PDRectangle | None:
        """Return the ``/RD`` entry as a :class:`PDRectangle`, or ``None``.

        Mirrors upstream's ``getRectDifference()`` (Java bytecode): when
        ``/RD`` is ANY COSArray it is wrapped in a ``PDRectangle`` with NO
        arity or numeric gate — the constructor itself is tolerant. Upstream
        ``PDRectangle(COSArray)`` runs ``toFloatArray()`` (non-numeric
        members → ``0.0``), pads/truncates to exactly four floats, clamps
        absurd magnitudes at ``±(float)Integer.MAX_VALUE`` (= 2147483648.0,
        ``PDRectangle._INT32_MAX``), then normalizes corners with
        ``min``/``max``. As of wave 1524 ``PDRectangle.from_cos_array`` is
        itself upstream-faithful and behaves identically; this method keeps the
        logic inlined as a documented seam, so a malformed 2-element or
        non-numeric ``/RD`` round-trips byte-for-byte with PDFBox.
        Returns ``None`` only when ``/RD`` is absent or not an array."""
        value = self._dict.get_dictionary_object(_RD)
        if not isinstance(value, COSArray):
            return None
        floats = value.to_float_array()[:4]
        while len(floats) < 4:
            floats.append(0.0)
        clamp = PDRectangle._INT32_MAX
        floats = [
            (clamp if f > 0 else -clamp) if abs(f) > clamp else f
            for f in floats
        ]
        x0, y0, x1, y1 = floats
        return PDRectangle(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

    def set_rect_difference(self, rd: PDRectangle | None) -> None:
        """Set ``/RD`` from a :class:`PDRectangle`.

        Mirrors upstream's ``setRectDifference(PDRectangle rd)``. Passing
        ``None`` clears the entry.
        """
        if rd is None:
            self._dict.remove_item(_RD)
            return
        self._dict.set_item(_RD, rd.to_cos_array())

    def set_rect_differences(
        self, *differences: float | list[float] | None
    ) -> None:
        """Upstream-shaped setter for ``/RD``.

        Accepts either one float for all four sides, four explicit side
        values, an existing ``list[float]`` for Python callers, or ``None`` to
        clear the entry.
        """
        if len(differences) == 1:
            difference = differences[0]
            if difference is None:
                self.set_rectangle_differences(None)
                return
            if isinstance(difference, list):
                self.set_rectangle_differences(difference)
                return
            value = float(difference)
            self.set_rectangle_differences([value, value, value, value])
            return

        if len(differences) == 4:
            values: list[float] = []
            for difference in differences:
                if not isinstance(difference, (int, float)) or isinstance(
                    difference, bool
                ):
                    break
                values.append(float(difference))
            else:
                self.set_rectangle_differences(values)
                return

        raise TypeError("set_rect_differences expects 1 or 4 values")

    # ---------- appearance construction ----------

    def set_custom_appearance_handler(
        self, appearance_handler: PDAppearanceHandler | None
    ) -> None:
        """Set the custom appearance handler used by
        :meth:`construct_appearances`.

        Mirrors upstream ``setCustomAppearanceHandler``
        (``PDAnnotationFreeText.java`` line 292). Pass ``None`` to clear
        the custom handler and restore the default construction path.
        """
        self._custom_appearance_handler = appearance_handler

    def get_custom_appearance_handler(self) -> PDAppearanceHandler | None:
        """Return the custom appearance handler previously set via
        :meth:`set_custom_appearance_handler`, or ``None`` when the default
        construction path is in use. No upstream getter exists (the field is
        private in Java); this is the Pythonic accessor used by tests and
        downstream code that needs to inspect the wired handler.
        """
        return self._custom_appearance_handler

    def construct_appearances(self, document: PDDocument | None = None) -> None:
        """Generate free-text annotation appearances.

        Mirrors upstream ``constructAppearances()`` and
        ``constructAppearances(PDDocument)`` (``PDAnnotationFreeText.java``
        lines 298-314). A custom handler, when configured, is invoked
        exactly as upstream does; otherwise the built-in
        :class:`PDFreeTextAppearanceHandler` generates the ``/AP`` streams.
        """
        if self._custom_appearance_handler is not None:
            self._custom_appearance_handler.generate_appearance_streams()
            return
        from .handlers.pd_free_text_appearance_handler import (
            PDFreeTextAppearanceHandler,
        )

        PDFreeTextAppearanceHandler(self, document).generate_appearance_streams()
        return


__all__ = ["PDAnnotationFreeText"]
