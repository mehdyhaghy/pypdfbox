import os
import re
import warnings
from enum import Enum
from io import BytesIO
from typing import IO, cast
from xml.etree import ElementTree as ET

from pypdfbox.util.xml_util import contains_doctype

from .adobe_pdf_schema import AdobePDFSchema
from .dublin_core_schema import DublinCoreSchema
from .exif_schema import ExifSchema
from .pdfa_extension_schema import PDFAExtensionSchema
from .pdfa_identification_schema import PDFAIdentificationSchema
from .pdfua_identification_schema import PDFUAIdentificationSchema
from .photoshop_schema import PhotoshopSchema
from .tiff_schema import TiffSchema
from .type import (
    AbstractStructuredType,
    ArrayProperty,
    Cardinality,
    CFAPatternType,
    ColorantType,
    DeviceSettingsType,
    DimensionsType,
    FlashType,
    FontType,
    JobType,
    LayerType,
    OECFType,
    ResourceEventType,
    ResourceRefType,
    TextType,
    ThumbnailType,
    VersionType,
)
from .type.pdfa_field_description_type import PDFAFieldType
from .type.pdfa_property_type import PDFAPropertyType
from .type.pdfa_schema_type import PDFASchemaType
from .type.pdfa_type_type import PDFATypeType
from .type.type_mapping import DEFINED_TYPE
from .xml.pdfa_extension_helper import _populate_schema_types
from .xmp_basic_job_ticket_schema import XMPBasicJobTicketSchema
from .xmp_basic_schema import XMPBasicSchema
from .xmp_media_management_schema import XMPMediaManagementSchema
from .xmp_metadata import RDF_NAMESPACE, XMPMetadata
from .xmp_paged_text_schema import XMPageTextSchema
from .xmp_rights_management_schema import XMPRightsManagementSchema
from .xmp_schema import X_DEFAULT, XMPSchema


class XmpParsingException(ValueError):
    """Raised when an XMP packet is malformed or cannot be parsed.

    Mirrors ``org.apache.xmpbox.xml.XmpParsingException`` (PDFBox 3.0.x): an
    ``ErrorType`` discriminator categorises the failure mode so callers can
    branch on the cause without parsing the message string. Constructing with
    only a message (no error type) is also supported for backward
    compatibility — ``error_type`` defaults to :attr:`ErrorType.UNDEFINED` in
    that case.
    """

    class ErrorType(Enum):
        """Mirrors upstream ``XmpParsingException.ErrorType``."""

        UNDEFINED = "Undefined"
        CONFIGURATION = "Configuration"
        XPACKET_BAD_START = "XpacketBadStart"
        XPACKET_BAD_END = "XpacketBadEnd"
        NO_ROOT_ELEMENT = "NoRootElement"
        NO_SCHEMA = "NoSchema"
        INVALID_PDFA_SCHEMA = "InvalidPdfaSchema"
        NO_TYPE = "NoType"
        INVALID_TYPE = "InvalidType"
        FORMAT = "Format"
        NO_VALUE_TYPE = "NoValueType"
        REQUIRED_PROPERTY = "RequiredProperty"
        INVALID_PREFIX = "InvalidPrefix"

    def __init__(
        self,
        error_or_message: XmpParsingException.ErrorType | str,
        message: str | None = None,
        cause: BaseException | None = None,
    ) -> None:
        if isinstance(error_or_message, XmpParsingException.ErrorType):
            error = error_or_message
            msg = "" if message is None else message
        else:
            # Backward-compatible single-message form: defaults to UNDEFINED.
            error = XmpParsingException.ErrorType.UNDEFINED
            msg = error_or_message
        super().__init__(msg)
        self._error_type = error
        if cause is not None:
            self.__cause__ = cause

    def get_error_type(self) -> XmpParsingException.ErrorType:
        """Returns the categorical error type (upstream ``getErrorType``)."""
        return self._error_type

    @property
    def error_type(self) -> XmpParsingException.ErrorType:
        """Pythonic accessor for :meth:`get_error_type`."""
        return self._error_type


# XML namespace constants used by the parser.
_RDF_NS = RDF_NAMESPACE
# Attribute deprecation warnings to the first caller outside pypdfbox.
_PACKAGE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_XML_NS = "http://www.w3.org/XML/1998/namespace"

# Built-in typed-array element registry.
#
# Mirrors upstream ``TypeMapping#getStructuredTypeName`` /
# ``PropertyType(card = Seq, type = Layer)`` lookups: when an
# ``rdf:Bag`` / ``rdf:Seq`` / ``rdf:Alt`` lives under a known
# ``(namespace, property-local-name)`` slot whose typed element class is
# registered here, the parser builds typed ``AbstractStructuredType``
# instances out of the ``rdf:li`` children and stores them inside an
# :class:`ArrayProperty` (with the appropriate cardinality), exactly the
# way upstream ``manageArray`` + ``parseLiElement`` would.
#
# Keys are ``(schema namespace URI, property local-name)``; values are
# ``(element class, cardinality)``. The element class must subclass
# :class:`AbstractStructuredType` and expose a ``_FIELD_TYPES`` mapping
# so :meth:`AbstractStructuredType.add_simple_property` knows how to wrap
# each child value. Unknown slots fall through to the legacy plain-list
# / plain-dict representation.
# The cardinality string is the literal name (``"Bag"`` / ``"Seq"`` /
# ``"Alt"``) rather than a :class:`Cardinality` enum member because the
# enum's ``Bag`` / ``Seq`` / ``Alt`` members share the same value
# (``True``) — Python collapses them into a single canonical alias,
# losing the per-flavour name lookup. The literal string survives that
# collapse.
_TYPED_ARRAY_REGISTRY: dict[
    tuple[str, str], tuple[type[AbstractStructuredType], str]
] = {
    (PhotoshopSchema.NAMESPACE, PhotoshopSchema.TEXT_LAYERS): (
        LayerType,
        "Seq",
    ),
    (XMPBasicSchema.NAMESPACE, XMPBasicSchema.THUMBNAILS): (
        ThumbnailType,
        "Alt",
    ),
}


# Built-in structured-list registry for schemas that keep array values as a
# plain Python ``list`` (rather than an :class:`ArrayProperty`). Each entry
# maps ``(schema namespace URI, property local-name)`` to the structured item
# class. Mirrors upstream ``manageArray`` + ``parseLiElement`` for the
# ``@PropertyType(type = <struct>, card = Bag/Seq)`` slots: each
# ``<rdf:li rdf:parseType="Resource">`` (or nested ``rdf:Description`` /
# attribute-form ``rdf:li``) becomes a typed instance; a plain-text ``rdf:li``
# stays a ``str`` (the shape the schema's string accessors store).
_TYPED_LIST_REGISTRY: dict[tuple[str, str], type[AbstractStructuredType]] = {
    (
        XMPMediaManagementSchema.NAMESPACE,
        XMPMediaManagementSchema.VERSIONS,
    ): VersionType,
    (
        XMPMediaManagementSchema.NAMESPACE,
        XMPMediaManagementSchema.HISTORY,
    ): ResourceEventType,
    (
        XMPMediaManagementSchema.NAMESPACE,
        XMPMediaManagementSchema.MANIFEST,
    ): ResourceRefType,
    (XMPageTextSchema.NAMESPACE, XMPageTextSchema.FONTS): FontType,
    (XMPageTextSchema.NAMESPACE, XMPageTextSchema.COLORANTS): ColorantType,
    (XMPBasicJobTicketSchema.NAMESPACE, XMPBasicJobTicketSchema.JOB_REF): JobType,
    (PDFAExtensionSchema.NAMESPACE, PDFAExtensionSchema.SCHEMAS): PDFASchemaType,
}


# Array-valued fields inside structured types. Mirrors the upstream
# ``@PropertyType(type = <struct>, card = Seq)`` field declarations on
# ``PDFASchemaType`` (``property`` / ``valueType``) and ``PDFATypeType``
# (``field``): when ``parseLiDescription`` meets such a field it builds an
# ``ArrayProperty`` of typed structures (upstream ``manageArray`` inside a
# structure). Keys are ``(owning structured class, field local-name)``;
# values are ``(item structured class, cardinality name)``.
_NESTED_STRUCT_ARRAY_REGISTRY: dict[
    tuple[type[AbstractStructuredType], str],
    tuple[type[AbstractStructuredType], str],
] = {
    (PDFASchemaType, PDFASchemaType.PROPERTY): (PDFAPropertyType, "Seq"),
    (PDFASchemaType, PDFASchemaType.VALUE_TYPE): (PDFATypeType, "Seq"),
    (PDFATypeType, PDFATypeType.FIELD): (PDFAFieldType, "Seq"),
}


# Array-valued fields inside structured types whose items are simple values.
# Mirrors the ``@PropertyType(type = <simple>, card = Seq)`` declarations of
# the EXIF structures; the item type comes from ``_FIELD_TYPES``.
_NESTED_SIMPLE_ARRAY_FIELDS: frozenset[
    tuple[type[AbstractStructuredType], str]
] = frozenset(
    {
        (CFAPatternType, CFAPatternType.VALUES),
        (OECFType, OECFType.NAMES),
        (OECFType, OECFType.VALUES),
        (DeviceSettingsType, DeviceSettingsType.SETTINGS),
    }
)


# Structure-valued fields inside structured types (upstream
# ``@PropertyType(type = <struct>, card = Simple)`` on a structured type).
_NESTED_STRUCT_REGISTRY: dict[
    tuple[type[AbstractStructuredType], str], type[AbstractStructuredType]
] = {
    (VersionType, VersionType.EVENT): ResourceEventType,
}


# Built-in single (non-array) structured-type registry.
#
# Mirrors upstream ``createProperty`` → ``manageStructuredType`` (line 520):
# a ``Cardinality.Simple`` property whose declared type is structured (e.g.
# ``xmpMM:DerivedFrom`` is a ``Types.ResourceRef`` / ``Cardinality.Simple``)
# is serialized as ``<wrapper rdf:parseType="Resource">…children…</wrapper>``
# (the children carry the struct's typed fields). Upstream parses these via
# ``parseLiDescription`` into a single typed ``AbstractStructuredType`` and
# stores it on the schema under the property's local name.
#
# Keys are ``(schema namespace URI, property local-name)``; values are the
# structured element class (which must subclass
# :class:`AbstractStructuredType` and expose a ``_FIELD_TYPES`` mapping so
# :meth:`AbstractStructuredType.add_simple_property` knows how to wrap each
# child value). Unknown slots fall through to the legacy text representation.
_TYPED_STRUCT_REGISTRY: dict[tuple[str, str], type[AbstractStructuredType]] = {
    (
        XMPMediaManagementSchema.NAMESPACE,
        XMPMediaManagementSchema.DERIVED_FROM,
    ): ResourceRefType,
    (
        XMPMediaManagementSchema.NAMESPACE,
        XMPMediaManagementSchema.MANAGED_FROM,
    ): ResourceRefType,
    (
        XMPMediaManagementSchema.NAMESPACE,
        XMPMediaManagementSchema.RENDITION_OF,
    ): ResourceRefType,
    (XMPageTextSchema.NAMESPACE, XMPageTextSchema.MAX_PAGE_SIZE): DimensionsType,
    (ExifSchema.NAMESPACE, ExifSchema.OECF): OECFType,
    (ExifSchema.NAMESPACE, ExifSchema.SPATIAL_FREQUENCY_RESPONSE): OECFType,
    (ExifSchema.NAMESPACE, ExifSchema.CFA_PATTERN): CFAPatternType,
    (ExifSchema.NAMESPACE, ExifSchema.CFA_PATTERN_TYPE): CFAPatternType,
    (ExifSchema.NAMESPACE, ExifSchema.FLASH): FlashType,
    (
        ExifSchema.NAMESPACE,
        ExifSchema.DEVICE_SETTING_DESCRIPTION,
    ): DeviceSettingsType,
}


# Built-in schema dispatch table: namespace URI -> XMPSchema subclass.
_SCHEMA_REGISTRY: dict[str, type[XMPSchema]] = {
    DublinCoreSchema.NAMESPACE: DublinCoreSchema,
    XMPBasicSchema.NAMESPACE: XMPBasicSchema,
    PDFAIdentificationSchema.NAMESPACE: PDFAIdentificationSchema,
    PDFUAIdentificationSchema.NAMESPACE: PDFUAIdentificationSchema,
    PDFAExtensionSchema.NAMESPACE: PDFAExtensionSchema,
    XMPMediaManagementSchema.NAMESPACE: XMPMediaManagementSchema,
    XMPRightsManagementSchema.NAMESPACE: XMPRightsManagementSchema,
    XMPageTextSchema.NAMESPACE: XMPageTextSchema,
    PhotoshopSchema.NAMESPACE: PhotoshopSchema,
    AdobePDFSchema.NAMESPACE: AdobePDFSchema,
    TiffSchema.NAMESPACE: TiffSchema,
    ExifSchema.NAMESPACE: ExifSchema,
    XMPBasicJobTicketSchema.NAMESPACE: XMPBasicJobTicketSchema,
}


# Built-in typed-property cardinality registry.
#
# Maps ``(schema namespace URI, property local-name)`` -> expected
# :class:`Cardinality` for the property's XML shape. Upstream
# ``TypeMapping#getSpecifiedPropertyType`` plus the schema's
# ``PropertiesDescription`` populate the equivalent table from
# ``@PropertyType`` annotations on each schema's ``public static final``
# property constants. We hand-mirror the subset upstream's
# ``DomXmpParser`` actually consults during the array/structure-shape
# validation pass (see upstream ``createProperty`` line 436 and
# ``manageArray`` line 569).
#
# When a property in this registry is encountered, the parser confirms
# the actual XML shape matches the declared cardinality:
#
#   * ``Cardinality.Simple`` — must be bare text (str) or an
#     ``rdf:resource`` attribute; rdf:Bag/rdf:Seq/rdf:Alt container is
#     a mismatch.
#   * ``Cardinality.Alt``   — must be wrapped in ``<rdf:Alt>`` (LangAlt).
#     Anything else (bare Text, Bag, Seq) is a mismatch.
#   * ``Cardinality.Bag``   — must be wrapped in ``<rdf:Bag>``. Alt/Seq
#     are tolerated in lenient mode but raise in strict mode.
#   * ``Cardinality.Seq``   — must be wrapped in ``<rdf:Seq>``. Alt/Bag
#     are tolerated in lenient mode but raise in strict mode.
#
# Mismatches always raise :class:`XmpParsingException` (INVALID_TYPE),
# matching upstream's "Invalid array definition, expecting … and found …"
# message format. The strict / lenient flag only affects the message
# routing for properties NOT in this registry (those still flow through
# ``_validate_strict_property`` and the ``KNOWN_PROPERTIES`` allow-list).
_TYPED_PROPERTY_REGISTRY: dict[tuple[str, str], Cardinality] = {
    # Dublin Core — see upstream ``DublinCoreSchema`` @PropertyType lines.
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.TITLE): Cardinality.Alt,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.DESCRIPTION): Cardinality.Alt,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.RIGHTS): Cardinality.Alt,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.CREATOR): Cardinality.Seq,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.DATE): Cardinality.Seq,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.CONTRIBUTOR): Cardinality.Bag,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.PUBLISHER): Cardinality.Bag,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.SUBJECT): Cardinality.Bag,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.LANGUAGE): Cardinality.Bag,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.RELATION): Cardinality.Bag,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.TYPE): Cardinality.Bag,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.COVERAGE): Cardinality.Simple,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.FORMAT): Cardinality.Simple,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.IDENTIFIER): Cardinality.Simple,
    (DublinCoreSchema.NAMESPACE, DublinCoreSchema.SOURCE): Cardinality.Simple,
    # XMP Basic — Advisory + Identifier are Bag<Text>/Bag<XPath>.
    (XMPBasicSchema.NAMESPACE, XMPBasicSchema.ADVISORY): Cardinality.Bag,
    (XMPBasicSchema.NAMESPACE, XMPBasicSchema.IDENTIFIER): Cardinality.Bag,
    # XMP Rights Management — UsageTerms is LangAlt; Owner is Bag.
    (XMPRightsManagementSchema.NAMESPACE, "UsageTerms"): Cardinality.Alt,
    (XMPRightsManagementSchema.NAMESPACE, "Owner"): Cardinality.Bag,
    # Adobe PDF — Keywords/PDFVersion/Producer are Simple Text.
    (AdobePDFSchema.NAMESPACE, AdobePDFSchema.KEYWORDS): Cardinality.Simple,
    (AdobePDFSchema.NAMESPACE, AdobePDFSchema.PDF_VERSION): Cardinality.Simple,
    (AdobePDFSchema.NAMESPACE, AdobePDFSchema.PRODUCER): Cardinality.Simple,
    # Photoshop — DocumentAncestors is Bag.
    (PhotoshopSchema.NAMESPACE, PhotoshopSchema.DOCUMENT_ANCESTORS): Cardinality.Bag,
    (PhotoshopSchema.NAMESPACE, PhotoshopSchema.TEXT_LAYERS): Cardinality.Seq,
}


# Match the <?xpacket begin="..." id="..." ?> processing instruction. Whitespace
# and attribute order are intentionally permissive; real packets are not always
# emitted in the canonical serializer order.
_XPACKET_BEGIN_RE = re.compile(
    rb"<\?xpacket\b(?=[^?]*\bbegin\s*=)(?=[^?]*\bid\s*=)([^?]*)\?>",
    re.DOTALL,
)
_XPACKET_ATTR_RE = re.compile(
    rb"\b(begin|id|bytes|encoding)\s*=\s*([\"'])(.*?)\2",
    re.DOTALL,
)
_XPACKET_END_RE = re.compile(rb"<\?xpacket\s+end\s*=\s*[\"']([^\"']*)[\"']\s*\?>")
# Fallback for an end PI the strict form above does not recognise (e.g. a bare
# ``<?xpacket end=?>``): capture the raw PI data so it can be validated the
# way upstream ``parseEndPacket`` validates ``ProcessingInstruction.getData()``.
_XPACKET_END_LOOSE_RE = re.compile(rb"<\?xpacket\s+(end\b(?:(?!\?>).)*)\?>", re.DOTALL)


def _parse_end_packet_data(data: str) -> str:
    """Validate xpacket end PI data; shared by ``parse_end_packet``."""
    if not data.startswith("end="):
        raise XmpParsingException(
            XmpParsingException.ErrorType.XPACKET_BAD_END,
            "Expected xpacket 'end' attribute (must be present and placed in first)",
        )
    # PDFBOX-6334: data too short to hold ``end='X'`` (e.g. a bare
    # ``end=``) is a bad end value, not an out-of-range index.
    if len(data) < 7:
        raise XmpParsingException(
            XmpParsingException.ErrorType.XPACKET_BAD_END,
            "Expected xpacket 'end' attribute with value 'r' or 'w'",
        )
    end_char = data[5]
    if end_char not in ("r", "w"):
        raise XmpParsingException(
            XmpParsingException.ErrorType.XPACKET_BAD_END,
            "Expected xpacket 'end' attribute with value 'r' or 'w'",
        )
    return end_char


def _strip_qname(tag: str) -> tuple[str, str]:
    """Split an ``ElementTree`` qualified-name ``{ns}local`` into (ns, local)."""
    if tag.startswith("{"):
        end = tag.find("}")
        return tag[1:end], tag[end + 1 :]
    return "", tag


def _parse_xpacket_attributes(raw_attrs: bytes) -> dict[str, str]:
    return {
        name.decode("ascii"): value.decode("utf-8", errors="replace")
        for name, _quote, value in _XPACKET_ATTR_RE.findall(raw_attrs)
    }


class DomXmpParser:
    """
    Read-only XMP packet parser.

    Ported (subset) from ``org.apache.xmpbox.xml.DomXmpParser`` (PDFBox 3.0).
    Backed by the Python stdlib ``xml.etree.ElementTree``; no external XML
    dependency is added (see the project's library policy / PRD §3.7).

    Behavior:

      * Accepts ``bytes``, ``bytearray``, ``str``, or any binary stream.
      * Strips the leading ``<?xpacket begin="..." id="..."?>`` processing
        instruction, captures its values onto the returned :class:`XMPMetadata`,
        and strips the trailing ``<?xpacket end="..."?>``. The bare RDF/XML
        between these is what gets handed to ElementTree, which mirrors how
        upstream extracts the packet before calling its DOM builder.
      * Walks every ``rdf:Description`` block. Each block's namespace
        attributes drive schema dispatch via :data:`_SCHEMA_REGISTRY`; unknown
        namespaces fall back to a plain :class:`XMPSchema`.
      * For each schema, both attribute-form properties (``dc:format="…"``)
        and element-form properties (``<dc:title>…</dc:title>``) are extracted.
        ``rdf:Bag`` / ``rdf:Seq`` / ``rdf:Alt`` collections become Python
        ``list[str]`` / ``list[str]`` / ``dict[str, str]`` (lang-keyed).
    """

    def __init__(self) -> None:
        # Upstream DomXmpParser exposes a strict-parsing toggle and a
        # throw-on-invalid-xmp toggle. Strict mode currently enforces known
        # property names on schemas that expose a ``KNOWN_PROPERTIES`` surface.
        self._strict_parsing: bool = True
        self._throw_exception_on_invalid_xmp: bool = False
        # namespace URI -> property names declared for it by the packet's
        # ``pdfaExtension:schemas`` (rebuilt on every ``parse``).
        self._extension_properties: dict[str, set[str]] = {}
        # namespace URI -> first prefix the packet binds to it ("" for a
        # default namespace); rebuilt on every ``parse``.
        self._namespace_prefixes: dict[str, str] = {}

    # ------------------------------------------------------------------
    # public API (upstream-named entry points)
    # ------------------------------------------------------------------

    def parse(
        self, source: bytes | bytearray | memoryview | str | IO[bytes]
    ) -> XMPMetadata:
        raw = self._read_bytes(source)
        body, xpacket_begin, xpacket_id, xpacket_bytes, xpacket_encoding, xpacket_end = (
            self._extract_packet(raw)
        )
        namespace_prefixes = self._collect_namespace_prefixes(body)
        self._namespace_prefixes = namespace_prefixes

        # Trailing <?xpacket end="r|w"?> validation. Upstream's
        # ``parseEndPacket`` (DomXmpParser line 921) only honours the marker
        # values "r" (read-only) and "w" (writable); any other value raises
        # ``XpacketBadEnd``. This is a structural check, not gated by strict /
        # lenient mode, so a malformed end marker fails in both arms (mirrors
        # the live xmpbox oracle). A wholly absent end PI is tolerated here
        # (``xpacket_end`` is None) — see CHANGES.md (wave 1545) for the
        # missing-end-PI leniency divergence pinned both-sides.
        if xpacket_end is not None and xpacket_end not in ("r", "w"):
            raise XmpParsingException(
                XmpParsingException.ErrorType.XPACKET_BAD_END,
                "Expected xpacket 'end' attribute with value 'r' or 'w'",
            )

        # An XMP packet must not carry a DTD (ISO 16684-1 §7.3.2). Reject any
        # DOCTYPE before handing the bytes to ElementTree's expat parser, which
        # would otherwise expand internal entities ("billion laughs" DoS) /
        # resolve external entities (XXE) on untrusted metadata.
        if contains_doctype(body):
            # Upstream configures its DocumentBuilder with
            # ``disallow-doctype-decl=true``; a DOCTYPE therefore surfaces as a
            # SAXException during the DOM build, which ``parse`` wraps as
            # ``ErrorType.Undefined`` ("Failed to parse: ...", DomXmpParser
            # line 140) — not a FORMAT error. Mirror that so the error-type
            # token matches the oracle.
            raise XmpParsingException(
                XmpParsingException.ErrorType.UNDEFINED,
                "Failed to parse: XMP packet must not contain a DOCTYPE declaration",
            )

        try:
            # ``fromstring`` accepts bytes; the XML declaration's encoding is
            # honored by the underlying expat parser.
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            # Any XML-level parse failure (malformed / truncated / not-XML /
            # empty input) is wrapped by upstream's ``parse`` as
            # ``ErrorType.Undefined`` ("Failed to parse: ...", DomXmpParser
            # line 140), since the SAXException never reaches the structural
            # FORMAT checks. Mirror the upstream error-type discriminator.
            raise XmpParsingException(
                XmpParsingException.ErrorType.UNDEFINED,
                f"Failed to parse: {exc}",
            ) from exc

        rdf = self._find_rdf_root(root)
        if rdf is None:
            raise XmpParsingException(
                XmpParsingException.ErrorType.NO_ROOT_ELEMENT,
                "no rdf:RDF element found in XMP packet",
            )

        metadata = XMPMetadata(
            xpacket_begin=xpacket_begin,
            xpacket_id=xpacket_id,
            xpacket_bytes=xpacket_bytes,
            xpacket_encoding=xpacket_encoding,
            xpacket_end=xpacket_end if xpacket_end is not None else "w",
        )

        # Upstream parses the ``pdfaExtension:schemas`` declarations before
        # any other property (``parseSchemaExtensions`` +
        # ``PdfaExtensionHelper.populateSchemaMapping``) so properties the
        # packet declares there are known in strict mode, wherever the
        # extension block sits in the packet.
        self._extension_properties = self._collect_extension_properties(
            rdf, metadata, self._default_namespace_schemas(body, rdf)
        )

        # Group rdf:Description elements by namespace so a packet that splits a
        # single schema across multiple Descriptions still yields one schema
        # per namespace (this is how PDFBOX-5976 is shaped).
        per_ns: dict[str, XMPSchema] = {}
        for desc in rdf.findall(f"{{{_RDF_NS}}}Description"):
            self._merge_description(desc, metadata, per_ns, namespace_prefixes)

        for schema in per_ns.values():
            metadata.add_schema(schema)
        return metadata

    def parse_input(
        self, source: bytes | bytearray | memoryview | str | IO[bytes]
    ) -> XMPMetadata:
        """Upstream alias for :meth:`parse`."""
        return self.parse(source)

    # ------------------------------------------------------------------
    # strict-parsing toggle.
    #
    # Strict mode (the upstream default) enforces three additional
    # validations:
    #   * the schema's ``KNOWN_PROPERTIES`` allow-list (existing);
    #   * the typed-property registry cardinality match
    #     (``_validate_element_form_cardinality`` /
    #     ``_validate_attribute_form_cardinality``);
    #   * the rdf-namespace gate on ``parseType="Resource"``
    #     (``_validate_parse_type_namespace``).
    # Lenient mode (``set_strict_parsing(False)``) tolerates every
    # mismatch the parser can still round-trip safely; only structural
    # / format errors that prevent loading the packet still raise.
    # ------------------------------------------------------------------

    def set_strict_parsing(self, b: bool) -> None:
        """Toggle strict parsing."""
        self._strict_parsing = bool(b)

    def is_strict_parsing(self) -> bool:
        """Return the current strict-parsing flag."""
        return self._strict_parsing

    def set_throw_exception_on_invalid_xmp(self, b: bool) -> None:
        """Upstream alias for :meth:`set_strict_parsing`."""
        self.set_strict_parsing(b)

    def is_throw_exception_on_invalid_xmp(self) -> bool:
        """Upstream alias for :meth:`is_strict_parsing`."""
        return self.is_strict_parsing()

    # ------------------------------------------------------------------
    # namespace registry introspection
    # ------------------------------------------------------------------

    def get_namespace_table(self) -> dict[str, str]:
        """
        Return the namespace prefix → URI map currently registered with the
        parser. Mirrors ``DomXmpParser#getNamespaceTable`` in upstream.
        """
        table: dict[str, str] = {
            "rdf": _RDF_NS,
            "xml": _XML_NS,
        }
        for ns_uri, schema_cls in _SCHEMA_REGISTRY.items():
            prefix = getattr(schema_cls, "PREFERRED_PREFIX", None)
            if prefix:
                table[prefix] = ns_uri
        return table

    # ------------------------------------------------------------------
    # upstream-named aliases for internal element parsers
    # ------------------------------------------------------------------

    def parse_describe_element(
        self,
        desc: ET.Element,
        metadata: XMPMetadata,
        per_ns: dict[str, XMPSchema] | None = None,
    ) -> dict[str, XMPSchema]:
        """
        Upstream-named entry point that parses a single ``rdf:Description``
        element into the supplied ``per_ns`` accumulator (created lazily if
        omitted). Returns the accumulator so callers can chain.
        """
        if per_ns is None:
            per_ns = {}
        self._merge_description(desc, metadata, per_ns, {})
        return per_ns

    def parse_property(self, element: ET.Element) -> object:
        """
        Upstream alias for the internal property-value parser. Returns a
        ``str``, ``list[str]`` (Bag/Seq), or ``dict[str, str]`` (Alt).
        """
        return self._parse_property_value(element)

    # ------------------------------------------------------------------
    # internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _read_bytes(source: bytes | bytearray | memoryview | str | IO[bytes]) -> bytes:
        if isinstance(source, (bytes, bytearray, memoryview)):
            return bytes(source)
        if isinstance(source, str):
            return source.encode("utf-8")
        # Treat as a binary file-like object.
        data = source.read()
        if isinstance(data, str):
            return data.encode("utf-8")
        return bytes(data)

    @staticmethod
    def _extract_packet(
        raw: bytes,
    ) -> tuple[bytes, str | None, str | None, str | None, str | None, str | None]:
        """
        Pull out the xpacket envelope. Returns the inner body plus the four
        xpacket attributes (begin/id/bytes/encoding) and the trailing end value.
        If no xpacket PI is present (some PDFs embed bare RDF), the input is
        returned unchanged.
        """
        body = raw.lstrip(b"\xef\xbb\xbf").lstrip()
        begin_match = _XPACKET_BEGIN_RE.search(body)
        xpacket_begin: str | None = None
        xpacket_id: str | None = None
        xpacket_bytes: str | None = None
        xpacket_encoding: str | None = None
        xpacket_end: str | None = None

        if begin_match:
            attrs = _parse_xpacket_attributes(begin_match.group(1))
            xpacket_begin = attrs.get("begin")
            xpacket_id = attrs.get("id")
            xpacket_bytes = attrs.get("bytes")
            xpacket_encoding = attrs.get("encoding")
            body = body[begin_match.end() :]

        end_match = _XPACKET_END_RE.search(body)
        if end_match:
            xpacket_end = end_match.group(1).decode("utf-8", errors="replace")
            body = body[: end_match.start()]
        else:
            loose_match = _XPACKET_END_LOOSE_RE.search(body)
            if loose_match:
                # Raises XpacketBadEnd for malformed data (PDFBOX-6334).
                xpacket_end = _parse_end_packet_data(
                    loose_match.group(1).decode("utf-8", errors="replace")
                )
                body = body[: loose_match.start()]

        return body.strip(), xpacket_begin, xpacket_id, xpacket_bytes, xpacket_encoding, xpacket_end

    @staticmethod
    def _find_rdf_root(root: ET.Element) -> ET.Element | None:
        ns, local = _strip_qname(root.tag)
        if ns == _RDF_NS and local == "RDF":
            return root
        # x:xmpmeta wrapper case: the rdf:RDF lives one level down.
        rdf = root.find(f"{{{_RDF_NS}}}RDF")
        return rdf

    @staticmethod
    def _collect_namespace_prefixes(body: bytes) -> dict[str, str]:
        """
        Return namespace URI -> first prefix seen in the packet.

        ``ElementTree`` expands element names to ``{uri}local`` and drops the
        source ``xmlns`` declarations from ``Element.attrib``. The parser needs
        this side table for fallback schemas whose prefixes are not known ahead
        of time.
        """
        prefixes: dict[str, str] = {}
        try:
            for _event, ns in ET.iterparse(BytesIO(body), events=("start-ns",)):
                prefix, uri = cast("tuple[str, str]", ns)
                prefixes.setdefault(uri, prefix)
        except ET.ParseError:
            # Preserve the main parse path's existing FORMAT exception message.
            return {}
        return prefixes

    @staticmethod
    def _default_namespace_schemas(body: bytes, rdf: ET.Element) -> set[int]:
        """Return the ids of the ``schemas`` elements in ``rdf`` that use a
        default namespace instead of a prefix (PDFBOX-5835 packets).

        Upstream ``isSchemaExtensionProperty`` compares the prefix, so it does
        not validate these blocks. ``ElementTree`` drops prefixes, hence the
        second pass over ``body``.
        """
        tag = f"{{{PDFAExtensionSchema.NAMESPACE}}}{PDFAExtensionSchema.SCHEMAS}"
        elements = list(rdf.iter(tag))
        if not elements:
            return set()
        scope: list[tuple[str, str]] = []
        unprefixed: list[bool] = []
        for event, item in ET.iterparse(
            BytesIO(body), events=("start", "start-ns", "end-ns")
        ):
            if event == "start-ns":
                scope.append(cast("tuple[str, str]", item))
            elif event == "end-ns":
                scope.pop()
            elif item.tag == tag:
                unprefixed.append(
                    next(
                        prefix
                        for prefix, uri in reversed(scope)
                        if uri == PDFAExtensionSchema.NAMESPACE
                    )
                    == ""
                )
        return {
            id(element)
            for element, default in zip(elements, unprefixed, strict=False)
            if default
        }

    def _merge_description(
        self,
        desc: ET.Element,
        metadata: XMPMetadata,
        per_ns: dict[str, XMPSchema],
        namespace_prefixes: dict[str, str],
    ) -> None:
        about = desc.get(f"{{{_RDF_NS}}}about", "")

        # Attribute-form properties: every attribute on the rdf:Description
        # whose namespace is not RDF and not XML is a simple text property on
        # the schema for that namespace.
        for qname, value in desc.attrib.items():
            ns, local = _strip_qname(qname)
            if ns in ("", _RDF_NS, _XML_NS):
                continue
            schema = self._schema_for(
                ns, local, desc, metadata, per_ns, about, namespace_prefixes
            )
            self._validate_strict_property(schema, ns, local)
            # Attribute-form is shorthand for Simple text. If the registry
            # says this property is an array (Alt/Bag/Seq), upstream rejects
            # the shorthand outright; treat that as INVALID_TYPE in strict
            # mode and silently coerce to text otherwise.
            self._validate_attribute_form_cardinality(ns, local)
            schema.set_text_property_value(local, value)

        # Element-form properties: each direct child whose namespace is not RDF
        # is a property on the schema for that namespace.
        for child in desc:
            ns, local = _strip_qname(child.tag)
            if ns == _RDF_NS:
                continue
            # Reserved-namespace dispatch: ``xml:*`` cannot host XMP property
            # elements (it is reserved by the XML spec for attributes like
            # ``xml:lang``, ``xml:space``). Upstream distinguishes this from
            # an unknown-schema and rejects via ``NoSchema``; lenient mode
            # silently drops the element to match upstream's recovery path.
            if self._reject_reserved_namespace_as_property(ns, local):
                continue
            schema = self._schema_for(
                ns, local, desc, metadata, per_ns, about, namespace_prefixes
            )
            self._validate_strict_property(schema, ns, local)
            # Reject non-rdf-namespaced ``parseType`` attributes on typed
            # properties (testBadInner): the only honoured parseType lives
            # in the rdf namespace; ``xmpMM:parseType="Resource"`` etc.
            # silently dropped upstream content and is rejected.
            self._validate_parse_type_namespace(child, ns, local)
            # Typed-array path: if this (namespace, local-name) slot has a
            # registered structured element type, port upstream
            # ``manageArray`` + ``parseLiElement`` and install an
            # :class:`ArrayProperty` of typed instances on the schema. Falls
            # back to the legacy plain-list / plain-dict path when no entry
            # is registered or the element shape doesn't match.
            typed_array = self._try_parse_typed_array(child, ns, local, schema)
            if typed_array is not None:
                typed_array.set_property_name(local)
                # ``ArrayProperty`` does not expose ``get_value`` so the
                # generic ``XMPSchema.add_property`` duck-typing path
                # rejects it. Write through the internal slot directly,
                # matching the way typed setters (e.g.
                # ``PhotoshopSchema.set_text_layers_property``) install an
                # array under the upstream local name.
                schema._properties[local] = typed_array
                continue
            typed_list = self._try_parse_typed_list(child, ns, local, schema)
            if typed_list is not None:
                schema._properties[local] = typed_list
                self._record_parsed_cardinality(schema, child, local)
                continue
            # Single structured-type path: a ``Cardinality.Simple`` property
            # whose declared type is structured (e.g. ``xmpMM:DerivedFrom``)
            # is serialized as ``parseType="Resource"`` with the struct's
            # typed fields as children. Port upstream ``manageStructuredType``
            # + ``parseLiDescription`` and install the typed instance.
            typed_struct = self._try_parse_typed_struct(child, ns, local, schema)
            if typed_struct is not None:
                typed_struct.set_property_name(local)
                schema._properties[local] = typed_struct
                continue
            self._validate_defined_type_fields(
                child, ns, local, metadata, namespace_prefixes
            )
            parsed_value = self._parse_property_value(child)
            self._validate_element_form_cardinality(child, ns, local, parsed_value)
            self._assign(schema, local, parsed_value)
            # Record the parsed container kind so a Bag/Seq/Alt round-trips as
            # the *same* container even for unknown-schema properties whose
            # cardinality is not declared in ``_FIELD_CARDINALITIES``. Upstream
            # ``DomXmpParser`` stores the ``ArrayProperty`` with its parsed
            # ``Cardinality`` directly; the flat-dict storage here would
            # otherwise lose the distinction and re-serialize every list as
            # ``rdf:Bag`` (PDFBOX container-shape divergence).
            self._record_parsed_cardinality(schema, child, local)

    @staticmethod
    def _record_parsed_cardinality(
        schema: XMPSchema, child: ET.Element, local: str
    ) -> None:
        """Persist the container kind (Bag/Seq/Alt) a property was parsed with.

        Looks at the ``rdf:Bag`` / ``rdf:Seq`` / ``rdf:Alt`` wrapper under
        ``child`` and records the matching :class:`Cardinality` on the schema
        so :class:`XmpSerializer` re-emits the identical container element on
        round-trip. No-op for simple (non-array) properties and for schemas
        that don't expose the recorder hook.
        """
        recorder = getattr(schema, "set_parsed_array_cardinality", None)
        if recorder is None:
            return
        container = DomXmpParser._find_rdf_container(child)
        if container is None:
            return
        _ns, container_local = _strip_qname(container.tag)
        # ``_find_rdf_container`` only returns Bag/Seq/Alt children, so the
        # ``getattr`` below always resolves to a Cardinality member.
        cardinality = getattr(Cardinality, container_local, None)
        if cardinality is not None:
            recorder(local, cardinality)

    def _expected_cardinality(self, ns: str, local: str) -> Cardinality | None:
        """Return the declared cardinality for ``(ns, local)`` if known.

        Mirrors upstream ``TypeMapping#getSpecifiedPropertyType`` →
        ``PropertyType.card`` lookup. Used by the array/structure shape
        validation pass to detect ``rdf:Alt`` vs ``rdf:Text`` mismatches
        the way upstream's ``DomXmpParser`` does.
        """
        return _TYPED_PROPERTY_REGISTRY.get((ns, local))

    def _validate_attribute_form_cardinality(self, ns: str, local: str) -> None:
        """Reject attribute-shorthand for declared-array properties.

        Upstream raises ``XmpParsingException`` when a property declared
        as ``Bag``/``Seq``/``Alt`` is presented in attribute-shorthand form
        (which only carries a single text value). Lenient mode tolerates
        the shorthand by coercing to text.
        """
        expected = self._expected_cardinality(ns, local)
        if expected is None or expected is Cardinality.Simple:
            return
        if not self._strict_parsing:
            return
        raise XmpParsingException(
            XmpParsingException.ErrorType.INVALID_TYPE,
            f"Invalid array definition, expecting {expected.value} and "
            f"found Text [namespace={ns}; name={local}]",
        )

    def _validate_parse_type_namespace(
        self, element: ET.Element, ns: str, local: str
    ) -> None:
        """Reject non-rdf-namespaced ``parseType="Resource"`` attributes.

        Mirrors upstream ``testBadInner`` (line 1150) — when a structured
        property carries ``xmpMM:parseType="Resource"`` (or any other
        non-rdf-namespaced ``parseType``), upstream fails because only
        ``rdf:parseType="Resource"`` is honoured; the child element list
        is treated as untyped, and the structured-type validator then
        complains about the unexpected child shape.
        """
        for qname in element.attrib:
            attr_ns, attr_local = _strip_qname(qname)
            if attr_local != "parseType":
                continue
            if attr_ns == _RDF_NS:
                continue
            if attr_ns in ("", _XML_NS):
                # Unprefixed parseType is also invalid but the existing
                # ElementTree round-trip never produces an unprefixed
                # ``parseType`` because all qnames carry their declared
                # namespace.
                continue
            # Non-rdf parseType: strict mode raises with the upstream
            # "inner element should contain child elements" shape;
            # lenient mode just ignores the attribute.
            if not self._strict_parsing:
                return
            raise XmpParsingException(
                XmpParsingException.ErrorType.INVALID_TYPE,
                f"inner element should contain child elements : "
                f"unexpected parseType attribute in namespace "
                f"'{attr_ns}' on {ns}:{local}",
            )

    def _validate_element_form_cardinality(
        self,
        element: ET.Element,  # reserved for future shape detail
        ns: str,
        local: str,
        parsed_value: object,
    ) -> None:
        """Validate the actual XML shape against the declared cardinality.

        Walks the registry; if ``(ns, local)`` has a declared cardinality
        and the parsed value's shape doesn't match (e.g. dc:title declared
        ``Alt`` but parsed as a bare ``str``), raise INVALID_TYPE in
        strict mode. Lenient mode silently accepts the mismatch.

        Cardinality → expected ``parsed_value`` shape mapping:
          * ``Simple`` — ``str`` (text node or ``rdf:resource`` attribute).
          * ``Alt``    — ``dict`` (LangAlt: lang → value).
          * ``Bag``    — ``list``.
          * ``Seq``    — ``list``.
        """
        expected = self._expected_cardinality(ns, local)
        if expected is None:
            return
        if expected is Cardinality.Simple:
            actual_shape = "Text" if isinstance(parsed_value, str) else (
                "Alt" if isinstance(parsed_value, dict) else "Array"
            )
            if isinstance(parsed_value, str):
                return
            if not self._strict_parsing:
                return
            raise XmpParsingException(
                XmpParsingException.ErrorType.INVALID_TYPE,
                f"Invalid array definition, expecting Simple and "
                f"found {actual_shape} [namespace={ns}; name={local}]",
            )
        if expected is Cardinality.Alt:
            if isinstance(parsed_value, dict):
                return
            actual_shape = (
                "Text"
                if isinstance(parsed_value, str)
                else "Bag/Seq"
                if isinstance(parsed_value, list)
                else "Resource"
            )
            if not self._strict_parsing:
                return
            raise XmpParsingException(
                XmpParsingException.ErrorType.INVALID_TYPE,
                f"Invalid array definition, expecting Alt and "
                f"found {actual_shape} [namespace={ns}; name={local}]",
            )
        # Bag / Seq: list is required. Alt (dict) and bare Text (str)
        # are mismatches; in strict mode raise, in lenient mode tolerate.
        if isinstance(parsed_value, list):
            return
        if not self._strict_parsing:
            return
        actual_shape = (
            "Text"
            if isinstance(parsed_value, str)
            else "Alt"
            if isinstance(parsed_value, dict)
            else "Resource"
        )
        raise XmpParsingException(
            XmpParsingException.ErrorType.INVALID_TYPE,
            f"Invalid array definition, expecting {expected.value} and "
            f"found {actual_shape} [namespace={ns}; name={local}]",
        )

    def _collect_extension_properties(
        self,
        rdf: ET.Element,
        metadata: XMPMetadata,
        unvalidated: set[int],
    ) -> dict[str, set[str]]:
        """Map each namespace URI declared in the packet's
        ``pdfaExtension:schemas`` to the property names declared for it
        (the part of upstream ``populatePDFASchemaType`` /
        ``populatePDFAPropertyType`` that registers custom properties).
        Declaration errors are ignored for the ``schemas`` elements whose id
        is in ``unvalidated``."""
        declared: dict[str, set[str]] = {}
        scratch = PDFAExtensionSchema(metadata)
        for desc in rdf.findall(f"{{{_RDF_NS}}}Description"):
            for child in desc:
                ns, local = _strip_qname(child.tag)
                if ns != PDFAExtensionSchema.NAMESPACE or local != scratch.SCHEMAS:
                    continue
                items = self._try_parse_typed_list(child, ns, local, scratch) or []
                for item in items:
                    if not isinstance(item, PDFASchemaType):
                        continue
                    namespace_uri = item.get_namespace_uri()
                    if not namespace_uri:
                        continue
                    names = declared.setdefault(namespace_uri.strip(), set())
                    for prop in item.get_property_descriptions():
                        name = prop.get_name()
                        if name:
                            names.add(name)
                # Upstream ``PdfaExtensionHelper.populateSchemaMapping``:
                # validate the declarations and register the custom
                # namespaces, properties and value types in the TypeMapping.
                validate = id(child) not in unvalidated
                _populate_schema_types(
                    metadata,
                    cast("list[PDFASchemaType]", items),
                    self._strict_parsing,
                    self._on_extension_error if validate else _ignore_extension_error,
                    _warn_missing_extension_properties
                    if validate
                    else _ignore_extension_error,
                )
        return declared

    def _on_extension_error(self, exc: XmpParsingException) -> None:
        """Strict mode raises, as upstream does in both modes. Lenient mode
        keeps the 2.x behavior (accept the packet) but warns, because
        pypdfbox 3.0 will raise there too."""
        if self._strict_parsing:
            raise exc
        warnings.warn(
            f"Invalid PDF/A extension schema declaration ({exc}); PDFBox "
            "rejects this packet even in lenient mode, and pypdfbox 3.0 "
            "will raise XmpParsingException "
            f"({exc.get_error_type().value}) here too.",
            DeprecationWarning,
            skip_file_prefixes=(_PACKAGE_DIR,),
        )

    def _validate_defined_type_fields(
        self,
        element: ET.Element,
        ns: str,
        local: str,
        metadata: XMPMetadata,
        namespace_prefixes: dict[str, str],
    ) -> None:
        """Strict-mode field check for a property whose declared PDF/A
        extension value type is a defined structured type.

        Mirrors upstream ``manageDefinedType`` + ``parseLiDescription``: the
        struct's first field picks the defined type by namespace, and each
        field must be declared by that type (``NoType`` otherwise).
        """
        if not self._strict_parsing:
            return
        type_mapping = metadata.get_type_mapping()
        factory = type_mapping.get_schema_factory(ns)
        if factory is None:
            return
        prop_type = factory.get_property_type(local)
        if (
            prop_type is None
            or prop_type.type != DEFINED_TYPE
            or prop_type.card is not Cardinality.Simple
        ):
            return
        if element.get(f"{{{_RDF_NS}}}parseType") == "Resource":
            container: ET.Element | None = element
        else:
            container = next(iter(element), None)
        if container is None:
            return
        fields = list(container)
        if not fields:
            return
        first_ns, first_local = _strip_qname(fields[0].tag)
        description = type_mapping.get_defined_description_by_namespace(
            first_ns, first_local
        )
        if description is None:
            raise XmpParsingException(
                XmpParsingException.ErrorType.NO_TYPE,
                f"Property '{namespace_prefixes.get(first_ns, '')}:{first_local}' "
                f"not defined in {first_ns}",
            )
        for field in fields:
            field_ns, field_local = _strip_qname(field.tag)
            if description.get_property_type(field_local) is None:
                raise XmpParsingException(
                    XmpParsingException.ErrorType.NO_TYPE,
                    f"Type '{namespace_prefixes.get(field_ns, '')}:{field_local}' "
                    f"not defined in {field_ns}",
                )

    def _validate_strict_property(
        self, schema: XMPSchema, ns: str, local: str
    ) -> None:
        if not self._strict_parsing:
            return
        if local in self._extension_properties.get(ns, ()):
            return
        known = getattr(schema, "KNOWN_PROPERTIES", None)
        if known is not None and local not in known:
            raise XmpParsingException(
                XmpParsingException.ErrorType.INVALID_TYPE,
                f"No type defined for {{{ns}}}{local}",
            )

    def _reject_reserved_namespace_as_property(self, ns: str, local: str) -> bool:
        """Reject the reserved ``xml:*`` namespace when used as a property
        *element* tag.

        The XML specification reserves the ``xml:`` namespace for attributes
        such as ``xml:lang`` and ``xml:space``; it cannot host XMP property
        *elements*. Upstream ``DomXmpParser`` treats this differently from an
        unknown schema: a property whose owning namespace is ``xml:`` is
        rejected with ``NoSchema`` (the property has no schema because the
        reserved namespace is not a schema), whereas an unknown but valid
        custom namespace is rejected via the schema-definition path.

        Returns ``True`` in lenient mode so the caller skips the element
        (matching upstream's recovery behavior). Strict mode raises.
        """
        if ns != _XML_NS:
            return False
        if not self._strict_parsing:
            return True
        raise XmpParsingException(
            XmpParsingException.ErrorType.NO_SCHEMA,
            f"The XML reserved namespace cannot host XMP property elements: "
            f"xml:{local}",
        )

    @staticmethod
    def _schema_for(
        ns: str,
        local_name_for_prefix_hint: str,  # reserved for future heuristics
        desc: ET.Element,
        metadata: XMPMetadata,
        per_ns: dict[str, XMPSchema],
        about: str,
        namespace_prefixes: dict[str, str],
    ) -> XMPSchema:
        existing = per_ns.get(ns)
        if existing is not None:
            return existing
        cls = _SCHEMA_REGISTRY.get(ns, XMPSchema)
        if cls is XMPSchema:
            # Plain schema needs explicit namespace. Prefix comes from
            # ``start-ns`` events because ElementTree drops xmlns declarations
            # from ``Element.attrib``.
            schema = XMPSchema(
                metadata,
                namespace_uri=ns,
                prefix=namespace_prefixes.get(ns) or "ns0",
            )
        else:
            schema = cls(metadata)
        schema.set_about(about)
        per_ns[ns] = schema
        return schema

    def _parse_property_value(self, element: ET.Element) -> object:
        """
        Determine whether ``element`` is a simple text value, a Bag/Seq/Alt
        container, a struct, or an attribute-only resource, and return the
        appropriate Python representation.
        """
        # rdf:Bag / rdf:Seq / rdf:Alt container as the only child.
        container = self._find_rdf_container(element)
        if container is not None:
            ns, local = _strip_qname(container.tag)
            items: list[ET.Element] = list(container.findall(f"{{{_RDF_NS}}}li"))
            if local == "Alt":
                lang_map: dict[str, str] = {}
                for li in items:
                    lang = li.get(f"{{{_XML_NS}}}lang") or X_DEFAULT
                    lang_map[lang] = (li.text or "").strip()
                return lang_map
            # Bag / Seq -> list[str]; preserve order for Seq, list order is fine
            # for Bag too (we expose a list, not a multiset).
            return [(li.text or "").strip() for li in items]

        # rdf:resource attribute (an inline reference)
        resource = element.get(f"{{{_RDF_NS}}}resource")
        if resource is not None and not list(element):
            return resource

        # Simple text value.
        return (element.text or "").strip()

    def _try_parse_typed_array(
        self,
        element: ET.Element,
        ns: str,
        local: str,
        schema: XMPSchema,
    ) -> ArrayProperty | None:
        """
        If ``(ns, local)`` matches a registered typed-array slot, port
        upstream ``manageArray`` + ``parseLiElement``: build an
        :class:`ArrayProperty` of typed
        :class:`AbstractStructuredType` instances out of the contained
        ``rdf:li`` children and return it. Returns ``None`` when the slot
        is not registered, the element does not enclose a
        ``Bag``/``Seq``/``Alt`` container, or no ``rdf:li`` children are
        present (so the legacy plain-list code path can take over).
        """
        entry = _TYPED_ARRAY_REGISTRY.get((ns, local))
        if entry is None:
            return None
        element_cls, cardinality_name = entry
        container = self._find_rdf_container(element)
        if container is None:
            return None
        container_ns, container_local = _strip_qname(container.tag)
        # _find_rdf_container only returns rdf:* children, so this guard is
        # unreachable through the parser's call sites.
        if container_ns != _RDF_NS:  # pragma: no cover
            return None
        if container_local != cardinality_name:
            # Upstream raises FORMAT in strict mode; we silently fall back
            # to the plain-list code path because the parsed value still
            # round-trips for callers that don't reach for the typed view.
            return None
        lis = list(container.findall(f"{{{_RDF_NS}}}li"))
        if not lis:
            return None
        # Map the canonical cardinality-name string back to the right
        # :class:`Cardinality` member. The enum collapses Bag/Seq/Alt
        # into a single alias under the hood — :func:`getattr` here
        # always returns the canonical (Bag) member but that is fine for
        # the array's :meth:`is_array` semantics; the cardinality-name
        # is what callers introspect (``get_array_type().name``).
        cardinality = getattr(Cardinality, cardinality_name)
        array = ArrayProperty(
            schema.get_metadata(),
            ns,
            getattr(schema, "_prefix", None),
            local,
            cardinality,
        )
        for li in lis:
            instance = self._build_structured_from_li(li, element_cls, schema)
            if instance is not None:  # pragma: no branch
                # Defensive: _build_structured_from_li always returns a fresh
                # element_cls instance — never None — so the False arm is
                # unreachable from this call site.
                array.add_property(instance)
        return array

    def _try_parse_typed_list(
        self,
        element: ET.Element,
        ns: str,
        local: str,
        schema: XMPSchema,
    ) -> list[object] | None:
        """Parse a registered structured Bag/Seq into a plain ``list``.

        See :data:`_TYPED_LIST_REGISTRY`. Structured ``rdf:li`` items become
        typed instances; plain-text items stay ``str``. The job ticket
        ``JobRef`` Bag stores each job as a ``dict`` (the shape its accessors
        read), so typed jobs are flattened to ``{field: value}``. Returns
        ``None`` when the slot is not registered, there is no ``Bag`` /
        ``Seq`` container, or no item is structured (the legacy plain-list
        path then handles the element).
        """
        element_cls = _TYPED_LIST_REGISTRY.get((ns, local))
        if element_cls is None:
            return None
        container = self._find_rdf_container(element)
        if container is None:
            return None
        _container_ns, container_local = _strip_qname(container.tag)
        if container_local not in ("Bag", "Seq"):
            return None
        items: list[object] = []
        structured_seen = False
        for li in container.findall(f"{{{_RDF_NS}}}li"):
            if self._is_structured_li(li):
                structured_seen = True
                instance = self._build_structured_from_li(li, element_cls, schema)
                if element_cls is JobType:
                    items.append(
                        {
                            name: value
                            for name in JobType._FIELD_TYPES
                            if (
                                value := cast(
                                    "AbstractStructuredType", instance
                                ).get_property_value_as_string(name)
                            )
                            is not None
                        }
                    )
                else:
                    items.append(instance)
            else:
                items.append((li.text or "").strip())
        if not structured_seen:
            return None
        return items

    @staticmethod
    def _is_structured_li(li: ET.Element) -> bool:
        """True when ``li`` carries struct fields: child elements, an
        ``rdf:parseType="Resource"`` marker, or non-RDF attribute fields."""
        if len(li):
            return True
        for qname in li.attrib:
            attr_ns, attr_local = _strip_qname(qname)
            if attr_ns == _RDF_NS and attr_local == "parseType":
                return True
            if attr_ns not in (_RDF_NS, _XML_NS):
                return True
        return False

    def _try_parse_typed_struct(
        self,
        element: ET.Element,
        ns: str,
        local: str,
        schema: XMPSchema,
    ) -> AbstractStructuredType | None:
        """Port of upstream ``manageStructuredType`` + ``parseLiDescription``
        for a single (``Cardinality.Simple``) structured property.

        If ``(ns, local)`` matches a registered single structured-type slot
        (see :data:`_TYPED_STRUCT_REGISTRY`) and ``element`` carries the
        struct's typed fields (directly via ``rdf:parseType="Resource"``,
        through a nested ``rdf:Description``, or as attributes of the empty
        property element, XMP Specification Part 1, 7.9.2.4, PDFBOX-6427),
        build the typed :class:`AbstractStructuredType` instance and return
        it. Returns ``None`` when the slot is not registered or the element
        carries no fields (so the legacy text path can take over).
        """
        element_cls = _TYPED_STRUCT_REGISTRY.get((ns, local))
        if element_cls is None:
            return None
        # parseType="Resource": the property element itself is the struct
        # container. Without it, upstream descends into the first child
        # element (a nested rdf:Description) — but in both forms
        # ``_build_structured_from_li`` already unwraps a single nested
        # rdf:Description (PDFBOX-6126), so the property element is the
        # correct entry point either way.
        children = list(element)
        if not children and not any(
            _strip_qname(qname)[0] not in ("", _RDF_NS, _XML_NS)
            for qname in element.attrib
        ):
            return None
        # Before PDFBOX-6426 ``XmpSerializer`` wrote a single struct as
        # ``<prop><rdf:li rdf:parseType="Resource">fields</rdf:li></prop>``;
        # upstream reads the first child element as the struct container.
        if len(children) == 1:
            inner_ns, inner_local = _strip_qname(children[0].tag)
            if inner_ns == _RDF_NS and inner_local == "li":
                element = children[0]
        try:
            return self._build_structured_from_li(
                element, element_cls, schema, check_attributes=not children
            )
        except XmpParsingException:
            raise
        except ValueError as exc:
            prefix = self._namespace_prefixes.get(ns, "")
            raise XmpParsingException(
                XmpParsingException.ErrorType.FORMAT,
                f"{exc} in {prefix}:{local}",
                exc,
            ) from exc

    def _build_structured_from_li(
        self,
        li: ET.Element,
        element_cls: type[AbstractStructuredType],
        schema: XMPSchema,
        *,
        check_attributes: bool = False,
    ) -> AbstractStructuredType | None:
        """
        Build a typed structured-type instance from a single ``rdf:li``
        element. Mirrors upstream ``parseLiElement`` for the simple
        attribute-only / nested-rdf:Description forms used by
        Photoshop-style typed arrays.

        Attribute-form (PDFBOX-3882):
        ``<rdf:li photoshop:LayerName="..." photoshop:LayerText="..."/>``
        — each non-RDF / non-XML attribute populates the matching field
        on the structured-type instance.

        Element-form: a nested ``rdf:Description`` (or bare element-form
        fields) — same as upstream's ``parseLiDescription``: each child
        element whose local-name is a known field is set on the instance.

        With ``check_attributes`` an unknown attribute is rejected in strict
        mode and kept as text in lenient mode, as upstream
        ``tryParseAttributesAsProperties`` does; otherwise it is ignored.
        """
        instance = element_cls(schema.get_metadata())
        field_types = getattr(element_cls, "_FIELD_TYPES", {})

        # Attribute-form fields.
        for qname, value in li.attrib.items():
            attr_ns, attr_local = _strip_qname(qname)
            if attr_ns in (_RDF_NS, _XML_NS):
                continue
            if attr_local in field_types:
                instance.add_simple_property(attr_local, value)
            elif check_attributes and attr_ns:
                if self._strict_parsing:
                    raise XmpParsingException(
                        XmpParsingException.ErrorType.INVALID_TYPE,
                        f"No type defined for {{{attr_ns}}}{attr_local}",
                    )
                self._add_text_field(instance, attr_ns, attr_local, value)

        # Element-form fields. Honor a nested ``rdf:Description`` wrapper
        # (PDFBOX-6126) — fall through to its children, also picking up
        # the wrapper's attribute-form fields.
        children = list(li)
        if len(children) == 1:
            inner_ns, inner_local = _strip_qname(children[0].tag)
            if inner_ns == _RDF_NS and inner_local == "Description":
                description = children[0]
                for qname, value in description.attrib.items():
                    attr_ns, attr_local = _strip_qname(qname)
                    if attr_ns in (_RDF_NS, _XML_NS):
                        continue
                    if attr_local in field_types:
                        instance.add_simple_property(attr_local, value)
                children = list(description)
        for child in children:
            child_ns, child_local = _strip_qname(child.tag)
            if child_ns == _RDF_NS:
                continue
            nested = _NESTED_STRUCT_ARRAY_REGISTRY.get((element_cls, child_local))
            if nested is not None:
                array = self._build_nested_struct_array(
                    child, child_local, nested, instance, schema
                )
                if array is not None:
                    instance.add_property(array)
                continue
            if (element_cls, child_local) in _NESTED_SIMPLE_ARRAY_FIELDS:
                array = self._build_nested_simple_array(child, child_local, instance)
                if array is not None:
                    instance.add_property(array)
                continue
            nested_cls = _NESTED_STRUCT_REGISTRY.get((element_cls, child_local))
            if nested_cls is not None:
                instance.add_property(
                    self._build_nested_struct(child, nested_cls, schema)
                )
                continue
            if child_local in field_types:
                text = (child.text or "").strip()
                instance.add_simple_property(child_local, text)

        return instance

    def _build_nested_struct_array(
        self,
        element: ET.Element,
        local: str,
        nested: tuple[type[AbstractStructuredType], str],
        owner: AbstractStructuredType,
        schema: XMPSchema,
    ) -> ArrayProperty | None:
        """Build the ``ArrayProperty`` of an array-valued structure field
        (e.g. ``pdfaSchema:property``), port of upstream ``manageArray``
        applied inside ``parseLiDescription``. Each structured ``rdf:li``
        becomes a typed item; the array takes the container kind that was
        actually parsed. Returns ``None`` when ``element`` holds no
        ``rdf:Bag`` / ``rdf:Seq`` / ``rdf:Alt`` container (see
        :meth:`_handle_missing_array`)."""
        item_cls, cardinality_name = nested
        container = self._find_rdf_container(element)
        if container is None:
            self._handle_missing_array(element, cardinality_name, owner)
            return None
        _container_ns, container_local = _strip_qname(container.tag)
        array = owner.create_array_property(
            local, getattr(Cardinality, container_local)
        )
        for li in container.findall(f"{{{_RDF_NS}}}li"):
            if self._is_structured_li(li):
                item = self._build_structured_from_li(li, item_cls, schema)
                if item is not None:  # pragma: no branch
                    array.add_property(item)
        return array

    def _build_nested_simple_array(
        self, element: ET.Element, local: str, owner: AbstractStructuredType
    ) -> ArrayProperty | None:
        """Build the ``ArrayProperty`` of a structure field that holds
        simple values (e.g. ``exif:Values`` of ``exif:CFAPattern``)."""
        container = self._find_rdf_container(element)
        if container is None:
            self._handle_missing_array(element, Cardinality.Seq.value, owner)
            return None
        _container_ns, container_local = _strip_qname(container.tag)
        array = owner.create_array_property(
            local, getattr(Cardinality, container_local)
        )
        type_mapping = owner.get_metadata().get_type_mapping()
        for li in container.findall(f"{{{_RDF_NS}}}li"):
            array.add_property(
                type_mapping.instanciate_simple_property(
                    None,
                    "rdf",
                    "li",
                    (li.text or "").strip(),
                    owner._FIELD_TYPES[local],
                )
            )
        return array

    def _handle_missing_array(
        self,
        element: ET.Element,
        cardinality_name: str,
        owner: AbstractStructuredType,
    ) -> None:
        """PDFBOX-6448: an array field of a structure has no array. Strict
        mode rejects it; lenient mode keeps text and skips an empty element."""
        if len(element):
            return
        ns, local = _strip_qname(element.tag)
        text = (element.text or "").strip()
        if self._strict_parsing:
            prefix = self._namespace_prefixes.get(ns, "")
            raise XmpParsingException(
                XmpParsingException.ErrorType.FORMAT,
                f"Invalid array definition, expecting {cardinality_name} and "
                f"found {'Text' if text else 'nothing'} "
                f"[prefix={prefix}; name={local}]",
            )
        if text:
            self._add_text_field(owner, ns, local, text)

    def _add_text_field(
        self, owner: AbstractStructuredType, ns: str, local: str, value: str
    ) -> None:
        """Lenient fallback: keep a field without a usable type as text."""
        owner.add_property(
            TextType(
                owner.get_metadata(),
                ns,
                self._namespace_prefixes.get(ns, owner.get_prefix()),
                local,
                value,
            )
        )

    def _build_nested_struct(
        self,
        element: ET.Element,
        element_cls: type[AbstractStructuredType],
        schema: XMPSchema,
    ) -> AbstractStructuredType:
        """Build a structure-valued field of a structure (``stVer:event``),
        port of the structured branch of upstream ``parseLiDescription`` and
        of ``parseDescriptionInner``. The structure keeps the namespace and
        prefix of the field, its own fields keep theirs."""
        instance = element_cls(schema.get_metadata())
        own_prefix = instance.get_prefix()
        ns, local = _strip_qname(element.tag)
        instance.set_property_name(local)
        instance.set_namespace(ns)
        instance.set_prefix(self._namespace_prefixes.get(ns, own_prefix))

        fields = list(element)
        if element.get(f"{{{_RDF_NS}}}parseType") != "Resource":
            fields = list(fields[0]) if fields else []
        type_mapping = instance.get_metadata().get_type_mapping()
        for field in fields:
            field_ns, field_local = _strip_qname(field.tag)
            text = (field.text or "").strip()
            type_name = self._nested_field_type(
                instance.get_metadata(), field_ns, field_local
            )
            if type_name is None:
                self._add_text_field(instance, field_ns, field_local, text)
                continue
            instance.add_property(
                type_mapping.instanciate_simple_property(
                    field_ns,
                    self._namespace_prefixes.get(field_ns, own_prefix),
                    field_local,
                    text,
                    type_name,
                )
            )
        return instance

    def _nested_field_type(
        self, metadata: XMPMetadata, ns: str, local: str
    ) -> str | None:
        """Type name of a field in a nested structure. ``None`` means text
        (lenient mode only, strict mode raises)."""
        type_mapping = metadata.get_type_mapping()
        if type_mapping.is_structured_type_namespace(ns):
            struct = type_mapping.get_specified_property_type((ns, local))
            if struct is not None:
                description = type_mapping.get_structured_prop_mapping(struct.type)
                field = (
                    description.get_property_type(local)
                    if description is not None
                    else None
                )
                if field is not None:
                    return field.type
                if self._strict_parsing:
                    raise XmpParsingException(
                        XmpParsingException.ErrorType.INVALID_TYPE,
                        f"No type defined for {{{ns}}}{local}",
                    )
                return None
        if not self._strict_parsing:
            return None
        if not type_mapping.is_defined_namespace(ns):
            prefix = self._namespace_prefixes.get(ns, "")
            raise XmpParsingException(
                XmpParsingException.ErrorType.NO_SCHEMA,
                f"Cannot find a definition for the namespace {ns}, "
                f"property: {prefix}:{local}",
            )
        # PDFBOX-6447: a schema property such as dc:title has no structure
        # mapping to look the field up in.
        raise XmpParsingException(
            XmpParsingException.ErrorType.INVALID_TYPE,
            f"Property '{local}' is not a structured type",
        )

    @staticmethod
    def _find_rdf_container(element: ET.Element) -> ET.Element | None:
        for child in element:
            ns, local = _strip_qname(child.tag)
            if ns == _RDF_NS and local in ("Bag", "Seq", "Alt"):
                return child
        return None

    @staticmethod
    def _assign(schema: XMPSchema, local_name: str, value: object) -> None:
        if isinstance(value, dict):
            # Lang-alt deposit. Upstream DomXmpParser.manageLangAlt appends each
            # rdf:li TextType to the container with raw addProperty and never
            # calls reorganizeAltOrder — so the parsed lang-alt preserves the
            # source document order of the rdf:li children (x-default is NOT
            # forced to the front on parse; that reorganisation only happens via
            # the schema setters). Deposit the lang map directly to mirror that;
            # routing through set_unqualified_language_property_value would
            # reorganize x-default first and diverge from xmpbox.
            schema._properties[local_name] = dict(value)
        elif isinstance(value, list):
            for item in value:
                schema.add_qualified_bag_value(local_name, item)
        else:
            schema.set_text_property_value(local_name, str(value))

    # ------------------------------------------------------------------
    # Upstream-named helpers (snake_case ports of DomXmpParser private
    # methods). These mirror the upstream method surface so callers and
    # ports of upstream tests can reach the same semantic hooks. They
    # delegate to existing private helpers where possible and add the
    # strict / lenient validation logic that upstream concentrates in
    # these helpers.
    # ------------------------------------------------------------------

    @staticmethod
    def is_schema_extension_property(element: ET.Element | None) -> bool:
        """Mirror of upstream ``isSchemaExtensionProperty`` (line 261).

        Returns True if the element's prefix is ``pdfaExtension``. ElementTree
        does not retain element prefixes, so we instead check the namespace URI
        of the PDF/A extension namespace.
        """
        if element is None:
            return False
        ns, _local = _strip_qname(element.tag)
        return ns == "http://www.aiim.org/pdfa/ns/extension/"

    def expect_naming(
        self,
        element: ET.Element,
        ns: str | None,
        prefix: str | None,  # prefix info dropped by ElementTree
        local_name: str | None,
    ) -> None:
        """Mirror of upstream ``expectNaming`` (line 996).

        Validates that the element matches the expected namespace, prefix, and
        local name. Raises :class:`XmpParsingException` (FORMAT) on mismatch.
        ElementTree does not preserve prefixes on Element nodes, so the
        ``prefix`` argument is accepted for upstream-API parity but only the
        namespace and local name are enforced here.
        """
        actual_ns, actual_local = _strip_qname(element.tag)
        if ns is not None and ns != actual_ns:
            raise XmpParsingException(
                XmpParsingException.ErrorType.FORMAT,
                f"Expecting namespace '{ns}' and found '{actual_ns}'",
            )
        if local_name is not None and local_name != actual_local:
            raise XmpParsingException(
                XmpParsingException.ErrorType.FORMAT,
                f"Expecting local name '{local_name}' and found '{actual_local}'",
            )

    def find_descriptions_parent(self, root: ET.Element) -> ET.Element:
        """Mirror of upstream ``findDescriptionsParent`` (line 949).

        Locates the ``rdf:RDF`` element. If ``root`` is already
        ``rdf:RDF`` it is returned; otherwise it must be ``x:xmpmeta``
        (or ``x:xapmeta`` in lenient mode) wrapping a single ``rdf:RDF``
        child.
        """
        ns, local = _strip_qname(root.tag)
        if ns == _RDF_NS and local == "RDF":
            return root
        # x:xmpmeta wrapper
        wrapper_ns = "adobe:ns:meta/"
        if not self._strict_parsing and local == "xapmeta":
            self.expect_naming(root, wrapper_ns, "x", "xapmeta")
        else:
            self.expect_naming(root, wrapper_ns, "x", "xmpmeta")
        children = [c for c in root if isinstance(c.tag, str)]
        if not children:
            raise XmpParsingException(
                XmpParsingException.ErrorType.FORMAT,
                "No rdf description found in xmp",
            )
        if len(children) > 1:
            raise XmpParsingException(
                XmpParsingException.ErrorType.FORMAT,
                "More than one element found in x:xmpmeta",
            )
        rdf = children[0]
        self.expect_naming(rdf, _RDF_NS, "rdf", "RDF")
        return rdf

    @staticmethod
    def remove_comments_and_blanks(root: ET.Element) -> None:
        """Mirror of upstream ``removeCommentsAndBlanks`` (line 1020).

        ElementTree by default drops XML comments and trims surrounding
        whitespace itself, so this is mostly a no-op kept for upstream-API
        parity. Any text-only-whitespace siblings are normalised to ``None``
        so downstream walkers that look at ``Element.text`` or ``.tail``
        observe the same shape upstream produces after the cleanup pass.
        """
        for elem in root.iter():
            if elem.text is not None and not elem.text.strip():
                elem.text = None
            if elem.tail is not None and not elem.tail.strip():
                elem.tail = None

    def parse_initial_xpacket(self, data: str) -> dict[str, str | None]:
        """Mirror of upstream ``parseInitialXpacket`` (line 864).

        Tokenises the inner data of the leading ``<?xpacket ...?>``
        processing instruction. Recognises ``begin``, ``id``, ``bytes``,
        ``encoding``; rejects unknown attributes. Returns a dict suitable
        for :meth:`XMPMetadata.create_xmp_metadata`.

        Raises :class:`XmpParsingException` with
        :attr:`XmpParsingException.ErrorType.XPACKET_BAD_START` for malformed
        attribute syntax or unrecognised attribute names.
        """
        result: dict[str, str | None] = {
            "begin": None,
            "id": None,
            "bytes": None,
            "encoding": None,
        }
        for token in data.split():
            if not token.endswith('"') and not token.endswith("'"):
                raise XmpParsingException(
                    XmpParsingException.ErrorType.XPACKET_BAD_START,
                    f"Cannot understand PI data part : '{token}' in '{data}'",
                )
            quote = token[-1]
            pos = token.find(f"={quote}")
            if pos <= 0:
                raise XmpParsingException(
                    XmpParsingException.ErrorType.XPACKET_BAD_START,
                    f"Cannot understand PI data part : '{token}' in '{data}'",
                )
            name = token[:pos]
            if len(token) - 1 < pos + 2:
                raise XmpParsingException(
                    XmpParsingException.ErrorType.XPACKET_BAD_START,
                    f"Cannot understand PI data part : '{token}' in '{data}'",
                )
            value = token[pos + 2 : -1]
            if name not in result:
                raise XmpParsingException(
                    XmpParsingException.ErrorType.XPACKET_BAD_START,
                    f"Unknown attribute in xpacket PI : '{token}'",
                )
            result[name] = value
        return result

    def parse_end_packet(self, data: str) -> str:
        """Mirror of upstream ``parseEndPacket`` (line 921).

        Validates the trailing ``<?xpacket end='r|w'?>`` processing
        instruction and returns the single-character marker. Raises
        :class:`XmpParsingException` (XPACKET_BAD_END) on malformed input.
        """
        return _parse_end_packet_data(data)

    def maybe_add_non_standard_namespace(
        self,
        metadata: XMPMetadata,  # placeholder for TypeMapping integration
        prefix: str,
        namespace: str,
    ) -> None:
        """Mirror of upstream ``maybeAddNonStandardNamespace`` (line 244).

        Upstream registers non-standard namespaces with ``TypeMapping`` so
        unknown schemas survive a parse / re-serialise round-trip. pypdfbox
        currently records the mapping on the parser instance for visibility
        until the full ``TypeMapping`` port lands; the existing
        ``_collect_namespace_prefixes`` path already preserves prefixes for
        unknown namespaces.
        """
        if namespace == _RDF_NS:
            return
        if not hasattr(self, "_non_standard_namespaces"):
            self._non_standard_namespaces: dict[str, str] = {}
        self._non_standard_namespaces[prefix] = namespace

    def load_attributes(self, schema: XMPSchema, element: ET.Element) -> None:
        """Mirror of upstream ``loadAttributes`` (line 721).

        Copies ``rdf:about`` and ``xml:*`` qualifiers from ``element`` onto
        ``schema``. Other attributes are left to the regular property-walk
        path (handled by :meth:`_merge_description`).
        """
        for qname, value in element.attrib.items():
            ns, local = _strip_qname(qname)
            if ns == _RDF_NS and local == "about":
                schema.set_about(value)
            elif ns == _XML_NS:
                # xml:lang and friends round-trip as namespace-bound attributes
                schema._namespaces.setdefault(local, value)

    def check_property_definition(
        self,
        schema: XMPSchema,
        ns: str,
        local: str,
    ) -> None:
        """Mirror of upstream ``checkPropertyDefinition`` (line 1084).

        Strict mode: raises :class:`XmpParsingException` (INVALID_TYPE) when
        ``local`` is not in the schema's ``KNOWN_PROPERTIES`` allow-list.
        Lenient mode: no-op (caller falls back to a Text type).
        """
        self._validate_strict_property(schema, ns, local)

    def create_property(
        self,
        metadata: XMPMetadata,
        element: ET.Element,
        schema: XMPSchema,
    ) -> None:
        """Mirror of upstream ``createProperty`` (line 436).

        Dispatches an element to the correct ``manage_*`` helper based on
        its inferred shape. pypdfbox stores properties as plain Python
        primitives at this layer, so ``manage_simple_type`` /
        ``manage_array`` / ``manage_lang_alt`` collapse into the existing
        ``_assign`` path.
        """
        ns, local = _strip_qname(element.tag)
        del metadata, ns  # unused: schema already knows its namespace
        parsed_value = self._parse_property_value(element)
        self._assign(schema, local, parsed_value)

    def manage_simple_type(self, schema: XMPSchema, local: str, value: str) -> None:
        """Mirror of upstream ``manageSimpleType`` (line 557)."""
        schema.set_text_property_value(local, value)

    def manage_array(self, schema: XMPSchema, local: str, items: list[str]) -> None:
        """Mirror of upstream ``manageArray`` (line 569)."""
        for item in items:
            schema.add_qualified_bag_value(local, item)

    def manage_lang_alt(
        self, schema: XMPSchema, local: str, lang_map: dict[str, str]
    ) -> None:
        """Mirror of upstream ``manageLangAlt`` (line 628)."""
        for lang, v in lang_map.items():
            schema.set_unqualified_language_property_value(local, lang, v)

    def manage_structured_type(
        self,
        schema: XMPSchema,  # rich-type system not yet ported
        local: str,
        element: ET.Element,
    ) -> None:
        """Mirror of upstream ``manageStructuredType`` (line 520).

        Rich structured types (``DimensionsType``, ``ResourceEventType``,
        etc.) are not yet ported; this is a placeholder so callers can hook
        the same surface name when the type system lands.
        """
        return

    def manage_defined_type(
        self,
        schema: XMPSchema,
        local: str,
        element: ET.Element,
    ) -> None:
        """Mirror of upstream ``manageDefinedType`` (line 487).

        Defined types (extension-schema-declared structured properties)
        require the ``TypeMapping`` infrastructure that has not yet been
        ported.
        """
        return

    def parse_description_root(
        self,
        metadata: XMPMetadata,
        description: ET.Element,
        per_ns: dict[str, XMPSchema] | None = None,
        namespace_prefixes: dict[str, str] | None = None,
    ) -> dict[str, XMPSchema]:
        """Mirror of upstream ``parseDescriptionRoot`` (line 305)."""
        if per_ns is None:
            per_ns = {}
        if namespace_prefixes is None:
            namespace_prefixes = {}
        self._merge_description(description, metadata, per_ns, namespace_prefixes)
        return per_ns

    def parse_description_root_attr(
        self,
        metadata: XMPMetadata,
        description: ET.Element,
        attr_qname: str,
        attr_value: str,
        per_ns: dict[str, XMPSchema],
        namespace_prefixes: dict[str, str] | None = None,
    ) -> None:
        """Mirror of upstream ``parseDescriptionRootAttr`` (line 346).

        Resolves the schema for the attribute's namespace and stores the
        attribute's value as a simple text property on that schema.
        """
        if namespace_prefixes is None:
            namespace_prefixes = {}
        ns, local = _strip_qname(attr_qname)
        if ns in ("", _RDF_NS, _XML_NS):
            return
        about = description.get(f"{{{_RDF_NS}}}about", "")
        schema = self._schema_for(
            ns, local, description, metadata, per_ns, about, namespace_prefixes
        )
        self._validate_strict_property(schema, ns, local)
        self._validate_attribute_form_cardinality(ns, local)
        schema.set_text_property_value(local, attr_value)

    def parse_children_as_properties(
        self,
        metadata: XMPMetadata,
        description: ET.Element,
        per_ns: dict[str, XMPSchema],
        namespace_prefixes: dict[str, str] | None = None,
    ) -> None:
        """Mirror of upstream ``parseChildrenAsProperties`` (line 404)."""
        if namespace_prefixes is None:
            namespace_prefixes = {}
        about = description.get(f"{{{_RDF_NS}}}about", "")
        for child in description:
            ns, local = _strip_qname(child.tag)
            if ns == _RDF_NS:
                continue
            if self._reject_reserved_namespace_as_property(ns, local):
                continue
            schema = self._schema_for(
                ns, local, description, metadata, per_ns, about, namespace_prefixes
            )
            self._validate_strict_property(schema, ns, local)
            self._validate_parse_type_namespace(child, ns, local)
            parsed_value = self._parse_property_value(child)
            self._validate_element_form_cardinality(child, ns, local, parsed_value)
            self._assign(schema, local, parsed_value)

    def parse_schema_extensions(
        self,
        metadata: XMPMetadata,  # PDF/A extension type system not ported
        description: ET.Element,
    ) -> list[ET.Element]:
        """Mirror of upstream ``parseSchemaExtensions`` (line 266).

        Returns the list of ``pdfaExtension:*`` child elements so callers
        can inspect them. :meth:`parse` validates and registers the
        declared extension schemas through ``PdfaExtensionHelper``.
        """
        return [
            child
            for child in description
            if self.is_schema_extension_property(child)
        ]

    def parse_description_inner(
        self,
        metadata: XMPMetadata,
        description: ET.Element,
    ) -> None:
        """Mirror of upstream ``parseDescriptionInner`` (line 634).

        Inner-description parsing depends on ``TypeMapping`` /
        ``PropertiesDescription`` which are part of the rich type system
        that hasn't been ported yet.
        """
        return

    def parse_li_element(
        self,
        metadata: XMPMetadata,
        descriptor: tuple[str, str],  # (ns, local)
        li_element: ET.Element,
    ) -> object:
        """Mirror of upstream ``parseLiElement`` (line 657).

        Returns the simple text content of an ``rdf:li`` element. Structured
        ``rdf:li`` items (``rdf:parseType="Resource"``) require the typed
        property system and are returned as-is.
        """
        if not list(li_element):
            return (li_element.text or "").strip()
        # Structured li: surface raw element until rich-type port lands.
        return li_element

    def parse_li_description(
        self,
        metadata: XMPMetadata,
        parent_descriptor: tuple[str, str],
        li_description_element: ET.Element,
    ) -> None:
        """Mirror of upstream ``parseLiDescription`` (line 751).

        Builds an ``AbstractStructuredType`` from an ``rdf:li`` /
        ``rdf:Description`` pair. Depends on the typed-property system not
        yet ported in this cluster.
        """
        return

    def instanciate_structured(
        self,
        type_name: str,
        name: str,
        structured_namespace: str | None = None,
    ) -> None:
        """Mirror of upstream ``instanciateStructured`` (line 1060).

        Note the upstream Java spelling (``instanciate`` rather than
        ``instantiate``) is preserved for parity. Returns ``None`` until
        the structured type infrastructure is ported.
        """
        return

    def try_parse_attributes_as_properties(
        self,
        metadata: XMPMetadata,
        li_element: ET.Element,
        per_ns: dict[str, XMPSchema] | None = None,
        namespace_prefixes: dict[str, str] | None = None,
    ) -> dict[str, XMPSchema]:
        """Mirror of upstream ``tryParseAttributesAsProperties`` (line 1124).

        Walks the attributes of an ``rdf:li`` (or ``rdf:Description``) and
        treats each non-RDF / non-XML attribute as a simple text property
        on the schema for its namespace. Mirrors PDFBOX-3882.
        """
        if per_ns is None:
            per_ns = {}
        if namespace_prefixes is None:
            namespace_prefixes = {}
        about = li_element.get(f"{{{_RDF_NS}}}about", "")
        for qname, value in li_element.attrib.items():
            ns, local = _strip_qname(qname)
            if ns in ("", _RDF_NS, _XML_NS):
                continue
            schema = self._schema_for(
                ns, local, li_element, metadata, per_ns, about, namespace_prefixes
            )
            self._validate_strict_property(schema, ns, local)
            self._validate_attribute_form_cardinality(ns, local)
            schema.set_text_property_value(local, value)
        return per_ns


def _ignore_extension_error(_exc: XmpParsingException) -> None:
    """Handler for ``schemas`` blocks that upstream does not validate."""


def _warn_missing_extension_properties(exc: XmpParsingException) -> None:
    """Strict-mode "Missing pdfaSchema:property" handler.

    PDFBox raises ``RequiredProperty`` here in strict mode, but
    :meth:`PDFAExtensionSchema.add_extension_schema` writes exactly that
    shape, so 2.x keeps accepting it with a warning.
    """
    warnings.warn(
        f"{exc}: PDFBox rejects this PDF/A extension schema in strict mode, "
        "and pypdfbox 3.0 will raise XmpParsingException "
        f"({exc.get_error_type().value}) here too.",
        DeprecationWarning,
        skip_file_prefixes=(_PACKAGE_DIR,),
    )


# Convenience module-level wrapper to mirror upstream usage patterns.
def parse(source: bytes | bytearray | memoryview | str | IO[bytes]) -> XMPMetadata:
    return DomXmpParser().parse(source)


__all__ = ["DomXmpParser", "XmpParsingException", "parse"]
