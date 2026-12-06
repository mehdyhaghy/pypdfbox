"""Structured items inside XMP arrays: serialize + DomXmpParser round trip.

Upstream ``XmpSerializer.serializeFields`` writes each structured array item
as ``<rdf:li rdf:parseType="Resource">`` holding the struct's fields directly
inside the ``rdf:Bag`` / ``rdf:Seq`` / ``rdf:Alt`` container. Typed items
used to be dropped, leaving an empty ``<rdf:Bag/>``.
"""

import io
from datetime import UTC, datetime
from xml.etree import ElementTree as ET

from pypdfbox.xmpbox.dom_xmp_parser import DomXmpParser
from pypdfbox.xmpbox.type.colorant_type import ColorantType
from pypdfbox.xmpbox.type.font_type import FontType
from pypdfbox.xmpbox.type.resource_event_type import ResourceEventType
from pypdfbox.xmpbox.type.resource_ref_type import ResourceRefType
from pypdfbox.xmpbox.type.thumbnail_type import ThumbnailType
from pypdfbox.xmpbox.type.version_type import VersionType
from pypdfbox.xmpbox.xml.xmp_serializer import XmpSerializer
from pypdfbox.xmpbox.xmp_metadata import XMPMetadata

RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
MM = "{http://ns.adobe.com/xap/1.0/mm/}"
ST_VER = "{http://ns.adobe.com/xap/1.0/sType/Version#}"
ST_EVT = "{http://ns.adobe.com/xap/1.0/sType/ResourceEvent#}"


def _serialize(metadata: XMPMetadata) -> bytes:
    out = io.BytesIO()
    XmpSerializer().serialize(metadata, out, True)
    return out.getvalue()


def _xml_root(packet: bytes) -> ET.Element:
    """Parse the packet with a namespace-aware XML parser (fails on an
    unbound prefix)."""
    text = packet.decode("utf-8")
    start = text.index("<x:xmpmeta")
    end = text.index("</x:xmpmeta>") + len("</x:xmpmeta>")
    return ET.fromstring(text[start:end])


def _mm_metadata() -> XMPMetadata:
    metadata = XMPMetadata.create_xmp_metadata()
    mm = metadata.create_and_add_xmp_media_management_schema()
    version = VersionType(metadata)
    version.set_version("1.0")
    version.set_comments("first")
    version.set_modifier("me")
    mm.add_version(version)
    event = ResourceEventType(metadata)
    event.set_action("saved")
    event.set_instance_id("uuid:1")
    event.set_software_agent("tool")
    mm.add_history(event)
    return metadata


def test_add_version_and_history_serialize_as_seq_of_resources() -> None:
    root = _xml_root(_serialize(_mm_metadata()))
    desc = root.find(f"{RDF}RDF/{RDF}Description")
    assert desc is not None
    for prop, ns, fields in (
        ("Versions", ST_VER, ["version", "comments", "modifier"]),
        ("History", ST_EVT, ["action", "instanceID", "softwareAgent"]),
    ):
        elem = desc.find(f"{MM}{prop}")
        assert elem is not None
        containers = list(elem)
        assert [c.tag for c in containers] == [f"{RDF}Seq"]
        items = list(containers[0])
        assert [li.tag for li in items] == [f"{RDF}li"]
        assert items[0].get(f"{RDF}parseType") == "Resource"
        assert [child.tag for child in items[0]] == [f"{ns}{f}" for f in fields]


def test_matches_upstream_xmpbox_308_element_shape() -> None:
    """Element tree captured from xmpbox 3.0.8 ``XmpSerializer`` for the same
    input (``addUnqualifiedSequenceValue`` with typed values), namespace
    placement aside."""
    packet = _serialize(_mm_metadata()).decode("utf-8")
    assert (
        "<xmpMM:Versions><rdf:Seq><rdf:li rdf:parseType=\"Resource\">"
        "<stVer:version>1.0</stVer:version><stVer:comments>first</stVer:comments>"
        "<stVer:modifier>me</stVer:modifier></rdf:li></rdf:Seq></xmpMM:Versions>"
    ) in packet
    assert (
        "<xmpMM:History><rdf:Seq><rdf:li rdf:parseType=\"Resource\">"
        "<stEvt:action>saved</stEvt:action><stEvt:instanceID>uuid:1</stEvt:instanceID>"
        "<stEvt:softwareAgent>tool</stEvt:softwareAgent></rdf:li></rdf:Seq>"
        "</xmpMM:History>"
    ) in packet


def test_version_and_history_round_trip() -> None:
    parsed = DomXmpParser().parse(_serialize(_mm_metadata()))
    mm = parsed.get_xmp_media_management_schema()
    versions = mm.get_versions()
    assert versions is not None and len(versions) == 1
    assert versions[0].get_version() == "1.0"
    assert versions[0].get_comments() == "first"
    assert versions[0].get_modifier() == "me"
    history = mm.get_history()
    assert history is not None and len(history) == 1
    assert history[0].get_action() == "saved"
    assert history[0].get_instance_id() == "uuid:1"
    assert history[0].get_software_agent() == "tool"
    # Re-serializing the parsed packet keeps the Seq and the items.
    again = _serialize(parsed).decode("utf-8")
    assert "<xmpMM:Versions><rdf:Seq><rdf:li rdf:parseType=\"Resource\">" in again
    assert "<xmpMM:History><rdf:Seq><rdf:li rdf:parseType=\"Resource\">" in again


def test_history_when_date_round_trips() -> None:
    metadata = XMPMetadata.create_xmp_metadata()
    mm = metadata.create_and_add_xmp_media_management_schema()
    event = ResourceEventType(metadata)
    event.set_action("created")
    when = datetime(2024, 5, 6, 7, 8, 9, tzinfo=UTC)
    event.set_when(when)
    mm.add_history(event)
    parsed = DomXmpParser().parse(_serialize(metadata))
    history = parsed.get_xmp_media_management_schema().get_history()
    assert history is not None
    assert history[0].get_when() == when


def test_mixed_string_and_typed_history_keeps_order() -> None:
    metadata = XMPMetadata.create_xmp_metadata()
    mm = metadata.create_and_add_xmp_media_management_schema()
    mm.add_history("plain")
    event = ResourceEventType(metadata)
    event.set_action("saved")
    mm.add_history(event)
    packet = _serialize(metadata).decode("utf-8")
    assert (
        "<xmpMM:History><rdf:Seq><rdf:li>plain</rdf:li>"
        "<rdf:li rdf:parseType=\"Resource\"><stEvt:action>saved</stEvt:action>"
    ) in packet
    parsed = DomXmpParser().parse(packet.encode("utf-8"))
    stored = parsed.get_xmp_media_management_schema().get_all_properties()["History"]
    assert stored[0] == "plain"
    assert isinstance(stored[1], ResourceEventType)
    assert stored[1].get_action() == "saved"


def test_typed_version_appends_to_existing_bag() -> None:
    """Upstream appends to an existing array, keeping its container kind."""
    metadata = XMPMetadata.create_xmp_metadata()
    mm = metadata.create_and_add_xmp_media_management_schema()
    mm.add_qualified_bag_value("Versions", "0.9")
    version = VersionType(metadata)
    version.set_version("1.0")
    mm.add_version(version)
    packet = _serialize(metadata).decode("utf-8")
    assert "<xmpMM:Versions><rdf:Bag><rdf:li>0.9</rdf:li><rdf:li rdf:parseType" in packet


def test_struct_prefixes_are_bound() -> None:
    """The structured fields' prefixes are declared so the packet parses."""
    metadata = _mm_metadata()
    mm = metadata.get_xmp_media_management_schema()
    ref = ResourceRefType(metadata)
    ref.set_document_id("doc")
    mm.set_derived_from(ref)
    packet = _serialize(metadata)
    _xml_root(packet)  # raises on an unbound prefix
    derived = DomXmpParser().parse(packet).get_xmp_media_management_schema()
    assert derived.get_all_properties()["DerivedFrom"].get_document_id() == "doc"


def test_manifest_bag_round_trip() -> None:
    metadata = XMPMetadata.create_xmp_metadata()
    mm = metadata.create_and_add_xmp_media_management_schema()
    ref = ResourceRefType(metadata)
    ref.set_document_id("d1")
    ref.set_instance_id("i1")
    mm.add_manifest(ref)
    packet = _serialize(metadata).decode("utf-8")
    assert "<xmpMM:Manifest><rdf:Bag><rdf:li rdf:parseType=\"Resource\">" in packet
    parsed = DomXmpParser().parse(packet.encode("utf-8"))
    manifest = parsed.get_xmp_media_management_schema().get_manifest()
    assert manifest is not None and len(manifest) == 1
    assert manifest[0].get_document_id() == "d1"
    assert manifest[0].get_instance_id() == "i1"


def test_job_ref_bag_round_trip() -> None:
    metadata = XMPMetadata.create_xmp_metadata()
    bj = metadata.create_and_add_basic_job_ticket_schema()
    bj.add_job("id1", "name1", "http://example.com/job")
    packet = _serialize(metadata).decode("utf-8")
    # Same element shape as xmpbox 3.0.8 ``addJob``.
    assert (
        "<xmpBJ:JobRef><rdf:Bag><rdf:li rdf:parseType=\"Resource\">"
        "<stJob:id>id1</stJob:id><stJob:name>name1</stJob:name>"
        "<stJob:url>http://example.com/job</stJob:url></rdf:li></rdf:Bag></xmpBJ:JobRef>"
    ) in packet
    jobs = DomXmpParser().parse(packet.encode("utf-8")).get_basic_job_ticket_schema().get_jobs()
    assert jobs is not None and len(jobs) == 1
    assert (jobs[0].get_id(), jobs[0].get_name(), jobs[0].get_url()) == (
        "id1",
        "name1",
        "http://example.com/job",
    )


def test_thumbnails_alt_round_trip() -> None:
    metadata = XMPMetadata.create_xmp_metadata()
    basic = metadata.create_and_add_xmp_basic_schema()
    thumb = ThumbnailType(metadata)
    thumb.set_height(10)
    thumb.set_width(20)
    thumb.set_format("JPEG")
    thumb.set_image("abc")
    basic.add_thumbnails(thumb)
    packet = _serialize(metadata).decode("utf-8")
    assert (
        "<xmp:Thumbnails><rdf:Alt><rdf:li rdf:parseType=\"Resource\">"
        "<xmpGImg:height>10</xmpGImg:height><xmpGImg:width>20</xmpGImg:width>"
        "<xmpGImg:format>JPEG</xmpGImg:format><xmpGImg:image>abc</xmpGImg:image>"
        "</rdf:li></rdf:Alt></xmp:Thumbnails>"
    ) in packet
    thumbs = DomXmpParser().parse(packet.encode("utf-8")).get_xmp_basic_schema().get_thumbnails()
    assert thumbs is not None and len(thumbs) == 1
    assert (thumbs[0].get_height(), thumbs[0].get_width()) == (10, 20)
    assert (thumbs[0].get_format(), thumbs[0].get_image()) == ("JPEG", "abc")


def test_paged_text_fonts_and_colorants_round_trip() -> None:
    metadata = XMPMetadata.create_xmp_metadata()
    tpg = metadata.create_and_add_page_text_schema()
    font = FontType(metadata)
    font.set_font_name("Helvetica")
    tpg.add_font_property(font)
    colorant = ColorantType(metadata)
    colorant.set_swatch_name("red")
    tpg.add_colorant_property(colorant)
    packet = _serialize(metadata).decode("utf-8")
    assert "<xmpTPg:Fonts><rdf:Bag><rdf:li rdf:parseType=\"Resource\">" in packet
    assert "<xmpTPg:Colorants><rdf:Seq><rdf:li rdf:parseType=\"Resource\">" in packet
    parsed = DomXmpParser().parse(packet.encode("utf-8")).get_page_text_schema()
    fonts = parsed.get_font_properties()
    colorants = parsed.get_colorant_properties()
    assert fonts is not None and fonts[0].get_font_name() == "Helvetica"
    assert colorants is not None and colorants[0].get_swatch_name() == "red"
