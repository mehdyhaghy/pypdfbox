"""Ported from upstream ``PDDefaultAppearanceStringTest.java``.

Translation conventions follow the project's guidelines:

- ``@BeforeEach setUp()`` → module-scoped pytest fixture.
- ``assertEquals(expected, actual, delta)`` → ``actual == pytest.approx(expected, abs=delta)``.
- ``assertThrows(IOException.class, ...)`` → ``with pytest.raises(OSError): ...``.
- ``COSString::new`` → ``COSString(value)``.
"""

import io
from pathlib import Path
from typing import Any

import pytest

from pypdfbox.cos import (
    COSBase,
    COSDictionary,
    COSInteger,
    COSName,
    COSStream,
    COSString,
)
from pypdfbox.fontbox.ttf.true_type_font import TrueTypeFont
from pypdfbox.pdmodel import PDDocument, PDPage, PDRectangle
from pypdfbox.pdmodel.font import PDFont, PDFontFactory, PDType1Font
from pypdfbox.pdmodel.graphics.color.pd_device_rgb import PDDeviceRGB
from pypdfbox.pdmodel.interactive.annotation.pd_appearance_stream import (
    PDAppearanceStream,
)
from pypdfbox.pdmodel.interactive.form.pd_acro_form import PDAcroForm
from pypdfbox.pdmodel.interactive.form.pd_default_appearance_string import (
    PDDefaultAppearanceString,
)
from pypdfbox.pdmodel.interactive.form.pd_text_field import PDTextField
from pypdfbox.pdmodel.pd_resources import PDResources

_FONT = COSName.get_pdf_name("Font")
_LIBERATION_SANS = (
    Path(__file__).parents[4] / "fixtures" / "fontbox" / "ttf" / "LiberationSans-Regular.ttf"
)


@pytest.fixture
def fixture() -> tuple[PDResources, COSName, PDType1Font]:
    """Equivalent of upstream ``@BeforeEach setUp()`` (Java lines 40-48).

    Builds a fresh ``PDResources`` and registers a ``PDType1Font``
    spelling Helvetica; the resource name allocated by
    :meth:`PDResources.add` is captured for use in the /DA strings below.
    """
    resources = PDResources()
    helvetica = PDType1Font()
    helvetica.get_cos_object().set_name(
        COSName.get_pdf_name("BaseFont"), PDType1Font.HELVETICA
    )
    helvetica.get_cos_object().set_name(COSName.get_pdf_name("Subtype"), "Type1")
    font_resource_name = resources.add(helvetica)
    return resources, font_resource_name, helvetica


def test_parse_da_string(
    fixture: tuple[PDResources, COSName, PDType1Font],
) -> None:
    """Ports upstream ``testParseDAString`` (Java lines 51-63).

    Parses ``/<resourceName> 12 Tf 0.019 0.305 0.627 rg`` and asserts
    the resolved font / size / colour matches.
    """
    resources, font_resource_name, helvetica = fixture
    sample_string = COSString(
        "/" + font_resource_name.get_name() + " 12 Tf 0.019 0.305 0.627 rg"
    )

    default_appearance_string = PDDefaultAppearanceString(sample_string, resources)

    assert default_appearance_string.get_font_size() == pytest.approx(12, abs=0.001)
    # Upstream asserts ``assertEquals(helvetica, ...)`` via Java's
    # ``equals``; pypdfbox doesn't define ``__eq__`` on ``PDFont``, so
    # we resolve through the font's BaseFont name (which uniquely
    # identifies Helvetica via the Standard14 table).
    resolved_font = default_appearance_string.get_font()
    assert resolved_font is not None
    assert resolved_font.get_name() == helvetica.get_name()

    font_color = default_appearance_string.get_font_color()
    assert font_color is not None
    assert font_color.get_color_space() is PDDeviceRGB.INSTANCE
    components = font_color.get_components()
    assert components[0] == pytest.approx(0.019, abs=0.0001)
    assert components[1] == pytest.approx(0.305, abs=0.0001)
    assert components[2] == pytest.approx(0.627, abs=0.0001)


def test_font_resource_unavailable(
    fixture: tuple[PDResources, COSName, PDType1Font],
) -> None:
    """Ports upstream ``testFontResourceUnavailable`` (Java lines 66-72)
    with a deliberate pypdfbox deviation noted in ``CHANGES.md``.

    Upstream raises ``IOException`` when /DA references a font missing
    from /DR. Pypdfbox instead substitutes a Standard-14 fallback (here
    Helvetica) to keep fields with broken /DA strings renderable —
    PDFBOX-2661's "special mapping logic" wired up rather than left as
    a TODO. The test asserts the substitution shape; the upstream
    exception is therefore deliberately not raised.
    """
    resources, _, _ = fixture
    sample_string = COSString("/Helvetica 12 Tf 0.019 0.305 0.627 rg")
    das = PDDefaultAppearanceString(sample_string, resources)
    fallback_font = das.get_font()
    assert fallback_font is not None
    assert fallback_font.get_name() == PDType1Font.HELVETICA
    assert das.get_font_size() == pytest.approx(12, abs=0.001)


def test_wrong_number_of_color_arguments(
    fixture: tuple[PDResources, COSName, PDType1Font],
) -> None:
    """Ports upstream ``testWrongNumberOfColorArguments`` (Java lines 75-81).

    Two-component ``rg`` is invalid; constructor must raise.
    """
    resources, _, _ = fixture
    sample_string = COSString("/Helvetica 12 Tf 0.305 0.627 rg")
    with pytest.raises(OSError):
        PDDefaultAppearanceString(sample_string, resources)


# --- PDFBOX-6404 ------------------------------------------------------------


def _appearance_stream(fonts: COSDictionary | None = None) -> PDAppearanceStream:
    appearance_stream = PDAppearanceStream(COSStream())
    if fonts is not None:
        stream_resources = COSDictionary()
        stream_resources.set_item(_FONT, fonts)
        appearance_stream.get_cos_object().set_item(
            COSName.get_pdf_name("Resources"), stream_resources
        )
    return appearance_stream


def _get_stream_font(appearance_stream: PDAppearanceStream, name: COSName) -> COSBase | None:
    resources = appearance_stream.get_resources()
    assert resources is not None
    fonts = resources.get_cos_object().get_cos_dictionary(_FONT)
    assert fonts is not None
    return fonts.get_dictionary_object(name)


def test_copy_needed_resources_adds_missing_font(
    fixture: tuple[PDResources, COSName, PDType1Font],
) -> None:
    resources, name, helvetica = fixture
    das = PDDefaultAppearanceString(COSString(f"/{name.get_name()} 12 Tf"), resources)
    appearance_stream = _appearance_stream()

    das.copy_needed_resources_to(appearance_stream)

    assert _get_stream_font(appearance_stream, name) is helvetica.get_cos_object()


def test_copy_needed_resources_keeps_existing_font(
    fixture: tuple[PDResources, COSName, PDType1Font],
) -> None:
    """An existing font entry with the same name is left intact (ISO 32000-2,
    12.7.4.3) and is not loaded. It is a Type0 font without descendant fonts,
    so loading it would fail."""
    resources, name, _ = fixture
    das = PDDefaultAppearanceString(COSString(f"/{name.get_name()} 12 Tf"), resources)
    existing_font = COSDictionary()
    existing_font.set_item(COSName.get_pdf_name("Type"), _FONT)
    existing_font.set_name(COSName.get_pdf_name("Subtype"), "Type0")
    fonts = COSDictionary()
    fonts.set_item(name, existing_font)
    appearance_stream = _appearance_stream(fonts)

    das.copy_needed_resources_to(appearance_stream)

    assert _get_stream_font(appearance_stream, name) is existing_font


def test_copy_needed_resources_replaces_entry_that_is_not_a_font(
    fixture: tuple[PDResources, COSName, PDType1Font],
) -> None:
    resources, name, helvetica = fixture
    das = PDDefaultAppearanceString(COSString(f"/{name.get_name()} 12 Tf 0 g"), resources)
    fonts = COSDictionary()
    fonts.set_item(name, COSInteger.ONE)
    appearance_stream = _appearance_stream(fonts)

    das.copy_needed_resources_to(appearance_stream)

    assert _get_stream_font(appearance_stream, name) is helvetica.get_cos_object()


def test_copy_needed_resources_does_not_reload_existing_font(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The appearance stream resources already hold the /DA font. Upstream
    counts how often the font program is parsed; fonts are parsed on demand
    here, so this counts how often a font object is created."""
    created: list[COSBase] = []
    create_font = PDFontFactory.create_font

    def counting_create_font(*args: Any, **kwargs: Any) -> PDFont | None:
        created.append(args[0])
        return create_font(*args, **kwargs)

    monkeypatch.setattr(PDFontFactory, "create_font", counting_create_font)
    name = COSName.get_pdf_name("F1")
    font = _embedded_true_type_font()
    fonts = COSDictionary()
    fonts.set_item(name, font)
    default_resources = COSDictionary()
    default_resources.set_item(_FONT, fonts)
    das = PDDefaultAppearanceString(COSString("/F1 12 Tf 0 g"), PDResources(default_resources))
    assert das.get_font() is not None
    assert len(created) == 1

    stream_fonts = COSDictionary()
    stream_fonts.set_item(name, font)
    appearance_stream = _appearance_stream(stream_fonts)
    das.copy_needed_resources_to(appearance_stream)
    das.copy_needed_resources_to(appearance_stream)

    assert len(created) == 1
    assert _get_stream_font(appearance_stream, name) is font


def _embedded_true_type_font() -> COSDictionary:
    """A TrueType font dictionary embedding LiberationSans."""
    font_file = COSStream()
    font_file.set_raw_data(_LIBERATION_SANS.read_bytes())
    descriptor = COSDictionary()
    descriptor.set_name(COSName.get_pdf_name("Type"), "FontDescriptor")
    descriptor.set_name(COSName.get_pdf_name("FontName"), "LiberationSans")
    descriptor.set_int(COSName.get_pdf_name("Flags"), 32)
    descriptor.set_item(COSName.get_pdf_name("FontFile2"), font_file)
    font = COSDictionary()
    font.set_item(COSName.get_pdf_name("Type"), _FONT)
    font.set_name(COSName.get_pdf_name("Subtype"), "TrueType")
    font.set_name(COSName.get_pdf_name("BaseFont"), "LiberationSans")
    font.set_name(COSName.get_pdf_name("Encoding"), "WinAnsiEncoding")
    font.set_item(COSName.get_pdf_name("FontDescriptor"), descriptor)
    return font


def test_repeated_appearance_generation_parses_the_font_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PDFBOX-6404 for a loaded document, where the font of /DR is an
    indirect object."""
    out = io.BytesIO()
    with PDDocument() as document:
        page = PDPage()
        document.add_page(page)
        acro_form = PDAcroForm(document)
        document.get_document_catalog().set_acro_form(acro_form)
        resources = PDResources()
        font = PDFontFactory.create_font(_embedded_true_type_font())
        assert font is not None
        resources.put(COSName.get_pdf_name("F1"), font)
        acro_form.set_default_resources(resources)
        field = PDTextField(acro_form)
        field.set_partial_name("text")
        field.set_default_appearance("/F1 12 Tf 0 g")
        widget = field.get_widgets()[0]
        widget.set_rectangle(PDRectangle(50, 700, 200, 20))
        widget.set_page(page)
        page.set_annotations([widget])
        acro_form.set_fields([field])
        document.save(out)

    parsed: list[int] = []
    from_bytes = TrueTypeFont.from_bytes

    def counting_from_bytes(data: bytes) -> TrueTypeFont:
        parsed.append(len(data))
        return from_bytes(data)

    monkeypatch.setattr(TrueTypeFont, "from_bytes", counting_from_bytes)
    with PDDocument.load(out.getvalue()) as document:
        loaded_form = document.get_document_catalog().get_acro_form()
        assert loaded_form is not None
        loaded_field = loaded_form.get_field("text")
        assert isinstance(loaded_field, PDTextField)
        for i in range(5):
            loaded_field.set_value(f"value {i}")
    assert len(parsed) == 1
