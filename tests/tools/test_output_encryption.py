"""Encryption of the output of the command-line tools (PDFBOX-6395).

The cases of upstream's EncryptedDocumentTest are in
``upstream/test_encrypted_document.py``.
"""
import io
from pathlib import Path

import pytest
from PIL import Image

from pypdfbox.cos import COSName, COSStream
from pypdfbox.pdmodel import PDDocument, PDPage
from pypdfbox.pdmodel.encryption import AccessPermission, StandardProtectionPolicy
from pypdfbox.pdmodel.font import PDFontFactory
from pypdfbox.pdmodel.graphics.image.lossless_factory import LosslessFactory
from pypdfbox.pdmodel.graphics.image.pd_image_x_object import PDImageXObject
from pypdfbox.pdmodel.interactive.form.pd_acro_form import PDAcroForm
from pypdfbox.pdmodel.interactive.form.pd_text_field import PDTextField
from pypdfbox.pdmodel.pd_page_content_stream import PDPageContentStream
from pypdfbox.text import PDFTextStripper
from pypdfbox.tools import cli
from pypdfbox.tools.output_encryption import OutputEncryption
from pypdfbox.tools.pdf_box import PDFBox

GREEN = (10, 200, 30)
NO_PRINT = AccessPermission()
NO_PRINT.set_can_print(False)


def _pdf(
    path: Path,
    text: str = "text",
    *,
    encrypt: bool = True,
    owner: str = "owner",
    user: str = "user",
    permission: AccessPermission = NO_PRINT,
    key_length: int = 256,
) -> Path:
    with PDDocument() as doc:
        page = PDPage()
        doc.add_page(page)
        with PDPageContentStream(doc, page) as cs:
            cs.begin_text()
            cs.set_font(PDFontFactory.create_default_font(), 12)
            cs.new_line_at_offset(100, 700)
            cs.show_text(text)
            cs.end_text()
            image = Image.new("RGB", (2, 2), GREEN)
            cs.draw_image(LosslessFactory.create_from_image(doc, image), 10, 10)
        form = PDAcroForm(doc)
        doc.get_document_catalog().set_acro_form(form)
        field = PDTextField(form)
        field.set_partial_name("name")
        form.set_fields([field])
        if encrypt:
            policy = StandardProtectionPolicy(owner, user, permission)
            policy.set_encryption_key_length(key_length)
            doc.protect(policy)
        doc.save(path)
    return path


def _open(path: Path, password: str = "") -> tuple[bool, bool, str]:
    """Return whether the file is encrypted, whether the password is the owner
    password, and its text."""
    with PDDocument.load(path, password) as doc:
        text = PDFTextStripper().get_text(doc)
        return doc.is_encrypted(), OutputEncryption.is_owner(doc), text


def _image_pixels(path: Path, password: str) -> list[tuple[int, int, int]]:
    """The first pixel of every image XObject in the file."""
    pixels = []
    with PDDocument.load(path, password) as doc:
        for obj in doc.get_document().get_objects():
            stream = obj.get_object()
            if isinstance(stream, COSStream) and stream.get_name("Subtype") == "Image":
                image = PDImageXObject(stream).get_image()
                pixels.append(image.convert("RGB").getpixel((0, 0)))
    return pixels


def test_owner_password_given_as_password(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The output has it as owner password and opens without password, with
    the permissions of the input."""
    src = _pdf(tmp_path / "in.pdf")
    out = tmp_path / "out.pdf"
    args = ["merge", "-i", str(src), "-o", str(out), "-password", "owner"]
    assert PDFBox.main(args) == 0
    assert "without user password" in capsys.readouterr().err
    assert _open(out)[:2] == (True, False)
    assert _open(out, "owner")[:2] == (True, True)
    with PDDocument.load(out) as doc:
        assert not doc.get_current_access_permission().can_print()
        assert doc.get_encryption().get_revision() == 6


def test_unencrypted_input_gives_unencrypted_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = _pdf(tmp_path / "in.pdf", encrypt=False)
    out = tmp_path / "out.pdf"
    assert PDFBox.main(["merge", "-i", str(src), "-o", str(out)]) == 0
    assert _open(out)[0] is False
    assert capsys.readouterr().err == ""


def test_merge_of_encrypted_and_plain_input_is_encrypted(tmp_path: Path) -> None:
    enc = _pdf(tmp_path / "enc.pdf", "secret", key_length=128)
    plain = _pdf(tmp_path / "plain.pdf", "public", encrypt=False)
    out = tmp_path / "out.pdf"
    args = ["merge", "-i", str(plain), "-i", str(enc), "-o", str(out), "-password", "user"]
    assert PDFBox.main(args) == 0
    encrypted, owner, text = _open(out, "user")
    assert (encrypted, owner) == (True, False)
    assert "secret" in text and "public" in text
    assert _image_pixels(out, "user") == [GREEN, GREEN]


def test_overlay_of_encrypted_file_encrypts_plain_input(tmp_path: Path) -> None:
    """The input has no security handler of its own here."""
    plain = _pdf(tmp_path / "plain.pdf", "public", encrypt=False)
    over = _pdf(tmp_path / "over.pdf", "secret")
    out = tmp_path / "out.pdf"
    args = ["overlay", "-i", str(plain), "-page", f"1={over}", "-o", str(out)]
    assert PDFBox.main([*args, "-password", "user", "-ownerPassword", "owner"]) == 0
    assert _open(out, "owner")[:2] == (True, True)
    encrypted, owner, text = _open(out, "user")
    assert (encrypted, owner) == (True, False)
    assert "secret" in text and "public" in text
    assert _image_pixels(out, "user") == [GREEN, GREEN]


@pytest.mark.parametrize("fmt", ["fdf", "xfdf"])
def test_import_and_export_in_place(tmp_path: Path, fmt: str) -> None:
    """The input is overwritten, and keeps its encryption and passwords."""
    src = _pdf(tmp_path / "in.pdf", "secret")
    data = tmp_path / f"data.{fmt}"
    auth = ["-password", "user"]
    assert PDFBox.main([f"export:{fmt}", "-i", str(src), "-o", str(data), *auth]) == 0
    raw = data.read_bytes()
    if fmt == "xfdf":
        data.write_bytes(
            b'<?xml version="1.0"?><xfdf xmlns="http://ns.adobe.com/xfdf/"><fields>'
            b'<field name="name"><value>new</value></field></fields></xfdf>'
        )
    else:
        assert b"/T" in raw
    args = [f"import:{fmt}", "-i", str(src), "--data", str(data), *auth]
    assert PDFBox.main([*args, "-ownerPassword", "wrong"]) == 4
    assert PDFBox.main([*args, "-ownerPassword", "user"]) == 1
    assert PDFBox.main([*args, "-ownerPassword", "owner"]) == 0
    assert _open(src, "owner")[:2] == (True, True)
    encrypted, owner, text = _open(src, "user")
    assert (encrypted, owner) == (True, False)
    assert "secret" in text
    if fmt == "xfdf":
        with PDDocument.load(src, "user") as doc:
            field = doc.get_document_catalog().get_acro_form().get_field("name")
            assert field.get_value_as_string() == "new"


@pytest.mark.parametrize("command", ["decrypt", "decompress"])
def test_remove_encryption_in_place(tmp_path: Path, command: str) -> None:
    src = _pdf(tmp_path / "in.pdf", "secret")
    before = src.read_bytes()
    assert PDFBox.main([command, "-i", str(src), "-password", "user"]) == 1
    assert src.read_bytes() == before
    assert PDFBox.main([command, "-i", str(src), "-password", "owner"]) == 0
    encrypted, _, text = _open(src)
    assert not encrypted
    assert "secret" in text


@pytest.mark.parametrize(
    "command",
    [
        ["merge", "-o", "{out}"],
        ["split"],
        ["overlay", "-o", "{out}"],
        ["render"],
        ["export:fdf", "-o", "{out}"],
        ["export:xfdf", "-o", "{out}"],
        ["decompress", "-o", "{out}"],
        ["decrypt", "-o", "{out}"],
    ],
    ids=lambda c: c[0],
)
def test_missing_password_is_an_error(tmp_path: Path, command: list[str]) -> None:
    """A document that can't be opened is never processed still encrypted."""
    src = _pdf(tmp_path / "in.pdf")
    out = tmp_path / "out.pdf"
    args = [a.format(out=out) for a in command]
    assert PDFBox.main([*args, "-i", str(src)]) == 4
    assert [p.name for p in tmp_path.iterdir()] == ["in.pdf"]


def test_unsigned_permission_value() -> None:
    """Some producers write /P as an unsigned number."""
    with PDDocument() as doc, PDDocument() as out:
        policy = StandardProtectionPolicy("owner", "", NO_PRINT)
        policy.set_encryption_key_length(128)
        doc.add_page(PDPage())
        doc.protect(policy)
        buffer = io.BytesIO()
        doc.save(buffer)
        with PDDocument.load(buffer.getvalue(), "") as source:
            encryption = source.get_encryption().get_cos_object()
            signed = encryption.get_int(COSName.P)
            encryption.set_long(COSName.P, signed + 2**32)
            output_encryption = OutputEncryption("", None)
            output_encryption.add_input(source)
            output_encryption.add_input(source)
            out.add_page(PDPage())
            output_encryption.apply(out, io.StringIO())
            result = io.BytesIO()
            out.save(result)
    with PDDocument.load(result.getvalue(), "") as doc:
        assert doc.get_encryption().get_permissions() == signed


# ---------- the ``pypdfbox`` command ----------


def test_cli_merge_and_split_keep_encryption(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = str(_pdf(tmp_path / "in.pdf", "secret"))
    out = tmp_path / "out.pdf"
    auth = ["-password", "user", "-ownerPassword", "owner"]
    assert cli.run_cli(["merge", "-i", src, "-i", src, "-o", str(out), *auth]) == 0
    assert _open(out, "owner")[:2] == (True, True)
    assert _open(out, "user")[:2] == (True, False)

    assert cli.run_cli(["split", "-i", str(out), "-password", "user"]) == 0
    captured = capsys.readouterr()
    assert captured.err.count("random owner password") == 1
    part = tmp_path / "out-2.pdf"
    assert captured.out.splitlines()[-1] == str(part)
    encrypted, owner, text = _open(part, "user")
    assert (encrypted, owner) == (True, False)
    assert "secret" in text
    assert _image_pixels(part, "user") == [GREEN]


def test_cli_checks_permissions_and_owner_password(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ap = AccessPermission()
    ap.set_can_assemble_document(False)
    src = str(_pdf(tmp_path / "in.pdf", permission=ap))
    out = tmp_path / "out.pdf"
    merge = ["merge", "-i", src, "-i", src, "-o", str(out), "-password", "user"]
    assert cli.run_cli(merge) == 1
    assert f"You do not have permission to merge {src}" in capsys.readouterr().out
    assert cli.run_cli([*merge, "-ownerPassword", "user"]) == 1
    assert "The owner password is not correct" in capsys.readouterr().out
    split = ["split", "-i", src, "-password", "user"]
    assert cli.run_cli(split) == 1
    assert "You do not have permission to split" in capsys.readouterr().out
    assert cli.run_cli([*split, "-ownerPassword", "user"]) == 1
    assert "The owner password is not correct" in capsys.readouterr().out

    # all other permissions are granted, but that isn't the owner password
    for command, code in (("decrypt", 1), ("writedecodedstream", 4)):
        args = [command, "-i", src, "-o", str(out), "-password", "user"]
        assert cli.run_cli(args) == code
    assert [p.name for p in tmp_path.iterdir()] == ["in.pdf"]
