from typing import TYPE_CHECKING
from xml.dom import minidom
from xml.dom.minidom import Document

from pypdfbox.cos import COSBase, COSDictionary, COSName, COSNumber, COSStream, COSString

from .pd_default_appearance_string import PDDefaultAppearanceString
from .pd_terminal_field import PDTerminalField

if TYPE_CHECKING:
    from .pd_acro_form import PDAcroForm
    from .pd_non_terminal_field import PDNonTerminalField

_DA: COSName = COSName.get_pdf_name("DA")
_DS: COSName = COSName.get_pdf_name("DS")
_Q: COSName = COSName.get_pdf_name("Q")
_RV: COSName = COSName.get_pdf_name("RV")
_KIDS: COSName = COSName.get_pdf_name("Kids")


def _require_text_or_none(value: object, method: str) -> str | None:
    if value is None or isinstance(value, str):
        return value
    raise TypeError(f"{method} expected str or None; got {type(value).__name__}")


def _parse_rich_text_dom(raw: str) -> Document:
    """Parse a ``/RV`` XHTML payload to a DOM, hardened against XXE.

    Mirrors the :func:`pypdfbox.util.xml_util.XMLUtil.parse` pattern:
    prefer :mod:`defusedxml.minidom` when on the path (downstream-opt-in;
    not a pypdfbox runtime dep), otherwise fall back to
    :mod:`xml.dom.minidom` with an explicit DOCTYPE guard. Any parse
    error is normalized to :class:`OSError`.
    """
    data = raw.encode("utf-8")
    # Cheap DOCTYPE guard — covers the most common XXE vector regardless
    # of which underlying parser handles the bytes.
    head = data[:2048].lstrip().lower()
    if b"<!doctype" in head:
        raise OSError("DOCTYPE declarations are not allowed in /RV")
    try:
        try:
            from defusedxml import (  # type: ignore[import-untyped]
                minidom as _defused_minidom,
            )

            # pragma: no cover -- defusedxml is an optional hardening
            # path; not in pyproject (the project ships permissive-only,
            # no-new-deps gate) so this branch only fires for downstream
            # users who add defusedxml themselves.
            defused_doc: Document = _defused_minidom.parseString(  # pragma: no cover
                data, forbid_dtd=True, forbid_entities=True
            )
            return defused_doc  # pragma: no cover
        except ImportError:
            return minidom.parseString(data)
    # ``defusedxml`` may surface parser errors as
    # OSError. defusedxml is opt-in (not pinned in pyproject.toml),
    # so this branch is unreachable in the default install.
    except OSError:  # pragma: no cover -- defusedxml not pinned
        raise
    except Exception as exc:
        raise OSError(str(exc)) from exc


class PDVariableText(PDTerminalField):
    """Abstract intermediate for fields with variable text. Mirrors PDFBox
    ``PDVariableText`` lite surface (``/DA``, ``/Q``, ``/DS``, ``/RV``).

    ``get_default_appearance_string`` returns a fully-parsed
    :class:`PDDefaultAppearanceString` (font / size / colour resolved
    against the AcroForm ``/DR``).
    """

    QUADDING_LEFT = 0
    QUADDING_CENTERED = 1
    QUADDING_RIGHT = 2

    def __init__(
        self,
        form: PDAcroForm,
        field: COSDictionary | None = None,
        parent: PDNonTerminalField | None = None,
    ) -> None:
        super().__init__(form, field, parent)

    # ---------- /DA ----------

    def get_default_appearance(self) -> str | None:
        item = self.get_inheritable_attribute(_DA)
        if isinstance(item, COSString):
            return item.get_string()
        return None

    def set_default_appearance(self, da_value: str | None) -> None:
        da_value = _require_text_or_none(da_value, "set_default_appearance")
        self._field.set_string(_DA, da_value)
        if self._field.contains_key(_KIDS):
            for widget in self.get_widgets():
                widget_cos = widget.get_cos_object()
                if widget_cos.contains_key(_DA):
                    widget_cos.set_string(_DA, da_value)

    def get_default_appearance_string(self) -> PDDefaultAppearanceString | None:
        """Return ``/DA`` as a typed :class:`PDDefaultAppearanceString`.

        Mirrors upstream ``PDVariableText.getDefaultAppearanceString`` (lines
        96-106 in PDVariableText.java). The upstream method walks
        ``getInheritableAttribute(COSName.DA)`` to find the ``COSString``
        operand, then constructs a ``PDDefaultAppearanceString(da, dr)``
        using the AcroForm's default resources (``/DR``).

        Returns ``None`` when ``/DA`` is absent across the inheritance
        chain — upstream lets the ``ValueError`` ("required entry")
        bubble out, but pypdfbox prefers an early ``None`` so callers can
        distinguish "no DA configured" from "malformed DA" without
        catching exceptions. Callers that want upstream parity can do
        ``self.get_default_appearance_string()`` and treat ``None`` as
        the upstream error case themselves.
        """
        base = self.get_inheritable_attribute(_DA)
        da: COSString | None = base if isinstance(base, COSString) else None
        if da is None:
            return None
        dr = self.get_acro_form().get_default_resources()
        if dr is None:
            return None
        return PDDefaultAppearanceString(da, dr)

    def has_default_appearance(self) -> bool:
        """Predicate — return ``True`` when ``/DA`` is set on this field's own
        dictionary.

        Pypdfbox-only convenience: does **not** walk the inheritable chain.
        Use :meth:`get_default_appearance` (which falls back through the
        parent + AcroForm chain) to read the effective value.
        """
        return isinstance(self._field.get_dictionary_object(_DA), COSString)

    def clear_default_appearance(self) -> None:
        """Remove this field's local ``/DA`` entry."""
        self._field.remove_item(_DA)

    # ---------- /DS ----------

    def get_default_style_string(self) -> str | None:
        return self._field.get_string(_DS)

    def set_default_style_string(self, value: str | None) -> None:
        value = _require_text_or_none(value, "set_default_style_string")
        self._field.set_string(_DS, value)

    def has_default_style_string(self) -> bool:
        """Predicate — return ``True`` when ``/DS`` is set on this field's own
        dictionary. ``/DS`` is **not** inheritable per the PDF spec, so this
        is equivalent to "the entry is present".
        """
        return isinstance(self._field.get_dictionary_object(_DS), COSString)

    def clear_default_style_string(self) -> None:
        """Remove this field's local ``/DS`` entry."""
        self._field.remove_item(_DS)

    # ---------- /Q ----------

    def get_q(self) -> int:
        """Return the effective ``/Q`` (text quadding/justification).

        Mirrors upstream ``PDVariableText.getQ`` — ``/Q`` is inheritable per
        the PDF spec, so this walks ``self -> parent -> AcroForm``. Defaults
        to :attr:`QUADDING_LEFT` (0) when no ancestor sets it.
        """
        item = self.get_inheritable_attribute(_Q)
        if isinstance(item, COSNumber):
            return item.int_value()
        return 0

    def set_q(self, q: int) -> None:
        self._field.set_int(_Q, q)

    def has_q(self) -> bool:
        """Predicate — return ``True`` when ``/Q`` is set on this field's own
        dictionary.

        Pypdfbox-only convenience: does **not** walk the inheritable chain
        (``/Q`` is inheritable per the PDF spec). Use :meth:`get_q` to read
        the effective value (which falls back to ``QUADDING_LEFT``/``0``).
        Useful for callers that need to distinguish "field has its own /Q"
        from "field inherits /Q (or defaults to left-aligned)".
        """
        return isinstance(self._field.get_dictionary_object(_Q), COSNumber)

    def clear_q(self) -> None:
        """Remove this field's local ``/Q`` entry."""
        self._field.remove_item(_Q)

    # ---------- /RV ----------

    def get_rich_text_value(self) -> str | None:
        return self.get_string_or_stream(self.get_inheritable_attribute(_RV))

    def set_rich_text_value(self, value: str | Document | None) -> None:
        """Set the rich-text ``/RV`` value.

        Accepts either a raw XHTML string (back-compat with the original
        lite-port shape) or an :class:`xml.dom.minidom.Document` — when a
        DOM is supplied it is serialized via :meth:`Document.toxml` with
        ``encoding="utf-8"`` and stored as a ``COSString`` (matching PDF
        spec ISO 32000-1 §12.7.3.4 which mandates XHTML 1.0 for ``/RV``).
        Passing ``None`` removes the entry.
        """
        if isinstance(value, Document):
            # Document.toxml(encoding="utf-8") returns bytes including the
            # XML declaration; decode back to str for COSString storage.
            serialized = value.toxml(encoding="utf-8").decode("utf-8")
            self._field.set_string(_RV, serialized)
            return
        value = _require_text_or_none(value, "set_rich_text_value")
        self._field.set_string(_RV, value)

    def get_rich_text_value_as_dom(self) -> Document | None:
        """Return ``/RV`` parsed as an XHTML DOM, or ``None`` when absent.

        ``/RV`` is stored as XHTML 1.0 per PDF spec ISO 32000-1 §12.7.3.4;
        this accessor parses the stored string via :mod:`xml.dom.minidom`
        (preferring :mod:`defusedxml` when on the path, matching the
        ``XMLUtil.parse`` hardening pattern). DOCTYPE declarations are
        rejected as a guard against XXE.

        Raises :class:`OSError` when the stored payload is not well-formed
        XML — callers that want best-effort parsing should catch that.
        """
        raw = self.get_rich_text_value()
        if raw is None:
            return None
        return _parse_rich_text_dom(raw)

    def set_rich_text_value_from_dom(self, dom: Document | None) -> None:
        """Serialize ``dom`` to XHTML and store as ``/RV``.

        Convenience around :meth:`set_rich_text_value` for callers that
        want the DOM-specific name. ``None`` removes the entry.
        """
        if dom is None:
            self._field.remove_item(_RV)
            return
        self.set_rich_text_value(dom)

    def has_rich_text_value(self) -> bool:
        """Predicate — return ``True`` when ``/RV`` is set on this field's own
        dictionary.

        Pypdfbox-only convenience: does **not** walk the inheritable chain.
        """
        return isinstance(self._field.get_dictionary_object(_RV), (COSString, COSStream))

    def clear_rich_text_value(self) -> None:
        """Remove this field's local ``/RV`` rich-text value."""
        self._field.remove_item(_RV)

    # ---------- /DA + /DS + /RV helper ----------

    def get_string_or_stream(self, base: COSBase | None) -> str | None:
        """Return a text-or-stream payload as a Python ``str``.

        Mirrors upstream ``PDVariableText.getStringOrStream`` (declared
        ``protected final`` in Java; surfaced as a regular method in
        pypdfbox following the project convention for ``protected``
        members — see ``apply_change`` etc.). Some dictionary entries
        (``/V``, ``/DV``, ``/RV``) admit either a ``COSString`` or a
        ``COSStream`` body. ``COSString`` returns its decoded text,
        ``COSStream`` decodes through ``to_text_string`` (matching
        upstream ``COSStream.toTextString``). Returns ``None`` when the
        entry is missing or any other COS type — pypdfbox keeps the
        explicit ``None`` for callers that want to distinguish "no entry"
        from "empty payload" (upstream returns ``""`` in both cases; see
        CHANGES.md).
        """
        if isinstance(base, COSString):
            return base.get_string()
        if isinstance(base, COSStream):
            return base.to_text_string()
        return None

    # Backwards-compatible alias for callers that used the underscore-
    # prefixed name before ``get_string_or_stream`` was promoted to the
    # public surface (Java ``protected final`` parity).
    _get_string_or_stream = get_string_or_stream


__all__ = ["PDDefaultAppearanceString", "PDVariableText"]
