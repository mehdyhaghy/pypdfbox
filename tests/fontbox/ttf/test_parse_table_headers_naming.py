"""``TTFParser.parse_table_headers`` reads the ``name`` table like upstream's
headers-only mode: ``TrueTypeFont.readTableHeaders`` -> ``NamingTable
.readHeaders``, which decodes only the records ``isUsefulForOnlyHeaders``
keeps (PostScript name, family and sub-family in language 0 or en-US)."""

import sys
from pathlib import Path

import pytest

from pypdfbox.fontbox.ttf.naming_table import NamingTable
from pypdfbox.fontbox.ttf.ttf_parser import FontHeaders, TTFParser
from tests.fontbox.ttf.test_naming_table_fuzz_wave1598 import (
    _FAMILY,
    _FULL,
    _PSNAME,
    _SUBFAMILY,
    BMP,
    EN_US,
    WIN,
    _u16,
    build_font,
    build_name,
)

_FIXTURES = Path(__file__).parents[2] / "fixtures" / "fontbox" / "ttf"
_SYSTEM_FONT_DIRS = {
    "darwin": [Path("/System/Library/Fonts"), Path("/Library/Fonts")],
    "win32": [Path("C:/Windows/Fonts")],
}.get(sys.platform, [Path("/usr/share/fonts")])


def _font_with_broken_full_name() -> bytes:
    """Family, sub-family and PostScript name are fine; the full name
    (nameID 4) string runs past the end of the table."""
    family = _u16("Fam")
    sub_family = _u16("Bold")
    ps_name = _u16("Fam-Bold")
    storage = family + sub_family + ps_name
    records = [
        (WIN, BMP, EN_US, _FAMILY, len(family), 0),
        (WIN, BMP, EN_US, _SUBFAMILY, len(sub_family), len(family)),
        (WIN, BMP, EN_US, _FULL, 4000, 0),
        (WIN, BMP, EN_US, _PSNAME, len(ps_name), len(family) + len(sub_family)),
    ]
    return build_font(build_name(records, storage))


def test_unreadable_full_name_is_skipped() -> None:
    font = _font_with_broken_full_name()
    # PDFBOX-6398: a string outside of the table doesn't fail the parse
    naming = TTFParser().parse(font).get_naming()
    assert naming is not None
    assert naming.get_name(_FULL, WIN, BMP, EN_US) is None
    assert naming.get_font_family() == "Fam"
    headers = TTFParser().parse_table_headers(font)
    assert headers.get_error() is None
    assert headers.get_name() == "Fam-Bold"
    assert headers.get_font_family() == "Fam"
    assert headers.get_font_sub_family() == "Bold"


def test_headers_read_only_useful_records(monkeypatch: pytest.MonkeyPatch) -> None:
    decoded: list[bytes] = []
    decode = NamingTable._decode_string

    def spy(raw: bytes, charset: str) -> str:
        decoded.append(raw)
        return decode(raw, charset)

    monkeypatch.setattr(NamingTable, "_decode_string", staticmethod(spy))
    font = build_font(
        build_name(
            [
                (WIN, BMP, EN_US, _FAMILY, 6, 0),
                (WIN, BMP, EN_US, _FULL, 8, 6),
            ],
            _u16("Fam") + _u16("Full"),
        )
    )
    headers = TTFParser().parse_table_headers(font)
    assert headers.get_font_family() == "Fam"
    assert decoded == [_u16("Fam")]


def test_headers_keep_the_stream_position() -> None:
    font = TTFParser().parse(_FIXTURES / "LiberationSans-Regular.ttf")
    data = font._data
    data.seek(5)
    headers = FontHeaders()
    font.read_table_headers(NamingTable.TAG, headers)
    assert data.get_current_position() == 5
    assert headers.get_name() == "LiberationSans"
    font.close()


def _assert_same_names(path: Path) -> bool:
    try:
        full = TTFParser().parse(path)
    except Exception:
        return False
    try:
        naming = full.get_naming()
        if naming is None:
            return False
        headers = TTFParser().parse_table_headers(path)
        assert headers.get_name() == naming.get_post_script_name(), path
        assert headers.get_font_family() == naming.get_font_family(), path
        assert headers.get_font_sub_family() == naming.get_font_sub_family(), path
    finally:
        full.close()
    return True


@pytest.mark.parametrize(
    "name",
    [
        "LiberationSans-Regular.ttf",
        "LiberationSans-Bold.ttf",
        "LiberationSerif-Italic.ttf",
        "LiberationMono-Regular.ttf",
        "DejaVuSansMono.ttf",
    ],
)
def test_headers_names_match_full_parse(name: str) -> None:
    path = _FIXTURES / name
    if not path.exists():
        pytest.skip(f"Bundled font missing: {path}")
    assert _assert_same_names(path)


def test_headers_names_match_full_parse_for_system_fonts() -> None:
    fonts = sorted(
        path
        for directory in _SYSTEM_FONT_DIRS
        if directory.is_dir()
        for path in directory.rglob("*")
        if path.suffix.lower() == ".ttf"
    )[:40]
    checked = sum(_assert_same_names(path) for path in fonts)
    if checked == 0:
        pytest.skip("no readable system TrueType fonts")
