"""Live differential: object numbering and xref listing of a save against
PDFBox 3.0.8 (compressed, uncompressed, repeated and incremental saves)."""

from pathlib import Path

import pytest

from pypdfbox.loader import Loader
from pypdfbox.pdfwriter.compress import CompressParameters
from pypdfbox.pdmodel import PDDocument, PDPage
from tests.oracle.harness import requires_oracle, run_probe_text

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_UNENCRYPTED = _FIXTURES / "pdfwriter" / "unencrypted.pdf"
_HYBRID = _FIXTURES / "pdfparser" / "hybrid_xrefstm.pdf"
_ACROFORM = _FIXTURES / "pdfwriter" / "acroform.pdf"


def _python_listing(path: Path | None, out: Path, mode: str) -> str:
    lines: list[str] = []
    params = (
        CompressParameters.NO_COMPRESSION
        if mode.endswith("_nocomp")
        else CompressParameters.DEFAULT_COMPRESSION
    )
    doc = PDDocument() if path is None else PDDocument.load(path)
    try:
        if mode in ("twice_comp", "new2_comp"):
            if mode == "new2_comp":
                doc.add_page(PDPage())
            doc.save(str(out) + ".1", params)
            lines.append(f"highest {doc.get_document().get_highest_xref_object_number()}")
        doc.add_page(PDPage())
        if mode == "inc":
            catalog = doc.get_document_catalog()
            catalog.get_pages().get_cos_object().set_needs_to_be_updated(True)
            catalog.get_cos_object().set_needs_to_be_updated(True)
            with open(out, "wb") as fh:
                doc.save_incremental(fh)
        else:
            doc.save(out, params)
        lines.append(f"highest {doc.get_document().get_highest_xref_object_number()}")
    finally:
        doc.close()
    saved = Loader.load_pdf(out)
    try:
        for key in sorted(saved.get_xref_table()):
            offset = saved.get_xref_table()[key]
            kind = f"c{-offset}" if offset < 0 else "n"
            lines.append(f"{key.object_number} {key.generation_number} {kind}")
        lines.append(f"size {saved.get_trailer().get_long('Size')}")
    finally:
        saved.close()
    return "\n".join(lines) + "\n"


@requires_oracle
@pytest.mark.parametrize(
    ("source", "mode"),
    [
        (_UNENCRYPTED, "full_comp"),
        (_HYBRID, "full_comp"),
        (_ACROFORM, "full_comp"),
        (_UNENCRYPTED, "twice_comp"),
        (_ACROFORM, "twice_comp"),
        (None, "full_comp"),
        (None, "new2_comp"),
        (None, "full_nocomp"),
        (_UNENCRYPTED, "inc"),
        (_HYBRID, "inc"),
    ],
    ids=[
        "unencrypted-full",
        "hybrid-full",
        "acroform-full",
        "unencrypted-twice",
        "acroform-twice",
        "new-full",
        "new-twice",
        "new-nocomp",
        "unencrypted-inc",
        "hybrid-inc",
    ],
)
def test_numbering_matches_pdfbox(
    source: Path | None, mode: str, tmp_path: Path
) -> None:
    java = run_probe_text(
        "XRefNumberingProbe",
        "-" if source is None else str(source),
        str(tmp_path / "java.pdf"),
        mode,
    )
    python = _python_listing(source, tmp_path / "py.pdf", mode)
    assert python == java
