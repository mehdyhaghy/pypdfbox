"""
Ported from Apache PDFBox 3.0:
  xmpbox/src/test/java/org/apache/xmpbox/xml/XmpSerializerTest.java
"""

import io
from xml.etree import ElementTree as ET

import pytest

from pypdfbox.xmpbox import DomXmpParser, XMPMediaManagementSchema, XMPMetadata
from pypdfbox.xmpbox.type import (
    ArrayProperty,
    Cardinality,
    ResourceEventType,
    ResourceRefType,
    TextType,
    VersionType,
)
from pypdfbox.xmpbox.xml.xmp_serializer import XmpSerializer

_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
_MM = "{http://ns.adobe.com/xap/1.0/mm/}"


@pytest.fixture
def metadata() -> XMPMetadata:
    return XMPMetadata.create_xmp_metadata()


@pytest.fixture
def schema(metadata: XMPMetadata) -> XMPMediaManagementSchema:
    return metadata.create_and_add_xmp_media_management_schema()


def _only_child(parent: ET.Element, tag: str) -> ET.Element:
    (child,) = parent
    assert child.tag == tag
    return child


def _serialized_property(xmp: XMPMetadata, name: str) -> ET.Element:
    output = io.BytesIO()
    XmpSerializer().serialize(xmp, output, True)
    description = ET.fromstring(output.getvalue()).find(f".//{_RDF}Description")
    assert description is not None
    return _only_child(description, f"{_MM}{name}")


def test_serializes_structured_property(
    metadata: XMPMetadata, schema: XMPMediaManagementSchema
) -> None:
    reference = ResourceRefType(metadata)
    reference.set_property_name(XMPMediaManagementSchema.DERIVED_FROM)
    reference.set_instance_id("uuid:1")
    schema.set_derived_from_property(reference)

    prop = _serialized_property(metadata, XMPMediaManagementSchema.DERIVED_FROM)
    assert prop.get(f"{_RDF}parseType") == "Resource"
    child = _only_child(prop, f"{{{reference.get_namespace()}}}instanceID")
    assert child.text == "uuid:1"


def test_serializes_structured_array_item(
    metadata: XMPMetadata, schema: XMPMediaManagementSchema
) -> None:
    history = ArrayProperty(
        metadata,
        schema.get_namespace(),
        schema.get_prefix(),
        XMPMediaManagementSchema.HISTORY,
        Cardinality.Seq,
    )
    event = ResourceEventType(metadata)
    event.set_action("saved")
    history.add_property(event)
    schema.set_property(XMPMediaManagementSchema.HISTORY, history)

    prop = _serialized_property(metadata, XMPMediaManagementSchema.HISTORY)
    item = _only_child(_only_child(prop, f"{_RDF}Seq"), f"{_RDF}li")
    assert item.get(f"{_RDF}parseType") == "Resource"
    child = _only_child(item, f"{{{event.get_namespace()}}}action")
    assert child.text == "saved"


def test_serializes_structure_in_structure() -> None:
    # a Version whose only field is its event, so no other field declares the
    # stVer prefix
    xmp = (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta'
        ' xmlns:x="adobe:ns:meta/"><rdf:RDF'
        ' xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description'
        ' rdf:about="" xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/"'
        ' xmlns:stVer="http://ns.adobe.com/xap/1.0/sType/Version#"'
        ' xmlns:stEvt="http://ns.adobe.com/xap/1.0/sType/ResourceEvent#"><xmpMM:Version'
        's><rdf:Seq><rdf:li rdf:parseType="Resource"><stVer:event'
        ' rdf:parseType="Resource"><stEvt:action>saved</stEvt:action></stVer:event></rd'
        "f:li></rdf:Seq></xmpMM:Versions></rdf:Description></rdf:RDF></x:xmpmeta><?xpac"
        'ket end="w"?>'
    )
    parsed = DomXmpParser().parse(xmp.encode("utf-8"))

    prop = _serialized_property(parsed, XMPMediaManagementSchema.VERSIONS)
    item = _only_child(_only_child(prop, f"{_RDF}Seq"), f"{_RDF}li")
    event = _only_child(
        item, f"{{http://ns.adobe.com/xap/1.0/sType/Version#}}{VersionType.EVENT}"
    )
    action = _only_child(
        event, "{http://ns.adobe.com/xap/1.0/sType/ResourceEvent#}action"
    )
    assert action.text == "saved"


def test_unprefixed_fields_get_a_default_namespace(
    metadata: XMPMetadata, schema: XMPMediaManagementSchema
) -> None:
    """PDFBOX-6381: simple, array and structured fields without a prefix."""
    event = ResourceEventType(metadata)
    event.set_property_name("struct")
    event.set_namespace("urn:c")
    event.set_prefix("")
    array = ArrayProperty(metadata, "urn:b", "", "array", Cardinality.Bag)
    array.add_property(TextType(metadata, None, "rdf", "li", "item"))
    version = VersionType(metadata)
    for field in (TextType(metadata, "urn:a", "", "simple", "text"), array, event):
        version.add_property(field)
    schema.add_version(version)

    prop = _serialized_property(metadata, XMPMediaManagementSchema.VERSIONS)
    item = _only_child(_only_child(prop, f"{_RDF}Seq"), f"{_RDF}li")
    assert [child.tag for child in item] == [
        "{urn:a}simple",
        "{urn:b}array",
        "{urn:c}struct",
    ]
