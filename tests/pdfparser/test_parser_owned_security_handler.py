"""One security handler, owned by the parser and handed to the document.

Upstream ``COSParser.prepareDecryption`` derives the file key once and
``PDFParser.parse`` hands its ``PDEncryption`` to the ``PDDocument``, so
``getEncryption().getSecurityHandler()`` is the parser's instance. With an
explicit password, ``Loader.load_pdf`` must not derive the key a second time.
"""

import io
import warnings

import pytest

from pypdfbox import Loader, PDDocument
from pypdfbox.io import RandomAccessReadBuffer
from pypdfbox.pdfparser.pdf_parser import PDFParser
from pypdfbox.pdfwriter.compress.compress_parameters import CompressParameters
from pypdfbox.pdmodel import PDPage
from pypdfbox.pdmodel.encryption import standard_security_handler as ssh
from pypdfbox.pdmodel.encryption.access_permission import AccessPermission
from pypdfbox.pdmodel.encryption.standard_protection_policy import (
    StandardProtectionPolicy,
)

# (key length, prefer AES) per revision: RC4-40 r2, RC4-128 r3, AES-128 r4
# (/CF crypt filter, resolved once the xref is known), AES-256 r6.
VARIANTS = [(40, False), (128, False), (128, True), (256, True)]
IDS = ["rc4_40", "rc4_128", "aes_128", "aes_256"]


def _encrypted(key_length: int, aes: bool, compress: bool, user: str = "user") -> bytes:
    document = PDDocument()
    document.add_page(PDPage())
    document.get_document_information().set_title("Secret title")
    policy = StandardProtectionPolicy("owner", user, AccessPermission())
    policy.set_encryption_key_length(key_length)
    policy.set_prefer_aes(aes)
    document.protect(policy)
    out = io.BytesIO()
    document.save(
        out,
        CompressParameters.DEFAULT_COMPRESSION
        if compress
        else CompressParameters.NO_COMPRESSION,
    )
    document.close()
    return out.getvalue()


@pytest.fixture
def derivations(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    original = ssh.StandardSecurityHandler.prepare_for_decryption

    def counting(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(id(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ssh.StandardSecurityHandler, "prepare_for_decryption", counting)
    return calls


@pytest.mark.parametrize("compress", [False, True], ids=["table", "xref_stream"])
@pytest.mark.parametrize("password", ["owner", "user"])
@pytest.mark.parametrize(("key_length", "aes"), VARIANTS, ids=IDS)
def test_loader_derives_key_once(
    derivations: list[int], key_length: int, aes: bool, compress: bool, password: str
) -> None:
    data = _encrypted(key_length, aes, compress)
    derivations.clear()
    document = PDDocument(Loader.load_pdf(data, password))
    try:
        assert len(derivations) == 1
        handler = document._security_handler
        assert id(handler) == derivations[0]
        assert document.get_encryption().get_security_handler() is handler
        assert document.get_document_information().get_title() == "Secret title"
    finally:
        document.close()


@pytest.mark.parametrize(("key_length", "aes"), VARIANTS, ids=IDS)
def test_parser_handler_is_document_handler(key_length: int, aes: bool) -> None:
    data = _encrypted(key_length, aes, compress=True)
    parser = PDFParser(RandomAccessReadBuffer(data))
    parser.set_password("user")
    cos_document = parser.parse()
    try:
        encryption = parser.get_encryption()
        assert encryption is not None
        # The parser's PDEncryption wraps the document's own /Encrypt dict.
        assert encryption.get_cos_object() is cos_document.get_encryption_dictionary()
        assert encryption.get_security_handler() is parser.get_security_handler()
        document = PDDocument(cos_document)
        document._owns_document = False
        document._decrypt("user", encryption)
        assert document._security_handler is parser.get_security_handler()
        assert document.get_encryption() is encryption
        assert document.get_document_information().get_title() == "Secret title"
    finally:
        cos_document.close()


@pytest.mark.parametrize(("key_length", "aes"), VARIANTS, ids=IDS)
def test_shared_handler_matches_separately_derived_handler(
    key_length: int, aes: bool
) -> None:
    """The handed-over handler decrypts exactly like a fresh ``decrypt``."""
    data = _encrypted(key_length, aes, compress=False)
    shared = PDDocument(Loader.load_pdf(data, "user"))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        separate = PDDocument(Loader.load_pdf(data))
    try:
        separate.decrypt("user")
        a = shared._security_handler
        b = separate._security_handler
        assert a.get_encryption_key() == b.get_encryption_key()
        assert a.is_aes() == b.is_aes()
        assert (
            a.get_current_access_permission().get_permission_bytes()
            == b.get_current_access_permission().get_permission_bytes()
        )
        assert (
            shared.get_document_information().get_title()
            == separate.get_document_information().get_title()
            == "Secret title"
        )
    finally:
        shared.close()
        separate.close()


def test_no_password_derives_once_in_document(derivations: list[int]) -> None:
    data = _encrypted(128, True, compress=False, user="")
    derivations.clear()
    document = PDDocument(Loader.load_pdf(data))
    try:
        assert len(derivations) == 1
        assert document.get_document_information().get_title() == "Secret title"
    finally:
        document.close()


def test_wrong_password_still_rejected() -> None:
    data = _encrypted(256, True, compress=True)
    with pytest.raises(ssh.InvalidPasswordException):
        Loader.load_pdf(data, "wrong")


def test_explicit_decrypt_with_other_password_derives_again(
    derivations: list[int],
) -> None:
    """A later public ``decrypt`` call is not tied to the parser's handler."""
    data = _encrypted(128, False, compress=False)
    document = PDDocument(Loader.load_pdf(data, "user"))
    try:
        derivations.clear()
        document.decrypt("owner")
        assert len(derivations) == 1
        assert document.get_document_information().get_title() == "Secret title"
    finally:
        document.close()


# ---------- full trailer rebuild (PDFBOX-6396) ----------


@pytest.mark.parametrize("compress", [False, True], ids=["table", "xref_stream"])
def test_rebuilt_document_opens_with_blank_user_password(compress: bool) -> None:
    data = _encrypted(256, True, compress, user="").replace(b"startxref", b"startxxef")
    with PDDocument(Loader.load_pdf(data)) as document:
        assert document.is_encrypted()
        assert document.get_number_of_pages() == 1
        assert document.get_document_information().get_title() == "Secret title"


@pytest.mark.parametrize("compress", [False, True], ids=["table", "xref_stream"])
def test_rebuilt_document_rejects_wrong_password(compress: bool) -> None:
    data = _encrypted(256, True, compress).replace(b"startxref", b"startxxef")
    with pytest.raises(ssh.InvalidPasswordException):
        Loader.load_pdf(data, "wrong")


def test_rebuilt_document_without_password() -> None:
    # The pages are in an encrypted object stream, so nothing can be read.
    data = _encrypted(256, True, True).replace(b"startxref", b"startxxef")
    with pytest.raises(ssh.InvalidPasswordException):
        Loader.load_pdf(data)


@pytest.mark.parametrize("compress", [False, True], ids=["table", "xref_stream"])
def test_rebuilt_document_is_not_decrypted_twice(compress: bool) -> None:
    data = _encrypted(128, False, compress).replace(b"startxref", b"startxxef")
    parser = PDFParser(RandomAccessReadBuffer(data))
    parser.set_password("user")
    with PDDocument(parser.parse()) as document:
        document.decrypt("user")
        assert document.get_document_information().get_title() == "Secret title"
