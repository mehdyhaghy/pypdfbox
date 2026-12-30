"""Decryption material for the public-key security handler.

Mirrors ``org.apache.pdfbox.pdmodel.encryption.PublicKeyDecryptionMaterial``.

The upstream version is keystore-driven (``java.security.KeyStore`` plus an
alias). Python has no direct KeyStore equivalent in stdlib, so this lite port
accepts already-loaded ``cryptography`` objects, or raw bytes (PEM/DER) that
we'll decode lazily via ``cryptography.hazmat.primitives.serialization``.
:meth:`PublicKeyDecryptionMaterial.from_key_store` reads a PKCS#12 key store.
"""

import os
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization.pkcs12 import load_pkcs12
from cryptography.x509 import Certificate, load_der_x509_certificate, load_pem_x509_certificate

from .decryption_material import DecryptionMaterial

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.types import PrivateKeyTypes

    PrivateKeyLike = PrivateKeyTypes | bytes | bytearray
    CertificateLike = Certificate | bytes | bytearray


class PublicKeyDecryptionMaterial(DecryptionMaterial):
    """Lite port — holds a recipient certificate + matching private key.

    ``private_key`` may be supplied as a ready ``cryptography`` private-key
    object or as raw PEM/DER bytes; ``get_private_key`` lazily decodes the
    latter using ``password`` when needed.
    """

    def __init__(
        self,
        certificate: CertificateLike | None = None,
        private_key: PrivateKeyLike | None = None,
        password: bytes | None = None,
        alias: str | None = None,
    ) -> None:
        self._certificate: Certificate | None = None
        self._private_key_raw: PrivateKeyLike | None = None
        self._password: bytes | None = password
        # Mirrors the ``alias`` slot in upstream's keystore-based ctor —
        # held for parity with PDFBox callers that pass it through; we
        # don't index a Java KeyStore so it's purely descriptive.
        self._alias: str | None = alias
        if certificate is not None:
            self.set_certificate(certificate)
        if private_key is not None:
            self.set_private_key(private_key)

    @classmethod
    def from_key_store(
        cls,
        key_store: BinaryIO | bytes | bytearray | str | os.PathLike[str],
        alias: str | None = None,
        password: str | bytes | None = "",
    ) -> PublicKeyDecryptionMaterial:
        """Read the certificate and private key of a PKCS#12 key store, given
        as a binary stream (closed afterwards, as upstream), bytes or a path.

        Mirrors upstream's ``PublicKeyDecryptionMaterial(KeyStore, alias,
        password)``: ``alias`` is ignored if the key store has one entry only.
        Raises ``OSError`` if the key store can't be read."""
        if isinstance(key_store, (bytes, bytearray)):
            data = bytes(key_store)
        elif isinstance(key_store, (str, os.PathLike)):
            data = Path(key_store).read_bytes()
        else:
            with key_store:
                data = key_store.read()
        if password is None:
            password = b""
        elif isinstance(password, str):
            password = password.encode("utf-8")
        try:
            store = load_pkcs12(data, password)
        except ValueError as exc:
            raise OSError(f"The key store can't be read: {exc}") from exc
        if store.cert is None or store.key is None:
            raise OSError("The key store has no entry with a private key")
        if alias is not None:
            # Only one private key is returned; make sure that the alias
            # doesn't name another entry. Aliases are not case-sensitive.
            wanted = alias.encode("utf-8").lower()
            names = [(c.friendly_name or b"").lower() for c in store.additional_certs]
            if wanted in names and (store.cert.friendly_name or b"").lower() != wanted:
                raise OSError(f"The key store has no private key for the alias {alias!r}")
        return cls(store.cert.certificate, store.key, password, alias)

    # ---------- certificate ----------

    def get_certificate(self) -> Certificate | None:
        return self._certificate

    def set_certificate(self, cert: CertificateLike) -> None:
        if isinstance(cert, Certificate):
            self._certificate = cert
            return
        if isinstance(cert, (bytes, bytearray)):
            data = bytes(cert)
            # Sniff PEM vs DER — PEM begins with "-----".
            if data.lstrip().startswith(b"-----"):
                self._certificate = load_pem_x509_certificate(data)
            else:
                self._certificate = load_der_x509_certificate(data)
            return
        raise TypeError(
            f"unsupported certificate type {type(cert).__name__}; "
            "expected Certificate or bytes (PEM/DER)"
        )

    # ---------- private key ----------

    def get_private_key(self) -> object | None:
        """Return the loaded private key, decoding lazily if necessary."""
        if self._private_key_raw is None:
            return None
        # Already a cryptography key object — no decoding required.
        if not isinstance(self._private_key_raw, (bytes, bytearray)):
            return self._private_key_raw
        data = bytes(self._private_key_raw)
        if data.lstrip().startswith(b"-----"):
            return serialization.load_pem_private_key(data, password=self._password)
        return serialization.load_der_private_key(data, password=self._password)

    def set_private_key(self, key: PrivateKeyLike) -> None:
        self._private_key_raw = bytes(key) if isinstance(key, (bytes, bytearray)) else key

    # ---------- password ----------

    def get_password(self) -> bytes | None:
        return self._password

    def set_password(self, password: bytes | None) -> None:
        self._password = password

    # ---------- alias (keystore parity) ----------

    def get_alias(self) -> str | None:
        """Return the keystore alias supplied at construction time.

        Mirrors the third argument of upstream's
        ``PublicKeyDecryptionMaterial(KeyStore, alias, password)`` ctor.
        Optional — ``None`` means "no specific alias" (upstream allowed
        ``null`` when the keystore held a single entry).
        """
        return self._alias

    def set_alias(self, alias: str | None) -> None:
        self._alias = alias


__all__ = ["PublicKeyDecryptionMaterial"]
