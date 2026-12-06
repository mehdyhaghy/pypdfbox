import re
from typing import Any, BinaryIO, ClassVar

from .cos_base import COSBase
from .i_cos_visitor import ICOSVisitor


class COSName(COSBase):
    """
    PDF name object (e.g. ``/Type``, ``/Pages``). Names are interned: any
    two ``COSName.get_pdf_name(s)`` calls with the same string return the
    same instance, so equality and ``is`` are interchangeable.

    PDF names are byte strings. ``get_pdf_name(str)`` uses UTF-8 bytes,
    while ``get_pdf_name(bytes)`` preserves parser-supplied raw bytes.
    ``get_name()`` decodes those bytes as UTF-8 and falls back to Latin-1,
    matching PDFBox's ``COSName.getName()`` behavior.
    """

    # Two-tier registry mirroring upstream PDFBox: ``_common_name_map`` holds
    # the predefined static constants and survives ``clear_resources()``;
    # ``_name_map`` holds dynamically-encountered names and is the only map
    # cleared by ``clear_resources()``. See ``COSName.java``.
    _common_name_map: dict[bytes, COSName] = {}
    _name_map: dict[bytes, COSName] = {}

    __slots__ = ("_bytes", "_direct", "_needs_to_be_updated", "_token", "_token_sp")

    _bytes: bytes
    _token: bytes | None
    _token_sp: bytes | None

    # Predefined static constants, bound at module level below.
    TYPE: ClassVar[COSName]
    SUBTYPE: ClassVar[COSName]
    LENGTH: ClassVar[COSName]
    FILTER: ClassVar[COSName]
    ROOT: ClassVar[COSName]
    INFO: ClassVar[COSName]
    ENCRYPT: ClassVar[COSName]
    ID: ClassVar[COSName]
    LINEARIZED: ClassVar[COSName]
    SIZE: ClassVar[COSName]
    PREV: ClassVar[COSName]
    PAGES: ClassVar[COSName]
    PAGE: ClassVar[COSName]
    KIDS: ClassVar[COSName]
    COUNT: ClassVar[COSName]
    PARENT: ClassVar[COSName]
    RESOURCES: ClassVar[COSName]
    MEDIA_BOX: ClassVar[COSName]
    CONTENTS: ClassVar[COSName]
    CATALOG: ClassVar[COSName]
    STRUCT_TREE_ROOT: ClassVar[COSName]
    STM: ClassVar[COSName]
    METADATA: ClassVar[COSName]
    XOBJECT: ClassVar[COSName]
    IMAGE: ClassVar[COSName]
    FORM: ClassVar[COSName]
    A: ClassVar[COSName]
    B: ClassVar[COSName]
    C: ClassVar[COSName]
    D: ClassVar[COSName]
    T: ClassVar[COSName]
    BE: ClassVar[COSName]
    PARAMS: ClassVar[COSName]
    FLATE_DECODE: ClassVar[COSName]
    ASCII85_DECODE: ClassVar[COSName]
    STANDARD_ENCODING: ClassVar[COSName]
    MAC_EXPERT_ENCODING: ClassVar[COSName]
    MAC_ROMAN_ENCODING: ClassVar[COSName]
    WIN_ANSI_ENCODING: ClassVar[COSName]
    FIRST_CHAR: ClassVar[COSName]
    LAST_CHAR: ClassVar[COSName]
    WIDTHS: ClassVar[COSName]
    XREF: ClassVar[COSName]
    INDEX: ClassVar[COSName]
    W: ClassVar[COSName]
    N: ClassVar[COSName]
    FIRST: ClassVar[COSName]
    OBJ_STM: ClassVar[COSName]
    P: ClassVar[COSName]
    V: ClassVar[COSName]
    PERMS: ClassVar[COSName]
    DOCMDP: ClassVar[COSName]
    REFERENCE: ClassVar[COSName]
    SIG_REF: ClassVar[COSName]
    TRANSFORM_METHOD: ClassVar[COSName]
    TRANSFORM_PARAMS: ClassVar[COSName]
    DIGEST_METHOD: ClassVar[COSName]
    DOC_TIME_STAMP: ClassVar[COSName]
    HELV: ClassVar[COSName]
    FONT_DESC: ClassVar[COSName]
    BASE_FONT: ClassVar[COSName]
    ENCODING: ClassVar[COSName]
    DA: ClassVar[COSName]
    Q: ClassVar[COSName]
    FONT: ClassVar[COSName]
    IDENTITY: ClassVar[COSName]

    def __new__(
        cls,
        name: str | bytes | bytearray | memoryview,
        *,
        _static: bool = False,
    ) -> COSName:
        data = cls._coerce_name_bytes(name)
        existing = _common_name_get(data)
        if existing is not None:
            return existing
        existing = _name_get(data)
        if existing is not None:
            return existing
        return cls._create(data, _static)

    def __init__(
        self,
        name: str | bytes | bytearray | memoryview,
        *,
        _static: bool = False,
    ) -> None:
        # All state is set once, in ``_create``: ``__new__`` may return an
        # already-interned instance, which must not be re-initialized.
        pass

    @classmethod
    def _create(cls, data: bytes, static: bool) -> COSName:
        """Build a new name for ``data`` (not yet interned) and register it
        in the static or the dynamic registry."""
        inst = super().__new__(cls)
        COSBase.__init__(inst)
        inst._bytes = data
        # Serialized ``/Name`` token, built on first ``write_pdf``. Safe to
        # cache: ``_bytes`` never changes after construction.
        inst._token = None
        # ``_token`` plus the trailing space separator the writers put after
        # a dictionary key or packed name; built together with ``_token``.
        inst._token_sp = None
        if static:
            cls._common_name_map[data] = inst
        else:
            cls._name_map[data] = inst
        return inst

    @staticmethod
    def _coerce_name_bytes(name: str | bytes | bytearray | memoryview) -> bytes:
        if isinstance(name, str):
            return name.encode("utf-8")
        return bytes(name)

    @classmethod
    def get_pdf_name(cls, name: str | bytes | bytearray | memoryview) -> COSName:
        """Canonical accessor — returns the interned instance."""
        # Hot path (the parser hands over ``bytes``): probe both registries
        # directly, in the same order ``__new__`` does, so an already-interned
        # name costs two dict lookups instead of ``__new__`` + ``__init__``.
        if type(name) is bytes:
            key = name
        elif type(name) is str:
            key = name.encode("utf-8")
        else:
            key = cls._coerce_name_bytes(name)
        inst = _common_name_get(key)
        if inst is None:
            inst = _name_get(key)
            if inst is None:
                return cls._create(key, False)
        return inst

    @property
    def name(self) -> str:
        return self.get_name()

    def get_name(self) -> str:
        # Mirrors upstream 3.0.8 ``COSName.getName()`` (PDFBOX-6178): decode
        # the stored bytes as UTF-8 and, if that yields any U+FFFD (lossy
        # decode, or the bytes literally encode U+FFFD), fall back to
        # ISO-8859-1, which maps every byte to one char without loss.
        text = self._bytes.decode("utf-8", errors="replace")
        if "\ufffd" in text:
            return self._bytes.decode("latin-1")
        return text

    def get_bytes(self) -> bytes:
        return bytes(self._bytes)

    def is_empty(self) -> bool:
        """``True`` if this name is the empty string. Mirrors
        ``COSName.isEmpty()``."""
        return len(self._bytes) == 0

    def write_pdf(self, output: BinaryIO) -> None:
        token = self._token
        if token is None:
            token = b"/" + _NAME_ESCAPE_RE.sub(_escape_name_byte, self._bytes)
            self._token = token
            self._token_sp = token + b" "
        output.write(token)

    def accept(self, visitor: ICOSVisitor) -> Any:
        return visitor.visit_from_name(self)

    def compare_to(self, other: COSName | None) -> int:
        """Lexicographic ordering over unsigned byte values.

        Mirrors ``COSName.compareTo(COSName)``. Unsigned comparison is used so
        that bytes with the high bit set sort after all ASCII bytes, which
        matches the natural PDF byte ordering.
        """
        if other is None:
            return 1
        if self._bytes is other._bytes:
            return 0
        a = self._bytes
        b = other._bytes
        n = min(len(a), len(b))
        for i in range(n):
            diff = a[i] - b[i]
            if diff != 0:
                return diff
        return len(a) - len(b)

    @classmethod
    def clear_resources(cls) -> None:
        """Clear the dynamic interned-name registry. Mirrors the deprecated
        ``COSName.clearResources()``; only the document-specific name map is
        cleared — predefined static constants survive."""
        cls._name_map.clear()

    def equals(self, other: object) -> bool:
        """Mirror Java's ``COSName.equals(Object)`` — byte-array equality
        (PDFBox COSName.java:824-827).

        Two ``COSName`` instances are equal iff their underlying byte
        sequences match. Provided alongside ``__eq__`` so PDFBox-style
        Java callers can keep using the explicit predicate when porting.
        """
        if not isinstance(other, COSName):
            return False
        return self._bytes == other._bytes

    def hash_code(self) -> int:
        """Mirror Java's ``COSName.hashCode()`` — ``Arrays.hashCode(byte[])``
        (PDFBox COSName.java:830-833).

        The Java contract: ``int h = 1; for (byte b : nameBytes) h = 31 * h + b;``
        with ``b`` widened as a *signed* 8-bit value, and the running total
        kept as a signed 32-bit ``int`` (overflow wraps).
        """
        h = 1
        for b in self._bytes:
            # Java widens byte → int as signed (-128..127), so re-sign here.
            signed = b - 256 if b >= 128 else b
            h = (31 * h + signed) & 0xFFFFFFFF
        # Re-sign the 32-bit result, matching Java's signed int return.
        if h >= 0x80000000:
            h -= 0x1_0000_0000
        return h

    def to_string(self) -> str:
        """Mirror Java's ``COSName.toString()`` —
        ``"COSName{" + getName() + "}"`` (PDFBox COSName.java:817-821)."""
        return f"COSName{{{self.get_name()}}}"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, COSName):
            return self._bytes == other._bytes
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self._bytes)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, COSName):
            return NotImplemented
        return self.compare_to(other) < 0

    def __le__(self, other: object) -> bool:
        if not isinstance(other, COSName):
            return NotImplemented
        return self.compare_to(other) <= 0

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, COSName):
            return NotImplemented
        return self.compare_to(other) > 0

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, COSName):
            return NotImplemented
        return self.compare_to(other) >= 0

    def __repr__(self) -> str:
        return f"COSName({self.get_name()!r})"

    def __str__(self) -> str:
        return f"/{self.get_name()}"


# Bound ``get`` of both registries for ``get_pdf_name``'s hot path. The dicts
# are never rebound (``clear_resources`` clears ``_name_map`` in place), so
# these stay valid for the life of the process.
_common_name_get = COSName._common_name_map.get
_name_get = COSName._name_map.get


# Any byte outside the printable allowlist below (A-Z a-z 0-9 and
# ``+ - _ @ * $ ; .``). ``write_pdf`` escapes a whole name in one ``re.sub``
# pass; kept in sync with ``_is_printable_name_byte``.
_NAME_ESCAPE_RE = re.compile(rb"[^A-Za-z0-9+\-_@*$;.]")


def _escape_name_byte(match: re.Match[bytes]) -> bytes:
    return b"#%02X" % match.group()[0]


def _is_printable_name_byte(b: int) -> bool:
    return (
        (0x41 <= b <= 0x5A)
        or (0x61 <= b <= 0x7A)
        or (0x30 <= b <= 0x39)
        or b in (0x2B, 0x2D, 0x5F, 0x40, 0x2A, 0x24, 0x3B, 0x2E)
    )


def _static_name(value: str) -> COSName:
    """Build and intern a predefined static-constant ``COSName`` whose
    interned slot lives in ``_common_name_map`` so it survives
    ``clear_resources()``. Mirrors upstream's ``new COSName(String)``
    private constructor with ``staticValue=true``."""
    return COSName(value, _static=True)


# A small starter set of predefined names. The full PDFBox catalog has
# hundreds; we'll grow this organically as each consuming module needs
# them. Anything not predefined can be obtained via
# ``COSName.get_pdf_name(...)`` — it is interned the first time it is seen.
COSName.TYPE = _static_name("Type")
COSName.SUBTYPE = _static_name("Subtype")
COSName.LENGTH = _static_name("Length")
COSName.FILTER = _static_name("Filter")
COSName.ROOT = _static_name("Root")
COSName.INFO = _static_name("Info")
COSName.ENCRYPT = _static_name("Encrypt")
COSName.ID = _static_name("ID")
COSName.LINEARIZED = _static_name("Linearized")
COSName.SIZE = _static_name("Size")
COSName.PREV = _static_name("Prev")
COSName.PAGES = _static_name("Pages")
COSName.PAGE = _static_name("Page")
COSName.KIDS = _static_name("Kids")
COSName.COUNT = _static_name("Count")
COSName.PARENT = _static_name("Parent")
COSName.RESOURCES = _static_name("Resources")
COSName.MEDIA_BOX = _static_name("MediaBox")
COSName.CONTENTS = _static_name("Contents")
COSName.CATALOG = _static_name("Catalog")
COSName.STRUCT_TREE_ROOT = _static_name("StructTreeRoot")
# Marked-content reference /Stm (PDF 32000-1 Table 324, PDFBOX-6301).
COSName.STM = _static_name("Stm")
COSName.METADATA = _static_name("Metadata")
# XObject + Image subtypes (PDF 32000-1 §8.8) — referenced by
# ``WriteDecodedDoc.process_object`` to skip image streams when the
# ``-skipImages`` flag is set.
COSName.XOBJECT = _static_name("XObject")
COSName.IMAGE = _static_name("Image")
COSName.FORM = _static_name("Form")
# Single-letter / short names referenced by upstream tests and a handful of
# PDF spec-defined keys. Keep this list minimal — grow on demand.
COSName.A = _static_name("A")
COSName.B = _static_name("B")
COSName.C = _static_name("C")
COSName.D = _static_name("D")
COSName.T = _static_name("T")
COSName.BE = _static_name("BE")
COSName.PARAMS = _static_name("Params")
COSName.FLATE_DECODE = _static_name("FlateDecode")
COSName.ASCII85_DECODE = _static_name("ASCII85Decode")
COSName.STANDARD_ENCODING = _static_name("StandardEncoding")
COSName.MAC_EXPERT_ENCODING = _static_name("MacExpertEncoding")
COSName.MAC_ROMAN_ENCODING = _static_name("MacRomanEncoding")
COSName.WIN_ANSI_ENCODING = _static_name("WinAnsiEncoding")
COSName.FIRST_CHAR = _static_name("FirstChar")
COSName.LAST_CHAR = _static_name("LastChar")
COSName.WIDTHS = _static_name("Widths")
# Xref-stream / object-stream constants used by the parser & writer.
COSName.XREF = _static_name("XRef")
COSName.INDEX = _static_name("Index")
COSName.W = _static_name("W")
COSName.N = _static_name("N")
COSName.FIRST = _static_name("First")
COSName.OBJ_STM = _static_name("ObjStm")
# Digital-signature / DocMDP permission-dictionary keys (PDF 32000-1 §12.8).
COSName.P = _static_name("P")
COSName.V = _static_name("V")
COSName.PERMS = _static_name("Perms")
COSName.DOCMDP = _static_name("DocMDP")
COSName.REFERENCE = _static_name("Reference")
COSName.SIG_REF = _static_name("SigRef")
COSName.TRANSFORM_METHOD = _static_name("TransformMethod")
COSName.TRANSFORM_PARAMS = _static_name("TransformParams")
COSName.DIGEST_METHOD = _static_name("DigestMethod")
COSName.DOC_TIME_STAMP = _static_name("DocTimeStamp")
# Form-resources convenience names (Helvetica is the AcroForm fallback font).
COSName.HELV = _static_name("Helv")
# Font-dictionary keys (PDF 32000-1 §9.6.2).
COSName.FONT_DESC = _static_name("FontDescriptor")
COSName.BASE_FONT = _static_name("BaseFont")
COSName.ENCODING = _static_name("Encoding")
# Form-widget appearance keys (PDF 32000-1 §12.7.4).
COSName.DA = _static_name("DA")
COSName.Q = _static_name("Q")
# Generic font-dictionary keys (PDF 32000-1 §9.5).
COSName.FONT = _static_name("Font")
# CIDFont / Type0-font CMap predefined values (PDF 32000-1 §9.7.5.2).
COSName.IDENTITY = _static_name("Identity")
