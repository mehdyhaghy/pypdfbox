"""Hand-written tests for :class:`CFFType1Font` (name-keyed CFF subtype).

Empty-instance tests run unconditionally; parsed-font tests are gated
on a name-keyed OTF being present on the host (mirrors the strategy in
``test_cff_font_parity.py``)."""

import io
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.misc.psCharStrings import T2CharString
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTFont

from pypdfbox.fontbox.cff._subr_limits import limited_glyph_set
from pypdfbox.fontbox.cff.cff_font import CFFFont, read_charset, read_encoding
from pypdfbox.fontbox.cff.cff_type1_font import CFFType1Font
from pypdfbox.fontbox.cff.type2_char_string import Type2CharString
from pypdfbox.fontbox.ttf.otf_parser import OTFParser
from pypdfbox.fontbox.ttf.true_type_font import TrueTypeFont

# Candidate locations for a name-keyed CFF font (Type 1 flavour).
_TYPE1_OTF_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/STIXGeneral.otf",
    "/System/Library/Fonts/Supplemental/STIXGeneralItalic.otf",
    "/usr/share/fonts/opentype/stix/STIXGeneral.otf",
]


def _load_type1_cff_bytes() -> bytes | None:
    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        return None
    for candidate in _TYPE1_OTF_CANDIDATES:
        path = Path(candidate)
        if not path.exists():
            continue
        try:
            ttf = TTFont(str(path))
            if "CFF " not in ttf:
                continue
            # Skip CIDKeyed candidates here — we want a Type 1 flavour.
            top = ttf["CFF "].cff[ttf["CFF "].cff.fontNames[0]]
            if hasattr(top, "ROS"):
                continue
            buf = io.BytesIO()
            ttf["CFF "].cff.compile(buf, ttf, isCFF2=False)
            return buf.getvalue()
        except Exception:
            continue
    return None


_TYPE1_BYTES = _load_type1_cff_bytes()
_SKIP_REASON = "no name-keyed CFF/OTF fixture available on this host"


# ---------- empty instance ----------


class TestCFFType1FontEmptyInstance:
    def test_default_accessors_safe(self) -> None:
        f = CFFType1Font()
        assert f.is_cid_font() is False
        assert f.get_encoding() is None
        assert f.is_standard_encoding() is False
        assert f.is_expert_encoding() is False
        assert f.is_custom_encoding() is False
        assert f.name_to_gid("anything") == 0
        assert f.name_to_gid("") == 0
        assert f.code_to_name(65) == ".notdef"
        assert f.code_to_name(-1) == ".notdef"
        assert f.code_to_name(256) == ".notdef"


class TestCFFType1FontFromCIDFontRaises:
    def test_from_bytes_rejects_cid_keyed(self) -> None:
        # A small real CID-keyed CFF fixture (has /ROS, /FDArray, /FDSelect).
        # Previously this recompiled the CFF table of a macOS system CJK font,
        # which took several seconds and skipped on other platforms.
        data = (
            Path(__file__).resolve().parents[2]
            / "fixtures"
            / "fontbox"
            / "cff"
            / "cid_multifd_3fd.cff"
        ).read_bytes()
        assert CFFFont.from_bytes(data).is_cid_font()
        with pytest.raises(OSError, match="CIDKeyed"):
            CFFType1Font.from_bytes(data)


# ---------- parsed-font tests ----------


@pytest.fixture(scope="module")
def type1_font() -> CFFType1Font:
    if _TYPE1_BYTES is None:
        pytest.skip(_SKIP_REASON)
    return CFFType1Font.from_bytes(_TYPE1_BYTES)


def test_parsed_type1_is_not_cid(type1_font: CFFType1Font) -> None:
    assert type1_font.is_cid_font() is False


def test_parsed_type1_has_encoding(type1_font: CFFType1Font) -> None:
    enc = type1_font.get_encoding()
    assert enc is not None
    # Either a string ("StandardEncoding"/"ExpertEncoding") or a custom
    # array — both branches are valid; just one must hold.
    assert (
        type1_font.is_standard_encoding()
        or type1_font.is_expert_encoding()
        or type1_font.is_custom_encoding()
    )


def test_parsed_type1_name_to_gid_known_glyph(type1_font: CFFType1Font) -> None:
    # ``.notdef`` is always GID 0 in a well-formed CFF.
    assert type1_font.name_to_gid(".notdef") == 0
    # An obviously-bogus glyph name resolves to .notdef (GID 0).
    assert type1_font.name_to_gid("__definitely_not_a_glyph__") == 0


def test_parsed_type1_code_to_name_predefined(type1_font: CFFType1Font) -> None:
    # Predefined encodings are now resolved via the canonical Adobe
    # tables: StandardEncoding (CFF EncodingId 0) maps code 65 → "A",
    # Expert (id 1) maps code 65 → "Asmall". Round-out wave 41.
    if type1_font.is_standard_encoding():
        assert type1_font.code_to_name(65) == "A"
    if type1_font.is_expert_encoding():
        assert type1_font.code_to_name(65) == "Asmall"


def test_from_cff_font_round_trip(type1_font: CFFType1Font) -> None:
    base = CFFFont()
    base._fontset = type1_font._fontset
    base._top = type1_font._top
    again = CFFType1Font.from_cff_font(base)
    assert again.is_cid_font() is False
    assert again.get_encoding() == type1_font.get_encoding()


def test_standard_encoding_predefined_resolves() -> None:
    """When a font reports StandardEncoding the wrapper resolves
    individual codes via the canonical Adobe Standard Encoding."""
    # Construct a minimal "looks-like-standard-encoding" Type1 by stubbing.
    class _Top:
        Encoding = "StandardEncoding"
        rawDict: dict = {}

    f = CFFType1Font()
    f._top = _Top()
    assert f.is_standard_encoding() is True
    assert f.code_to_name(65) == "A"
    assert f.code_to_name(32) == "space"
    # Round-trip name → code.
    assert f.name_to_code("A") == 65
    assert f.name_to_code("__bogus__") == -1


def test_expert_encoding_predefined_resolves() -> None:
    """ExpertEncoding code 65 maps to SID 253 → "asuperior" per
    Adobe Technote #5176 Appendix B (CFFExpertEncoding table)."""
    class _Top:
        Encoding = "ExpertEncoding"
        rawDict: dict = {}

    f = CFFType1Font()
    f._top = _Top()
    assert f.is_expert_encoding() is True
    assert f.code_to_name(65) == "asuperior"
    # Code 32 ("space") is in both Standard and Expert.
    assert f.code_to_name(32) == "space"
    # Unmapped code → .notdef.
    assert f.code_to_name(70) == ".notdef"
    # Round-trip.
    assert f.name_to_code("asuperior") == 65


def test_custom_encoding_array_round_trip() -> None:
    """A list-shaped /Encoding looks up codes by index and finds the
    code for a glyph name by linear scan."""
    class _Top:
        Encoding = [".notdef", "A", "B", "C"]
        rawDict: dict = {}

    f = CFFType1Font()
    f._top = _Top()
    assert f.is_custom_encoding() is True
    assert f.code_to_name(0) == ".notdef"
    assert f.code_to_name(1) == "A"
    assert f.code_to_name(2) == "B"
    assert f.name_to_code("C") == 3
    assert f.name_to_code("Z") == -1


def test_get_type1_char_string_returns_wrapper(type1_font: CFFType1Font) -> None:
    cs = type1_font.get_type1_char_string(".notdef")
    # Wrapper exposes get_path / get_width regardless of underlying state.
    assert hasattr(cs, "get_path")
    assert hasattr(cs, "get_width")
    # Unknown name routes to GID 0 (.notdef).
    cs2 = type1_font.get_type1_char_string("__no_such_glyph__")
    assert hasattr(cs2, "get_path")


# ---------- charset / encoding byte-level parser exercises ----------


class TestReadCharsetType1Flavour:
    """Format-0/1 charset parsing on a name-keyed (Type 1-flavoured) CFF.

    For name-keyed fonts charset entries are SIDs that resolve through
    the Standard Strings table or font-private STRING INDEX. We assert
    the parser shapes here; full SID→name resolution is exercised
    elsewhere via :class:`CFFFont.get_string`.
    """

    def test_format_0_three_glyphs(self) -> None:
        # SIDs 0 (.notdef), 34 ("A"), 35 ("B"). Three Card16 SIDs after
        # the format byte; .notdef is implicit.
        data = bytes([0x00]) + struct.pack(">H", 34) + struct.pack(">H", 35)
        out = read_charset(io.BytesIO(data), n_glyphs=3)
        assert out == [0, 34, 35]

    def test_format_1_one_range_covers_three_letters(self) -> None:
        # Range starting at SID 34 ("A"), nLeft=2 → SIDs 34,35,36 ("A","B","C").
        data = bytes([0x01]) + struct.pack(">H", 34) + bytes([0x02])
        out = read_charset(io.BytesIO(data), n_glyphs=4)
        assert out == [0, 34, 35, 36]


class TestReadEncodingType1Flavour:
    """Format-0/1 encoding parsing for a Type 1-flavoured CFF, plus
    supplement handling (high-bit form)."""

    # Charset: GID 0 = .notdef, GID 1 = SID 34 ("A"), GID 2 = SID 35 ("B").
    CHARSET = [0, 34, 35]

    def test_format_0_maps_codes_via_charset(self) -> None:
        # nCodes=2, codes 0x41 ("A") → GID 1 (SID 34), 0x42 ("B") → GID 2 (SID 35).
        data = bytes([0x00, 0x02, 0x41, 0x42])
        encoding, sup = read_encoding(io.BytesIO(data), self.CHARSET)
        assert encoding[0x41] == 34
        assert encoding[0x42] == 35
        assert sup == []

    def test_format_1_range_and_supplement(self) -> None:
        # Format byte 0x81: format 1 + supplement bit.
        # Range: first=0x41, nLeft=1 → codes 0x41,0x42 → GIDs 1,2.
        # Supplement: nSups=1, (0x90 → SID 200).
        data = (
            bytes([0x81, 0x01, 0x41, 0x01])  # format + nRanges + first + nLeft
            + bytes([0x01, 0x90])  # nSups + sup code
            + struct.pack(">H", 200)  # sup SID
        )
        encoding, sup = read_encoding(io.BytesIO(data), self.CHARSET)
        assert encoding[0x41] == 34
        assert encoding[0x42] == 35
        assert encoding[0x90] == 200
        assert sup == [(0x90, 200)]


# ---------- add_to_private_dict (mirrors CFFType1Font.addToPrivateDict) ----------


def test_add_to_private_dict_overlay_unparsed() -> None:
    """``add_to_private_dict`` populates an overlay surfaced through
    ``get_private_dict``; the parsed Top.Private rawDict (if any)
    remains as the underlay."""
    f = CFFType1Font()
    # No parsed font → empty base; overlay shows up as the only entry.
    f.add_to_private_dict("BlueValues", [-20, 0, 700, 720])
    assert f.get_private_dict() == {"BlueValues": [-20, 0, 700, 720]}
    # ``None`` is a no-op (matches upstream null-guard).
    f.add_to_private_dict("StdHW", None)
    assert "StdHW" not in f.get_private_dict()


def test_add_to_private_dict_layers_over_parsed_dict() -> None:
    """When the font has a parsed Top.Private rawDict, the overlay
    layers on top — overlay wins on key collision."""
    class _Priv:
        rawDict = {"defaultWidthX": 250, "nominalWidthX": 500}

    class _Top:
        Private = _Priv

    f = CFFType1Font()
    f._top = _Top()
    base = f.get_private_dict()
    assert base == {"defaultWidthX": 250, "nominalWidthX": 500}
    # Overlay adds a new key.
    f.add_to_private_dict("BlueValues", [0, 100])
    merged = f.get_private_dict()
    assert merged["BlueValues"] == [0, 100]
    assert merged["defaultWidthX"] == 250
    # Overlay overrides on collision.
    f.add_to_private_dict("defaultWidthX", 999)
    assert f.get_private_dict()["defaultWidthX"] == 999


# ---------- accented glyphs and invalid subroutine calls ----------


def _otf_with_programs(**programs: list[object]) -> TrueTypeFont:
    names = [".notdef", "A", "B", "acute", "Aacute"]

    def program(name: str) -> T2CharString:
        size = {"A": 100, "B": 50, "acute": 10}.get(name)
        if size is None:
            return T2CharString(program=["endchar"])
        square = [0, 0, "rmoveto", size, "hlineto", size, "vlineto", -size, "hlineto"]
        return T2CharString(program=[*square, "endchar"])

    fb = FontBuilder(1000, isTTF=False)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({65: "A"})
    fb.setupCFF("T", {}, {name: program(name) for name in names}, {})
    fb.setupHorizontalMetrics(dict.fromkeys(names, (500, 0)))
    fb.setupHorizontalHeader()
    fb.setupNameTable({"psName": "T"})
    fb.setupOS2()
    fb.setupPost()
    # Set the programs last, as fontTools can't calculate the bounds of a
    # glyph that refers to itself.
    built = io.BytesIO()
    fb.save(built)
    built.seek(0)
    font = TTFont(built, recalcBBoxes=False)
    char_strings = font["CFF "].cff[0].CharStrings
    for name, new_program in programs.items():
        char_strings[name].decompile()
        char_strings[name].program = new_program
    out = io.BytesIO()
    font.save(out)
    return OTFParser().parse(out.getvalue())


def _endchar_seac(base: int, accent: int) -> list[object]:
    return [200, 300, base, accent, "endchar"]


_BASE_START = ("moveto", 0.0, 0.0)
_ACCENT_START = ("moveto", 200.0, 300.0)


@pytest.mark.parametrize(
    ("programs", "starts"),
    [
        ({"Aacute": _endchar_seac(65, 194)}, [_BASE_START, _ACCENT_START]),
        # PDFBOX-6377: the base is an accented glyph itself
        (
            {"Aacute": _endchar_seac(65, 194), "A": _endchar_seac(66, 194)},
            [_ACCENT_START],
        ),
        # the glyph is its own base
        ({"Aacute": _endchar_seac(65, 194), "A": _endchar_seac(65, 194)}, [_ACCENT_START]),
    ],
    ids=["valid", "nested", "nested_self_reference"],
)
def test_accented_glyph(
    programs: dict[str, list[object]], starts: list[tuple[object, ...]]
) -> None:
    font = _otf_with_programs(**programs)
    cff = font.get_cff()
    assert isinstance(cff, CFFType1Font)

    def moves(path: list[tuple[object, ...]]) -> list[tuple[object, ...]]:
        return [command for command in path if command[0] == "moveto"]

    assert moves(cff.get_path("Aacute")) == starts
    assert moves(cff.get_type1_char_string("Aacute").get_path()) == starts

    # the glyph set used for rendering
    glyph_set = limited_glyph_set(font._tt.getGlyphSet(), "T")
    pen = DecomposingRecordingPen(glyph_set)
    glyph_set["Aacute"].draw(pen)
    drawn = [args[0] for op, args in pen.value if op == "moveTo"]
    assert drawn == [start[1:] for start in starts]


def test_negative_subroutine_index_draws_nothing() -> None:
    # PDFBOX-6415: index -1 must not wrap around to the last subroutine.
    subr = T2CharString(program=[10, 10, "rmoveto", 5, "hlineto", "return"])
    glyph = T2CharString(program=[-108, "callsubr", "endchar"])
    glyph.private = SimpleNamespace(Subrs=[subr], nominalWidthX=0, defaultWidthX=0)
    glyph.globalSubrs = []
    assert Type2CharString(None, "T", "A", 1, glyph).get_path() == []
