import contextlib
import math
import warnings
from typing import TYPE_CHECKING, Any

from pypdfbox.cos import (
    COSArray,
    COSBase,
    COSDictionary,
    COSInteger,
    COSName,
    COSNull,
    COSStream,
    COSString,
)

from .pd_color import PDColor
from .pd_color_space import PDColorSpace, java_round_byte, trunc_byte
from .pd_special_color_space import PDSpecialColorSpace, nested_color_space_name

if TYPE_CHECKING:
    from pypdfbox.pdmodel.pd_resources import PDResources


class PDIndexed(PDSpecialColorSpace):
    """An Indexed color space. Mirrors PDFBox
    ``org.apache.pdfbox.pdmodel.graphics.color.PDIndexed``.

    Array form: ``[/Indexed <base CS> <hival> <lookup>]``.

    The lookup table is exposed as decoded bytes and is used by
    :class:`PDColor` for best-effort sRGB conversion. Full indexed-image
    rendering goes through :meth:`to_rgb_image` (per-pixel palette
    decode) and :meth:`to_raw_image` (a Pillow ``P``-mode shortcut for
    sRGB-compatible bases).
    """

    NAME: str = "Indexed"

    def __init__(
        self, array: COSArray, resources: PDResources | None = None
    ) -> None:
        """Wrap an existing ``[/Indexed <base CS> <hival> <lookup>]``
        array. Mirrors upstream ``PDIndexed(COSArray)``, which stays
        public in 4.0.

        PDFBox 4.0 turned the no-arg ``PDIndexed()`` constructor
        ``private`` — it survives upstream only so :meth:`create` has an
        instance to populate, and the ``COSArray`` construction moved
        into that factory. pypdfbox adopts the removal: there is no
        public no-argument construction path. Build the array and pass
        it here, or use :meth:`create`.
        """
        super().__init__(array)
        self._initial_color = PDColor([0.0], self)
        # Upstream caches `lookupData`, `colorTable`, `actualMaxIndex` and
        # `rgbColorTable` as private fields populated once at construction
        # (PDIndexed.java lines 97-98). Mirror that here so `to_rgb` and
        # `to_rgb_image` don't re-decode the palette on every call. Lazy
        # invalidation: the remaining setters (`set_hival`,
        # `set_lookup_data`) clear these via :meth:`_invalidate_caches`.
        self._color_table_cache: list[list[float]] | None = None
        self._actual_max_index_cache: int | None = None
        self._rgb_color_table_cache: list[tuple[int, int, int]] | None = None
        self._base_entry: COSBase | None = None
        self._base_color_space: PDColorSpace | None = None
        self._check_color_space()
        # A dictionary with a /ColorSpace entry is resolved on first use: it
        # may lead back here.
        if not isinstance(self._get_array_object(1), COSDictionary):
            self._resolve_base_color_space(resources)

    def _check_color_space(self) -> None:
        # The base color space shall not be a Pattern or another Indexed space.
        assert self._array is not None
        if self._array.size() < 4:
            raise OSError("The array of an indexed colorspace must have 4 elements")
        name = nested_color_space_name(self._get_array_object(1))
        if name in ("Indexed", "Pattern"):
            raise OSError(f"illegal indexed base colour space: {name}")

    # ---------- factory ----------

    @staticmethod
    def create(  # type: ignore[override]
        base: PDColorSpace,
        hival: int,
        lookup_data: bytes,
    ) -> PDIndexed:
        """Build a ``PDIndexed`` from a base color space, ``hival`` and
        raw palette bytes. Mirrors upstream
        ``PDIndexed.create(PDColorSpace, int, byte[])`` (PDIndexed.java
        line 104, added by PDFBOX-6192).

        This is the only supported construction path that does not start
        from an existing ``COSArray``: 4.0 privatised the no-arg
        constructor and moved the array construction here.

        :param base: base color space — must not be ``None``.
        :param hival: maximum valid index value for the lookup data.
            Must satisfy ``0 <= hival <= 255``.
        :param lookup_data: raw palette bytes — must not be ``None`` and
            must be at least ``(hival + 1) * base.get_number_of_components()``
            bytes long.
        :raises OSError: when ``base`` is an Indexed or Pattern space.
        :raises ValueError: when any of the above constraints is
            violated. Upstream throws ``IllegalArgumentException``; we
            map that to :class:`ValueError` per the project's Java→Python
            exception convention.
        """
        if base is None:
            raise ValueError("base must not be null")
        if lookup_data is None:
            raise ValueError("lookupData must not be null")
        if hival < 0 or hival > 255:
            raise ValueError(" hival has to be a positive value <= 255")
        if base.get_name() in ("Indexed", "Pattern"):
            raise OSError(f"illegal indexed base colour space: {base.get_name()}")
        expected = (hival + 1) * base.get_number_of_components()
        if len(lookup_data) < expected:
            raise ValueError(
                "lookupData too short: expected at least "
                f"{expected} bytes ((hival+1) * components), got {len(lookup_data)}"
            )
        arr = COSArray()
        arr.add(COSName.get_pdf_name(PDIndexed.NAME))
        base_cos = base.get_cos_object()
        if base_cos is None:
            raise ValueError("base color space has no COS form")
        arr.add(base_cos)
        arr.add(COSInteger.get(hival))
        arr.add(COSString(bytes(lookup_data)))
        indexed = PDIndexed(arr)
        indexed._base_color_space = base
        return indexed

    # ---------- abstract surface ----------

    def get_name(self) -> str:
        return self.NAME

    def get_number_of_components(self) -> int:
        return 1

    def get_initial_color(self) -> PDColor:
        return self._initial_color

    # ---------- indexed-specific ----------

    def _get_array_object(self, index: int) -> COSBase | None:
        assert self._array is not None
        if self._array.size() <= index:
            return None
        return self._array.get_object(index)

    def _ensure_array_size(self, size: int) -> None:
        assert self._array is not None
        while self._array.size() < size:
            self._array.add(COSNull.NULL)

    def get_base_color_space(self) -> PDColorSpace | None:
        return self._resolve_base_color_space()

    def _resolve_base_color_space(
        self, resources: PDResources | None = None
    ) -> PDColorSpace | None:
        assert self._array is not None
        if self._array.size() <= 1:
            return None
        # don't dereference, so that the resource cache can be used
        entry = self._array.get(1)
        if self._base_color_space is None or entry is not self._base_entry:
            base = PDColorSpace.create(entry, resources)
            # also needed after the early check: the entry may be a name
            if base is not None and base.get_name() in ("Indexed", "Pattern"):
                raise OSError(
                    f"illegal indexed base colour space: {base.get_name()}"
                )
            self._base_entry = entry
            self._base_color_space = base
        return self._base_color_space

    # Upstream's ``setBaseColorSpace`` is ``@Deprecated ... will be
    # removed in 4.0`` in 3.0.x and is deleted outright on trunk.
    # pypdfbox 2.0.0 adopts the removal: the base color space is fixed at
    # construction (via the array or :meth:`create`).

    def has_base_color_space(self) -> bool:
        """Return ``True`` when the base color-space slot resolves."""
        return self.get_base_color_space() is not None

    def _get_hival(self) -> int:
        """Read the ``/Indexed`` array's hival slot, clamped to
        ``[0, 255]``. Mirrors upstream's private ``getHival()``.
        """
        assert self._array is not None
        if self._array.size() <= 2:
            return 0
        return max(0, min(self._array.get_int(2, 0), 255))

    def get_hival(self) -> int:
        """Deprecated public alias of :meth:`_get_hival`.

        Upstream's ``getHival()`` is ``private`` in both 3.0 and trunk.
        This public method warns and will be removed in pypdfbox 3.0.
        """
        warnings.warn(
            "PDIndexed.get_hival() is deprecated and will be removed in "
            "pypdfbox 3.0; PDFBox keeps getHival() private.",
            DeprecationWarning,
            stacklevel=2,
        )
        return self._get_hival()

    def set_hival(self, hival: int) -> None:
        """Deprecated: PDFBox has no ``setHival``; hival is fixed at
        construction. Warns and will be removed in pypdfbox 3.0.
        """
        warnings.warn(
            "PDIndexed.set_hival() is deprecated and will be removed in "
            "pypdfbox 3.0; PDFBox fixes hival at construction "
            "(use PDIndexed.create).",
            DeprecationWarning,
            stacklevel=2,
        )
        assert self._array is not None
        self._ensure_array_size(3)
        self._array.set(2, COSInteger.get(hival))
        self._invalidate_caches()

    # Upstream's ``setHighValue`` is ``@Deprecated ... will be removed in
    # 4.0`` in 3.0.x and is deleted outright on trunk. pypdfbox 2.0.0
    # adopts the removal; it was only ever a thin alias for
    # :meth:`set_hival` (itself deprecated).

    def get_lookup_data(self) -> bytes | None:
        """Return the lookup-table bytes for this Indexed color space.

        Per PDF 32000-1 §8.6.6.3 ``/Lookup`` is either a ``COSString``
        (literal palette bytes) or a ``COSStream`` (same logical bytes,
        carried through the stream's ``/Filter`` chain — typically
        ``/FlateDecode`` for large palettes). For the stream form we
        consume :meth:`COSStream.create_input_stream`, which walks the
        filter chain, so the caller always sees decoded palette bytes.

        Output length is clamped to ``(hival + 1) * base_components``:
        longer payloads are truncated, shorter payloads are right-padded
        with ``\x00``. Mirrors upstream's lenient handling of malformed
        indexed lookups (better a black palette entry than a crash).
        """
        assert self._array is not None
        entry = self._get_array_object(3)
        data: bytes | None = None
        if isinstance(entry, COSString):
            data = entry.get_bytes()
        elif isinstance(entry, COSStream):
            with entry.create_input_stream() as src:
                data = src.read()
        if data is None:
            return None

        base = self.get_base_color_space()
        if base is None:
            return data
        expected = (self._get_hival() + 1) * base.get_number_of_components()
        if len(data) > expected:
            return data[:expected]
        if len(data) < expected:
            return data + b"\x00" * (expected - len(data))
        return data

    def set_lookup_data(self, data: bytes | None) -> None:
        assert self._array is not None
        self._ensure_array_size(4)
        if data is None:
            self._array.set(3, COSNull.NULL)
        else:
            self._array.set(3, COSString(data))
        self._invalidate_caches()

    def has_lookup_data(self) -> bool:
        """Return ``True`` when ``/Lookup`` is present as a string or stream."""
        assert self._array is not None
        entry = self._get_array_object(3)
        return isinstance(entry, (COSString, COSStream))

    def clear_lookup_data(self) -> None:
        """Clear ``/Lookup`` by writing the Indexed null placeholder."""
        self.set_lookup_data(None)

    # ---------- helpers (port of upstream private methods) ----------
    #
    # Upstream caches `lookupData`, `colorTable`, `actualMaxIndex`, and
    # `rgbColorTable` in fields populated by `readLookupData()`,
    # `readColorTable()`, and `initRgbColorTable()`. We mirror those
    # helpers so the behavior — read /Lookup, build the [n][k] palette,
    # convert each entry through the base CS to RGB once — has the same
    # shape on the Python side. Names match upstream (no leading
    # underscore) so the parity tracker pairs them 1:1; these are still
    # treated as internal — public callers should use
    # :meth:`get_lookup_data`, :meth:`to_rgb`, and :meth:`to_rgb_image`.

    def read_lookup_data(self) -> bytes:
        """Port of upstream ``readLookupData`` (``PDIndexed.java`` line
        258): pull the /Lookup bytes out of either ``COSString`` or
        ``COSStream``; ``b""`` for any unsupported slot type (upstream
        raises ``IOException`` here, but pypdfbox stays lenient as
        documented in :meth:`get_lookup_data`).
        """
        assert self._array is not None
        entry = self._get_array_object(3)
        if isinstance(entry, COSString):
            return entry.get_bytes()
        if isinstance(entry, COSStream):
            with entry.create_input_stream() as src:
                return src.read()
        return b""

    def read_color_table(self) -> tuple[list[list[float]], int]:
        """Port of upstream ``readColorTable`` (``PDIndexed.java`` line
        285): return the ``[n][k]`` palette as floats in ``[0, 1]`` and
        the actual max index after clamping ``hival`` against the
        available lookup data length.

        Result is memoised on ``self._color_table_cache`` /
        ``self._actual_max_index_cache`` to mirror upstream's
        ``colorTable`` / ``actualMaxIndex`` field caching.
        """
        if (
            self._color_table_cache is not None
            and self._actual_max_index_cache is not None
        ):
            return self._color_table_cache, self._actual_max_index_cache
        lookup = self.read_lookup_data()
        max_index = min(self._get_hival(), 255)
        base = self.get_base_color_space()
        n = base.get_number_of_components() if base is not None else 3
        if n <= 0:
            n = 1
        # Upstream: when the lookup is too short, shrink max_index so the
        # decode loop stays in-bounds. We mirror that (no padding here —
        # padding belongs to `get_lookup_data` for the caller-facing API).
        if len(lookup) // n < max_index + 1:
            max_index = len(lookup) // n - 1
        if max_index < 0:
            self._color_table_cache = []
            self._actual_max_index_cache = -1
            return [], -1
        table: list[list[float]] = [[0.0] * n for _ in range(max_index + 1)]
        offset = 0
        for i in range(max_index + 1):
            for c in range(n):
                table[i][c] = (lookup[offset] & 0xFF) / 255.0
                offset += 1
        self._color_table_cache = table
        self._actual_max_index_cache = max_index
        return table, max_index

    def init_rgb_color_table(self) -> list[tuple[int, int, int]]:
        """Port of upstream ``initRgbColorTable`` (``PDIndexed.java``
        line 128): convert each palette entry through the base color
        space to an ``(r, g, b)`` triple of ``int`` in ``[0, 255]``.

        Upstream builds a 1-row ``BufferedImage`` and lets the base
        color space's ``toRGBImage`` do the conversion. We achieve the
        same outcome by routing each entry through
        :meth:`PDColor.to_rgb`, which dispatches on the base color
        space's name (DeviceRGB / DeviceGray / DeviceCMYK / Cal* / Lab /
        ICCBased / Separation / DeviceN).

        Result is memoised on ``self._rgb_color_table_cache`` to mirror
        upstream's one-shot ``rgbColorTable`` field initialisation
        (PDIndexed.java line 161). Setters that mutate the underlying
        array clear the cache via :meth:`_invalidate_caches`.
        """
        if self._rgb_color_table_cache is not None:
            return self._rgb_color_table_cache
        table, max_index = self.read_color_table()
        if max_index < 0:
            self._rgb_color_table_cache = []
            return []
        base = self.get_base_color_space()
        rgb_table: list[tuple[int, int, int]] = []
        if base is None:
            # No base CS → fall back to 3-byte DeviceRGB-style read.
            for entry in table:
                vals = (entry + [0.0, 0.0, 0.0])[:3]
                rgb_table.append(
                    (trunc_byte(vals[0]), trunc_byte(vals[1]), trunc_byte(vals[2]))
                )
            self._rgb_color_table_cache = rgb_table
            return rgb_table
        # Upstream writes ``(int) (colorTable[i][c] * 255f)`` into a 1-row
        # raster in the base space and converts it with the base space's
        # ``toRGBImage``, so the table carries that space's image
        # quantization (verbatim bytes for DeviceRGB / DeviceGray,
        # truncation for the CIE spaces).
        n = max(1, base.get_number_of_components())
        raw = bytearray()
        for entry in table:
            for c in range(n):
                raw.append(trunc_byte(entry[c] if c < len(entry) else 0.0))
        image = None
        with contextlib.suppress(Exception):
            image = base.to_rgb_image(bytes(raw), len(table), 1)
        if image is not None and getattr(image, "size", None) == (len(table), 1):
            rgb = image.convert("RGB").tobytes()
            for i in range(len(table)):
                rgb_table.append((rgb[3 * i], rgb[3 * i + 1], rgb[3 * i + 2]))
        else:
            for entry in table:
                r, g, b = PDColor(list(entry), base).to_rgb()
                rgb_table.append(
                    (java_round_byte(r), java_round_byte(g), java_round_byte(b))
                )
        self._rgb_color_table_cache = rgb_table
        return rgb_table

    # ---------- upstream-shape cache accessors ----------
    #
    # Upstream tracks ``colorTable``, ``rgbColorTable`` and
    # ``actualMaxIndex`` as private fields populated once by the
    # constructor (PDIndexed.java lines 51-55). Python ports expose
    # these via lightweight getters so callers can introspect the
    # decoded palette without re-running the (potentially expensive)
    # base-color-space conversion in :meth:`init_rgb_color_table`.

    def get_color_table(self) -> list[list[float]]:
        """Return the cached float-component palette (``[n][k]`` layout
        in ``[0, 1]``). Mirrors upstream's ``colorTable`` field — first
        access triggers the lazy decode, subsequent calls reuse the
        cached list.
        """
        table, _ = self.read_color_table()
        return table

    def get_rgb_color_table(self) -> list[tuple[int, int, int]]:
        """Return the cached RGB palette (``[(r, g, b), ...]``, each
        channel an ``int`` in ``[0, 255]``). Mirrors upstream's
        ``rgbColorTable`` field. First access populates the cache via
        :meth:`init_rgb_color_table`.
        """
        return self.init_rgb_color_table()

    def get_actual_max_index(self) -> int:
        """Return the highest index that resolves to a real palette
        entry, after clamping :meth:`_get_hival` against the available
        lookup-data length. Mirrors upstream's ``actualMaxIndex`` field
        (PDIndexed.java line 297). Returns ``-1`` when the palette is
        empty (no lookup data, or unresolvable base CS arity).
        """
        _, max_index = self.read_color_table()
        return max_index

    def _invalidate_caches(self) -> None:
        """Drop memoised palette / RGB-table state. Called by every
        setter that mutates the underlying ``COSArray`` so the next read
        re-decodes against the updated /Lookup, /Hival, or base CS.
        """
        self._color_table_cache = None
        self._actual_max_index_cache = None
        self._rgb_color_table_cache = None

    # ---------- conversion ----------

    def to_rgb(self, value: list[float]) -> list[float]:
        """Convert a single-component Indexed sample to sRGB floats in
        ``[0.0, 1.0]``. Mirrors upstream
        ``PDIndexed.toRGB(float[])`` (line 173): one component, clamp
        index to ``[0, actual_max_index]``, dereference the cached RGB
        table, divide by 255.

        Raises :class:`ValueError` when ``value`` is not a one-element
        sequence (upstream throws ``IllegalArgumentException``).
        """
        if len(value) != 1:
            raise ValueError(
                "Indexed color spaces must have one color value"
            )
        rgb_table = self.init_rgb_color_table()
        if not rgb_table:
            return [0.0, 0.0, 0.0]
        # Upstream uses ``Math.round(value[0])`` (PDIndexed.java line 182),
        # which is ``(int) Math.floor(a + 0.5f)`` — round-half-UP, NOT
        # Python's banker's ``round``. The two disagree on every
        # half-integer tint (Java ``0.5 -> 1``, ``2.5 -> 3``; Python
        # ``round(0.5) == 0``, ``round(2.5) == 2``). Mirror Java exactly so
        # fractional indices dereference the same palette slot (the next
        # clamp pins negatives to 0, matching ``Math.max(index, 0)``).
        index = math.floor(value[0] + 0.5)
        if index < 0:
            index = 0
        max_index = len(rgb_table) - 1
        if index > max_index:
            index = max_index
        r, g, b = rgb_table[index]
        return [r / 255.0, g / 255.0, b / 255.0]

    def to_rgb_image(
        self, raster: bytes, width: int, height: int
    ) -> Any:
        """Decode an indexed raster into an sRGB Pillow ``Image``.
        Mirrors upstream ``PDIndexed.toRGBImage(WritableRaster)`` (line
        194): one byte per pixel is treated as an index into the cached
        RGB lookup table, clamped to ``actual_max_index``.

        Library-first: we hand the palette to Pillow via a ``"P"``-mode
        image and ``Image.convert("RGB")`` so the lookup happens in C
        rather than per-pixel Python.
        """
        from PIL import Image

        w = int(width)
        h = int(height)
        rgb_table = self.init_rgb_color_table()
        if not rgb_table:
            return Image.new("RGB", (w, h), (0, 0, 0))
        max_index = len(rgb_table) - 1
        # Build a 768-byte Pillow palette (R0,G0,B0,R1,G1,B1,...,padded
        # with zero entries) and clamp incoming indices to max_index so
        # we never reach a zeroed slot for an out-of-range index.
        palette = bytearray(768)
        for i, (r, g, b) in enumerate(rgb_table):
            palette[i * 3] = r
            palette[i * 3 + 1] = g
            palette[i * 3 + 2] = b
        data = bytes(raster)
        expected = w * h
        if len(data) < expected:
            data = data + b"\x00" * (expected - len(data))
        elif len(data) > expected:
            data = data[:expected]
        if max_index < 255:
            # Clamp every pixel to a valid palette slot in C via bytes
            # translation rather than a Python per-pixel loop.
            translation = bytes(
                min(i, max_index) for i in range(256)
            )
            data = data.translate(translation)
        img = Image.frombytes("P", (w, h), data)
        img.putpalette(bytes(palette))
        return img.convert("RGB")

    def to_raw_image(
        self, raster: bytes, width: int, height: int
    ) -> Any:
        """Return the indexed raster as a Pillow image. Mirrors upstream
        ``PDIndexed.toRawImage(WritableRaster)`` (line 219): upstream
        returns a ``BufferedImage`` backed by an ``IndexColorModel``
        only when the base is an sRGB :class:`PDICCBased`; for any
        other base it returns ``None``.

        Lite divergence: pypdfbox returns the palette-decoded RGB image
        for every base color space, since callers in this port use
        ``to_raw_image`` as "give me the most-faithful Pillow image you
        can" rather than upstream's render-time fast path. The
        functional output (the visible pixels) is identical to
        upstream's ``IndexColorModel``-backed ``BufferedImage`` once
        rasterised, so renderers see the same image either way.
        """
        return self.to_rgb_image(raster, width, height)

    # ---------- decode ----------

    def get_default_decode(self, bits_per_component: int) -> list[float]:
        """Default ``/Decode`` for Indexed images is
        ``[0, 2**bits_per_component - 1]`` per PDF 32000-1 §8.9.5.1
        Table 90 — the index range, not the [0, 1] of regular CSes.
        """
        upper = float((1 << int(bits_per_component)) - 1)
        return [0.0, upper]

    # ---------- string form ----------

    def to_string(self) -> str:
        """Mirrors upstream ``PDIndexed.toString`` (``PDIndexed.java``
        line 336). Same payload as :meth:`__str__`; provided as an
        explicit method so callers porting Java code can keep the
        ``cs.toString()`` shape via snake_case.
        """
        return self.__str__()

    def __str__(self) -> str:
        """Mirrors upstream ``PDIndexed.toString``:
        ``Indexed{base:<base> hival:<n> lookup:(<n> entries)}``.

        ``lookup`` reports the count of palette entries (``hival + 1``,
        clamped by the actual lookup-table length when malformed). Falls
        back to ``0 entries`` when the lookup data is missing entirely
        (still useful for diagnostics).
        """
        base = self.get_base_color_space()
        base_repr = base.get_name() if base is not None else "None"
        hival = self._get_hival()
        data = self.get_lookup_data()
        if data is None or base is None:
            entries = 0
        else:
            n = base.get_number_of_components()
            entries = (len(data) // n) if n > 0 else 0
        return f"Indexed{{base:{base_repr} hival:{hival} lookup:({entries} entries)}}"


__all__ = ["PDIndexed"]
