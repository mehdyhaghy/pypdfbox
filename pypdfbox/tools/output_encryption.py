"""``OutputEncryption`` class port: the encryption of a PDF written by a tool.

Upstream Java reference:
    pdfbox/tools/src/main/java/org/apache/pdfbox/tools/OutputEncryption.java
"""
import secrets
from typing import TYPE_CHECKING, TextIO

from pypdfbox.cos import COSStream
from pypdfbox.pdmodel.encryption import (
    AccessPermission,
    StandardProtectionPolicy,
    StandardSecurityHandler,
)

if TYPE_CHECKING:
    from pypdfbox.pdmodel.pd_document import PDDocument


class OutputEncryption:
    """If an input is encrypted, the output is encrypted as well, with the
    permissions which all encrypted inputs grant.

    - If the owner password was given with ``-ownerPassword``, the output gets
      it as owner password, and the password given with ``-password`` as user
      password.
    - If the inputs were opened with the owner password given with
      ``-password``, the output gets it as owner password, without user
      password.
    - Otherwise the output gets the user password and a random owner password.

    Checking whether the tool may process the inputs at all is up to the tool.
    """

    def __init__(self, password: str | None, owner_password: str | None) -> None:
        self._password = "" if password is None else password
        self._owner_password = owner_password
        self._permission: AccessPermission | None = None
        self._opened_as_owner = True
        self._note_written = False

    @staticmethod
    def is_owner(document: PDDocument) -> bool:
        """Tell whether the document isn't encrypted or was opened with the
        owner password."""
        if not document.is_encrypted():
            return True
        ap = document.get_current_access_permission()
        security_handler = document.get_encryption().get_security_handler()
        if isinstance(security_handler, StandardSecurityHandler):
            # the permissions are read only unless the document was opened with
            # the owner password
            return not ap.is_read_only()
        # there is no owner password with certificates
        return bool(ap.is_owner_permission())

    def add_input(self, document: PDDocument) -> None:
        """Add an input document. Unencrypted documents are ignored."""
        if not document.is_encrypted():
            return
        # the permissions of the document, also if it was opened with the owner
        # password
        permission_bytes = document.get_encryption().get_permissions()
        if self._permission is not None:
            permission_bytes &= self._permission.get_permission_bytes()
        self._permission = AccessPermission(permission_bytes)
        self._opened_as_owner = self._opened_as_owner and self.is_owner(document)
        # Streams are deciphered on first decode, but merging and overlaying
        # copy the raw bytes: undo the cipher now.
        for cos_object in document.get_document().get_objects():
            base = cos_object.get_object()
            if isinstance(base, COSStream):
                base.ensure_decrypted()

    def apply(self, output: PDDocument, messages: TextIO) -> None:
        """Apply the encryption to the output document, before it is saved. If
        no input is encrypted, any encryption the output has is removed.

        Notes about the passwords of the output are written to ``messages``.
        """
        if self._permission is None:
            if output.is_encrypted():
                output.set_all_security_to_be_removed(True)
            return
        if self._owner_password is not None:
            owner = self._owner_password
            user = self._password
        elif self._opened_as_owner:
            owner = self._password
            user = ""
            self._write_note(
                messages,
                "Note: the output is encrypted with the given password as owner"
                " password and without user password.",
            )
        else:
            owner = secrets.token_hex(16)
            user = self._password
            self._write_note(
                messages,
                "Note: the output is encrypted with a random owner password,"
                " use -ownerPassword to keep the owner password of the input.",
            )
        policy = StandardProtectionPolicy(
            owner, user, AccessPermission(self._permission.get_permission_bytes())
        )
        policy.set_encryption_key_length(256)
        output.protect(policy)

    def _write_note(self, messages: TextIO, note: str) -> None:
        if not self._note_written:
            messages.write(note + "\n")
            self._note_written = True
