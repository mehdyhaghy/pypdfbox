"""Builds the synthetic composite-glyph fonts of upstream
``CompositeGlyphLimitTest`` (PDFBOX-6367): glyph 1 is a triangle and each
glyph from 2 to depth + 1 is a composite glyph that references the glyph
before it ``fan_out`` times."""

import struct

# fonts with this many glyphs aren't cached by GlyphTable
NUM_GLYPHS = 5000
ARG_1_AND_2_ARE_WORDS = 0x0001
ARGS_ARE_XY_VALUES = 0x0002
MORE_COMPONENTS = 0x0020

def _bbox() -> bytes:
    return struct.pack(">hhhh", 0, 0, 1000, 1000)

def _triangle() -> bytes:
    return (struct.pack(">h", 1) + _bbox() + struct.pack(">HH", 2, 0) + bytes([1, 1, 1])
            + struct.pack(">hhh", 0, 1000, -500) + struct.pack(">hhh", 0, 0, 1000) + b"\x00")

def _composite(component: int, count: int) -> bytes:
    out = struct.pack(">h", -1) + _bbox()
    for i in range(count):
        flags = ARG_1_AND_2_ARE_WORDS | ARGS_ARE_XY_VALUES
        if i < count - 1:
            flags |= MORE_COMPONENTS
        out += struct.pack(">HHhh", flags, component, i * 10, 0)
    return out

def create_font(depth: int, fan_out: int, max_component_depth: int) -> bytes:
    num_glyphs = max(NUM_GLYPHS, depth + 2)
    glyf = bytearray()
    loca = []
    for gid in range(num_glyphs):
        loca.append(len(glyf))
        if gid == 1:
            glyf += _triangle()
        elif 1 < gid <= depth + 1:
            glyf += _composite(gid - 1, fan_out)
    loca.append(len(glyf))
    return _create_font_file(bytes(glyf), loca, max_component_depth)

def create_triangle_font(damaged: bool, empty_glyphs: int) -> bytes:
    """The font of upstream ``GlyphTableTest`` (PDFBOX-6398): glyph 0 is empty,
    glyphs 1 and 2 are triangles, followed by empty glyphs. If damaged is true,
    glyph 2 points beyond the end of the font."""
    glyf = _triangle() * 2
    loca = [0, 0, len(glyf) // 2] + [len(glyf)] * (empty_glyphs + 1)
    if damaged:
        loca[2:] = [100000] + [100040] * (empty_glyphs + 1)
    return _create_font_file(glyf, loca, 1)

def _create_font_file(glyf: bytes, loca: list[int], max_component_depth: int) -> bytes:
    num_glyphs = len(loca) - 1
    loca_b = b"".join(struct.pack(">I", o) for o in loca)
    head = (
        struct.pack(">IIII", 0x10000, 0x10000, 0, 0x5F0F3CF5)
        + struct.pack(">HH", 0, 1000)
        + struct.pack(">qq", 0, 0)
        + _bbox()
        + struct.pack(">HHhhh", 0, 8, 2, 1, 0)
    )
    hhea = (
        struct.pack(">I", 0x10000)
        + struct.pack(">hhhHhhhhhh", 1000, 0, 0, 1000, 0, 0, 1000, 1, 0, 0)
        + struct.pack(">hhhh", 0, 0, 0, 0)
        + struct.pack(">hH", 0, 1)
    )
    hmtx = struct.pack(">Hh", 1000, 0) + struct.pack(">h", 0) * (num_glyphs - 1)
    maxp = struct.pack(">IH", 0x10000, num_glyphs) + struct.pack(
        ">13H", 3, 1, 0, 0, 2, 0, 0, 0, 0, 0, 0, 4, max_component_depth
    )
    tags = ["glyf", "head", "hhea", "hmtx", "loca", "maxp"]
    tables = [glyf, head, hhea, hmtx, loca_b, maxp]
    out = struct.pack(">IHHHH", 0x10000, len(tags), 0, 0, 0)
    offset = 12 + 16 * len(tags)
    for tag, t in zip(tags, tables, strict=True):
        out += tag.encode() + struct.pack(">III", 0, offset, len(t))
        offset += (len(t) + 3) & ~3
    for t in tables:
        out += t + b"\x00" * ((-len(t)) % 4)
    return out
