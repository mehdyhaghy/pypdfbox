"""CMS EnvelopedData reader for the ``/Recipients`` of the public-key handler.

``cryptography`` opens AES-128 and AES-256 envelopes itself. PDFBox writes RC2
envelopes and older producers Triple DES ones; this module reads those and
hands the ciphers to ``cryptography``. It also tells whom an envelope is
addressed to, for the error message when no recipient matches.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, NamedTuple

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.decrepit.ciphers.algorithms import RC2, TripleDES
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.asymmetric.padding import PKCS1v15
from cryptography.hazmat.primitives.ciphers import Cipher
from cryptography.hazmat.primitives.ciphers.algorithms import AES
from cryptography.hazmat.primitives.ciphers.modes import CBC
from cryptography.x509 import ExtensionNotFound, SubjectKeyIdentifier

from pypdfbox.pdmodel.interactive.digitalsignature.cms_helpers import _parse_der_tag

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
    from cryptography.x509 import Certificate

_INTEGER = 0x02
_OCTET_STRING = 0x04
_SEQUENCE = 0x30
_SET = 0x31
_CONTEXT_0 = 0x80
_CONTEXT_0_CONSTRUCTED = 0xA0

_OID_ENVELOPED_DATA = bytes.fromhex("2a864886f70d010703")
_OID_RSA_ENCRYPTION = bytes.fromhex("2a864886f70d010101")
_OID_RC2_CBC = bytes.fromhex("2a864886f70d0302")
_CBC_CIPHERS: dict[bytes, Callable[[bytes], RC2 | TripleDES | AES]] = {
    _OID_RC2_CBC: RC2,
    bytes.fromhex("2a864886f70d0307"): TripleDES,
    bytes.fromhex("608648016503040102"): AES,
    bytes.fromhex("608648016503040116"): AES,
    bytes.fromhex("60864801650304012a"): AES,
}
# RC2ParameterVersion of 128 effective key bits (RFC 2268, section 6).
_RC2_VERSION_128_BITS = 58


class _Recipient(NamedTuple):
    issuer: bytes | None
    serial_number: int | None
    subject_key_identifier: bytes | None
    key_algorithm: bytes
    encrypted_key: bytes


class _EnvelopedData(NamedTuple):
    recipients: list[_Recipient]
    cipher: bytes
    cipher_parameters: tuple[int, bytes]
    encrypted_content: bytes


def _elements(content: bytes) -> list[tuple[int, bytes, bytes]]:
    """Split DER ``content`` into ``(tag, content, whole element)`` items."""
    result = []
    offset = 0
    while offset < len(content):
        tag, length, start = _parse_der_tag(content, offset)
        end = start + length
        result.append((tag, content[start:end], content[offset:end]))
        offset = end
    return result


def _parse(blob: bytes) -> _EnvelopedData:
    """Parse a DER ``ContentInfo`` holding ``EnvelopedData`` (RFC 5652,
    section 6.1). Raises ``ValueError`` if it is anything else."""
    try:
        content_type, content = _elements(_elements(blob)[0][1])[:2]
        if content_type[1] != _OID_ENVELOPED_DATA:
            raise ValueError("not an EnvelopedData")
        fields = _elements(_elements(content[1])[0][1])
        index = next(i for i, field in enumerate(fields) if field[0] == _SET)
        recipients = [
            _parse_recipient(_elements(info))
            for tag, info, _ in _elements(fields[index][1])
            # Only key transport recipients, the others are tagged [1] to [4].
            if tag == _SEQUENCE
        ]
        _, algorithm, encrypted = _elements(fields[index + 1][1])[:3]
        cipher, parameters = _elements(algorithm[1])[:2]
        encrypted_content = (
            b"".join(part[1] for part in _elements(encrypted[1]))
            if encrypted[0] == _CONTEXT_0_CONSTRUCTED
            else encrypted[1]
        )
    except (IndexError, StopIteration) as exc:
        raise ValueError("malformed EnvelopedData") from exc
    return _EnvelopedData(recipients, cipher[1], parameters[:2], encrypted_content)


def _parse_recipient(fields: list[tuple[int, bytes, bytes]]) -> _Recipient:
    _, identifier, algorithm, encrypted_key = fields[:4]
    issuer = serial_number = subject_key_identifier = None
    if identifier[0] == _SEQUENCE:
        name, serial = _elements(identifier[1])[:2]
        issuer = name[2]
        serial_number = int.from_bytes(serial[1], "big", signed=True)
    elif identifier[0] == _CONTEXT_0:
        subject_key_identifier = identifier[1]
    return _Recipient(
        issuer,
        serial_number,
        subject_key_identifier,
        _elements(algorithm[1])[0][1],
        encrypted_key[1],
    )


def _matches(recipient: _Recipient, certificate: Certificate) -> bool:
    if recipient.issuer is not None:
        return (
            recipient.serial_number == certificate.serial_number
            and recipient.issuer == certificate.issuer.public_bytes()
        )
    try:
        extension = certificate.extensions.get_extension_for_class(SubjectKeyIdentifier)
    except ExtensionNotFound:
        return False
    return recipient.subject_key_identifier == extension.value.digest


def _initialization_vector(data: _EnvelopedData) -> bytes:
    tag, content = data.cipher_parameters
    if data.cipher != _OID_RC2_CBC:
        return content
    # RC2-CBC-Parameter ::= SEQUENCE { version INTEGER, iv OCTET STRING }
    fields = _elements(content) if tag == _SEQUENCE else []
    if [field[0] for field in fields] != [_INTEGER, _OCTET_STRING] or (
        int.from_bytes(fields[0][1], "big") != _RC2_VERSION_128_BITS
    ):
        raise UnsupportedAlgorithm("only RC2 with 128 effective key bits is supported")
    return fields[1][1]


def decrypt(
    blob: bytes, certificate: Certificate, private_key: RSAPrivateKey
) -> bytes | None:
    """Return the content of the envelope ``blob``, or ``None`` if it is not
    addressed to ``certificate``.

    Raises ``ValueError`` if the envelope is malformed or the key is wrong, and
    ``UnsupportedAlgorithm`` for a cipher that is not supported."""
    data = _parse(blob)
    recipient = next((r for r in data.recipients if _matches(r, certificate)), None)
    if recipient is None:
        return None
    algorithm = _CBC_CIPHERS.get(data.cipher)
    if algorithm is None or recipient.key_algorithm != _OID_RSA_ENCRYPTION:
        raise UnsupportedAlgorithm("unsupported cipher in the recipient envelope")
    iv = _initialization_vector(data)
    cipher = algorithm(private_key.decrypt(recipient.encrypted_key, PKCS1v15()))
    decryptor = Cipher(cipher, CBC(iv)).decryptor()
    padded = decryptor.update(data.encrypted_content) + decryptor.finalize()
    unpadder = padding.PKCS7(cipher.block_size).unpadder()
    return unpadder.update(padded) + unpadder.finalize()


def describe_recipients(blob: bytes, certificate: Certificate) -> list[str]:
    """Compare the recipients of ``blob`` with ``certificate``, one text per
    recipient, for the exception raised when none matches."""
    try:
        recipients = _parse(blob).recipients
    except ValueError as exc:
        return [str(exc)]
    return [
        f"serial-#: rid {r.serial_number:x} vs. cert {certificate.serial_number:x}"
        + (
            ""
            if r.issuer == certificate.issuer.public_bytes()
            else f" issuer: not '{certificate.issuer.rfc4514_string()}'"
        )
        if r.serial_number is not None
        else "subject key identifier"
        for r in recipients
    ]


__all__ = ["decrypt", "describe_recipients"]
