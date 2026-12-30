"""
``pypdfbox decrypt -i in.pdf [-o out.pdf] [-password PWD] [-keyStore KS] [-alias A]``
— strip security from a PDF.

Mirrors upstream ``org.apache.pdfbox.tools.Decrypt``. Upstream loads the
PDF (optionally with a password / certificate keystore), checks owner
permission, sets ``allSecurityToBeRemoved=true``, then saves.

Upstream ``Decrypt#call`` returns:

* ``0`` — success.
* ``1`` — document is not encrypted, OR the password unlocked it but only
  with user-level permissions (owner password is required to strip the
  ``/Encrypt`` dictionary).
* ``4`` — IO error (printed as ``Error decrypting document [<class>]: <msg>``).

The ``-keyStore`` / ``-alias`` flags select a certificate-based recipient
in the same way upstream's ``Loader.loadPDF(file, password, keyStore,
alias)`` does. The key store is a PKCS#12 file and ``-password`` its
password.
"""
import argparse
import tempfile
from pathlib import Path

from pypdfbox.pdmodel import PDDocument
from pypdfbox.pdmodel.encryption import InvalidPasswordException
from pypdfbox.tools.output_encryption import OutputEncryption


def build_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser(
        "decrypt",
        help="strip encryption from a PDF",
        description="Strip encryption from a PDF document. Loads the input "
        "with the supplied password (default empty), removes the /Encrypt "
        "entry, and writes the result to OUTFILE (or back to INFILE). "
        "Owner-password authentication is required.",
    )
    p.add_argument(
        "-i", "--input", dest="input", required=True, metavar="INFILE",
        help="encrypted PDF to decrypt",
    )
    p.add_argument(
        "-o", "--output", dest="output", default=None, metavar="OUTFILE",
        help="output decrypted PDF (defaults to overwriting INFILE)",
    )
    p.add_argument(
        "-password", "--password", dest="password", default="", metavar="PASSWORD",
        help="password for the document (or for the keystore entry)",
    )
    p.add_argument(
        "-keyStore", "--keyStore", dest="key_store", default=None,
        metavar="KEYSTORE",
        help="path to a PKCS#12 keystore containing the recipient certificate "
        "(only required for documents encrypted via public-key recipients)",
    )
    p.add_argument(
        "-alias", "--alias", dest="alias", default=None, metavar="ALIAS",
        help="alias for the keystore entry to use (first key entry if omitted)",
    )
    p.set_defaults(func=run)


def decrypt_pdf(
    input_path: str | Path,
    output_path: str | Path,
    password: str = "",
    key_store: str | Path | None = None,
    alias: str | None = None,
) -> None:
    """Load ``input_path``, decrypt with ``password`` or the certificate in
    ``key_store``, save to ``output_path`` without ``/Encrypt``.

    Mirrors the body of upstream ``org.apache.pdfbox.tools.Decrypt#call``.
    Raises :class:`InvalidPasswordException` if the password is wrong.
    """
    doc = PDDocument.load(
        input_path, password=password, key_store=key_store, alias=alias
    )
    try:
        if doc.is_encrypted():
            # Loader auto-decrypted via the password; flag /Encrypt for
            # removal so the writer emits a plain (unencrypted) file.
            doc.set_all_security_to_be_removed(True)
        doc.save(output_path)
    finally:
        doc.close()


def run(args: argparse.Namespace) -> int:
    src = Path(args.input)
    if not src.is_file():
        print(f"decrypt: {src}: not a file", flush=True)
        return 4
    out = Path(args.output) if args.output else src
    password = args.password if args.password is not None else ""
    key_store = getattr(args, "key_store", None)
    alias = getattr(args, "alias", None)

    # Owner / not-encrypted gates require probing the document first —
    # mirrors upstream's call() flow exactly.
    try:
        with PDDocument.load(
            src, password=password, key_store=key_store, alias=alias
        ) as probe:
            if not probe.is_encrypted():
                # Upstream: ``SYSERR.println("Error: Document is not encrypted.");
                # return 1;``
                print("decrypt: Error: Document is not encrypted.", flush=True)
                return 1
            if not OutputEncryption.is_owner(probe):
                print(
                    "decrypt: Error: You are only allowed to decrypt a "
                    "document with the owner password.",
                    flush=True,
                )
                return 1
    except InvalidPasswordException as exc:
        print(f"decrypt: {exc}", flush=True)
        return 1
    except OSError as exc:
        print(
            f"decrypt: Error decrypting document [{type(exc).__name__}]: {exc}",
            flush=True,
        )
        return 4

    # Save in-place via tempfile to avoid corrupting the source on a
    # mid-write failure (matches upstream's safe-replace behaviour).
    if out == src:
        with tempfile.NamedTemporaryFile(
            dir=src.parent,
            prefix=f".{src.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
        try:
            try:
                decrypt_pdf(
                    src, tmp_path, password=password, key_store=key_store, alias=alias
                )
            except InvalidPasswordException as exc:
                print(f"decrypt: {exc}", flush=True)
                return 1
            except OSError as exc:
                print(
                    f"decrypt: Error decrypting document [{type(exc).__name__}]: {exc}",
                    flush=True,
                )
                return 4
            tmp_path.replace(src)
        finally:
            if tmp_path.exists():
                tmp_path.unlink()
        return 0

    try:
        decrypt_pdf(src, out, password=password, key_store=key_store, alias=alias)
    except InvalidPasswordException as exc:
        print(f"decrypt: {exc}", flush=True)
        return 1
    except OSError as exc:
        print(
            f"decrypt: Error decrypting document [{type(exc).__name__}]: {exc}",
            flush=True,
        )
        return 4
    return 0
