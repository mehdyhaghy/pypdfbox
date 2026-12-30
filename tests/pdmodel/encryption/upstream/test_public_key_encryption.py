"""Ported from upstream ``TestPublicKeyEncryption`` (PDFBox 3.0 branch).

The JCE policy file check of ``init()`` has no Python counterpart.
"""

import io
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography.x509 import load_der_x509_certificate

from pypdfbox.pdmodel import PDDocument
from pypdfbox.pdmodel.encryption.access_permission import AccessPermission
from pypdfbox.pdmodel.encryption.public_key_protection_policy import (
    PublicKeyProtectionPolicy,
)
from pypdfbox.pdmodel.encryption.public_key_recipient import PublicKeyRecipient
from pypdfbox.pdmodel.encryption.public_key_security_handler import (
    PublicKeySecurityHandler,
)
from pypdfbox.text import PDFTextStripper

_FIXTURES = Path(__file__).parents[3] / "fixtures" / "pdmodel" / "encryption"


@pytest.fixture(params=[40, 128, 256])
def key_length(request: pytest.FixtureRequest) -> int:
    return request.param


@pytest.fixture
def document() -> Iterator[PDDocument]:
    with PDDocument.load(_FIXTURES / "test.pdf") as doc:
        doc.set_version(1.7)
        yield doc


def _permission(can_print: bool) -> AccessPermission:
    permission = AccessPermission()
    permission.set_can_assemble_document(False)
    permission.set_can_extract_content(False)
    permission.set_can_extract_for_accessibility(True)
    permission.set_can_fill_in_form(False)
    permission.set_can_modify(False)
    permission.set_can_modify_annotations(False)
    permission.set_can_print(can_print)
    permission.set_can_print_faithful(False)
    return permission


def _recipient(certificate: str, permission: AccessPermission) -> PublicKeyRecipient:
    recipient = PublicKeyRecipient()
    recipient.set_permission(permission)
    recipient.set_x509(load_der_x509_certificate((_FIXTURES / certificate).read_bytes()))
    return recipient


def _protect_and_save(
    document: PDDocument, key_length: int, *recipients: PublicKeyRecipient
) -> bytes:
    policy = PublicKeyProtectionPolicy()
    for recipient in recipients:
        policy.add_recipient(recipient)
    policy.set_encryption_key_length(key_length)
    document.protect(policy)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _assert_reloads(data: bytes, name: str, can_print: bool) -> None:
    key_store = (_FIXTURES / f"{name}.pfx").open("rb")
    with PDDocument.load(data, name, key_store=key_store) as doc:
        assert key_store.closed
        assert doc.is_encrypted()
        assert PDFTextStripper().get_text(doc).strip() == "Test"
        permission = doc.get_current_access_permission()
        assert not permission.can_assemble_document()
        assert not permission.can_extract_content()
        assert permission.can_extract_for_accessibility()
        assert not permission.can_fill_in_form()
        assert not permission.can_modify()
        assert not permission.can_modify_annotations()
        assert permission.can_print() is can_print
        assert not permission.can_print_faithful()


def test_protection_error(document: PDDocument, key_length: int) -> None:
    data = _protect_and_save(
        document, key_length, _recipient("test1.der", _permission(False))
    )
    with pytest.raises(OSError, match=r"serial-#: rid 2 vs\. cert 3"):
        PDDocument.load(data, "test2", key_store=_FIXTURES / "test2.pfx")


def test_protection(document: PDDocument, key_length: int) -> None:
    data = _protect_and_save(
        document, key_length, _recipient("test1.der", _permission(False))
    )
    _assert_reloads(data, "test1", can_print=False)


def test_multiple_recipients(document: PDDocument, key_length: int) -> None:
    data = _protect_and_save(
        document,
        key_length,
        _recipient("test1.der", _permission(False)),
        _recipient("test2.der", _permission(True)),
    )
    _assert_reloads(data, "test1", can_print=False)
    _assert_reloads(data, "test2", can_print=True)


@pytest.mark.parametrize(
    ("name", "key_store", "password", "alias", "key_length", "text"),
    [
        (
            f"AESkeylength{bits}.pdf",
            "PDFBOX-4421-keystore.pfx",
            "w!z%C*F-JaNdRgUk",
            "testnutzer",
            bits,
            f"Key length: {bits}",
        )
        for bits in (128, 256)
    ]
    + [
        (
            f"AES{bits}ExposedMeta.pdf",
            "PDFBOX-5249.p12",
            "",
            "test",
            bits,
            text,
        )
        for bits, text in (
            (128, "AES key length: 128\nwith exposed Metadata"),
            (256, "AES key length: 256 \nwith exposed Metadata"),
        )
    ],
    ids=["aes128", "aes256", "aes128_exposed_metadata", "aes256_exposed_metadata"],
)
def test_read_pubkey_encrypted(
    name: str, key_store: str, password: str, alias: str, key_length: int, text: str
) -> None:
    """PDFBOX-4421 and PDFBOX-5249: files that were not encrypted by PDFBox."""
    with PDDocument.load(
        _FIXTURES / name, password, key_store=_FIXTURES / key_store, alias=alias
    ) as doc:
        handler = doc.get_encryption().get_security_handler()
        assert isinstance(handler, PublicKeySecurityHandler)
        assert handler.get_key_length() == key_length
        stripper = PDFTextStripper()
        stripper.set_line_separator("\n")
        assert stripper.get_text(doc).strip() == text
