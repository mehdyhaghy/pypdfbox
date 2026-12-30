import contextlib
import logging
import operator
import re
from collections.abc import Callable
from typing import Any, ClassVar, Literal, cast

from pypdfbox.cos import (
    COSArray,
    COSBase,
    COSBoolean,
    COSDictionary,
    COSDocument,
    COSFloat,
    COSInteger,
    COSName,
    COSNull,
    COSNumber,
    COSObject,
    COSObjectKey,
    COSStream,
    COSString,
)
from pypdfbox.cos.cos_float import _parsed_real
from pypdfbox.cos.cos_integer import _cache_get as _cos_integer_cache_get
from pypdfbox.cos.cos_name import _common_name_get, _name_get
from pypdfbox.io import (
    RandomAccessRead,
    RandomAccessReadBuffer,
    RandomAccessReadBufferedFile,
    RandomAccessReadMemoryMapped,
    RandomAccessReadMemoryMappedFile,
)

from .base_parser import _FAST_MAX_DIGITS, BaseParser, _MatchAt
from .base_parser import _FAST_WS as _FAST_WS_MATCH
from .parse_error import PDFParseError

_LOG = logging.getLogger(__name__)

# One ``read_int`` + ``skip_whitespace`` + ``read_int`` of an object stream's
# header pair, built from the reader's own fast-path patterns. Possessive
# quantifiers keep each digit run maximal, as in the separate reads.
_FAST_OBJSTM_PAIR = re.compile(
    rb"([+-]?+[0-9]++)"
    + _FAST_WS_MATCH.__self__.pattern  # type: ignore[attr-defined]
    + rb"([+-]?+[0-9]++)"
).match

# ---------------------------------------------------------------------------
# Buffer-scanning fast path for ``COSParser.parse_direct_object``.
#
# The byte-at-a-time tokenizer below is the reference implementation. The fast
# path scans a ``bytes`` window of the source with compiled regexes instead of
# one ``read()`` / ``peek()`` call per byte, but only for token shapes whose
# result it can reproduce exactly. Every other leaf token (escaped or nested
# literal strings, hex strings with stray bytes, names with ``#`` escapes,
# exponent-shaped numbers, misspelt keywords) is handed to the very same slow
# method the reference dispatcher would call, positioned at the same byte. Any
# structural anomaly (EOF, a stray byte where a name or value must start, a
# broken ``>>``, the nesting limit) abandons the fast attempt and re-parses the
# whole object with the reference code, so error recovery and error messages
# are unchanged. The only side effects performed before such a restart are
# object-pool lookups and name interning, which the reference parse repeats in
# the same order.
# ---------------------------------------------------------------------------

# ``BaseParser.skip_whitespace``: PDF whitespace plus ``%`` comments, where a
# comment runs to EOF or through one CR, LF or CRLF. The patterns that are
# embedded in larger ones use possessive quantifiers: the byte readers never
# give bytes back, so a backtracking match (``120 R`` read as ``1`` ``20 R``,
# or a comment cut short) would not be the reference tokenization.
_FP_WS_PATTERN = rb"(?:[\x00\t\n\x0c\r ]++|%[^\r\n]*+(?:\r\n?+|\n)?+)*+"
_FP_WS = cast("_MatchAt", re.compile(_FP_WS_PATTERN).match)
# ``BaseParser.read_name_bytes`` without ``#`` escapes: everything up to an
# ``is_end_of_name`` byte. A following ``#`` sends the name to the slow reader.
_FP_NAME_PATTERN = rb"/([^\x00\t\n\x0c\r ()<>\[\]/%#]*+)"
_FP_NAME = cast("_MatchAt", re.compile(_FP_NAME_PATTERN).match)
# The same with well-formed ``#XX`` hex escapes, decoded by
# ``_fp_escaped_name``. A ``#`` left after the match (a malformed escape, or
# one cut by the window end) still goes to the slow reader.
_FP_ESCAPED_NAME_PATTERN = (
    rb"/((?:[^\x00\t\n\x0c\r ()<>\[\]/%#]++|#[0-9A-Fa-f]{2})*+)"
)
_FP_ESCAPED_NAME = cast("_MatchAt", re.compile(_FP_ESCAPED_NAME_PATTERN).match)
# A flat array of numbers and ``<int> <int> R`` references only, separated by
# PDF whitespace other than NUL (no comments), captured without its brackets
# (group 1 of ``_FP_FLAT_ARRAY``). Such an array reads, item by item, exactly
# as ``bytes.split()`` cuts it (the one extra byte ``split`` cuts at, VT,
# cannot occur): a reference is a token triple ending in ``R`` (the only place
# an ``R`` can occur), every other token a number, a real when it holds a
# ``.``. Digit runs are capped at ``_FP_MAX_DIGITS``; longer ones take the
# general path. See ``COSParser._fp_flat_array``.
_FP_SEP = rb"[\t\n\x0c\r ]"
# PDF whitespace without comments.
_FP_SIMPLE_WS = rb"[\x00\t\n\x0c\r ]*+"
_FP_FLAT_ITEM = (
    rb"(?:[0-9]{1,4000}+" + _FP_SEP + rb"++[0-9]{1,4000}+" + _FP_SEP + rb"++R"
    + rb"|[+-]?+(?:[0-9]{1,4000}+(?:\.[0-9]*+)?+|\.[0-9]++))"
)
_FP_FLAT_ARRAY_PATTERN = (
    rb"\[(" + _FP_SEP + rb"*+(?:" + _FP_FLAT_ITEM + rb"(?:" + _FP_SEP + rb"++"
    + _FP_FLAT_ITEM + rb")*+" + _FP_SEP + rb"*+)?+)\]"
)
_FP_FLAT_ARRAY = re.compile(_FP_FLAT_ARRAY_PATTERN).match
# The common dictionary values and array elements in one match, each only in
# a shape whose reference reading is unambiguous:
#
# * groups 1-2: ``<int> <int> R`` whose ``R`` is followed by a non-regular
#   byte (exactly when ``read_keyword`` returns ``R``);
# * group 3: a name followed by a byte other than ``#``;
# * group 4: a real (``.`` but no exponent) followed by a byte that does not
#   extend it;
# * group 5: an integer the reference lookahead rejects: its next
#   non-whitespace byte is not a digit (and it does not continue as a real),
#   or the integer after it is not followed by an ``R``;
# * group 6: a literal string without parentheses, backslashes or CR;
# * group 7: a hex string of hex digits and the whitespace bytes
#   ``read_hex_string`` skips (``_FP_HEX``);
# * group 8: the body of a flat array (``_FP_FLAT_ARRAY``);
# * group 9: ``true``, ``false`` or ``null`` followed by a non-regular byte;
# * group 10: a name with well-formed ``#XX`` escapes (``_FP_ESCAPED_NAME``)
#   followed by a byte other than ``#``.
#
# The whitespace inside these patterns is ``_FP_SIMPLE_WS``: no comments. A
# ``%`` where the reference reader would skip a comment makes the match fail
# (the integer lookahead refuses a ``%`` for this reason), and the token is
# then read by the general path, which does skip comments.
#
# Every alternative but the arrays and strings needs a byte after its token,
# so a token that touches the end of the window never matches here and takes
# the general path (a closed bracket or delimiter is complete as it stands).
_FP_SIMPLE_VALUE_PATTERN = (
    rb"(?:([+-]?[0-9]++)" + _FP_SIMPLE_WS + rb"([0-9]++)" + _FP_SIMPLE_WS
    + rb"R(?=[\x00\t\n\x0c\r ()<>\[\]{}/%])"
    + rb"|" + _FP_NAME_PATTERN + rb"(?=[^#])"
    + rb"|([+-]?(?:[0-9]++\.[0-9]*+|\.[0-9]++))(?=[^.eE])"
    + rb"|([+-]?[0-9]++)(?=" + _FP_SIMPLE_WS + rb"(?:[^0-9.eE%]|[0-9]++"
    + _FP_SIMPLE_WS + rb"[^R%]))"
    + rb"|\(([^()\\\r]*+)\)"
    + rb"|<([0-9A-Fa-f \n\t\r\x08\x0c]*+)>"
    + rb"|" + _FP_FLAT_ARRAY_PATTERN
    + rb"|(true|false|null)(?=[\x00\t\n\x0c\r ()<>\[\]{}/%])"
    + rb"|" + _FP_ESCAPED_NAME_PATTERN + rb"(?=[^#]))"
)
# One dictionary entry: whitespace, the key (group 1), whitespace, then a
# simple value (groups 2-11, the groups above shifted by one).
_FP_DICT_ENTRY = re.compile(
    _FP_SIMPLE_WS + _FP_NAME_PATTERN + rb"(?=[^#])" + _FP_SIMPLE_WS
    + _FP_SIMPLE_VALUE_PATTERN
).match
# One array element: whitespace, then a simple value (groups 1-10).
_FP_ARRAY_ITEM = re.compile(_FP_SIMPLE_WS + _FP_SIMPLE_VALUE_PATTERN).match
# ``BaseParser.read_number`` without an exponent. The byte after the match is
# checked separately: ``.``, ``e`` or ``E`` there means a shape the regex does
# not model, so the token goes to the slow reader.
_FP_NUMBER = re.compile(rb"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)").match
_FP_DIGITS = cast("_MatchAt", re.compile(rb"[0-9]+").match)
_FP_KEYWORD = re.compile(rb"true|false|null").match
# ``BaseParser.read_literal_string`` for a string with no parentheses,
# backslashes or CR (read as LF): the first ``)`` closes it (``check_for_end_of_string(0)`` is a
# no-op at depth zero).
_FP_LITERAL = re.compile(rb"\(([^()\\\r]*)\)").match
# ``BaseParser.read_hex_string`` for a string holding only hex digits and the
# whitespace bytes it skips (space, LF, HT, CR, BS, FF).
_FP_HEX = re.compile(rb"<([0-9A-Fa-f \n\t\r\x08\x0c]*)>").match
_FP_HEX_WS = b" \n\t\r\x08\x0c"
# Bytes that end a keyword (``read_keyword`` stops at a non-regular byte).
_FP_NON_REGULAR = frozenset(b"\x00\t\n\x0c\r ()<>[]{}/%")
# Bytes after a clean number token that the regex does not model.
_FP_NUMBER_TAIL = frozenset(b".eE")
_FP_NUMBER_START = frozenset(b"+-.0123456789")
# Longest digit run converted directly; CPython refuses ``int()`` on strings
# beyond ``sys.get_int_max_str_digits()`` (4300 by default), which the slow
# reader turns into a parse error.
_FP_MAX_DIGITS = 4000
# ``COSNumber.get`` maps an integer literal inside Java's ``long`` range to
# ``COSInteger.get(value)``; outside it, to the out-of-range sentinels.
_FP_LONG_MIN = -(1 << 63)
_FP_LONG_MAX = (1 << 63) - 1
# Source types whose ``seek`` / ``read_into`` give random access to the bytes
# with no side effects. ``RandomAccessReadBuffer`` exposes its whole backing
# ``bytes`` object directly; the file-backed readers are read in windows.
_FP_WINDOW_SOURCES = (
    RandomAccessReadBufferedFile,
    RandomAccessReadMemoryMapped,
    RandomAccessReadMemoryMappedFile,
)
_FP_FIRST_WINDOW = 4096
_FP_MAX_WINDOW = 1 << 26


_FP_KEYWORDS: dict[bytes, COSBase] = {
    b"true": COSBoolean.TRUE,
    b"false": COSBoolean.FALSE,
    b"null": COSNull.NULL,
}
# Hot-path bindings for the fast path.
_cget = _common_name_get
_nget = _name_get
_get_name = COSName.get_pdf_name
_int_cache_get = _cos_integer_cache_get
_new_array = COSArray._new_parsed
_new_dictionary = COSDictionary._new_parsed


def _fp_unescape_name(body: bytes) -> bytes:
    """Decode the ``#XX`` escapes of a name body ``_FP_ESCAPED_NAME``
    matched, as ``read_name_bytes`` does."""
    parts = body.split(b"#")
    return parts[0] + b"".join(
        [bytes((int(part[:2], 16),)) + part[2:] for part in parts[1:]]
    )


def _fp_hex_string(body: bytes) -> COSString:
    """The ``COSString`` ``_read_cos_hex_string`` builds for a hex string
    whose body (between the angle brackets) matched ``_FP_HEX``."""
    digits = body.translate(None, _FP_HEX_WS)
    if len(digits) % 2:
        digits += b"0"
    return COSString(bytes.fromhex(digits), True)


def _fp_integer(token: bytes) -> COSBase:
    """``COSNumber.get`` for a ``[+-]?[0-9]+`` literal (as the reference
    ``_wrap_number`` calls it), skipping its string re-validation for the
    common in-range case."""
    value = int(token)
    if _FP_LONG_MIN <= value <= _FP_LONG_MAX:
        return COSInteger.get(value)
    return COSNumber.get(token.decode("ascii"))


class _FastNeedMore(Exception):
    """The fast path reached the end of its window before the source EOF."""


class _FastAbort(Exception):
    """The fast path met input it does not model; use the reference parser."""


class COSParser(BaseParser):
    """
    Builds ``COSBase`` objects from the token stream produced by
    ``BaseParser``. Mirrors `org.apache.pdfbox.pdfparser.COSParser` for
    the direct-object / array / dictionary / indirect-reference subset.

    Stream bodies with a direct ``/Length`` are handled here; indirect
    ``/Length`` resolution, full document xref walking, and lazy object
    loading live in ``PDFParser``.

    Usage:
        parser = COSParser(source, document=doc)  # document is optional
        obj = parser.parse_direct_object()
    """

    # System-property name controlling how many trailing bytes of a PDF
    # source are scanned for the ``%%EOF`` / ``startxref`` markers.
    # Mirrors upstream ``COSParser.SYSPROP_EOFLOOKUPRANGE``. The pypdfbox
    # parser does not consult ``System.getProperty`` (Java-only); the
    # constant exists for downstream callers reading PDFBox-style config.
    SYSPROP_EOFLOOKUPRANGE: ClassVar[str] = (
        "org.apache.pdfbox.pdfparser.nonSequentialPDFParser.eofLookupRange"
    )

    # Default trailing byte count scanned for ``%%EOF`` and the ``startxref``
    # offset. Mirrors upstream ``COSParser.DEFAULT_TRAIL_BYTECOUNT`` (which
    # is private upstream but exposed here for parity-test access — same
    # 2048-byte default).
    DEFAULT_TRAIL_BYTECOUNT: ClassVar[int] = 2048

    # Marker character arrays used by upstream's brute-force scanners.
    # Mirrors ``COSParser.EOF_MARKER`` / ``COSParser.OBJ_MARKER`` — kept
    # as ``bytes`` since pypdfbox sources are byte streams.
    EOF_MARKER: ClassVar[bytes] = b"%%EOF"
    OBJ_MARKER: ClassVar[bytes] = b"obj"

    # Header markers + default versions. Mirrors upstream
    # ``COSParser.PDF_HEADER`` / ``FDF_HEADER`` / ``PDF_DEFAULT_VERSION`` /
    # ``FDF_DEFAULT_VERSION``. The defaults apply when a PDF document
    # advertises a header marker but no version digits — upstream falls
    # back to ``1.4`` for PDFs and ``1.0`` for FDFs.
    PDF_HEADER: ClassVar[str] = "%PDF-"
    FDF_HEADER: ClassVar[str] = "%FDF-"
    PDF_DEFAULT_VERSION: ClassVar[str] = "1.4"
    FDF_DEFAULT_VERSION: ClassVar[str] = "1.0"

    # Keyword markers used by xref-locator helpers. Mirrors upstream
    # ``COSParser.XREF_TABLE`` / ``COSParser.STARTXREF`` (which are
    # ``char[]`` upstream — bytes here for parity with our byte sources).
    XREF_TABLE_MARKER: ClassVar[bytes] = b"xref"
    STARTXREF_MARKER: ClassVar[bytes] = b"startxref"

    # End-of-object markers. Mirrors upstream
    # ``COSParser.ENDSTREAM`` / ``COSParser.ENDOBJ`` byte arrays used by
    # the stream-body terminator scan.
    ENDSTREAM_MARKER: ClassVar[bytes] = b"endstream"
    ENDOBJ_MARKER: ClassVar[bytes] = b"endobj"

    # Lower bound for the byte offset at which a brute-force xref scan
    # may legitimately find a match. Mirrors upstream
    # ``COSParser.MINIMUM_SEARCH_OFFSET`` (= 6 — i.e. shorter than
    # ``%PDF-x.y`` so the scan never drifts into the header).
    MINIMUM_SEARCH_OFFSET: ClassVar[int] = 6

    # Buffer length used by the stream-body / endstream-scan helpers.
    # Mirrors upstream ``COSParser.STRMBUFLEN`` (= 2048 bytes).
    STRMBUFLEN: ClassVar[int] = 2048

    # Origin document state the fast path links every array and dictionary
    # it builds to, or ``None``. Set by the lazy object loader around the
    # parse of an object it returns to ``COSObject.get_object``, whose
    # ``dereference_child`` would link the whole parsed tree to that state
    # right after (see ``PDFParser._load_compressed_object``).
    _fp_origin: Any = None
    # When a list, the fast path appends the update state of every array and
    # dictionary it builds (see ``PDFParser._offset_loader``).
    _fp_states: list[Any] | None = None
    # Set whenever the fast path builds a ``COSString`` (callers reset it).
    _fp_saw_string: bool = False

    def __init__(
        self, source: RandomAccessRead, document: COSDocument | None = None
    ) -> None:
        super().__init__(source)
        self._document = document
        # Trailing /XRef byte offset for the source. Mirrors upstream
        # ``COSParser`` private state behind ``getXrefOffset`` /
        # ``setXrefOffset`` accessors. ``-1`` means "not yet recorded".
        self._xref_offset: int = -1
        # Lenient parsing toggle. Mirrors upstream
        # ``COSParser.setLenient`` / ``isLenient``. The pypdfbox tokenizer
        # is already permissive — the flag is exposed for API parity and
        # stored only; no behaviour branches off it yet.
        self._lenient: bool = True
        # Number of trailing bytes scanned for ``%%EOF``. Mirrors upstream
        # ``COSParser.readTrailBytes``. Configurable via
        # :meth:`set_eof_lookup_range`.
        self._read_trail_bytes: int = self.DEFAULT_TRAIL_BYTECOUNT
        # Length of the source at construction time. Mirrors upstream
        # ``COSParser.fileLen``.
        try:
            self._file_len: int = source.length()
        except Exception:  # length() is best-effort here
            self._file_len = -1
        # Latches set by upstream's xref-recovery path. We don't drive
        # them automatically (the recovery walker lives in ``PDFParser``)
        # but mirror the protected fields so callers reading state via
        # ``isInitialParseDone`` / ``isTrailerWasRebuild`` find them.
        self._initial_parse_done: bool = False
        self._trailer_was_rebuild: bool = False
        # Optional lenient fallback for a referenced key the consolidated xref
        # does not carry as a usable in-use entry (a free slot, or a key
        # beyond the table) whose ``n g obj`` body is nonetheless present in
        # the file. ``PDFParser`` installs a brute-force resolver here in
        # lenient mode (mirrors upstream COSParser.parseObjectDynamically's
        # bfSearchForObjects fallback). ``None`` means no recovery (strict).
        self._missing_object_resolver: (
            Callable[[COSObjectKey], COSBase | None] | None
        ) = None
        # Brute-force recovery latches. Upstream's ``BruteForceParser`` computes
        # the ``n g obj`` offset map and the raw-source snapshot once and reuses
        # them (``bfSearchForObjectsFound`` / the shared ``source``); the scan is
        # a pure function of the source bytes, which are immutable for a parser's
        # lifetime (repairs mutate the in-memory pool / xref table, never the
        # source). Both are computed lazily on first brute-force scan and reused,
        # so a missing key or a repeated recovery no longer re-sweeps the whole
        # file. ``None`` means "not yet computed".
        self._bf_objects_cache: dict[COSObjectKey, int] | None = None
        self._all_bytes_cache: bytes | None = None
        # Upstream ``BruteForceParser.bfSearchXRefTablesOffsets`` /
        # ``bfSearchXRefStreamsOffsets`` (PDFBOX-6390): the xref tables and
        # streams found by :meth:`bf_search_for_xref`, searched for once; an
        # offset is removed once it was used to fix a reference.
        self._bf_search_xref_tables_offsets: list[int] | None = None
        self._bf_search_xref_streams_offsets: list[int] | None = None
        # Upstream ``BruteForceParser.bfSearchTriggered`` /
        # ``bfSearchCOSObjectKeyOffsets``: the byte-exact ``bfSearchForObjects``
        # result served by :meth:`get_bf_cos_object_offsets`.
        self._bf_search_triggered: bool = False
        self._bf_cos_object_offsets: dict[COSObjectKey, int] = {}

    def set_missing_object_resolver(
        self, resolver: Callable[[COSObjectKey], COSBase | None] | None
    ) -> None:
        """Install (or clear) the lenient free/missing-key resolution
        fallback. ``None`` disables recovery. See
        :meth:`parse_object_dynamically`."""
        self._missing_object_resolver = resolver

    @property
    def document(self) -> COSDocument | None:
        return self._document

    # ---------- top-level dispatch ----------

    def parse_direct_object(
        self,
        *,
        allow_indirect_reference: bool = True,
    ) -> COSBase:
        """Parse one direct object (or an indirect reference, returned as
        an unresolved ``COSObject``). Whitespace is consumed first.

        ``allow_indirect_reference=False`` mirrors the top-level
        ``COSParser.parseFileObject`` call to ``parseDirObject``: a malformed
        indirect object whose body starts ``n g R`` is parsed as the first
        number. Array and dictionary value parsers keep the default and
        recognize the full indirect-reference token sequence.

        Like upstream ``parseDirObject``, the call counts against
        ``MAX_RECURSION_DEPTH`` (see ``BaseParser``); the count stays raised
        only while a nested array or dictionary is read.
        """
        if self._recursion_depth >= self.MAX_RECURSION_DEPTH:
            raise self._max_recursion_error()
        if self._fast_path_applies():
            result = self._fast_parse_direct_object(allow_indirect_reference)
            if result is not None:
                return result
        return self._parse_direct_object_reference(allow_indirect_reference)

    def _parse_direct_object_at(self, position: int) -> COSBase:
        """``seek(position)`` followed by :meth:`parse_direct_object`.

        Over a ``RandomAccessReadBuffer`` (an object stream's decoded body)
        the buffer-scanning fast path runs on the buffer directly, as
        ``_fast_parse_direct_object`` would after the seek; whatever it does
        not handle goes through the same seek and reference parse."""
        src = self._src
        if (
            type(src) is RandomAccessReadBuffer
            and _FP_APPLIES.get(type(self))
            and not src._closed
            and 0 <= position <= src._length
            and self._recursion_depth < self.MAX_RECURSION_DEPTH
        ):
            bio = src._buf
            data = bio.getvalue()
            depth = self._recursion_depth
            try:
                obj, i = self._fp_value(data, position, len(data), True, 0, True)
            except (_FastNeedMore, _FastAbort, RecursionError):
                self._recursion_depth = depth
                src.seek(position)
                return self._parse_direct_object_reference(True)
            except BaseException:
                self._recursion_depth = depth
                raise
            bio.seek(i)
            return obj
        src.seek(position)
        return self.parse_direct_object()

    def _parse_direct_object_reference(
        self, allow_indirect_reference: bool
    ) -> COSBase:
        """The reference (byte-at-a-time) part of :meth:`parse_direct_object`."""
        self.skip_whitespace()
        b = self.peek_byte()
        if b == RandomAccessRead.EOF:
            raise PDFParseError("unexpected EOF in object stream", position=self.position)
        # Dispatch by the first byte of the object.
        if b == 0x3C:  # '<' — could be '<<' (dict) or '<' (hex string)
            second = self._peek_two_bytes()[1]
            if second == 0x3C:
                # Inline dictionaries are direct objects (upstream
                # COSParser.parseDirObject -> parseCOSDictionary(true), Java
                # line 1072). The top-level indirect-object body is reset to
                # not-direct by the loader (see PDFParser._load_*).
                self._recursion_depth += 1
                try:
                    return self.parse_cos_dictionary(is_direct=True)
                finally:
                    self._recursion_depth -= 1
            return self._read_cos_hex_string()
        if b == 0x28:  # '('
            return self._read_cos_literal_string()
        if b == 0x2F:  # '/'
            return COSName.get_pdf_name(self.read_name_bytes())
        if b == 0x5B:  # '['
            self._recursion_depth += 1
            try:
                return self.parse_cos_array()
            finally:
                self._recursion_depth -= 1
        if b in (0x2B, 0x2D, 0x2E) or self.is_digit(b):
            if not allow_indirect_reference:
                start = self.position
                return self._wrap_number(self.read_number(), start)
            return self._parse_number_or_indirect_reference()
        if b in (0x74, 0x66, 0x6E):  # 't', 'f', 'n' — true / false / null
            return self._parse_keyword_value()
        raise PDFParseError(
            f"unexpected byte {b:#04x} ({chr(b)!r}) at start of object",
            position=self.position,
        )

    # ---------- buffer-scanning fast path ----------
    #
    # See the module-level notes above ``_FP_WS``. The ``_fp_*`` methods take
    # the window ``data`` (source bytes from absolute offset ``base``), the
    # index ``i`` into it, ``n == len(data)`` and ``eof`` (whether the window
    # ends at the source EOF), and return ``(object, index_after_object)``.

    def _fast_path_applies(self) -> bool:
        """Whether this parser runs the reference dispatch unchanged. A
        subclass that replaces any method the fast path stands in for, as
        ``PDFStreamParser`` does, keeps the reference code. Decided once per
        parser class, like ``BaseParser``'s own fast-path switch: the
        attribute comparison costs more than many of the objects it
        guards."""
        cls = type(self)
        applies = _FP_APPLIES.get(cls)
        if applies is None:
            applies = _FP_APPLIES[cls] = _FP_GUARD(cls) == _FP_REFERENCE
        if not applies:
            return False
        src_type = type(self._src)
        return src_type is RandomAccessReadBuffer or src_type in _FP_WINDOW_SOURCES

    def _fast_parse_direct_object(
        self, allow_indirect_reference: bool
    ) -> COSBase | None:
        """Parse one object from a byte window. Returns ``None`` (with the
        source back at its starting position) when the reference parser must
        handle the object instead."""
        src = self._src
        start = src.get_position()
        depth = self._recursion_depth
        size = _FP_FIRST_WINDOW
        while True:
            if type(src) is RandomAccessReadBuffer:
                data = src._buf.getvalue()
                base = 0
                eof = True
                clamped = True
            else:
                remaining = src.length() - start
                if type(src) is RandomAccessReadBufferedFile:
                    # Stay one byte short of EOF so ``BufferedReader`` keeps
                    # its buffer (see ``BaseParser._fast_chunk``); an object
                    # that runs into the last byte takes the reference path.
                    remaining -= 1
                    clamped = size >= remaining
                    eof = False
                else:
                    clamped = False
                    eof = size >= remaining
                buf = bytearray(max(min(size, remaining), 0))
                got = src.read_into(buf) if buf else 0
                if got < len(buf):
                    # The file shrank underneath us; let the reference path
                    # deal with it.
                    src.seek(start)
                    return None
                data = bytes(buf)
                base = start
                src.seek(start)
            try:
                obj, i = self._fp_value(
                    data, start - base, len(data), eof, base,
                    allow_indirect_reference,
                )
            except _FastNeedMore:
                self._recursion_depth = depth
                src.seek(start)
                if size >= _FP_MAX_WINDOW or clamped:
                    return None
                size *= 8
                continue
            except (_FastAbort, RecursionError):
                self._recursion_depth = depth
                src.seek(start)
                return None
            except BaseException:
                self._recursion_depth = depth
                raise
            src.seek(base + i)
            return obj

    def _fp_slow(
        self, method: Callable[[], COSBase], i: int, n: int, eof: bool, base: int
    ) -> tuple[COSBase, int]:
        """Run the reference leaf reader ``method`` at window index ``i``."""
        src = self._src
        src.seek(base + i)
        obj = method()
        if type(obj) is COSString:
            self._fp_saw_string = True
        j = src.get_position() - base
        if j > n and not eof:
            raise _FastNeedMore
        return obj, j

    def _fp_value(
        self,
        data: bytes,
        i: int,
        n: int,
        eof: bool,
        base: int,
        allow_ref: bool,
    ) -> tuple[COSBase, int]:
        """Mirror of the :meth:`parse_direct_object` dispatch."""
        m: re.Match[bytes] | None
        i = _FP_WS(data, i).end()
        if i >= n:
            if eof:
                raise _FastAbort
            raise _FastNeedMore
        c = data[i]
        if c == 0x2F:  # '/'
            m = _FP_NAME(data, i)
            k = m.end()
            if k >= n:
                if not eof:
                    raise _FastNeedMore
            elif data[k] == 0x23:  # '#' escape
                return self._fp_escaped_name(data, i, n, eof, base)
            return COSName.get_pdf_name(m.group(1)), k
        if c in _FP_NUMBER_START:
            return self._fp_number(data, i, n, eof, base, allow_ref)
        if c == 0x3C:  # '<'
            if i + 1 >= n:
                if eof:
                    raise _FastAbort
                raise _FastNeedMore
            if data[i + 1] == 0x3C:
                return self._fp_dictionary(data, i, n, eof, base, True)
            m = _FP_HEX(data, i)
            if m is None:
                return self._fp_slow(self._read_cos_hex_string, i, n, eof, base)
            self._fp_saw_string = True
            return _fp_hex_string(m.group(1)), m.end()
        if c == 0x5B:  # '['
            return self._fp_array(data, i, n, eof, base)
        if c == 0x28:  # '('
            m = _FP_LITERAL(data, i)
            if m is None:
                return self._fp_slow(self._read_cos_literal_string, i, n, eof, base)
            self._fp_saw_string = True
            return COSString(m.group(1)), m.end()
        if c == 0x74 or c == 0x66 or c == 0x6E:  # 't', 'f', 'n'
            m = _FP_KEYWORD(data, i)
            if m is not None:
                k = m.end()
                if k >= n:
                    if not eof:
                        raise _FastNeedMore
                elif data[k] not in _FP_NON_REGULAR:
                    return self._fp_slow(self._parse_keyword_value, i, n, eof, base)
                return _FP_KEYWORDS[m.group()], k
            return self._fp_slow(self._parse_keyword_value, i, n, eof, base)
        raise _FastAbort

    def _fp_simple_value(self, m: re.Match[bytes], off: int) -> COSBase | None:
        """Build the object for a ``_FP_SIMPLE_VALUE_PATTERN`` match whose
        groups start after ``off`` leading groups. Returns ``None`` for the
        rare shapes left to the general path (an out-of-range digit run, a
        negative first reference number)."""
        kind = m.lastindex - off  # type: ignore[operator]  # never None: hot path
        if kind == 3:
            return COSName.get_pdf_name(m.group(3 + off))
        if kind == 2:
            first_token = m.group(1 + off)
            second_token = m.group(2 + off)
            if (
                len(first_token) > _FP_MAX_DIGITS
                or len(second_token) > _FP_MAX_DIGITS
            ):
                return None
            first = int(first_token)
            if first < 0:
                return None
            return self._make_indirect_reference(first, int(second_token))
        if kind == 5:
            token = m.group(5 + off)
            if len(token) > _FP_MAX_DIGITS:
                return None
            return _fp_integer(token)
        if kind == 4:
            return _parsed_real(m.group(4 + off))
        if kind == 6:
            self._fp_saw_string = True
            return COSString(m.group(6 + off))
        if kind == 7:
            self._fp_saw_string = True
            return _fp_hex_string(m.group(7 + off))
        if kind == 8:
            # The array the general path would read through ``_fp_array``,
            # whose recursion check this repeats.
            if self._recursion_depth + 2 >= self.MAX_RECURSION_DEPTH:
                raise _FastAbort
            return self._fp_flat_array(m.group(8 + off))
        if kind == 9:
            return _FP_KEYWORDS[m.group(9 + off)]
        return COSName.get_pdf_name(_fp_unescape_name(m.group(10 + off)))

    def _fp_flat_array(self, body: bytes) -> COSArray:
        """The array whose body (between the brackets) ``_FP_FLAT_ARRAY``
        matched: numbers and ``<int> <int> R`` references only."""
        tokens = body.split()
        items: list[COSBase] = []
        append = items.append
        if b"R" not in tokens:
            for token in tokens:
                if 0x2E in token:  # '.'
                    append(_parsed_real(token))
                else:
                    obj = _int_cache_get(int(token))
                    append(obj if obj is not None else _fp_integer(token))
            return self._fp_new_array(items)
        pool_get = self._fp_pool_get()
        make_reference = self._make_indirect_reference
        count = len(tokens)
        k = 0
        while k < count:
            token = tokens[k]
            if k + 2 < count and tokens[k + 2] == b"R":
                first = int(token)
                second = int(tokens[k + 1])
                ref = (
                    pool_get((first << 16) | (second & 0xFFFF))
                    if pool_get is not None
                    else None
                )
                if ref is None or (ref._loader is None and not ref._dereferenced):
                    ref = make_reference(first, second)
                append(ref)
                k += 3
                continue
            if 0x2E in token:  # '.'
                append(_parsed_real(token))
            else:
                obj = _int_cache_get(int(token))
                append(obj if obj is not None else _fp_integer(token))
            k += 1
        return self._fp_new_array(items)

    def _fp_new_array(self, items: list[COSBase]) -> COSArray:
        """``COSArray(items)`` as the fast path builds it (see
        ``_fp_origin`` and ``_fp_states``)."""
        array = _new_array(items, self._fp_origin)
        states = self._fp_states
        if states is not None:
            states.append(array._update_state)
        return array

    def _fp_pool_get(self) -> Callable[[int], COSObject | None] | None:
        """The pool probe the fast path tries before
        :meth:`_make_indirect_reference`, or ``None`` when it calls that
        directly. For a plain ``COSDocument`` the probe takes the key
        ``_get_object_from_pool_by_number`` computes. A pooled object that
        has a loader or has been dereferenced is exactly what
        ``_make_indirect_reference`` returns for it (the missing-object
        resolver only touches the others), so callers use such a hit and
        pass everything else to that method."""
        doc = self._document
        if doc is None or type(doc) is not COSDocument:
            return None
        return doc._pool.get

    def _fp_name_slow(self) -> COSName:
        return COSName.get_pdf_name(self.read_name_bytes())

    def _fp_escaped_name(
        self, data: bytes, i: int, n: int, eof: bool, base: int
    ) -> tuple[COSName, int]:
        """A name with ``#`` escapes at window index ``i``, decoded in the
        window when every escape is a well-formed ``#XX`` pair (what
        ``read_name_bytes`` decodes); anything else goes to that reader."""
        m = _FP_ESCAPED_NAME(data, i)
        k = m.end()
        if k >= n:
            if not eof:
                raise _FastNeedMore
        elif data[k] == 0x23:  # '#' not followed by two hex digits
            return cast(
                "tuple[COSName, int]",
                self._fp_slow(self._fp_name_slow, i, n, eof, base),
            )
        return COSName.get_pdf_name(_fp_unescape_name(m.group(1))), k

    def _fp_number_slow(self) -> COSBase:
        start = self.position
        return self._wrap_number(self.read_number(), start)

    def _fp_number(
        self,
        data: bytes,
        i: int,
        n: int,
        eof: bool,
        base: int,
        allow_ref: bool,
    ) -> tuple[COSBase, int]:
        """Mirror of :meth:`_parse_number_or_indirect_reference` (or of the
        plain number read when references are not allowed)."""
        slow = (
            self._parse_number_or_indirect_reference
            if allow_ref
            else self._fp_number_slow
        )
        m = _FP_NUMBER(data, i)
        if m is None:
            return self._fp_slow(slow, i, n, eof, base)
        k = m.end()
        if k >= n:
            if not eof:
                raise _FastNeedMore
        elif data[k] in _FP_NUMBER_TAIL:
            return self._fp_slow(slow, i, n, eof, base)
        token = m.group()
        if len(token) > _FP_MAX_DIGITS:
            return self._fp_slow(slow, i, n, eof, base)
        if 0x2E in token:  # '.'
            return _parsed_real(token), k
        if allow_ref:
            first = int(token)
            if first >= 0:
                # ``<int> <int> R`` lookahead, as in the reference reader.
                j = _FP_WS(data, k).end()
                if j >= n:
                    if not eof:
                        raise _FastNeedMore
                elif 0x30 <= data[j] <= 0x39:
                    m2 = _FP_DIGITS(data, j)
                    k2 = m2.end()
                    if k2 >= n:
                        if not eof:
                            raise _FastNeedMore
                    elif data[k2] in _FP_NUMBER_TAIL:
                        return self._fp_slow(slow, i, n, eof, base)
                    second_token = m2.group()
                    if len(second_token) > _FP_MAX_DIGITS:
                        return self._fp_slow(slow, i, n, eof, base)
                    j2 = _FP_WS(data, k2).end()
                    if j2 >= n:
                        if not eof:
                            raise _FastNeedMore
                    elif data[j2] == 0x52:  # 'R'
                        j3 = j2 + 1
                        if j3 >= n:
                            if not eof:
                                raise _FastNeedMore
                            is_ref = True
                        else:
                            is_ref = data[j3] in _FP_NON_REGULAR
                        if is_ref:
                            return (
                                self._make_indirect_reference(
                                    first, int(second_token)
                                ),
                                j3,
                            )
        return _fp_integer(token), k

    def _fp_array(
        self, data: bytes, i: int, n: int, eof: bool, base: int
    ) -> tuple[COSArray, int]:
        """Mirror of :meth:`parse_cos_array`; ``data[i]`` is ``[``."""
        # The reference path counts the enclosing ``parse_direct_object`` and
        # this array; leave the last levels below the limit to it.
        depth = self._recursion_depth + 2
        if depth >= self.MAX_RECURSION_DEPTH:
            raise _FastAbort
        m = _FP_FLAT_ARRAY(data, i)
        if m is not None:
            return self._fp_flat_array(m.group(1)), m.end()
        self._recursion_depth = depth
        items: list[COSBase] = []
        append = items.append
        value = self._fp_value
        simple = self._fp_simple_value
        pool_get: Callable[[int], COSObject | None] | None | Literal[False] = False
        obj: COSBase | None
        item = _FP_ARRAY_ITEM
        i += 1
        while True:
            m = item(data, i)
            if m is not None:
                # Inlined ``_fp_simple_value(m, 0)`` for the most common
                # element kinds.
                kind = m.lastindex
                if kind == 3:
                    token = m.group(3)
                    append(_cget(token) or _nget(token) or _get_name(token))
                    i = m.end()
                    continue
                if kind == 2:
                    first_token, second_token = m.group(1, 2)
                    if (
                        first_token[0] != 0x2D  # '-'
                        and len(first_token) <= _FP_MAX_DIGITS
                        and len(second_token) <= _FP_MAX_DIGITS
                    ):
                        if pool_get is False:
                            pool_get = self._fp_pool_get()
                        first = int(first_token)
                        second = int(second_token)
                        ref = (
                            pool_get((first << 16) | (second & 0xFFFF))
                            if pool_get is not None
                            else None
                        )
                        if ref is None or (
                            ref._loader is None and not ref._dereferenced
                        ):
                            ref = self._make_indirect_reference(first, second)
                        append(ref)
                        i = m.end()
                        continue
                elif kind == 5:
                    token = m.group(5)
                    if len(token) <= _FP_MAX_DIGITS:
                        obj = _int_cache_get(int(token))
                        append(obj if obj is not None else _fp_integer(token))
                        i = m.end()
                        continue
                elif kind == 4:
                    append(_parsed_real(m.group(4)))
                    i = m.end()
                    continue
                obj = simple(m, 0)
                if obj is not None:
                    append(obj)
                    i = m.end()
                    continue
            i = _FP_WS(data, i).end()
            if i >= n:
                if eof:
                    raise _FastAbort
                raise _FastNeedMore
            if data[i] == 0x5D:  # ']'
                self._recursion_depth = depth - 2
                return self._fp_new_array(items), i + 1
            obj, i = value(data, i, n, eof, base, True)
            append(obj)

    def _fp_dictionary(
        self, data: bytes, i: int, n: int, eof: bool, base: int, is_direct: bool
    ) -> tuple[COSDictionary, int]:
        """Mirror of :meth:`parse_cos_dictionary`; ``data[i:i + 2]`` is
        ``<<``."""
        depth = self._recursion_depth + 2  # as in ``_fp_array``
        if depth >= self.MAX_RECURSION_DEPTH:
            raise _FastAbort
        self._recursion_depth = depth
        # A fresh dictionary has no origin document state, so ``set_item``
        # with a ``COSName`` key and a non-``None`` value is exactly this
        # store.
        d = _new_dictionary(is_direct, self._fp_origin)
        states = self._fp_states
        if states is not None:
            states.append(d._update_state)
        items = d._items
        pool_get: Callable[[int], COSObject | None] | None | Literal[False] = False
        obj: COSBase | None
        entry = _FP_DICT_ENTRY
        i += 2
        while True:
            m = entry(data, i)
            if m is not None:
                # Inlined ``_fp_simple_value(m, 1)`` for the most common value
                # kinds. ``COSName.get_pdf_name`` for ``bytes`` is inlined as
                # well: the interned instance from either registry, else the
                # creating call. The key is interned before the value.
                kind = m.lastindex
                if kind == 4:
                    key, token = m.group(1, 4)
                    key = _cget(key) or _nget(key) or _get_name(key)
                    items[key] = _cget(token) or _nget(token) or _get_name(token)
                    i = m.end()
                    continue
                if kind == 3:
                    key, first_token, second_token = m.group(1, 2, 3)
                    if (
                        first_token[0] != 0x2D  # '-'
                        and len(first_token) <= _FP_MAX_DIGITS
                        and len(second_token) <= _FP_MAX_DIGITS
                    ):
                        key = _cget(key) or _nget(key) or _get_name(key)
                        if pool_get is False:
                            pool_get = self._fp_pool_get()
                        first = int(first_token)
                        second = int(second_token)
                        ref = (
                            pool_get((first << 16) | (second & 0xFFFF))
                            if pool_get is not None
                            else None
                        )
                        if ref is None or (
                            ref._loader is None and not ref._dereferenced
                        ):
                            ref = self._make_indirect_reference(first, second)
                        items[key] = ref
                        i = m.end()
                        continue
                elif kind == 6:
                    key, token = m.group(1, 6)
                    if len(token) <= _FP_MAX_DIGITS:
                        key = _cget(key) or _nget(key) or _get_name(key)
                        obj = _int_cache_get(int(token))
                        items[key] = obj if obj is not None else _fp_integer(token)
                        i = m.end()
                        continue
                key = m.group(1)
                key = _cget(key) or _nget(key) or _get_name(key)
                if kind == 8:
                    self._fp_saw_string = True
                    items[key] = _fp_hex_string(m.group(8))
                    i = m.end()
                    continue
                obj = self._fp_simple_value(m, 1)
                if obj is not None:
                    items[key] = obj
                    i = m.end()
                    continue
                # Re-parse the value through the general path below; the key
                # is re-read there (name interning is idempotent).
            i = _FP_WS(data, i).end()
            if i >= n:
                if eof:
                    raise _FastAbort
                raise _FastNeedMore
            c = data[i]
            if c == 0x3E:  # '>'
                if i + 1 >= n:
                    if eof:
                        raise _FastAbort
                    raise _FastNeedMore
                if data[i + 1] != 0x3E:
                    raise _FastAbort
                self._recursion_depth = depth - 2
                return d, i + 2
            if c != 0x2F:  # '/'
                raise _FastAbort
            m = _FP_NAME(data, i)
            k = m.end()
            if k >= n:
                if not eof:
                    raise _FastNeedMore
                key = COSName.get_pdf_name(m.group(1))
            elif data[k] == 0x23:  # '#' escape
                key, k = self._fp_escaped_name(data, i, n, eof, base)
            else:
                key = COSName.get_pdf_name(m.group(1))
            obj, i = self._fp_value(data, k, n, eof, base, True)
            if isinstance(obj, (COSArray, COSDictionary)):
                obj.set_direct(True)
            items[key] = obj

    # ---------- arrays ----------

    def parse_cos_array(self) -> COSArray:
        """Parse a ``[ ... ]`` array."""
        start = self.position
        b = self.read_byte()
        if b != 0x5B:
            raise PDFParseError("expected array '['", position=start)
        self._enter_recursion("array", start)
        try:
            items: list[COSBase] = []
            while True:
                self.skip_whitespace()
                nxt = self.peek_byte()
                if nxt == RandomAccessRead.EOF:
                    raise PDFParseError("unterminated array", position=start)
                if nxt == 0x5D:  # ']'
                    self.read_byte()
                    return COSArray(items)
                items.append(self.parse_direct_object())
        finally:
            self._leave_recursion()

    # ---------- dictionaries ----------

    def parse_cos_dictionary(self, is_direct: bool = False) -> COSDictionary:
        """Parse a ``<< ... >>`` dictionary.

        ``is_direct`` mirrors upstream ``COSParser.parseCOSDictionary(boolean)``
        (Java line 881): the dictionary is flagged direct when it is parsed as
        an inline value (``parseDirObject`` passes ``true``) and not when it is
        the top-level body of an indirect object (the loader resets the flag).
        Each name/value entry is flagged direct as well, matching
        ``parseCOSDictionaryNameValuePair`` (Java line 963)."""
        start = self.position
        self.read_expected(b"<<")
        self._enter_recursion("dictionary", start)
        try:
            d = COSDictionary()
            d.set_direct(is_direct)
            while True:
                self.skip_whitespace()
                nxt = self.peek_byte()
                if nxt == RandomAccessRead.EOF:
                    raise PDFParseError("unterminated dictionary", position=start)
                if nxt == 0x3E:  # '>'
                    self.read_expected(b">>")
                    return d
                if nxt != 0x2F:  # '/'
                    raise PDFParseError(
                        f"expected name in dictionary at byte {self.position}",
                        position=self.position,
                    )
                key = COSName.get_pdf_name(self.read_name_bytes())
                value = self.parse_direct_object()
                # Label this item as direct so the writer emits it inline
                # rather than promoting it to a free-standing indirect object
                # (upstream parseCOSDictionaryNameValuePair, Java line 963).
                #
                # Restricted to COSDictionary / COSArray: those are the only
                # types whose ``is_direct`` the COSWriter consults (see
                # COSWriter._write_dictionary / _write_array). Scalars
                # (COSName / COSInteger / COSBoolean / COSNull / COSString) are
                # written inline regardless, and several are interned global
                # singletons in this port — mutating their ``_direct`` flag
                # here would leak across documents. COSObject placeholders are
                # indirect references and stay as-is.
                if isinstance(value, (COSArray, COSDictionary)):
                    value.set_direct(True)
                d.set_item(key, value)
        finally:
            self._leave_recursion()

    def _enter_recursion(self, object_type: str, position: int) -> None:
        # Upstream ``parseCOSArray`` / ``parseCOSDictionary``: increment, then
        # fail past ``MAX_RECURSION_DEPTH``. ``object_type`` / ``position``
        # are kept for subclass compatibility; the message is upstream's.
        if self._recursion_depth >= self.MAX_RECURSION_DEPTH:
            raise self._max_recursion_error()
        self._recursion_depth += 1

    def _leave_recursion(self) -> None:
        self._recursion_depth -= 1

    # ---------- numbers and indirect references ----------

    def _parse_number_or_indirect_reference(self) -> COSBase:
        """Parse a number; if followed by a second number and the keyword
        ``R``, return an indirect-reference ``COSObject`` instead."""
        start = self.position
        first = self.read_number()
        # An indirect reference looks like ``<int> <int> R`` and the first
        # token must be a non-negative integer. Anything else is just a
        # number.
        if not isinstance(first, int) or first < 0:
            return self._wrap_number(first, start)
        # Save position to potentially rewind if this isn't an indirect ref.
        post_first = self.position
        # Lookahead: next token might be the second integer.
        self.skip_whitespace()
        if not self._next_byte_starts_unsigned_int():
            self.seek(post_first)
            return self._wrap_number(first, start)
        try:
            second = self.read_number()
        except PDFParseError:
            self.seek(post_first)
            return self._wrap_number(first, start)
        if not isinstance(second, int) or second < 0:
            self.seek(post_first)
            return self._wrap_number(first, start)
        # Lookahead: keyword ``R``?
        self.skip_whitespace()
        if self.peek_byte() != 0x52:  # 'R'
            self.seek(post_first)
            return self._wrap_number(first, start)
        try:
            kw = self.read_keyword()
        except PDFParseError:
            self.seek(post_first)
            return self._wrap_number(first, start)
        if kw != b"R":
            self.seek(post_first)
            return self._wrap_number(first, start)
        return self._make_indirect_reference(first, second)

    def _next_byte_starts_unsigned_int(self) -> bool:
        b = self.peek_byte()
        return b != RandomAccessRead.EOF and self.is_digit(b)

    def _wrap_number(self, value: int | float, start: int) -> COSNumber:
        # Re-read the original token text. Upstream ``BaseParser.parseCOSNumber``
        # accumulates the literal bytes into a StringBuilder and hands the
        # string to ``COSNumber.get`` — so an integer beyond Java ``Long`` range
        # does NOT become a wide integer but the ``OUT_OF_RANGE_*`` sentinel
        # (value clamped to ``Long.MAX/MIN``, ``is_valid()`` == ``False`` —
        # PDFBOX-5176), and the same string also drives COSFloat's verbatim
        # round-trip preservation. Routing both branches through
        # ``COSNumber.get`` keeps us byte-for-byte with upstream.
        end = self.position
        # Fast path: ``read_number`` just consumed exactly this span and cached
        # its literal text — reuse it instead of seeking back and re-reading the
        # bytes. The start/end guard makes this byte-identical to the re-read
        # (and falls back automatically when an intervening ``read_number`` — the
        # indirect-reference lookahead's second integer — moved the cache).
        if self._last_number_start == start and self._last_number_end == end:
            text = self._last_number_text
        else:
            cur = self.position
            self.seek(start)
            text_bytes = bytearray()
            while self.position < end:
                text_bytes.append(self.read_byte())
            self.seek(cur)
            text = text_bytes.decode("ascii")
        if isinstance(value, int):
            # Integer literal: dispatch via COSNumber.get so Long-overflow maps
            # to the OUT_OF_RANGE sentinel exactly as upstream does. A leading
            # ``+`` is stripped before COSNumber.get (Long.parseLong accepts it
            # but COSInteger.get does not need it); the text here is already
            # sign+digits so it is safe to pass through directly.
            return COSNumber.get(text)
        # Re-read original textual representation so COSFloat preserves it.
        return COSFloat(text)

    def _make_indirect_reference(self, object_number: int, generation_number: int) -> COSObject:
        """Build (or fetch from the document pool) the ``COSObject``
        referenced by ``<n> <m> R``. Without a bound document the reference
        is fresh — the caller is responsible for resolving it later."""
        if self._document is None:
            return COSObject(object_number, generation_number)
        cos_obj = self._document._get_object_from_pool_by_number(
            object_number, generation_number
        )
        # In lenient mode a reference whose key carries no usable in-use xref
        # entry (a free slot, or a key beyond the table) gets no loader from
        # ``populate_document``. Attach the brute-force fallback loader so a
        # later ``get_object()`` resolves the body if it still exists in the
        # file (mirrors COSParser.parseObjectDynamically's bfSearchForObjects
        # fallback). In-use keys already have their offset loader, so this is
        # a no-op for them.
        resolver = self._missing_object_resolver
        if (
            resolver is not None
            and not cos_obj._dereferenced
            and cos_obj._loader is None
        ):
            key = COSObjectKey(object_number, generation_number)

            def _load(_obj: COSObject, _k: COSObjectKey = key) -> COSBase | None:
                return resolver(_k)

            cos_obj.set_loader(_load)
        return cos_obj

    # ---------- keyword-valued primitives ----------

    def _parse_keyword_value(self) -> COSBase:
        """Parse ``true``, ``false``, or ``null``."""
        start = self.position
        kw = self.read_keyword()
        if kw == b"true":
            return COSBoolean.TRUE
        if kw == b"false":
            return COSBoolean.FALSE
        if kw == b"null":
            return COSNull.NULL
        raise PDFParseError(f"unexpected keyword {kw!r}", position=start)

    # ---------- string helpers (return COSString) ----------

    def _read_cos_literal_string(self) -> COSString:
        return COSString(self.read_literal_string())

    def _read_cos_hex_string(self) -> COSString:
        s = COSString(self.read_hex_string())
        s.set_force_hex_form(True)
        return s

    # ---------- indirect object definitions ----------

    def parse_indirect_object_definition(self) -> COSObject:
        """Parse ``n m obj <direct-object> endobj``. Returns a resolved
        ``COSObject`` whose target is the parsed direct object.

        Stream bodies (``... <<dict>> stream ... endstream endobj``) are
        NOT supported here — they require ``/Length`` resolution and live
        in ``PDFParser`` (cluster #3). If the next keyword after the
        object is ``stream`` rather than ``endobj``, this raises
        ``NotImplementedError``."""
        start = self.position
        self.skip_whitespace()
        object_number = self.read_int()
        self.skip_whitespace()
        generation_number = self.read_int()
        self.skip_whitespace()
        kw = self.read_keyword()
        if kw != b"obj":
            raise PDFParseError(
                f"expected 'obj' after object header, got {kw!r}", position=start
            )
        body = self.parse_direct_object(allow_indirect_reference=False)
        # Top-level indirect-object body must not be flagged direct (it is the
        # indirect object). parse_direct_object marks inline dicts direct;
        # reset it here, matching upstream parseFileObject (Java line 634).
        # Restricted to dict/array — scalar bodies are interned singletons.
        if isinstance(body, (COSArray, COSDictionary)):
            body.set_direct(False)
            body.set_key(COSObjectKey(object_number, generation_number))
        self.skip_whitespace()
        # Distinguish ``endobj`` from ``stream`` keyword.
        peeked = self.peek_byte()
        if peeked == 0x73:  # 's' — possibly 'stream'
            kw2 = self.read_keyword()
            if kw2 == b"stream":
                # Stream body parsing — supports the direct-/Length case
                # (``/Length n`` is an integer literal in the stream
                # dictionary). Indirect-/Length resolution requires the
                # full xref pool and lives in ``PDFParser``; if /Length
                # is an indirect reference we fall back to NotImplemented.
                if not isinstance(body, COSDictionary):
                    raise PDFParseError(
                        "stream object body is not a dictionary",
                        position=self.position,
                    )
                stream = self._build_stream_from_dict(body)
                self._read_stream_body_into(stream)
                self.skip_whitespace()
                end_kw = self.read_keyword()
                if end_kw != b"endobj":
                    raise PDFParseError(
                        f"expected 'endobj' after stream, got {end_kw!r}",
                        position=self.position,
                    )
                if self._document is not None:
                    cos_obj = self._document._get_object_from_pool_by_number(
                        object_number, generation_number
                    )
                    cos_obj.set_object(stream)
                    return cos_obj
                return COSObject(object_number, generation_number, resolved=stream)
            raise PDFParseError(
                f"expected 'endobj' after object body, got {kw2!r}",
                position=self.position,
            )
        kw_end = self.read_keyword()
        if kw_end != b"endobj":
            raise PDFParseError(
                f"expected 'endobj' after object body, got {kw_end!r}",
                position=self.position,
            )
        if self._document is not None:
            cos_obj = self._document._get_object_from_pool_by_number(
                object_number, generation_number
            )
            cos_obj.set_object(body)
            return cos_obj
        cos_obj = COSObject(object_number, generation_number, resolved=body)
        return cos_obj

    # ---------- stream-body helpers ----------
    #
    # Used by ``parse_indirect_object_definition`` and
    # ``parse_xref_object_stream``. Stream-body parsing requires
    # ``/Length`` resolution; we handle the direct-/Length case here
    # (the common one) and raise ``NotImplementedError`` for the
    # indirect-/Length case, which needs the full xref pool and lives
    # in ``PDFParser``.

    def _build_stream_from_dict(self, src: COSDictionary) -> COSStream:
        """Promote a parsed ``COSDictionary`` to a ``COSStream`` by
        copying every entry. The original dict is no longer
        referenced. Uses the bound document's scratch file when
        available so body bytes are spilled per the document's memory
        policy."""
        scratch = self._document.scratch_file if self._document is not None else None
        stream = COSStream(scratch_file=scratch)
        for k, v in src.entry_set():
            stream.set_item(k, v)
        return stream

    def _read_stream_body_into(self, stream: COSStream) -> None:
        """Per ISO 32000-1 §7.3.8.1: ``stream`` keyword is followed by
        EOL (CRLF or LF — bare CR is non-conformant). Then exactly
        ``/Length`` bytes. Then ``endstream`` (typically preceded by
        EOL).

        Only direct integer ``/Length`` values are resolved here. An
        indirect-reference ``/Length`` requires the full xref pool and
        is rejected with ``NotImplementedError`` so callers fall
        through to ``PDFParser._read_stream_body``."""
        self._consume_eol_after_stream_keyword()
        length_obj = stream.get_dictionary_object(COSName.get_pdf_name("Length"))
        if not isinstance(length_obj, COSInteger):
            # Either missing or indirect — defer to PDFParser.
            raise NotImplementedError(
                "indirect or missing /Length; stream body resolution "
                "lives in PDFParser (cluster #3)"
            )
        length = length_obj.value
        if length < 0:
            raise PDFParseError(
                f"stream /Length is negative: {length}", position=self.position
            )
        body = bytearray(length)
        n = self._src.read_into(body)
        if n != length:
            raise PDFParseError(
                f"stream body truncated: expected {length} bytes, got {n}",
                position=self.position,
            )
        stream.set_raw_data(bytes(body))
        # Trailing EOL is conventional but optional; skip it then verify
        # 'endstream' is next.
        self.skip_whitespace()
        kw = self.read_keyword()
        if kw != b"endstream":
            raise PDFParseError(
                f"expected 'endstream', got {kw!r}", position=self.position
            )

    def _consume_eol_after_stream_keyword(self) -> None:
        """Per spec: a single CRLF or LF after ``stream``. Tolerate a
        bare CR (PDFBox quirk — some producers emit just CR)."""
        b = self._src.read()
        if b == 0x0D:  # CR
            if self._src.peek() == 0x0A:
                self._src.read()  # consume LF too
            return
        if b == 0x0A:  # LF
            return
        # No EOL after 'stream' — extremely non-conformant; rewind so
        # the body read sees the byte.
        if b != RandomAccessRead.EOF:
            self._src.rewind(1)

    # ---------- internal byte-pair lookahead ----------

    def _peek_two_bytes(self) -> tuple[int, int]:
        """Return the next two bytes without consuming them. Returns
        ``(-1, -1)`` if both are at EOF; ``(b, -1)`` if only one byte
        remains."""
        first = self._src.read()
        if first == RandomAccessRead.EOF:
            return (-1, -1)
        second = self._src.read()
        if second == RandomAccessRead.EOF:
            self._src.rewind(1)
            return (first, -1)
        self._src.rewind(2)
        return (first, second)

    # ---------- upstream-name aliases (org.apache.pdfbox.pdfparser.COSParser) ----------
    #
    # The aliases below mirror the public surface of upstream
    # ``COSParser`` so PDFBox-style call sites (and the PDFParser
    # subclass) can reach the same primitives by their familiar names.
    # No semantics change — each alias either re-uses an existing
    # method on this class / its base, exposes parser state, or raises
    # ``NotImplementedError`` for surface that legitimately belongs in
    # ``PDFParser`` (cluster #3) and is deferred here.

    # Typed parse aliases — parse_cos_dictionary / parse_cos_array are
    # already defined above.

    def parse_cos_string(self) -> COSString:
        """Parse a literal ``( ... )`` or hex ``< ... >`` string at the
        current position and return a ``COSString``. Whitespace is consumed
        first. Mirrors upstream ``COSParser.parseCOSString``."""
        self.skip_whitespace()
        b = self.peek_byte()
        if b == 0x28:  # '('
            return self._read_cos_literal_string()
        if b == 0x3C:  # '<'
            second = self._peek_two_bytes()[1]
            if second == 0x3C:
                raise PDFParseError(
                    "expected string, found dictionary '<<'", position=self.position
                )
            return self._read_cos_hex_string()
        raise PDFParseError(
            f"expected COS string, got byte {b:#04x}", position=self.position
        )

    def parse_cos_name(self) -> COSName:
        """Parse a ``/Foo`` name at the current position and return a
        ``COSName``. Whitespace is consumed first. Mirrors upstream
        ``COSParser.parseCOSName``."""
        self.skip_whitespace()
        return COSName.get_pdf_name(self.read_name_bytes())

    def parse_cos_number(self) -> COSNumber:
        """Parse a numeric literal at the current position and return
        either a ``COSInteger`` or a ``COSFloat``. Whitespace is consumed
        first. Mirrors upstream ``COSParser.parseCOSNumber``."""
        self.skip_whitespace()
        start = self.position
        value = self.read_number()
        return self._wrap_number(value, start)

    def parse_cos_object_reference(self) -> COSObject:
        """Parse a full ``n m R`` indirect reference at the current
        position and return the placeholder ``COSObject`` (resolved via
        the bound document's pool when one is available). Whitespace is
        consumed first. Mirrors upstream
        ``COSParser.parseCOSObjectReference``."""
        self.skip_whitespace()
        start = self.position
        obj = self._parse_number_or_indirect_reference()
        if not isinstance(obj, COSObject):
            raise PDFParseError(
                "expected indirect reference 'n m R'", position=start
            )
        return obj

    # Indirect-object resolution. Upstream ``parseObjectDynamically`` walks
    # the xref + object pool to materialise a referenced object; that
    # machinery lives in ``PDFParser``. With a bound document we can still
    # answer the common case by routing through the document pool's
    # already-installed loader.

    def parse_object_dynamically(
        self,
        obj_num: int,
        gen_num: int,
        requires_existing_not_compressed: bool = False,
    ) -> COSBase | None:
        """Resolve the object referenced by ``(obj_num, gen_num)``.

        When a document is bound and an existing pool entry has a loader
        attached (the normal post-``populate_document`` state), this
        triggers lazy resolution and returns the underlying ``COSBase``.
        Without a bound document — or when the placeholder has no loader
        and ``requires_existing_not_compressed`` is ``False`` — an empty
        placeholder is returned (matching upstream's "create on demand"
        affordance).

        ``requires_existing_not_compressed`` mirrors the upstream third
        argument: when ``True``, raises if the object isn't already known
        to the document. The compressed-vs-uncompressed distinction lives
        with the loader (``PDFParser``); this alias preserves the call
        signature so PDFBox-style call sites work unchanged.

        Mirrors upstream ``COSParser.parseObjectDynamically``."""
        if self._document is None:
            if requires_existing_not_compressed:
                raise PDFParseError(
                    f"parse_object_dynamically({obj_num}, {gen_num}): "
                    "no document bound to parser"
                )
            return COSObject(obj_num, gen_num)
        key = COSObjectKey(obj_num, gen_num)
        if requires_existing_not_compressed and not self._document.has_object(key):
            raise PDFParseError(
                f"parse_object_dynamically({obj_num}, {gen_num}): "
                "object not present in document pool"
            )
        cos_obj = self._document.get_object_from_pool(key)
        # A free/missing key fetched here (not via ``_make_indirect_reference``)
        # still needs the lenient brute-force fallback wired up before its
        # ``get_object()`` runs — attach it the same way.
        if (
            self._missing_object_resolver is not None
            and not cos_obj.is_dereferenced()
            and not cos_obj.has_loader()
        ):
            resolver = self._missing_object_resolver

            def _load(_obj: COSObject, _k: COSObjectKey = key) -> COSBase | None:
                return resolver(_k)

            cos_obj.set_loader(_load)
        # Trigger lazy resolution if a loader is attached; otherwise return
        # whatever the placeholder currently wraps (may be ``None``).
        return cos_obj.get_object()

    def parse_object_stream(self, obj_num: int) -> list[COSBase]:
        """Load every direct object packed inside the object stream
        identified by ``obj_num``. Mirrors upstream
        ``COSParser.parseObjectStream``.

        The ObjStm body, after /Filter is applied, is a header of ``/N``
        ``(obj_num byte_offset)`` integer pairs followed by ``/N`` packed
        direct objects starting at byte ``/First``. This implementation
        materialises the ObjStm via the bound document's pool, decodes
        the body, parses every contained direct object in order, and
        registers each into the document pool with key ``(stored_obj_num,
        0)`` (PDF 32000-1 §7.5.7 fixes generation 0 for compressed
        objects). Returns the list of parsed objects in storage order.

        Requires a bound document — without one, the ObjStm cannot be
        looked up so the call raises ``PDFParseError``."""
        if self._document is None:
            raise PDFParseError(
                f"parse_object_stream({obj_num}): no document bound to parser"
            )
        objstm_holder = self._document.get_object_from_pool(
            COSObjectKey(obj_num, 0)
        )
        objstm_body = objstm_holder.get_object()
        if not isinstance(objstm_body, COSStream):
            raise PDFParseError(
                f"object stream {obj_num} is not a stream"
            )
        decoded, pairs, first = _read_object_stream_offsets(objstm_body, obj_num)
        results: list[COSBase] = []
        # Body: each entry starts at decoded[first + offset]. Parse all
        # of them; register into the pool so subsequent indirect
        # references resolve immediately.
        for stored_obj_num, byte_offset in pairs:
            body_view = RandomAccessReadBuffer(decoded[first + byte_offset:])
            body_parser = COSParser(body_view, document=self._document)
            try:
                parsed = body_parser.parse_direct_object()
            finally:
                body_view.close()
            # A packed object is an indirect object — reset the direct flag set
            # by parse_direct_object on inline dicts (upstream
            # PDFObjectStreamParser, Java line 102/160: setDirect(false)).
            # Restricted to dict/array — scalar bodies are interned singletons.
            if isinstance(parsed, (COSArray, COSDictionary)):
                parsed.set_direct(False)
                parsed.set_key(COSObjectKey(stored_obj_num, 0))
            results.append(parsed)
            holder = self._document.get_object_from_pool(
                COSObjectKey(stored_obj_num, 0)
            )
            holder.set_object(parsed)
        return results

    # ``is_eof``, ``peek``, ``unread`` are inherited from BaseParser.
    # Restated here as explicit pass-throughs so ``hasattr(COSParser, …)``
    # finds them at the COSParser level (matches upstream API surface
    # — these accessors are documented on COSParser, not just BaseParser).

    def is_eof(self) -> bool:
        """Upstream-name alias — ``True`` when the source has no more
        bytes. Inherited from ``BaseParser``; restated for parity."""
        return super().is_eof()

    def peek(self) -> int:
        """Upstream-name alias — return the next byte without consuming
        it; ``-1`` at EOF. Inherited from ``BaseParser``."""
        return super().peek()

    def unread(self, b: int = -1) -> None:
        """Upstream-name alias — push the most recently read byte back
        onto the source. The ``b`` argument matches upstream's signature
        and is ignored (PDFBox semantics assume the byte equals what was
        previously read). Inherited from ``BaseParser``."""
        super().unread(b)

    # /XRef byte offset accessors.

    def get_xref_offset(self) -> int:
        """Return the trailing ``/XRef`` byte offset most recently
        recorded by :meth:`set_xref_offset`, or ``-1`` if none. Mirrors
        upstream ``COSParser.getXrefOffset``."""
        return self._xref_offset

    def set_xref_offset(self, offset: int) -> None:
        """Record the trailing ``/XRef`` byte offset. Used by
        ``PDFParser`` to share the value with downstream consumers
        without re-scanning the source. Mirrors upstream
        ``COSParser.setXrefOffset``."""
        self._xref_offset = int(offset)

    # Bound-document accessor — companion to the read-only ``document``
    # property already exposed above.

    def get_document(self) -> COSDocument | None:
        """Return the bound ``COSDocument``, or ``None`` if the parser
        was constructed without one. Mirrors upstream
        ``COSParser.getDocument``."""
        return self._document

    # Lenient-mode toggle.

    def set_lenient(self, lenient: bool) -> None:
        """Toggle lenient parsing mode. The pypdfbox tokenizer is
        already permissive — the flag is stored for API parity. Mirrors
        upstream ``COSParser.setLenient``.

        Per upstream contract this method may only be called before the
        initial parse runs; once ``set_initial_parse_done(True)`` has
        been recorded, attempts to flip leniency raise ``ValueError`` —
        upstream throws ``IllegalArgumentException`` for the same case."""
        if self._initial_parse_done:
            raise ValueError("Cannot change leniency after parsing")
        self._lenient = bool(lenient)

    def is_lenient(self) -> bool:
        """Return the current lenient-mode flag. Mirrors upstream
        ``COSParser.isLenient``."""
        return self._lenient

    # Initial-parse latch. Upstream stores this as a protected boolean
    # (``initialParseDone``) and uses it to lock leniency changes once a
    # parse has begun. The accessors below mirror that state.

    def is_initial_parse_done(self) -> bool:
        """Return ``True`` once :meth:`set_initial_parse_done` has been
        called. Mirrors upstream ``COSParser.initialParseDone`` (no
        explicit getter upstream — the field is package-protected; we
        expose a getter for parity testability)."""
        return self._initial_parse_done

    def set_initial_parse_done(self, done: bool) -> None:
        """Latch the initial-parse-done flag. Once set to ``True`` the
        leniency toggle becomes read-only (see :meth:`set_lenient`).
        Mirrors the package-protected upstream assignment to
        ``initialParseDone``."""
        self._initial_parse_done = bool(done)

    # Trailer-rebuilt latch. Upstream sets ``trailerWasRebuild = true``
    # whenever ``retrieveTrailer`` falls through to the brute-force
    # rebuild path. We expose a getter so callers downstream can
    # distinguish a recovered trailer from a normally-parsed one.

    def is_trailer_was_rebuild(self) -> bool:
        """Return ``True`` if the trailer was rebuilt by the brute-force
        recovery path. Mirrors upstream ``COSParser.trailerWasRebuild``
        (no upstream accessor — exposed here for parity testability)."""
        return self._trailer_was_rebuild

    def set_trailer_was_rebuild(self, value: bool) -> None:
        """Record that the trailer was rebuilt by brute-force recovery.

        Set by :class:`PDFParser` when it takes the full-rebuild fallback
        (missing ``startxref`` / unparseable xref) so downstream callers
        can distinguish a recovered trailer from a normally-parsed one."""
        self._trailer_was_rebuild = bool(value)

    # File-length accessor. Upstream stores ``fileLen`` as a protected
    # ``long`` populated at construction; downstream subclasses
    # (``PDFParser``) read it. Mirroring the read/write surface keeps
    # those subclasses happy without touching the private field directly.

    def get_file_len(self) -> int:
        """Return the source length recorded at parser construction
        (or ``-1`` if the source could not be sized). Mirrors upstream
        ``COSParser.fileLen`` access (the field is protected upstream;
        we expose a getter for parity)."""
        return self._file_len

    def set_file_len(self, file_len: int) -> None:
        """Override the recorded source length. Used by downstream
        subclasses (``PDFParser``) when the source is wrapped or
        truncated post-construction. Mirrors upstream's protected
        assignment to ``COSParser.fileLen``."""
        self._file_len = int(file_len)

    # ``%%EOF`` / ``startxref`` lookup window.

    def set_eof_lookup_range(self, byte_count: int) -> None:
        """Override how many trailing bytes of the source are scanned
        for ``%%EOF`` / ``startxref``. Values of 15 or fewer are
        rejected silently (matching upstream — values that small can't
        cover the marker plus its preceding offset). Mirrors upstream
        ``COSParser.setEOFLookupRange``."""
        if byte_count > 15:
            self._read_trail_bytes = int(byte_count)

    def get_eof_lookup_range(self) -> int:
        """Return the configured ``%%EOF`` lookup-window size. No
        upstream getter exists — this companion is exposed for parity
        testability and to let subclasses read the active value without
        reaching into the private field."""
        return self._read_trail_bytes

    # ``isString`` — non-consuming match check.

    def is_string(self, expected: bytes | bytearray | str) -> bool:
        """Return ``True`` if ``expected`` is the next sequence of bytes
        at the current source position, *without* advancing the cursor.
        Mirrors upstream ``COSParser.isString(char[])``.

        ``expected`` may be ``bytes``/``bytearray`` (preferred) or a
        ``str`` (treated as ASCII for parity with the upstream
        ``char[]`` overload)."""
        if isinstance(expected, str):
            expected = expected.encode("ascii")
        origin = self.position
        try:
            for c in expected:
                b = self._src.read()
                if b == RandomAccessRead.EOF or b != c:
                    return False
            return True
        finally:
            self.seek(origin)

    # ``lastIndexOf`` — backward sub-byte search utility.

    def last_index_of(
        self, pattern: bytes | bytearray | str, buf: bytes | bytearray, end_off: int
    ) -> int:
        """Return the offset of the last occurrence of ``pattern`` in
        ``buf`` searching backward from ``end_off`` (exclusive), or
        ``-1`` if no match. Mirrors upstream
        ``COSParser.lastIndexOf(char[], byte[], int)``.

        The implementation mirrors the upstream Boyer-Moore-ish
        backwards walk (no library shortcut — semantics must include
        the ``end_off`` exclusive bound and accept any partial-match
        reset behaviour)."""
        if isinstance(pattern, str):
            pattern = pattern.encode("ascii")
        last_pat_off = len(pattern) - 1
        if last_pat_off < 0:
            return -1
        buf_off = end_off
        pat_off = last_pat_off
        lookup_ch = pattern[pat_off]
        while True:
            buf_off -= 1
            if buf_off < 0:
                return -1
            if buf[buf_off] == lookup_ch:
                pat_off -= 1
                if pat_off < 0:
                    return buf_off
                lookup_ch = pattern[pat_off]
            elif pat_off < last_pat_off:
                pat_off = last_pat_off
                lookup_ch = pattern[pat_off]

    # Xref entry points — full implementations live in PDFParser
    # (cluster #3). Aliases here are deferred placeholders so calls
    # routed through the upstream API surface fail loudly with a
    # discoverable message rather than ``AttributeError``.

    def parse_xref_object_stream(
        self, xref_table_offset: int, is_standalone: bool = True
    ) -> COSDictionary:
        """Parse a PDF 1.5+ xref stream at ``xref_table_offset`` and
        return its trailer dictionary. Mirrors upstream
        ``COSParser.parseXrefObjStream``.

        Reads the indirect-object header (``n g obj``), parses the
        stream dictionary, validates ``/Type /XRef``, then consumes the
        ``stream`` keyword + EOL and reads exactly ``/Length`` body
        bytes (when ``/Length`` is direct). The returned dictionary is
        the trailer fragment — body decoding lives at the
        cross-reference layer (``parse_xref_stream`` /
        ``PDFParser._decode_xref_stream_entries``).

        ``is_standalone`` mirrors upstream's flag: when ``True`` (the
        default — chain entry point), an absent or non-``/XRef`` typed
        dictionary is a hard error; when ``False`` (chained from a
        hybrid xref), a missing /Type /XRef is tolerated."""
        self.seek(xref_table_offset)
        self.skip_whitespace()
        # n g obj
        self.read_int()
        self.skip_whitespace()
        self.read_int()
        self.skip_whitespace()
        kw = self.read_keyword()
        if kw != b"obj":
            raise PDFParseError(
                f"expected 'obj' at xref-stream offset {xref_table_offset}, "
                f"got {kw!r}",
                position=self.position,
            )
        body = self.parse_direct_object()
        if not isinstance(body, COSDictionary):
            raise PDFParseError(
                "xref-stream object body is not a dictionary",
                position=self.position,
            )
        type_obj = body.get_dictionary_object(COSName.get_pdf_name("Type"))
        if is_standalone and not (
            isinstance(type_obj, COSName) and type_obj.name == "XRef"
        ):
            raise PDFParseError(
                "xref-stream dict missing /Type /XRef",
                position=self.position,
            )
        # Promote the dict to a COSStream + read its body so callers
        # that want the on-disk bytes can drive ``create_input_stream``.
        stream = self._build_stream_from_dict(body)
        self.skip_whitespace()
        if self.peek_byte() == 0x73:  # 's' — stream
            kw2 = self.read_keyword()
            if kw2 != b"stream":
                raise PDFParseError(
                    f"expected 'stream' in xref-stream object, got {kw2!r}",
                    position=self.position,
                )
            self._read_stream_body_into(stream)
            # Cross-reference streams are never encrypted (ISO 32000-2
            # §7.6.2) — flag so future decrypt walks skip this body.
            stream.set_skip_encryption(True)
        return stream

    def parse_xref_table(
        self,
        start_byte_offset: int,
        xref_table: dict[COSObjectKey, int] | None = None,
    ) -> bool:
        """Parse a traditional ``xref`` section starting at
        ``start_byte_offset`` and return ``True`` on success. The parsed
        entries are merged into ``xref_table`` (a fresh dict by default)
        as ``{COSObjectKey: byte_offset}``. ``-1`` is recorded for
        free entries so callers can distinguish them.

        Mirrors upstream ``COSParser.parseXrefTable(long, XrefTrailerResolver)``
        — the caller-provided table replaces the resolver argument so
        this call is usable without the full ``PDFParser`` plumbing."""
        if xref_table is None:
            xref_table = {}
        self.seek(start_byte_offset)
        self.skip_whitespace()
        try:
            kw = self.read_keyword()
        except PDFParseError:
            return False
        if kw != b"xref":
            return False
        self.skip_whitespace()
        # Subsections until 'trailer' (or EOF in a malformed file).
        while True:
            peek = self.peek_byte()
            if peek == RandomAccessRead.EOF:
                return False
            if peek == 0x74:  # 't' — start of 'trailer'
                break
            try:
                first_obj = self.read_int()
                self.skip_whitespace()
                count = self.read_int()
                self.skip_whitespace()
            except PDFParseError:
                return False
            for i in range(count):
                try:
                    line = self.read_until_eol()
                    self.skip_eol()
                    offset, generation, flag = _parse_xref_entry_line(line)
                except PDFParseError:
                    return False
                key = COSObjectKey(first_obj + i, generation)
                if flag == "n":
                    # First-write wins so chained /Prev sections (parsed
                    # newest-first by walkers above this layer) don't get
                    # overwritten by older entries when they happen to be
                    # parsed in the wrong order. Upstream skips 0 offsets.
                    if offset > 0:
                        xref_table.setdefault(key, offset)
                elif flag == "f":
                    xref_table.setdefault(key, -1)
                else:
                    return False
        return True

    def parse_pdf_header(self) -> float:
        """Validate the ``%PDF-x.y`` magic and return the version as a
        float. Tolerates up to 1024 bytes of leading garbage (some
        producers prepend MIME envelopes / shebangs / etc.). Mirrors
        upstream ``COSParser.parsePDFHeader``."""
        return self.parse_header(
            self.PDF_HEADER.encode("ascii"), self.PDF_DEFAULT_VERSION
        )

    def parse_fdf_header(self) -> float:
        """Validate the ``%FDF-x.y`` magic and return the version as a
        float. FDF (Forms Data Format) shares the PDF header layout but
        uses a different magic and a default of ``1.0``. Tolerates up to
        1024 bytes of leading garbage (matches the PDF parser). Mirrors
        upstream ``COSParser.parseFDFHeader``."""
        return self.parse_header(
            self.FDF_HEADER.encode("ascii"), self.FDF_DEFAULT_VERSION
        )

    def parse_header(self, marker: bytes | str, default_version: str) -> float:
        """Shared implementation for :meth:`parse_pdf_header` and
        :meth:`parse_fdf_header`. Scans the leading 1024 bytes for
        ``marker``, then reads the version digits up to EOL/whitespace.
        Falls back to ``default_version`` when no digits follow the
        marker. Mirrors upstream ``COSParser.parseHeader(String, String)``
        (Java line 1617).

        ``marker`` may be ``bytes``/``bytearray`` (preferred) or a ``str``
        (treated as ASCII for parity with the upstream ``String``
        signature)."""
        if isinstance(marker, str):
            marker = marker.encode("ascii")
        scan_window = 1024
        self._src.seek(0)
        head = bytearray()
        while len(head) < scan_window:
            b = self._src.read()
            if b == RandomAccessRead.EOF:
                break
            head.append(b)
        idx = bytes(head).find(marker)
        if idx < 0:
            raise PDFParseError(f"missing {marker.decode('ascii')} header")
        # Position the cursor just past the marker for version parsing.
        self._src.seek(idx + len(marker))
        version_bytes = bytearray()
        while True:
            b = self._src.read()
            if b == RandomAccessRead.EOF or b in (0x0A, 0x0D, 0x20):
                break
            version_bytes.append(b)
        # No version digits at all → upstream uses the marker's *default*
        # version (1.4 for ``%PDF-``, 1.0 for ``%FDF-``).
        if not version_bytes:
            return float(default_version)
        # Garbage after the version on the same line (``%PDF-1.4FOO``) → upstream
        # keeps only ``marker`` + 3 chars (the ``x.y`` triple) and rewinds the
        # rest; mirror by truncating the digits to the first 3 characters.
        if len(version_bytes) > 3:
            version_bytes = version_bytes[:3]
        try:
            return float(version_bytes.decode("ascii"))
        except ValueError:
            # A *malformed* version (digits unparseable) is caught by upstream's
            # ``parseHeader`` (NumberFormatException) and resolved to 1.7 in
            # lenient mode; only strict mode throws "Error getting header
            # version:". Note this is 1.7, NOT the marker's default version —
            # the default applies only to the "no digits" branch above.
            if self._lenient:
                return 1.7
            raise PDFParseError(
                f"Error getting header version: {version_bytes!r}"
            ) from None

    def has_pdf_header(self) -> bool:
        """``True`` when :meth:`parse_pdf_header` would succeed. Useful
        for callers wanting a non-throwing predicate before dispatching
        between PDF / FDF entry points. Mirrors the boolean return shape
        of upstream ``COSParser.parsePDFHeader`` (which returns ``true``
        when a header is found)."""
        saved = self._src.get_position()
        try:
            self.parse_pdf_header()
            return True
        except PDFParseError:
            return False
        finally:
            self._src.seek(saved)

    def has_fdf_header(self) -> bool:
        """``True`` when :meth:`parse_fdf_header` would succeed. Mirrors
        the boolean return shape of upstream ``COSParser.parseFDFHeader``."""
        saved = self._src.get_position()
        try:
            self.parse_fdf_header()
            return True
        except PDFParseError:
            return False
        finally:
            self._src.seek(saved)

    # Brute-force scan helpers — used by upstream's malformed-recovery
    # path. Mirrors `org.apache.pdfbox.pdfparser.COSParser` recovery
    # surface (``bfSearchForObjects`` / ``bfSearchForXRef`` /
    # ``rebuildTrailer`` / ``parseXrefStream``). Lenient mode must be
    # enabled for these to be exercised by upstream callers, but the
    # methods themselves work in any mode.

    def _read_all_bytes(self) -> bytes:
        """Snapshot the entire source as a ``bytes`` blob. Position is
        preserved. Used by the brute-force scanners below — they are
        whole-file linear sweeps and a single ``bytes`` view is the
        simplest fast path.

        The snapshot is cached on first use and reused: the source bytes are
        immutable for the parser's lifetime, so re-reading the whole file on
        each brute-force scan is pure waste. Cached reads leave the position
        untouched (they never seek)."""
        if self._all_bytes_cache is not None:
            return self._all_bytes_cache
        saved = self.position
        try:
            length = self._src.length()
            self._src.seek(0)
            buf = bytearray(length)
            read = 0
            while read < length:
                n = self._src.read_into(buf, read, length - read)
                if n <= 0:
                    break
                read += n
            self._all_bytes_cache = bytes(buf[:read])
            return self._all_bytes_cache
        finally:
            self._src.seek(saved)

    def bf_search_for_objects(self) -> dict[COSObjectKey, int]:
        """Brute-force scan the source for ``n g obj`` headers and return
        an ``{COSObjectKey: byte_offset}`` map. Mirrors upstream
        ``COSParser.bfSearchForObjects``.

        The scan walks the raw source byte-by-byte looking for the
        keyword ``obj`` preceded by two unsigned integers separated by
        whitespace. The recorded offset points at the start of the
        leading object number — the same offset format that an xref
        entry would carry.

        The recovered offset map is cached on the parser after the first scan
        and reused (mirrors upstream ``BruteForceParser.bfSearchForObjectsFound``):
        the map is a pure function of the immutable source bytes, so callers
        that repeatedly probe for objects — notably ``get_object_offset`` for a
        key that is absent from the file — no longer trigger a fresh whole-file
        sweep every call. The same dict instance is returned; callers treat it
        as read-only (upstream reuses the same map too)."""
        if self._bf_objects_cache is not None:
            return self._bf_objects_cache
        data = self._read_all_bytes()
        offsets: dict[COSObjectKey, int] = {}
        n = len(data)
        i = 0
        ws = self.WHITESPACE
        # Search for the literal token ``obj`` separated from neighbours
        # by whitespace; then back-walk to recover the (n g) header.
        while i < n - 3:
            j = data.find(b"obj", i)
            if j < 0:
                break
            # ``obj`` must be preceded by whitespace and followed by a
            # whitespace / delimiter / EOF — otherwise it's a substring
            # of e.g. ``endobj`` or part of a name.
            if j == 0 or data[j - 1] not in ws:
                i = j + 1
                continue
            after = j + 3
            if after < n and data[after] not in ws and data[after] not in self.DELIMITERS:
                i = j + 1
                continue
            # Back-walk: skip whitespace, then digits (gen), whitespace,
            # then digits (obj number).
            k = j - 1
            while k >= 0 and data[k] in ws:
                k -= 1
            gen_end = k + 1
            while k >= 0 and 0x30 <= data[k] <= 0x39:
                k -= 1
            gen_start = k + 1
            if gen_start == gen_end:
                i = j + 1
                continue
            while k >= 0 and data[k] in ws:
                k -= 1
            num_end = k + 1
            while k >= 0 and 0x30 <= data[k] <= 0x39:
                k -= 1
            num_start = k + 1
            if num_start == num_end:
                i = j + 1
                continue
            # Make sure the byte before the object number isn't itself a
            # digit — otherwise we'd be picking up only the trailing
            # digits of a longer number (rare, but possible in malformed
            # streams where two int literals abut).
            if num_start > 0 and 0x30 <= data[num_start - 1] <= 0x39:
                i = j + 1
                continue
            try:
                obj_num = int(data[num_start:num_end])
                gen_num = int(data[gen_start:gen_end])
            except ValueError:
                i = j + 1
                continue
            if obj_num < 0 or gen_num < 0:
                i = j + 1
                continue
            key = COSObjectKey(obj_num, gen_num)
            # Last occurrence wins for any given key. Upstream
            # ``BruteForceParser.bfSearchForObjects`` records each header
            # offset via an unconditional ``Map.put``, so when the same
            # ``n g obj`` is defined more than once in the body the LATER
            # (higher) offset overwrites the earlier one — the later copy
            # is the authoritative definition (it wins under append /
            # redefine semantics, the same way the resolver would honour
            # the most recent revision).
            offsets[key] = num_start
            i = j + 3
        self._bf_objects_cache = offsets
        return offsets

    def bf_search_for_obj_stream_members(
        self, object_offsets: dict[COSObjectKey, int]
    ) -> dict[COSObjectKey, tuple[int, int, COSBase]]:
        """Recover the members compressed inside object streams found by the
        brute-force ``n g obj`` scan.

        Mirrors upstream ``BruteForceParser.bfSearchForObjStreams``: when the
        plain-object scan recovered no document catalog (because it lives
        inside a ``/Type /ObjStm`` object stream — common with a truncated /
        missing xref-stream trailer), each recovered ``ObjStm`` is parsed and
        its packed members are registered so the catalog search can reach them.
        Upstream encodes such a member's xref entry with a *negative* offset
        equal to ``-container_object_number``; here we return the richer
        ``{member_key: (container_object_number, inner_index, parsed_member)}``
        map the resolver needs to build a ``COMPRESSED`` entry plus the already
        parsed member object (so the trailer ``/Root`` / ``/Info`` search can
        classify it without a wired loader). ``inner_index`` is the member's
        position within the ObjStm header (PDF 32000-1 §7.5.7).

        Requires a bound document (object streams are materialised through the
        pool); returns an empty map when no document is bound or no ObjStm is
        found. Members whose key already appears among the plain objects (their
        own uncompressed definition wins) are skipped — matching upstream's
        "object with the bigger offset is the newer one" precedence (a plain
        object always outranks a compressed one here)."""
        members: dict[COSObjectKey, tuple[int, int, COSBase]] = {}
        if self._document is None:
            return members
        type_name = COSName.get_pdf_name("Type")
        objstm_name = COSName.get_pdf_name("ObjStm")
        for key, offset in object_offsets.items():
            self.seek(offset)
            try:
                self.read_int()
                self.skip_whitespace()
                self.read_int()
                self.skip_whitespace()
                if self.read_keyword() != b"obj":
                    continue
                self.skip_whitespace()
                if self.peek_byte() != 0x3C:
                    continue
                d = self.parse_cos_dictionary()
            except (PDFParseError, NotImplementedError, ValueError):
                continue
            if not isinstance(d, COSDictionary):
                continue
            if d.get_item(type_name) is not objstm_name:
                continue
            container = key.object_number
            # Parse the ObjStm body directly from the byte offset (the brute
            # force pool has no loader wired yet — upstream
            # ``bfSearchForObjStreams`` likewise parses the stream straight off
            # ``source``). ``parse_cos_dictionary`` left the cursor on the
            # ``stream`` keyword.
            try:
                objstm_body = self.parse_cos_stream(d)
                decoded, pairs, first = _read_object_stream_offsets(
                    objstm_body, container
                )
            except (PDFParseError, NotImplementedError, ValueError, OSError):
                # Skip a corrupt object stream — upstream logs and continues.
                continue
            for inner_index, (stored_obj_num, byte_offset) in enumerate(pairs):
                member_key = COSObjectKey(stored_obj_num, 0)
                if member_key in object_offsets:
                    # the member has its own uncompressed definition; that wins
                    continue
                body_view = RandomAccessReadBuffer(decoded[first + byte_offset :])
                body_parser = COSParser(body_view, document=self._document)
                try:
                    parsed = body_parser.parse_direct_object()
                except (PDFParseError, NotImplementedError, ValueError, OSError):
                    body_view.close()
                    continue
                body_view.close()
                if isinstance(parsed, (COSArray, COSDictionary)):
                    parsed.set_direct(False)
                    parsed.set_key(member_key)
                members[member_key] = (container, inner_index, parsed)
        return members

    def bf_search_for_xref_tables(self) -> list[int]:
        """Return the byte offsets of every literal ``xref`` keyword in the
        source (a traditional cross-reference table marker). Mirrors upstream
        ``BruteForceParser.bfSearchForXRefTables``.

        Each candidate must be preceded by whitespace (guarding against the
        trailing ``xref`` of ``startxref``) and followed by whitespace / EOF;
        the ``/XRef`` name (xref-stream ``/Type`` value) is excluded by the
        ``/`` guard so only real table markers are returned."""
        data = self._read_all_bytes()
        ws = self.WHITESPACE
        candidates: list[int] = []
        n = len(data)
        i = self.MINIMUM_SEARCH_OFFSET
        while i <= n - 4:
            j = data.find(b"xref", i)
            if j < 0:
                break
            before_ok = j == 0 or data[j - 1] in ws
            after_ok = j + 4 == n or data[j + 4] in ws
            if before_ok and after_ok and not (j > 0 and data[j - 1] == 0x2F):
                candidates.append(j)
            i = j + 4
        return candidates

    def bf_search_for_xref_streams(self) -> list[int]:
        """Return the ``n g obj`` header offsets of every recovered xref
        STREAM (``/Type /XRef``) object. Mirrors upstream
        ``BruteForceParser.bfSearchForXRefStreams``.

        Each recovered plain object is inspected for a ``/XRef`` + ``/Type``
        marker between its header and the next ``stream`` / ``endobj``; the
        returned offset is the start of the object's leading number — the same
        offset format an xref entry carries."""
        data = self._read_all_bytes()
        n = len(data)
        objects = self.bf_search_for_objects()
        offsets: list[int] = []
        for offset in objects.values():
            self.seek(offset)
            try:
                self.read_int()
                self.skip_whitespace()
                self.read_int()
                self.skip_whitespace()
                if self.read_keyword() != b"obj":
                    continue
                self.skip_whitespace()
                if self.peek_byte() != 0x3C:
                    continue
            except (PDFParseError, ValueError):
                continue
            end = data.find(b"endobj", offset)
            stream_pos = data.find(b"stream", offset)
            if 0 <= stream_pos < end or end < 0:
                end = stream_pos if stream_pos >= 0 else min(offset + 4096, n)
            window = data[offset:end]
            if b"/XRef" not in window or b"/Type" not in window:
                continue
            offsets.append(offset)
        return offsets

    @staticmethod
    def _search_nearest_value(values: list[int], target: int) -> int:
        """Return the element of ``values`` closest to ``target`` (``-1`` if
        empty). Mirrors upstream ``BruteForceParser.searchNearestValue`` —
        first-seen wins on a distance tie (the loop only replaces the current
        best on a strictly smaller absolute difference)."""
        best = -1
        best_diff: int | None = None
        for value in values:
            diff = target - value
            if best_diff is None or abs(best_diff) > abs(diff):
                best_diff = diff
                best = value
        return best

    def bf_search_for_xref(self, start_xref_offset: int) -> int:
        """Brute-force scan the source for an ``xref`` keyword (or an
        xref-stream object header) near ``start_xref_offset`` and return
        the byte offset of the recovered xref. Mirrors upstream
        ``COSParser.bfSearchForXRef`` / ``BruteForceParser.bfSearchForXRef``.

        Both candidate kinds are gathered (traditional ``xref`` tables AND
        ``/Type /XRef`` stream objects); the nearest table and nearest stream
        are computed independently, then the closer of the two is returned.
        On an equal distance the TABLE wins — matching upstream's
        ``Math.abs(differenceTable) > Math.abs(differenceStream)`` branch,
        which only switches to the stream when it is *strictly* nearer.
        Returns ``-1`` if neither candidate can be located.

        The file is searched for candidates only once per parser and the
        returned candidate is removed from them, so a later call never
        returns it again (upstream PDFBOX-6390)."""
        target = max(0, int(start_xref_offset))
        table_candidates = self._bf_search_xref_tables_offsets
        if table_candidates is None:
            table_candidates = self.bf_search_for_xref_tables()
            self._bf_search_xref_tables_offsets = table_candidates
        stream_candidates = self._bf_search_xref_streams_offsets
        if stream_candidates is None:
            stream_candidates = self.bf_search_for_xref_streams()
            self._bf_search_xref_streams_offsets = stream_candidates
        nearest_table = self._search_nearest_value(table_candidates, target)
        nearest_stream = self._search_nearest_value(stream_candidates, target)
        if nearest_table > -1 and nearest_stream > -1:
            difference_table = target - nearest_table
            difference_stream = target - nearest_stream
            if abs(difference_table) > abs(difference_stream):
                stream_candidates.remove(nearest_stream)
                return nearest_stream
            table_candidates.remove(nearest_table)
            return nearest_table
        if nearest_table > -1:
            table_candidates.remove(nearest_table)
            return nearest_table
        if nearest_stream > -1:
            stream_candidates.remove(nearest_stream)
        return nearest_stream

    def _bf_dictionary_at(self, offset: int) -> COSDictionary | None:
        """The dictionary (for a stream, its stream dictionary) of the object
        whose ``n g obj`` header starts at ``offset``, or ``None``.

        The object pool isn't touched: no loaders are attached while the
        trailer is rebuilt, and the objects may still be encrypted."""
        self.seek(offset)
        try:
            self.read_int()
            self.skip_whitespace()
            self.read_int()
            self.skip_whitespace()
            if self.read_keyword() != b"obj":
                return None
            self.skip_whitespace()
            if self._peek_two_bytes() != (0x3C, 0x3C):
                return None
            d = self.parse_cos_dictionary()
        except (PDFParseError, NotImplementedError, ValueError):
            return None
        return d if isinstance(d, COSDictionary) else None

    def _bf_referenced_dictionary(self, reference: COSBase | None) -> COSDictionary | None:
        """The dictionary an indirect ``reference`` points to, looked up in
        the brute-force object map."""
        if not isinstance(reference, COSObject):
            return None
        offset = self.bf_search_for_objects().get(
            COSObjectKey(reference.object_number, reference.generation_number)
        )
        return None if offset is None else self._bf_dictionary_at(offset)

    def bf_search_for_trailer(self, trailer: COSDictionary) -> bool:
        """Search all ``trailer`` markers for a dictionary with a usable
        /Root and fill ``trailer`` from it. Mirrors upstream
        ``BruteForceParser.bfSearchForTrailer``.

        The first one with a valid /Root and /Info is used, else the last one
        with a valid /Root and no /Info, which is optional. A trailer with an
        invalid /Info isn't used; the info dictionary may be found when
        searching all objects."""
        data = self._read_all_bytes()
        info_name = COSName.get_pdf_name("Info")
        # With incremental updates, the last trailer in the file belongs to
        # the newest revision.
        trailer_without_info: COSDictionary | None = None
        position = data.find(b"trailer", self.MINIMUM_SEARCH_OFFSET)
        while position != -1:
            self.seek(position + len(b"trailer"))
            position = data.find(b"trailer", position + len(b"trailer"))
            try:
                self.skip_whitespace()
                if self._peek_two_bytes() != (0x3C, 0x3C):
                    continue
                trailer_dict = self.parse_cos_dictionary()
            except (PDFParseError, NotImplementedError, ValueError):
                _LOG.debug(
                    "An exception occurred during brute force search for trailer - ignoring",
                    exc_info=True,
                )
                continue
            root = self._bf_referenced_dictionary(trailer_dict.get_item(COSName.ROOT))
            if root is None or not self._bf_is_catalog(root):
                continue
            info_ref = trailer_dict.get_item(info_name)
            if not isinstance(info_ref, COSObject):
                trailer_without_info = trailer_dict
                continue
            info = self._bf_referenced_dictionary(info_ref)
            if info is not None and self._bf_is_info(info):
                trailer.set_item(info_name, info_ref)
                self._copy_trailer_items(trailer_dict, trailer)
                return True
        if trailer_without_info is not None:
            self._copy_trailer_items(trailer_without_info, trailer)
            return True
        return False

    def bf_search_for_x_ref_stream_trailer(self, trailer: COSDictionary) -> bool:
        """Use the dictionary of the newest cross-reference stream with a
        root and an encryption dictionary as trailer. Mirrors upstream
        ``BruteForceParser.bfSearchForXRefStreamTrailer``.

        A document using cross-reference streams has no trailer; the streams
        themselves aren't encrypted. The root and the info dictionary aren't
        checked: they can't be decrypted before the decryption is prepared."""
        info_name = COSName.get_pdf_name("Info")
        for offset in sorted(self.bf_search_for_xref_streams(), reverse=True):
            xref_stream = self._bf_dictionary_at(offset)
            if (
                xref_stream is None
                or xref_stream.get_item(COSName.TYPE) != COSName.get_pdf_name("XRef")
                or not isinstance(xref_stream.get_item(COSName.ROOT), COSObject)
                or self._bf_referenced_dictionary(xref_stream.get_item(COSName.ENCRYPT))
                is None
            ):
                continue
            info_ref = xref_stream.get_item(info_name)
            if isinstance(info_ref, COSObject):
                trailer.set_item(info_name, info_ref)
            self._copy_trailer_items(xref_stream, trailer)
            return True
        return False

    def _copy_trailer_items(self, trailer_dict: COSDictionary, trailer: COSDictionary) -> None:
        """Copy the root, the encryption dictionary and the ID of a found
        trailer. Mirrors upstream ``BruteForceParser.copyTrailerItems``."""
        trailer.set_item(COSName.ROOT, trailer_dict.get_item(COSName.ROOT))
        encrypt = trailer_dict.get_item(COSName.ENCRYPT)
        if self._bf_referenced_dictionary(encrypt) is not None:
            trailer.set_item(COSName.ENCRYPT, encrypt)
        document_id = trailer_dict.get_item(COSName.ID)
        if isinstance(document_id, COSArray):
            trailer.set_item(COSName.ID, document_id)

    @staticmethod
    def _bf_is_catalog(dictionary: COSDictionary) -> bool:
        """Mirrors upstream ``BruteForceParser.isCatalog``: FDF root
        dictionaries omit /Type (PDFBOX-3639)."""
        return dictionary.get_item(COSName.TYPE) == COSName.get_pdf_name(
            "Catalog"
        ) or dictionary.contains_key("FDF")

    @staticmethod
    def _bf_is_info(dictionary: COSDictionary) -> bool:
        """Mirrors upstream ``BruteForceParser.isInfo``."""
        if any(dictionary.contains_key(key) for key in ("Parent", "A", "Dest")):
            return False
        return any(
            dictionary.contains_key(key)
            for key in (
                "ModDate",
                "Title",
                "Author",
                "Subject",
                "Keywords",
                "Creator",
                "Producer",
                "CreationDate",
            )
        )

    def rebuild_trailer(self) -> COSDictionary:
        """Reconstruct a trailer dictionary by scanning every recovered
        object for ``/Root``, ``/Info``, ``/Encrypt``, and ``/ID``
        candidates. Mirrors upstream ``COSParser.rebuildTrailer``.

        A ``trailer`` dictionary or, for a document using cross-reference
        streams, the dictionary of the newest such stream is used when one
        with a usable /Root exists (upstream PDFBOX-6396): only these carry
        the encryption entries. Otherwise the first object that owns a
        ``/Type /Catalog`` entry wins for ``/Root``; the first object
        containing standard document-info keys (``/CreationDate``, ``/Producer``, ``/Title``, ...)
        wins for ``/Info``. ``/Encrypt`` and ``/ID`` are copied from any object
        whose dictionary advertises them. The reconstructed trailer also
        receives a ``/Size`` equal to ``max(object_number) + 1``."""
        objects = self.bf_search_for_objects()
        trailer = COSDictionary()
        if not objects:
            return trailer
        if self.bf_search_for_trailer(trailer) or self.bf_search_for_x_ref_stream_trailer(
            trailer
        ):
            trailer.set_int(
                COSName.get_pdf_name("Size"),
                max(key.object_number for key in objects) + 1,
            )
            return trailer
        max_obj = 0
        info_keys = {
            COSName.get_pdf_name("CreationDate"),
            COSName.get_pdf_name("ModDate"),
            COSName.get_pdf_name("Producer"),
            COSName.get_pdf_name("Creator"),
            COSName.get_pdf_name("Title"),
            COSName.get_pdf_name("Author"),
            COSName.get_pdf_name("Subject"),
            COSName.get_pdf_name("Keywords"),
        }
        catalog_name = COSName.get_pdf_name("Catalog")
        type_name = COSName.get_pdf_name("Type")
        encrypt_name = COSName.get_pdf_name("Encrypt")
        id_name = COSName.get_pdf_name("ID")
        root_name = COSName.get_pdf_name("Root")
        info_name = COSName.get_pdf_name("Info")
        size_name = COSName.get_pdf_name("Size")
        fdf_name = COSName.get_pdf_name("FDF")
        for key, offset in objects.items():
            if key.object_number > max_obj:
                max_obj = key.object_number
            d = self._bf_dictionary_at(offset)
            if d is None:
                continue
            # /Root candidate: dictionary advertises /Type /Catalog, or it
            # carries an /FDF entry (FDF root dictionaries omit /Type but are
            # equally valid catalogs — PDFBOX-3639). Mirrors upstream
            # ``BruteForceParser.isCatalog`` (Java line 763-767):
            # ``COSName.CATALOG.equals(getCOSName(TYPE)) || containsKey(FDF)``.
            is_catalog = (
                d.get_item(type_name) is catalog_name or d.contains_key(fdf_name)
            )
            if not trailer.contains_key(root_name) and is_catalog:
                trailer.set_item(
                    root_name,
                    self._make_indirect_reference(
                        key.object_number, key.generation_number
                    ),
                )
            # /Info candidate: dictionary contains a known info key.
            if (
                not trailer.contains_key(info_name)
                and any(d.get_item(k) is not None for k in info_keys)
                and not is_catalog
            ):
                trailer.set_item(
                    info_name,
                    self._make_indirect_reference(
                        key.object_number, key.generation_number
                    ),
                )
            # /Encrypt: copy reference / direct value through verbatim.
            if not trailer.contains_key(encrypt_name):
                enc = d.get_item(encrypt_name)
                if enc is not None:
                    trailer.set_item(encrypt_name, enc)
            # /ID: same.
            if not trailer.contains_key(id_name):
                ids = d.get_item(id_name)
                if ids is not None:
                    trailer.set_item(id_name, ids)
        trailer.set_item(size_name, COSInteger.get(max_obj + 1))
        return trailer

    def parse_xref_stream(
        self,
        xref_stream_dict: COSDictionary,
        xref_table: dict[COSObjectKey, int] | None = None,
    ) -> dict[COSObjectKey, int]:
        """Tolerantly parse a PDF 1.5+ xref-stream trailer dictionary's
        ``/W`` and ``/Index`` arrays and return an
        ``{COSObjectKey: in-stream-byte-offset}`` map. Mirrors upstream
        ``COSParser.parseXrefStream`` (the dictionary-shape inspection
        half — the body decode lives in
        ``PDFParser._decode_xref_stream_entries``).

        ``/W`` may have any non-negative element widths (0 means "field
        absent"); ``/Index`` defaults to ``[0 /Size]`` when missing. The
        return value records the *byte position within the decoded
        stream body* at which each entry starts, so callers that need to
        reach into a partially-parsed body can do so without re-walking
        ``/Index`` themselves.

        ``xref_table`` is accepted for API parity (upstream merges into a
        shared map) but defaults to a fresh dict; the populated map is
        always returned to the caller."""
        if xref_table is None:
            xref_table = {}
        w_obj = xref_stream_dict.get_dictionary_object(COSName.get_pdf_name("W"))
        if not isinstance(w_obj, COSArray):
            raise PDFParseError("xref stream missing /W array")
        w = []
        for i in range(w_obj.size()):
            v = w_obj.get(i)
            if isinstance(v, COSInteger):
                w.append(v.int_value())
            elif isinstance(v, COSFloat):
                w.append(int(v.float_value()))
            else:
                w.append(0)
        # Pad /W out to at least three fields — older malformed encoders
        # sometimes ship a 2-element array (omitting the trailing
        # generation slot).
        while len(w) < 3:
            w.append(0)
        if any(v < 0 for v in w):
            raise PDFParseError("xref stream /W contains a negative width")
        entry_size = sum(w)
        if entry_size <= 0:
            raise PDFParseError("xref stream /W defines a zero-byte entry")
        # PDFBOX-6037: an entry wider than 20 bytes is nonsensical (the
        # spec caps practical widths well below this). Mirrors upstream
        # ``PDFXrefStreamParser.initParserValues``.
        if entry_size > 20:
            raise PDFParseError(
                f"xref stream /W defines an entry wider than 20 bytes: {w!r}"
            )
        # /Index defaults to [0 /Size] per ISO 32000-1 §7.5.8.2.
        index_obj = xref_stream_dict.get_dictionary_object(COSName.get_pdf_name("Index"))
        index_pairs: list[tuple[int, int]] = []
        if isinstance(index_obj, COSArray):
            # Upstream ``PDFXrefStreamParser.initParserValues`` rejects
            # an empty /Index or one whose length is odd — the array
            # must be a sequence of ``[first count]`` pairs.
            if index_obj.size() == 0 or index_obj.size() % 2 == 1:
                raise PDFParseError(
                    f"xref stream /Index has odd or empty length: {index_obj.size()}"
                )
            i = 0
            while i + 1 < index_obj.size():
                first_obj = index_obj.get(i)
                count_obj = index_obj.get(i + 1)
                # Upstream rejects non-integer entries with
                # "Xref stream must have integer in /Index array".
                if not isinstance(first_obj, COSInteger) or not isinstance(
                    count_obj, COSInteger
                ):
                    raise PDFParseError(
                        "xref stream /Index entries must be integers"
                    )
                first = first_obj.int_value()
                count = count_obj.int_value()
                _validate_xref_index_pair(first, count)
                index_pairs.append((first, count))
                i += 2
        if not index_pairs:
            size_obj = xref_stream_dict.get_dictionary_object(
                COSName.get_pdf_name("Size")
            )
            size = size_obj.int_value() if isinstance(size_obj, COSInteger) else 0
            _validate_xref_index_pair(0, size)
            index_pairs = [(0, size)]
        body_offset = 0
        for first_obj_num, count in index_pairs:
            if count <= 0:
                continue
            for object_index in range(count):
                xref_table[COSObjectKey(first_obj_num + object_index, 0)] = body_offset
                body_offset += entry_size
        return xref_table

    # ---------- trailer-resolver hook (org.apache.pdfbox.pdfparser.COSParser:322) ----------

    def reset_trailer_resolver(self) -> bool:
        """Indicate whether the xref-trailer-resolver should be reset
        once :meth:`retrieve_trailer` finishes. Subclasses that need the
        resolver state preserved (typically because they perform their
        own additional walks afterwards) override this to return
        ``False``. Mirrors upstream
        ``COSParser.resetTrailerResolver()`` (Java line 322)."""
        return True

    # ---------- trailer retrieval (org.apache.pdfbox.pdfparser.COSParser:252) ----------

    def retrieve_trailer(self) -> COSDictionary | None:
        """Read the trailer dictionary from the source. The default
        pypdfbox flow drives the full xref chain through ``PDFParser``;
        this method is the upstream-named entry point. Mirrors upstream
        ``COSParser.retrieveTrailer()`` (Java line 252).

        When a bound document already carries a trailer (because
        ``PDFParser.parse`` ran), that trailer is returned directly.
        Otherwise this falls back to :meth:`rebuild_trailer` in lenient
        mode and raises ``PDFParseError`` in strict mode — matching the
        upstream branch where ``isLenient`` toggles the brute-force
        recovery path."""
        if self._document is not None:
            existing = self._document.get_trailer()
            if existing is not None:
                return existing
        if not self._lenient:
            raise PDFParseError(
                "retrieve_trailer requires PDFParser-driven xref walk in "
                "strict mode; bind a document or run PDFParser.parse() first"
            )
        rebuilt = self.rebuild_trailer()
        self._trailer_was_rebuild = True
        return rebuilt

    # ---------- COSObject dereference (org.apache.pdfbox.pdfparser.COSParser:621) ----------

    def dereference_cos_object(self, obj: COSObject) -> COSBase | None:
        """Resolve ``obj`` (a ``COSObject`` placeholder) to its underlying
        ``COSBase`` value. The source position is preserved across the
        call. Mirrors upstream ``COSParser.dereferenceCOSObject(COSObject)``
        (Java line 621) — the protected override of
        ``ICOSParser.dereferenceCOSObject``.

        With a bound document the resolution routes through the pool's
        installed loader; without one the call returns the placeholder's
        currently-attached payload (or ``None``)."""
        current_pos = self.position
        try:
            key = COSObjectKey(obj.object_number, obj.generation_number)
            parsed = self.parse_object_dynamically(
                key.object_number, key.generation_number, False
            )
            if parsed is not None:
                # Match upstream's setDirect(false) + setKey(key) on the
                # resolved payload — only `set_direct` exists today.
                if hasattr(parsed, "set_direct"):
                    with contextlib.suppress(Exception):
                        parsed.set_direct(False)
                if hasattr(parsed, "set_key"):
                    with contextlib.suppress(Exception):
                        parsed.set_key(key)
            return parsed
        finally:
            if current_pos > 0:
                with contextlib.suppress(Exception):
                    self.seek(current_pos)

    # ---------- random-access view (org.apache.pdfbox.pdfparser.COSParser:639) ----------

    def create_random_access_read_view(
        self, start_position: int, stream_length: int
    ) -> RandomAccessRead:
        """Return a ``RandomAccessReadView`` over ``[start_position,
        start_position + stream_length)`` of this parser's source. Mirrors
        upstream ``COSParser.createRandomAccessReadView(long, long)``
        (Java line 639) — used by stream-body code that wants a sliced
        view without loading bytes into memory."""
        return self._src.create_view(int(start_position), int(stream_length))

    # ---------- compressed-object loader (org.apache.pdfbox.pdfparser.COSParser:812) ----------

    def parse_object_stream_object(
        self, objstm_obj_nr: int, key: COSObjectKey
    ) -> COSBase | None:
        """Parse one specific compressed object identified by ``key`` from
        the object stream whose container has number ``objstm_obj_nr``.
        Mirrors upstream ``COSParser.parseObjectStreamObject(long,
        COSObjectKey)`` (Java line 812).

        Implementation walks the same code path as :meth:`parse_object_stream`
        but returns only the requested object (and registers all its
        siblings in the document pool as a side-effect). Returns ``None``
        when the object is not present in the stream."""
        if self._document is None:
            raise PDFParseError(
                f"parse_object_stream_object({objstm_obj_nr}, {key}): "
                "no document bound to parser"
            )
        # parse_object_stream populates the pool and returns a list in
        # storage order; the resolved object is then read out of the pool.
        self.parse_object_stream(int(objstm_obj_nr))
        if not self._document.has_object(key):
            return None
        return self._document.get_object_from_pool(key).get_object()

    # ---------- COSStream parsing (org.apache.pdfbox.pdfparser.COSParser:904) ----------

    def parse_cos_stream(self, dic: COSDictionary) -> COSStream:
        """Read a stream body (``stream ... endstream``) immediately
        following the dictionary ``dic`` and return the resulting
        ``COSStream`` (with ``dic``'s entries copied onto it). The
        ``stream`` keyword must already be the next token. Mirrors
        upstream ``COSParser.parseCOSStream(COSDictionary)`` (Java line
        904).

        Direct integer ``/Length`` is required by this implementation —
        an indirect-reference ``/Length`` raises ``NotImplementedError``
        and the resolution lives in ``PDFParser`` (which has full xref
        access). Trailing whitespace before ``endstream`` is tolerated."""
        # Consume the 'stream' keyword (mirrors upstream's leading
        # readString() — already validated by the caller in upstream).
        self.skip_whitespace()
        kw = self.read_keyword()
        if kw != b"stream":
            raise PDFParseError(
                f"expected 'stream' keyword, got {kw!r}", position=self.position
            )
        stream = self._build_stream_from_dict(dic)
        self._read_stream_body_into(stream)
        return stream

    # ---------- page-tree validation (org.apache.pdfbox.pdfparser.COSParser:1403) ----------

    def check_pages(self, root: COSDictionary) -> None:
        """Validate that the document's page tree (``root[/Pages]``) is
        a dictionary. When the trailer was rebuilt by the brute-force
        recovery path, also walk every ``/Kids`` entry and prune those
        whose targets are missing or invalid. Mirrors upstream
        ``COSParser.checkPages(COSDictionary)`` (Java line 1403).

        Raises ``PDFParseError`` (upstream's ``IOException``) when the
        page-tree root is not a dictionary."""
        pages_name = COSName.get_pdf_name("Pages")
        if self._trailer_was_rebuild:
            pages = root.get_dictionary_object(pages_name)
            if isinstance(pages, COSDictionary):
                self.check_pages_dictionary(pages, set())
        if not isinstance(root.get_dictionary_object(pages_name), COSDictionary):
            raise PDFParseError("Page tree root must be a dictionary")

    def check_pages_dictionary(
        self, pages_dict: COSDictionary, seen: set[COSObject]
    ) -> int:
        """Recursive worker for :meth:`check_pages`. Mirrors private
        upstream ``checkPagesDictionary`` (Java line 1420) — exposed
        publicly here so the parity audit recognises the 1:1 port.

        Walks ``pages_dict[/Kids]`` removing entries whose targets are
        missing or invalid, recurses through nested ``/Pages`` nodes,
        counts ``/Page`` leaves, and writes the resulting tally back to
        ``pages_dict[/Count]``."""
        kids_name = COSName.get_pdf_name("Kids")
        type_name = COSName.get_pdf_name("Type")
        count_name = COSName.get_pdf_name("Count")
        kids = pages_dict.get_dictionary_object(kids_name)
        number_of_pages = 0
        if isinstance(kids, COSArray):
            removals: list[COSBase] = []
            for kid in list(kids):
                if not isinstance(kid, COSObject) or kid in seen:
                    removals.append(kid)
                    continue
                # Upstream ``checkPagesDictionary`` reaches each kid via
                # ``COSObject.getObject``, which swallows the dereference
                # IOException and yields null for a broken / truncated kid; the
                # null kid is then pruned. pypdfbox's get_object propagates, so
                # tolerate the failure here to keep the same prune-on-broken-kid
                # outcome.
                try:
                    kid_obj = kid.get_object()
                except (PDFParseError, OSError):
                    removals.append(kid)
                    continue
                if kid_obj is None or kid_obj is COSNull.NULL:
                    removals.append(kid)
                    continue
                if isinstance(kid_obj, COSDictionary):
                    type_obj = kid_obj.get_dictionary_object(type_name)
                    if isinstance(type_obj, COSName) and type_obj.name == "Pages":
                        seen.add(kid)
                        number_of_pages += self.check_pages_dictionary(
                            kid_obj, seen
                        )
                    elif isinstance(type_obj, COSName) and type_obj.name == "Page":
                        number_of_pages += 1
            for victim in removals:
                with contextlib.suppress(Exception):
                    kids.remove(victim)
        pages_dict.set_item(count_name, COSInteger.get(number_of_pages))
        return number_of_pages

    # ---------- encryption surface (org.apache.pdfbox.pdfparser.COSParser:1829) ----------

    def get_encryption(self):  # type: ignore[no-untyped-def]
        """Return the ``PDEncryption`` instance bound to this parser, or
        ``None`` when the document is not encrypted. The document must
        have been parsed first. Mirrors upstream
        ``COSParser.getEncryption()`` (Java line 1829).

        pypdfbox stores the encryption metadata at the ``PDFParser``
        layer — when the parser is unbound this returns ``None``; when a
        document is bound, the trailer's ``/Encrypt`` dictionary is wrapped
        as a ``PDEncryption`` if available (matches the upstream
        accessor's read-only contract)."""
        if self._document is None:
            raise PDFParseError(
                "You must parse the document first before calling get_encryption()"
            )
        enc_dict = self._document.get_encryption_dictionary()
        if enc_dict is None:
            return None
        # Local import to avoid a cos_parser → pdmodel.encryption cycle at
        # module load.
        try:
            from pypdfbox.pdmodel.encryption.pd_encryption import PDEncryption
        except ImportError:  # pragma: no cover - module always importable here
            return enc_dict
        return PDEncryption(enc_dict)

    def get_access_permission(self):  # type: ignore[no-untyped-def]
        """Return the ``AccessPermission`` derived from the security
        handler attached during decryption preparation, or ``None`` when
        the document is unencrypted / not yet decrypted. Mirrors upstream
        ``COSParser.getAccessPermission()`` (Java line 1846).

        Requires a bound document — without one this raises
        ``PDFParseError`` (upstream throws ``IOException``)."""
        if self._document is None:
            raise PDFParseError(
                "You must parse the document first before calling "
                "get_access_permission()"
            )
        # pypdfbox surfaces AccessPermission off the security handler at
        # the PDFParser layer. Without a handler bound to the parser we
        # return None (the document is either unencrypted, or decryption
        # hasn't been prepared yet).
        handler = getattr(self, "_security_handler", None)
        if handler is None:
            return None
        if hasattr(handler, "get_current_access_permission"):
            return handler.get_current_access_permission()
        return None

    def prepare_decryption(self) -> None:
        """Stage the security handler for the bound document so subsequent
        object reads go through decryption. Mirrors upstream
        ``COSParser.prepareDecryption()`` (Java line 1862).

        pypdfbox does the heavy lifting in
        ``PDFParser._prepare_security_handler_if_needed`` — this entry
        point exists to make the upstream call surface available on
        ``COSParser`` itself for downstream callers driving an
        already-loaded document."""
        if self._document is None:
            return
        enc_dict = self._document.get_encryption_dictionary()
        if enc_dict is None:
            return
        # Idempotent: do nothing if a handler is already attached.
        if getattr(self, "_security_handler", None) is not None:
            return
        # We don't pull in the standard security handler here — that
        # binding lives in ``PDFParser._prepare_security_handler_if_needed``
        # (which has access to the password). Subclasses (PDFParser) call
        # super().prepare_decryption() then perform the heavy work.

    def get_security_handler(self) -> Any:
        """Return the security handler bound to this parser.

        Mirrors upstream ``COSParser.getSecurityHandler()`` (Java line
        1820). Returns the handler the document was decrypted with, or
        ``None`` for unencrypted PDFs / parsers that never staged
        decryption. The document must already be parsed."""
        return getattr(self, "_security_handler", None)

    def read_object_marker(self) -> None:
        """Consume the literal ``obj`` keyword. Mirrors upstream
        ``COSParser.readObjectMarker()`` (Java line 1543) — a thin
        wrapper around :meth:`read_expected_string` used by subclasses
        that hand-walk the indirect-object preamble."""
        self.read_expected_string(self.OBJ_MARKER, True)

    def parse_cos_literal_string(self) -> COSString:
        """Parse a ``(...)`` literal PDF string.

        Mirrors upstream ``COSParser.parseCOSLiteralString()`` (Java
        line 1903) — wraps :meth:`read_literal_string` into a
        :class:`COSString`. Used by subclasses that need to dispatch
        on the leading ``(`` token themselves."""
        return COSString(self.read_literal_string())

    # ---------- xref-recovery / startxref / trailer parsing ----------
    #
    # Upstream's ``COSParser`` private xref-recovery helpers, surfaced
    # here under upstream's snake_cased names. Most are 1:1 ports of the
    # Java logic; a handful diverge minimally to fit pypdfbox's
    # call-graph (notably ``get_brute_force_parser`` returns ``self``
    # because we inline brute-force scans on this class instead of
    # delegating to a separate ``BruteForceParser``).

    def init(self) -> None:
        """Apply the ``SYSPROP_EOFLOOKUPRANGE`` system property override
        (when set) to the ``%%EOF`` lookup range. Mirrors upstream
        ``COSParser.init(StreamCacheCreateFunction)`` (Java line 205).

        pypdfbox does not consult the JVM's system-property table — the
        upstream init also constructs a ``COSDocument`` from the
        provided stream-cache factory, but pypdfbox passes the document
        in via ``__init__``. The method exists for parity callers and is
        a no-op when no environment override is present (matches
        upstream when the property is unset)."""
        import os  # local import keeps cos_parser import-cheap
        override = os.environ.get(self.SYSPROP_EOFLOOKUPRANGE)
        if override is None:
            return
        try:
            self.set_eof_lookup_range(int(override))
        except ValueError:
            # Upstream LOG.warn — silent here (stdlib logging
            # is acceptable; we don't want chatty parser output).
            return

    def get_startxref_offset(self) -> int:
        """Locate the ``startxref`` marker by scanning the trailing
        ``read_trail_bytes`` window of the source for ``%%EOF`` and
        walking backwards to ``startxref``. Returns the absolute byte
        offset of ``startxref`` within the source. Mirrors upstream
        ``COSParser.getStartxrefOffset()`` (Java line 497).

        Raises ``PDFParseError`` (upstream ``IOException``) when the
        ``startxref`` marker is missing. Strict mode also rejects a
        missing ``%%EOF`` marker; lenient mode treats it as if it
        appeared at the end of the buffer."""
        if self._file_len < 0:
            raise PDFParseError("source length unknown; cannot locate startxref")
        trail_byte_count = (
            min(self._read_trail_bytes, self._file_len)
        )
        skip_bytes = self._file_len - trail_byte_count
        saved = self.position
        try:
            self._src.seek(skip_bytes)
            buf = bytearray(trail_byte_count)
            off = 0
            while off < trail_byte_count:
                read = self._src.read_into(buf, off, trail_byte_count - off)
                if read < 1:
                    raise PDFParseError(
                        "No more bytes to read for trailing buffer, "
                        f"but expected: {trail_byte_count - off}"
                    )
                off += read
        finally:
            self._src.seek(max(saved, 0))
        buf_off = self.last_index_of(self.EOF_MARKER, buf, len(buf))
        if buf_off < 0:
            if self._lenient:
                buf_off = len(buf)
            else:
                raise PDFParseError(
                    f"Missing end of file marker {self.EOF_MARKER!r}"
                )
        buf_off = self.last_index_of(self.STARTXREF_MARKER, buf, buf_off)
        if buf_off < 0:
            raise PDFParseError("Missing 'startxref' marker.")
        return skip_bytes + buf_off

    def parse_start_xref(self) -> int:
        """Read the ``startxref`` keyword + integer offset at the current
        position and return the offset (or ``-1`` when the keyword does
        not appear). Mirrors upstream ``COSParser.parseStartXref()``
        (Java line 1472)."""
        start_xref = -1
        if self.is_string(self.STARTXREF_MARKER):
            self.read_keyword()  # consume 'startxref'
            self.skip_spaces()
            start_xref = self.read_long()
        return start_xref

    def parse_trailer(self) -> bool:
        """Parse the ``trailer << ... >>`` block at the current source
        position and return ``True`` on success. The parsed dictionary
        is returned via :meth:`get_document` -> trailer when a document
        is bound; without one this method only validates the structure.
        Mirrors upstream ``COSParser.parseTrailer()`` (Java line 1537).

        Lenient mode tolerates extra leading digit lines (PDFBOX-1739
        — RegisSTAR documents) and a trailer that runs onto the same
        line as the keyword (no EOL after ``trailer``)."""
        trailer_offset = self.position
        if self._lenient:
            next_character = self.peek()
            while (
                next_character != 0x74  # 't'
                and next_character != RandomAccessRead.EOF
                and self.is_digit(next_character)
            ):
                # Skip a leading digit line; keep retrying.
                self.read_line()
                next_character = self.peek()
        if self.peek() != 0x74:
            return False
        current_offset = self.position
        next_line = self.read_line().strip()
        if next_line != "trailer":
            if next_line.startswith("trailer"):
                # EOL missing after 'trailer'; jump just past the keyword.
                self._src.seek(current_offset + len("trailer"))
            else:
                return False
        self.skip_spaces()
        parsed_trailer = self.parse_cos_dictionary()
        if self._document is not None:
            existing = self._document.get_trailer()
            if existing is None:
                self._document.set_trailer(parsed_trailer)
        self._last_parsed_trailer = parsed_trailer
        self.skip_spaces()
        # silence "trailer_offset unused" — kept to mirror upstream's
        # local but not strictly needed for the return contract.
        _ = trailer_offset
        return True

    def parse_xref(self, start_xref_offset: int) -> COSDictionary | None:
        """Parse the cross-reference chain starting at
        ``start_xref_offset`` and return the resolved trailer dictionary.
        Mirrors upstream ``COSParser.parseXref(long)`` (Java line 334).

        Walks ``/Prev`` references through every linked xref section
        (traditional ``xref`` table or PDF 1.5+ xref-stream object).
        ``/Prev`` loops are detected via a visited-offset set and raise
        ``PDFParseError``. The full implementation (with hybrid
        ``/XRefStm`` handling and document-pool population) lives in
        ``PDFParser`` — this entry point provides the upstream call
        surface and delegates to :meth:`parse_xref_table` /
        :meth:`parse_xref_obj_stream` for the per-section work."""
        self._src.seek(start_xref_offset)
        start = max(0, self.parse_start_xref())
        fixed = self.check_x_ref_offset(start)
        if fixed > -1:
            start = fixed
        if self._document is not None:
            with contextlib.suppress(Exception):
                self._document.set_start_xref(start)
        prev = start
        prev_set: set[int] = set()
        trailer: COSDictionary | None = None
        while prev > 0:
            if prev in prev_set:
                raise PDFParseError(f"/Prev loop at offset {prev}")
            prev_set.add(prev)
            self._src.seek(prev)
            self.skip_spaces()
            prev_set.add(self.position)
            if self.peek() == 0x78:  # 'x'
                if not self.parse_xref_table(prev) or not self.parse_trailer():
                    raise PDFParseError(
                        f"Expected trailer object at offset {self.position}"
                    )
                trailer = getattr(self, "_last_parsed_trailer", None)
                if trailer is None:  # pragma: no cover - parse_trailer sets this
                    return None
                prev_obj = trailer.get_dictionary_object(
                    COSName.get_pdf_name("Prev")
                )
                prev = prev_obj.int_value() if isinstance(prev_obj, COSInteger) else 0
            else:
                # xref-stream object: parse and read /Prev from its dict.
                prev = self.parse_xref_obj_stream(prev, True)
        return trailer

    def parse_xref_obj_stream(
        self, obj_byte_offset: int, is_standalone: bool = True
    ) -> int:
        """Parse the xref-stream object header at ``obj_byte_offset``
        (consuming the ``n g obj`` prefix and the trailing stream body)
        and return the value of the ``/Prev`` entry, or ``-1`` when the
        dictionary lacks one. Mirrors upstream
        ``COSParser.parseXrefObjStream(long, boolean)`` (Java line
        465).

        ``is_standalone`` mirrors upstream's flag — when ``True`` the
        parsed dictionary is registered as the active trailer; when
        ``False`` (hybrid xref) the dictionary is parsed only for its
        ``/Prev`` link."""
        self._src.seek(obj_byte_offset)
        self.read_object_number()
        self.read_generation_number()
        self.read_expected_string(b"obj", True)
        body = self.parse_direct_object()
        if not isinstance(body, COSDictionary):
            raise PDFParseError(
                "xref-stream object body is not a dictionary",
                position=self.position,
            )
        if is_standalone and self._document is not None:
            with contextlib.suppress(Exception):
                self._document.set_trailer(body)
        # Promote + read body so the parser advances past 'endstream'
        # (matches upstream's parseCOSStream call).
        self.skip_spaces()
        if self.peek() == 0x73:  # 's' — stream
            kw = self.read_keyword()
            if kw == b"stream":
                stream = self._build_stream_from_dict(body)
                with contextlib.suppress(NotImplementedError, PDFParseError):
                    self._read_stream_body_into(stream)
        prev_obj = body.get_dictionary_object(COSName.get_pdf_name("Prev"))
        return prev_obj.int_value() if isinstance(prev_obj, COSInteger) else -1

    def get_object_offset(
        self, obj_key: COSObjectKey, require_existing_not_compressed: bool
    ) -> int | None:
        """Look up ``obj_key`` in the document's xref table and return
        the byte offset (positive) or compressed-objstm reference
        (negative — magnitude is the ObjStm container number). Returns
        ``None`` when the key is unknown. Mirrors upstream
        ``COSParser.getObjectOffset(COSObjectKey, boolean)`` (Java line
        690).

        In lenient mode an unknown key triggers a brute-force scan; the
        recovered offset is recorded back into the xref table. Strict
        mode (``require_existing_not_compressed`` true) raises when the
        key is missing or points at a compressed object."""
        if self._document is None:
            if require_existing_not_compressed:
                raise PDFParseError(
                    f"Object must be defined and must not be compressed object: "
                    f"{obj_key.object_number}:{obj_key.generation_number}"
                )
            return None
        xref_table = self._document.get_xref_table()
        offset = xref_table.get(obj_key)
        if offset is None and self._lenient:
            scanned = self.get_brute_force_parser().bf_search_for_objects()
            offset = scanned.get(obj_key)
            if offset is not None:
                xref_table[obj_key] = offset
        if require_existing_not_compressed and (offset is None or offset <= 0):
            raise PDFParseError(
                f"Object must be defined and must not be compressed object: "
                f"{obj_key.object_number}:{obj_key.generation_number}"
            )
        return offset

    def parse_file_object(
        self, obj_offset: int, obj_key: COSObjectKey
    ) -> COSBase | None:
        """Parse the indirect-object definition stored at
        ``obj_offset`` and return its body. Mirrors upstream
        ``COSParser.parseFileObject(Long, COSObjectKey)`` (Java line
        717).

        The header ``n g obj`` is validated against ``obj_key`` (an
        upstream ``IOException`` is raised on mismatch — pypdfbox uses
        ``PDFParseError``). Stream objects are promoted via
        :meth:`parse_cos_stream`. Encryption is not applied here —
        decryption happens at the ``PDFParser`` layer where the
        security handler lives."""
        self._src.seek(obj_offset)
        read_obj_nr = self.read_object_number()
        read_obj_gen = self.read_generation_number()
        self.read_expected_string(b"obj", True)
        if (
            read_obj_nr != obj_key.object_number
            or read_obj_gen != obj_key.generation_number
        ):
            raise PDFParseError(
                f"XREF for {obj_key.object_number}:{obj_key.generation_number} "
                f"points to wrong object: {read_obj_nr}:{read_obj_gen} at "
                f"offset {obj_offset}"
            )
        self.skip_spaces()
        parsed = self.parse_direct_object()
        self.skip_spaces()
        end_kw = self.read_keyword()
        if end_kw == b"stream":
            self._src.rewind(len(b"stream"))
            if isinstance(parsed, COSDictionary):
                parsed = self.parse_cos_stream(parsed)
            else:
                raise PDFParseError(
                    f"Stream not preceded by dictionary (offset: {obj_offset})."
                )
            self.skip_spaces()
            with contextlib.suppress(PDFParseError):
                self.read_keyword()  # consume trailing 'endobj'
        return parsed

    def get_length(self, length_base_obj: COSBase | None) -> COSBase | None:
        """Resolve a stream's ``/Length`` entry to a ``COSNumber``
        (``COSInteger`` / ``COSFloat``). Mirrors upstream
        ``COSParser.getLength(COSBase)`` (Java line 854).

        Returns ``None`` when the input is ``None`` or resolves to
        ``COSNull``. Raises ``PDFParseError`` when an indirect-reference
        ``/Length`` cannot be resolved or when the resolved type is
        wrong (upstream throws ``IOException``)."""
        if length_base_obj is None:
            return None
        if isinstance(length_base_obj, (COSInteger, COSFloat)):
            return length_base_obj
        if isinstance(length_base_obj, COSObject):
            length = length_base_obj.get_object()
            if length is None:
                raise PDFParseError("Length object content was not read.")
            if length is COSNull.NULL:
                return None
            if isinstance(length, (COSInteger, COSFloat)):
                return length
            raise PDFParseError(
                f"Wrong type of referenced length object {length_base_obj}: "
                f"{type(length).__name__}"
            )
        raise PDFParseError(
            f"Wrong type of length object: {type(length_base_obj).__name__}"
        )

    def read_until_end_stream(self, out: bytearray | None = None) -> int:
        """Scan forward from the current source position until
        ``endstream`` (or ``endobj`` — some malformed producers omit
        ``endstream``) and return the number of body bytes consumed.
        Mirrors upstream
        ``COSParser.readUntilEndStream(EndstreamFilterStream)`` (Java
        line 983).

        ``out`` is an optional ``bytearray`` that receives the body
        bytes as they're consumed; pass ``None`` to skip without
        recording. The returned length excludes the terminator
        keyword."""
        endstream = self.ENDSTREAM_MARKER
        endobj = self.ENDOBJ_MARKER
        consumed = 0
        match: bytes = b""
        match_target = endstream
        match_off = 0
        while True:
            b = self._src.read()
            if b == RandomAccessRead.EOF:
                break
            if b == match_target[match_off]:
                match_off += 1
                if match_off == len(match_target):
                    # Found the terminator — rewind so the keyword stays
                    # readable to callers (matches upstream which leaves
                    # the source positioned just past the keyword's
                    # final byte; we mirror that by NOT rewinding).
                    return consumed
            else:
                # Reset / re-evaluate. If we'd matched 'endst' but the
                # next byte is 'r' (endobj), upstream switches keywords
                # at offset 3 ('endo' vs 'ends').
                if match_off == 3 and b == endobj[3]:
                    match_target = endobj
                    match_off += 1
                    consumed += match_off
                    match_off = 0
                    continue
                # Append the consumed-but-unmatched prefix to the body.
                if match_off > 0:
                    if out is not None:
                        out.extend(match_target[:match_off])
                    consumed += match_off
                    match_off = 0
                    match_target = endstream
                # Now record this byte.
                if out is not None:
                    out.append(b)
                consumed += 1
                _ = match  # placeholder; upstream uses a quick-test
                # buffer that we don't need for parity correctness.
        return consumed

    def validate_stream_length(self, stream_length: int) -> bool:
        """Return ``True`` when seeking ``stream_length`` bytes forward
        from the current source position lands on an ``endstream``
        keyword. Mirrors upstream
        ``COSParser.validateStreamLength(long)`` (Java line 1077).

        Used by stream-body parsing as a fast path: if ``/Length`` looks
        sane the body bytes can be skipped wholesale; otherwise the
        parser falls back to :meth:`read_until_end_stream`."""
        origin_offset = self.position
        if stream_length == 0:
            return False
        if stream_length < 0:
            return False
        expected_end = origin_offset + stream_length
        if self._file_len > 0 and expected_end > self._file_len:
            return False
        try:
            self._src.seek(expected_end)
            self.skip_spaces()
            end_stream_found = self.is_string(self.ENDSTREAM_MARKER)
        finally:
            self._src.seek(origin_offset)
        return end_stream_found

    def check_x_ref_offset(self, start_x_ref_offset: int) -> int:
        """Validate the byte offset claimed for the cross-reference
        table/stream and return either the original offset, a
        brute-force-recovered offset, or ``-1`` when no valid offset
        exists. Mirrors upstream
        ``COSParser.checkXRefOffset(long)`` (Java line 1121).

        Strict mode short-circuits and returns ``start_x_ref_offset``
        unchanged. Lenient mode probes for the literal ``xref`` keyword,
        falls back to xref-stream-object detection, and finally invokes
        the brute-force scanner."""
        if not self._lenient:
            return start_x_ref_offset
        self._src.seek(start_x_ref_offset)
        self.skip_spaces()
        if self.is_string(self.XREF_TABLE_MARKER):
            return start_x_ref_offset
        if start_x_ref_offset > 0:
            if self.check_x_ref_stream_offset(start_x_ref_offset):
                return start_x_ref_offset
            return self.calculate_x_ref_fixed_offset(start_x_ref_offset)
        return -1

    def check_x_ref_stream_offset(self, start_x_ref_offset: int) -> bool:
        """Return ``True`` when the byte at ``start_x_ref_offset``
        opens a valid xref-stream object header (``n g obj << /Type
        /XRef ... >>``). Mirrors upstream
        ``COSParser.checkXRefStreamOffset(long)`` (Java line 1156)."""
        if not self._lenient or start_x_ref_offset == 0:
            return True
        self._src.seek(start_x_ref_offset - 1)
        next_value = self._src.read()
        if next_value not in self.WHITESPACE:
            return False
        self.skip_spaces()
        peek = self.peek()
        if peek == RandomAccessRead.EOF or not self.is_digit(peek):
            return False
        try:
            self.read_object_number()
            self.read_generation_number()
            self.read_expected_string(b"obj", True)
            d = self.parse_direct_object()
        except (PDFParseError, ValueError):
            self._src.seek(start_x_ref_offset)
            return False
        self._src.seek(start_x_ref_offset)
        if not isinstance(d, COSDictionary):
            return False
        type_obj = d.get_dictionary_object(COSName.get_pdf_name("Type"))
        return isinstance(type_obj, COSName) and type_obj.name == "XRef"

    def calculate_x_ref_fixed_offset(self, object_offset: int) -> int:
        """Return a brute-force-recovered xref offset near
        ``object_offset``, or ``0`` when no candidate could be found.
        Mirrors upstream ``COSParser.calculateXRefFixedOffset(long)``
        (Java line 1205)."""
        if object_offset < 0:
            return 0
        new_offset = self.get_brute_force_parser().bf_search_for_xref(object_offset)
        if new_offset > -1:
            return new_offset
        return 0

    def validate_xref_offsets(
        self, xref_offset: dict[COSObjectKey, int] | None
    ) -> bool:
        """Confirm every uncompressed entry of ``xref_offset`` points at its
        ``n g obj`` header. Mirrors upstream
        ``COSParser.validateXrefOffsets(Map)`` (3.0.8).

        Returns ``False`` as soon as one entry cannot be dereferenced (the
        caller then replaces the whole table). Otherwise entries whose header
        carried a different object number or a higher generation are re-keyed
        in place, unless the corrected key already has a valid entry of its
        own. Negative values (object-stream members) are not checked."""
        if xref_offset is None:
            return True
        corrected: dict[COSObjectKey, COSObjectKey] = {}
        valid: set[COSObjectKey] = set()
        for object_key, object_offset in xref_offset.items():
            if object_offset is not None and object_offset >= 0:
                found = self.find_object_key(object_key, object_offset, xref_offset)
                if found is None:
                    return False
                if found is not object_key:
                    corrected[object_key] = found
                else:
                    valid.add(object_key)
        _apply_xref_key_corrections(xref_offset, corrected, valid)
        return True

    def check_xref_offsets(self) -> None:
        """Validate the document's xref table and, if even one entry fails,
        replace the whole table with the brute-force object offsets. Mirrors
        upstream ``COSParser.checkXrefOffsets()`` (3.0.8), which runs on the
        resolver's table before it is copied to the document; ``PDFParser``
        drives the same rules over its resolver during a lenient load."""
        if self._document is None:
            return
        xref_table = self._document.get_xref_table()
        if not self.validate_xref_offsets(xref_table):
            recovered = self.get_bf_cos_object_offsets()
            if recovered:
                xref_table.clear()
                xref_table.update(recovered)

    def find_object_key(
        self,
        object_key: COSObjectKey,
        offset: int,
        xref_offset: dict[COSObjectKey, int],
    ) -> COSObjectKey | None:
        """Check that ``object_key`` starts at byte ``offset``. Mirrors
        upstream ``COSParser.findObjectKey(COSObjectKey, long, Map)`` (3.0.8).

        Returns ``object_key`` itself when the header matches, a new key when
        (lenient only) the header carries another object number or a higher
        generation, and ``None`` otherwise (including any offset below
        :attr:`MINIMUM_SEARCH_OFFSET`)."""
        if offset < self.MINIMUM_SEARCH_OFFSET:
            return None
        data = self._read_all_bytes()
        return _find_object_key_in(
            _ByteWindow(data, 0, len(data)),
            object_key,
            offset,
            xref_offset,
            self._lenient,
        )

    def get_bf_cos_object_offsets(self) -> dict[COSObjectKey, int]:
        """Return the brute-force ``n g obj`` offset map, scanning on first
        use. Mirrors upstream ``BruteForceParser.getBFCOSObjectOffsets()``
        (3.0.8): the scan follows ``bfSearchForObjects`` byte for byte
        (single-digit generations, the last-``%%EOF`` bound and the deferred
        final object), and the same map instance is returned on every call."""
        if not self._bf_search_triggered:
            self._bf_search_triggered = True
            self._bf_cos_object_offsets = _bf_search_for_objects_in(
                self._read_all_bytes()
            )
        return self._bf_cos_object_offsets

    def bf_search_triggered(self) -> bool:
        """``True`` once :meth:`get_bf_cos_object_offsets` has run. Mirrors
        upstream ``BruteForceParser.bfSearchTriggered()``."""
        return self._bf_search_triggered

    def get_brute_force_parser(self) -> COSParser:
        """Return the brute-force parser. Mirrors upstream
        ``COSParser.getBruteForceParser()`` (Java line 1388).

        Upstream wraps a separate ``BruteForceParser`` class around the
        source; pypdfbox inlines the brute-force scans
        (:meth:`bf_search_for_objects`, :meth:`bf_search_for_xref`,
        :meth:`rebuild_trailer`) on ``COSParser`` itself, so this
        accessor returns ``self``. The return type matches the ``self``
        instance so callers can chain the brute-force methods directly."""
        return self


# Every parser method the reference ``parse_direct_object`` path can reach and
# the fast path bypasses. ``_fast_path_applies`` compares the parser class's
# attributes against this snapshot, so an override in a subclass (or a
# monkeypatch on ``COSParser``) disables the fast path.
_FP_GUARD = operator.attrgetter(
    "parse_direct_object",
    "parse_cos_dictionary",
    "parse_cos_array",
    "_parse_number_or_indirect_reference",
    "_next_byte_starts_unsigned_int",
    "_wrap_number",
    "_make_indirect_reference",
    "_parse_keyword_value",
    "_read_cos_literal_string",
    "_read_cos_hex_string",
    "_peek_two_bytes",
    "_enter_recursion",
    "_leave_recursion",
    "read_name_bytes",
    "read_number",
    "read_keyword",
    "read_literal_string",
    "read_hex_string",
    "read_expected",
    "read_byte",
    "peek_byte",
    "skip_whitespace",
    "_skip_to_eol",
    "position",
    "seek",
    "check_for_end_of_string",
    "_check_for_end_of_string",
    "_consume_escape",
    "is_digit",
    "is_end_of_name",
    "is_hex_digit",
    "is_regular",
    "is_whitespace",
    "_fast_chunk",
)
_FP_REFERENCE = _FP_GUARD(COSParser)
# ``_fast_path_applies`` per parser class.
_FP_APPLIES: dict[type, bool] = {}

def _validate_xref_index_pair(first_obj_num: int, count: int) -> None:
    """Reject negative xref-stream /Index values before key construction."""
    if first_obj_num < 0:
        raise PDFParseError(
            f"xref stream /Index first object number is negative: {first_obj_num}"
        )
    if count < 0:
        raise PDFParseError(f"xref stream /Index count is negative: {count}")


def _parse_xref_entry_line(line: bytes) -> tuple[int, int, str]:
    """Parse one traditional xref entry line.

    The PDF grammar defines fixed-width 20-byte records, but real files
    often use compact LF-only lines without the optional trailing space.
    Splitting keeps both forms aligned without consuming bytes from the
    following entry.
    """
    parts = line.split()
    if len(parts) != 3:
        raise PDFParseError(f"malformed xref entry {line!r}")
    offset_bytes, generation_bytes, flag_bytes = parts
    if len(flag_bytes) != 1:
        raise PDFParseError(f"malformed xref entry flag {flag_bytes!r}")
    try:
        offset = int(offset_bytes.decode("ascii"))
        generation = int(generation_bytes.decode("ascii"))
        flag = flag_bytes.decode("ascii")
    except ValueError as exc:
        raise PDFParseError(f"malformed xref entry {line!r}") from exc
    return offset, generation, flag


def _read_object_stream_offsets(
    objstm_body: COSStream, objstm_obj_num: int
) -> tuple[bytes, list[tuple[int, int]], int]:
    """Return decoded ObjStm bytes, header pairs, and the payload start.

    Object streams encode a header of ``/N`` ``(object_number, byte_offset)``
    pairs before the packed object bodies. This helper centralizes the
    malformed-metadata checks shared by eager ``COSParser.parse_object_stream``
    and lazy ``PDFParser`` compressed-object loading.
    """
    # Mirror upstream ``PDFObjectStreamParser`` constructor (Apache PDFBox
    # 3.0.7, PDFObjectStreamParser.java:55-72): it validates ONLY /N and
    # /First via ``COSStream.getInt`` (which yields -1 for a missing or
    # non-integer entry), and never inspects /Type. A wrong or absent
    # /Type /ObjStm is therefore tolerated upstream — the header pairs are
    # decoded regardless. We previously hard-required /Type /ObjStm, which
    # made pypdfbox raise where PDFBox happily resolves the compressed
    # member (wave 1516 fuzz divergence). ``get_int`` here matches the
    # upstream -1-default semantics so a non-integer /N or /First surfaces
    # as the same "missing" error PDFBox raises.
    object_count = objstm_body.get_int(COSName.get_pdf_name("N"))
    first = objstm_body.get_int(COSName.get_pdf_name("First"))
    if object_count == -1:
        raise PDFParseError(f"/N entry missing in object stream {objstm_obj_num}")
    if object_count < 0:
        raise PDFParseError(
            f"Illegal /N entry in object stream {objstm_obj_num}: {object_count}"
        )
    if first == -1:
        raise PDFParseError(f"/First entry missing in object stream {objstm_obj_num}")
    if first < 0:
        raise PDFParseError(
            f"Illegal /First entry in object stream {objstm_obj_num}: {first}"
        )

    with objstm_body.create_input_stream() as src:
        decoded = src.read()
    if first > len(decoded):
        raise PDFParseError(
            f"object stream {objstm_obj_num} /First {first} exceeds decoded length "
            f"{len(decoded)}"
        )

    payload_length = len(decoded) - first
    # Upstream ``PDFObjectStreamParser.privateReadObjectOffsets`` reads the
    # ``<objnum> <offset>`` pairs from the FULL decoded stream (not a slice
    # truncated at /First), bounded only by the running position check
    # ``position >= firstObjectPosition`` where ``firstObjectPosition =
    # streamStart + first - 1``. Reading from the full buffer matters when
    # /First is SMALLER than the real header length: the loop still completes
    # the in-flight pair (whose digits spill past the /First byte) before the
    # boundary break fires on the NEXT iteration, instead of slicing a pair in
    # half (wave 1516 ``first_too_small`` divergence — slicing produced a
    # spurious "header truncated"). An inflated /N is naturally bounded by the
    # same break so /N-too-large recovers at parity rather than failing.
    #
    # Each pair is matched in one regex built from the reader's own fast-path
    # patterns (the in-memory reader always takes those paths); a pair the
    # regex cannot decide (a sign without digits, an over-long digit run, a
    # missing number) re-reads from the same position through ``BaseParser``.
    header_view: RandomAccessReadBuffer | None = None
    header_parser: BaseParser | None = None
    pairs: list[tuple[int, int]] = []
    first_object_position = first - 1
    position = 0
    try:
        for pair_index in range(object_count):
            position = _FAST_WS_MATCH(decoded, position).end()
            if position >= first_object_position:
                # reached the /First boundary — stop reading object-number pairs
                break
            pair = _FAST_OBJSTM_PAIR(decoded, position)
            if (
                pair is not None
                and len(pair.group(1)) <= _FAST_MAX_DIGITS
                and len(pair.group(2)) <= _FAST_MAX_DIGITS
            ):
                stored_obj_num = int(pair.group(1))
                byte_offset = int(pair.group(2))
                position = pair.end()
            else:
                if header_parser is None:
                    header_view = RandomAccessReadBuffer(decoded)
                    header_parser = BaseParser(header_view)
                header_parser.seek(position)
                try:
                    stored_obj_num = header_parser.read_int()
                    header_parser.skip_whitespace()
                    byte_offset = header_parser.read_int()
                except PDFParseError as exc:
                    raise PDFParseError(
                        f"object stream {objstm_obj_num} header truncated at pair "
                        f"{pair_index}"
                    ) from exc
                position = header_parser.position
            if stored_obj_num < 0:
                raise PDFParseError(
                    f"object stream {objstm_obj_num} has negative object number "
                    f"{stored_obj_num}"
                )
            if byte_offset < 0 or byte_offset >= payload_length:
                raise PDFParseError(
                    f"object stream {objstm_obj_num} object {stored_obj_num} "
                    f"offset {byte_offset} outside payload length {payload_length}"
                )
            pairs.append((stored_obj_num, byte_offset))
    finally:
        if header_view is not None:
            header_view.close()
    return decoded, pairs, first


# ---------------------------------------------------------------------------
# Byte-exact ports of the upstream xref offset check and brute-force object
# scan (COSParser.findObjectKey / validateXrefOffsets and
# BruteForceParser.bfSearchForObjects / bfSearchForLastEOFMarker /
# bfSearchForObjStreamOffsets, PDFBox 3.0.8). They run over an in-memory
# slice of the source so callers can batch reads; the reader primitives below
# reproduce BaseParser's cursor behaviour (including rewinds at EOF).
# ---------------------------------------------------------------------------

# BaseParser.isWhitespace: NUL, TAB, LF, FF, CR, SPACE.
_PDF_WHITESPACE = frozenset(b"\x00\t\n\x0c\r ")
_OBJECT_NUMBER_THRESHOLD = 10_000_000_000
_GENERATION_NUMBER_THRESHOLD = 65535
_MAX_LENGTH_LONG = 19
_JAVA_LONG_MAX = (1 << 63) - 1
_JAVA_INT_MAX = (1 << 31) - 1
_MINIMUM_SEARCH_OFFSET = 6


class _ReadError(Exception):
    """Stands in for the ``IOException`` the upstream reader raises."""


class _OutOfWindow(Exception):
    """A read needed source bytes outside the buffered slice."""


class _ByteWindow:
    """Cursor over ``buf``, which holds the source bytes starting at absolute
    offset ``base`` of a source that is ``length`` bytes long.

    Mirrors the ``RandomAccessRead`` contract upstream relies on: ``read`` at
    EOF returns ``-1`` without advancing, seeking past EOF is allowed and a
    negative seek raises. Touching an in-file byte outside the slice raises
    :class:`_OutOfWindow` so the caller can retry with a larger slice."""

    __slots__ = ("base", "buf", "length", "limit", "pos")

    def __init__(self, buf: bytes, base: int, length: int) -> None:
        self.buf = buf
        self.base = base
        self.limit = base + len(buf)
        self.length = length
        self.pos = 0

    def at(self, position: int) -> int:
        if position >= self.length:
            return -1
        if position < self.base or position >= self.limit:
            raise _OutOfWindow
        return self.buf[position - self.base]

    def peek(self) -> int:
        return self.at(self.pos)

    def read(self) -> int:
        c = self.at(self.pos)
        if c != -1:
            self.pos += 1
        return c

    def seek(self, position: int) -> None:
        if position < 0:
            raise _ReadError
        self.pos = position


def _is_digit(c: int) -> bool:
    return 0x30 <= c <= 0x39


def _w_skip_spaces(s: _ByteWindow) -> None:
    """BaseParser.skipSpaces: whitespace and ``%`` comments."""
    c = s.read()
    while c in _PDF_WHITESPACE or c == 0x25:
        if c == 0x25:
            c = s.read()
            while c not in (0x0A, 0x0D) and c != -1:
                c = s.read()
        else:
            c = s.read()
    if c != -1:
        s.seek(s.pos - 1)


def _w_skip_white_spaces(s: _ByteWindow) -> None:
    """BaseParser.skipWhiteSpaces: spaces, then at most one line break."""
    c = s.read()
    while c == 0x20:
        c = s.read()
    if c == 0x0D:
        if s.read() != 0x0A:
            s.seek(s.pos - 1)
    elif c != 0x0A:
        s.seek(s.pos - 1)


def _w_read_string_number(s: _ByteWindow) -> bytes:
    """BaseParser.readStringNumber."""
    start = s.pos
    c = s.read()
    while _is_digit(c):
        if s.pos - start > _MAX_LENGTH_LONG:
            raise _ReadError
        c = s.read()
    if c != -1:
        s.seek(s.pos - 1)
    return bytes(s.at(i) for i in range(start, s.pos))


def _w_read_number(s: _ByteWindow, maximum: int) -> int:
    _w_skip_spaces(s)
    digits = _w_read_string_number(s)
    if not digits:
        raise _ReadError
    value = int(digits)
    if value > maximum:
        raise _ReadError
    return value


def _w_read_object_number(s: _ByteWindow) -> int:
    """BaseParser.readObjectNumber."""
    value = _w_read_number(s, _JAVA_LONG_MAX)
    if value >= _OBJECT_NUMBER_THRESHOLD:
        raise _ReadError
    return value


def _w_read_generation_number(s: _ByteWindow) -> int:
    """BaseParser.readGenerationNumber."""
    value = _w_read_number(s, _JAVA_INT_MAX)
    if value > _GENERATION_NUMBER_THRESHOLD:
        raise _ReadError
    return value


def _find_object_key_in(
    s: _ByteWindow,
    object_key: COSObjectKey,
    offset: int,
    xref_offset: dict[COSObjectKey, int],
    lenient: bool,
) -> COSObjectKey | None:
    """Port of upstream ``COSParser.findObjectKey`` over ``s``.

    ``xref_offset`` maps keys to upstream-style values (negative for
    object-stream members). May raise :class:`_OutOfWindow`."""
    if offset < _MINIMUM_SEARCH_OFFSET:
        return None
    try:
        s.seek(offset)
        _w_skip_white_spaces(s)
        if s.pos == offset:
            # Ensure at least one whitespace precedes the object number.
            s.seek(offset - 1)
            if s.pos < offset:  # pragma: no branch - always true after seek
                if not _is_digit(s.peek()):
                    # Garbage of the previous object: ignore it.
                    s.read()
                else:
                    current = s.pos - 1
                    s.seek(current)
                    while _is_digit(s.peek()):
                        current -= 1
                        s.seek(current)
                    new_obj_nr = _w_read_object_number(s)
                    new_gen_nr = _w_read_generation_number(s)
                    existing = xref_offset.get(COSObjectKey(new_obj_nr, new_gen_nr))
                    # The digits belong to another uncompressed object at
                    # (nearly) the same offset: something is wrong.
                    if (
                        existing is not None
                        and existing > 0
                        and abs(offset - existing) < 10
                    ):
                        return None
                    s.seek(offset)
        found_object_number = _w_read_object_number(s)
        if object_key.object_number != found_object_number:
            if not lenient:
                return None
            object_key = COSObjectKey(
                found_object_number, object_key.generation_number
            )
        gen_number = _w_read_generation_number(s)
        _w_skip_spaces(s)
        for expected in b"obj":
            if s.read() != expected:
                raise _ReadError
        # (Upstream skips trailing spaces here too; that cannot change the
        # outcome, so it is left out to keep the read inside the window.)
        if gen_number == object_key.generation_number:
            return object_key
        if lenient and gen_number > object_key.generation_number:
            return COSObjectKey(object_key.object_number, gen_number)
    except _ReadError:
        pass
    return None


def _java_hash_map_capacity(size: int) -> int:
    """Table size of a ``java.util.HashMap`` filled by ``size`` puts."""
    capacity = 16
    while size > capacity * 3 // 4:
        capacity *= 2
    return capacity


def _java_hash_map_bucket(key: COSObjectKey, capacity: int) -> int:
    """Bucket of ``key`` in a ``HashMap`` of ``capacity`` (upstream
    ``COSObjectKey.hashCode`` is ``Long.hashCode(number << 16 | gen)``)."""
    v = (key.object_number << 16) | (key.generation_number & 0xFFFF)
    h = (v ^ (v >> 32)) & 0xFFFFFFFF
    return (h ^ (h >> 16)) & (capacity - 1)


def _apply_xref_key_corrections[V](
    xref_offset: dict[COSObjectKey, V],
    corrected: dict[COSObjectKey, COSObjectKey],
    valid: set[COSObjectKey],
) -> None:
    """Second half of upstream ``validateXrefOffsets``: re-key corrected
    entries unless the corrected key is already valid, then drop the old
    keys. When two entries correct to the same key the one visited last in
    upstream's ``HashMap`` iteration order wins, which is approximated by
    ordering on the bucket index (ties by key)."""
    if not corrected:
        return
    capacity = _java_hash_map_capacity(len(corrected))
    ordered = sorted(
        corrected,
        key=lambda k: (
            _java_hash_map_bucket(k, capacity),
            k.object_number,
            k.generation_number,
        ),
    )
    pointers: dict[COSObjectKey, V] = {}
    for original in ordered:
        replacement = corrected[original]
        if replacement not in valid:
            pointers[replacement] = xref_offset[original]
    for original in corrected:
        xref_offset.pop(original, None)
    xref_offset.update(pointers)


def _bf_find_string(data: bytes, position: int, pattern: bytes) -> tuple[int, int]:
    """Port of ``BruteForceParser.findString``: a naive matcher that, after
    a partial match fails, resumes at the mismatching byte (so ``%%%EOF``
    is not found). Returns ``(match position or -1, new cursor)``; a partial
    match cut off by EOF returns its start, as upstream does."""
    n = len(data)
    first = pattern[:1]
    size = len(pattern)
    i = position
    while True:
        start = data.find(first, i)
        if start < 0:
            return -1, max(n, position)
        k = 1
        while k < size and start + k < n and data[start + k] == pattern[k]:
            k += 1
        if k == size:
            return start, start + size
        if start + k >= n:
            return start, n
        i = start + k


def _bf_search_for_last_eof_marker(data: bytes) -> int:
    """Port of ``BruteForceParser.bfSearchForLastEOFMarker``: the last
    ``%%EOF`` that is not followed by an ``xref`` table or an object header,
    or ``Long.MAX_VALUE`` when there is none."""
    window = _ByteWindow(data, 0, len(data))
    last_eof_marker = -1
    marker, position = _bf_find_string(data, _MINIMUM_SEARCH_OFFSET, b"%%EOF")
    while marker != -1:
        window.pos = position
        try:
            _w_skip_spaces(window)
            if data[window.pos : window.pos + 4] != b"xref":
                _w_read_object_number(window)
                _w_read_generation_number(window)
        except _ReadError:
            last_eof_marker = marker
        marker, position = _bf_find_string(data, window.pos, b"%%EOF")
    return _JAVA_LONG_MAX if last_eof_marker == -1 else last_eof_marker


def _bf_search_for_objects_in(data: bytes) -> dict[COSObjectKey, int]:
    """Port of ``BruteForceParser.bfSearchForObjects`` (3.0.8).

    An object is ``<digits><ws>+<digit><ws>obj`` (single-digit generation,
    exactly one whitespace byte before ``obj``) at or after offset 6 and
    before the last ``%%EOF`` marker. Each object is committed when the next
    one is found; the final one only if a ``%%EOF`` marker exists or an
    ``endobj`` follows it. A later definition of the same key wins. An object
    number upstream cannot read (11+ digits) ends the scan, keeping what was
    found so far, as upstream's partially filled map does."""
    n = len(data)
    last_eof = _bf_search_for_last_eof_marker(data)
    window = _ByteWindow(data, 0, n)
    offsets: dict[COSObjectKey, int] = {}
    pending: tuple[int, int, int] | None = None
    aborted = False
    last_ws = -1
    i = _MINIMUM_SEARCH_OFFSET + 1
    ws = _PDF_WHITESPACE
    minimum = _MINIMUM_SEARCH_OFFSET
    while True:
        j = data.find(b"obj", i)
        if j < 0:
            break
        i = j + 1
        p = j - 1  # the whitespace byte the scan reads before ``obj``
        if p > minimum and p >= last_eof:
            break
        if data[p] not in ws:
            continue
        gen = data[p - 1]
        if not _is_digit(gen):
            continue
        temp = p - 2
        if data[temp] not in ws:
            continue
        while temp > minimum and data[temp] in ws:
            temp -= 1
        found = False
        while temp > minimum and _is_digit(data[temp]):
            temp -= 1
            found = True
        if not found:
            continue
        window.pos = temp + 1
        try:
            object_id = _w_read_object_number(window)
        except _ReadError:
            aborted = True
            break
        if pending is not None:
            offsets[COSObjectKey(pending[0], pending[1])] = pending[2]
        pending = (object_id, gen - 0x30, temp + 1)
        last_ws = p
        i = j + 3
    if pending is not None and not aborted:
        end_of_obj_found = False
        k = data.find(b"endo", last_ws + 1)
        while k >= 0 and (k <= minimum or k < last_eof):
            if k + 4 >= n or data[k + 4 : k + 6] == b"bj":
                end_of_obj_found = True
                break
            k = data.find(b"endo", k + 4)
        if last_eof < _JAVA_LONG_MAX or end_of_obj_found:
            offsets[COSObjectKey(pending[0], pending[1])] = pending[2]
    return offsets


def _bf_search_for_obj_stream_offsets_in(data: bytes) -> dict[int, COSObjectKey]:
    """Port of ``BruteForceParser.bfSearchForObjStreamOffsets``: for each
    ``/ObjStm`` occurrence, look back (up to ~400 bytes, in 10-byte steps)
    for the ``<n> <g> obj`` header of the enclosing object."""
    n = len(data)
    window = _ByteWindow(data, 0, n)
    result: dict[int, COSObjectKey] = {}
    marker, _ = _bf_find_string(data, _MINIMUM_SEARCH_OFFSET, b"/ObjStm")
    while marker != -1:
        obj_found = False
        for step in range(1, 40):
            if obj_found:
                break
            current = marker - step * 10
            if current <= 0:
                continue
            for _ in range(10):
                if data[current : current + 4] == b" obj":
                    temp = current - 1
                    if _is_digit(data[temp]) and temp - 1 >= 0 and data[temp - 1] == 0x20:
                        temp -= 2
                        length = 0
                        while temp > _MINIMUM_SEARCH_OFFSET and _is_digit(data[temp]):
                            temp -= 1
                            length += 1
                        if length > 0:
                            window.pos = temp + 1
                            try:
                                number = _w_read_object_number(window)
                                generation = _w_read_generation_number(window)
                            except _ReadError:
                                pass
                            else:
                                result[temp + 1] = COSObjectKey(number, generation)
                    obj_found = True
                    break
                current += 1
        marker, _ = _bf_find_string(data, marker + 7, b"/ObjStm")
    return result
