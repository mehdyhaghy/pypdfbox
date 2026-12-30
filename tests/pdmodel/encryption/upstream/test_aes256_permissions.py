"""Ported from ``org.apache.pdfbox.encryption.TestAES256Permissions``.

The access permissions of documents encrypted with AES-256 are verified with
the encrypted ``/Perms`` entry.
"""

import io

import pytest

from pypdfbox.cos import COSArray, COSDictionary, COSName, COSString
from pypdfbox.pdmodel.encryption.access_permission import AccessPermission
from pypdfbox.pdmodel.encryption.pd_encryption import PDEncryption
from pypdfbox.pdmodel.encryption.standard_protection_policy import StandardProtectionPolicy
from pypdfbox.pdmodel.encryption.standard_security_handler import (
    StandardDecryptionMaterial,
    StandardSecurityHandler,
)
from pypdfbox.pdmodel.pd_document import PDDocument
from pypdfbox.pdmodel.pd_page import PDPage

OWNER_PASSWORD = "owner"
USER_PASSWORD = "user"
_P = COSName.get_pdf_name("P")
_PERMS = COSName.get_pdf_name("Perms")


@pytest.fixture(scope="module")
def encrypted_pdf() -> bytes:
    with PDDocument() as doc:
        doc.add_page(PDPage())
        permission = AccessPermission()
        permission.set_can_print(False)
        permission.set_can_modify(False)
        policy = StandardProtectionPolicy(OWNER_PASSWORD, USER_PASSWORD, permission)
        policy.set_encryption_key_length(256)
        doc.protect(policy)
        out = io.BytesIO()
        doc.save(out)
        return out.getvalue()


@pytest.fixture
def encryption_dictionary(encrypted_pdf: bytes) -> tuple[COSDictionary, COSArray | None]:
    with PDDocument.load(encrypted_pdf, OWNER_PASSWORD) as doc:
        encryption = doc.get_encryption()
        assert encryption is not None
        assert encryption.get_revision() == 6
        dictionary = COSDictionary()
        dictionary.add_all(encryption.get_cos_object())
        return dictionary, doc.get_document().get_document_id()


def _permission(
    data: tuple[COSDictionary, COSArray | None], password: str
) -> AccessPermission:
    handler = StandardSecurityHandler()
    handler.prepare_for_decryption(
        PDEncryption(data[0]), data[1], StandardDecryptionMaterial(password)
    )
    permission = handler.get_current_access_permission()
    assert permission is not None
    return permission


def _assert_restricted_permission(permission: AccessPermission | None) -> None:
    assert permission is not None
    assert not permission.is_owner_permission()
    assert not permission.can_print()
    assert not permission.can_modify()
    assert permission.can_extract_content()
    assert permission.can_fill_in_form()


def _assert_no_permission(permission: AccessPermission) -> None:
    assert permission.is_read_only()
    assert not permission.can_print()
    assert not permission.can_modify()
    assert not permission.can_extract_content()
    assert not permission.can_modify_annotations()
    assert not permission.can_fill_in_form()
    assert not permission.can_extract_for_accessibility()
    assert not permission.can_assemble_document()
    assert not permission.can_print_faithful()


def test_permissions_of_unchanged_document(encrypted_pdf, encryption_dictionary) -> None:
    with PDDocument.load(encrypted_pdf, USER_PASSWORD) as doc:
        _assert_restricted_permission(doc.get_current_access_permission())
    with PDDocument.load(encrypted_pdf, OWNER_PASSWORD) as doc:
        assert doc.get_current_access_permission().is_owner_permission()
    _assert_restricted_permission(_permission(encryption_dictionary, USER_PASSWORD))


def test_permissions_verified_with_perms(encryption_dictionary) -> None:
    encryption_dictionary[0].set_int(_P, -1)
    _assert_restricted_permission(_permission(encryption_dictionary, USER_PASSWORD))
    assert _permission(encryption_dictionary, OWNER_PASSWORD).is_owner_permission()


def test_invalid_perms(encryption_dictionary) -> None:
    dictionary = encryption_dictionary[0]
    dictionary.set_item(_PERMS, COSString(bytes(16)))
    _assert_no_permission(_permission(encryption_dictionary, USER_PASSWORD))
    assert _permission(encryption_dictionary, OWNER_PASSWORD).is_owner_permission()

    dictionary.set_int(_P, -1)
    _assert_no_permission(_permission(encryption_dictionary, USER_PASSWORD))


def test_missing_perms(encryption_dictionary) -> None:
    encryption_dictionary[0].remove_item(_PERMS)
    _assert_no_permission(_permission(encryption_dictionary, USER_PASSWORD))
    assert _permission(encryption_dictionary, OWNER_PASSWORD).is_owner_permission()
