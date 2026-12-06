"""PDFBOX-6375: one ``PublicKeyRecipient`` per certificate."""

from __future__ import annotations

from pathlib import Path

import pytest

from pypdfbox.tools import encrypt as encrypt_tool


class _FakeDoc:
    def __init__(self) -> None:
        self.policy = None
        self.saved = None

    def is_encrypted(self) -> bool:
        return False

    def protect(self, policy) -> None:  # type: ignore[no-untyped-def]
        self.policy = policy

    def save(self, path) -> None:  # type: ignore[no-untyped-def]
        self.saved = path

    def close(self) -> None:
        pass


def test_each_certificate_gets_its_own_recipient(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _FakeDoc()
    monkeypatch.setattr(encrypt_tool.PDDocument, "load", lambda path, password=None: doc)
    certs = [object(), object()]
    monkeypatch.setattr(encrypt_tool, "_load_certificates", lambda files: certs)
    encrypt_tool.encrypt_pdf(
        tmp_path / "in.pdf",
        tmp_path / "out.pdf",
        cert_files=[tmp_path / "a.der", tmp_path / "b.der"],
    )
    recipients = doc.policy.get_recipients()
    assert len(recipients) == 2
    assert recipients[0] is not recipients[1]
    assert [r.get_x509() for r in recipients] == certs
    assert recipients[0].get_permission() is recipients[1].get_permission()
