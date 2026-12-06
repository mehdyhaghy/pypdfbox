"""Helper for the PDF/A extension schema validation pass.

Mirrors ``org.apache.xmpbox.xml.PdfaExtensionHelper`` (PDFBox 3.0,
``xmpbox/src/main/java/org/apache/xmpbox/xml/PdfaExtensionHelper.java``).

Upstream walks the PDF/A extension namespace declarations on an
``rdf:Description`` element and verifies that the prefixes used match the
canonical ``PDFAExtensionSchema`` / ``PDFASchemaType`` / ``PDFAFieldType``
namespaces, then ``populateSchemaMapping`` validates every declared schema,
value type and field (``RequiredProperty`` / ``NoValueType``) and registers
the custom namespaces, their typed properties and the defined structured
types in the metadata's :class:`TypeMapping`.
"""

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, cast
from xml.dom.minidom import Attr, Element

from pypdfbox.xmpbox.type.array_property import Cardinality

if TYPE_CHECKING:
    from pypdfbox.xmpbox.dom_xmp_parser import XmpParsingException
    from pypdfbox.xmpbox.type.pdfa_schema_type import PDFASchemaType
    from pypdfbox.xmpbox.type.type_mapping import TypeMapping
    from pypdfbox.xmpbox.xmp_metadata import XMPMetadata


# PDFBOX-6257: upstream folded the two cased spellings of each prefix into a
# single lower-case constant and made the comparison case-insensitive (the
# constants also stopped being part of the public API at that point).
_CLOSED_CHOICE = "closed choice of "
_OPEN_CHOICE = "open choice of "

_PDFA_EXTENSION_NS = "http://www.aiim.org/pdfa/ns/extension/"
_PDFA_SCHEMA_NS = "http://www.aiim.org/pdfa/ns/schema#"
_PDFA_PROPERTY_NS = "http://www.aiim.org/pdfa/ns/property#"
_PDFA_FIELD_NS = "http://www.aiim.org/pdfa/ns/field#"
_PDFA_TYPE_NS = "http://www.aiim.org/pdfa/ns/type#"

_PREFERRED_PREFIXES = {
    _PDFA_EXTENSION_NS: "pdfaExtension",
    _PDFA_SCHEMA_NS: "pdfaSchema",
    _PDFA_PROPERTY_NS: "pdfaProperty",
    _PDFA_FIELD_NS: "pdfaField",
    _PDFA_TYPE_NS: "pdfaType",
}


class PdfaExtensionHelper:
    """Validator + populator for PDF/A extension namespace declarations."""

    def __init__(self) -> None:  # pragma: no cover
        raise TypeError("PdfaExtensionHelper is a utility class")

    @staticmethod
    def validate_naming(meta: XMPMetadata, description: Element) -> None:
        """Confirm PDF/A extension prefixes match canonical namespaces.

        Raises :class:`OSError` if a prefix collides with a canonical
        namespace under a different URI.
        """
        attrs = description.attributes
        if attrs is None:
            return
        for i in range(attrs.length):
            attr = cast("Attr", attrs.item(i))
            if attr.namespaceURI != "http://www.w3.org/2000/xmlns/":
                continue
            prefix = attr.localName
            uri = attr.value
            for canonical_uri, canonical_prefix in _PREFERRED_PREFIXES.items():
                if uri == canonical_uri and prefix != canonical_prefix:
                    raise OSError(
                        f"Prefix mismatch for {canonical_uri}: "
                        f"expected {canonical_prefix!r}, got {prefix!r}"
                    )
                if prefix == canonical_prefix and uri != canonical_uri:
                    raise OSError(
                        f"Namespace mismatch for prefix {canonical_prefix!r}: "
                        f"expected {canonical_uri}, got {uri}"
                    )

    @staticmethod
    def populate_schema_mapping(
        meta: XMPMetadata, strict_parsing: bool = True
    ) -> None:
        """Validate the PDF/A extension schemas of ``meta`` and register the
        custom namespaces, properties and value types in its
        :class:`TypeMapping`.

        Mirrors upstream ``populateSchemaMapping(XMPMetadata, boolean)``;
        the default ``strict_parsing=True`` matches upstream's one-argument
        overload. Raises :class:`XmpParsingException` with ``InvalidPrefix``,
        ``RequiredProperty`` or ``NoValueType`` like upstream.
        """
        from pypdfbox.xmpbox.dom_xmp_parser import XmpParsingException
        from pypdfbox.xmpbox.pdfa_extension_schema import PDFAExtensionSchema

        for schema in meta.get_all_schemas():
            if schema.get_namespace() != PDFAExtensionSchema.NAMESPACE:
                continue
            # Ensure the prefix is the preferred one.
            if schema.get_prefix() != PDFAExtensionSchema.PREFERRED_PREFIX:
                raise XmpParsingException(
                    XmpParsingException.ErrorType.INVALID_PREFIX,
                    "Found invalid prefix for PDF/A extension, found '"
                    f"{schema.get_prefix()}', should be "
                    f"'{PDFAExtensionSchema.PREFERRED_PREFIX}'",
                )
            if isinstance(schema, PDFAExtensionSchema):
                _populate_schema_types(
                    meta, schema.get_schema_descriptions(), strict_parsing
                )

    # --- Private upstream surface, exposed for parity --------------------

    @staticmethod
    def check_namespace_declaration(attr: object, clz: object) -> None:
        """Mirror of ``PdfaExtensionHelper.checkNamespaceDeclaration`` (Java line 78).

        Validates that a single xmlns attribute uses the canonical prefix
        for the namespace URI declared by ``clz``. Raises :class:`OSError`
        on mismatch.
        """
        ns_uri = getattr(attr, "value", None) or getattr(attr, "namespaceURI", None)
        prefix = getattr(attr, "localName", None)
        if ns_uri is None or prefix is None:
            return
        canonical_prefix = _PREFERRED_PREFIXES.get(ns_uri)
        if canonical_prefix is None:
            return
        if prefix != canonical_prefix:
            raise OSError(
                f"Prefix mismatch for {ns_uri}: expected {canonical_prefix!r}, "
                f"got {prefix!r}"
            )

    @staticmethod
    def populate_pdfa_schema_type(
        meta: XMPMetadata,
        schema_type: PDFASchemaType,
        type_mapping: TypeMapping,
        strict_parsing: bool,
    ) -> None:
        """Mirror of ``PdfaExtensionHelper.populatePDFASchemaType``."""
        _populate_pdfa_schema_type(
            meta, schema_type, type_mapping, strict_parsing, _raise
        )

    @staticmethod
    def populate_pdfa_property_type(
        prop: Any, type_mapping: TypeMapping, schema_factory: Any
    ) -> None:
        """Mirror of ``PdfaExtensionHelper.populatePDFAPropertyType``."""
        _populate_pdfa_property_type(prop, type_mapping, schema_factory)

    @staticmethod
    def populate_pdfa_type(
        meta: XMPMetadata, type_obj: Any, type_mapping: TypeMapping
    ) -> None:
        """Mirror of ``PdfaExtensionHelper.populatePDFAType``."""
        _populate_pdfa_type(meta, type_obj, type_mapping)

    @staticmethod
    def populate_pdfa_field_type(field: Any, structured_type: Any) -> None:
        """Mirror of ``PdfaExtensionHelper.populatePDFAFieldType``."""
        _populate_pdfa_field_type(field, structured_type)

    @staticmethod
    def transform_value_type(type_mapping: object, value_type: str) -> object | None:
        """Mirror of ``PdfaExtensionHelper.transformValueType`` (Java line 278)."""
        # Strip the upstream "closed Choice of " / "open Choice of " prefixes
        # so callers can resolve the underlying primitive type via the type
        # mapping. PDFBOX-6257 made the prefix test case-insensitive, so any
        # casing ("Closed Choice of ", "CLOSED CHOICE OF ", ...) is accepted.
        if not isinstance(value_type, str):
            return None
        lowered = value_type.lower()
        if lowered.startswith(_CLOSED_CHOICE):
            return value_type[len(_CLOSED_CHOICE):]
        if lowered.startswith(_OPEN_CHOICE):
            return value_type[len(_OPEN_CHOICE):]
        return value_type

    @staticmethod
    def require_non_null(value: object, message: object) -> None:
        """Mirror of ``PdfaExtensionHelper.requireNonNull`` (Java line 329).

        Raises :class:`OSError` (the project's stand-in for ``IOException``)
        when ``value`` is ``None``. ``message`` may be a callable supplier
        or a plain string.
        """
        if value is not None:
            return
        text = str(message()) if callable(message) else str(message)
        raise OSError(text)


# --- upstream population logic -----------------------------------------


def _raise(exc: XmpParsingException) -> None:
    raise exc


def _error(error_type_name: str, message: str) -> XmpParsingException:
    from pypdfbox.xmpbox.dom_xmp_parser import XmpParsingException

    return XmpParsingException(
        getattr(XmpParsingException.ErrorType, error_type_name), message
    )


def _require(value: object, message: str) -> None:
    """Upstream private ``requireNonNull``: ``RequiredProperty`` on ``None``."""
    if value is None:
        raise _error("REQUIRED_PROPERTY", message)


def _populate_schema_types(
    meta: XMPMetadata,
    schema_types: Iterable[PDFASchemaType],
    strict_parsing: bool,
    on_error: Callable[[XmpParsingException], None] = _raise,
    on_missing_properties: Callable[[XmpParsingException], None] | None = None,
) -> None:
    """Run ``populatePDFASchemaType`` for every declared schema.

    ``on_error`` receives each :class:`XmpParsingException`; the default
    re-raises (upstream). ``on_missing_properties`` (default: ``on_error``)
    receives the strict-only "Missing pdfaSchema:property" error.
    :class:`DomXmpParser` uses the defaults, so invalid declarations raise
    in both modes, as upstream.
    """
    from pypdfbox.xmpbox.type.pdfa_schema_type import PDFASchemaType

    type_mapping = meta.get_type_mapping()
    for schema_type in schema_types:
        if isinstance(schema_type, PDFASchemaType):
            _populate_pdfa_schema_type(
                meta,
                schema_type,
                type_mapping,
                strict_parsing,
                on_error,
                on_missing_properties,
            )


def _populate_pdfa_schema_type(
    meta: XMPMetadata,
    schema_type: PDFASchemaType,
    type_mapping: TypeMapping,
    strict_parsing: bool,
    on_error: Callable[[XmpParsingException], None],
    on_missing_properties: Callable[[XmpParsingException], None] | None = None,
) -> None:
    from pypdfbox.xmpbox.dom_xmp_parser import XmpParsingException

    try:
        namespace_uri = schema_type.get_namespace_uri()
        # PDFBOX-5525
        _require(namespace_uri, "Missing pdfaSchema:namespaceURI in type definition")
    except XmpParsingException as exc:
        on_error(exc)
        return
    assert namespace_uri is not None
    namespace_uri = namespace_uri.strip()
    factory = type_mapping.get_schema_factory(namespace_uri)
    if factory is None:
        # Create the namespace with no field.
        type_mapping.add_new_name_space(namespace_uri, schema_type.get_prefix_value())
        factory = type_mapping.get_schema_factory(namespace_uri)
    # Populate value types.
    for type_obj in schema_type.get_value_type_descriptions():
        try:
            _populate_pdfa_type(meta, type_obj, type_mapping)
        except XmpParsingException as exc:
            on_error(exc)
    # Populate properties.
    properties = schema_type.get_property_array()
    if properties is None and not strict_parsing:
        return
    try:
        _require(properties, "Missing pdfaSchema:property in type definition")
    except XmpParsingException as exc:
        (on_missing_properties or on_error)(exc)
        return
    for prop in schema_type.get_property_descriptions():
        try:
            _populate_pdfa_property_type(prop, type_mapping, factory)
        except XmpParsingException as exc:
            on_error(exc)


def _populate_pdfa_property_type(
    prop: Any, type_mapping: TypeMapping, schema_factory: Any
) -> None:
    name = prop.get_name()
    value_type = prop.get_value_type()
    # Check all mandatory fields are present.
    _require(name, "Missing field 'name' in property definition")
    _require(value_type, "Missing field 'valueType' in property definition")
    _require(prop.get_description(), "Missing field 'description' in property definition")
    _require(prop.get_category(), "Missing field 'category' in property definition")
    resolved = _transform_value_type(type_mapping, value_type)
    if resolved is None:
        raise _error("NO_VALUE_TYPE", f"Unknown property value type : {value_type}")
    type_name, card = resolved
    if type_name is None:
        raise _error("NO_VALUE_TYPE", f"Type not defined : {value_type}")
    # Every resolvable type is simple, structured or DefinedType.
    from pypdfbox.xmpbox.type.type_mapping import PropertyType

    schema_factory.get_properties_description().add_new_property(
        name, PropertyType(type=type_name, card=card)
    )


def _populate_pdfa_type(meta: XMPMetadata, type_obj: Any, type_mapping: TypeMapping) -> None:
    from pypdfbox.xmpbox.type.type_mapping import (
        DefinedStructuredType,
        PropertiesDescription,
    )

    type_name = type_obj.get_type()
    namespace = type_obj.get_namespace_uri()
    prefix = type_obj.get_prefix_value()
    # All fields are mandatory.
    _require(type_name, "Missing field 'type' in type definition")
    _require(namespace, "Missing field 'namespaceURI' in type definition")
    _require(prefix, "Missing field 'prefix' in type definition")
    _require(type_obj.get_description(), "Missing field 'description' in type definition")
    structured_type = DefinedStructuredType(meta, namespace, prefix, None)
    for field in type_obj.get_field_descriptions():
        _populate_pdfa_field_type(field, structured_type)
    description = PropertiesDescription()
    for field_name, field_type in structured_type.get_defined_properties().items():
        description.add_new_property(field_name, field_type)
    type_mapping.add_to_defined_structured_types(type_name, namespace, description)


def _populate_pdfa_field_type(field: Any, structured_type: Any) -> None:
    from pypdfbox.xmpbox.type.type_mapping import PropertyType
    from pypdfbox.xmpbox.type.types import Types

    name = field.get_name()
    value_type = field.get_value_type()
    _require(name, "Missing field 'name' in field definition")
    _require(field.get_description(), "Missing field 'description' in field definition")
    _require(value_type, "Missing field 'valueType' in field definition")
    if value_type not in Types.__members__:
        # TODO upstream: could the field value type be a structured type?
        raise _error("NO_VALUE_TYPE", f"Type not defined : {value_type}")
    structured_type.add_property_definition(
        name, PropertyType(type=value_type, card=Cardinality.Simple)
    )


def _transform_value_type(
    type_mapping: TypeMapping, value_type: str
) -> tuple[str | None, Cardinality] | None:
    """Upstream private ``transformValueType``.

    Returns ``None`` for an unknown cardinality word, else ``(type, card)``
    where ``type`` is ``None`` when the value type is neither a
    :class:`Types` member nor a defined type.
    """
    from pypdfbox.xmpbox.type.type_mapping import DEFINED_TYPE
    from pypdfbox.xmpbox.type.types import Types

    if value_type == "Lang Alt":
        return ("LangAlt", Cardinality.Simple)
    lowered = value_type.lower()
    if lowered.startswith(_CLOSED_CHOICE):
        value_type = value_type[len(_CLOSED_CHOICE):]
    elif lowered.startswith(_OPEN_CHOICE):
        value_type = value_type[len(_OPEN_CHOICE):]
    pos = value_type.find(" ")
    card = Cardinality.Simple
    if pos > 0:
        cards = {"seq": Cardinality.Seq, "bag": Cardinality.Bag, "alt": Cardinality.Alt}
        found = cards.get(value_type[:pos].lower())
        if found is None:
            return None
        card = found
    vt = value_type[pos + 1:]
    candidate = value_type if pos < 0 else vt
    if candidate in Types.__members__:
        return (candidate, card)
    if type_mapping.is_defined_type(vt):
        return (DEFINED_TYPE, card)
    return (None, card)


__all__ = ["PdfaExtensionHelper"]
