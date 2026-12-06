import logging
from typing import TYPE_CHECKING, cast

from pypdfbox.cos import COSBase, COSDictionary, COSName

from ..digitalsignature import PDSeedValue, PDSignature, PDSignatureLock
from .pd_terminal_field import PDTerminalField

if TYPE_CHECKING:
    from .pd_acro_form import PDAcroForm
    from .pd_non_terminal_field import PDNonTerminalField

_LOG = logging.getLogger(__name__)

_FT_KEY: COSName = COSName.get_pdf_name("FT")
_V: COSName = COSName.get_pdf_name("V")
_DV: COSName = COSName.get_pdf_name("DV")
_SV: COSName = COSName.get_pdf_name("SV")
_LOCK: COSName = COSName.get_pdf_name("Lock")


class PDSignatureField(PDTerminalField):
    """``/FT /Sig`` signature field. Mirrors PDFBox ``PDSignatureField`` lite
    surface.

    Deferred upstream behavior: none on the core field dictionary surface;
    actual signing remains in the digital-signature module.
    """

    FT = "Sig"
    #: ``/FT`` value identifying a signature field. Public alias of :attr:`FT`
    #: mirroring upstream's ``COSName.SIG`` constant — useful for callers
    #: that compare ``get_field_type()`` against a stable symbol instead of
    #: a literal ``"Sig"`` string.
    FT_SIG = "Sig"

    def __init__(
        self,
        form: PDAcroForm,
        field: COSDictionary | None = None,
        parent: PDNonTerminalField | None = None,
    ) -> None:
        new_field = field is None
        if field is None:
            field = COSDictionary()
            field.set_name(_FT_KEY, self.FT)
        super().__init__(form, field, parent)
        if new_field:
            self.set_partial_name(self.generate_partial_name())
            widget = self.get_widgets()[0]
            widget.set_printed(True)
            widget.set_locked(True)

    def is_signature_type(self) -> bool:
        """Predicate — return ``True`` when ``/FT`` resolves to ``"Sig"``.

        Pypdfbox-only convenience: walks the inheritable-attribute chain (so
        a child whose ``/FT`` is inherited from a non-terminal parent is
        classified by the effective type), then compares against the
        :attr:`FT_SIG` constant. Useful when callers reach a
        :class:`PDSignatureField` instance via raw COS traversal and want
        to confirm the dictionary really represents a signature field
        rather than relying on the wrapper class alone.
        """
        return self.get_field_type() == self.FT_SIG

    def generate_partial_name(self) -> str:
        """Generate a unique ``Signature<N>`` partial name for this field.

        Mirrors upstream ``PDSignatureField.generatePartialName`` (private in
        Java, exposed here without the ``_`` prefix so parity tooling can
        match it by name). Walks the AcroForm field tree, collects existing
        ``PDSignatureField`` partial names, and returns the lowest unused
        ``Signature<N>`` slot.
        """
        field_name = "Signature"
        sig_names = {
            field.get_partial_name()
            for field in self.get_acro_form().get_field_tree()
            if isinstance(field, PDSignatureField)
        }
        index = 1
        while f"{field_name}{index}" in sig_names:
            index += 1
        return f"{field_name}{index}"

    # ---------- /V ----------

    def get_signature(self) -> PDSignature | None:
        item = self._field.get_dictionary_object(_V)
        if isinstance(item, COSDictionary):
            return PDSignature(item)
        return None

    def get_value(self) -> PDSignature | None:
        return self.get_signature()

    def has_signature(self) -> bool:
        """Predicate — return ``True`` when ``/V`` is set on this field's own
        dictionary.

        Pypdfbox-only convenience: distinguishes "field carries a signed
        ``/V`` dictionary" from "no ``/V`` entry". Cheaper than calling
        :meth:`get_signature` and comparing against ``None`` since it skips
        the wrapper construction.
        """
        return isinstance(self._field.get_dictionary_object(_V), COSDictionary)

    def clear_signature(self) -> None:
        """Remove this signature field's local ``/V`` signature dictionary."""
        self._field.remove_item(_V)

    def set_value(  # type: ignore[override]
        self,
        value: PDSignature | COSDictionary | str | None,
        regenerate_appearance: bool = False,
    ) -> None:
        """Set the field's ``/V`` value.

        Mirrors upstream's overloads:
        - ``setValue(PDSignature)`` — typed signature dictionary.
        - ``setValue(String)`` — explicitly unsupported upstream
          (``UnsupportedOperationException``); we raise ``NotImplementedError``
          to preserve the upstream contract.

        ``None`` removes ``/V`` (extension over upstream — symmetric with the
        rest of the form-field API in this port).
        """
        if isinstance(value, str):
            raise NotImplementedError(
                "Signature fields cannot be set with a string value — "
                "use a PDSignature instance"
            )
        if value is None:
            self._field.remove_item(_V)
        else:
            self._field.set_item(
                _V,
                cast(
                    "COSBase | None",
                    value.get_cos_object() if hasattr(value, "get_cos_object") else value,
                ),
            )
        # Mirror upstream PDSignatureField.setValue(PDSignature): notify the
        # field tree that the value changed so any visibility-driven cache
        # (appearance regeneration etc.) gets a chance to react.
        self.apply_change()
        if regenerate_appearance:
            from .pd_appearance_generator import PDAppearanceGenerator

            PDAppearanceGenerator().generate(self)

    # ---------- /DV ----------

    def get_default_value(self) -> PDSignature | None:
        item = self._field.get_dictionary_object(_DV)
        if isinstance(item, COSDictionary):
            return PDSignature(item)
        return None

    def get_default_signature(self) -> PDSignature | None:
        """Typed alias for :meth:`get_default_value`.

        Mirrors the :meth:`get_signature` / :meth:`get_value` pair on the
        ``/V`` side: callers that want a self-documenting accessor for
        ``/DV`` can use this name without unwrapping the abstract value
        getter. Returns ``None`` when ``/DV`` is absent or not a
        :class:`COSDictionary`.
        """
        return self.get_default_value()

    def set_default_value(
        self, value: PDSignature | COSDictionary | None
    ) -> None:
        """Mirrors upstream ``PDSignatureField.setDefaultValue(PDSignature)``."""
        if value is None:
            self._field.remove_item(_DV)
        else:
            self._field.set_item(
                _DV,
                cast(
                    "COSBase | None",
                    value.get_cos_object() if hasattr(value, "get_cos_object") else value,
                ),
            )

    def has_default_value(self) -> bool:
        """Predicate — return ``True`` when ``/DV`` is set on this field's own
        dictionary.

        Pypdfbox-only convenience mirroring :meth:`PDTextField.has_default_value`:
        does not walk the inheritable chain.
        """
        return isinstance(self._field.get_dictionary_object(_DV), COSDictionary)

    def clear_default_value(self) -> None:
        """Remove this signature field's local ``/DV`` signature dictionary."""
        self._field.remove_item(_DV)

    # ---------- appearance regeneration ----------

    def regenerate_appearance(self) -> None:
        """Rebuild each widget's ``/AP /N`` from the field's signature
        ``/V``. Convenience wrapper around the appearance generator —
        callers that mutate the underlying ``PDSignature`` after
        :meth:`set_value` can invoke this to refresh the widget visual
        without rewriting ``/V``.
        """
        from .pd_appearance_generator import PDAppearanceGenerator

        PDAppearanceGenerator().generate(self)

    def construct_appearances(self) -> None:
        """No-op for visible signature appearance generation.

        Mirrors upstream ``PDSignatureField.constructAppearances``: PDFBox
        intentionally does not synthesize visible signature appearances
        (PDFBOX-3524); callers must provide/update those manually. When the
        first widget *is* visible (non-zero rectangle and neither hidden
        nor no-view), upstream emits a warning so the caller knows the
        appearance has not been refreshed — this lite port mirrors the
        same warning via :mod:`logging`.
        """
        widgets = self.get_widgets()
        if not widgets:
            return
        widget = widgets[0]
        if widget is None:
            return
        rectangle = widget.get_rectangle()
        if rectangle is None:
            return
        if rectangle.get_height() == 0 and rectangle.get_width() == 0:
            return
        if widget.is_no_view() or widget.is_hidden():
            return
        _LOG.warning(
            "Appearance generation for signature fields not implemented "
            "here. You need to generate/update that manually, see the "
            "CreateVisibleSignature*.java files in the examples subproject "
            "of the PDFBox source code download (PDFBOX-3524)."
        )
        return

    def has_visible_widget(self) -> bool:
        """Predicate — return ``True`` when the first widget on this signature
        field would render as a visible signature.

        A widget is "visible" when:

        - it exists and has a ``/Rect`` rectangle,
        - the rectangle has non-zero width or height,
        - and the widget's ``/F`` flags do not mark it as hidden or no-view.

        Pypdfbox-only convenience surfacing the same visibility test
        :meth:`construct_appearances` uses internally (PDFBOX-3524). Lets
        callers decide upfront whether an external appearance generator
        needs to be wired up.
        """
        widgets = self.get_widgets()
        if not widgets:
            return False
        widget = widgets[0]
        if widget is None:
            return False
        rectangle = widget.get_rectangle()
        if rectangle is None:
            return False
        if rectangle.get_height() == 0 and rectangle.get_width() == 0:
            return False
        return not (widget.is_no_view() or widget.is_hidden())

    def get_value_as_string(self) -> str:
        """Return ``str(self.get_signature())`` when ``/V`` is present, else ``""``.

        Mirrors upstream ``PDSignatureField.getValueAsString()`` which returns
        ``signature.toString()`` when a signature is present, otherwise the
        empty string. The ``__str__`` form on :class:`PDSignature` is a compact
        summary of the populated identity fields.
        """
        signature = self.get_signature()
        return str(signature) if signature is not None else ""

    # ---------- /SV ----------

    def get_seed_value(self) -> PDSeedValue | None:
        item = self._field.get_dictionary_object(_SV)
        if isinstance(item, COSDictionary):
            return PDSeedValue(item)
        return None

    def set_seed_value(self, seed: PDSeedValue | COSDictionary | None) -> None:
        if seed is None:
            self._field.remove_item(_SV)
        else:
            self._field.set_item(
                _SV,
                cast(
                    "COSBase | None",
                    seed.get_cos_object() if hasattr(seed, "get_cos_object") else seed,
                ),
            )

    def has_seed_value(self) -> bool:
        """Predicate — return ``True`` when ``/SV`` is set on this field's own
        dictionary.

        Pypdfbox-only convenience: cheaper than ``get_seed_value() is not
        None`` since it skips the :class:`PDSeedValue` wrapper construction.
        """
        return isinstance(self._field.get_dictionary_object(_SV), COSDictionary)

    def clear_seed_value(self) -> None:
        """Remove this signature field's local ``/SV`` seed-value dictionary."""
        self._field.remove_item(_SV)

    # ---------- /Lock ----------

    def get_lock(self) -> PDSignatureLock | None:
        item = self._field.get_dictionary_object(_LOCK)
        if isinstance(item, COSDictionary):
            return PDSignatureLock(item)
        return None

    def set_lock(self, lock: PDSignatureLock | COSDictionary | None) -> None:
        if lock is None:
            self._field.remove_item(_LOCK)
        else:
            self._field.set_item(
                _LOCK,
                cast(
                    "COSBase | None",
                    lock.get_cos_object() if hasattr(lock, "get_cos_object") else lock,
                ),
            )

    def has_lock(self) -> bool:
        """Predicate — return ``True`` when ``/Lock`` is set on this field's
        own dictionary.

        Pypdfbox-only convenience: cheaper than ``get_lock() is not None``
        since it skips the :class:`PDSignatureLock` wrapper construction.
        """
        return isinstance(self._field.get_dictionary_object(_LOCK), COSDictionary)

    def clear_lock(self) -> None:
        """Remove this signature field's local ``/Lock`` dictionary."""
        self._field.remove_item(_LOCK)


__all__ = ["PDSignatureField"]
