"""A /Perms (or a raw /UE, /OE) that is not a whole number of AES blocks raises.

Upstream ``validatePerms`` and ``computeEncryptedKeyRev56`` run
``AES/.../NoPadding`` ``doFinal`` over the whole value, which throws
``IllegalBlockSizeException`` (wrapped in ``IOException``) for a partial
block. ``PDEncryption.getPerms()`` returns the raw bytes, so a malformed
/Perms fails to open; ``getUserEncryptionKey()`` / ``getOwnerEncryptionKey()``
copy /UE and /OE to 32 bytes first, so those still open (or fail later).
pypdfbox 2.x padded or truncated all three; 3.0.0 raises ``OSError``.
"""

import io

import pytest

from pypdfbox import PDDocument
from pypdfbox.pdmodel import PDPage
from pypdfbox.pdmodel.encryption.access_permission import AccessPermission
from pypdfbox.pdmodel.encryption.invalid_password_exception import (
    InvalidPasswordException,
)
from pypdfbox.pdmodel.encryption.pd_encryption import PDEncryption
from pypdfbox.pdmodel.encryption.standard_protection_policy import (
    StandardProtectionPolicy,
)
from pypdfbox.pdmodel.encryption.standard_security_handler import (
    StandardDecryptionMaterial,
    StandardSecurityHandler,
)

_MESSAGE = "^javax.crypto.IllegalBlockSizeException: Input length not multiple of 16 bytes$"


def _loaded_encryption() -> tuple[PDEncryption, bytes]:
    doc = PDDocument()
    doc.add_page(PDPage())
    policy = StandardProtectionPolicy(
        owner_password="owner",
        user_password="user",
        permissions=AccessPermission(),
    )
    policy.set_encryption_key_length(256)
    doc.protect(policy)
    sink = io.BytesIO()
    doc.save(sink)
    doc.close()
    loaded = PDDocument.load(sink.getvalue(), "user")
    enc = loaded.get_encryption()
    assert enc is not None
    assert enc.get_revision() == 6
    doc_id = loaded.get_document().get_document_id().get(0).get_bytes()
    loaded.close()
    return enc, doc_id


def _prepare(enc: PDEncryption, doc_id: bytes, password: str) -> None:
    StandardSecurityHandler().prepare_for_decryption(
        enc, doc_id, StandardDecryptionMaterial(password)
    )


@pytest.mark.parametrize("password", ["user", "owner"])
@pytest.mark.parametrize(
    "perms_len", [1, 15, 17, 31], ids=["len1", "len15", "len17", "len31"]
)
def test_partial_block_perms_raises(password: str, perms_len: int) -> None:
    enc, doc_id = _loaded_encryption()
    perms = enc.get_perms()
    assert perms is not None
    enc.set_perms((perms * 2)[:perms_len])
    with pytest.raises(OSError, match=_MESSAGE) as info:
        _prepare(enc, doc_id, password)
    assert not isinstance(info.value, InvalidPasswordException)


@pytest.mark.parametrize("entry", ["ue", "oe"])
def test_overlong_ue_oe_copied_to_32_bytes(entry: str) -> None:
    # Upstream getUserEncryptionKey / getOwnerEncryptionKey use copyOf(32),
    # so trailing garbage is dropped and the document still opens.
    enc, doc_id = _loaded_encryption()
    raw = getattr(enc, f"get_{entry}")()
    getattr(enc, f"set_{entry}")(raw + b"\x00")
    getter = "get_owner_encryption_key" if entry == "oe" else "get_user_encryption_key"
    assert len(getattr(enc, getter)()) == 32
    _prepare(enc, doc_id, "owner" if entry == "oe" else "user")


@pytest.mark.parametrize("entry", ["ue", "oe"])
def test_raw_partial_block_key_raises(entry: str) -> None:
    # computeEncryptedKeyRev56 itself rejects a partial block.
    enc, doc_id = _loaded_encryption()
    o = enc.get_o()
    u = enc.get_u()
    oe = enc.get_oe()
    ue = enc.get_ue()
    is_owner = entry == "oe"
    password = b"owner" if is_owner else b"user"
    if is_owner:
        oe = oe + b"\x00"
    else:
        ue = ue + b"\x00"
    with pytest.raises(OSError, match=_MESSAGE):
        StandardSecurityHandler.compute_encrypted_key_rev56(
            password, is_owner, o, u, oe, ue, 6
        )


def test_whole_block_perms_still_open() -> None:
    enc, doc_id = _loaded_encryption()
    # A second /Perms block is ignored; the first block is validated.
    enc.set_perms(enc.get_perms() + b"\x00" * 16)
    _prepare(enc, doc_id, "user")
    _prepare(enc, doc_id, "owner")
