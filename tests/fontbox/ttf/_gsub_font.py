"""Builds the synthetic GSUB tables of upstream
``GlyphSubstitutionTableLimitTest`` (PDFBOX-6369) and wraps them in a
minimal TrueType font, as pypdfbox reads GSUB through a font."""

import struct

from tests.fontbox.ttf._composite_font import create_font


def _write_header(features: int) -> bytes:
    """The GSUB header, the script list with the script "latn" and a default
    language system that uses all features, and the feature list. All
    features use the same feature table, which uses lookup 0. The lookup
    list follows."""
    script_list = 10
    feature_list = script_list + 18 + 2 * features
    lookup_list = feature_list + 2 + 6 * features + 6
    out = struct.pack(">HHHHH", 1, 0, script_list, feature_list, lookup_list)
    out += struct.pack(">H", 1) + b"latn" + struct.pack(">H", 8)
    out += struct.pack(">HH", 4, 0)  # defaultLangSys offset, langSysCount
    out += struct.pack(">HHH", 0, 0xFFFF, features)
    out += b"".join(struct.pack(">H", i) for i in range(features))
    out += struct.pack(">H", features)
    for i in range(features):
        tag = b"liga" if features == 1 else b"f%03d" % i
        out += tag + struct.pack(">H", 2 + 6 * features)
    out += struct.pack(">HHH", 0, 1, 0)  # featureParams, lookupIndexCount, index
    return out


def _write_lookup(lookup_type: int) -> bytes:
    return struct.pack(">HHHH", lookup_type, 0, 1, 8)


def create_single_substitution_gsub(features: int, ranges: int) -> bytes:
    """``features`` features for "latn", all using the same single
    substitution lookup whose coverage has ``ranges`` ranges of 0..65535."""
    out = _write_header(features) + struct.pack(">HH", 1, 4) + _write_lookup(1)
    out += struct.pack(">HHh", 1, 6, 1)  # format 1, coverage offset, delta
    out += struct.pack(">HH", 2, ranges)
    out += struct.pack(">HHH", 0, 0xFFFF, 0) * ranges
    return out


def create_shared_ligature_set_gsub(glyphs: int, ligatures: int) -> bytes:
    """A ligature lookup for "liga" whose ``glyphs`` ligature set offsets all
    point to one ligature set with ``ligatures`` offsets to one ligature."""
    out = _write_header(1) + struct.pack(">HH", 1, 4) + _write_lookup(4)
    coverage = 6 + 2 * glyphs
    ligature_set = coverage + 4 + 2 * glyphs
    out += struct.pack(">HHH", 1, coverage, glyphs)
    out += struct.pack(">H", ligature_set) * glyphs
    out += struct.pack(">HH", 1, glyphs)
    out += b"".join(struct.pack(">H", i) for i in range(glyphs))
    out += struct.pack(">H", ligatures) + struct.pack(">H", 2 + 2 * ligatures) * ligatures
    out += struct.pack(">HHH", 5000, 2, 7)  # ligatureGlyph, componentCount, 2nd
    return out


def font_with_gsub(gsub: bytes) -> bytes:
    """A 5000 glyph TrueType font carrying ``gsub`` as its GSUB table."""
    base = create_font(1, 1, 1)
    count = struct.unpack(">H", base[4:6])[0]
    tables = {}
    for i in range(count):
        tag, _checksum, offset, length = struct.unpack(
            ">4sIII", base[12 + 16 * i : 28 + 16 * i]
        )
        tables[tag.decode("ascii")] = base[offset : offset + length]
    tables["GSUB"] = gsub
    tags = sorted(tables)
    out = struct.pack(">IHHHH", 0x10000, len(tags), 0, 0, 0)
    offset = 12 + 16 * len(tags)
    for tag in tags:
        out += tag.encode("ascii") + struct.pack(">III", 0, offset, len(tables[tag]))
        offset += (len(tables[tag]) + 3) & ~3
    for tag in tags:
        out += tables[tag] + b"\x00" * ((-len(tables[tag])) % 4)
    return out
