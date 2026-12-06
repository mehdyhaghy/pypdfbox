import contextlib
import warnings
from collections.abc import Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .type.type_mapping import TypeMapping
    from .xmp_schema import XMPSchema


# Constants ported from org.apache.xmpbox.XmpConstants. Surfaced as module-level
# names rather than a separate XmpConstants class because the upstream class is
# a private constant holder and Python prefers module constants.
RDF_NAMESPACE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
DEFAULT_XPACKET_BEGIN = "﻿"
DEFAULT_XPACKET_ID = "W5M0MpCehiHzreSzNTczkc9d"
DEFAULT_XPACKET_BYTES: str | None = None
DEFAULT_XPACKET_ENCODING = "UTF-8"
DEFAULT_XPACKET_END = "w"
DEFAULT_RDF_PREFIX = "rdf"
DEFAULT_RDF_LOCAL_NAME = "RDF"
# Element / attribute local names re-used across the RDF wire format. Mirrors
# the remaining ``org.apache.xmpbox.XmpConstants`` constants — the parser and
# (eventual) serializer both reach for these so they live with the rest.
LIST_NAME = "li"
LANG_NAME = "lang"
ABOUT_NAME = "about"
DESCRIPTION_NAME = "Description"
RESOURCE_NAME = "Resource"
PARSE_TYPE = "parseType"
X_DEFAULT = "x-default"


class XMPMetadata:
    """
    Object representation of XMP metadata.

    Ported (subset) from ``org.apache.xmpbox.XMPMetadata``. This is a read-path
    container: it holds an ordered list of :class:`XMPSchema` instances plus the
    surrounding ``<?xpacket ...?>`` processing-instruction values. Schema
    lookup by namespace returns the first schema with that namespace URI,
    matching upstream behavior.

    Cluster #1 stored parsed properties as plain strings, lists, or
    language-keyed dicts inside ``XMPSchema``. Later typed-property waves add
    ``TypeMapping`` and ``AbstractField`` wrappers for explicit typed accessors
    while preserving that parser-facing storage shape.
    """

    def __init__(
        self,
        xpacket_begin: str | None = DEFAULT_XPACKET_BEGIN,
        xpacket_id: str | None = DEFAULT_XPACKET_ID,
        xpacket_bytes: str | None = DEFAULT_XPACKET_BYTES,
        xpacket_encoding: str | None = DEFAULT_XPACKET_ENCODING,
        xpacket_end: str = DEFAULT_XPACKET_END,
    ) -> None:
        self._xpacket_begin = xpacket_begin
        self._xpacket_id = xpacket_id
        self._xpacket_bytes = xpacket_bytes
        self._xpacket_encoding = xpacket_encoding
        self._xpacket_end_data = xpacket_end
        self._schemas: list[XMPSchema] = []
        # Upstream ``XMPMetadata`` exposes a ``read-only`` flag on the packet
        # (``<?xpacket … w?>`` vs ``r``). Cluster #1 stores the boolean directly
        # and keeps :attr:`_xpacket_end_data` as the source of truth for the
        # serialised form; see :meth:`is_read_only` / :meth:`set_read_only`.
        self._read_only: bool = xpacket_end == "r"
        # Lazy ``TypeMapping`` instance. Mirrors upstream's eagerly-constructed
        # ``private final TypeMapping typeMapping`` on ``XMPMetadata`` (line 67).
        # Built lazily here to avoid an import cycle at module load time —
        # ``TypeMapping`` lives under ``pypdfbox.xmpbox.type``.
        self._type_mapping: TypeMapping | None = None

    # --- factory --------------------------------------------------------

    @classmethod
    def create_xmp_metadata(
        cls,
        xpacket_begin: str | None = DEFAULT_XPACKET_BEGIN,
        xpacket_id: str | None = DEFAULT_XPACKET_ID,
        xpacket_bytes: str | None = DEFAULT_XPACKET_BYTES,
        xpacket_encoding: str | None = DEFAULT_XPACKET_ENCODING,
    ) -> XMPMetadata:
        """Mirror of upstream ``XMPMetadata.createXMPMetadata`` factory."""
        return cls(xpacket_begin, xpacket_id, xpacket_bytes, xpacket_encoding)

    # --- xpacket accessors ---------------------------------------------

    def get_xpacket_begin(self) -> str | None:
        return self._xpacket_begin

    def set_xpacket_begin(self, value: str | None) -> None:
        """Mirror of upstream ``setXpacketBegin`` (write-side companion)."""
        self._xpacket_begin = value

    def get_xpacket_id(self) -> str | None:
        return self._xpacket_id

    def set_xpacket_id(self, value: str | None) -> None:
        """Mirror of upstream ``setXpacketId`` (write-side companion)."""
        self._xpacket_id = value

    def get_xpacket_bytes(self) -> str | None:
        return self._xpacket_bytes

    def set_xpacket_bytes(self, value: str | None) -> None:
        """Mirror of upstream ``setXpacketBytes``."""
        self._xpacket_bytes = value

    def get_xpacket_encoding(self) -> str | None:
        return self._xpacket_encoding

    def set_xpacket_encoding(self, value: str | None) -> None:
        """Mirror of upstream ``setXpacketEncoding``."""
        self._xpacket_encoding = value

    def set_end_xpacket(self, data: str) -> None:
        self._xpacket_end_data = data
        self._read_only = data == "r"

    def get_end_xpacket(self) -> str:
        return self._xpacket_end_data

    def set_end_x_packet(self, data: str) -> None:
        """Mirror of upstream ``XMPMetadata.setEndXPacket(String)`` (line
        187). Snake-cased letter-by-letter from the PDFBox name
        (``EndXPacket`` → ``end_x_packet``); delegates to
        :meth:`set_end_xpacket` which is the canonical pypdfbox spelling.
        """
        self.set_end_xpacket(data)

    def get_end_x_packet(self) -> str:
        """Mirror of upstream ``XMPMetadata.getEndXPacket()`` (line 197).
        Snake-cased letter-by-letter from the PDFBox name
        (``EndXPacket`` → ``end_x_packet``); delegates to
        :meth:`get_end_xpacket`.
        """
        return self.get_end_xpacket()

    # --- type mapping --------------------------------------------------

    def get_type_mapping(self) -> TypeMapping:
        """Return this packet's :class:`TypeMapping` instance.

        Mirror of upstream ``XMPMetadata.getTypeMapping()`` (line 127).
        Constructed lazily on first access to avoid an import cycle —
        upstream allocates eagerly in the constructor (line 90).
        """
        if self._type_mapping is None:
            from .type.type_mapping import TypeMapping

            self._type_mapping = TypeMapping(self)
        return self._type_mapping

    # --- read-only flag (xpacket end="r"/"w") --------------------------

    def is_read_only(self) -> bool:
        """
        Mirror of upstream ``XMPMetadata.isReadOnly``. ``True`` when the packet
        was (or will be) serialised with ``<?xpacket end='r'?>``.
        """
        return self._read_only

    def set_read_only(self, value: bool) -> None:
        """
        Mirror of upstream ``setReadOnly(boolean)``. Also flips the underlying
        ``end='w'``/``end='r'`` marker so :meth:`get_end_xpacket` stays in sync.
        """
        self._read_only = bool(value)
        self._xpacket_end_data = "r" if self._read_only else "w"

    # --- rdf:about (document-level alias) ------------------------------

    def get_about(self) -> str | None:
        """
        Mirror of upstream ``XMPMetadata.getAbout``. Cluster #1 stores
        ``rdf:about`` per-schema (see :meth:`XMPSchema.get_about`); for the
        document-level alias we surface the first schema's ``rdf:about`` value
        so packets that share a single ``rdf:Description`` round-trip cleanly.
        Returns ``None`` when no schema has been added yet, mirroring upstream
        behavior of returning ``null`` for an empty packet.
        """
        for schema in self._schemas:
            value = schema.get_about_attribute()
            if value:
                return value
        return None

    def set_about(self, value: str) -> None:
        """
        Mirror of upstream ``XMPMetadata.setAbout``. Propagates ``rdf:about``
        to every registered schema so subsequent serialisations include it.
        """
        for schema in self._schemas:
            schema.set_about(value)

    # --- schema management ---------------------------------------------

    def add_schema(self, schema: XMPSchema) -> None:
        self._schemas.append(schema)

    def remove_schema(self, schema: XMPSchema) -> None:
        """
        Mirror of upstream ``XMPMetadata.removeSchema``. Silently no-ops when
        the schema instance is not currently registered, matching upstream
        ``List#remove(Object)`` semantics.
        """
        with contextlib.suppress(ValueError):
            self._schemas.remove(schema)

    def get_all_schemas(self) -> list[XMPSchema]:
        # Upstream returns a defensive copy; mirror that.
        return list(self._schemas)

    # --- Pythonic container protocols ---------------------------------
    # Upstream relies on ``getAllSchemas().size()`` / ``.iterator()`` /
    # ``.contains(...)`` because Java's ``List`` exposes them. We surface
    # the equivalent Python dunders so call-sites can write ``len(meta)``,
    # ``for schema in meta:``, and ``namespace_uri in meta`` / ``schema in
    # meta`` without rebuilding the list each time. Semantics are
    # deliberately kept minimal — the dunders read straight off
    # ``self._schemas`` and never mutate it.

    def __len__(self) -> int:
        """Return the number of registered schemas (mirrors
        ``getAllSchemas().size()`` on upstream's ``List``)."""
        return len(self._schemas)

    def __iter__(self) -> Iterator[XMPSchema]:
        """Iterate over registered schemas in insertion order (mirrors
        ``getAllSchemas().iterator()``). Iteration uses a snapshot so
        callers can safely mutate the schema list during iteration."""
        return iter(list(self._schemas))

    def __contains__(self, item: object) -> bool:
        """Return ``True`` when ``item`` is either a registered schema
        instance or a namespace URI string matching one of the
        registered schemas. Mirrors the two ways upstream callers ask
        the question (``getAllSchemas().contains(schema)`` for the
        instance case, ``getSchema(nsURI) != null`` for the URI case)."""
        if isinstance(item, str):
            return self.get_schema(item) is not None
        return item in self._schemas

    def clear_schemas(self) -> None:
        """
        Mirror of upstream ``XMPMetadata.clearSchemas``: drop every registered
        schema, leaving the packet-level xpacket attributes intact. Subsequent
        :meth:`get_all_schemas` returns an empty list.
        """
        self._schemas.clear()

    def create_and_add_default_schema(
        self, ns_prefix: str, ns_uri: str
    ) -> XMPSchema:
        """
        Mirror of upstream ``XMPMetadata.createAndAddDefaultSchema``: build a
        plain :class:`XMPSchema` with the supplied prefix + namespace URI, set
        its ``rdf:about`` to the empty string, attach it via :meth:`add_schema`,
        and return it. Upstream creates unconditionally — repeat calls return
        distinct instances.
        """
        from .xmp_schema import XMPSchema

        schema = XMPSchema(self, namespace_uri=ns_uri, prefix=ns_prefix)
        schema.set_about_as_simple("")
        self.add_schema(schema)
        return schema

    def get_schema(self, namespace_or_class: str | type) -> XMPSchema | None:
        """
        Return the first schema matching either a namespace URI string or a
        schema subclass. Mirrors the two upstream ``getSchema`` overloads.
        """
        if isinstance(namespace_or_class, str):
            ns_uri = namespace_or_class
            for schema in self._schemas:
                if schema.get_namespace() == ns_uri:
                    return schema
            return None
        # class case
        cls = namespace_or_class
        class_ns_uri = getattr(cls, "NAMESPACE", None)
        if not isinstance(class_ns_uri, str):
            return None
        for schema in self._schemas:
            if isinstance(schema, cls) and schema.get_namespace() == class_ns_uri:
                return schema
        # Fallback: any schema that is an instance of cls.
        for schema in self._schemas:
            if isinstance(schema, cls):
                return schema
        return None

    def get_schema_by_prefix(self, prefix: str, ns_uri: str) -> XMPSchema | None:
        """Mirror of upstream ``getSchema(String prefix, String nsURI)``."""
        for schema in self._schemas:
            if schema.get_namespace() == ns_uri and schema.get_prefix() == prefix:
                return schema
        return None

    # --- typed convenience accessors -----------------------------------

    def get_dublin_core_schema(self) -> XMPSchema | None:
        from .dublin_core_schema import DublinCoreSchema

        return self.get_schema(DublinCoreSchema)

    def add_dublin_core_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``addDublinCoreSchema``: install (or reuse) a
        :class:`DublinCoreSchema` and return it. Idempotent — repeat calls
        return the existing schema rather than stacking duplicates.
        """
        from .dublin_core_schema import DublinCoreSchema

        existing = self.get_schema(DublinCoreSchema)
        if existing is not None:
            return existing
        schema = DublinCoreSchema(self)
        self.add_schema(schema)
        return schema

    def create_and_add_dublin_core_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``XMPMetadata.createAndAddDublinCoreSchema``: always
        create a fresh :class:`DublinCoreSchema`, set its ``rdf:about`` to the
        empty string, attach it via :meth:`add_schema`, and return it. Unlike
        :meth:`add_dublin_core_schema`, repeated calls return distinct
        instances — upstream behaviour.
        """
        from .dublin_core_schema import DublinCoreSchema

        schema = DublinCoreSchema(self)
        schema.set_about_as_simple("")
        self.add_schema(schema)
        return schema

    def get_xmp_basic_schema(self) -> XMPSchema | None:
        from .xmp_basic_schema import XMPBasicSchema

        return self.get_schema(XMPBasicSchema)

    def add_xmp_basic_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``addXMPBasicSchema``: install (or reuse) an
        :class:`XMPBasicSchema` and return it.
        """
        from .xmp_basic_schema import XMPBasicSchema

        existing = self.get_schema(XMPBasicSchema)
        if existing is not None:
            return existing
        schema = XMPBasicSchema(self)
        self.add_schema(schema)
        return schema

    def create_and_add_xmp_basic_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``XMPMetadata.createAndAddXMPBasicSchema``: always
        create a fresh :class:`XMPBasicSchema`, set its ``rdf:about`` to the
        empty string, attach it via :meth:`add_schema`, and return it. Unlike
        :meth:`add_xmp_basic_schema`, repeated calls return distinct
        instances — upstream behaviour.
        """
        from .xmp_basic_schema import XMPBasicSchema

        schema = XMPBasicSchema(self)
        schema.set_about_as_simple("")
        self.add_schema(schema)
        return schema

    def get_pdf_identification_schema(self) -> XMPSchema | None:
        # Mirror of upstream ``XMPMetadata.getPDFIdentificationSchema``.
        from .pdfa_identification_schema import PDFAIdentificationSchema

        return self.get_schema(PDFAIdentificationSchema)

    def get_pdfa_identification_schema(self) -> XMPSchema | None:
        """Upstream-named alias of :meth:`get_pdf_identification_schema`."""
        return self.get_pdf_identification_schema()

    def add_pdfa_identification_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``addPDFAIdentificationSchema``: install (or reuse)
        a :class:`PDFAIdentificationSchema` and return it.
        """
        from .pdfa_identification_schema import PDFAIdentificationSchema

        existing = self.get_schema(PDFAIdentificationSchema)
        if existing is not None:
            return existing
        schema = PDFAIdentificationSchema(self)
        self.add_schema(schema)
        return schema

    def create_and_add_pdfa_identification_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``createAndAddPDFAIdentificationSchema``. Installs
        a fresh :class:`PDFAIdentificationSchema` on this metadata (with
        ``rdf:about=""``) and returns it. Upstream creates unconditionally —
        we keep that behaviour so the method always returns the
        newly-installed instance, even if a prior schema was present.
        """
        from .pdfa_identification_schema import PDFAIdentificationSchema

        schema = PDFAIdentificationSchema(self)
        schema.set_about_as_simple("")
        self.add_schema(schema)
        return schema

    # --- PDF/UA identification schema -------------------------------

    def get_pdfua_identification_schema(self) -> XMPSchema | None:
        """
        Return the registered :class:`PDFUAIdentificationSchema` instance, or
        ``None`` when the packet declares none. PDF/UA-1 (ISO 14289-1) is
        identified by ``pdfuaid:part = 1``; this is a pypdfbox addition (no
        upstream PDFBox class) and is read/identification only — conformance
        validation is out of scope and is the downstream user's choice.
        """
        from .pdfua_identification_schema import PDFUAIdentificationSchema

        return self.get_schema(PDFUAIdentificationSchema)

    def add_pdfua_identification_schema(self) -> XMPSchema:
        """
        Install (or reuse) a :class:`PDFUAIdentificationSchema` and return it.
        Idempotent — repeat calls return the existing schema rather than
        stacking duplicates, matching the pattern used by the other
        ``add_*`` accessors on :class:`XMPMetadata`.
        """
        from .pdfua_identification_schema import PDFUAIdentificationSchema

        existing = self.get_schema(PDFUAIdentificationSchema)
        if existing is not None:
            return existing
        schema = PDFUAIdentificationSchema(self)
        self.add_schema(schema)
        return schema

    # --- XMP Rights Management schema --------------------------------

    def get_xmp_rights_management_schema(self) -> XMPSchema | None:
        # Mirror of upstream ``XMPMetadata.getXMPRightsManagementSchema``.
        from .xmp_rights_management_schema import XMPRightsManagementSchema

        return self.get_schema(XMPRightsManagementSchema)

    def add_xmp_rights_management_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``addXMPRightsManagementSchema``: install (or reuse)
        an :class:`XMPRightsManagementSchema` and return it.
        """
        from .xmp_rights_management_schema import XMPRightsManagementSchema

        existing = self.get_schema(XMPRightsManagementSchema)
        if existing is not None:
            return existing
        schema = XMPRightsManagementSchema(self)
        self.add_schema(schema)
        return schema

    def create_and_add_xmp_rights_management_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``XMPMetadata.createAndAddXMPRightsManagementSchema``:
        always create a fresh :class:`XMPRightsManagementSchema`, set its
        ``rdf:about`` to the empty string, attach it to this metadata via
        :meth:`add_schema`, and return it. Unlike :meth:`add_xmp_rights_management_schema`,
        repeated calls return distinct instances — upstream behaviour.
        """
        from .xmp_rights_management_schema import XMPRightsManagementSchema

        schema = XMPRightsManagementSchema(self)
        schema.set_about_as_simple("")
        self.add_schema(schema)
        return schema

    # --- XMP Media Management schema ---------------------------------

    def get_xmp_media_management_schema(self) -> XMPSchema | None:
        # Mirror of upstream ``XMPMetadata.getXMPMediaManagementSchema``.
        from .xmp_media_management_schema import XMPMediaManagementSchema

        return self.get_schema(XMPMediaManagementSchema)

    def add_xmp_media_management_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``addXMPMediaManagementSchema``: install (or reuse)
        an :class:`XMPMediaManagementSchema` and return it.
        """
        from .xmp_media_management_schema import XMPMediaManagementSchema

        existing = self.get_schema(XMPMediaManagementSchema)
        if existing is not None:
            return existing
        schema = XMPMediaManagementSchema(self)
        self.add_schema(schema)
        return schema

    def create_and_add_xmp_media_management_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``XMPMetadata.createAndAddXMPMediaManagementSchema``:
        always create a fresh :class:`XMPMediaManagementSchema`, set its
        ``rdf:about`` to the empty string, attach it via :meth:`add_schema`,
        and return it. Unlike :meth:`add_xmp_media_management_schema`,
        repeated calls return distinct instances — upstream behaviour.
        """
        from .xmp_media_management_schema import XMPMediaManagementSchema

        schema = XMPMediaManagementSchema(self)
        schema.set_about_as_simple("")
        self.add_schema(schema)
        return schema

    # --- Adobe PDF schema --------------------------------------------

    def get_adobe_pdf_schema(self) -> XMPSchema | None:
        """Mirror of upstream ``getAdobePDFSchema``."""
        from .adobe_pdf_schema import AdobePDFSchema

        return self.get_schema(AdobePDFSchema)

    def get_pdf_schema(self) -> XMPSchema | None:
        """Upstream-named alias of :meth:`get_adobe_pdf_schema`."""
        return self.get_adobe_pdf_schema()

    def add_adobe_pdf_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``addAdobePDFSchema`` / ``createAndAddAdobePDFSchema``:
        install (or reuse) an :class:`AdobePDFSchema` and return it. Idempotent —
        repeat calls return the existing schema rather than stacking duplicates.
        """
        from .adobe_pdf_schema import AdobePDFSchema

        existing = self.get_schema(AdobePDFSchema)
        if existing is not None:
            return existing
        schema = AdobePDFSchema(self)
        self.add_schema(schema)
        return schema

    def create_and_add_adobe_pdf_schema(self) -> XMPSchema:
        """Upstream-named alias of :meth:`add_adobe_pdf_schema`."""
        return self.add_adobe_pdf_schema()

    def add_pdf_basic_schema(self) -> XMPSchema:
        """Upstream-compatible alias of :meth:`add_adobe_pdf_schema`."""
        return self.add_adobe_pdf_schema()

    # --- PDF/A extension schema -----------------------------------------

    def get_pdfa_extension_schema(self) -> XMPSchema | None:
        """
        Mirror of upstream ``getPDFExtensionSchema`` / ``getPDFAExtensionSchema``.
        Returns the registered :class:`PDFAExtensionSchema` instance if the
        packet declares one, or ``None`` otherwise.
        """
        from .pdfa_extension_schema import PDFAExtensionSchema

        return self.get_schema(PDFAExtensionSchema)

    def add_pdfa_extension_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``addPDFAExtensionSchema``: install (or reuse) a
        :class:`PDFAExtensionSchema` and return it. Idempotent — repeat calls
        return the existing schema rather than stacking duplicates.
        """
        from .pdfa_extension_schema import PDFAExtensionSchema

        existing = self.get_schema(PDFAExtensionSchema)
        if existing is not None:
            return existing
        schema = PDFAExtensionSchema(self)
        self.add_schema(schema)
        return schema

    def add_pdf_extension_schema(self) -> XMPSchema:
        """Upstream-compatible alias of :meth:`add_pdfa_extension_schema`."""
        return self.add_pdfa_extension_schema()

    def get_pdf_extension_schema(self) -> XMPSchema | None:
        """Mirror of upstream ``getPDFExtensionSchema`` — returns the
        registered :class:`PDFAExtensionSchema` instance if the packet
        declares one, or ``None`` otherwise. Alias of
        :meth:`get_pdfa_extension_schema`."""
        return self.get_pdfa_extension_schema()

    def create_and_add_pdfa_extension_schema_with_default_ns(self) -> XMPSchema:
        """
        Mirror of upstream ``createAndAddPDFAExtensionSchemaWithDefaultNS``.
        Installs a fresh :class:`PDFAExtensionSchema` (with ``rdf:about=""``
        and the default ``pdfaSchema`` / ``pdfaProperty`` / ``pdfaType``
        nested namespaces registered by the constructor) and returns it.
        Upstream creates unconditionally — we keep that behaviour.
        """
        from .pdfa_extension_schema import PDFAExtensionSchema

        schema = PDFAExtensionSchema(self)
        schema.set_about_as_simple("")
        self.add_schema(schema)
        return schema

    def create_and_add_pdfa_extension_schema_with_ns(
        self, namespaces: dict[str, str] | None = None
    ) -> XMPSchema:
        """
        Mirror of upstream
        ``createAndAddPDFAExtensionSchemaWithNS(Map<String, String>)``.
        Installs a fresh :class:`PDFAExtensionSchema` and, as upstream does
        since PDFBOX-6379 (``namespaces.forEach(pdfAExt::addNamespace)``),
        registers every ``namespace_uri -> prefix`` binding of
        ``namespaces`` on it. The default nested-struct namespaces
        (``pdfaSchema`` / ``pdfaProperty`` / ``pdfaType``) are still
        registered by the constructor, so they remain present even when the
        caller passes a custom map.
        """
        from .pdfa_extension_schema import PDFAExtensionSchema

        schema = PDFAExtensionSchema(self)
        schema.set_about_as_simple("")
        self.add_schema(schema)
        if namespaces:
            # upstream's map is keyed by namespace URI; pypdfbox's
            # ``XMPSchema.add_namespace`` takes ``(prefix, uri)``
            for key, value in namespaces.items():
                if ":" not in key and ":" in value:
                    # pypdfbox <= 2.6 took a prefix -> URI map. A prefix is
                    # an NCName (no colon) and a namespace URI always has a
                    # scheme colon, so the old shape is unambiguous.
                    warnings.warn(
                        "create_and_add_pdfa_extension_schema_with_ns() takes "
                        "a namespace URI -> prefix map, as upstream does; "
                        "prefix -> URI maps are deprecated and pypdfbox 3.0 "
                        "will not accept them",
                        DeprecationWarning,
                        stacklevel=2,
                    )
                    key, value = value, key
                schema.add_namespace(value, key)
        return schema

    # --- XMP Basic Job Ticket schema ----------------------------------

    def get_basic_job_ticket_schema(self) -> XMPSchema | None:
        """Mirror of upstream ``getBasicJobTicketSchema``."""
        from .xmp_basic_job_ticket_schema import XMPBasicJobTicketSchema

        return self.get_schema(XMPBasicJobTicketSchema)

    def create_and_add_basic_job_ticket_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``createAndAddBasicJobTicketSchema``: install a
        fresh :class:`XMPBasicJobTicketSchema` and return it. Upstream creates
        unconditionally; cluster #1 keeps that behavior so the method always
        returns a newly-built instance.
        """
        from .xmp_basic_job_ticket_schema import XMPBasicJobTicketSchema

        schema = XMPBasicJobTicketSchema(self)
        schema.set_about_as_simple("")
        self.add_schema(schema)
        return schema

    def add_xmp_basic_job_ticket_schema(self) -> XMPSchema:
        """
        Upstream-name-friendly alias used in pypdfbox cluster #1 to mirror the
        idempotent add pattern used by sibling schemas (returns the existing
        instance on repeat calls rather than stacking duplicates).
        """
        from .xmp_basic_job_ticket_schema import XMPBasicJobTicketSchema

        existing = self.get_schema(XMPBasicJobTicketSchema)
        if existing is not None:
            return existing
        return self.create_and_add_basic_job_ticket_schema()

    # --- XMP Paged-Text schema ----------------------------------------

    def get_page_text_schema(self) -> XMPSchema | None:
        """Mirror of upstream ``XMPMetadata.getPageTextSchema``."""
        from .xmp_paged_text_schema import XMPageTextSchema

        return self.get_schema(XMPageTextSchema)

    def create_and_add_page_text_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``createAndAddPageTextSchema``: install a fresh
        :class:`XMPageTextSchema` (with ``rdf:about=""``) and return it.
        Upstream creates unconditionally; cluster #1 keeps that behavior so
        the method always returns a newly-built instance.
        """
        from .xmp_paged_text_schema import XMPageTextSchema

        schema = XMPageTextSchema(self)
        schema.set_about_as_simple("")
        self.add_schema(schema)
        return schema

    # --- Photoshop schema ---------------------------------------------

    def get_photoshop_schema(self) -> XMPSchema | None:
        """Mirror of upstream ``XMPMetadata.getPhotoshopSchema``."""
        from .photoshop_schema import PhotoshopSchema

        return self.get_schema(PhotoshopSchema)

    def add_photoshop_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``addPhotoshopSchema``: install (or reuse) a
        :class:`PhotoshopSchema` and return it. Idempotent — repeat calls
        return the existing schema rather than stacking duplicates.
        """
        from .photoshop_schema import PhotoshopSchema

        existing = self.get_schema(PhotoshopSchema)
        if existing is not None:
            return existing
        schema = PhotoshopSchema(self)
        self.add_schema(schema)
        return schema

    def create_and_add_photoshop_schema(self) -> XMPSchema:
        """
        Upstream-compatible alias of :meth:`add_photoshop_schema`. Mirrors the
        ``createAndAdd*`` naming the upstream class uses for some of its
        schema accessors.
        """
        return self.add_photoshop_schema()

    # --- TIFF schema --------------------------------------------------

    def get_tiff_schema(self) -> XMPSchema | None:
        """Mirror of upstream ``XMPMetadata.getTiffSchema``."""
        from .tiff_schema import TiffSchema

        return self.get_schema(TiffSchema)

    def add_tiff_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``addTiffSchema``: install (or reuse) a
        :class:`TiffSchema` and return it. Idempotent — repeat calls return
        the existing schema rather than stacking duplicates.
        """
        from .tiff_schema import TiffSchema

        existing = self.get_schema(TiffSchema)
        if existing is not None:
            return existing
        schema = TiffSchema(self)
        self.add_schema(schema)
        return schema

    def create_and_add_tiff_schema(self) -> XMPSchema:
        """Upstream-compatible alias of :meth:`add_tiff_schema`."""
        return self.add_tiff_schema()

    # --- Exif schema --------------------------------------------------

    def get_exif_schema(self) -> XMPSchema | None:
        """Mirror of upstream ``XMPMetadata.getExifSchema``."""
        from .exif_schema import ExifSchema

        return self.get_schema(ExifSchema)

    def add_exif_schema(self) -> XMPSchema:
        """
        Mirror of upstream ``addExifSchema``: install (or reuse) an
        :class:`ExifSchema` and return it. Idempotent — repeat calls return
        the existing schema rather than stacking duplicates.
        """
        from .exif_schema import ExifSchema

        existing = self.get_schema(ExifSchema)
        if existing is not None:
            return existing
        schema = ExifSchema(self)
        self.add_schema(schema)
        return schema

    def create_and_add_exif_schema(self) -> XMPSchema:
        """Upstream-compatible alias of :meth:`add_exif_schema`."""
        return self.add_exif_schema()
