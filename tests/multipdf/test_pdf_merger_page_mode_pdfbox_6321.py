"""PDFBOX-6321: /PageMode merge uses the effective (defaulted) page mode."""

import pytest

from pypdfbox import PDDocument, PDPage
from pypdfbox.cos import COSName, COSString
from pypdfbox.multipdf import PDFMergerUtility

_PAGE_MODE = COSName.get_pdf_name("PageMode")


def _doc(page_mode: object | None) -> PDDocument:
    doc = PDDocument()
    doc.add_page(PDPage())
    if page_mode is not None:
        doc.get_document_catalog().get_cos_object().set_item(_PAGE_MODE, page_mode)
    return doc


def _merged_mode(dest_mode: object | None, src_mode: object | None) -> object | None:
    dest = _doc(dest_mode)
    src = _doc(src_mode)
    PDFMergerUtility().append_document(dest, src)
    result = dest.get_document_catalog().get_cos_object().get_dictionary_object(
        _PAGE_MODE
    )
    src.close()
    dest.close()
    return result


_NAME = COSName.get_pdf_name


@pytest.mark.parametrize(
    ("dest_mode", "src_mode", "expected"),
    [
        (None, _NAME("UseOutlines"), _NAME("UseOutlines")),
        (_NAME("UseNone"), _NAME("UseOutlines"), _NAME("UseOutlines")),
        (_NAME("Bogus"), _NAME("UseThumbs"), _NAME("UseThumbs")),
        (_NAME("FullScreen"), _NAME("UseOutlines"), _NAME("FullScreen")),
        (None, _NAME("UseNone"), None),
        (None, _NAME("Bogus"), None),
        (None, None, None),
        (None, COSString("UseOC"), _NAME("UseOC")),
    ],
    ids=[
        "absent_dest",
        "explicit_usenone_dest",
        "invalid_dest",
        "dest_wins",
        "src_usenone",
        "src_invalid",
        "both_absent",
        "src_string",
    ],
)
def test_page_mode_merge(
    dest_mode: object | None, src_mode: object | None, expected: object | None
) -> None:
    assert _merged_mode(dest_mode, src_mode) == expected
