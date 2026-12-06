import pytest

from pypdfbox.cos import (
    COSArray,
    COSInteger,
    COSName,
    COSNull,
    COSStream,
    COSString,
)
from pypdfbox.pdmodel.graphics.color.pd_color import PDColor
from pypdfbox.pdmodel.graphics.color.pd_device_gray import PDDeviceGray
from pypdfbox.pdmodel.graphics.color.pd_device_rgb import PDDeviceRGB
from pypdfbox.pdmodel.graphics.color.pd_indexed import PDIndexed


def _write_hival(cs: PDIndexed, value: int) -> None:
    """Write the raw hival slot (array index 2). pypdfbox 3.0.0 removed
    the public ``set_hival`` (PDFBox has no ``setHival``), so tests that
    exercise cache invalidation / read-side clamping poke the array."""
    cs._ensure_array_size(3)
    cs.get_cos_object().set(2, COSInteger.get(value))
    cs._invalidate_caches()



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


def _make_indexed(hival: int, lookup_entry: COSString | COSStream) -> PDIndexed:
    arr = COSArray()
    arr.add(COSName.get_pdf_name("Indexed"))
    arr.add(PDDeviceRGB.INSTANCE.get_cos_object())
    arr.add(COSInteger.get(hival))
    arr.add(lookup_entry)
    return PDIndexed(arr)


# ---------- /Lookup as direct COSString ----------


def test_get_lookup_data_from_cos_string_round_trip() -> None:
    payload = bytes(range(12))  # 4 entries * 3 components (DeviceRGB)
    cs = _make_indexed(3, COSString(payload))
    out = cs.get_lookup_data()
    assert out == payload
    assert len(out) == (3 + 1) * 3


# ---------- /Lookup as a /FlateDecode stream ----------


def test_get_lookup_data_from_flate_stream_decodes_through_filter() -> None:
    # 256 RGB entries — exactly the kind of palette that gets compressed
    # in the wild. Build a COSStream with /Filter /FlateDecode so the
    # raw body is *not* what the caller should see.
    palette = bytes(range(256)) * 3  # 768 bytes total, deterministic
    assert len(palette) == 768
    stream = COSStream()
    stream.set_data(palette, [COSName.FLATE_DECODE])  # type: ignore[attr-defined]

    # Sanity: raw bytes are compressed, not the plain palette.
    assert stream.to_raw_byte_array() != palette

    cs = _make_indexed(255, stream)
    out = cs.get_lookup_data()
    assert out == palette
    assert len(out) == (255 + 1) * 3


# ---------- defensive clamping ----------


def test_get_lookup_data_pads_short_payload_with_zero_bytes() -> None:
    # /Lookup carries only 6 bytes but hival=3 (DeviceRGB) needs 12.
    short = b"\x01\x02\x03\x04\x05\x06"
    cs = _make_indexed(3, COSString(short))
    out = cs.get_lookup_data()
    assert out is not None
    assert len(out) == 12
    assert out[: len(short)] == short
    assert out[len(short):] == b"\x00" * (12 - len(short))


def test_get_lookup_data_truncates_overlong_payload() -> None:
    # /Lookup is longer than (hival+1)*components — trim to the spec'd
    # length so palette indexing never walks past valid data.
    long = bytes(range(20))  # 20 bytes, expected 12
    cs = _make_indexed(3, COSString(long))
    out = cs.get_lookup_data()
    assert out is not None
    assert len(out) == 12
    assert out == long[:12]


# ---------- to_rgb integration through both /Lookup forms ----------


def test_pd_color_to_rgb_through_cos_string_lookup() -> None:
    # Index 1 should map to (255,0,0) → (1.0, 0.0, 0.0).
    palette = b"\x00\x00\x00\xff\x00\x00\x00\xff\x00"  # black, red, green
    cs = _make_indexed(2, COSString(palette))
    rgb = PDColor([1.0], cs).to_rgb()
    assert rgb == (1.0, 0.0, 0.0)


def test_pd_color_to_rgb_through_flate_stream_lookup() -> None:
    palette = b"\x00\x00\x00\xff\x00\x00\x00\xff\x00"  # black, red, green
    stream = COSStream()
    stream.set_data(palette, [COSName.FLATE_DECODE])  # type: ignore[attr-defined]
    cs = _make_indexed(2, stream)
    # Index 2 → green.
    rgb = PDColor([2.0], cs).to_rgb()
    assert rgb == (0.0, 1.0, 0.0)


# ---------- default constructor ----------


def test_default_ctor_uses_device_rgb_hival_255_and_null_lookup() -> None:
    """The no-arg ctor mirrors upstream's default form:
    ``[/Indexed /DeviceRGB 255 null]``."""
    cs = _default_indexed()
    assert cs.get_name() == "Indexed"
    assert cs.NAME == "Indexed"
    assert cs.get_number_of_components() == 1
    base = cs.get_base_color_space()
    assert base is not None
    assert base.get_name() == "DeviceRGB"
    assert cs._get_hival() == 255
    assert cs.get_lookup_data() is None


def test_default_ctor_initial_color_is_zero_index_in_self() -> None:
    """``initial_color`` is the single-component PDColor ``[0]`` and its
    color space round-trips back to this PDIndexed instance."""
    cs = _default_indexed()
    initial = cs.get_initial_color()
    assert initial.get_components() == [0.0]
    assert initial.get_color_space() is cs


def test_initial_color_is_cached_singleton() -> None:
    """``get_initial_color`` returns the same object on every call —
    upstream caches it as a final field."""
    cs = _default_indexed()
    assert cs.get_initial_color() is cs.get_initial_color()


# ---------- /Decode default ----------


def test_default_decode_at_one_bit() -> None:
    """``[0, 1]`` for 1-bit images — 2 entries fit in two indices."""
    cs = _default_indexed()
    assert cs.get_default_decode(1) == [0.0, 1.0]


def test_default_decode_at_four_bits() -> None:
    """``[0, 15]`` for 4-bit images — 16 entries."""
    cs = _default_indexed()
    assert cs.get_default_decode(4) == [0.0, 15.0]


def test_default_decode_at_eight_bits() -> None:
    """``[0, 255]`` for 8-bit images — 256 entries."""
    cs = _default_indexed()
    assert cs.get_default_decode(8) == [0.0, 255.0]


def test_default_decode_independent_of_hival() -> None:
    """``/Decode`` default is the *index range* per BPC, not the hival —
    the two are independent quantities per PDF 32000-1 §8.9.5.1."""
    cs = _make_indexed(15, COSString(b"\x00" * 48))
    # hival=15 but bpc=8 still yields the full bpc range.
    assert cs.get_default_decode(8) == [0.0, 255.0]


# ---------- setters ----------


def test_set_hival_round_trip_via_getter() -> None:
    cs = _default_indexed()
    _write_hival(cs, 7)
    assert cs._get_hival() == 7
    _write_hival(cs, 0)
    assert cs._get_hival() == 0


def test_base_color_space_is_fixed_at_construction() -> None:
    # PDFBox 4.0 deleted ``setBaseColorSpace`` (adopted in pypdfbox
    # 2.0.0): the base CS comes from the array or from ``create``.
    assert not hasattr(PDIndexed, "set_base_color_space")
    cs = PDIndexed.create(PDDeviceGray.INSTANCE, 0, b"\x80")
    base = cs.get_base_color_space()
    assert base is not None
    assert base.get_name() == "DeviceGray"


def test_set_lookup_data_with_bytes_round_trip() -> None:
    """Replacing /Lookup with a ``bytes`` payload writes a COSString and
    the getter pads/truncates against ``(hival+1) * base_components``."""
    cs = _make_indexed(3, COSString(b"\x00" * 12))
    payload = bytes(range(12))
    cs.set_lookup_data(payload)
    out = cs.get_lookup_data()
    assert out == payload


def test_set_lookup_data_none_writes_cos_null_and_getter_returns_none() -> None:
    """Passing ``None`` to ``set_lookup_data`` writes ``COSNull.NULL`` —
    matches upstream's ``array.set(3, COSNull.NULL)`` semantics for the
    default constructor."""
    cs = _make_indexed(2, COSString(b"\x00\xff\x00\xff\x00\xff"))
    cs.set_lookup_data(None)
    assert cs.get_lookup_data() is None
    # Verify the array slot is COSNull (preserved as a placeholder, not
    # removed). ``get_object`` unwraps ``COSNull`` to ``None``, so probe
    # the raw slot via ``get`` instead.
    arr = cs.get_array()
    assert arr is not None
    assert arr.get(3) is COSNull.NULL
    assert arr.size() == 4


def test_set_hival_then_set_lookup_then_str_form() -> None:
    """End-to-end: build via the no-arg ctor, populate hival + lookup
    via setters, and confirm the ``__str__`` reflects the new state."""
    cs = _default_indexed()
    _write_hival(cs, 3)
    cs.set_lookup_data(bytes(range(12)))
    assert str(cs) == "Indexed{base:DeviceRGB hival:3 lookup:(4 entries)}"


# ---------- __str__ form ----------


def test_str_default_constructor_form() -> None:
    """Default ctor: hival=255, lookup is COSNull → ``0 entries``."""
    cs = _default_indexed()
    assert str(cs) == "Indexed{base:DeviceRGB hival:255 lookup:(0 entries)}"


def test_str_with_populated_lookup_reports_entry_count() -> None:
    cs = _make_indexed(2, COSString(b"\x00\xff\x00\xff\x00\xff"))
    # 6 bytes / 3 components = 2 full entries — but get_lookup_data clamps
    # to (hival+1)*base = 9 bytes (zero-pads), so 9/3 = 3 entries.
    assert str(cs) == "Indexed{base:DeviceRGB hival:2 lookup:(3 entries)}"


def test_str_with_unresolvable_base_color_space_reports_none() -> None:
    """When the base CS slot can't be resolved, the ``__str__`` falls
    back to ``base:None`` (and ``0 entries`` since arity is unknown)."""
    arr = COSArray()
    arr.add(COSName.get_pdf_name("Indexed"))
    arr.add(COSInteger.get(99))  # not a valid CS dispatch — None
    arr.add(COSInteger.get(2))
    arr.add(COSString(b"\x00\xff\x00\xff\x00\xff"))
    cs = PDIndexed(arr)
    assert cs.get_base_color_space() is None
    assert str(cs) == "Indexed{base:None hival:2 lookup:(0 entries)}"


# ---------- get_lookup_data edge cases ----------


def test_get_lookup_data_returns_none_for_unsupported_slot_type() -> None:
    """When ``/Lookup`` is neither COSString nor COSStream (a malformed
    PDF could put any COSBase here), ``get_lookup_data`` returns
    ``None`` rather than crashing — pypdfbox lenience matching upstream's
    "tolerate weird PDFs" stance."""
    arr = COSArray()
    arr.add(COSName.get_pdf_name("Indexed"))
    arr.add(PDDeviceRGB.INSTANCE.get_cos_object())
    arr.add(COSInteger.get(2))
    arr.add(COSInteger.get(42))  # unsupported slot type
    cs = PDIndexed(arr)
    assert cs.get_lookup_data() is None


def test_get_lookup_data_at_hival_zero_returns_one_entry() -> None:
    """``hival=0`` is valid (a one-entry palette) — the getter clamps
    to ``(0 + 1) * base = 3`` bytes for DeviceRGB."""
    cs = _make_indexed(0, COSString(b"\x80\x00\xff"))
    out = cs.get_lookup_data()
    assert out == b"\x80\x00\xff"
    assert len(out) == 3


def test_get_lookup_data_unresolvable_base_returns_raw_bytes() -> None:
    """When the base CS can't be resolved (no clamp target), the lookup
    bytes come through untouched — matches the ``base is None`` short
    circuit in :meth:`get_lookup_data`."""
    arr = COSArray()
    arr.add(COSName.get_pdf_name("Indexed"))
    arr.add(COSInteger.get(99))  # not a valid CS dispatch
    arr.add(COSInteger.get(2))
    raw = b"abcdefghij"  # 10 bytes — would normally be clamped
    arr.add(COSString(raw))
    cs = PDIndexed(arr)
    assert cs.get_base_color_space() is None
    assert cs.get_lookup_data() == raw


def test_wave325_hival_above_byte_range_is_clamped_to_255() -> None:
    """``/Hival`` is limited to one-byte indexed samples. Malformed PDFs
    sometimes write larger values; clamp to 255 so lookup padding cannot
    grow beyond the legal 256 palette entries."""
    cs = _make_indexed(999, COSString(b"\xff\x00\x00"))

    assert cs._get_hival() == 255
    assert len(cs.get_lookup_data() or b"") == 256 * 3


def test_wave325_negative_hival_is_clamped_to_zero() -> None:
    """A malformed negative ``/Hival`` still represents no more than the
    first palette entry for tolerant rendering."""
    cs = _make_indexed(-7, COSString(b"\x01\x02\x03\x04\x05\x06"))

    assert cs._get_hival() == 0
    assert cs.get_lookup_data() == b"\x01\x02\x03"


# ---------- wave 1250 — public mirrors of upstream private helpers ----------


def test_wave1250_read_lookup_data_returns_raw_bytes_for_cos_string() -> None:
    """``read_lookup_data`` mirrors upstream ``readLookupData``: pull
    raw bytes out of the /Lookup slot — no clamp, no padding (those
    belong to the caller-facing :meth:`get_lookup_data`)."""
    payload = b"\x10\x20\x30"
    cs = _make_indexed(0, COSString(payload))
    assert cs.read_lookup_data() == payload


def test_wave1250_read_lookup_data_returns_empty_bytes_for_unknown_slot() -> None:
    """Upstream raises ``IOException`` for unsupported slot types;
    pypdfbox stays lenient and returns ``b""`` (consistent with the
    permissive contract on :meth:`get_lookup_data`)."""
    arr = COSArray()
    arr.add(COSName.get_pdf_name("Indexed"))
    arr.add(PDDeviceRGB.INSTANCE.get_cos_object())
    arr.add(COSInteger.get(2))
    arr.add(COSInteger.get(42))  # unsupported slot type
    cs = PDIndexed(arr)
    assert cs.read_lookup_data() == b""


def test_wave1250_read_color_table_decodes_palette_to_floats() -> None:
    """``read_color_table`` returns ``([entries], actual_max_index)``
    with each component scaled to ``[0, 1]``."""
    palette = b"\x00\x00\x00\xff\x00\x00\x00\xff\x00"  # black, red, green
    cs = _make_indexed(2, COSString(palette))
    table, max_index = cs.read_color_table()
    assert max_index == 2
    assert table[0] == [0.0, 0.0, 0.0]
    assert table[1] == [1.0, 0.0, 0.0]
    assert table[2] == [0.0, 1.0, 0.0]


def test_wave1250_read_color_table_shrinks_max_index_for_short_lookup() -> None:
    """Upstream: when ``lookupData.length / numComponents < hival+1``,
    shrink ``actualMaxIndex`` to keep the decode in-bounds."""
    cs = _make_indexed(5, COSString(b"\xff\xff\xff\x00\x80\x80"))  # 2 entries
    table, max_index = cs.read_color_table()
    assert max_index == 1
    assert len(table) == 2


def test_wave1250_init_rgb_color_table_returns_int_triples() -> None:
    """``init_rgb_color_table`` returns ``[(r, g, b), ...]`` with each
    channel an int in ``[0, 255]``."""
    palette = b"\x00\x00\x00\xff\x00\x00\x00\xff\x00"
    cs = _make_indexed(2, COSString(palette))
    rgb = cs.init_rgb_color_table()
    assert rgb == [(0, 0, 0), (255, 0, 0), (0, 255, 0)]


def test_wave1250_to_string_matches_dunder_str() -> None:
    """``to_string`` mirrors upstream ``PDIndexed.toString`` and
    matches the Python ``__str__`` payload byte-for-byte."""
    cs = _make_indexed(2, COSString(b"\xff\x00\x00\x00\xff\x00\x00\x00\xff"))
    assert cs.to_string() == str(cs)
    assert cs.to_string() == "Indexed{base:DeviceRGB hival:2 lookup:(3 entries)}"


# ---------- wave 1262 — cache fidelity + upstream-shape accessors ----------


def test_wave1262_get_color_table_returns_floats_in_unit_range() -> None:
    """``get_color_table`` mirrors upstream's ``colorTable`` field
    (PDIndexed.java line 53) — floats in ``[0, 1]`` per channel."""
    palette = b"\x00\x00\x00\xff\x00\x00\x00\xff\x00"
    cs = _make_indexed(2, COSString(palette))
    table = cs.get_color_table()
    assert table[0] == [0.0, 0.0, 0.0]
    assert table[1] == [1.0, 0.0, 0.0]
    assert table[2] == [0.0, 1.0, 0.0]


def test_wave1262_get_rgb_color_table_returns_int_triples() -> None:
    """``get_rgb_color_table`` mirrors upstream's ``rgbColorTable``
    field (PDIndexed.java line 55) — ``[(r, g, b), ...]`` with each
    channel an ``int`` in ``[0, 255]``."""
    palette = b"\x00\x00\x00\xff\x00\x00\x00\xff\x00"
    cs = _make_indexed(2, COSString(palette))
    rgb = cs.get_rgb_color_table()
    assert rgb == [(0, 0, 0), (255, 0, 0), (0, 255, 0)]


def test_wave1262_get_actual_max_index_after_clamp() -> None:
    """``get_actual_max_index`` mirrors upstream's ``actualMaxIndex``
    field (PDIndexed.java line 297). Lookup carries 2 entries but
    hival=5 — clamp shrinks the index to 1."""
    cs = _make_indexed(5, COSString(b"\xff\xff\xff\x00\x80\x80"))
    assert cs.get_actual_max_index() == 1


def test_wave1262_color_table_cache_is_reused_across_calls() -> None:
    """Same list object on every call — upstream caches the field
    (line 53) and we mirror the identity."""
    cs = _make_indexed(2, COSString(b"\xff\x00\x00\x00\xff\x00\x00\x00\xff"))
    assert cs.get_color_table() is cs.get_color_table()


def test_wave1262_rgb_color_table_cache_is_reused_across_calls() -> None:
    """Same list object on every call — upstream caches the field
    (line 55) and we mirror the identity."""
    cs = _make_indexed(2, COSString(b"\xff\x00\x00\x00\xff\x00\x00\x00\xff"))
    assert cs.get_rgb_color_table() is cs.get_rgb_color_table()


def test_wave1262_set_hival_invalidates_cached_palette() -> None:
    """Mutating /Hival drops the memoised palette so the next read
    decodes against the new clamp."""
    cs = _make_indexed(2, COSString(b"\xff\x00\x00\x00\xff\x00\x00\x00\xff"))
    first = cs.get_rgb_color_table()
    _write_hival(cs, 1)
    second = cs.get_rgb_color_table()
    # Different cache identity AND different effective length.
    assert second is not first
    assert len(second) == 2


def test_wave1262_set_lookup_data_invalidates_cached_palette() -> None:
    """Mutating /Lookup drops the memoised palette so the next read
    sees the new bytes."""
    cs = _make_indexed(2, COSString(b"\xff\x00\x00\x00\xff\x00\x00\x00\xff"))
    first = cs.get_rgb_color_table()
    cs.set_lookup_data(b"\x10\x20\x30\x40\x50\x60\x70\x80\x90")
    second = cs.get_rgb_color_table()
    assert second is not first
    assert second[0] == (0x10, 0x20, 0x30)


def test_wave1262_base_component_count_drives_the_palette_decode() -> None:
    """The base CS's component count drives the decode. Pre-2.0 this was
    checked by swapping the base with ``set_base_color_space`` and
    watching the memoised palette drop; PDFBox 4.0 deleted that setter,
    so the two shapes are now built separately. (The cache-invalidation
    half lives in ``test_pd_indexed_wave1368.py``.)"""
    from pypdfbox.pdmodel.graphics.color.pd_device_gray import PDDeviceGray

    payload = b"\xff\x00\x00\x00\xff\x00\x00\x00\xff"
    rgb_based = _make_indexed(2, COSString(payload))
    gray_based = PDIndexed.create(PDDeviceGray.INSTANCE, 8, payload)

    # DeviceRGB has 3 components → 3 RGB entries.
    assert len(rgb_based.get_color_table()) == 3
    assert len(rgb_based.get_color_table()[0]) == 3
    # DeviceGray has 1 component, so the same 9 bytes read as
    # 9 single-channel entries.
    assert len(gray_based.get_color_table()) == 9
    assert len(gray_based.get_color_table()[0]) == 1


def test_wave1262_actual_max_index_negative_for_empty_lookup() -> None:
    """Empty /Lookup → ``actual_max_index == -1`` (signals no decode
    is possible). Mirrors upstream's ``maxIndex < 0`` short-circuit."""
    arr = COSArray()
    arr.add(COSName.get_pdf_name("Indexed"))
    arr.add(PDDeviceRGB.INSTANCE.get_cos_object())
    arr.add(COSInteger.get(255))
    arr.add(COSNull.NULL)  # no /Lookup payload
    cs = PDIndexed(arr)
    assert cs.get_actual_max_index() == -1
    assert cs.get_color_table() == []
    assert cs.get_rgb_color_table() == []


# ---------- wave1500: Math.round half-UP index parity ----------


def test_wave1500_to_rgb_half_integer_index_rounds_half_up() -> None:
    """``PDIndexed.to_rgb`` mirrors Java ``Math.round(value[0])`` —
    round-half-UP — not Python's banker's ``round``. For a 4-entry
    DeviceRGB palette (black/red/green/blue), tint ``0.5`` dereferences
    slot 1 (red) and ``2.5`` dereferences slot 3 (blue); Python's
    ``round`` would have picked slots 0 and 2 (PDIndexed.java line 182).
    """
    # palette: 0=black 1=red 2=green 3=blue
    palette = bytes([0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255])
    cs = _make_indexed(3, COSString(palette))

    def slot(value: float) -> tuple[int, int, int]:
        r, g, b = cs.to_rgb([value])
        return (round(r * 255.0), round(g * 255.0), round(b * 255.0))

    # half-integers round UP (the cases where banker's rounding diverges)
    assert slot(0.5) == (255, 0, 0)  # -> 1 red  (Python round -> 0)
    assert slot(1.5) == (0, 255, 0)  # -> 2 green
    assert slot(2.5) == (0, 0, 255)  # -> 3 blue (Python round -> 2)
    # plain rounding either side
    assert slot(0.4) == (0, 0, 0)  # -> 0 black
    assert slot(0.6) == (255, 0, 0)  # -> 1 red
    # clamping: negatives pinned to 0, overflow pinned to actual_max_index
    assert slot(-0.5) == (0, 0, 0)
    assert slot(3.5) == (0, 0, 255)  # would round to 4, clamped to 3
    assert slot(100.0) == (0, 0, 255)


def test_public_hival_accessors_removed() -> None:
    """PDFBox keeps ``getHival()`` private and has no ``setHival``;
    pypdfbox 3.0.0 removes the deprecated 2.x public pair."""
    cs = _make_indexed(1, COSString(bytes(6)))
    assert not hasattr(PDIndexed, "get_hival")
    assert not hasattr(PDIndexed, "set_hival")
    assert cs._get_hival() == 1


def test_internal_hival_clamp_does_not_warn() -> None:
    import warnings

    cs = _make_indexed(1, COSString(bytes([0, 0, 0, 255, 255, 255])))
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        # Index 9 clamps to hival 1 through PDColor's private lookup.
        assert PDColor([9.0], cs).to_rgb() == pytest.approx((1.0, 1.0, 1.0))
        str(cs)
