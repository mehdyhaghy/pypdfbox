import logging
import os
import warnings
from typing import TYPE_CHECKING, Any, BinaryIO, TypeGuard

from pypdfbox.cos import COSDocument
from pypdfbox.io import (
    MemoryUsageSetting,
    RandomAccessRead,
    RandomAccessReadBuffer,
    RandomAccessReadBufferedFile,
    ScratchFile,
)
from pypdfbox.pdfparser import PDFParseError, PDFParser

if TYPE_CHECKING:
    from pypdfbox.pdmodel.fdf import FDFDocument

_LOG = logging.getLogger(__name__)

# Attribute deprecation warnings to the first caller outside pypdfbox.
_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))

# Type alias for everything Loader.load_pdf accepts. Mirrors the overloads
# of org.apache.pdfbox.Loader.loadPDF (file, byte[], RandomAccessRead,
# InputStream).
PDFSource = (
    str
    | os.PathLike[str]
    | bytes
    | bytearray
    | memoryview
    | BinaryIO
    | RandomAccessRead
)

# A PKCS#12 key store: a binary stream (closed after reading), bytes or a path.
KeyStoreSource = BinaryIO | bytes | bytearray | str | os.PathLike[str]


def _is_binary_stream_like(source: object) -> TypeGuard[BinaryIO]:
    """Return True for stream-shaped inputs accepted by ``load_pdf``."""
    return callable(getattr(source, "read", None))


class Loader:
    """
    Top-level entry point for parsing a PDF — mirrors
    ``org.apache.pdfbox.Loader``.

    The PDFBox class exposes many overloads (paths, bytes, streams,
    ``RandomAccessRead``, plus password / ``MemoryUsageSetting`` knobs).
    This port covers the source forms, password-based auto-decryption,
    and the ``MemoryUsageSetting`` knob (heap vs scratch-file backing
    for stream-body storage), and PKCS#12 key stores for documents
    encrypted with a certificate.

    Lifecycle: when ``load_pdf`` is given a path, byte buffer, or stream,
    the Loader constructs the underlying ``RandomAccessRead`` itself and
    hands it to the resulting ``COSDocument`` as an owned resource —
    ``doc.close()`` then closes it. Stream inputs are copied into memory
    and closed immediately after buffering, matching the local
    ``RandomAccessReadBuffer.create_buffer_from_stream`` contract. When
    the caller passes a ``RandomAccessRead`` directly, ownership stays
    with the caller.
    """

    @staticmethod
    def load_pdf(
        source: PDFSource,
        password: str | bytes | None = None,
        memory_usage_setting: MemoryUsageSetting | None = None,
        /,
        *,
        key_store: KeyStoreSource | None = None,
        alias: str | None = None,
    ) -> COSDocument:
        """Parse a PDF from one of the supported sources and return the
        populated ``COSDocument``.

        When ``password`` is supplied (or the empty string for blank-password
        documents) and the parsed trailer carries an ``/Encrypt`` entry, the
        document is auto-decrypted: a ``StandardSecurityHandler`` is wired
        into every ``COSStream`` so subsequent reads decipher transparently.
        With no password the empty password is tried, as upstream does; an
        encrypted document it does not open is returned still encrypted —
        the caller can wrap it in a ``PDDocument`` and call ``decrypt`` later.

        ``key_store`` is a PKCS#12 key store (binary stream, bytes or path)
        for documents encrypted with a certificate. ``password`` is then the
        password of the key store, and ``alias`` the entry to use if it has
        more than one. Raises ``OSError`` if no recipient matches.

        ``memory_usage_setting`` selects the backing store for decoded
        ``COSStream`` bodies (the ``ScratchFile`` shared by every stream
        in the object graph). Defaults to the upstream main-memory-only
        policy; pass :meth:`MemoryUsageSetting.setup_temp_file_only` or
        :meth:`MemoryUsageSetting.setup_mixed` to spill huge documents
        to disk instead of holding every decoded body in heap. Closing
        the returned ``COSDocument`` closes the scratch file too.

        Mirrors PDFBox ``Loader.loadPDF(..., String password,
        MemoryUsageSetting memUsageSetting)``."""
        access, owned = Loader._coerce_source(source)
        scratch_file = (
            ScratchFile(memory_usage_setting)
            if memory_usage_setting is not None
            else None
        )
        parser = PDFParser(
            access, scratch_file=scratch_file, key_store=key_store, alias=alias
        )
        # Stage the password BEFORE ``parse()`` so the parser prepares the
        # security handler (upstream ``COSParser.prepareDecryption``); it is
        # handed to the ``PDDocument`` below, so the key is derived once.
        if password is not None:
            parser.set_password(password)
        try:
            document = parser.parse()
        except PDFParseError as e:
            partial_document = parser.get_document()
            if partial_document is not None:
                partial_document.close()
            if owned:
                access.close()
            if scratch_file is not None:
                scratch_file.close()
            # Mirror upstream Loader.loadPDF: malformed input surfaces as
            # an IOException-equivalent (OSError) at the Loader boundary.
            raise OSError(str(e)) from e
        except BaseException:
            partial_document = parser.get_document()
            if partial_document is not None:
                partial_document.close()
            if owned:
                access.close()
            if scratch_file is not None:
                scratch_file.close()
            raise
        if owned:
            # Hand ownership to the document so doc.close() releases it.
            document._source = access  # sibling-package handoff
        if scratch_file is not None:
            # Transfer scratch-file ownership to the COSDocument so
            # ``doc.close()`` releases the temp file / paged buffer the
            # Loader allocated on the caller's behalf. The COSDocument
            # constructor defaults non-None scratch files to non-owned
            # to honour the "caller-supplied scratch file outlives the
            # document" upstream contract; the Loader, having allocated
            # the file itself, flips that flag back so close() cleans up.
            document._owns_scratch = True  # sibling-package handoff

        # Auto-decrypt path: only kick in when the document is actually
        # encrypted AND the caller passed a password (empty string counts —
        # plenty of documents are protected with a blank user password).
        # Upstream ``Loader.loadPDF(File)`` and friends delegate with an
        # empty password, so a blank-user-password document (the common
        # "restrictions only" case) is decrypted on load. With no password
        # given we do the same, but keep returning the document still
        # encrypted when the empty password is rejected, so callers can
        # ``decrypt`` it later. Upstream raises there; 2.x warns and 3.0
        # will raise.
        implicit_password = password is None and key_store is None
        if key_store is not None and password is None:
            password = ""
        if implicit_password and document.is_encrypted():
            password = ""
        if password is not None and document.is_encrypted():
            try:
                from pypdfbox.pdmodel import PDDocument
            except ImportError:
                # pdmodel layer not installed yet — return the encrypted
                # COSDocument and let the caller drive decryption manually.
                return document
            pd = PDDocument(document)
            # The COSDocument is the loader's return value — the transient
            # wrapper must not assume ownership (a stray gc cycle could
            # close the document out from under the caller).
            pd._owns_document = False
            try:
                # Hand over the parser's security handler (prepared for this
                # password while parsing) so the file key is derived once, as
                # upstream's ``PDFParser.parse`` hands ``getEncryption()`` to
                # the new ``PDDocument``.
                prepared_decrypt = getattr(pd, "_decrypt", None)
                if prepared_decrypt is not None:
                    prepared_decrypt(password, parser.get_encryption())
                else:
                    pd.decrypt(password)
            except OSError as exc:
                if implicit_password:
                    from pypdfbox.pdmodel.encryption import InvalidPasswordException

                    if isinstance(exc, InvalidPasswordException):
                        warnings.warn(
                            "Loading an encrypted PDF that the empty password does "
                            "not open returns it still encrypted; pypdfbox 3.0 will "
                            "raise InvalidPasswordException instead, as PDFBox does. "
                            "Pass the password to the loader, or catch "
                            "InvalidPasswordException after passing password=''.",
                            DeprecationWarning,
                            skip_file_prefixes=(_PACKAGE_DIR,),
                        )
                    _LOG.debug(
                        "empty password did not decrypt the document; "
                        "returning it encrypted",
                        exc_info=True,
                    )
                    return document
                if owned:
                    access.close()
                raise
            except BaseException:
                if owned:
                    access.close()
                raise
            # Stash the prepared security handler / encryption on the
            # COSDocument so a *fresh* PDDocument wrapper (e.g. via
            # ``PDDocument.load`` which re-wraps the result) can pick them
            # up without re-running the (expensive) PBKDF2-based key
            # derivation. This is the only path where ``_security_handler``
            # would otherwise be lost between the transient decrypt-time
            # wrapper and the caller-visible wrapper.
            document_any: Any = document
            document_any._loader_security_handler = pd._security_handler
            document_any._loader_encryption = pd._encryption
        return document

    @staticmethod
    def load(
        source: PDFSource,
        password: str | bytes | None = None,
        memory_usage_setting: MemoryUsageSetting | None = None,
        /,
        *,
        key_store: KeyStoreSource | None = None,
        alias: str | None = None,
    ) -> COSDocument:
        """Upstream-name alias for :meth:`load_pdf`.

        Mirrors ``org.apache.pdfbox.Loader.loadPDF`` — many call sites in
        upstream samples and third-party code use the bare ``Loader.load``
        spelling, so we expose both names with identical semantics.
        """
        return Loader.load_pdf(
            source, password, memory_usage_setting, key_store=key_store, alias=alias
        )

    @staticmethod
    def load_pdf_from_bytes(
        data: bytes | bytearray | memoryview,
        password: str | bytes | None = None,
        memory_usage_setting: MemoryUsageSetting | None = None,
        /,
        *,
        key_store: KeyStoreSource | None = None,
        alias: str | None = None,
    ) -> COSDocument:
        """Explicit bytes entry point — mirrors PDFBox
        ``Loader.loadPDF(byte[])``.

        Equivalent to ``Loader.load_pdf(data, password)`` but rejects
        non-bytes-like inputs eagerly so callers get a clear error message
        at the boundary instead of a generic ``TypeError`` deeper in
        ``_coerce_source``.
        """
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError(
                "Loader.load_pdf_from_bytes expected bytes, bytearray, or "
                f"memoryview; got {type(data).__name__}"
            )
        return Loader.load_pdf(
            data, password, memory_usage_setting, key_store=key_store, alias=alias
        )

    @staticmethod
    def load_pdf_from_file(
        path: str | os.PathLike[str],
        password: str | bytes | None = None,
        memory_usage_setting: MemoryUsageSetting | None = None,
        /,
        *,
        key_store: KeyStoreSource | None = None,
        alias: str | None = None,
    ) -> COSDocument:
        """Explicit path entry point — mirrors PDFBox
        ``Loader.loadPDF(File)``.

        Equivalent to ``Loader.load_pdf(path, password)`` but rejects
        non-path inputs eagerly. Accepts ``str``, ``pathlib.Path``, and
        any ``os.PathLike``.
        """
        if not isinstance(path, (str, os.PathLike)):
            raise TypeError(
                "Loader.load_pdf_from_file expected str or PathLike; got "
                f"{type(path).__name__}"
            )
        return Loader.load_pdf(
            path, password, memory_usage_setting, key_store=key_store, alias=alias
        )

    @staticmethod
    def load_xfdf(source: PDFSource) -> FDFDocument:
        """Parse an XFDF (XML Forms Data Format) document — mirrors
        ``org.apache.pdfbox.Loader.loadXFDF``.

        Accepts the same source shapes as :meth:`load_pdf`: a path,
        bytes-like buffer, binary stream, or :class:`RandomAccessRead`.
        Returns a populated :class:`pypdfbox.pdmodel.fdf.FDFDocument`.

        Mirrors ``Loader.loadXFDF(File)`` / ``Loader.loadXFDF(InputStream)``
        upstream (``Loader.java`` lines 120-155), which both eventually
        delegate to ``new FDFDocument(XMLUtil.parse(input))``.
        """
        from pypdfbox.pdmodel.fdf import FDFDocument
        from pypdfbox.util.xml_util import XMLUtil

        # Read the source as bytes for XMLUtil.parse (which itself reads
        # via defusedxml). We use the same _coerce_source helper to
        # accept paths, bytes, streams and RandomAccessRead uniformly,
        # then drain the resulting RandomAccessRead into memory.
        access, owned = Loader._coerce_source(source)
        try:
            access.seek(0)
            data = access.read_fully(access.length())
        finally:
            if owned:
                access.close()

        xml_doc = XMLUtil.parse(data)
        fdf = FDFDocument()
        try:
            fdf.set_xfdf(xml_doc)
        except BaseException:
            fdf.close()
            raise
        return fdf

    @staticmethod
    def load_fdf(source: PDFSource) -> FDFDocument:
        """Parse an FDF (Forms Data Format) document — mirrors
        ``org.apache.pdfbox.Loader.loadFDF``.

        FDF shares PDF's object/xref/trailer wire structure, so this
        delegates to :class:`pypdfbox.pdmodel.fdf.FDFDocument`'s loader and
        returns the high-level FDF wrapper.
        """
        from pypdfbox.pdmodel.fdf import FDFDocument

        return FDFDocument.load(source)

    @staticmethod
    def _coerce_source(source: PDFSource) -> tuple[RandomAccessRead, bool]:
        """Return ``(random_access_read, loader_owns_it)``."""
        # Order matters: RandomAccessRead is checked first so a custom
        # subclass that also happens to expose ``.read`` doesn't get
        # routed through the BinaryIO branch.
        if isinstance(source, RandomAccessRead):
            return source, False
        if isinstance(source, (str, os.PathLike)):
            return RandomAccessReadBufferedFile(source), True
        if isinstance(source, (bytes, bytearray, memoryview)):
            return RandomAccessReadBuffer(source), True
        if _is_binary_stream_like(source):
            return RandomAccessReadBuffer.create_buffer_from_stream(source), True
        raise TypeError(
            "Loader.load_pdf expected a path, bytes-like object, binary "
            f"stream, or RandomAccessRead; got {type(source).__name__}"
        )

    # Upstream Java aliases (camelCase mirrors of the snake_case API).
    loadPDF = load_pdf  # noqa: N815
    loadXFDF = load_xfdf  # noqa: N815
