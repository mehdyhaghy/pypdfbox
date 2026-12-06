"""Color and image byte quantization follows upstream's Java arithmetic.

``PDColor.toRGB`` and ``SampledImageReader`` use ``Math.round`` on a
``float`` product (half up), while ``toRGBImage`` of the CIE spaces, Lab and
the Indexed color table store a ``float`` into an integer raster or cast it
with ``(int)``, which truncates.
"""

from __future__ import annotations

from PIL import Image

from pypdfbox.cos import COSArray, COSDictionary, COSFloat, COSInteger, COSName, COSString
from pypdfbox.pdmodel.graphics.color.pd_cal_gray import PDCalGray
from pypdfbox.pdmodel.graphics.color.pd_color import PDColor
from pypdfbox.pdmodel.graphics.color.pd_color_space import java_round_byte, trunc_byte
from pypdfbox.pdmodel.graphics.color.pd_device_gray import PDDeviceGray
from pypdfbox.pdmodel.graphics.color.pd_device_rgb import PDDeviceRGB
from pypdfbox.pdmodel.graphics.color.pd_indexed import PDIndexed
from pypdfbox.pdmodel.graphics.color.pd_lab import PDLab
from pypdfbox.pdmodel.graphics.image import pd_image_x_object as image_mod
from pypdfbox.pdmodel.graphics.image.sampled_image_reader import _sample_to_byte

_LAB_PIXELS = [(128, 128, 128), (200, 50, 180), (30, 220, 90), (255, 0, 255)]


def test_java_round_byte_uses_float_product_half_up() -> None:
    # 0.3f * 255 is exactly 76.5 in single precision, 76.4999... in double.
    assert java_round_byte(0.3) == 77
    assert java_round_byte(0.5) == 128
    assert java_round_byte(0.7) == 179
    assert java_round_byte(-0.2) == 0
    assert java_round_byte(1.5) == 255
    assert java_round_byte(float("nan")) == 0


def test_trunc_byte_truncates_float_product() -> None:
    assert trunc_byte(0.5) == 127
    assert trunc_byte(0.999) == 254
    assert trunc_byte(1.0) == 255
    assert trunc_byte(-0.1) == 0
    assert trunc_byte(float("nan")) == 0
    # every byte survives the b / 255f * 255f round trip
    assert all(trunc_byte(b / 255.0) == b for b in range(256))


def test_pd_color_to_rgb_int_matches_pdfbox() -> None:
    # PDFBox 3.0.8: new PDColor({0.3f, 0.5f, 0.7f}, DeviceRGB).toRGB() == 0x4d80b3
    color = PDColor([0.3, 0.5, 0.7], PDDeviceRGB.INSTANCE)
    assert color.to_rgb_int() == 0x4D80B3


def test_lab_to_rgb_image_truncates() -> None:
    lab = PDLab()
    raw = bytes(v for px in _LAB_PIXELS for v in px)
    image = lab.to_rgb_image(raw, len(_LAB_PIXELS), 1)
    got = list(image.tobytes())
    for i, (lb, ab, bb) in enumerate(_LAB_PIXELS):
        rgb = lab.to_rgb([lb / 255 * 100, -100 + ab / 255 * 200, -100 + bb / 255 * 200])
        assert got[3 * i : 3 * i + 3] == [trunc_byte(v) for v in rgb]
    # (200, 50, 180) -> r*255 = 54.83..., truncated rather than rounded
    assert got[3:6] == [54, 222, 112]


def test_indexed_table_comes_from_base_to_rgb_image() -> None:
    lab = PDLab()
    raw = bytes(v for px in _LAB_PIXELS for v in px)
    arr = COSArray()
    arr.add(COSName.get_pdf_name("Indexed"))
    arr.add(lab.get_cos_object())
    arr.add(COSInteger.get(len(_LAB_PIXELS) - 1))
    arr.add(COSString(raw))
    indexed = PDIndexed(arr)
    expected = lab.to_rgb_image(raw, len(_LAB_PIXELS), 1).tobytes()
    table = indexed.init_rgb_color_table()
    assert [v for entry in table for v in entry] == list(expected)


def test_indexed_over_device_rgb_keeps_palette_bytes() -> None:
    palette = bytes([0, 77, 128, 179, 254, 255])
    arr = COSArray()
    arr.add(COSName.get_pdf_name("Indexed"))
    arr.add(COSName.get_pdf_name("DeviceRGB"))
    arr.add(COSInteger.get(1))
    arr.add(COSString(palette))
    table = PDIndexed(arr).init_rgb_color_table()
    assert table == [(0, 77, 128), (179, 254, 255)]


def test_device_spaces_to_rgb_image_copy_samples() -> None:
    data = bytes(range(0, 256, 17))
    gray = PDDeviceGray.INSTANCE.to_rgb_image(data, len(data), 1)
    assert list(gray.tobytes()) == [v for v in data for _ in range(3)]
    rgb_data = bytes(range(0, 255, 5))[:15]
    rgb = PDDeviceRGB.INSTANCE.to_rgb_image(rgb_data, 5, 1)
    assert rgb.tobytes() == rgb_data


def test_cal_gray_to_rgb_image_truncates() -> None:
    arr = COSArray()
    arr.add(COSName.get_pdf_name("CalGray"))
    d = COSDictionary()
    wp = COSArray()
    for v in (0.9505, 1.0, 1.089):
        wp.add(COSFloat(v))
    d.set_item("WhitePoint", wp)
    d.set_item("Gamma", COSFloat(2.2))
    arr.add(d)
    cs = PDCalGray(arr)
    samples = bytes([0, 64, 128, 200, 255])
    got = list(cs.to_rgb_image(samples, len(samples), 1).tobytes())
    for i, s in enumerate(samples):
        rgb = cs.to_rgb([s / 255.0])
        assert got[3 * i : 3 * i + 3] == [trunc_byte(v) for v in rgb]


def test_sampled_image_reader_float_decode() -> None:
    # output is renormalized by the decode span: (1/6 + 0.5) / 2 * 255 = 85
    assert _sample_to_byte(1, -0.5, 1.5, 3) == 85
    # 4-bit sample 3 over [0 1]: 0.2f * 255 = 51
    assert _sample_to_byte(3, 0.0, 1.0, 15) == 51
    # inverted decode
    assert _sample_to_byte(0, 1.0, 0.0, 255) == 255
    assert _sample_to_byte(255, 1.0, 0.0, 255) == 0
    # zero-width range: 0 / 0 is NaN and Math.round(NaN) is 0
    assert _sample_to_byte(7, 0.4, 0.4, 15) == 0


class _MatteBase:
    def __init__(self, matte: list[float]) -> None:
        self._matte = matte

    def extract_matte(self, _smask: object) -> list[float]:
        return self._matte


def test_matte_unpremultiply_uses_java_fixed_point() -> None:
    rgba = Image.new("RGBA", (3, 1))
    rgba.putpixel((0, 0), (100, 200, 0, 255))
    rgba.putpixel((1, 0), (100, 10, 255, 255))
    rgba.putpixel((2, 0), (50, 60, 70, 255))
    alpha = Image.new("L", (3, 1))
    alpha.putpixel((0, 0), 128)
    alpha.putpixel((1, 0), 64)
    alpha.putpixel((2, 0), 0)

    out = image_mod._unpremultiply_matte(rgba, alpha, _MatteBase([0.5, 0.5, 0.5]), None)

    def java(c: int, a: int) -> int:
        # PDImageXObject.applyMask with matte 0.5 (Q16.15)
        factor = 255 << 15
        m = round(factor * 0.5) * 255
        mh = m // 255 + (1 << 14)
        num = c * factor - m
        q = -((-num) // a) if num < 0 else num // a  # Java truncating division
        return max(0, min(255, (q + mh) >> 15))

    assert out.getpixel((0, 0))[:3] == (java(100, 128), java(200, 128), java(0, 128))
    assert out.getpixel((0, 0))[:3] == (73, 255, 0)
    assert out.getpixel((1, 0))[:3] == (java(100, 64), java(10, 64), java(255, 64))
    # alpha 0 leaves the pixel untouched
    assert out.getpixel((2, 0))[:3] == (50, 60, 70)
