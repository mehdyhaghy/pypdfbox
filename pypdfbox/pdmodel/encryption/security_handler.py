"""Abstract base for PDF security handlers.

Mirrors ``org.apache.pdfbox.pdmodel.encryption.SecurityHandler``. The base
provides per-object key derivation (PDF 32000-1 §7.6.3.2) plus the
RC4 / AES dispatch used by string and stream codecs. Concrete subclasses
implement password validation (``prepare_for_decryption``) and write-side
preparation (``prepare_document``).
"""

import contextlib
import hashlib
import io as _io
import logging
import os as _os
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any, cast

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

try:
    # cryptography >= 43 moved RC4 here; PDFBox r2-r4 still need it for
    # legacy file decryption.
    from cryptography.hazmat.decrepit.ciphers.algorithms import ARC4 as _ARC4
except ImportError:  # pragma: no cover — older cryptography releases
    from cryptography.hazmat.primitives.ciphers.algorithms import ARC4 as _ARC4

from pypdfbox.cos.cos_array import COSArray as _COSArray
from pypdfbox.cos.cos_dictionary import COSDictionary as _COSDictionary
from pypdfbox.cos.cos_name import COSName as _COSName
from pypdfbox.cos.cos_stream import COSStream as _COSStream
from pypdfbox.cos.cos_string import COSString as _COSString

if TYPE_CHECKING:
    from .access_permission import AccessPermission
    from .pd_encryption import PDEncryption


# AES salt used by V=4 / AESV2 per-object key derivation (PDF 32000-1 §7.6.3.2).
_AES_SALT = b"sAlT"

_LOG = logging.getLogger(__name__)

# Dictionary keys consulted by the decrypt walk.
_N_CF = _COSName.get_pdf_name("CF")
_N_TYPE = _COSName.get_pdf_name("Type")
_N_CONTENTS = _COSName.get_pdf_name("Contents")
_N_BYTE_RANGE = _COSName.get_pdf_name("ByteRange")

# ``decrypt`` dispatch kinds, in the order the isinstance chain tests them
# (COSStream before COSDictionary: a stream is a dictionary subclass).
_LEAF = 0
_STRING = 1
_STREAM = 2
_DICT = 3
_ARRAY = 4

# type -> dispatch kind. Filled lazily by ``_kind_of``.
_KIND_CACHE: dict[type, int] = {}

# Exact dictionary classes the fast walk handles (subclasses that might
# override the accessors take the generic path).
_FAST_DICT_TYPES = frozenset({_COSDictionary, _COSStream})

# Dispatch hooks whose override (on a subclass or an instance) disables the
# inlined walk. ``_BASE_HOOKS`` holds the base functions, in this order.
_WALK_HOOK_NAMES = (
    "decrypt",
    "_decrypt_string_if_absent",
    "_decrypt_stream_if_absent",
    "_decrypt_dictionary",
    "_decrypt_array",
    "_objects_seen",
)
_WALK_HOOKS = frozenset(_WALK_HOOK_NAMES)


def _kind_of(obj: object) -> int:
    """Classify ``obj`` exactly like the ``decrypt`` isinstance chain.

    The verdict is cached per type, except for objects that report a
    ``__class__`` other than their real type (e.g. spec'd mocks), whose
    isinstance answer is not a property of the type.
    """
    if isinstance(obj, _COSString):
        kind = _STRING
    elif isinstance(obj, _COSStream):
        kind = _STREAM
    elif isinstance(obj, _COSDictionary):
        kind = _DICT
    elif isinstance(obj, _COSArray):
        kind = _ARRAY
    else:
        kind = _LEAF
    # The size cap only guards against unbounded growth from throwaway types
    # (e.g. one mock class per instance); real documents use a handful.
    if obj.__class__ is type(obj) and len(_KIND_CACHE) < 512:
        _KIND_CACHE[type(obj)] = kind
    return kind


class SecurityHandler(ABC):
    """Lite port of ``SecurityHandler``.

    Holds the parsed file-encryption key plus per-object key derivation and
    string / stream cipher dispatch. RC4 and AES-CBC primitives come from the
    ``cryptography`` package — we never roll our own block cipher.
    """

    # (file-key bytes, MD5 state after absorbing them) — see
    # :meth:`compute_object_key`. A class-level default keeps subclasses that
    # skip ``__init__`` working.
    _file_key_md5: tuple[bytes, Any] | None = None
    # Shared AES-CBC string context, see :class:`_AesCbcStringDecryptor`.
    _aes_string_decryptor: _AesCbcStringDecryptor | None = None

    def __init__(self) -> None:
        self._encryption_key: bytes | None = None
        self._key_length: int = 40  # bits
        self._revision: int = 0
        self._version: int = 0
        self._aes: bool = False
        self._decrypt_metadata: bool = True
        self._current_access_permission: AccessPermission | None = None
        self._decryption_material: object | None = None
        self._stream_filter_name: object | None = None
        self._string_filter_name: object | None = None
        self._custom_secure_random: Any = None
        # Base-level protection policy slot. Subclasses may shadow this with
        # their own ``_protection_policy`` attribute (both standard and
        # public-key handlers do); the helpers below honour either.
        self._protection_policy: object | None = None

    # ------------------------------------------------------------------ state

    def get_encryption_key(self) -> bytes | None:
        return self._encryption_key

    def set_encryption_key(self, key: bytes) -> None:
        self._encryption_key = bytes(key)

    def get_key_length(self) -> int:
        return self._key_length

    def set_key_length(self, key_length: int) -> None:
        self._key_length = int(key_length)

    def get_revision(self) -> int:
        return self._revision

    def set_revision(self, revision: int) -> None:
        self._revision = int(revision)

    def get_version(self) -> int:
        return self._version

    def set_version(self, version: int) -> None:
        self._version = int(version)

    def is_aes(self) -> bool:
        return self._aes

    def set_aes(self, b: bool) -> None:
        self._aes = bool(b)

    # ------------------------------------------------------- access permission

    def get_current_access_permission(self) -> AccessPermission | None:
        """Return the access permission resolved by ``prepare_for_decryption``.

        ``None`` until a successful decryption has populated it. Mirrors
        ``SecurityHandler#getCurrentAccessPermission`` upstream.
        """
        return self._current_access_permission

    def set_current_access_permission(self, perm: AccessPermission) -> None:
        self._current_access_permission = perm

    # --------------------------------------------------------- material access

    def get_decryption_material(self) -> object | None:
        """Return the decryption material supplied to ``prepare_for_decryption``.

        Stored opaquely so this base remains agnostic to standard vs.
        public-key flows.
        """
        return self._decryption_material

    def set_decryption_material(self, material: object) -> None:
        self._decryption_material = material

    # ----------------------------------------------------- metadata decrypt flag

    def is_decrypt_metadata(self) -> bool:
        """Whether document metadata streams should be decrypted.

        Some upstream variants expose ``isDecryptMetadata`` in addition to
        the encryption-dictionary flag. Defaults to ``True``.
        """
        return self._decrypt_metadata

    def set_decrypt_metadata(self, b: bool) -> None:
        self._decrypt_metadata = bool(b)

    # ---------------------------------------------------------- filter names

    def set_string_filter_name(self, name: object) -> None:
        """Mirror ``SecurityHandler#setStringFilterName`` (line 159)."""
        self._string_filter_name = name

    def get_string_filter_name(self) -> object | None:
        """Return the configured string filter name (parity accessor)."""
        return self._string_filter_name

    def set_stream_filter_name(self, name: object) -> None:
        """Mirror ``SecurityHandler#setStreamFilterName`` (line 169)."""
        self._stream_filter_name = name

    def get_stream_filter_name(self) -> object | None:
        """Return the configured stream filter name (parity accessor)."""
        return self._stream_filter_name

    # -------------------------------------------------- secure-random override

    def set_custom_secure_random(self, rng: Any) -> None:
        """Mirror ``SecurityHandler#setCustomSecureRandom`` (line 179).

        The supplied object is used by AES IV generation in place of the
        default ``os.urandom``. It must expose either a ``read(n)``-style
        interface or a callable ``__call__(n)`` returning ``n`` bytes; a
        Python ``random.Random`` is also accepted via ``randbytes``.
        """
        self._custom_secure_random = rng

    def get_secure_random(self) -> Any:
        """Return the active secure-random source.

        Mirrors the upstream private accessor (line 436): falls back to
        ``os.urandom``-backed default when no custom RNG is set.
        """
        if self._custom_secure_random is not None:
            return self._custom_secure_random
        return _DEFAULT_SECURE_RANDOM

    # ----------------------------------------------------- protection policy

    def has_protection_policy(self) -> bool:
        """Mirror ``SecurityHandler#hasProtectionPolicy`` (line 804)."""
        return self._protection_policy is not None

    def get_protection_policy(self) -> object | None:
        """Mirror ``SecurityHandler#getProtectionPolicy`` (line 814)."""
        return self._protection_policy

    def set_protection_policy(self, policy: object | None) -> None:
        """Mirror ``SecurityHandler#setProtectionPolicy`` (line 823)."""
        self._protection_policy = policy

    # ---------------------------------------------------- /V version compute

    def compute_version_number(self) -> int:
        """Mirror ``SecurityHandler#computeVersionNumber`` (line 858).

        Picks a ``/V`` value from the configured key length plus the
        attached protection policy's AES preference:

        - ``key_length == 40``                       → 1 (RC4-40)
        - ``key_length == 128 && policy.preferAES``  → 4 (AES-128)
        - ``key_length == 256``                      → 5 (AES-256)
        - otherwise                                  → 2 (RC4-128)
        """
        if self._key_length == 40:
            return 1
        if self._key_length == 128:
            policy = self._protection_policy
            prefer_aes = False
            if policy is not None:
                getter = getattr(policy, "is_prefer_aes", None) or getattr(
                    policy, "is_preferred_aes", None
                )
                if callable(getter):
                    try:
                        prefer_aes = bool(getter())
                    except TypeError:
                        prefer_aes = False
            if prefer_aes:
                return 4
        if self._key_length == 256:
            return 5
        return 2

    # ------------------------------------------------------------ subclass API

    @abstractmethod
    def prepare_for_decryption(
        self,
        encryption: PDEncryption,
        document_id: bytes,
        decryption_material: object,
    ) -> None:
        """Validate decryption material and populate ``encryption_key``."""

    @abstractmethod
    def prepare_document(self, document: object) -> None:
        """Populate the encryption dictionary on ``document`` for write."""

    def prepare_document_for_encryption(self, document: object) -> None:
        """Mirror ``SecurityHandler#prepareDocumentForEncryption`` (line 191).

        Default delegates to :meth:`prepare_document`. Concrete handlers
        (standard / public-key) override this with their algorithm-specific
        pre-flight; the bridge here keeps base-only callers (and the
        upstream parity surface) working with a single override.
        """
        self.prepare_document(document)

    # ------------------------------------------------------------ object key

    def compute_object_key(
        self, obj_num: int, gen_num: int, aes: bool | None = None
    ) -> bytes:
        """Return the per-object key per PDF 32000-1 §7.6.3.2.

        For revisions <= 4 the per-object key is MD5(file_key || obj_num[0:3]
        || gen_num[0:2] [|| "sAlT" if AES]) truncated to min(n+5, 16) bytes,
        where n is the file-key length in bytes.

        For revisions >= 5 (V >= 5) the file-encryption key is used directly
        for every object, no salting.

        ``aes`` overrides the handler-wide :attr:`_aes` flag for this one
        derivation. Mixed crypt-filter routing (e.g. /StmF /Identity but
        /StrF /StdCF AESV2) means the AES-salt rule cannot be read off the
        single document-level flag: an AESV2-routed object always needs the
        ``sAlT`` suffix even when the document's *default* filter is not AES.
        The V4/V5 dispatch passes ``aes=True`` for AESV2 and ``aes=False``
        for V2/RC4 so each object is keyed correctly regardless of the
        default-filter flag. Left ``None`` it falls back to :attr:`_aes`,
        preserving the legacy single-algorithm behaviour.
        """
        if self._encryption_key is None:
            raise ValueError(
                "encryption_key not set — call prepare_for_decryption first"
            )

        file_key = self._encryption_key
        # Acrobat writes a large /R (131105) in AES-128 public-key files, so the
        # revision alone does not tell.
        if self._revision >= 5 and len(self._encryption_key or b"") == 32:
            return file_key

        # The MD5 state after absorbing the file key is shared by every
        # object; cache it (keyed on the key bytes) and fork it per object.
        cached = self._file_key_md5
        if cached is None or cached[0] != file_key:
            cached = (
                bytes(file_key),
                hashlib.md5(file_key, usedforsecurity=False),
            )
            self._file_key_md5 = cached
        md5 = cached[1].copy()
        # obj_num low 3 bytes then gen_num low 2 bytes, little-endian.
        md5.update(
            ((obj_num & 0xFFFFFF) | ((gen_num & 0xFFFF) << 24)).to_bytes(
                5, "little"
            )
        )
        use_aes = self._aes if aes is None else aes
        if use_aes:
            md5.update(_AES_SALT)
        digest = md5.digest()
        return digest[: min(len(file_key) + 5, 16)]

    # Upstream alias — ``calcFinalKey`` is the Java-internal name (line 248).
    def calc_final_key(self, obj_num: int, gen_num: int) -> bytes:
        """Alias for :meth:`compute_object_key` matching upstream naming."""
        return self.compute_object_key(obj_num, gen_num)

    # ------------------------------------------------------- string encoding

    def decrypt_string(self, s: bytes, obj_num: int, gen_num: int) -> bytes:
        return self._decrypt(s, obj_num, gen_num)

    def encrypt_string(self, s: bytes, obj_num: int, gen_num: int) -> bytes:
        return self._encrypt(s, obj_num, gen_num)

    def decrypt_stream(self, data: bytes, obj_num: int, gen_num: int) -> bytes:
        return self._decrypt(data, obj_num, gen_num)

    def encrypt_stream(self, data: bytes, obj_num: int, gen_num: int) -> bytes:
        return self._encrypt(data, obj_num, gen_num)

    # ----------------------------------------------- generic data convenience

    def decrypt_data(
        self, input_stream: object, obj_num: int, gen_num: int
    ) -> bytes:
        """Decrypt arbitrary stream-like input.

        Mirrors ``SecurityHandler#decryptData`` — accepts either a ``bytes``
        payload or any object with a ``read()`` method (file-like). Returns
        the decrypted bytes.
        """
        data = self._coerce_to_bytes(input_stream)
        return self._decrypt(data, obj_num, gen_num)

    def encrypt_data(
        self, input_stream: object, obj_num: int, gen_num: int
    ) -> bytes:
        """Encrypt arbitrary stream-like input. See :meth:`decrypt_data`."""
        data = self._coerce_to_bytes(input_stream)
        return self._encrypt(data, obj_num, gen_num)

    @staticmethod
    def _coerce_to_bytes(input_stream: object) -> bytes:
        if isinstance(input_stream, (bytes, bytearray, memoryview)):
            return bytes(input_stream)
        read = getattr(input_stream, "read", None)
        if callable(read):
            return bytes(read())
        raise TypeError(
            "input_stream must be bytes-like or a file-like object with read()"
        )

    # -------------------------------------------- subclass-override placeholders

    def compute_encrypted_key(
        self,
        password: bytes,
        o: bytes | None = None,
        u: bytes | None = None,
        oe: bytes | None = None,
        ue: bytes | None = None,
        permissions: int | None = None,
        document_id: bytes | None = None,
        revision: int | None = None,
        length_in_bits: int | None = None,
        encrypt_metadata: bool | None = None,
        is_owner_password: bool = False,
    ) -> bytes:
        """Compute the file-encryption key from a password.

        Upstream Java declares this exclusively on
        ``StandardSecurityHandler``. Subclasses that derive keys from
        passwords (currently only :class:`StandardSecurityHandler`)
        override this method with their concrete algorithm; non-password
        handlers (e.g. :class:`PublicKeySecurityHandler`) inherit the
        ``TypeError`` raised here — they wrap the file key in a recipient
        list instead. The base intentionally does not delegate to
        :class:`StandardSecurityHandler`: Python method dispatch already
        routes ``self.compute_encrypted_key(...)`` to the subclass when
        ``self`` is a :class:`StandardSecurityHandler`, so any fallthrough
        delegation here would be structurally unreachable.
        """
        raise TypeError(
            f"{type(self).__name__} does not derive keys from a password;"
            " call compute_encrypted_key on a StandardSecurityHandler."
        )

    def compute_user_password(
        self,
        password: bytes,
        o: bytes | None = None,
        permissions: int | None = None,
        document_id: bytes | None = None,
        revision: int | None = None,
        length_in_bits: int | None = None,
        encrypt_metadata: bool | None = None,
    ) -> bytes:
        """Compute the /U entry from a password.

        Routes to the standard handler's algorithm 4/5. Non-password handlers
        raise ``TypeError`` — see :meth:`compute_encrypted_key`.
        """
        from .standard_security_handler import StandardSecurityHandler

        if not isinstance(self, StandardSecurityHandler):
            raise TypeError(
                f"{type(self).__name__} does not derive a /U entry from a"
                " password."
            )
        return StandardSecurityHandler.compute_user_password(
            password,
            o if o is not None else b"",
            permissions if permissions is not None else 0,
            document_id if document_id is not None else b"",
            revision if revision is not None else self._revision,
            (length_in_bits // 8)
            if length_in_bits is not None
            else (self._key_length // 8),
            encrypt_metadata if encrypt_metadata is not None else True,
        )

    def compute_owner_password(
        self,
        owner_password: bytes,
        user_password: bytes,
        revision: int | None = None,
        length_in_bits: int | None = None,
    ) -> bytes:
        """Compute the /O entry from owner+user passwords.

        Routes to the standard handler's algorithm 3. Non-password handlers
        raise ``TypeError`` — see :meth:`compute_encrypted_key`.
        """
        from .standard_security_handler import StandardSecurityHandler

        if not isinstance(self, StandardSecurityHandler):
            raise TypeError(
                f"{type(self).__name__} does not derive a /O entry from"
                " owner/user passwords."
            )
        return StandardSecurityHandler.compute_owner_password(
            owner_password,
            user_password,
            revision if revision is not None else self._revision,
            (length_in_bits // 8)
            if length_in_bits is not None
            else (self._key_length // 8),
        )

    # --------------------------------------------------- COSBase dispatch

    def decrypt(self, obj: object, obj_num: int, gen_num: int) -> object:
        """Mirror ``SecurityHandler#decrypt`` (line 476).

        Dispatches a COSBase to the appropriate string / stream / dict /
        array decryption helper. Non-COS objects (or anything not in the
        dispatch table) are returned unchanged.
        """
        kind = _KIND_CACHE.get(type(obj))
        if kind is None:
            kind = _kind_of(obj)
        if kind is _LEAF:
            return obj
        if kind is _STRING:
            return self._decrypt_string_if_absent(obj, obj_num, gen_num)
        if kind is _STREAM:
            return self._decrypt_stream_if_absent(obj, obj_num, gen_num)
        if kind is _DICT:
            return self._decrypt_dictionary(obj, obj_num, gen_num)
        return self._decrypt_array(obj, obj_num, gen_num)

    def _fast_walk(self) -> bool:
        """``True`` when the walk may bypass :meth:`decrypt` dispatch.

        The dictionary / array walkers inline the base dispatch (skipping
        leaf values and deciphering plain ``COSString`` values directly).
        That is only equivalent while none of the dispatch hooks is
        overridden, by a subclass or on the instance.
        """
        cls = type(self)
        if (
            cls.decrypt is not _BASE_HOOKS[0]
            or cls._decrypt_string_if_absent is not _BASE_HOOKS[1]
            or cls._decrypt_stream_if_absent is not _BASE_HOOKS[2]
            or cls._decrypt_dictionary is not _BASE_HOOKS[3]
            or cls._decrypt_array is not _BASE_HOOKS[4]
            or cls._objects_seen is not _BASE_HOOKS[5]
        ):
            return False
        inst = getattr(self, "__dict__", None)
        return not inst or _WALK_HOOKS.isdisjoint(inst)

    def _objects_seen(self) -> set[int]:
        # IdentityHashMap-equivalent — we use id(obj) so distinct-but-equal
        # COSStrings stay differentiated (PDFBOX-4477).
        seen = getattr(self, "_decrypted_ids", None)
        if seen is None:
            seen = set()
            self._decrypted_ids = seen
        return seen

    def _decrypt_string_if_absent(
        self, string: object, obj_num: int, gen_num: int
    ) -> object:
        """Mirror ``SecurityHandler#decryptStringIfAbsent`` (line 454)."""
        seen = self._objects_seen()
        if id(string) in seen:
            return string
        # Identity filter short-circuit.
        if self._string_filter_name is not None and _is_identity(self._string_filter_name):
            seen.add(id(string))
            return string
        get_bytes = getattr(string, "get_bytes", None)
        set_value = getattr(string, "set_value", None)
        if not callable(get_bytes) or not callable(set_value):
            return string
        # Route through ``decrypt_string`` (not the raw ``_decrypt``) so the
        # V4/V5 ``StandardSecurityHandler`` override honours the /StrF crypt
        # filter — e.g. a /StrF /Identity slot leaves strings cleartext while
        # streams stay AES-enciphered (PDF 32000-1 §7.6.5). The base handler's
        # ``decrypt_string`` delegates straight to ``_decrypt``, so V<4
        # behaviour is unchanged.
        plain = self.decrypt_string(get_bytes(), obj_num, gen_num)
        set_value(plain)
        seen.add(id(string))
        return string

    def _decrypt_stream_if_absent(
        self, stream: object, obj_num: int, gen_num: int
    ) -> object:
        """Mirror ``SecurityHandler#decryptStreamIfAbsent`` (line 507)."""
        seen = self._objects_seen()
        if id(stream) in seen:
            return stream
        seen.add(id(stream))
        self.decrypt_stream_in_place(stream, obj_num, gen_num)
        return stream

    def decrypt_stream_in_place(
        self, stream: object, obj_num: int, gen_num: int
    ) -> None:
        """Decrypt a COSStream in place. Mirrors upstream ``decryptStream``."""
        if self._stream_filter_name is not None and _is_identity(self._stream_filter_name):
            return
        # Skip cross-reference streams + (optional) Metadata.
        name: object = None
        try:
            from pypdfbox.cos.cos_name import COSName
        except ImportError:
            COSName = None  # type: ignore[assignment,misc]  # noqa: N806 (import fallback)
        if COSName is not None:
            stream_type = None
            get_item = getattr(stream, "get_item", None)
            get_cos_name = getattr(stream, "get_cos_name", None)
            try:
                if callable(get_cos_name):
                    stream_type = get_cos_name(cast("Any", COSName).TYPE)
                elif callable(get_item):
                    stream_type = get_item("Type")
            except Exception:  # defensive, parity with upstream's broad catch
                stream_type = None
            if stream_type is not None:
                name = getattr(stream_type, "get_name", lambda: None)()
                if name == "XRef":
                    return
                if not self._decrypt_metadata and name == "Metadata":
                    return
        # Decrypt body bytes via the registered cos_stream encrypt path.
        get_raw = getattr(stream, "get_raw_bytes", None) or getattr(
            stream, "get_unfiltered_stream", None
        )
        set_raw = getattr(stream, "set_raw_bytes", None) or getattr(
            stream, "set_unfiltered_stream", None
        )
        if callable(get_raw) and callable(set_raw):
            try:
                raw = get_raw()
                if isinstance(raw, (bytes, bytearray, memoryview)):
                    # PDFBOX-3173 / PDFBOX-2603: a /Type /Metadata stream
                    # whose raw bytes already begin with the cleartext XMP
                    # marker ``<?xpacket`` is NOT actually encrypted — some
                    # producers emit cleartext metadata while still declaring
                    # /EncryptMetadata true. Upstream ``decryptStream`` warns
                    # and returns the bytes untouched in that case; mirror it
                    # so we don't corrupt the metadata by "decrypting"
                    # plaintext. The authoritative lazy read path applies the
                    # same guard in ``COSStream.set_security_handler`` (the
                    # primary decrypt point); this mirror covers the
                    # dict-walk entry too. Only fires when metadata decrypt is
                    # in effect (the ``not _decrypt_metadata`` early-return
                    # above already skips Metadata when the flag is off).
                    if (
                        self._decrypt_metadata
                        and name == "Metadata"
                        and bytes(raw)[:9] == b"<?xpacket"
                    ):
                        _LOG.warning(
                            "Metadata is not encrypted, but was expected to "
                            "be; read PDF specification about EncryptMetadata "
                            "(default value: true)"
                        )
                        return
                    # Route through ``decrypt_stream`` so the V4/V5 override
                    # honours the /StmF crypt filter (Identity ⇒ cleartext);
                    # base handler delegates to ``_decrypt`` for V<4 parity.
                    plain = self.decrypt_stream(bytes(raw), obj_num, gen_num)
                    set_raw(plain)
            except Exception:  # mirror upstream tolerant decrypt
                return

    def _decrypt_dictionary(
        self, dictionary: object, obj_num: int, gen_num: int
    ) -> object:
        """Mirror ``SecurityHandler#decryptDictionary`` (line 623)."""
        if type(dictionary) in _FAST_DICT_TYPES and self._fast_walk():
            self._walk_tree(dictionary, obj_num, gen_num)
            return dictionary
        # /CF dictionaries should be left alone (PDFBOX-2936).
        get_item = getattr(dictionary, "get_item", None)
        if callable(get_item):
            try:
                cf = get_item("CF")
            except Exception:
                cf = None
            if cf is not None:
                return dictionary
        # Detect signature dicts so we don't re-encrypt /Contents.
        is_signature = False
        try:
            from pypdfbox.cos.cos_array import COSArray
            from pypdfbox.cos.cos_string import COSString

            type_val = (
                get_item("Type") if callable(get_item) else None
            )
            type_name = getattr(type_val, "get_name", lambda: None)() if type_val else None
            if type_name in ("Sig", "DocTimeStamp"):
                is_signature = True
            elif callable(get_item):
                contents = get_item("Contents")
                byterange = get_item("ByteRange")
                if isinstance(contents, COSString) and isinstance(byterange, COSArray):
                    is_signature = True
        except Exception:
            is_signature = False

        # ``entry_set()`` mirrors Java's ``Map.entrySet`` (line 636 upstream).
        entries = (
            getattr(dictionary, "entry_set", None)
            or getattr(dictionary, "items", None)
        )
        if callable(entries):
            for key, value in list(entries()):
                getter = getattr(key, "get_name", None)
                key_name = getter() if callable(getter) else key
                if is_signature and key_name == "Contents":
                    continue
                new_value = self.decrypt(value, obj_num, gen_num)
                if new_value is not value:
                    set_item = getattr(dictionary, "set_item", None)
                    if callable(set_item):  # pragma: no branch
                        # Defensive: dictionary is always a COSDictionary
                        # in the live decrypt pipeline (set_item is part
                        # of the COSDictionary contract).
                        set_item(key, new_value)
        return dictionary

    def _decrypt_array(
        self, array: object, obj_num: int, gen_num: int
    ) -> object:
        """Mirror ``SecurityHandler#decryptArray`` (line 727)."""
        if type(array) is _COSArray and self._fast_walk():
            self._walk_tree(array, obj_num, gen_num)
            return array
        size = len(array)  # type: ignore[arg-type]
        setter = getattr(array, "set", None)
        for i in range(size):
            elem = array[i]  # type: ignore[index]
            replaced = self.decrypt(elem, obj_num, gen_num)
            if replaced is not elem:
                if callable(setter):
                    setter(i, replaced)
                else:
                    array[i] = replaced  # type: ignore[index]
        return array

    def _walk_tree(self, root: Any, obj_num: int, gen_num: int) -> None:
        """Fast-path decrypt walk over one object's direct-object tree.

        ``root`` is an exact :class:`COSDictionary` / :class:`COSStream` /
        :class:`COSArray`. Only called when :meth:`_fast_walk` holds, so the
        walk may inline the base dispatch: it visits the same values in the
        same depth-first order as :meth:`decrypt` would, with the same
        exceptions (``/CF`` dictionaries are skipped whole, a signature
        dictionary's ``/Contents`` is skipped, nested streams only get their
        body hook, identity string filters only mark strings as seen), and
        it reads raw item storage instead of calling the accessors.

        Plain strings are queued and deciphered together by
        :meth:`_decrypt_string_batch` (one object key per object, like
        upstream ``calcFinalKey``). The queue is flushed before any other
        call with side effects, so strings are still deciphered in visiting
        order relative to everything else.
        """
        stack: list[Iterator[Any]]
        if type(root) is _COSArray:
            stack = [iter(root._items)]
        else:
            values = _walk_dict_values(root)
            if values is None:
                return
            stack = [iter(values)]
        seen: set[int] | None = None
        string_identity: bool | None = None
        pending: list[Any] | None = None
        kinds = _KIND_CACHE
        while stack:
            for value in stack[-1]:
                vt = type(value)
                if vt is _COSString:
                    if seen is None:
                        seen = self._objects_seen()
                    vid = id(value)
                    if vid in seen:
                        continue
                    if string_identity is None:
                        name = self._string_filter_name
                        string_identity = name is not None and _is_identity(name)
                    # Marked now so a repeat visit is skipped; the batch
                    # unmarks whatever it fails to decipher.
                    seen.add(vid)
                    if string_identity:
                        continue
                    if pending is None:
                        pending = [value]
                    else:
                        pending.append(value)
                    continue
                kind = kinds.get(vt)
                if kind is None:
                    kind = _kind_of(value)
                if kind is _LEAF:
                    continue
                if vt is _COSDictionary:
                    values = _walk_dict_values(value)
                    if values is not None:
                        stack.append(iter(values))
                        break
                    continue
                if vt is _COSArray:
                    stack.append(iter(value._items))
                    break
                if pending:
                    self._decrypt_string_batch(pending, obj_num, gen_num, seen)
                    pending = None
                if kind is _STRING:
                    self._decrypt_string_if_absent(value, obj_num, gen_num)
                elif kind is _STREAM:
                    self._decrypt_stream_if_absent(value, obj_num, gen_num)
                elif kind is _DICT:
                    self._decrypt_dictionary(value, obj_num, gen_num)
                else:
                    self._decrypt_array(value, obj_num, gen_num)
            else:
                stack.pop()
        if pending:
            self._decrypt_string_batch(pending, obj_num, gen_num, seen)

    def _decrypt_string_batch(
        self, strings: list[Any], obj_num: int, gen_num: int, seen: Any
    ) -> None:
        """Decipher plain ``COSString`` values of one object, in order.

        Same result as ``s.set_value(self.decrypt_string(s.get_bytes(), ...))``
        for each string. Their ids are already in ``seen``; on failure the
        failed and the remaining strings are unmarked again, leaving the
        state the one-by-one walk leaves.
        """
        done = 0
        try:
            cipher, key = self._string_cipher(obj_num, gen_num)
            if cipher is _CIPHER_RC4 and len(key) in _ARC4_KEY_SIZES:
                if len(strings) == 1:
                    string = strings[0]
                    string.set_value(
                        Cipher(_ARC4(key), None).encryptor().update(string._bytes)
                    )
                    done = 1
                    return
                # RC4 output is data XOR the key's keystream: build the
                # keystream once and reuse it for every string.
                n_max = max(len(string._bytes) for string in strings)
                stream = Cipher(_ARC4(key), None).encryptor().update(bytes(n_max))
                for string in strings:
                    data = string._bytes
                    n = len(data)
                    if n:
                        string.set_value(
                            (
                                int.from_bytes(data, "little")
                                ^ int.from_bytes(stream[:n], "little")
                            ).to_bytes(n, "little")
                        )
                    else:
                        string.set_value(b"")
                    done += 1
                return
            aes = None
            if cipher is _CIPHER_AES_STRICT or cipher is _CIPHER_AES_TOLERANT:
                # One CBC context per key, kept on the handler: AES-256 uses
                # the file key for every object.
                aes = self._aes_string_decryptor
                if aes is None or aes.key != key:
                    aes = _AesCbcStringDecryptor(key)
                    self._aes_string_decryptor = aes
            for string in strings:
                data = string._bytes
                if cipher is _CIPHER_GENERIC:
                    plain = self.decrypt_string(data, obj_num, gen_num)
                elif cipher is _CIPHER_RC4:
                    plain = _rc4_cipher_transform(key, data)
                elif cipher is _CIPHER_AES_STRICT:
                    plain = aes.decrypt(data, False)  # type: ignore[union-attr]
                elif cipher is _CIPHER_AES_TOLERANT:
                    plain = aes.decrypt(data, True)  # type: ignore[union-attr]
                else:  # _CIPHER_IDENTITY
                    plain = data
                string.set_value(plain)
                done += 1
        except BaseException:
            for string in strings[done:]:
                seen.discard(id(string))
            raise

    def _string_cipher(self, obj_num: int, gen_num: int) -> tuple[int, bytes]:
        """``(cipher, key)`` that :meth:`decrypt_string` uses for one object.

        ``cipher`` is one of the ``_CIPHER_*`` codes; ``_CIPHER_GENERIC``
        (whenever a cipher hook is overridden) means "call
        :meth:`decrypt_string` per string". Mirrors :meth:`_decrypt`.
        """
        if type(self).decrypt_string is not _BASE_DECRYPT_STRING or (
            not self._plain_cipher_hooks()
        ):
            return _CIPHER_GENERIC, b""
        return self._legacy_string_cipher(obj_num, gen_num)

    def _plain_cipher_hooks(self) -> bool:
        """``True`` when ``_decrypt`` / ``compute_object_key`` are the base
        methods and no cipher hook is overridden on the instance."""
        cls = type(self)
        if (
            cls._decrypt is not _BASE_DECRYPT
            or cls.compute_object_key is not _BASE_COMPUTE_OBJECT_KEY
            or cls.get_encryption_key is not _BASE_GET_ENCRYPTION_KEY
        ):
            return False
        inst = getattr(self, "__dict__", None)
        return not inst or _DECIPHER_HOOKS.isdisjoint(inst)

    def _legacy_string_cipher(
        self, obj_num: int, gen_num: int
    ) -> tuple[int, bytes]:
        """The key and cipher :meth:`_decrypt` picks for this object."""
        file_key = self._encryption_key or b""
        if self._aes and len(file_key) == 32:
            return _CIPHER_AES_TOLERANT, file_key
        key = self.compute_object_key(obj_num, gen_num)
        if self._aes:
            return _CIPHER_AES_STRICT, key
        return _CIPHER_RC4, key

    # Public-name parity wrappers for upstream's private helpers. They keep
    # subclasses + tests one method-name lookup away from the upstream Java
    # references in the parity report.
    def decrypt_dictionary(
        self, dictionary: object, obj_num: int, gen_num: int
    ) -> object:
        """Public alias for :meth:`_decrypt_dictionary`."""
        return self._decrypt_dictionary(dictionary, obj_num, gen_num)

    def decrypt_array(
        self, array: object, obj_num: int, gen_num: int
    ) -> object:
        """Public alias for :meth:`_decrypt_array`."""
        return self._decrypt_array(array, obj_num, gen_num)

    def decrypt_stream_if_absent(
        self, stream: object, obj_num: int, gen_num: int
    ) -> object:
        """Public alias for :meth:`_decrypt_stream_if_absent`."""
        return self._decrypt_stream_if_absent(stream, obj_num, gen_num)

    def decrypt_string_if_absent(
        self, string: object, obj_num: int, gen_num: int
    ) -> object:
        """Public alias for :meth:`_decrypt_string_if_absent`."""
        return self._decrypt_string_if_absent(string, obj_num, gen_num)

    # ------------------------------------------------------------ AES helpers

    def prepare_aes_initialization_vector(
        self,
        decrypt: bool,
        iv: bytearray,
        data: object,
        output: object | None,
    ) -> bool:
        """Mirror ``SecurityHandler#prepareAESInitializationVector`` (line 404).

        On decrypt, reads a 16-byte IV from ``data`` into ``iv`` and returns
        ``True``; returns ``False`` if the stream is empty (parity with
        PDFBox's silent skip on zero-length payloads). On encrypt,
        generates a random IV via :meth:`get_secure_random`, copies it into
        ``iv``, and writes it to ``output``.
        """
        if decrypt:
            read = getattr(data, "read", None)
            if not callable(read):
                raise TypeError("data must be a readable stream on decrypt")
            chunk = bytes(read(16))
            if len(chunk) == 0:
                return False
            if len(chunk) != 16:
                raise OSError(
                    "AES initialization vector not fully read: only "
                    f"{len(chunk)} bytes read instead of 16"
                )
            iv[: len(chunk)] = chunk
            return True
        rng = self.get_secure_random()
        randbytes = getattr(rng, "randbytes", None) or getattr(rng, "read", None)
        if callable(randbytes):
            generated = bytes(randbytes(16))
        elif callable(rng):
            generated = bytes(rng(16))
        else:
            generated = _os.urandom(16)
        iv[: len(generated)] = generated
        if output is not None:
            write = getattr(output, "write", None)
            if callable(write):  # pragma: no branch
                # Defensive: output is always a writable stream when
                # supplied; the False arm has no live caller.
                write(bytes(iv))
        return True

    def create_cipher(self, key: bytes, iv: bytes, decrypt: bool) -> Cipher[modes.CBC]:
        """Mirror ``SecurityHandler#createCipher`` (line 393).

        Builds an ``AES/CBC/PKCS5Padding`` :class:`cryptography.Cipher`. The
        caller is responsible for adding / stripping PKCS#7 padding (this
        helper is a thin wrapper, like the upstream JCE call site).
        """
        return Cipher(algorithms.AES(bytes(key)), modes.CBC(bytes(iv)))

    def encrypt_data_rc4(
        self,
        final_key: bytes,
        input_data: bytes | object,
        output: object | None = None,
    ) -> bytes:
        """Mirror ``SecurityHandler#encryptDataRC4`` (line 285 / 301).

        Both upstream overloads (``InputStream``, ``byte[]``) collapse to
        this single bytes-aware helper. Returns the encrypted bytes; if
        ``output`` is provided the bytes are also written to it.
        """
        if isinstance(input_data, (bytes, bytearray, memoryview)):
            data = bytes(input_data)
        else:
            read = getattr(input_data, "read", None)
            if not callable(read):
                raise TypeError(
                    "input_data must be bytes-like or expose .read()"
                )
            data = bytes(read())
        result = _rc4(bytes(final_key), data)
        if output is not None:
            write = getattr(output, "write", None)
            if callable(write):
                write(result)
        return result

    def encrypt_data_ae_sother(
        self,
        final_key: bytes,
        data: bytes | object,
        output: object | None = None,
        decrypt: bool = False,
    ) -> bytes:
        """Encrypt or decrypt ``data`` with AES-128 / per-object key.

        Mirror of upstream private
        ``SecurityHandler.encryptDataAESother(byte[] finalKey,
        InputStream data, OutputStream output, boolean decrypt)``
        (line 318 of ``SecurityHandler.java``). The "other" suffix in
        the upstream name distinguishes the per-object AES variant
        from the AES-256 file-key variant in
        :meth:`encrypt_data_aes256`.

        Snake-cased letter-by-letter from the PDFBox name
        (``encryptDataAESother`` → ``encrypt_data_ae_sother``).
        Returns the produced bytes; writes them to ``output`` if
        provided.
        """
        if isinstance(data, (bytes, bytearray, memoryview)):
            payload = bytes(data)
        else:
            read = getattr(data, "read", None)
            if not callable(read):
                raise TypeError("data must be bytes-like or expose .read()")
            payload = bytes(read())
        if decrypt:
            # encryptDataAESother uses Cipher.update+doFinal: a bad final block
            # raises (IOException upstream → OSError here), unlike AES-256.
            result = _aes_cbc_decrypt(final_key, payload, tolerant_padding=False)
        else:
            result = _aes_cbc_encrypt(final_key, payload)
        if output is not None:
            write = getattr(output, "write", None)
            if callable(write):
                write(result)
        return result

    def encrypt_data_aes256(
        self,
        data: bytes | object,
        output: object | None = None,
        decrypt: bool = False,
    ) -> bytes:
        """Mirror ``SecurityHandler#encryptDataAES256`` (line 358).

        AES-256 with the file-encryption key directly (no per-object salt).
        Returns the produced bytes; writes them to ``output`` if provided.
        """
        if self._encryption_key is None:
            raise ValueError("encryption_key not set")
        if isinstance(data, (bytes, bytearray, memoryview)):
            payload = bytes(data)
        else:
            read = getattr(data, "read", None)
            if not callable(read):
                raise TypeError("data must be bytes-like or expose .read()")
            payload = bytes(read())
        if decrypt:
            # AES-256 wraps a CipherInputStream → tolerant of a bad final block.
            result = _aes_cbc_decrypt(
                self._encryption_key, payload, tolerant_padding=True
            )
        else:
            result = _aes_cbc_encrypt(self._encryption_key, payload)
        if output is not None:
            write = getattr(output, "write", None)
            if callable(write):
                write(result)
        return result

    # ------------------------------------------------------------ internals

    def _decrypt(self, data: bytes, obj_num: int, gen_num: int) -> bytes:
        # Mirror the upstream ``SecurityHandler.encryptData`` dispatch exactly
        # (the single funnel for both encrypt and decrypt). The AES-256 branch
        # is selected by ``useAES && encryptionKey.length == 32`` — NOT by a
        # revision test — so a 32-byte AES key routes to the file-key path and a
        # 16-byte AES key routes to the per-object AES path, regardless of /R.
        file_key = self._encryption_key or b""
        if self._aes and len(file_key) == 32:
            # AES-256: file key directly, no per-object salt. The JCE call site
            # uses a CipherInputStream which silently drops a bad final block
            # rather than raising — mirror that tolerance.
            return _aes_cbc_decrypt(file_key, data, tolerant_padding=True)
        key = self.compute_object_key(obj_num, gen_num)
        if self._aes:
            # AES-128 / per-object (encryptDataAESother): Cipher.update+doFinal
            # raises on bad padding (wrapped as IOException upstream → OSError).
            return _aes_cbc_decrypt(key, data, tolerant_padding=False)
        return _rc4(key, data)

    def _encrypt(self, data: bytes, obj_num: int, gen_num: int) -> bytes:
        file_key = self._encryption_key or b""
        if self._aes and len(file_key) == 32:
            return _aes_cbc_encrypt(file_key, data)
        key = self.compute_object_key(obj_num, gen_num)
        if self._aes:
            return _aes_cbc_encrypt(key, data)
        return _rc4(key, data)


# ----------------------------------------------------------------------------
# Cipher helpers — thin wrappers around ``cryptography`` so the call sites stay
# readable and we have one place to centralize PKCS#7 + 16-byte IV plumbing.


def _rc4(key: bytes, data: bytes) -> bytes:
    # RC4 is a stream cipher: ``finalize()`` never emits bytes, so the single
    # ``update`` is the whole output.
    if len(key) not in _ARC4_KEY_SIZES:
        # The binding only takes some key sizes; PDF allows 1..32 bytes
        # (a 48-bit file key gives 11-byte object keys, PDFBOX-5955).
        return _rc4_cipher_transform(key, data)
    return Cipher(_ARC4(key), None).encryptor().update(data)


def _aes_cbc_decrypt(
    key: bytes, data: bytes, *, tolerant_padding: bool = True
) -> bytes:
    """Decrypt AES-CBC data laid out as ``IV(16) || ciphertext``.

    Mirrors the upstream IV-prefix + PKCS#5 contract of
    ``SecurityHandler.prepareAESInitializationVector`` +
    ``encryptDataAESother`` / ``encryptDataAES256``:

    - **Empty input** (0 bytes): the IV read returns 0, so the whole transform
      is skipped and empty bytes are returned (PDFBox's silent zero-length skip).
    - **Partial IV** (``0 < len(data) < 16``): upstream throws an ``IOException``
      ("AES initialization vector not fully read"); we raise :class:`OSError`
      (the project-wide I/O exception mapping).
    - **IV only / non-block-multiple / bad padding**: behaviour depends on the
      JCE call site upstream:
        * ``tolerant_padding=True`` (AES-256, ``encryptDataAES256`` →
          ``CipherInputStream``): a bad or incomplete final block is silently
          dropped, emitting only the cleanly-decrypted leading blocks.
        * ``tolerant_padding=False`` (AES-128 per-object, ``encryptDataAESother``
          → ``Cipher.update``+``doFinal``): a bad final block raises
          (``IOException`` upstream → :class:`OSError`).
    """
    n = len(data)
    if n == 0:
        return b""
    if n < 16:
        raise OSError(
            "AES initialization vector not fully read: only "
            f"{n} bytes read instead of 16"
        )
    if n == 16:
        # IV present but no ciphertext: the JCE doFinal()/CipherInputStream
        # close on an empty payload yields empty output (no padding to strip).
        return b""
    # Slice the IV / ciphertext through a memoryview: no copy of the body.
    view = memoryview(data)
    dec = Cipher(algorithms.AES(key), modes.CBC(view[:16])).decryptor()
    tail = (n - 16) % 16
    if tail:
        # A non-block-multiple tail can't form a final CBC block.
        if tolerant_padding:
            # CipherInputStream emits only the full blocks it could decrypt and
            # silently drops the incomplete remainder on close.
            return dec.update(view[16 : n - tail])
        raise OSError("AES ciphertext is not a multiple of the block size")
    padded = dec.update(view[16:])
    # PKCS#7 check, identical to ``padding.PKCS7(128).unpadder()``: the last
    # byte p must be 1..16 and the last p bytes must all equal p.
    pad = padded[-1]
    if 0 < pad <= 16 and padded[-pad:] == _PKCS7_BLOCKS[pad]:
        return padded[:-pad]
    if tolerant_padding:
        # CipherInputStream streams out every block via update() but holds
        # the final block for doFinal(); a BadPaddingException there is
        # swallowed, so the caller sees everything EXCEPT the last block.
        return padded[:-16]
    raise OSError("AES padding is invalid")


class _AesCbcStringDecryptor:
    """:func:`_aes_cbc_decrypt` for many strings under one key.

    Creating a ``cryptography`` cipher context costs more than deciphering a
    short string, so one CBC decryptor is reused. Each string is
    ``IV || ciphertext``; feeding its IV through the decryptor as one more
    ciphertext block (output dropped) makes that IV the chaining value, so
    the following blocks decrypt exactly as a fresh context with that IV.
    Only whole blocks are ever fed, so no state is buffered between strings.
    Results, padding handling and errors match :func:`_aes_cbc_decrypt`.
    """

    __slots__ = ("_update", "key")

    def __init__(self, key: bytes) -> None:
        self.key = key
        self._update: Callable[[bytes | bytearray | memoryview], bytes] | None = None

    def decrypt(self, data: bytes, tolerant_padding: bool) -> bytes:
        n = len(data)
        if n == 0:
            return b""
        if n < 16:
            raise OSError(
                "AES initialization vector not fully read: only "
                f"{n} bytes read instead of 16"
            )
        if n == 16:
            return b""
        view = memoryview(data)
        update = self._update
        if update is None:
            # Created on first use, so an invalid key raises here, before
            # the block-size check (the order ``_aes_cbc_decrypt`` has).
            update = Cipher(algorithms.AES(self.key), modes.CBC(view[:16])).decryptor().update
            self._update = update
        else:
            update(view[:16])
        tail = (n - 16) % 16
        if tail:
            if tolerant_padding:
                return update(view[16 : n - tail])
            raise OSError("AES ciphertext is not a multiple of the block size")
        padded = update(view[16:])
        pad = padded[-1]
        if 0 < pad <= 16 and padded[-pad:] == _PKCS7_BLOCKS[pad]:
            return padded[:-pad]
        if tolerant_padding:
            return padded[:-16]
        raise OSError("AES padding is invalid")


def _aes_cbc_encrypt(key: bytes, data: bytes) -> bytes:
    iv = _os.urandom(16)
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    # PKCS#7: 1..16 bytes of value p, identical to ``PKCS7(128).padder()``.
    pad = _PKCS7_BLOCKS[16 - len(data) % 16]
    return b"".join((iv, enc.update(data), enc.update(pad)))


# ``_PKCS7_BLOCKS[p]`` is the PKCS#7 pad of length p (index 0 unused).
_PKCS7_BLOCKS = tuple(bytes((p,)) * p for p in range(17))


# Default secure-random source: a tiny shim with a ``read(n)`` method so
# callers can swap in any compatible RNG via ``set_custom_secure_random``.
class _DefaultSecureRandom:
    """Stand-in for ``java.security.SecureRandom`` backed by ``os.urandom``."""

    def read(self, n: int) -> bytes:
        return _os.urandom(int(n))

    # ``random.Random``-compatible alias for callers that prefer it.
    def randbytes(self, n: int) -> bytes:
        return _os.urandom(int(n))

    def __call__(self, n: int) -> bytes:
        return _os.urandom(int(n))


_DEFAULT_SECURE_RANDOM = _DefaultSecureRandom()


def _is_identity(name: object) -> bool:
    """Return ``True`` if ``name`` refers to the /Identity crypt filter."""
    if name is None:
        return False
    candidates: list[object] = []
    get_name = getattr(name, "get_name", None)
    if callable(get_name):
        with contextlib.suppress(Exception):
            candidates.append(get_name())
    candidates.append(name)
    return any(isinstance(c, str) and c == "Identity" for c in candidates)


# Silence unused-import warning when ``io`` isn't used at module level.
_ = _io


__all__ = ["SecurityHandler"]

_BASE_HOOKS = tuple(SecurityHandler.__dict__[name] for name in _WALK_HOOK_NAMES)
_BASE_DECRYPT_STRING = SecurityHandler.decrypt_string
_BASE_DECRYPT = SecurityHandler._decrypt
_BASE_COMPUTE_OBJECT_KEY = SecurityHandler.compute_object_key
_BASE_GET_ENCRYPTION_KEY = SecurityHandler.get_encryption_key

# Cipher hooks whose instance-level override disables the per-object
# string decipher (the generic ``decrypt_string`` call is used instead).
_DECIPHER_HOOKS = frozenset(
    (
        "decrypt_string",
        "_decrypt",
        "_dispatch_decrypt",
        "compute_object_key",
        "get_encryption_key",
    )
)

# ``_string_cipher`` codes.
_CIPHER_GENERIC = 0
_CIPHER_IDENTITY = 1
_CIPHER_RC4 = 2
_CIPHER_AES_STRICT = 3
_CIPHER_AES_TOLERANT = 4

_SIGNATURE_TYPES = ("Sig", "DocTimeStamp")

# handler type -> is a ``SecurityHandler`` (may take the inlined walk).
_WALK_HANDLER_TYPES: dict[type, bool] = {}


def _walk_dict_values(dictionary: Any) -> Any:
    """Values of an exact COS dictionary the decrypt walk descends into.

    ``None`` for a dictionary holding ``/CF`` (left alone, PDFBOX-2936).
    A signature dictionary's ``/Contents`` is left out. Same checks as the
    generic :meth:`SecurityHandler._decrypt_dictionary`, read from the raw
    item storage; the result is a snapshot, like ``list(entry_set())``.
    """
    items = dictionary._items
    get = items.get
    if get(_N_CF) is not None:
        return None
    contents = get(_N_CONTENTS)
    if contents is None:
        # Without /Contents the signature test cannot change what is walked.
        return tuple(items.values())
    type_val = get(_N_TYPE)
    if type_val is None or type(type_val) is _COSName:
        is_signature = (
            type_val is not None and type_val.get_name() in _SIGNATURE_TYPES
        ) or (
            contents is not None
            and isinstance(contents, _COSString)
            and isinstance(get(_N_BYTE_RANGE), _COSArray)
        )
    else:
        # Any other /Type value: the generic path's exact semantics,
        # including its broad catch (e.g. ``COSDictionary.get_name``
        # needs a key, so calling it bare raises -> not a signature).
        try:
            type_name = (
                getattr(type_val, "get_name", lambda: None)() if type_val else None
            )
            if type_name in _SIGNATURE_TYPES:
                is_signature = True
            else:
                is_signature = isinstance(contents, _COSString) and isinstance(
                    get(_N_BYTE_RANGE), _COSArray
                )
        except Exception:
            is_signature = False
    if is_signature:
        return [
            value for key, value in items.items() if key.get_name() != "Contents"
        ]
    return tuple(items.values())


def _takes_fast_walk(handler: Any) -> bool:
    """Whether :func:`_decrypt_file_object` deciphers an exact
    ``COSDictionary`` / ``COSArray`` with ``handler._walk_tree``.

    That walk only acts on the ``COSString`` values it reaches (and on
    streams or COS subclasses, which a parsed object body holds none of), so
    for a parsed body without strings the call has no effect."""
    walk = _WALK_HANDLER_TYPES.get(type(handler))
    if walk is None:
        walk = issubclass(type(handler), SecurityHandler)
        if len(_WALK_HANDLER_TYPES) < 64:
            _WALK_HANDLER_TYPES[type(handler)] = walk
    return walk and handler._fast_walk()


def _decrypt_file_object(
    handler: Any,
    actual: object,
    obj_num: int,
    gen_num: int,
    encrypt_dict: object = None,
) -> None:
    """Apply ``handler`` to one object read from a direct file offset.

    Mirrors the ``securityHandler.decrypt(parsedObject, objNr, objGenNr)``
    call upstream ``COSParser#parseObjectDynamically`` makes for every
    object parsed at a file offset (never for object-stream members, whose
    container is decrypted instead). A stream gets the lazy body-decrypt
    hook plus a string pass over its dictionary; any other object gets its
    strings decrypted in place. The ``/Encrypt`` dictionary holds key
    material, not ciphertext, and is left alone. Tolerates stub handlers
    that only expose part of the surface.
    """
    if actual is None or actual is encrypt_dict:
        return
    kind = type(actual)
    if (kind is _COSDictionary or kind is _COSArray) and _takes_fast_walk(handler):
        # What ``handler.decrypt`` reaches for these exact types.
        handler._walk_tree(actual, obj_num, gen_num)
        return
    objects_seen = getattr(handler, "_objects_seen", None)
    seen_ids = objects_seen() if callable(objects_seen) else None
    if isinstance(actual, _COSStream):
        if seen_ids is not None and id(actual) in seen_ids:
            return
        actual.set_security_handler(handler, obj_num, gen_num)
        if seen_ids is None:
            return
        # Pre-seed the stream identity so the dictionary walk below does
        # not re-enter the body (owned by the lazy hook just attached).
        seen_ids.add(id(actual))
        decrypt_dict = getattr(handler, "_decrypt_dictionary", None)
        if callable(decrypt_dict):
            decrypt_dict(actual, obj_num, gen_num)
        return
    if seen_ids is None:
        return
    decrypt_dispatch = getattr(handler, "decrypt", None)
    if callable(decrypt_dispatch) and isinstance(
        actual, (_COSDictionary, _COSArray, _COSString)
    ):
        decrypt_dispatch(actual, obj_num, gen_num)


# Key sizes (bytes) the ``cryptography`` ARC4 binding accepts.
_ARC4_KEY_SIZES = frozenset((5, 7, 8, 10, 16, 20, 24, 32))


def _rc4_cipher_transform(key: bytes, data: bytes) -> bytes:
    import io

    from pypdfbox.pdmodel.encryption.rc4_cipher import RC4Cipher

    cipher = RC4Cipher()
    cipher.set_key(key)
    out = io.BytesIO()
    cipher.write(data, out)
    return out.getvalue()
