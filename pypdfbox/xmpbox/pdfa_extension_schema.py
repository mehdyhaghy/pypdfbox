from typing import TYPE_CHECKING, Any

from .type.array_property import Cardinality
from .type.pdfa_schema_type import PDFASchemaType
from .xmp_schema import XMPSchema

if TYPE_CHECKING:
    from .type.pdfa_field_description_type import PDFAFieldType
    from .type.pdfa_property_type import PDFAPropertyType
    from .type.pdfa_type_type import PDFATypeType
    from .xmp_metadata import XMPMetadata


class PDFAExtensionSchema(XMPSchema):
    """
    Representation of the PDF/A Extension XMP schema.

    Ported from ``org.apache.xmpbox.schema.PDFAExtensionSchema`` (PDFBox 3.0).
    PDF/A-2/3/4 documents use this schema to declare any XMP schemas they
    embed beyond the PDF/A-required set. Each declared extension carries a
    human-readable name, a namespace URI, a preferred prefix, and (optionally)
    the structured descriptions of every property and value type it
    contributes.

    ``pdfaExtension:schemas`` (upstream ``@PropertyType(type = PDFASchema,
    card = Bag)``) is stored as a Python ``list`` whose entries are either
    typed :class:`PDFASchemaType` structures (from :meth:`add_schema_description`
    and from :class:`DomXmpParser`) or lite ``dict[str, str]`` entries carrying
    ``schema`` / ``namespaceURI`` / ``prefix`` (from
    :meth:`add_extension_schema`). Both shapes serialize as
    ``<rdf:li rdf:parseType="Resource">`` items of an ``rdf:Bag``, with the
    nested ``pdfaSchema:property`` / ``pdfaSchema:valueType`` /
    ``pdfaType:field`` Seqs of the typed entries.
    """

    NAMESPACE = "http://www.aiim.org/pdfa/ns/extension/"
    PREFERRED_PREFIX = "pdfaExtension"

    # Nested-namespace constants. Each describes one struct level inside
    # ``pdfaExtension:schemas``.
    PDFASCHEMA_NAMESPACE = "http://www.aiim.org/pdfa/ns/schema#"
    PDFASCHEMA_PREFIX = "pdfaSchema"
    PDFAPROPERTY_NAMESPACE = "http://www.aiim.org/pdfa/ns/property#"
    PDFAPROPERTY_PREFIX = "pdfaProperty"
    PDFATYPE_NAMESPACE = "http://www.aiim.org/pdfa/ns/type#"
    PDFATYPE_PREFIX = "pdfaType"

    # Local-name constants.
    SCHEMAS = "schemas"
    SCHEMA = "schema"
    NAMESPACE_URI = "namespaceURI"
    PREFIX = "prefix"

    # Serializer hints: ``schemas`` is a Bag whose dict-shaped (lite) entries
    # are rebuilt as :class:`PDFASchemaType` structures.
    _FIELD_CARDINALITIES = {SCHEMAS: Cardinality.Bag}
    _FIELD_STRUCT_TYPES = {SCHEMAS: PDFASchemaType}

    def __init__(self, metadata: XMPMetadata, own_prefix: str | None = None) -> None:
        super().__init__(metadata, self.NAMESPACE, own_prefix or self.PREFERRED_PREFIX)
        # Register the nested struct namespaces the schema's structures use.
        self.add_namespace(self.PDFASCHEMA_PREFIX, self.PDFASCHEMA_NAMESPACE)
        self.add_namespace(self.PDFAPROPERTY_PREFIX, self.PDFAPROPERTY_NAMESPACE)
        self.add_namespace(self.PDFATYPE_PREFIX, self.PDFATYPE_NAMESPACE)

    # --- pdfaExtension:schemas Bag ------------------------------------

    def _get_extension_list(self, *, create: bool = False) -> list[Any]:
        """
        Return the backing list for ``pdfaExtension:schemas``.

        Read paths leave an absent property absent; mutating paths opt into
        creating an empty Bag so they can append in place. A value in any
        other shape is replaced only by a mutating call.
        """
        existing = self._properties.get(self.SCHEMAS)
        if isinstance(existing, list):
            return existing
        if create:
            new_list: list[Any] = []
            self._properties[self.SCHEMAS] = new_list
            return new_list
        return []

    def _entry_as_dict(self, entry: object) -> dict[str, str] | None:
        if isinstance(entry, PDFASchemaType):
            return {
                self.SCHEMA: entry.get_property_value_as_string(entry.SCHEMA) or "",
                self.NAMESPACE_URI: entry.get_namespace_uri() or "",
                self.PREFIX: entry.get_prefix_value() or "",
            }
        if isinstance(entry, dict):
            return dict(entry)
        return None

    def get_extension_schemas(self) -> list[dict[str, str]]:
        """
        Return a list of dicts describing each declared extension schema. Each
        dict carries the ``schema`` (human-readable name), ``namespaceURI`` and
        ``prefix`` fields. Typed entries are summarized the same way; entries
        in an unrecognized shape are skipped. The dicts are copies.
        """
        result = []
        for entry in self._get_extension_list():
            as_dict = self._entry_as_dict(entry)
            if as_dict is not None:
                result.append(as_dict)
        return result

    def add_extension_schema(self, schema: str, namespace_uri: str, prefix: str) -> None:
        """
        Append a new ``pdfaSchema`` struct to the extension Bag with just the
        ``schema`` / ``namespaceURI`` / ``prefix`` fields and an empty
        ``pdfaSchema:property`` Seq. Use
        :meth:`add_schema_description` with a :class:`PDFASchemaType` to
        declare the nested ``pdfaSchema:property`` / ``pdfaSchema:valueType``
        Seqs as well.
        """
        backing = self._get_extension_list(create=True)
        backing.append(
            {
                self.SCHEMA: schema,
                self.NAMESPACE_URI: namespace_uri,
                self.PREFIX: prefix,
            }
        )

    def get_schemas_element(self) -> Any | None:
        """
        Return the raw stored value of ``pdfaExtension:schemas`` (normally a
        ``list`` of :class:`PDFASchemaType` and/or lite ``dict`` entries), or
        ``None`` when the property is absent.
        """
        return self._properties.get(self.SCHEMAS)

    def get_schemas_property(self) -> Any | None:
        """
        Mirror of upstream ``getSchemasProperty()``. Upstream returns the
        ``ArrayProperty`` backing ``pdfaExtension:schemas``; pypdfbox stores
        the Bag as a plain ``list`` (see :meth:`get_schemas_element`), so
        this returns that list.
        """
        return self.get_schemas_element()

    def get_count(self) -> int:
        """
        Return the number of extension schemas declared. Mirrors the cardinality
        readers Apache PDFBox tests use to validate the Bag length.
        """
        value = self._properties.get(self.SCHEMAS)
        if isinstance(value, list):
            return len(value)
        return 0

    # --- typed nested-struct surface ----------------------------------

    def add_schema_description(self, schema_description: PDFASchemaType) -> str:
        """
        Append a typed :class:`PDFASchemaType` entry to the
        ``pdfaExtension:schemas`` Bag and return the local field name the entry
        is stored under (always ``"li"``, the RDF array element name,
        matching :data:`AbstractStructuredType.STRUCTURE_ARRAY_NAME`). Its
        nested ``property`` / ``valueType`` Seqs are serialized with it.
        """
        self._get_extension_list(create=True).append(schema_description)
        from .type.abstract_structured_type import STRUCTURE_ARRAY_NAME

        return STRUCTURE_ARRAY_NAME

    def get_schema_descriptions(self) -> list[PDFASchemaType]:
        """
        Return the typed :class:`PDFASchemaType` entries of
        ``pdfaExtension:schemas`` (a new list). Entries added through the lite
        :meth:`add_extension_schema` path are not included; a parsed packet
        yields typed entries.
        """
        return [
            entry
            for entry in self._get_extension_list()
            if isinstance(entry, PDFASchemaType)
        ]

    def get_typed_schemas(self) -> list[PDFASchemaType]:
        """Alias of :meth:`get_schema_descriptions` keyed under the spec
        ``pdfaExtension:schemas`` local name so callers indexing by that
        attribute find the typed surface symmetrically."""
        return self.get_schema_descriptions()

    def find_schema_by_namespace(
        self, namespace_uri: str
    ) -> PDFASchemaType | None:
        """Return the first typed schema description whose
        ``pdfaSchema:namespaceURI`` matches ``namespace_uri``, or ``None``."""
        for entry in self.get_schema_descriptions():
            if entry.get_namespace_uri() == namespace_uri:
                return entry
        return None

    def find_schema_by_prefix(self, prefix: str) -> PDFASchemaType | None:
        """Return the first typed schema description whose
        ``pdfaSchema:prefix`` matches ``prefix``, or ``None``."""
        for entry in self.get_schema_descriptions():
            if entry.get_prefix_value() == prefix:
                return entry
        return None

    def create_property_type(self) -> PDFAPropertyType:
        """Construct a fresh :class:`PDFAPropertyType` bound to this schema's
        owning metadata. Convenience wrapper so callers don't have to import
        the type module just to populate one entry of the
        ``pdfaSchema:property`` Seq."""
        from .type.pdfa_property_type import PDFAPropertyType

        return PDFAPropertyType(self.get_metadata())

    def create_value_type(self) -> PDFATypeType:
        """Construct a fresh :class:`PDFATypeType` bound to this schema's
        owning metadata. Convenience wrapper for populating one entry of the
        ``pdfaSchema:valueType`` Seq."""
        from .type.pdfa_type_type import PDFATypeType

        return PDFATypeType(self.get_metadata())

    def create_field_type(self) -> PDFAFieldType:
        """Construct a fresh :class:`PDFAFieldType` bound to this schema's
        owning metadata. Convenience wrapper for populating one entry of a
        value type's ``pdfaType:field`` Seq."""
        from .type.pdfa_field_description_type import PDFAFieldType

        return PDFAFieldType(self.get_metadata())

    def create_schema_type(self) -> PDFASchemaType:
        """Construct a fresh :class:`PDFASchemaType` bound to this schema's
        owning metadata. Convenience wrapper for building a typed
        ``pdfaExtension:schemas`` entry before calling
        :meth:`add_schema_description`."""
        return PDFASchemaType(self.get_metadata())
