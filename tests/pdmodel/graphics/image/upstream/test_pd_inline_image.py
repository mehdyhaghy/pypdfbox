"""Ported upstream tests from
``pdfbox/src/test/java/org/apache/pdfbox/pdmodel/graphics/image/PDInlineImageTest.java``.

Translated from JUnit 5 to pytest per the project's "Test Porting Conventions".

Skipped upstream tests (require rendering-cluster work):

- ``testInlineImage`` — the body is split: dictionary/COS metadata is
  ported as :func:`test_inline_image_metadata` and the new
  :func:`test_inline_image_stencil_image_dimensions` /
  :func:`test_inline_image_get_image_dimensions` cover the rendering
  surface. The ``ImageIO`` round-trip, ``PDPageContentStream.drawImage``
  and ``PDFRenderer.renderImage`` parts remain rendering-cluster work.
- ``testShortCCITT1`` / ``testShortCCITT2`` / ``testShortCCITT3`` — exercise
  ``getImage()`` returning a ``BufferedImage.TYPE_BYTE_GRAY`` raster,
  again rendering-cluster work. The CCITTFax filter itself is ported,
  but the inline-image to-raster pipeline is not.

Ported here are the malformed-``/D`` defensive accessor
(``testGetDecodeWithInvalidType``), the metadata half of
``testInlineImage`` and stencil-image / image-dimension parity
assertions exercisable today.
"""
import io

import pytest

from pypdfbox.cos import (
    COSArray,
    COSDictionary,
    COSInteger,
    COSName,
)
from pypdfbox.filter import FilterFactory
from pypdfbox.pdmodel.graphics.image import PDInlineImage


def test_get_decode_with_invalid_type() -> None:
    # Test 1: /D set to integer (should return None, not raise)
    dict_ = COSDictionary()
    dict_.set_boolean(COSName.get_pdf_name("IM"), True)
    dict_.set_int(COSName.get_pdf_name("W"), 1)
    dict_.set_int(COSName.get_pdf_name("H"), 1)
    dict_.set_int(COSName.get_pdf_name("BPC"), 1)
    dict_.set_int(COSName.get_pdf_name("D"), 123)  # wrong type: integer

    data = b"\x00"
    inline_image = PDInlineImage(dict_, data, None)
    assert inline_image.get_decode() is None, (
        "get_decode() should return None for non-array /D value"
    )

    # Test 2: /D set to valid COSArray (still works)
    dict2 = COSDictionary()
    dict2.set_boolean(COSName.get_pdf_name("IM"), True)
    dict2.set_int(COSName.get_pdf_name("W"), 1)
    dict2.set_int(COSName.get_pdf_name("H"), 1)
    dict2.set_int(COSName.get_pdf_name("BPC"), 1)
    decode_array = COSArray()
    decode_array.add(COSInteger.ONE)
    decode_array.add(COSInteger.ZERO)
    dict2.set_item(COSName.get_pdf_name("D"), decode_array)

    inline_image2 = PDInlineImage(dict2, data, None)
    assert inline_image2.get_decode() is not None, (
        "get_decode() should return array for valid /D value"
    )
    assert inline_image2.get_decode().size() == 2

    # Test 3: /D not set (should return None)
    dict3 = COSDictionary()
    dict3.set_boolean(COSName.get_pdf_name("IM"), True)
    dict3.set_int(COSName.get_pdf_name("W"), 1)
    dict3.set_int(COSName.get_pdf_name("H"), 1)
    dict3.set_int(COSName.get_pdf_name("BPC"), 1)

    inline_image3 = PDInlineImage(dict3, data, None)
    assert inline_image3.get_decode() is None, (
        "get_decode() should return None when /D is not set"
    )


# Inline-image *metadata* parity from the body of upstream's testInlineImage —
# the BufferedImage / Paint / ImageIO assertions are skipped (see module
# docstring), but the dictionary-readback assertions are exercisable now.


def test_inline_image_metadata() -> None:
    dict_ = COSDictionary()
    dict_.set_boolean(COSName.get_pdf_name("IM"), True)
    width = 31
    height = 27
    dict_.set_int(COSName.get_pdf_name("W"), width)
    dict_.set_int(COSName.get_pdf_name("H"), height)
    dict_.set_int(COSName.get_pdf_name("BPC"), 1)

    rowbytes = width // 8
    if rowbytes * 8 < width:
        rowbytes += 1

    datalen = rowbytes * height
    data = bytearray(datalen)
    for i in range(datalen):
        data[i] = 0b10101010 if (i // 4 % 2 == 0) else 0

    inline_image1 = PDInlineImage(dict_, bytes(data), None)
    assert inline_image1.is_stencil()
    assert inline_image1.get_width() == width
    assert inline_image1.get_height() == height
    assert inline_image1.get_bits_per_component() == 1

    dict2 = COSDictionary()
    dict2.add_all(dict_)
    decode_array = COSArray()
    decode_array.add(COSInteger.ONE)
    decode_array.add(COSInteger.ZERO)
    dict2.set_item(COSName.get_pdf_name("Decode"), decode_array)

    inline_image2 = PDInlineImage(dict2, bytes(data), None)
    assert inline_image2.get_decode() is not None
    assert inline_image2.get_decode().size() == 2


def test_inline_image_get_stencil_image_requires_stencil() -> None:
    """Mirrors the upstream contract on ``getStencilImage(Paint)``: when
    the image is not a stencil, the call raises (Java throws
    ``IllegalStateException``; the Pythonic analogue is ``ValueError``)."""
    dict_ = COSDictionary()
    dict_.set_int(COSName.get_pdf_name("W"), 8)
    dict_.set_int(COSName.get_pdf_name("H"), 8)
    dict_.set_int(COSName.get_pdf_name("BPC"), 8)
    dict_.set_item(COSName.get_pdf_name("CS"), COSName.get_pdf_name("G"))
    img = PDInlineImage(dict_, b"\x00" * 64, None)
    with pytest.raises(ValueError, match="not a stencil"):
        img.get_stencil_image(None)


def test_inline_image_get_raw_raster_returns_decoded_bytes() -> None:
    """Mirrors upstream ``PDInlineImage#getRawRaster()`` (Java line 365).
    For inline images the decoded payload is already buffered, so the
    raw-raster surface aliases :meth:`get_data`."""
    payload = bytes(range(16))
    dict_ = COSDictionary()
    dict_.set_int(COSName.get_pdf_name("W"), 4)
    dict_.set_int(COSName.get_pdf_name("H"), 4)
    dict_.set_int(COSName.get_pdf_name("BPC"), 8)
    img = PDInlineImage(dict_, payload, None)
    assert img.get_raw_raster() == payload
    assert img.get_raw_raster() == img.get_data()


def test_inline_image_get_image_decodes_stencil_bilevel() -> None:
    """``get_image`` decodes a 1-bit stencil's bilevel raster, mirroring
    upstream ``PDInlineImage#getImage()`` (Java line 353): PDFBox's
    ``getImage()`` on a stencil returns the decoded 1-bit DeviceGray
    raster (verified live via the InlineImgProbe oracle — an all-1s
    stencil decodes to an all-white raster), not null."""
    dict_ = COSDictionary()
    dict_.set_boolean(COSName.get_pdf_name("IM"), True)
    dict_.set_int(COSName.get_pdf_name("W"), 8)
    dict_.set_int(COSName.get_pdf_name("H"), 1)
    dict_.set_int(COSName.get_pdf_name("BPC"), 1)
    img = PDInlineImage(dict_, b"\xff", None)
    out = img.get_image()
    assert out is not None
    assert out.size == (8, 1)
    # /CS defaults to gray for a stencil; all-1 bits with default decode
    # map to white (255) — matching PDFBox's stencil getImage() output.
    assert list(out.convert("L").get_flattened_data()) == [255] * 8


def test_inline_image_get_raw_image_decodes_stencil_bilevel() -> None:
    """``get_raw_image`` mirrors :meth:`get_image` and now decodes the
    1-bit stencil raster (matching PDFBox's non-null ``getImage()``)."""
    dict_ = COSDictionary()
    dict_.set_boolean(COSName.get_pdf_name("IM"), True)
    dict_.set_int(COSName.get_pdf_name("W"), 8)
    dict_.set_int(COSName.get_pdf_name("H"), 1)
    dict_.set_int(COSName.get_pdf_name("BPC"), 1)
    img = PDInlineImage(dict_, b"\xff", None)
    out = img.get_raw_image()
    assert out is not None
    assert out.size == (8, 1)


def test_inline_image_to_long_name_expands_short_devices() -> None:
    """Mirrors ``PDInlineImage#toLongName`` (Java line 151): ``/G`` →
    ``/DeviceGray``, ``/RGB`` → ``/DeviceRGB``, ``/CMYK`` →
    ``/DeviceCMYK``; everything else passes through identity."""
    img = PDInlineImage(COSDictionary(), b"", None)
    g = COSName.get_pdf_name("G")
    rgb = COSName.get_pdf_name("RGB")
    cmyk = COSName.get_pdf_name("CMYK")
    other = COSName.get_pdf_name("Indexed")
    assert img.to_long_name(g) is COSName.get_pdf_name("DeviceGray")
    assert img.to_long_name(rgb) is COSName.get_pdf_name("DeviceRGB")
    assert img.to_long_name(cmyk) is COSName.get_pdf_name("DeviceCMYK")
    assert img.to_long_name(other) is other


def test_inline_image_create_color_space_resolves_short_name() -> None:
    """Public ``create_color_space`` accepts the raw inline ``/CS`` value
    (a short-form ``COSName`` here) and returns a resolved
    :class:`PDColorSpace`. Mirrors ``PDInlineImage#createColorSpace``
    (Java line 168)."""
    from pypdfbox.pdmodel.graphics.color import PDDeviceRGB

    img = PDInlineImage(COSDictionary(), b"", None)
    cs = img.create_color_space(COSName.get_pdf_name("RGB"))
    assert cs is PDDeviceRGB.INSTANCE


# ---------- limited decoding (PDFBOX-6409) ----------


def _encode(data: bytes, filter_name: str) -> bytes:
    out = io.BytesIO()
    FilterFactory.INSTANCE.get_filter(filter_name).encode(
        io.BytesIO(data), out, COSDictionary()
    )
    return out.getvalue()


def _create_image(
    width: int, height: int, color_space: str, data: bytes, *filters: str
) -> PDInlineImage:
    dictionary = COSDictionary()
    dictionary.set_int("W", width)
    dictionary.set_int("H", height)
    dictionary.set_int("BPC", 8)
    dictionary.set_item("CS", COSName.get_pdf_name(color_space))
    filter_array = COSArray()
    for name in filters:
        filter_array.add(COSName.get_pdf_name(name))
    dictionary.set_item("F", filter_array)
    return PDInlineImage(dictionary, data, None)


_SAMPLES = bytes(i * 13 & 0xFF for i in range(16))
_CHAIN = ("ASCII85Decode", "ASCIIHexDecode", "FlateDecode")


def _encode_with_filter_chain(samples: bytes) -> bytes:
    for name in reversed(_CHAIN):
        samples = _encode(samples, name)
    return samples


def test_decodes_filter_chain() -> None:
    image = _create_image(
        4, 4, "DeviceGray", _encode_with_filter_chain(_SAMPLES), *_CHAIN
    )
    assert image.get_data() == _SAMPLES
    with image.create_input_stream() as stream:
        assert stream.read() == _SAMPLES


def test_create_input_stream_stops_at_filter() -> None:
    encoded = _encode_with_filter_chain(_SAMPLES)
    image = _create_image(4, 4, "DeviceGray", encoded, *_CHAIN)
    with image.create_input_stream(["FlateDecode"]) as stream:
        assert stream.read() == _encode(_SAMPLES, "FlateDecode")
    with image.create_input_stream(["ASCII85Decode"]) as stream:
        assert stream.read() == encoded


def test_skips_image_decoding_into_too_much_data() -> None:
    # 1 MB of zeros compresses to about 1 KB, the image needs 1 byte
    data = _encode(bytes(1024 * 1024), "FlateDecode")
    image = _create_image(1, 1, "DeviceGray", data, "FlateDecode")
    assert image.is_empty()
    assert len(image.get_data()) == 0


def test_create_input_stream_skips_decoding_into_too_much_data() -> None:
    data = _encode(bytes(1024 * 1024), "FlateDecode")
    image = _create_image(1, 1, "DeviceGray", data, "FlateDecode", "DCTDecode")
    with image.create_input_stream(["DCTDecode"]) as stream:
        assert stream.read() == b""


def test_decodes_data_up_to_four_times_the_image_length() -> None:
    # a 64 x 64 gray image needs 4 KB
    samples = bytes(i * 7 & 0xFF for i in range(4 * 64 * 64))
    data = _encode(samples, "FlateDecode")
    image = _create_image(64, 64, "DeviceGray", data, "FlateDecode")
    assert image.get_data() == samples

    # the intermediate hex data is twice as long as the image data
    gray = samples[: 64 * 64]
    data = _encode(_encode(gray, "ASCIIHexDecode"), "FlateDecode")
    image = _create_image(64, 64, "DeviceGray", data, "FlateDecode", "ASCIIHexDecode")
    assert image.get_data() == gray


def test_decodes_short_data_of_image_with_large_dimensions() -> None:
    data = _encode(b"\x01\x02\x03", "FlateDecode")
    image = _create_image(30000, 30000, "DeviceRGB", data, "FlateDecode")
    assert image.get_data() == b"\x01\x02\x03"
