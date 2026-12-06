"""Live PDFBox 3.0.8 differentials for Type 3 glyph procedures and a bad
``cm`` in ``PDFTextStripper`` (see ``test_text_stripper_type3_and_cm``).

Hand-written (not ported from upstream JUnit).
"""

from pathlib import Path

import pytest

from tests.oracle.harness import requires_oracle, run_probe_text
from tests.text.test_text_stripper_type3_and_cm import (
    _BAD_CM,
    BAD_CM_PROC_PAGE,
    BAD_CM_PROC_PROCS,
    INNER_TEXT_PAGE,
    INNER_TEXT_PROCS,
    _strip,
    build_type3_pdf,
)


def _java(probe_options: str, *paths: Path) -> list[str]:
    out = run_probe_text("StripperOptionsProbe", probe_options, *(str(p) for p in paths))
    texts = []
    for i in range(1, len(paths) + 1):
        start = out.index(f"<<<{i}\n") + len(f"<<<{i}\n")
        texts.append(out[start : out.index(f">>>{i}\n", start)])
    return texts


@requires_oracle
@pytest.mark.parametrize("sort", [False, True])
def test_type3_glyph_procedures_match_java(tmp_path: Path, sort: bool) -> None:
    paths = [
        build_type3_pdf(tmp_path / "inner.pdf", INNER_TEXT_PAGE, INNER_TEXT_PROCS),
        build_type3_pdf(tmp_path / "bad_cm.pdf", BAD_CM_PROC_PAGE, BAD_CM_PROC_PROCS),
    ]
    java = _java(f"sort={int(sort)}", *paths)
    for path, expected in zip(paths, java, strict=True):
        assert _strip(path, sort=sort) == expected, path.name


@requires_oracle
def test_bad_cm_on_page_fails_in_java_too(tmp_path: Path) -> None:
    page = b"BT /F1 12 Tf 100 700 Td (Before) Tj ET " + _BAD_CM
    path = build_type3_pdf(tmp_path / "cm.pdf", page, {"a": b"600 0 d0"})
    (java,) = _java("sort=0", path)
    # 3.0.8 lets the IllegalArgumentException escape; 3.0 after PDFBOX-6255
    # wraps it in an IOException. Either way the page fails.
    assert java.startswith("!!!java.lang.IllegalArgumentException")
    with pytest.raises(OSError):
        _strip(path)
