"""Negative tiling /XStep / /YStep and degenerate text clips.

Expected pixels were checked against the PDFBox 3.0.8 jar (``pdfbox-app
render`` at 72 DPI): a negative step paints the same unmirrored lattice
as the positive step, moved one device pixel (right for a negative
/XStep, up for a negative /YStep), and a zero-area clip-mode glyph clips out
everything painted after ``ET``.
"""

from __future__ import annotations

import io

from PIL import Image, ImageChops

from pypdfbox.pdmodel import PDDocument
from pypdfbox.rendering.pdf_renderer import PDFRenderer


def _build_pdf(objs: list[bytes]) -> bytes:
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode("ascii") + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii")
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


def _stream(dict_body: bytes, data: bytes) -> bytes:
    return (
        b"<< " + dict_body + b" /Length %d >>\nstream\n" % len(data)
        + data + b"\nendstream"
    )


def _tiling_pdf(x_step: int, y_step: int, matrix: bytes = b"[1 0 0 1 0 0]") -> bytes:
    # 40x40 cell: a black square in the lower-left corner and a red strip
    # on the right, so position and orientation are both visible.
    cell = b"0 0 0 rg 0 0 10 10 re f 1 0 0 rg 25 0 15 40 re f"
    page = b"/Pattern cs /P0 scn 0 0 200 200 re f"
    return _build_pdf([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
        b"/Resources << /Pattern << /P0 5 0 R >> >> /Contents 4 0 R >>",
        _stream(b"", page),
        _stream(
            b"/Type /Pattern /PatternType 1 /PaintType 1 /TilingType 1 "
            b"/BBox [0 0 40 40] /XStep %d /YStep %d /Resources << >> "
            b"/Matrix " % (x_step, y_step) + matrix,
            cell,
        ),
    ])


def _render(pdf: bytes) -> Image.Image:
    doc = PDDocument.load(io.BytesIO(pdf))
    try:
        return PDFRenderer(doc).render_image_with_dpi(0, 72).convert("RGB")
    finally:
        doc.close()


def _shifted_equal(ref: Image.Image, img: Image.Image, dx: int, dy: int) -> bool:
    """``img`` equals ``ref`` moved by (dx, dy) over an interior window."""
    a = ref.crop((40, 40, 160, 160))
    b = img.crop((40 + dx, 40 + dy, 160 + dx, 160 + dy))
    return ImageChops.difference(a, b).getbbox() is None


def test_negative_steps_paint_the_pattern() -> None:
    for xs, ys in ((-40, 40), (40, -40), (-40, -40)):
        img = _render(_tiling_pdf(xs, ys))
        colors = {c for _n, c in img.getcolors(1 << 16)}
        assert (0, 0, 0) in colors, (xs, ys)
        assert (255, 0, 0) in colors, (xs, ys)


def test_negative_step_lattice_without_gap_shifts_one_pixel() -> None:
    # Step == /BBox: same lattice as the positive step, one device pixel
    # right for a negative /XStep and up for a negative /YStep.
    ref = _render(_tiling_pdf(40, 40))
    for xs, ys, dx, dy in ((-40, 40, 1, 0), (40, -40, 0, -1), (-40, -40, 1, -1)):
        img = _render(_tiling_pdf(xs, ys))
        assert _shifted_equal(ref, img, dx, dy), (xs, ys)
        assert not _shifted_equal(ref, img, 0, 0), (xs, ys)


def test_negative_step_is_not_mirrored_and_shifts_one_pixel() -> None:
    mat = b"[1 0 0 1 7 13]"
    ref = _render(_tiling_pdf(50, 60, mat))
    assert _shifted_equal(ref, _render(_tiling_pdf(-50, 60, mat)), 1, 0)
    assert _shifted_equal(ref, _render(_tiling_pdf(50, -60, mat)), 0, -1)
    assert _shifted_equal(ref, _render(_tiling_pdf(-50, -60, mat)), 1, -1)


def test_negative_step_gap_cell_positions() -> None:
    # /XStep -50 /YStep -60 with a 40x40 cell, identity /Matrix. Pixel
    # values below match the PDFBox 3.0.8 render.
    img = _render(_tiling_pdf(-50, -60))
    ref = _render(_tiling_pdf(50, 60))
    assert _shifted_equal(ref, img, 1, -1)
    # The 10 px horizontal gap and 20 px vertical gap stay unpainted.
    assert img.getpixel((45, 100)) == (255, 255, 255)
    assert img.getpixel((100, 25)) == (255, 255, 255)
    # The red strip of a cell is painted.
    assert img.getpixel((30, 50)) == (255, 0, 0)


def test_zero_area_text_clip_clips_everything() -> None:
    # Tr 7 with Tz 0 collapses the glyph to zero width. PDFBox intersects
    # the clip with the empty outline at ET, so the blue fill afterwards
    # paints nothing.
    page = b"BT /F1 40 Tf 0 Tz 7 Tr 50 50 Td (A) Tj ET 0 0 1 rg 0 0 200 200 re f"
    pdf = _build_pdf([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        _stream(b"", page),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ])
    img = _render(pdf)
    assert img.getcolors(1 << 16) == [(200 * 200, (255, 255, 255))]


def _text_pdf(content: bytes) -> bytes:
    return _build_pdf([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        _stream(b"", content),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ])


def _ink_bbox(img: Image.Image) -> tuple[int, int, int, int] | None:
    return img.convert("L").point(lambda v: 255 if v < 250 else 0).getbbox()


def test_negative_font_size_draws_mirrored_text() -> None:
    # The jar draws "AB" rotated 180 degrees about the text origin
    # (120, 120): ink bbox (42, 80, 119, 123), left of and below it.
    img = _render(_text_pdf(b"BT /F1 -60 Tf 120 120 Td (AB) Tj ET"))
    bbox = _ink_bbox(img)
    assert bbox is not None
    left, top, right, bottom = bbox
    assert right <= 122 and top >= 78
    assert left < 60 and bottom > 110


def test_zero_font_size_draws_nothing() -> None:
    img = _render(_text_pdf(b"BT /F1 0 Tf 120 120 Td (AB) Tj ET"))
    assert _ink_bbox(img) is None


def test_zero_font_size_clip_glyph_clips_everything() -> None:
    img = _render(_text_pdf(
        b"BT /F1 0 Tf 7 Tr 50 50 Td (W) Tj ET 0 0 1 rg 0 0 200 200 re f"
    ))
    assert img.getbbox() is not None  # white page, not black
    assert _ink_bbox(img) is None


def test_text_clip_dropped_when_mode_leaves_clip_before_et() -> None:
    # ``7 Tr ... 0 Tr ET``: the jar paints the whole page blue.
    img = _render(_text_pdf(
        b"BT /F1 80 Tf 7 Tr 30 50 Td (W) Tj 0 Tr ET 0 0 1 rg 0 0 200 200 re f"
    ))
    assert img.getpixel((5, 5)) == (0, 0, 255)
    assert img.getpixel((195, 195)) == (0, 0, 255)


def test_text_clip_kept_when_mode_is_clip_at_et() -> None:
    img = _render(_text_pdf(
        b"BT /F1 80 Tf 7 Tr 30 50 Td (W) Tj 0 Tr 4 Tr ET "
        b"0 0 1 rg 0 0 200 200 re f"
    ))
    assert img.getpixel((5, 5)) == (255, 255, 255)
    bbox = _ink_bbox(img)
    assert bbox is not None and bbox[2] - bbox[0] < 100
