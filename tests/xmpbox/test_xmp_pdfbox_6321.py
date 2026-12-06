"""PDFBOX-6321 regressions in ``pypdfbox.xmpbox``."""

import io

from pypdfbox.xmpbox.dom_xmp_parser import DomXmpParser
from pypdfbox.xmpbox.type.proper_name_type import ProperNameType
from pypdfbox.xmpbox.xml.xmp_serializer import XmpSerializer
from pypdfbox.xmpbox.xmp_metadata import XMPMetadata


def _serialize(metadata: XMPMetadata) -> str:
    out = io.BytesIO()
    XmpSerializer().serialize(metadata, out, True)
    return out.getvalue().decode("utf-8")


def test_add_versions_creates_seq() -> None:
    metadata = XMPMetadata.create_xmp_metadata()
    schema = metadata.create_and_add_xmp_media_management_schema()
    schema.add_versions("1")
    schema.add_versions("2")
    xml = _serialize(metadata)
    assert "<xmpMM:Versions><rdf:Seq>" in xml
    assert "rdf:Bag" not in xml
    parsed = DomXmpParser().parse(xml.encode("utf-8"))
    assert parsed.get_xmp_media_management_schema().get_versions_string_list() == [
        "1",
        "2",
    ]


def test_sequence_value_keeps_parsed_bag() -> None:
    """An array that already exists keeps its container kind."""
    metadata = XMPMetadata.create_xmp_metadata()
    schema = metadata.create_and_add_xmp_media_management_schema()
    schema.add_qualified_bag_value("Versions", "1")
    schema.add_unqualified_sequence_value("Versions", "2")
    assert "<xmpMM:Versions><rdf:Bag>" in _serialize(metadata)


def test_tiff_artist_is_proper_name() -> None:
    metadata = XMPMetadata.create_xmp_metadata()
    tiff = metadata.create_and_add_tiff_schema()
    tiff.set_artist("Someone")
    assert isinstance(tiff.get_artist_property(), ProperNameType)
    assert tiff.get_artist() == "Someone"
