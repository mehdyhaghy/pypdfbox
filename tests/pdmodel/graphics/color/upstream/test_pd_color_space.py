"""Ported parity tests for the abstract ``PDColorSpace`` base class.

Upstream Apache PDFBox does not ship a dedicated ``PDColorSpaceTest.java``
(coverage of the abstract base lives in subclass tests and integration
tests). The cases here exercise the surface that is genuinely defined on
the base class itself per ``PDColorSpace.java``: ``create`` dispatch,
``createFromCOSObject`` resource-cache plumbing, the abstract ``toRGB``
contract, the protected AWT helpers, and ``getCOSObject``.
"""

import pytest

from pypdfbox.cos import (
    COSArray,
    COSBase,
    COSDictionary,
    COSInteger,
    COSName,
    COSNull,
    COSString,
)
from pypdfbox.cos.cos_object import COSObject
from pypdfbox.pdmodel.graphics.color.pd_color_space import PDColorSpace
from pypdfbox.pdmodel.graphics.color.pd_device_cmyk import PDDeviceCMYK
from pypdfbox.pdmodel.graphics.color.pd_device_gray import PDDeviceGray
from pypdfbox.pdmodel.graphics.color.pd_device_rgb import PDDeviceRGB
from pypdfbox.pdmodel.graphics.color.pd_indexed import PDIndexed
from pypdfbox.pdmodel.pd_resources import PDResources


def _default_indexed() -> PDIndexed:
    """Build ``[/Indexed /DeviceRGB 255 null]`` — the array that PDFBox
    3.x's no-arg ``PDIndexed()`` constructed. PDFBox 4.0 made that
    constructor private (adopted in pypdfbox 2.0.0), so the array is
    spelled out here instead."""
    from pypdfbox.cos import COSArray, COSInteger, COSName, COSNull
    from pypdfbox.pdmodel.graphics.color.pd_device_rgb import PDDeviceRGB
    from pypdfbox.pdmodel.graphics.color.pd_indexed import PDIndexed

    arr = COSArray()
    arr.add(COSName.get_pdf_name("Indexed"))
    arr.add(PDDeviceRGB.INSTANCE.get_cos_object())
    arr.add(COSInteger.get(255))
    arr.add(COSNull.NULL)
    return PDIndexed(arr)

# ---------- to_rgb (PDColorSpace.toRGB, line 306) ----------


def test_to_rgb_device_rgb_is_identity() -> None:
    # Upstream PDDeviceRGB.toRGB returns the input unchanged.
    assert PDDeviceRGB.INSTANCE.to_rgb([0.25, 0.5, 0.75]) == [0.25, 0.5, 0.75]


def test_to_rgb_device_gray_replicates_component() -> None:
    assert PDDeviceGray.INSTANCE.to_rgb([0.4]) == [0.4, 0.4, 0.4]


def test_to_rgb_device_cmyk_white() -> None:
    assert PDDeviceCMYK.INSTANCE.to_rgb([0.0, 0.0, 0.0, 0.0]) == [1.0, 1.0, 1.0]


def test_to_rgb_device_cmyk_black_via_k() -> None:
    assert PDDeviceCMYK.INSTANCE.to_rgb([0.0, 0.0, 0.0, 1.0]) == [0.0, 0.0, 0.0]


def test_to_rgb_default_returns_three_floats() -> None:
    # The base-class default delegates to PDColor.to_rgb so even
    # subclasses that don't override (Indexed, Lab, DeviceColorSpace)
    # still answer the contract: 3 floats in [0, 1].
    indexed = _default_indexed()
    rgb = indexed.to_rgb(indexed.get_initial_color().get_components())
    assert len(rgb) == 3
    for channel in rgb:
        assert 0.0 <= channel <= 1.0


# ---------- _create_from_cos_object (PDColorSpace.createFromCOSObject, line 244) ----------


def test_create_from_cos_object_unwraps_referenced_name() -> None:
    # COSObject -> COSName(DeviceRGB) should resolve to the singleton.
    cos_obj = COSObject(1, 0, resolved=COSName.get_pdf_name("DeviceRGB"))
    assert PDColorSpace.create(cos_obj) is PDDeviceRGB.INSTANCE


def test_create_from_cos_object_unwraps_array() -> None:
    # COSObject -> COSArray([/Indexed ...]) -> PDIndexed instance.
    array = COSArray()
    array.add(COSName.get_pdf_name("Indexed"))
    for _ in range(3):
        array.add(COSNull.NULL)
    cos_obj = COSObject(2, 0, resolved=array)
    cs = PDColorSpace.create(cos_obj)
    assert isinstance(cs, PDIndexed)


def test_create_from_cos_object_no_resources_returns_none_for_unknown_name() -> None:
    # Without resources, named non-device entries cannot be resolved.
    cos_obj = COSObject(3, 0, resolved=COSName.get_pdf_name("CS0"))
    assert PDColorSpace.create(cos_obj) is None


# ---------- to_rgb_image_awt / to_raw_image_awt stubs ----------


def test_to_rgb_image_awt_delegates_to_to_rgb_image() -> None:
    # The AWT overload has no Python analogue — it ignores the AWT
    # color-space argument and calls through to the regular path.
    from PIL import Image

    raster = bytes([10, 20, 30, 40, 50, 60])  # 2 RGB pixels
    img = PDDeviceRGB.INSTANCE.to_rgb_image_awt(raster, None, 2, 1)
    assert isinstance(img, Image.Image)
    assert img.size == (2, 1)
    assert img.mode == "RGB"


def test_to_raw_image_awt_delegates_to_to_raw_image() -> None:
    from PIL import Image

    raster = bytes([100, 150, 200])
    img = PDDeviceRGB.INSTANCE.to_raw_image_awt(raster, None, 1, 1)
    assert isinstance(img, Image.Image)
    assert img.getpixel((0, 0)) == (100, 150, 200)


# ---------- get_cos_object ----------


def test_get_cos_object_for_array_form_returns_array() -> None:
    indexed = _default_indexed()
    assert indexed.get_cos_object() is indexed.get_array()


def test_get_cos_object_for_device_returns_name() -> None:
    # PDDeviceColorSpace overrides get_cos_object to return the device
    # name (DeviceGray/RGB/CMYK) rather than an array — the COSWriter
    # serialises that name into the resources dictionary.
    obj = PDDeviceGray.INSTANCE.get_cos_object()
    assert obj == COSName.get_pdf_name("DeviceGray")


# ---------- get_default_decode (line 292, default rule) ----------


def test_get_default_decode_repeats_zero_one_per_component() -> None:
    # Default rule from PDColorSpace.getDefaultDecode: [0, 1] per
    # component. PDDeviceRGB has 3 components, so 6 entries.
    assert PDDeviceRGB.INSTANCE.get_default_decode(8) == [0.0, 1.0, 0.0, 1.0, 0.0, 1.0]


# ---------- create dispatch invariants (PDColorSpace.create, line 55) ----------


def test_create_none_returns_none() -> None:
    assert PDColorSpace.create(None) is None


def test_create_unknown_array_head_returns_none() -> None:
    array = COSArray()
    array.add(COSName.get_pdf_name("BogusCS"))
    # Upstream raises IOException; pypdfbox returns None for the
    # structural dispatch and lets callers decide. Documented divergence
    # from upstream — see CHANGES.md.
    assert PDColorSpace.create(array) is None


def test_create_pattern_name_returns_pattern_instance() -> None:
    from pypdfbox.pdmodel.graphics.color.pd_pattern import PDPattern

    cs = PDColorSpace.create(COSName.get_pdf_name("Pattern"))
    assert isinstance(cs, PDPattern)


# ---------- abstract surface guard ----------


def test_pd_color_space_is_abstract() -> None:
    # PDColorSpace cannot be instantiated directly — it inherits from ABC
    # and declares get_name/get_number_of_components/get_initial_color
    # as @abstractmethod.
    with pytest.raises(TypeError):
        PDColorSpace()  # type: ignore[abstract]


# ---------- PDColorSpaceTest.java (PDFBOX-6421, PDFBOX-3070) ----------


_CS0 = COSName.get_pdf_name("CS0")
_CS1 = COSName.get_pdf_name("CS1")
_DEFAULT_RGB = COSName.get_pdf_name("DefaultRGB")
_DEVICE_RGB = COSName.get_pdf_name("DeviceRGB")


def _array(*elements: COSBase | str | int) -> COSArray:
    array = COSArray()
    for element in elements:
        if isinstance(element, str):
            element = COSName.get_pdf_name(element)
        elif isinstance(element, int):
            element = COSInteger.get(element)
        array.add(element)
    return array


def _resources(entries: dict[COSName, COSBase]) -> PDResources:
    color_spaces = COSDictionary()
    for name, value in entries.items():
        color_spaces.set_item(name, value)
    dictionary = COSDictionary()
    dictionary.set_item(COSName.get_pdf_name("ColorSpace"), color_spaces)
    return PDResources(dictionary)


def _tint_function(outputs: int) -> COSDictionary:
    function = COSDictionary()
    function.set_int("FunctionType", 2)
    function.set_item("Domain", _array(0, 1))
    function.set_item("C0", _array(*[0] * outputs))
    function.set_item("C1", _array(*[1] * outputs))
    function.set_int("N", 1)
    return function


def test_device_n_too_short() -> None:
    with pytest.raises(OSError):
        PDColorSpace.create(_array("DeviceN"))


def test_self_referencing_name() -> None:
    with pytest.raises(OSError):
        PDColorSpace.create(_CS0, _resources({_CS0: _CS0}))


def test_names_referencing_each_other() -> None:
    resources = _resources({_CS0: _CS1, _CS1: _CS0})
    with pytest.raises(OSError):
        PDColorSpace.create(_CS0, resources)
    # a second attempt must fail the same way
    with pytest.raises(OSError):
        PDColorSpace.create(_CS0, resources)


def test_recursion_through_array() -> None:
    indexed = _array("Indexed", _CS0, 0, COSString(b"abc"))
    with pytest.raises(OSError):
        PDColorSpace.create(_CS0, _resources({_CS0: indexed}))


def test_default_color_space_referring_back_to_device() -> None:
    resources = _resources({_DEFAULT_RGB: _CS0, _CS0: _DEVICE_RGB})
    assert PDColorSpace.create(_DEVICE_RGB, resources) is PDDeviceRGB.INSTANCE


def test_default_color_space_used_by_name() -> None:
    resources = _resources({_DEFAULT_RGB: _DEVICE_RGB})
    assert PDColorSpace.create(_DEFAULT_RGB, resources) is PDDeviceRGB.INSTANCE


def test_default_color_space_with_device_base() -> None:
    # a DeviceN default whose alternate is DeviceRGB, used for DeviceRGB itself
    device_n = _array("DeviceN", _array("A", "B", "C"), "DeviceRGB", _tint_function(3))
    resources = _resources({_DEFAULT_RGB: device_n})
    color_space = PDColorSpace.create(_DEVICE_RGB, resources)
    assert color_space is not None
    assert color_space.get_name() == "DeviceN"


def test_deprecated_methods() -> None:
    resources = _resources({_DEFAULT_RGB: _DEVICE_RGB})
    for was_default in (False, True):
        assert (
            PDColorSpace.create(_DEVICE_RGB, resources, was_default)
            is PDDeviceRGB.INSTANCE
        )
        assert (
            resources.get_color_space(_DEFAULT_RGB, was_default)
            is PDDeviceRGB.INSTANCE
        )


def test_pdfbox_3070() -> None:
    default_cmyk = COSName.get_pdf_name("DefaultCMYK")
    resources = _resources({default_cmyk: COSName.get_pdf_name("DeviceCMYK")})
    assert resources.get_color_space(default_cmyk) is PDDeviceCMYK.INSTANCE


# ---------- forbidden nested color spaces (PDFBOX-6411, PDFBOX-6421) ----------


@pytest.mark.parametrize("default", ["Lab", "Indexed", "Pattern"])
def test_forbidden_default_color_space(default: str) -> None:
    value: COSBase = {
        "Lab": _array("Lab", COSDictionary()),
        "Indexed": _array("Indexed", "DeviceGray", 0, COSString(b"a")),
        "Pattern": COSName.get_pdf_name("Pattern"),
    }[default]
    with pytest.raises(OSError, match=f"Invalid default colorSpace: {default}"):
        PDColorSpace.create(_DEVICE_RGB, _resources({_DEFAULT_RGB: value}))


@pytest.mark.parametrize(
    ("kind", "nested"),
    [
        (kind, nested)
        for kind in ("Separation", "DeviceN", "Indexed")
        for nested in ("Indexed", "Pattern", "Separation", "DeviceN")
        if not (kind == "Indexed" and nested in ("Separation", "DeviceN"))
    ],
)
@pytest.mark.parametrize("named", [False, True], ids=["direct", "named"])
def test_forbidden_nested_color_space(kind: str, nested: str, named: bool) -> None:
    inner = {
        "Indexed": _array("Indexed", "DeviceGray", 0, COSString(b"a")),
        "Pattern": _array("Pattern", "DeviceGray"),
        "Separation": _array("Separation", "S", "DeviceGray", _tint_function(1)),
        "DeviceN": _array("DeviceN", _array("S"), "DeviceGray", _tint_function(1)),
    }[nested]
    entry: COSBase = _CS0 if named else inner
    outer = {
        "Indexed": _array("Indexed", entry, 0, COSString(b"a")),
        "Separation": _array("Separation", "X", entry, _tint_function(1)),
        "DeviceN": _array("DeviceN", _array("X"), entry, _tint_function(1)),
    }[kind]
    with pytest.raises(OSError, match=f"(?i)illegal .*: {nested}"):
        PDColorSpace.create(outer, _resources({_CS0: inner}))


def test_self_containing_arrays_raise_instead_of_recursing() -> None:
    for kind, index in (("Indexed", 1), ("Separation", 2), ("DeviceN", 2), ("Pattern", 1)):
        array = _array(kind, "X", "X", _tint_function(1))
        array.set(index, array)
        with pytest.raises(OSError):
            PDColorSpace.create(array)
        # the same through a dictionary with a /ColorSpace entry
        wrapper = COSDictionary()
        wrapper.set_item("ColorSpace", array)
        array.set(index, wrapper)
        with pytest.raises(OSError):
            color_space = PDColorSpace.create(array)
            assert color_space is not None
            color_space.to_rgb([0.5])


def test_named_alternate_color_space_is_resolved() -> None:
    separation = _array("Separation", "X", _CS0, _tint_function(3))
    color_space = PDColorSpace.create(separation, _resources({_CS0: _DEVICE_RGB}))
    assert color_space is not None
    assert color_space.to_rgb([1.0]) == (1.0, 1.0, 1.0)


def test_device_n_with_illegal_process_color_space() -> None:
    process = COSDictionary()
    process.set_item("ColorSpace", _array("Pattern", "DeviceGray"))
    attributes = COSDictionary()
    attributes.set_item("Process", process)
    array = _array("DeviceN", _array("X"), "DeviceGray", _tint_function(1), attributes)
    with pytest.raises(OSError, match="Illegal DeviceN process colorspace: Pattern"):
        PDColorSpace.create(array)


def test_device_n_colorant_containing_the_device_n_uses_the_tint_transform() -> None:
    colorants = COSDictionary()
    attributes = COSDictionary()
    attributes.set_item("Colorants", colorants)
    array = _array("DeviceN", _array("X"), "DeviceGray", _tint_function(1), attributes)
    colorants.set_item("X", array)
    color_space = PDColorSpace.create(array)
    assert color_space is not None
    assert color_space.to_rgb([1.0]) == (1.0, 1.0, 1.0)
