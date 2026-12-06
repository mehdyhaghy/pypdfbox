"""``PdfaExtensionHelper.populate_schema_mapping`` port: validation of the
declared PDF/A extension schemas and registration in the TypeMapping.

Error types and messages were checked against xmpbox 3.0.8."""

from pathlib import Path

import pytest

from pypdfbox.xmpbox.dom_xmp_parser import DomXmpParser, XmpParsingException
from pypdfbox.xmpbox.type.array_property import Cardinality
from pypdfbox.xmpbox.type.type_mapping import DEFINED_TYPE
from pypdfbox.xmpbox.xml.pdfa_extension_helper import PdfaExtensionHelper

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "xmpbox"
_ACME = "http://www.acme.com/ns/email/1/"
_MAIL = "http://www.acme.com/ns/email/1/mailaddress/"

_HEAD = (
    "<?xpacket begin='﻿' id='W5M0MpCehiHzreSzNTczkc9d'?>"
    "<x:xmpmeta xmlns:x='adobe:ns:meta/'>"
    "<rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>"
    "<rdf:Description rdf:about=''"
    " xmlns:pdfaExtension='http://www.aiim.org/pdfa/ns/extension/'"
    " xmlns:pdfaSchema='http://www.aiim.org/pdfa/ns/schema#'"
    " xmlns:pdfaProperty='http://www.aiim.org/pdfa/ns/property#'"
    " xmlns:pdfaType='http://www.aiim.org/pdfa/ns/type#'"
    " xmlns:pdfaField='http://www.aiim.org/pdfa/ns/field#'>"
    "<pdfaExtension:schemas><rdf:Bag><rdf:li rdf:parseType='Resource'>"
    "<pdfaSchema:schema>Demo</pdfaSchema:schema>"
    "<pdfaSchema:namespaceURI>http://example.com/ns/demo/</pdfaSchema:namespaceURI>"
    "<pdfaSchema:prefix>demo</pdfaSchema:prefix>"
)
_TAIL = (
    "</rdf:li></rdf:Bag></pdfaExtension:schemas>"
    "</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end='w'?>"
)


def _property(name: str, value_type: str, category: str | None = "internal") -> str:
    cat = f"<pdfaProperty:category>{category}</pdfaProperty:category>" if category else ""
    return (
        "<rdf:li rdf:parseType='Resource'>"
        f"<pdfaProperty:name>{name}</pdfaProperty:name>"
        f"<pdfaProperty:valueType>{value_type}</pdfaProperty:valueType>"
        f"{cat}<pdfaProperty:description>d</pdfaProperty:description></rdf:li>"
    )


def _packet(*properties: str) -> bytes:
    body = "<pdfaSchema:property><rdf:Seq>" + "".join(properties)
    body += "</rdf:Seq></pdfaSchema:property>"
    return (_HEAD + body + _TAIL).encode("utf-8")


def _parse(data: bytes, strict: bool = True):
    parser = DomXmpParser()
    parser.set_strict_parsing(strict)
    return parser.parse(data)


def test_valid_fixture_registers_types() -> None:
    data = (_FIXTURES / "org/apache/xmpbox/parser/isartorStyleXMPOK.xml").read_bytes()
    meta = _parse(data)
    tm = meta.get_type_mapping()
    assert tm.get_specified_property_type((_ACME, "Delivery-Date")).type == "Date"
    assert tm.get_specified_property_type((_ACME, "From")).type == DEFINED_TYPE
    assert tm.is_defined_type("mailaddress")
    desc = tm.get_defined_description_by_namespace(_MAIL, "mailto")
    assert desc is not None
    assert sorted(desc.get_properties_names()) == ["mailto", "name"]
    # Running the public entry point again on the parsed metadata is fine.
    PdfaExtensionHelper.populate_schema_mapping(meta, True)


@pytest.mark.parametrize(
    ("value_type", "type_name", "card"),
    [
        ("Lang Alt", "LangAlt", Cardinality.Simple),
        ("bag Text", "Text", Cardinality.Bag),
        ("seq Integer", "Integer", Cardinality.Seq),
        ("Closed Choice of Text", "Text", Cardinality.Simple),
        # Lower-case "open choice of" needs PDFBOX-6257 (3.0 branch, after
        # 3.0.8); xmpbox 3.0.8 only knows "open Choice of" / "Open Choice of".
        ("open choice of alt Text", "Text", Cardinality.Alt),
        ("Open Choice of seq Text", "Text", Cardinality.Seq),
    ],
)
def test_value_types_are_registered(value_type: str, type_name: str, card: Cardinality) -> None:
    meta = _parse(_packet(_property("p", value_type)))
    prop_type = meta.get_type_mapping().get_specified_property_type(
        ("http://example.com/ns/demo/", "p")
    )
    assert prop_type is not None
    assert (prop_type.type, prop_type.card) == (type_name, card)


@pytest.mark.parametrize(
    ("value_type", "message"),
    [
        ("foo Text", "Unknown property value type : foo Text"),
        ("Nope", "Type not defined : Nope"),
    ],
)
def test_bad_value_type_is_no_value_type(value_type: str, message: str) -> None:
    data = _packet(_property("p", value_type))
    with pytest.raises(XmpParsingException) as info:
        _parse(data)
    assert info.value.get_error_type() == XmpParsingException.ErrorType.NO_VALUE_TYPE
    assert str(info.value) == message
    with pytest.warns(DeprecationWarning, match=message):
        _parse(data, strict=False)


def test_missing_category_is_required_property() -> None:
    data = _packet(_property("p", "Text", category=None))
    with pytest.raises(XmpParsingException) as info:
        _parse(data)
    assert info.value.get_error_type() == XmpParsingException.ErrorType.REQUIRED_PROPERTY
    assert str(info.value) == "Missing field 'category' in property definition"
    with pytest.warns(DeprecationWarning, match="category"):
        _parse(data, strict=False)


def test_missing_property_seq_lenient_is_silent() -> None:
    import warnings

    data = (_HEAD + _TAIL).encode("utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert _parse(data, strict=False) is not None


def test_public_entry_raises_on_missing_property_seq_in_strict() -> None:
    data = (_HEAD + _TAIL).encode("utf-8")
    meta = _parse(data, strict=False)
    with pytest.raises(XmpParsingException) as info:
        PdfaExtensionHelper.populate_schema_mapping(meta, strict_parsing=True)
    assert info.value.get_error_type() == XmpParsingException.ErrorType.REQUIRED_PROPERTY
    PdfaExtensionHelper.populate_schema_mapping(meta, strict_parsing=False)


def test_undeclared_field_type_is_no_value_type() -> None:
    value_type = (
        "<pdfaSchema:valueType><rdf:Seq><rdf:li rdf:parseType='Resource'>"
        "<pdfaType:type>t</pdfaType:type>"
        "<pdfaType:namespaceURI>http://example.com/ns/t/</pdfaType:namespaceURI>"
        "<pdfaType:prefix>t</pdfaType:prefix>"
        "<pdfaType:description>d</pdfaType:description>"
        "<pdfaType:field><rdf:Seq><rdf:li rdf:parseType='Resource'>"
        "<pdfaField:name>f</pdfaField:name>"
        "<pdfaField:valueType>Bogus</pdfaField:valueType>"
        "<pdfaField:description>d</pdfaField:description>"
        "</rdf:li></rdf:Seq></pdfaType:field>"
        "</rdf:li></rdf:Seq></pdfaSchema:valueType>"
    )
    data = (_HEAD + value_type + _TAIL).encode("utf-8")
    with pytest.raises(XmpParsingException) as info:
        _parse(data)
    assert info.value.get_error_type() == XmpParsingException.ErrorType.NO_VALUE_TYPE
    assert str(info.value) == "Type not defined : Bogus"
    # Lenient parse warns; the public entry point then raises like upstream.
    with pytest.warns(DeprecationWarning, match="Bogus"):
        meta = _parse(data, strict=False)
    with pytest.raises(XmpParsingException, match="Type not defined : Bogus"):
        PdfaExtensionHelper.populate_schema_mapping(meta, strict_parsing=False)
