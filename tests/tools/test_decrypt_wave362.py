"""Wave 362 coverage for ``pypdfbox decrypt`` branches."""
from pathlib import Path

import pytest

from pypdfbox import Loader
from pypdfbox.cos import COSStream
from pypdfbox.pdmodel import PDDocument, PDPage
from pypdfbox.pdmodel.encryption import InvalidPasswordException
from pypdfbox.pdmodel.encryption.access_permission import AccessPermission
from pypdfbox.pdmodel.encryption.standard_protection_policy import (
    StandardProtectionPolicy,
)
from pypdfbox.tools import cli, decrypt


def _build_encrypted_pdf(
    path: Path,
    *,
    owner_password: str = "owner",
    user_password: str = "user",
) -> Path:
    doc = PDDocument()
    try:
        page = PDPage()
        doc.add_page(page)
        stream = COSStream()
        with stream.create_raw_output_stream() as out:
            out.write(b"BT /F1 12 Tf 50 700 Td (wave362 decrypt) Tj ET")
        page.set_contents(stream)
        doc.protect(
            StandardProtectionPolicy(
                owner_password=owner_password,
                user_password=user_password,
                permissions=AccessPermission(),
            )
        )
        doc.save(path)
    finally:
        doc.close()
    return path


def test_wave362_in_place_decrypt_success_replaces_source(tmp_path: Path) -> None:
    src = _build_encrypted_pdf(tmp_path / "encrypted.pdf")

    rc = cli.run_cli(["decrypt", "-i", str(src), "-password", "owner"])

    assert rc == 0
    with PDDocument.load(src) as reloaded:
        assert reloaded.is_encrypted() is False
        assert reloaded.get_number_of_pages() == 1


def test_wave362_in_place_helper_io_error_removes_temp(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = _build_encrypted_pdf(tmp_path / "encrypted.pdf")
    original = src.read_bytes()

    def fail_decrypt_pdf(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(decrypt, "decrypt_pdf", fail_decrypt_pdf)

    rc = cli.run_cli(["decrypt", "-i", str(src), "-password", "owner"])

    assert rc == 4
    assert "disk full" in capsys.readouterr().out
    assert src.read_bytes() == original
    assert list(tmp_path.glob(".encrypted.pdf.*.tmp")) == []


def test_wave362_non_in_place_helper_password_error_after_probe(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = _build_encrypted_pdf(tmp_path / "encrypted.pdf")
    out = tmp_path / "out.pdf"

    def fail_decrypt_pdf(*_args: object, **_kwargs: object) -> None:
        raise InvalidPasswordException("late password failure")

    monkeypatch.setattr(decrypt, "decrypt_pdf", fail_decrypt_pdf)

    rc = cli.run_cli(["decrypt", "-i", str(src), "-o", str(out), "-password", "owner"])

    assert rc == 1
    assert "late password failure" in capsys.readouterr().out
    assert not out.exists()


def test_wave362_non_in_place_helper_io_error_after_probe(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = _build_encrypted_pdf(tmp_path / "encrypted.pdf")
    out = tmp_path / "out.pdf"

    def fail_decrypt_pdf(*_args: object, **_kwargs: object) -> None:
        raise OSError("permission denied")

    monkeypatch.setattr(decrypt, "decrypt_pdf", fail_decrypt_pdf)

    rc = cli.run_cli(["decrypt", "-i", str(src), "-o", str(out), "-password", "owner"])

    assert rc == 4
    assert "permission denied" in capsys.readouterr().out
    assert not out.exists()


def test_wave362_in_place_decrypt_removes_encrypt_entry(tmp_path: Path) -> None:
    src = _build_encrypted_pdf(tmp_path / "encrypted.pdf")

    # Close the probe document before running the in-place decrypt. On
    # Windows, an open PDDocument keeps a handle on the underlying file
    # and the decrypt tool cannot atomically overwrite it (rc=4 instead
    # of 0). POSIX platforms tolerate the unclosed handle, but the
    # explicit close pattern is portable.
    with pytest.warns(DeprecationWarning, match="pypdfbox 3.0"):
        probe = Loader.load_pdf(src)
    try:
        assert probe.is_encrypted() is True
    finally:
        probe.close()
    assert cli.run_cli(["decrypt", "-i", str(src), "-password", "owner"]) == 0

    reloaded = Loader.load_pdf(src)
    try:
        assert reloaded.is_encrypted() is False
    finally:
        reloaded.close()
