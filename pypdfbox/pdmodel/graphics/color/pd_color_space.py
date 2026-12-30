import math
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

from pypdfbox.cos import COSArray, COSBase, COSDictionary, COSName
from pypdfbox.util.matrix import f32 as _f32

if TYPE_CHECKING:
    from pypdfbox.pdmodel.pd_resources import PDResources

    from .pd_color import PDColor

# Device color space name -> the resource name of its default color space
# (PDF 32000-1 8.6.5.6). Only the long names take part: PDInlineImage expands
# the short ones (G, RGB, CMYK) first.
_DEFAULT_COLOR_SPACE_NAMES: dict[str, COSName] = {
    "DeviceGray": COSName.get_pdf_name("DefaultGray"),
    "DeviceRGB": COSName.get_pdf_name("DefaultRGB"),
    "DeviceCMYK": COSName.get_pdf_name("DefaultCMYK"),
}


def java_round_byte(value: float) -> int:
    """Quantize a unit color component as ``Math.round(value * 255)`` with a
    ``float`` operand (``PDColor.toRGB``, ``SampledImageReader``): the product
    is evaluated in single precision and rounded half up. The result is
    clamped to ``[0, 255]`` (upstream relies on its inputs already being in
    range); ``NaN`` maps to 0 like ``Math.round(Float.NaN)``."""
    if value != value:  # NaN
        return 0
    if value <= 0.0:
        return 0
    if value >= 1.0:
        return 255
    return min(255, math.floor(_f32(_f32(value) * 255.0) + 0.5))


def trunc_byte(value: float) -> int:
    """Quantize a unit color component as ``(int) (value * 255)`` with a
    ``float`` operand: the truncation upstream applies when a ``float[]``
    pixel is stored into an integer raster (``PDCIEBasedColorSpace`` and
    ``PDLab`` ``toRGBImage``) or explicitly cast (``PDIndexed`` color table,
    ``PDSeparation.tintTransform``). Clamped to ``[0, 255]``; ``NaN`` maps
    to 0."""
    if value != value:  # NaN
        return 0
    if value <= 0.0:
        return 0
    if value >= 1.0:
        return 255
    return int(_f32(_f32(value) * 255.0))


class PDColorSpace(ABC):
    """A color space specifies how the colours of graphics objects will be
    painted on the page. Mirrors PDFBox
    ``org.apache.pdfbox.pdmodel.graphics.color.PDColorSpace``.

    Lite surface: factory ``create()``, default decode arrays, best-effort
    raster conversion (``to_rgb_image`` / ``to_raw_image``), and structural
    predicates. Java AWT helpers are compatibility stubs because there is no
    Python equivalent.
    """

    def __init__(self, array: COSArray | None = None) -> None:
        # Subclasses defined by an array form (e.g. ICCBased, Indexed, Lab,
        # CalGray, CalRGB, DeviceN, Separation, Pattern) populate ``array``.
        # Device color spaces leave it as ``None`` and override
        # ``get_cos_object``.
        self._array = array

    @staticmethod
    def create(
        base: COSBase | None,
        resources: PDResources | None = None,
        was_default: bool = False,
        _seen_color_space_dicts: set[int] | None = None,
    ) -> PDColorSpace | None:
        """Build a typed ``PDColorSpace`` from its COS form.

        Mirrors upstream ``PDColorSpace.create(COSBase, PDResources)``:

        - ``None`` → ``None``.
        - ``COSObject`` is unwrapped to its referenced object first.
        - ``COSName`` for a *device* color space (long form
          ``DeviceGray``/``DeviceRGB``/``DeviceCMYK`` or the inline-image
          short form ``G``/``RGB``/``CMYK``) → device singleton, unless
          ``resources`` define a default color space for the long form.
        - ``COSName == "Pattern"`` → colored Pattern color space.
        - any other ``COSName``: looked up in
          ``resources.get_color_space(name)`` when ``resources`` is
          supplied; ``None`` otherwise. This is the standard way named
          color spaces flow from a page's ``/Resources/ColorSpace``
          entry to a typed object.
        - ``COSArray`` whose first element is a known color-space name
          (``Indexed``/``I``, ``Separation``, ``DeviceN``, ``ICCBased``,
          ``CalGray``, ``CalRGB``, ``Lab``, ``Pattern``) → the matching
          array-form color space.

        ``resources`` is keyword-only-ish (positional for upstream
        parity); pass ``None`` for the common case where the dispatch is
        purely structural and no name resolution is needed.

        ``was_default`` is ignored and deprecated, as in upstream's
        ``create(COSBase, PDResources, boolean)`` overload since
        PDFBOX-6421: a default color space that refers back to a device
        color space is detected with
        :meth:`PDResources.is_creating_color_space`.

        A ``COSDictionary`` whose ``/ColorSpace`` entry references a
        valid color-space form is unwrapped (PDFBOX-4833). A
        ``/ColorSpace`` entry that points back to its containing
        dictionary, directly or through another wrapper dictionary
        (PDFBOX-5315), raises :class:`OSError`.
        """
        from pypdfbox.cos.cos_object import COSObject

        from .pd_cal_gray import PDCalGray
        from .pd_cal_rgb import PDCalRGB
        from .pd_device_cmyk import PDDeviceCMYK
        from .pd_device_gray import PDDeviceGray
        from .pd_device_n import PDDeviceN
        from .pd_device_rgb import PDDeviceRGB
        from .pd_icc_based import PDICCBased
        from .pd_indexed import PDIndexed
        from .pd_lab import PDLab
        from .pd_pattern import PDPattern
        from .pd_separation import PDSeparation
        from .pd_special_color_space import nested_color_space_name

        if base is None:
            return None

        # Unwrap indirect references — upstream routes ``COSObject``
        # inputs through :meth:`_create_from_cos_object` so the resource
        # cache (when present) can short-circuit repeated dispatches.
        if isinstance(base, COSObject):
            return PDColorSpace._create_from_cos_object(base, resources)

        if isinstance(base, COSName):
            cs_name = base.get_name()
            default_name = _DEFAULT_COLOR_SPACE_NAMES.get(cs_name)
            if (
                default_name is not None
                and resources is not None
                and resources.has_color_space(default_name)
                and not resources.is_creating_color_space(default_name)
            ):
                default = resources.get_color_space(default_name)
                # "Any colour space other than a Lab, Indexed, or Pattern
                # colour space may be used"
                if isinstance(default, (PDLab, PDIndexed, PDPattern)):
                    raise OSError(
                        f"Invalid default colorSpace: {default.get_name()}"
                    )
                if default is not None:
                    return default
            if cs_name in ("DeviceGray", "G"):
                return PDDeviceGray.INSTANCE
            if cs_name in ("DeviceRGB", "RGB"):
                return PDDeviceRGB.INSTANCE
            if cs_name in ("DeviceCMYK", "CMYK"):
                return PDDeviceCMYK.INSTANCE
            if cs_name == "Pattern":
                return PDPattern(resources=resources)
            # Any other name must be resolved through the page's
            # /Resources/ColorSpace dictionary.
            if resources is not None:
                return resources.get_color_space(base)
            return None

        if isinstance(base, COSArray) and base.size() > 0:
            head = base.get_object(0)
            if not isinstance(head, COSName):
                return None
            arr_name = head.get_name()
            if arr_name in (
                "DeviceGray", "G", "DeviceRGB", "RGB", "DeviceCMYK", "CMYK",
            ):
                # not allowed in an array, but we sometimes encounter these
                # regardless
                return PDColorSpace.create(head, resources)
            if arr_name in ("Indexed", "I"):
                return PDIndexed(base, resources)
            if arr_name == "Separation":
                return PDSeparation(base, resources)
            if arr_name == "DeviceN":
                return PDDeviceN(base, resources)
            if arr_name == "ICCBased":
                return PDICCBased(base)
            if arr_name == "CalGray":
                return PDCalGray(base)
            if arr_name == "CalRGB":
                return PDCalRGB(base)
            if arr_name == "Lab":
                return PDLab(base)
            if arr_name == "Pattern":
                # [/Pattern <underlying CS>] — uncolored tiling.
                underlying: PDColorSpace | None = None
                if base.size() > 1:
                    if nested_color_space_name(base.get_object(1)) == "Pattern":
                        raise OSError(
                            "illegal underlying colour space for Pattern: Pattern"
                        )
                    # pass a reference if possible to profit from caching
                    underlying = PDColorSpace.create(
                        base.get(1),
                        resources,
                        _seen_color_space_dicts=_seen_color_space_dicts,
                    )
                return PDPattern(underlying, resources=resources)

        # PDFBOX-4833: a dictionary with a /ColorSpace entry — unwrap it.
        if isinstance(base, COSDictionary) and base.contains_key(
            COSName.get_pdf_name("ColorSpace")
        ):
            if _seen_color_space_dicts is None:
                _seen_color_space_dicts = set()
            dictionary_id = id(base)
            if dictionary_id in _seen_color_space_dicts:
                raise OSError(
                    "Recursion in colorspace: /ColorSpace chain loops"
                )
            _seen_color_space_dicts.add(dictionary_id)
            inner = base.get_dictionary_object(
                COSName.get_pdf_name("ColorSpace")
            )
            # PDFBOX-5315: a /ColorSpace entry that points back at its
            # containing dictionary is a self-recursion — bail out
            # rather than spin into infinite recursion.
            if inner is base:
                raise OSError(
                    "Recursion in colorspace: /ColorSpace points to itself"
                )
            return PDColorSpace.create(
                inner, resources, _seen_color_space_dicts=_seen_color_space_dicts
            )
        return None

    @staticmethod
    def create_from_cos_object(
        color_space: Any, resources: PDResources | None = None
    ) -> PDColorSpace | None:
        """Resolve a ``COSObject`` reference to its typed color space.

        Public-named static factory mirroring upstream
        ``PDColorSpace.createFromCOSObject(COSObject, PDResources)``
        (line 244 of ``PDColorSpace.java``). Delegates to
        :meth:`_create_from_cos_object`. ``resources`` is optional —
        when ``None`` the resource cache is bypassed and the object is
        unwrapped through :meth:`create` directly.
        """
        return PDColorSpace._create_from_cos_object(color_space, resources)

    @staticmethod
    def _create_from_cos_object(
        color_space: Any, resources: PDResources | None
    ) -> PDColorSpace | None:
        """Resolve a ``COSObject`` reference to its typed color space,
        consulting the resource cache when available. Mirrors upstream
        ``PDColorSpace.createFromCOSObject(COSObject, PDResources)``
        (line 244 of ``PDColorSpace.java``).

        Private helper — pypdfbox callers should always use
        :meth:`create` (or the public :meth:`create_from_cos_object`
        alias), which routes ``COSObject`` arguments here.
        """
        if resources is not None:
            cache = resources.get_resource_cache()
            if cache is not None:
                cached = cache.get_color_space(color_space)
                if cached is not None:
                    return cached
            cs = PDColorSpace.create(color_space.get_object(), resources)
            if cache is not None and cs is not None:
                cache.put_color_space(color_space, cs)
            return cs
        return PDColorSpace.create(color_space.get_object())

    # ---------- COS surface ----------

    def get_cos_object(self) -> COSBase | None:
        return self._array

    @property
    def name(self) -> str:
        """Compatibility alias for callers that need the COS color-space name."""
        return self.get_name()

    # ---------- abstract surface ----------

    @abstractmethod
    def get_name(self) -> str:
        """Return the name of the color space (e.g. ``"DeviceGray"``)."""

    @abstractmethod
    def get_number_of_components(self) -> int:
        """Return the number of color components in this color space."""

    @abstractmethod
    def get_initial_color(self) -> PDColor:
        """Return the initial (default) color value for this color space."""

    def to_rgb(self, value: list[float]) -> list[float]:
        """Return the sRGB equivalent of ``value`` as a 3-component
        ``[r, g, b]`` list with each channel in ``[0, 1]``. Mirrors
        upstream ``PDColorSpace.toRGB(float[])`` (line 306 of
        ``PDColorSpace.java``, abstract).

        Concrete subclasses (Device*, Cal*, ICCBased, Separation,
        DeviceN, Pattern) override this directly. ``PDIndexed`` and
        ``PDLab`` route through :class:`PDColor` for parity with the
        broader pypdfbox color pipeline; the default implementation
        below does the same delegation so callers can rely on a
        ``to_rgb`` slot on every color space.
        """
        from .pd_color import PDColor

        r, g, b = PDColor(list(value), self).to_rgb()
        return [r, g, b]

    def get_default_decode(self, bits_per_component: int) -> list[float]:
        """Return the default ``/Decode`` array for image XObjects in this
        color space (PDF 32000-1 §8.9.5.1, Table 90).

        Default behaviour matches the spec's general rule: ``[0, 1]``
        repeated per component. Concrete subclasses override for the
        spaces that differ (``DeviceCMYK``, ``Indexed``, ``Lab``).
        """
        n = self.get_number_of_components()
        out: list[float] = []
        for _ in range(n):
            out.append(0.0)
            out.append(1.0)
        return out

    def clamp(self, values: list[float]) -> None:
        """Clamp color values in place to the allowed ranges, usually
        ``0..1``. Mirrors upstream ``PDColorSpace.clamp(float[])``
        (PDFBOX-6258, 3.0 branch, unreleased 3.0.9); :class:`PDLab`
        overrides it with its L*/a*/b* ranges."""
        for i, v in enumerate(values):
            if v < 0:
                values[i] = 0.0
            elif v > 1:
                values[i] = 1.0

    # ---------- rendering ----------

    def to_rgb_image(
        self, raster: bytes, width: int, height: int
    ) -> Any:
        """Convert a raster of 8-bits-per-component color values in this
        color space into an sRGB Pillow ``Image``. Mirrors upstream
        ``PDColorSpace.toRGBImage(WritableRaster)``.

        ``raster`` is interpreted as a tightly-packed buffer of
        ``width * height * get_number_of_components()`` bytes. Each
        sample is mapped through this color space's default decode array
        (so Indexed bytes stay integer indices, while Device* / Lab /
        ICCBased samples land in the ``[0, 1]`` / Lab range expected by
        :meth:`PDColor.to_rgb`).
        """
        from PIL import Image

        from .pd_color import PDColor

        n = self.get_number_of_components()
        if n <= 0:
            raise ValueError(
                f"Cannot rasterise {self.get_name()!r} with {n} components"
            )
        expected = int(width) * int(height) * n
        data = bytes(raster)
        if len(data) < expected:
            data = data + b"\x00" * (expected - len(data))
        # /Decode maps each 8-bit sample [0, 255] -> [low_c, high_c].
        decode = self.get_default_decode(8)
        if len(decode) < 2 * n:
            # Fall back to [0, 1] per component if the override returned
            # something narrower than the spec mandates.
            decode = []
            for _ in range(n):
                decode.extend([0.0, 1.0])
        name = self.get_name()
        pixels = int(width) * int(height)
        if name == "DeviceRGB" and n == 3:
            # PDDeviceRGB.toRGBImage copies the raster verbatim.
            return Image.frombytes(
                "RGB", (int(width), int(height)), data[: pixels * 3]
            )
        if name == "DeviceGray" and n == 1:
            # PDDeviceGray.toRGBImage replicates each gray sample.
            return Image.frombytes(
                "L", (int(width), int(height)), data[:pixels]
            ).convert("RGB")
        # PDCIEBasedColorSpace.toRGBImage (CalGray / CalRGB) stores the
        # float ``rgb * 255`` into an integer raster, which truncates. Other
        # spaces reaching this generic fallback keep half-up rounding.
        quantize = (
            trunc_byte if name in ("CalGray", "CalRGB") else java_round_byte
        )
        out = bytearray(pixels * 3)
        for pixel_index in range(pixels):
            offset = pixel_index * n
            components = []
            for c in range(n):
                low = decode[2 * c]
                high = decode[2 * c + 1]
                sample = _f32(data[offset + c] / 255.0)
                components.append(_f32(low + sample * (high - low)))
            r, g, b = PDColor(components, self).to_rgb()
            base = pixel_index * 3
            out[base] = quantize(r)
            out[base + 1] = quantize(g)
            out[base + 2] = quantize(b)
        return Image.frombytes("RGB", (int(width), int(height)), bytes(out))

    def to_raw_image(
        self, raster: bytes, width: int, height: int
    ) -> Any:
        """Return the raster as a Pillow ``Image`` in its native color
        space when it has a Pillow analogue (``DeviceGray`` → ``L``,
        ``DeviceRGB`` → ``RGB``, ``DeviceCMYK`` → ``CMYK``); falls
        through to :meth:`to_rgb_image` for any other space (Lab,
        Indexed, ICCBased, Cal*, Separation, DeviceN, Pattern). Mirrors
        upstream ``PDColorSpace.toRawImage(WritableRaster)``.
        """
        from PIL import Image

        name = self.get_name()
        n = self.get_number_of_components()
        if name in ("DeviceGray", "G") and n == 1:
            return Image.frombytes(
                "L", (int(width), int(height)), bytes(raster)
            )
        if name in ("DeviceRGB", "RGB") and n == 3:
            return Image.frombytes(
                "RGB", (int(width), int(height)), bytes(raster)
            )
        if name in ("DeviceCMYK", "CMYK") and n == 4:
            return Image.frombytes(
                "CMYK", (int(width), int(height)), bytes(raster)
            )
        return self.to_rgb_image(raster, width, height)

    def get_java_color_space(self) -> Any:
        """Return the underlying ``java.awt.color.ColorSpace`` instance.

        Java-AWT-specific upstream API: there is no Python equivalent in
        this port, so this always returns ``None``. Kept for surface
        compatibility with PDFBox callers.
        """
        return None

    def to_rgb_image_awt(
        self, raster: bytes, awt_color_space: Any, width: int = 0, height: int = 0
    ) -> Any:
        """Render ``raster`` to an sRGB Pillow image via the supplied
        AWT color-space adapter. Mirrors upstream
        ``PDColorSpace.toRGBImageAWT(WritableRaster, java.awt.color.ColorSpace)``
        (line 353 of ``PDColorSpace.java``).

        Java AWT has no direct Python analogue — the upstream method
        wraps a ``ColorConvertOp`` against the supplied ``ColorSpace``.
        In pypdfbox we delegate to :meth:`to_rgb_image`, which already
        performs the equivalent per-pixel conversion through this
        color space's :meth:`to_rgb`. ``awt_color_space`` is accepted
        for surface compatibility and ignored.
        """
        return self.to_rgb_image(raster, width, height)

    def to_raw_image_awt(
        self, raster: bytes, awt_color_space: Any, width: int = 0, height: int = 0
    ) -> Any:
        """Wrap ``raster`` as a Pillow image in this color space using
        the supplied AWT color-space adapter. Mirrors upstream
        ``PDColorSpace.toRawImage(WritableRaster, java.awt.color.ColorSpace)``
        (line 339 of ``PDColorSpace.java``, the protected overload).

        Like :meth:`to_rgb_image_awt`, ``awt_color_space`` has no
        Python analogue and is ignored — we delegate to
        :meth:`to_raw_image` which already returns the native Pillow
        mode for Device* spaces and falls through to RGB otherwise.
        """
        return self.to_raw_image(raster, width, height)

    # ---------- type predicates ----------

    def is_pattern(self) -> bool:
        """Return ``True`` if this is a Pattern color space."""
        from .pd_pattern import PDPattern

        return isinstance(self, PDPattern)

    def is_indexed(self) -> bool:
        """Return ``True`` if this is an Indexed color space."""
        from .pd_indexed import PDIndexed

        return isinstance(self, PDIndexed)

    def is_separation(self) -> bool:
        """Return ``True`` if this is a Separation color space."""
        from .pd_separation import PDSeparation

        return isinstance(self, PDSeparation)

    def is_device_n(self) -> bool:
        """Return ``True`` if this is a DeviceN color space."""
        from .pd_device_n import PDDeviceN

        return isinstance(self, PDDeviceN)

    # ---------- array form ----------

    def get_array(self) -> COSArray | None:
        """Return the underlying ``COSArray`` when this color space was
        constructed in array form (e.g. ``[/ICCBased <stream>]``,
        ``[/Indexed ...]``); ``None`` for name-only device color spaces.
        """
        return self._array

    def __str__(self) -> str:
        return self.get_name()


__all__ = ["PDColorSpace"]
