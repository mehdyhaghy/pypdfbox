"""``PDFTextStripper`` and Type 3 glyph procedures; PDFBOX-6255 ``cm``.

Upstream ``LegacyPDFStreamEngine.showGlyph`` overrides
``PDFStreamEngine.showGlyph`` without calling it, so text extraction never
reaches ``showType3Glyph`` / ``processType3Stream``: a Type 3 glyph is one
``TextPosition`` from the outer show-text operator, and whatever its
``/CharProcs`` stream draws (text, a bad ``cm``, a self-reference) is not
run. A ``cm`` whose product overflows raises an IOException (``OSError``)
out of the page; inside a form XObject the error is logged by the ``Do``
operator and the calling stream goes on.

Hand-written (not ported from upstream JUnit).
"""

from pathlib import Path

import pytest

import pypdfbox.text.pdf_text_stripper as stripper_module
from pypdfbox.pdmodel import PDDocument
from pypdfbox.text import PDFTextStripper

_HUGE = b"100000000000000000000000000000.0"
_BAD_CM = b"%s 0 0 %s 0 0 cm %s 0 0 %s 0 0 cm" % (_HUGE, _HUGE, _HUGE, _HUGE)


def _stream(data: bytes, extra: bytes = b"") -> bytes:
    return b"<< /Length %d %s>>\nstream\n" % (len(data), extra) + data + b"\nendstream"


def build_type3_pdf(
    path: Path,
    page: bytes,
    procs: dict[str, bytes],
    form: bytes | None = None,
) -> Path:
    """A one-page PDF with Helvetica ``/F1``, a Type 3 font ``/T3`` whose
    glyphs ``a``, ``b``, ... (codes 97, 98, ...) run ``procs``, and an
    optional form XObject ``/Fm1``. The Type 3 font's resources hold both
    fonts, so a glyph procedure can show text or call itself."""
    names = list(procs)
    first = 7
    charprocs = b" ".join(b"/%s %d 0 R" % (n.encode(), first + i) for i, n in enumerate(names))
    diffs = b" ".join(b"/" + n.encode() for n in names)
    widths = b" ".join([b"600"] * len(names))
    xobjects = b"" if form is None else b"/XObject << /Fm1 %d 0 R >>" % (first + len(names))
    fonts = b"/Font << /F1 5 0 R /T3 6 0 R >>"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << " + fonts + b" " + xobjects + b" >> >>",
        _stream(page),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 750 750] "
        b"/FontMatrix [0.001 0 0 0.001 0 0] /CharProcs << " + charprocs + b" >> "
        b"/Encoding << /Type /Encoding /Differences [97 " + diffs + b"] >> "
        b"/FirstChar 97 /LastChar %d /Widths [%s] " % (96 + len(names), widths)
        + b"/Resources << " + fonts + b" >> >>",
    ]
    objs.extend(_stream(procs[name]) for name in names)
    if form is not None:
        objs.append(
            _stream(
                form,
                b"/Type /XObject /Subtype /Form /BBox [0 0 612 792] /Resources << "
                + fonts
                + b" >> ",
            )
        )
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1,
        xref,
    )
    path.write_bytes(bytes(out))
    return path


# Glyph procedures that show text with another font, call themselves, and
# nest a Type 3 show inside a ``cm``; none of it reaches the text output.
INNER_TEXT_PAGE = (
    b"BT /T3 12 Tf 100 700 Td (abcab) Tj ET BT /F1 12 Tf 100 650 Td (Outer line) Tj ET "
    b"BT /T3 24 Tf 2 Tc 100 600 Td [(ab) -800 (c)] TJ ET"
)
INNER_TEXT_PROCS = {
    "a": b"600 0 d0 BT /F1 500 Tf 0 0 Td (INNER) Tj ET 0 0 m 100 100 l S",
    "b": b"600 0 0 0 600 700 d1 BT /T3 1 Tf (b) Tj ET 0 0 600 700 re f",
    "c": b"600 0 d0 q 1 0 0 1 10 10 cm BT /T3 1 Tf (abc) Tj ET Q",
}
# A glyph procedure with an overflowing ``cm``.
BAD_CM_PROC_PAGE = b"BT /T3 12 Tf 100 700 Td (a) Tj ET BT /F1 12 Tf 100 650 Td (After) Tj ET"
BAD_CM_PROC_PROCS = {"a": b"600 0 d0 " + _BAD_CM + b" 0 0 m 1 1 l S"}


def _strip(path: Path, *, sort: bool = False, stripper: PDFTextStripper | None = None) -> str:
    doc = PDDocument.load(str(path))
    try:
        stripper = stripper or PDFTextStripper()
        stripper.set_sort_by_position(sort)
        return stripper.get_text(doc)
    finally:
        doc.close()


class _ClassicStripper(PDFTextStripper):
    """Overrides a show hook, which turns off the fast show and raw paths."""

    def _emit(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return super()._emit(*args, **kwargs)


@pytest.fixture(params=["fast", "no_columnar", "classic"])
def make_stripper(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    if request.param == "no_columnar":
        monkeypatch.setattr(stripper_module, "_USE_COLUMNAR", False)
    if request.param == "classic":
        return _ClassicStripper
    return PDFTextStripper


@pytest.mark.parametrize("sort", [False, True])
def test_type3_glyph_procedures_are_not_run(
    tmp_path: Path, make_stripper: type, sort: bool
) -> None:
    path = build_type3_pdf(tmp_path / "t3.pdf", INNER_TEXT_PAGE, INNER_TEXT_PROCS)
    # PDFBox 3.0.8 ExtractText output (both sort modes).
    assert _strip(path, sort=sort, stripper=make_stripper()) == "abcab\nOuter line\nab c\n"


def test_bad_cm_in_type3_glyph_procedure_is_not_run(tmp_path: Path, make_stripper: type) -> None:
    path = build_type3_pdf(tmp_path / "t3.pdf", BAD_CM_PROC_PAGE, BAD_CM_PROC_PROCS)
    assert _strip(path, stripper=make_stripper()) == "a\nAfter\n"


def test_bad_cm_on_page_raises_os_error(tmp_path: Path, make_stripper: type) -> None:
    page = b"BT /F1 12 Tf 100 700 Td (Before) Tj ET " + _BAD_CM + (
        b" BT /F1 12 Tf 100 650 Td (After) Tj ET"
    )
    path = build_type3_pdf(tmp_path / "cm.pdf", page, {"a": b"600 0 d0"})
    with pytest.raises(OSError, match="illegal values") as info:
        _strip(path, stripper=make_stripper())
    assert isinstance(info.value.__cause__, ValueError)


def test_bad_cm_in_form_is_logged_by_do(
    tmp_path: Path, make_stripper: type, caplog: pytest.LogCaptureFixture
) -> None:
    page = (
        b"BT /F1 12 Tf 100 700 Td (Before) Tj ET /Fm1 Do "
        b"BT /F1 12 Tf 100 600 Td (After) Tj ET"
    )
    form = (
        b"BT /F1 12 Tf 100 680 Td (FormBefore) Tj ET "
        + _BAD_CM
        + b" BT /F1 12 Tf 100 660 Td (FormAfter) Tj ET"
    )
    path = build_type3_pdf(tmp_path / "cm.pdf", page, {"a": b"600 0 d0"}, form=form)
    # The glyphs the form showed before the failure stay; the rest of the
    # form is skipped and the page goes on (upstream 3.0 after PDFBOX-6255;
    # the 3.0.8 jar still throws the IllegalArgumentException).
    assert _strip(path, stripper=make_stripper()) == "Before\nFormBefore\nAfter\n"
    assert "illegal values" in caplog.text
