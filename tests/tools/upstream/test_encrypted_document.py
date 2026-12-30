"""How the command-line tools handle encrypted documents.

Ported from ``tools/src/test/java/org/apache/pdfbox/tools/EncryptedDocumentTest.java``.
"""
from collections.abc import Callable
from pathlib import Path

import pytest

from pypdfbox.pdmodel import PDDocument, PDPage
from pypdfbox.pdmodel.encryption import (
    AccessPermission,
    InvalidPasswordException,
    StandardProtectionPolicy,
)
from pypdfbox.pdmodel.fdf import FDFDocument
from pypdfbox.pdmodel.font import PDFontFactory
from pypdfbox.pdmodel.pd_page_content_stream import PDPageContentStream
from pypdfbox.text import PDFTextStripper
from pypdfbox.tools.decompress_objectstreams import DecompressObjectstreams
from pypdfbox.tools.decrypt_tool import Decrypt
from pypdfbox.tools.export_fdf import ExportFDF
from pypdfbox.tools.import_fdf import ImportFDF
from pypdfbox.tools.overlay_pdf import OverlayPDF
from pypdfbox.tools.pdf_merger import PDFMerger
from pypdfbox.tools.pdf_split import PDFSplit
from pypdfbox.tools.pdf_to_image import PDFToImage
from pypdfbox.tools.write_decoded_doc import WriteDecodedDoc

OWNER = "owner"
USER = "user"

CreateEncrypted = Callable[..., Path]


def _permission(**flags: bool) -> AccessPermission:
    ap = AccessPermission()
    for name, value in flags.items():
        getattr(ap, f"set_can_{name}")(value)
    return ap


@pytest.fixture
def create_encrypted(tmp_path: Path) -> CreateEncrypted:
    def _create(
        name: str, permission: AccessPermission, text: str | None = None
    ) -> Path:
        file = tmp_path / name
        with PDDocument() as doc:
            doc.add_page(PDPage())
            doc.add_page(PDPage())
            if text is not None:
                with PDPageContentStream(doc, doc.get_page(0)) as cs:
                    cs.begin_text()
                    cs.set_font(PDFontFactory.create_default_font(), 12)
                    cs.new_line_at_offset(100, 700)
                    cs.show_text(text)
                    cs.end_text()
            policy = StandardProtectionPolicy(OWNER, USER, permission)
            policy.set_encryption_key_length(256)
            doc.protect(policy)
            doc.save(file)
        return file

    return _create


def _assert_not_encrypted(file: Path) -> None:
    with PDDocument.load(file) as doc:
        assert not doc.is_encrypted()


def _assert_user_access(
    file: Path, password: str, expected: AccessPermission
) -> None:
    with PDDocument.load(file, password) as doc:
        assert doc.is_encrypted()
        ap = doc.get_current_access_permission()
        assert ap.is_read_only(), "opened with the owner password"
        assert ap.get_permission_bytes() == expected.get_permission_bytes()


def _assert_owner_access(file: Path, password: str) -> None:
    with PDDocument.load(file, password) as doc:
        assert doc.is_encrypted()
        assert not doc.get_current_access_permission().is_read_only()


def test_decrypt_needs_owner_password(
    tmp_path: Path, create_encrypted: CreateEncrypted
) -> None:
    # all permissions are granted, but that doesn't replace the owner password
    in_ = create_encrypted("all.pdf", AccessPermission())
    out = tmp_path / "out.pdf"
    assert Decrypt.main(["-i", str(in_), "-o", str(out), "-password", USER]) == 1
    assert not out.exists()

    assert Decrypt.main(["-i", str(in_), "-o", str(out), "-password", OWNER]) == 0
    _assert_not_encrypted(out)


def test_decode_and_decompress_need_owner_password(
    tmp_path: Path, create_encrypted: CreateEncrypted
) -> None:
    in_ = str(create_encrypted("all.pdf", AccessPermission()))
    out = tmp_path / "out.pdf"
    assert WriteDecodedDoc.main(["-password", USER, in_, str(out)]) == 4
    assert not out.exists()
    args = ["-i", in_, "-o", str(out), "-password"]
    assert DecompressObjectstreams.main([*args, USER]) == 1
    assert not out.exists()

    assert WriteDecodedDoc.main(["-password", OWNER, in_, str(out)]) == 0
    _assert_not_encrypted(out)
    assert DecompressObjectstreams.main([*args, OWNER]) == 0
    _assert_not_encrypted(out)


def test_split(
    tmp_path: Path,
    create_encrypted: CreateEncrypted,
    capsys: pytest.CaptureFixture[str],
) -> None:
    restricted = create_encrypted("restricted.pdf", _permission(assemble_document=False))
    assert PDFSplit.main(["-i", str(restricted), "-password", USER]) == 1
    assert not (tmp_path / "restricted-1.pdf").exists()

    no_extraction = _permission(extract_content=False)
    in_ = str(create_encrypted("in.pdf", no_extraction))

    # the user password keeps the encryption, with a random owner password
    assert PDFSplit.main(["-i", in_, "-password", USER]) == 0
    assert capsys.readouterr().err.count("random owner password") == 1
    part = tmp_path / "in-1.pdf"
    _assert_user_access(part, USER, no_extraction)
    with pytest.raises(InvalidPasswordException):
        PDDocument.load(part, OWNER)

    # the owner password is kept if given
    args = ["-i", in_, "-password", USER, "-ownerPassword"]
    assert PDFSplit.main([*args, OWNER]) == 0
    _assert_user_access(part, USER, no_extraction)
    _assert_owner_access(part, OWNER)

    # a wrong owner password is refused
    part.unlink()
    assert PDFSplit.main([*args, USER]) == 1
    assert not part.exists()


def test_merge(tmp_path: Path, create_encrypted: CreateEncrypted) -> None:
    in1 = str(create_encrypted("in1.pdf", _permission(extract_content=False)))
    in2 = str(create_encrypted("in2.pdf", _permission(modify=False)))
    out = tmp_path / "out.pdf"

    # the output only grants what both inputs grant
    args = ["-o", str(out), "-password", USER, "-i", in1, "-i"]
    assert PDFMerger.main([*args, in2]) == 0
    _assert_user_access(out, USER, _permission(extract_content=False, modify=False))
    with PDDocument.load(out, USER) as doc:
        assert doc.get_number_of_pages() == 4

    restricted = create_encrypted("restricted.pdf", _permission(assemble_document=False))
    out.unlink()
    assert PDFMerger.main([*args, str(restricted)]) == 1
    assert not out.exists()


def test_overlay(tmp_path: Path, create_encrypted: CreateEncrypted) -> None:
    restricted = create_encrypted("restricted.pdf", _permission(modify=False))
    overlay = str(create_encrypted("overlay.pdf", AccessPermission(), "Overlay text"))
    out = tmp_path / "out.pdf"
    args = ["-o", str(out), "-password", USER]
    assert OverlayPDF.main([*args, "-i", str(restricted), "-default", overlay]) == 1
    assert not out.exists()

    no_printing = _permission(print=False)
    in_ = str(create_encrypted("in.pdf", no_printing))
    assert OverlayPDF.main([*args, "-i", in_, "-default", overlay]) == 0
    _assert_user_access(out, USER, no_printing)
    with PDDocument.load(out, USER) as doc:
        assert "Overlay text" in PDFTextStripper().get_text(doc)

    restricted_overlay = create_encrypted(
        "restrictedOverlay.pdf", _permission(extract_content=False)
    )
    out.unlink()
    assert OverlayPDF.main([*args, "-i", in_, "-default", str(restricted_overlay)]) == 1
    assert not out.exists()


def test_form_data(tmp_path: Path, create_encrypted: CreateEncrypted) -> None:
    fdf = tmp_path / "data.fdf"
    with FDFDocument() as fdf_document:
        fdf_document.save(fdf)
    out = tmp_path / "out.pdf"
    args = ["--data", str(fdf), "-o", str(out), "-password", USER]

    restricted = create_encrypted("restricted.pdf", _permission(fill_in_form=False))
    assert ImportFDF.main([*args, "-i", str(restricted)]) == 1
    assert not out.exists()

    no_extraction = _permission(extract_content=False)
    in_ = str(create_encrypted("in.pdf", no_extraction))
    assert ImportFDF.main([*args, "-i", in_]) == 0
    _assert_user_access(out, USER, no_extraction)

    out_fdf = tmp_path / "out.fdf"
    assert ExportFDF.main(["-i", in_, "-o", str(out_fdf), "-password", USER]) == 1
    assert not out_fdf.exists()


def test_render(tmp_path: Path, create_encrypted: CreateEncrypted) -> None:
    in_ = create_encrypted("in.pdf", _permission(extract_content=False))
    assert PDFToImage.main(["-i", str(in_), "-password", USER]) == 1
    assert not (tmp_path / "in-1.jpg").exists()
