"""PDF/A extension schema blocks: serialize, parse and round-trip.

``pdfaExtension:schemas`` is a Bag of ``pdfaSchema`` structures whose
``pdfaSchema:property`` / ``pdfaSchema:valueType`` Seqs (and each value
type's ``pdfaType:field`` Seq) are themselves Seqs of structures. The
element shape and the parsed values below were captured from xmpbox 3.0.8
(``XmpSerializer`` / ``DomXmpParser``) on the same inputs.
"""

import io
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from pypdfbox.xmpbox import DomXmpParser, PDFAExtensionSchema, XMPMetadata
from pypdfbox.xmpbox.dom_xmp_parser import XmpParsingException
from pypdfbox.xmpbox.type.array_property import ArrayProperty, Cardinality
from pypdfbox.xmpbox.type.pdfa_schema_type import PDFASchemaType
from pypdfbox.xmpbox.xml.xmp_serializer import XmpSerializer

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "xmpbox"

_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
_EXT = "http://www.aiim.org/pdfa/ns/extension/"
_SCH = "http://www.aiim.org/pdfa/ns/schema#"
_PRP = "http://www.aiim.org/pdfa/ns/property#"
_TYP = "http://www.aiim.org/pdfa/ns/type#"
_FLD = "http://www.aiim.org/pdfa/ns/field#"


def _q(ns: str, local: str) -> str:
    return f"{{{ns}}}{local}"


def _serialize(metadata: XMPMetadata) -> bytes:
    buf = io.BytesIO()
    XmpSerializer().serialize(metadata, buf, True)
    return buf.getvalue()


def _parse(data: bytes, strict: bool = True) -> XMPMetadata:
    parser = DomXmpParser()
    parser.set_strict_parsing(strict)
    return parser.parse(data)


def _dump(metadata: XMPMetadata) -> list[str]:
    """Same text dump the xmpbox 3.0.8 capture program printed."""
    out: list[str] = []
    ext = metadata.get_pdfa_extension_schema()
    if ext is None:
        return out
    for st in ext.get_schema_descriptions():
        out.append(f"schema ns={st.get_namespace_uri()} prefix={st.get_prefix_value()}")
        for p in st.get_property_descriptions():
            out.append(
                f"  prop {p.get_name()} {p.get_value_type()} "
                f"{p.get_category()} {p.get_description()}"
            )
        for t in st.get_value_type_descriptions():
            out.append(
                f"  vt {t.get_type()} {t.get_namespace_uri()} "
                f"{t.get_prefix_value()} {t.get_description()}"
            )
            for f in t.get_field_descriptions():
                out.append(
                    f"    field {f.get_name()} {f.get_value_type()} {f.get_description()}"
                )
    return out


def _build_full() -> XMPMetadata:
    metadata = XMPMetadata.create_xmp_metadata()
    ext = metadata.create_and_add_pdfa_extension_schema_with_default_ns()
    schema = ext.create_schema_type()
    schema.add_simple_property("schema", "My Schema")
    schema.add_simple_property("namespaceURI", "http://example.com/ns/my/")
    schema.add_simple_property("prefix", "my")
    prop = ext.create_property_type()
    for key, value in (
        ("name", "Count"),
        ("valueType", "Integer"),
        ("category", "external"),
        ("description", "a count"),
    ):
        prop.add_simple_property(key, value)
    schema.add_property_description(prop)
    value_type = ext.create_value_type()
    for key, value in (
        ("type", "Thing"),
        ("namespaceURI", "http://example.com/ns/thing/"),
        ("prefix", "thing"),
        ("description", "a thing"),
    ):
        value_type.add_simple_property(key, value)
    field = ext.create_field_type()
    for key, value in (
        ("name", "Size"),
        ("valueType", "Integer"),
        ("description", "the size"),
    ):
        field.add_simple_property(key, value)
    value_type.add_field_description(field)
    schema.add_value_type_description(value_type)
    ext.add_schema_description(schema)
    return metadata


def _shape(element: ET.Element) -> list[object]:
    """Element tree as nested ``[tag, attrs, children-or-text]`` lists."""
    children = [_shape(child) for child in element]
    attrs = sorted(element.attrib.items())
    if children:
        return [element.tag, attrs, children]
    return [element.tag, attrs, (element.text or "").strip()]


_PT = {_q(_RDF, "parseType"): "Resource"}


def _li(*children: list[object]) -> list[object]:
    return [_q(_RDF, "li"), sorted(_PT.items()), list(children)]


def _leaf(ns: str, local: str, text: str) -> list[object]:
    return [_q(ns, local), [], text]


def _seq_wrapper(ns: str, local: str, *items: list[object]) -> list[object]:
    return [_q(ns, local), [], [[_q(_RDF, "Seq"), [], list(items)]]]


# Element structure xmpbox 3.0.8 writes for ``_build_full`` (its namespace
# declarations aside: upstream leaves the pdfaSchema/pdfaProperty/pdfaType/
# pdfaField prefixes unbound, pypdfbox declares them on rdf:RDF).
_EXPECTED_SCHEMAS_SHAPE = [
    _q(_EXT, "schemas"),
    [],
    [
        [
            _q(_RDF, "Bag"),
            [],
            [
                _li(
                    _leaf(_SCH, "schema", "My Schema"),
                    _leaf(_SCH, "namespaceURI", "http://example.com/ns/my/"),
                    _leaf(_SCH, "prefix", "my"),
                    _seq_wrapper(
                        _SCH,
                        "property",
                        _li(
                            _leaf(_PRP, "name", "Count"),
                            _leaf(_PRP, "valueType", "Integer"),
                            _leaf(_PRP, "category", "external"),
                            _leaf(_PRP, "description", "a count"),
                        ),
                    ),
                    _seq_wrapper(
                        _SCH,
                        "valueType",
                        _li(
                            _leaf(_TYP, "type", "Thing"),
                            _leaf(_TYP, "namespaceURI", "http://example.com/ns/thing/"),
                            _leaf(_TYP, "prefix", "thing"),
                            _leaf(_TYP, "description", "a thing"),
                            _seq_wrapper(
                                _TYP,
                                "field",
                                _li(
                                    _leaf(_FLD, "name", "Size"),
                                    _leaf(_FLD, "valueType", "Integer"),
                                    _leaf(_FLD, "description", "the size"),
                                ),
                            ),
                        ),
                    ),
                )
            ],
        ]
    ],
]

_FULL_DUMP = [
    "schema ns=http://example.com/ns/my/ prefix=my",
    "  prop Count Integer external a count",
    "  vt Thing http://example.com/ns/thing/ thing a thing",
    "    field Size Integer the size",
]


def _schemas_element(data: bytes) -> ET.Element:
    root = ET.fromstring(data)
    found = root.find(f".//{_q(_EXT, 'schemas')}")
    assert found is not None
    return found


def test_full_block_serializes_with_upstream_element_structure() -> None:
    data = _serialize(_build_full())
    assert _shape(_schemas_element(data)) == _EXPECTED_SCHEMAS_SHAPE


def test_full_block_declares_nested_prefixes() -> None:
    text = _serialize(_build_full()).decode("utf-8")
    for prefix, ns in (
        ("pdfaSchema", _SCH),
        ("pdfaProperty", _PRP),
        ("pdfaType", _TYP),
        ("pdfaField", _FLD),
    ):
        assert f'xmlns:{prefix}="{ns}"' in text


def test_full_block_parses_back_into_typed_structures() -> None:
    parsed = _parse(_serialize(_build_full()))
    assert _dump(parsed) == _FULL_DUMP
    ext = parsed.get_pdfa_extension_schema()
    assert isinstance(ext, PDFAExtensionSchema)
    (schema,) = ext.get_schema_descriptions()
    props = schema.get_property_array()
    assert isinstance(props, ArrayProperty)
    assert props.get_array_type() is Cardinality.Seq
    assert props.get_prefix() == "pdfaSchema"
    value_types = schema.get_value_type()
    assert isinstance(value_types, ArrayProperty)
    (value_type,) = schema.get_value_type_descriptions()
    fields = value_type.get_fields()
    assert isinstance(fields, ArrayProperty)
    assert fields.get_array_type() is Cardinality.Seq
    assert ext.get_extension_schemas() == [
        {"schema": "My Schema", "namespaceURI": "http://example.com/ns/my/", "prefix": "my"}
    ]


def test_full_block_round_trip_is_stable() -> None:
    first = _serialize(_build_full())
    second = _serialize(_parse(first))
    assert _shape(_schemas_element(second)) == _shape(_schemas_element(first))


def test_lite_entries_serialize_as_structures_and_parse_typed() -> None:
    metadata = XMPMetadata.create_xmp_metadata()
    ext = metadata.create_and_add_pdfa_extension_schema_with_default_ns()
    ext.add_extension_schema("Lite", "http://example.com/ns/lite/", "lite")
    data = _serialize(metadata)
    assert _shape(_schemas_element(data)) == [
        _q(_EXT, "schemas"),
        [],
        [
            [
                _q(_RDF, "Bag"),
                [],
                [
                    _li(
                        _leaf(_SCH, "schema", "Lite"),
                        _leaf(_SCH, "namespaceURI", "http://example.com/ns/lite/"),
                        _leaf(_SCH, "prefix", "lite"),
                    )
                ],
            ]
        ],
    ]
    # No pdfaSchema:property Seq: strict parsing rejects it, as PDFBox does.
    with pytest.raises(XmpParsingException, match="Missing pdfaSchema:property"):
        _parse(data)
    parsed_ext = _parse(data, strict=False).get_pdfa_extension_schema()
    assert parsed_ext is not None
    (typed,) = parsed_ext.get_schema_descriptions()
    assert isinstance(typed, PDFASchemaType)
    assert typed.get_namespace_uri() == "http://example.com/ns/lite/"
    assert typed.get_property_descriptions() == []


def test_mixed_lite_and_typed_entries_keep_order() -> None:
    metadata = _build_full()
    ext = metadata.get_pdfa_extension_schema()
    assert ext is not None
    ext.add_extension_schema("Lite", "http://example.com/ns/lite/", "lite")
    assert ext.get_count() == 2
    assert len(ext.get_schema_descriptions()) == 1
    data = _serialize(metadata)
    with pytest.raises(XmpParsingException, match="Missing pdfaSchema:property"):
        _parse(data)
    parsed_ext = _parse(data, strict=False).get_pdfa_extension_schema()
    assert parsed_ext is not None
    assert [s["prefix"] for s in parsed_ext.get_extension_schemas()] == ["my", "lite"]
    assert len(parsed_ext.get_schema_descriptions()) == 2


# Values xmpbox 3.0.8's DomXmpParser reads from the fixtures.
_UPSTREAM_DUMPS = {
    "org/apache/xmpbox/parser/isartorStyleXMPOK.xml": [
        "schema ns=http://www.acme.com/ns/email/1/ prefix=acmeemail",
        "  prop Delivery-Date Date internal date of email delivery",
        "  prop From mailaddress internal sender email address",
        "  vt mailaddress http://www.acme.com/ns/email/1/mailaddress/ add mailaddress value",
        "    field name Text plaintext name",
        "    field mailto Text email address",
    ],
    "validxmp/Notepad++_A1b.xmp": [
        "schema ns=http://ns.adobe.com/pdf/1.3/ prefix=pdf",
        "  prop Trapped Text internal A name object indicating whether the "
        "document has been modified to include trapping information",
        "schema ns=http://ns.adobe.com/xap/1.0/mm/ prefix=xmpMM",
        "  prop InstanceID URI internal UUID based identifier for specific "
        "incarnation of a document",
        "  prop OriginalDocumentID URI internal The common identifier for all "
        "versions and renditions of a document.",
        "schema ns=http://www.aiim.org/pdfa/ns/id/ prefix=pdfaid",
        "  prop part Integer internal Part of PDF/A standard",
        "  prop amd Text internal Amendment of PDF/A standard",
        "  prop conformance Text internal Conformance level of PDF/A standard",
    ],
}


@pytest.mark.parametrize("name", sorted(_UPSTREAM_DUMPS), ids=["isartor", "notepad"])
def test_fixture_parses_like_upstream_and_round_trips(name: str) -> None:
    metadata = _parse((_FIXTURES / name).read_bytes())
    assert _dump(metadata) == _UPSTREAM_DUMPS[name]
    assert _dump(_parse(_serialize(metadata))) == _UPSTREAM_DUMPS[name]


@pytest.mark.parametrize("name", ["ghost2.xmp", "override_ns.rdf"])
def test_strict_mode_accepts_properties_declared_in_extension(name: str) -> None:
    # xmpbox 3.0.8 parses both in strict mode: pdf:Trapped / pdf:Copyright
    # are not AdobePDFSchema properties but are declared in the packet's
    # pdfaExtension:schemas.
    metadata = _parse((_FIXTURES / "validxmp" / name).read_bytes())
    assert metadata.get_all_schemas()


_PACKET = """<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:pdf="http://ns.adobe.com/pdf/1.3/">
   <pdf:Trapped>False</pdf:Trapped>
  </rdf:Description>
  {extension}
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>"""

_EXTENSION = """<rdf:Description rdf:about=""
    xmlns:pdfaExtension="http://www.aiim.org/pdfa/ns/extension/"
    xmlns:pdfaSchema="http://www.aiim.org/pdfa/ns/schema#"
    xmlns:pdfaProperty="http://www.aiim.org/pdfa/ns/property#">
   <pdfaExtension:schemas><rdf:Bag><rdf:li rdf:parseType="Resource">
    <pdfaSchema:schema>Adobe PDF Schema</pdfaSchema:schema>
    <pdfaSchema:namespaceURI>http://ns.adobe.com/pdf/1.3/</pdfaSchema:namespaceURI>
    <pdfaSchema:prefix>pdf</pdfaSchema:prefix>
    <pdfaSchema:property><rdf:Seq><rdf:li rdf:parseType="Resource">
     <pdfaProperty:name>Trapped</pdfaProperty:name>
     <pdfaProperty:valueType>Text</pdfaProperty:valueType>
     <pdfaProperty:category>internal</pdfaProperty:category>
     <pdfaProperty:description>trapping</pdfaProperty:description>
    </rdf:li></rdf:Seq></pdfaSchema:property>
   </rdf:li></rdf:Bag></pdfaExtension:schemas>
  </rdf:Description>"""


def test_strict_extension_declaration_applies_to_earlier_description() -> None:
    data = _PACKET.format(extension=_EXTENSION).encode("utf-8")
    metadata = _parse(data)
    pdf = metadata.get_schema("http://ns.adobe.com/pdf/1.3/")
    assert pdf is not None
    assert pdf.get_unqualified_text_property_value("Trapped") == "False"


def test_strict_undeclared_property_still_rejected() -> None:
    data = _PACKET.format(extension="").encode("utf-8")
    with pytest.raises(XmpParsingException):
        _parse(data)
    # Lenient mode keeps accepting it.
    assert _parse(data, strict=False).get_all_schemas()


def test_declarations_do_not_leak_between_parses() -> None:
    parser = DomXmpParser()
    parser.parse(_PACKET.format(extension=_EXTENSION).encode("utf-8"))
    with pytest.raises(XmpParsingException):
        parser.parse(_PACKET.format(extension="").encode("utf-8"))
