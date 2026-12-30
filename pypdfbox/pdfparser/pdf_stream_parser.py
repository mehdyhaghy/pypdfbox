import re
from collections.abc import Callable, Iterator
from itertools import chain
from threading import Lock
from typing import TYPE_CHECKING, Any, ClassVar

from pypdfbox.cos import (
    COSArray,
    COSBase,
    COSBoolean,
    COSDictionary,
    COSFloat,
    COSInteger,
    COSName,
    COSNull,
    COSNumber,
    COSString,
)
from pypdfbox.cos.cos_float import _FLOAT_MAX, _FLOAT_MIN_NORMAL, _f32_pack, _f32_unpack
from pypdfbox.io import RandomAccessRead, RandomAccessReadBuffer

from .base_parser import _FAST_WS, BaseParser
from .cos_parser import COSParser
from .parse_error import PDFParseError

if TYPE_CHECKING:
    from pypdfbox.contentstream.pd_content_stream import PDContentStream


# Operator name constants (subset).
_OP_BEGIN_INLINE_IMAGE = "BI"
_OP_BEGIN_INLINE_IMAGE_DATA = "ID"
_OP_END_INLINE_IMAGE = "EI"


# Fast tokenizer for :meth:`PDFStreamParser.tokens` over an in-memory buffer.
# Each alternative matches only token shapes whose reference parse is plain
# (no escapes, comments, recovery or lookahead quirks) and must be followed
# by a byte the reference reader stops at; anything else (``%`` comments,
# ``<<`` dictionaries, ``#`` name escapes, ``\``, CR or nested parentheses in
# strings, ``+`` or doubled ``-`` signs, ``BI`` / ``ID`` inline images, the
# ``d0`` / ``d1`` digit quirk, ...) fails to match and is handed to
# :meth:`PDFStreamParser.parse_next_token` at the same offset.
_FAST_NUMBER = rb"-?(?:[0-9]++(?:\.[0-9]*+)?|\.[0-9]++)(?![0-9.\-])"
# A literal string without nested parentheses or unescaped CR whose backslash escapes are all
# complete (``BaseParser._consume_escape``): a mapped or unknown escaped byte,
# one to three octal digits, or a line continuation.
_FAST_ESCAPED_STRING = (
    rb"\((?P<estr>(?:[^()\\\r]++|\\(?:[0-7]{1,3}|\r\n?|\n|[^0-7\r\n]))*+)\)"
)
_FAST_TOKEN_RE = re.compile(
    rb"[\x00\t\n\x0c\r ]*+(?:"
    rb"(?P<num>" + _FAST_NUMBER + rb")"
    rb"|/(?P<name>[^\x00\t\n\x0c\r ()<>\[\]/%#]*+)(?!#)"
    rb"|\((?P<str>[^()\\\r]*+)\)"
    rb"|" + _FAST_ESCAPED_STRING + rb"|<(?P<hex>[0-9A-Fa-f]*+)>"
    rb"|(?P<op>[A-Za-z*]++)(?=[\x00\t\n\x0c\r \[<(/%]|\Z)"
    rb"|(?P<quote>['\"])"
    rb"|(?P<array>\[)"
    rb"|(?P<dict><<)"
    rb"|(?P<eof>\Z)"
    rb")"
)
_FAST_TOKEN = _FAST_TOKEN_RE.match
# ``_FAST_TOKEN`` for ``PDFStreamParser._raw_operations``, which also takes a
# whole array of numbers and plain or hex strings (``aitems``) in one match;
# any other array is left to the ``array`` alternative.
_RAW_TOKEN_RE = re.compile(
    rb"[\x00\t\n\x0c\r ]*+(?:"
    rb"(?:(?P<nums>" + _FAST_NUMBER + rb"(?:[\t\n\x0c\r ]++" + _FAST_NUMBER + rb")*+)"
    rb"[\x00\t\n\x0c\r ]*+)?(?P<op>[A-Za-z*]++)(?=[\x00\t\n\x0c\r \[<(/%]|\Z)"
    rb"|(?P<num>" + _FAST_NUMBER + rb")"
    rb"|/(?P<name>[^\x00\t\n\x0c\r ()<>\[\]/%#]*+)(?!#)"
    rb"|\[(?P<aitems>(?:[\t\n\x0c\r ]*+(?:" + _FAST_NUMBER + rb"|\([^()\\\r]*+\)"
    rb"|<[0-9A-Fa-f]*+>))*+)[\t\n\x0c\r ]*+\]"
    rb"|\((?P<str>[^()\\\r]*+)\)"
    rb"|" + _FAST_ESCAPED_STRING + rb"|<(?P<hex>[0-9A-Fa-f]*+)>"
    rb"|(?P<quote>['\"])"
    rb"|(?P<array>\[)"
    rb"|(?P<dict1><<[\t\n\x0c\r ]*+/(?P<dkey>[^\x00\t\n\x0c\r ()<>\[\]/%#]++)(?!#)"
    rb"[\t\n\x0c\r ]*+(?P<dint>-?[0-9]{1,17}+)[\t\n\x0c\r ]*+>>)"
    rb"|(?P<dict><<)"
    rb"|(?P<eof>\Z)"
    rb")"
)
_RAW_TOKEN_SCAN = _RAW_TOKEN_RE.finditer
_RAW_TOKEN = _RAW_TOKEN_RE.match
# The elements of an ``aitems`` match: (number, plain string, hex digits).
_RAW_ARRAY_ITEMS = re.compile(
    rb"(" + _FAST_NUMBER + rb")|\(([^()\\\r]*+)\)|<([0-9A-Fa-f]*+)>"
).findall
# A run of number characters too long for the comprehension in
# ``_raw_array_items`` (it may be inside a string; that only costs the loop).
_RAW_LONG_RUN = re.compile(rb"[0-9.\-]{19}").search
# One element of an array of numbers and strings (a ``TJ`` operand), or its
# closing bracket. NUL is left out of the separators to stay clear of the
# reference loop's ``peek() <= 0`` end test.
_FAST_ARRAY_ITEM = re.compile(
    rb"[\t\n\x0c\r ]*+(?:"
    rb"(?P<num>" + _FAST_NUMBER + rb")"
    rb"|\((?P<str>[^()\\\r]*+)\)"
    rb"|" + _FAST_ESCAPED_STRING + rb"|<(?P<hex>[0-9A-Fa-f]*+)>"
    rb"|(?P<end>\])"
    rb")"
).match
# One entry of a dictionary of ``/Key value`` pairs (a ``BDC`` / ``DP``
# property list such as ``<</MCID 3>>``), or its closing ``>>``. The value is
# a number, name or string; a number must not be followed by a digit, which
# would start the ``num gen R`` lookahead of
# ``BaseParser._finish_cos_dictionary_value``. As in ``_FAST_ARRAY_ITEM`` only
# plain whitespace (no NUL, no comment) separates entries; anything else
# (an empty key, a nested container, a keyword value, ...) fails to match and
# the whole dictionary is read by the reference parse.
_FAST_DICT_ITEM = re.compile(
    rb"[\t\n\x0c\r ]*+(?:"
    rb"/(?P<key>[^\x00\t\n\x0c\r ()<>\[\]/%#]++)(?!#)[\t\n\x0c\r ]*+(?:"
    rb"(?P<num>" + _FAST_NUMBER + rb")(?![\t\n\x0c\r ]*+[0-9])"
    rb"|/(?P<name>[^\x00\t\n\x0c\r ()<>\[\]/%#]*+)(?!#)"
    rb"|\((?P<str>[^()\\\r]*+)\)"
    rb"|" + _FAST_ESCAPED_STRING + rb"|<(?P<hex>[0-9A-Fa-f]*+)>"
    rb")"
    rb"|(?P<end>>>)"
    rb")"
).match
_FAST_ESCAPE = re.compile(rb"\\(?:([0-7]{1,3})|(\r\n?|\n)|(.))", re.DOTALL)
_FAST_ESCAPE_MAP = {
    ord("n"): b"\n",
    ord("r"): b"\r",
    ord("t"): b"\t",
    ord("b"): b"\b",
    ord("f"): b"\f",
}


def _fast_unescape_match(m: re.Match[bytes]) -> bytes:
    octal, eol, other = m.groups()
    if octal is not None:
        return bytes((int(octal, 8) & 0xFF,))
    if eol is not None:
        return b""
    return _FAST_ESCAPE_MAP.get(other[0], other)


def _fast_unescape(content: bytes) -> bytes:
    """``BaseParser.read_literal_string`` for the body of a string matched by
    ``_FAST_ESCAPED_STRING``: escapes decoded, other bytes verbatim."""
    return _FAST_ESCAPE.sub(_fast_unescape_match, content)


def _fast_number(text: bytes) -> COSBase:
    """``COSNumber.get`` for a literal matched by ``_FAST_NUMBER``: a real is
    a ``COSFloat`` of its text, and an integer short enough to be in Java
    ``long`` range is ``COSInteger.get`` of its value (``_parse_long``)."""
    if b"." in text:
        return COSFloat(text.decode("ascii"))
    if len(text) <= 18:
        return COSInteger.get(int(text))
    return COSNumber.get(text.decode("ascii"))


def _raw_numbers(text: bytes, append: Callable[[object], None]) -> None:
    """Append the raw value of each number in ``text`` (literals matched by
    ``_FAST_NUMBER``, separated by whitespace) as
    ``PDFStreamParser._raw_operations`` hands numbers out: an ``int`` up
    to 18 characters, the ``float_value`` of a real, and ``COSNumber.get``
    of a longer integer."""
    for number in text.split():
        if b"." in number:
            append(_raw_real(number))
        elif len(number) <= 18:
            append(int(number))
        else:
            append(COSNumber.get(number.decode("ascii")))


def _raw_real(number: bytes) -> float:
    """``COSFloat(number).float_value()`` for a real matched by
    ``_FAST_NUMBER``: its float32 when that is of normal magnitude (the
    constructor's fast path), else what the constructor makes of it."""
    value: float
    try:
        value = _f32_unpack(_f32_pack(float(number)))[0]
    except OverflowError:
        value = 0.0
    if _FLOAT_MIN_NORMAL <= abs(value) <= _FLOAT_MAX:
        return value
    return COSFloat(number.decode("ascii")).float_value()


def _raw_array_items(content: bytes) -> list[object] | None:
    """The raw elements of an ``aitems`` match (see ``_RAW_TOKEN``), or
    ``None`` when a number is too long for ``PDFStreamParser._fast_array``
    (left to the reference parse)."""
    if _RAW_LONG_RUN(content) is None:
        # No literal longer than 18 characters: an ``int`` or a real.
        return [
            (
                int(number)
                if b"." not in number
                else (
                    value
                    if _FLOAT_MIN_NORMAL
                    <= abs(value := _f32_unpack(_f32_pack(float(number)))[0])
                    <= _FLOAT_MAX
                    else _raw_real(number)
                )
            )
            if number
            else (_fast_hex_bytes(digits) if digits else string)
            for number, string, digits in _RAW_ARRAY_ITEMS(content)
        ]
    items: list[object] = []
    append = items.append
    for number, string, digits in _RAW_ARRAY_ITEMS(content):
        if number:
            if len(number) > 64:
                return None
            _raw_numbers(number, append)
        elif digits:
            append(_fast_hex_bytes(digits))
        else:
            # (An empty ``<>`` is the same empty string.)
            append(string)
    return items


def _fast_hex_bytes(digits: bytes) -> bytes:
    """``BaseParser.read_hex_string`` for a run of hex digits: an odd
    trailing digit is padded with ``0``."""
    if len(digits) % 2:
        digits += b"0"
    return bytes.fromhex(digits.decode("ascii"))


class Operator:
    """Content-stream operator token.

    Mirrors ``org.apache.pdfbox.contentstream.operator.Operator`` for the
    subset needed by the tokenizer. The contentstream module (§6.7) will
    augment this with operator-name constants and a singleton pool; for
    now it's a small value type holding the keyword and, for the inline-
    image data operator (``ID``), the raw image bytes captured between
    ``ID`` and ``EI``.

    Two operators carry parameters out of band:
    - ``ID`` — ``image_data`` is the raw byte payload between ``ID`` and ``EI``.
    - ``BI`` — ``image_parameters`` is the inline-image parameter dictionary.
    """

    __slots__ = ("_name", "image_data", "image_parameters")

    # Singleton cache mirroring upstream's ``ConcurrentHashMap`` of
    # cached operator instances. Inline-image operators bypass this
    # cache because they carry per-occurrence ``image_data`` /
    # ``image_parameters`` payloads.
    _operators: ClassVar[dict[str, Operator]] = {}
    _operators_lock: ClassVar[Lock] = Lock()

    def __init__(
        self,
        name: str,
        image_data: bytes | None = None,
        image_parameters: COSDictionary | None = None,
    ) -> None:
        # Upstream's private constructor rejects operator names that
        # start with ``/`` (those are name-object operands, not
        # operators).
        if name.startswith("/"):
            raise ValueError(
                f"Operators are not allowed to start with / '{name}'"
            )
        self._name = name
        self.image_data = image_data
        self.image_parameters = image_parameters

    @classmethod
    def get_operator(cls, name: str) -> Operator:
        """Return a (possibly cached) ``Operator`` for ``name``. Mirrors
        upstream's ``Operator.getOperator(String)`` static factory.

        Inline-image operators (``BI`` / ``ID``) bypass the cache
        because each occurrence carries distinct ``image_parameters`` /
        ``image_data`` payloads — caching would alias state across
        unrelated parses.
        """
        if cls.is_inline_image_operator_name(name):
            return cls(name)
        cached = cls._operators.get(name)
        if cached is not None:
            return cached
        with cls._operators_lock:
            cached = cls._operators.get(name)
            if cached is None:
                cached = cls(name)
                cls._operators[name] = cached
            return cached

    @staticmethod
    def is_inline_image_operator_name(name: str) -> bool:
        """Return ``True`` if ``name`` is one of the two inline-image
        operator keywords (``BI`` or ``ID``) that upstream's
        ``getOperator`` deliberately bypasses the singleton cache for —
        each occurrence carries a distinct payload (``image_parameters``
        / ``image_data``). Useful for callers that need to special-case
        inline-image dispatch without re-stating the byte literals.
        """
        return name in (_OP_BEGIN_INLINE_IMAGE, _OP_BEGIN_INLINE_IMAGE_DATA)

    def is_inline_image(self) -> bool:
        """Return ``True`` if this operator's name is the inline-image
        begin (``BI``) or inline-image-data (``ID``) keyword. Convenience
        predicate paired with :meth:`is_inline_image_operator_name`."""
        return self.is_inline_image_operator_name(self._name)

    def has_image_data(self) -> bool:
        """Return ``True`` if this operator carries inline-image bytes.
        Upstream callers gate ``ID``/``BI`` post-processing on
        ``getImageData() != null`` — this predicate keeps the same
        check from leaking the optional-typed accessor."""
        return self.image_data is not None

    def has_image_parameters(self) -> bool:
        """Return ``True`` if this operator carries an inline-image
        parameter dictionary. Companion to :meth:`has_image_data` that
        mirrors the ``getImageParameters() != null`` pattern in upstream
        callers."""
        return self.image_parameters is not None

    @property
    def name(self) -> str:
        return self._name

    def get_name(self) -> str:
        return self._name

    def get_image_data(self) -> bytes | None:
        return self.image_data

    def set_image_data(self, data: bytes) -> None:
        self.image_data = data

    def get_image_parameters(self) -> COSDictionary | None:
        return self.image_parameters

    def set_image_parameters(self, params: COSDictionary) -> None:
        self.image_parameters = params

    def __repr__(self) -> str:
        # Mirror upstream's ``toString()`` — ``"PDFOperator{<name>}"`` —
        # so ``str(op)`` and ``repr(op)`` round-trip with PDFBox output.
        return f"PDFOperator{{{self._name}}}"

    def __str__(self) -> str:
        return self.__repr__()

    def to_string(self) -> str:
        """Return the canonical string form ``"PDFOperator{<name>}"``.
        Mirrors upstream's explicit ``toString()`` accessor — exposed by
        name so ports of upstream callers that spell the call as
        ``op.toString()`` (rather than relying on implicit conversion) keep
        the same shape after the camelCase → snake_case rewrite. Equivalent
        to ``str(op)`` and ``repr(op)``."""
        return self.__repr__()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Operator):
            return NotImplemented
        return (
            self._name == other._name
            and self.image_data == other.image_data
        )

    def __hash__(self) -> int:
        return hash(("Operator", self._name))

    def __len__(self) -> int:
        # Convenience parity with ``op.getName().length()`` in upstream
        # callers — saves a hop through the name accessor when sizing
        # operator buffers / pretty-printers.
        return len(self._name)


class PDFStreamParser(COSParser):
    """
    Tokenize a content stream into a sequence of operands and operators
    per ISO 32000-1 §7.8 / §9 / §10. Mirrors
    ``org.apache.pdfbox.pdfparser.PDFStreamParser``.

    A content stream is conceptually a series of ``<operands...> <operator>``
    tuples. Operands are direct COS objects (numbers, names, strings,
    arrays, dicts, booleans, nulls); operators are alphabetic keywords
    like ``q``, ``Q``, ``BT``, ``Tf``, ``Tj``, ``re``, ``cm``, etc., not
    prefixed with ``/``. A few operators include the apostrophe (``'``)
    and quotation mark (``"``) — text-show variants from §9.4.3.

    Inline images (§8.9.7) are handled inline: ``BI`` opens the parameter
    dictionary, ``ID`` introduces the raw image bytes, ``EI`` closes the
    segment. The raw bytes between ``ID`` and ``EI`` are NOT parsed as
    PDF tokens — they're captured wholesale and attached as
    ``image_data`` on the ``ID`` operator (matching upstream PDFBox,
    which returns the begin-image-data operator carrying the bytes).
    """

    # Maximum scan window used to disambiguate a real ``EI`` from an
    # ``EI`` byte pair embedded in image data — mirrors PDFBox's
    # ``MAX_BIN_CHAR_TEST_LENGTH = 10``.
    MAX_BIN_CHAR_TEST_LENGTH: ClassVar[int] = 10

    # Mirrors upstream's ``this instanceof PDFStreamParser`` discriminator:
    # makes ``BaseParser.parse_dir_object`` return ``None`` (not
    # ``COSNull.NULL``) for a skipped unexpected dir-object so the
    # content-stream ``parse_cos_array`` corrupt-element recovery fires.
    _is_pdf_stream_parser: ClassVar[bool] = True

    # Whitespace bytes recognised as a separator immediately following a
    # candidate ``EI`` — matches PDFBox's ``isSpaceOrReturn`` (LF, CR, SP).
    _EI_SEP: ClassVar[frozenset[int]] = frozenset({0x0A, 0x0D, 0x20})

    def __init__(self, source: RandomAccessRead) -> None:
        super().__init__(source, document=None)
        self._inline_image_depth = 0
        self._inline_offset = 0

    # ---------- alternate constructors ----------

    @classmethod
    def from_bytes(cls, data: bytes) -> PDFStreamParser:
        """Construct a parser over an in-memory byte buffer. Mirrors
        the upstream ``PDFStreamParser(byte[] bytes)`` convenience
        constructor that wraps the bytes in a ``RandomAccessReadBuffer``
        before delegating to the primary constructor."""
        return cls(RandomAccessReadBuffer(data))

    @classmethod
    def from_content_stream(
        cls, pd_content_stream: PDContentStream
    ) -> PDFStreamParser:
        """Construct a parser over the bytes of a ``PDContentStream``.
        Mirrors the upstream
        ``PDFStreamParser(PDContentStream pdContentstream)`` constructor,
        which calls ``pdContentstream.getContentsForStreamParsing()`` to
        get the underlying ``RandomAccessRead``."""
        return cls(pd_content_stream.get_contents_for_stream_parsing())

    # ---------- string helpers (content-stream variant) ----------

    def _read_cos_hex_string(self) -> COSString:
        """Read a ``<...>`` hex string operand WITHOUT marking it
        force-hex-form.

        The base ``COSParser._read_cos_hex_string`` sets
        ``force_hex_form`` so the document writer round-trips a hex-source
        string back as hex. Upstream's content-stream parsers
        (``BaseParser.parseCOSString``) never call ``setForceHexForm``, so
        a hex string parsed out of a content stream carries the default
        ``false`` and ``ContentStreamWriter`` re-emits it in literal
        ``(...)`` form (escaping ``(``/``)``/``\\``) whenever the bytes are
        ASCII. Overriding here keeps the content-stream round-trip
        byte-identical to Apache PDFBox while leaving the document-level
        round-trip preservation in ``COSParser`` untouched."""
        return COSString(self.read_hex_string())

    # ---------- container operands (content-stream recovery) ----------

    # ``parse_cos_array`` / ``parse_cos_dictionary``: container operands are
    # read with the *content-stream* recovery semantics, not the strict
    # document-loader ones.
    #
    # ``COSParser.parse_cos_array`` (the document-loader variant) raises
    # ``unterminated array`` on a missing ``]`` and emits ``COSObject``
    # indirect references — correct for the strict document body. Upstream's
    # *content-stream* path is ``BaseParser.parseCOSArray`` (which Java's
    # ``PDFStreamParser`` uses directly): it is lenient on a missing ``]``
    # (returns the elements gathered so far), it **skips** corrupt elements
    # (logging ``Corrupt array element`` and continuing — e.g. ``[1 2 3 q``
    # → ``[1 2 3]`` with ``q`` skipped, not appended as a null), and it folds
    # a ``num gen R`` triple back into an indirect reference via
    # ``get_object_from_pool`` — which, with no bound document, raises so the
    # enclosing ``parse_next_token`` discards the whole array token (matching
    # Apache PDFBox's *"Stop reading invalid array from content stream"*).
    # Likewise ``BaseParser.parseCOSDictionary`` recovers from a stray
    # non-``/`` byte (via ``read_until_end_of_cos_dictionary``) and returns
    # the name/value pairs gathered so far when the stream ends
    # mid-dictionary — e.g. ``<< /A 1 /B 2`` → ``{/A 1 /B 2}`` — instead of
    # raising the document-loader's ``unterminated dictionary``.
    #
    # Using the ``BaseParser`` methods rather than re-implementing keeps the
    # document-loader strictness in ``COSParser`` untouched while making the
    # content-stream tokenizer byte-exact with upstream (verified live by
    # ``oracle/probes/ContentStreamParseFuzzProbe.java``). They are bound
    # directly, not wrapped, so each nesting level costs no extra Python
    # frame (see ``BaseParser.MAX_RECURSION_DEPTH``).
    parse_cos_array = BaseParser.parse_cos_array
    parse_cos_dictionary = BaseParser.parse_cos_dictionary

    # ---------- public API ----------

    def parse_next_token(self) -> COSBase | Operator | None:
        """Return the next operand or operator. ``None`` at EOF."""
        # Upstream guards every call with a ``source.isClosed()`` check;
        # if the parser has already been closed (e.g. mid-parse on an
        # unrecoverable malformed dictionary) further token requests
        # return ``None`` rather than raising.
        if self.is_closed():
            return None
        self.skip_whitespace()
        if self.is_eof():
            return None
        b = self.peek_byte()
        if b == RandomAccessRead.EOF:
            return None

        # Dispatch on the first byte. Operands are handled via COSParser;
        # operators are picked up by the default branch.
        if b == 0x3C:  # '<' — '<<' (dict) or '<...>' (hex string)
            second = self._peek_two_bytes()[1]
            if second == 0x3C:
                try:
                    # Inline content-stream dicts are direct objects
                    # (upstream PDFStreamParser, Java line 131:
                    # parseCOSDictionary(true)).
                    return self.parse_cos_dictionary(is_direct=True)
                except PDFParseError:
                    self.close()
                    return None
            return self._read_cos_hex_string()
        if b == 0x5B:  # '[' — array
            try:
                return self.parse_cos_array()
            except PDFParseError:
                self.close()
                return None
        if b == 0x28:  # '(' — literal string
            return self._read_cos_literal_string()
        if b == 0x2F:  # '/' — name
            return COSName.get_pdf_name(self.read_name_bytes())
        if b == 0x6E:  # 'n' — possibly 'null' or an operator starting with 'n'
            return self._parse_n_keyword()
        if b in (0x74, 0x66):  # 't' / 'f' — true / false / operator
            return self._parse_tf_keyword()
        if b in (0x2B, 0x2D, 0x2E) or self.is_digit(b):
            return self._parse_number_token()
        if b == 0x42:  # 'B' — possibly BI (begin inline image) or other op
            return self._parse_b_keyword()
        if b == 0x49:  # 'I' — special-cased ID operator
            return self._parse_id_operator()
        if b == 0x5D:  # ']' — stray close-bracket. Upstream returns COSNull.
            self.read_byte()
            return COSNull.NULL
        # Default: an operator keyword (alphabetic + ' " * etc.).
        return self._read_operator_token()

    def parse(self) -> list[COSBase | Operator]:
        """Drain the stream — mirrors PDFBox's ``parse()``."""
        return list(self.tokens())

    def tokens(self) -> Iterator[COSBase | Operator]:
        # Not a generator itself, so the fast path's generator is handed out
        # directly instead of being driven through ``yield from``.
        src = self._src
        if (
            type(self) is PDFStreamParser
            and type(src) is RandomAccessReadBuffer
            and not src._closed
        ):
            return self._fast_tokens()
        return self._reference_tokens()

    def _reference_tokens(self) -> Iterator[COSBase | Operator]:
        while True:
            tok = self.parse_next_token()
            if tok is None:
                return
            yield tok

    def _fast_tokens(self) -> Iterator[COSBase | Operator]:
        """:meth:`tokens` over a :class:`RandomAccessReadBuffer`.

        Common tokens are matched straight off the buffer's bytes (see
        ``_FAST_TOKEN``) and built with the same constructors the reference
        parse uses, so they are identical to what
        :meth:`parse_next_token` returns; every other token is read by
        :meth:`parse_next_token` itself from the same offset. The buffer
        position is kept in step before each token is handed out.
        """
        src: Any = self._src
        buf = src._buf
        data = buf.getvalue()
        seek = buf.seek
        tell = buf.tell
        match_token = _FAST_TOKEN
        get_name = COSName.get_pdf_name
        get_operator = Operator.get_operator
        # Keyword bytes -> token, filled as operators are met. Local to this
        # parse so it always hands out what ``Operator.get_operator`` gives
        # (``BI`` / ``ID``, which it never caches, take the reference parse).
        keywords: dict[bytes, COSBase | Operator] = {
            b"null": COSNull.NULL,
            b"true": COSBoolean.TRUE,
            b"false": COSBoolean.FALSE,
        }
        keyword_get = keywords.get
        # ``_fast_number``, inlined for the most common token.
        float_ = COSFloat
        int_get = COSInteger.get
        while True:
            if src._closed:
                return
            m: Any = match_token(data, tell())
            kind = m.lastgroup if m is not None else None
            if kind == "num":
                seek(m.end())
                text = m.group(kind)
                if b"." in text:
                    yield float_(text.decode("ascii"))
                elif len(text) <= 18:
                    yield int_get(int(text))
                else:
                    yield COSNumber.get(text.decode("ascii"))
            elif kind == "op":
                word = m.group(kind)
                tok = keyword_get(word)
                if tok is None:
                    if word[0] == 0x49 or word == b"BI":  # 'I' (ID) / BI
                        tok = self.parse_next_token()
                        if tok is None:
                            return
                        yield tok
                        continue
                    tok = keywords[word] = get_operator(word.decode("ascii"))
                seek(m.end())
                yield tok
            elif kind == "name":
                seek(m.end())
                yield get_name(m.group(kind))
            elif kind == "str":
                seek(m.end())
                yield COSString(m.group(kind))
            elif kind == "array":
                array = self._fast_array(data, m.end())
                if array is None:
                    # Not a plain array: the reference parse from the '['.
                    seek(m.start(kind))
                    tok = self.parse_next_token()
                    if tok is None:
                        return
                    yield tok
                    continue
                yield array
            elif kind == "dict":
                dictionary = self._fast_dict(data, m.end())
                if dictionary is None:
                    # Not a plain dictionary: the reference parse.
                    tok = self.parse_next_token()
                    if tok is None:
                        return
                    yield tok
                    continue
                yield dictionary
            elif kind == "hex":
                seek(m.end())
                yield COSString(_fast_hex_bytes(m.group(kind)))
            elif kind == "estr":
                seek(m.end())
                yield COSString(_fast_unescape(m.group(kind)))
            elif kind == "quote":
                seek(m.end())
                yield get_operator(m.group(kind).decode("ascii"))
            elif kind == "eof":
                seek(m.end())
                return
            else:
                tok = self.parse_next_token()
                if tok is None:
                    return
                yield tok

    def _raw_operations(
        self,
        wanted: frozenset[str] | None = None,
        counter: list[int] | None = None,
    ) -> Iterator[tuple[str, list[object]]]:
        """``(operator name, operands)`` for each operator of the stream,
        tokenized as :meth:`tokens` tokenizes it, with the plain operands in
        raw form instead of COS objects: an integer short enough for Java
        ``long`` as ``int`` (its ``COSInteger`` value), a real as ``float``
        (its ``COSFloat.float_value``), a string as its ``bytes``
        (``COSString.get_bytes``) and an array of those as a ``list``.
        Every other operand (names, dictionaries, keywords, long integers
        and whatever the reference parse reads) is the COS object
        :meth:`tokens` hands out. Trailing operands without an operator are
        dropped, and so is every operator not in ``wanted`` (when given)
        with its operands. ``counter[0]`` (when given) is incremented for
        every operator, the dropped ones included (the PDFBOX-6361
        operator count of a text extraction).

        Only for a parser :meth:`tokens` would run on its fast path (an
        exact :class:`PDFStreamParser` over an open
        :class:`RandomAccessReadBuffer`). The tokens are those of
        :meth:`_fast_tokens`, and what it leaves to
        :meth:`parse_next_token` (with its log records and recovery) is
        read by it here too.
        """
        src: Any = self._src
        buf = src._buf
        data = buf.getvalue()
        seek = buf.seek
        tell = buf.tell
        match_token = _RAW_TOKEN
        scan = _RAW_TOKEN_SCAN
        array_items = _raw_array_items
        ws_end = _FAST_WS
        get_name = COSName.get_pdf_name
        # Keyword bytes -> operator name or keyword object.
        keywords: dict[bytes, object] = {
            b"null": COSNull.NULL,
            b"true": COSBoolean.TRUE,
            b"false": COSBoolean.FALSE,
        }
        keyword_get = keywords.get
        str_ = str
        unescape = _fast_unescape
        hex_bytes = _fast_hex_bytes
        raw_array = self._raw_array
        numbers = _raw_numbers
        int_get = COSInteger.get
        operands: list[object] = []
        append = operands.append
        pos = tell()
        while True:
            # A run of tokens matched from ``pos`` on; it ends at the end of
            # the data, at a token left to the reference parse (read from
            # ``fallback``) or after a container (matched from ``pos``
            # again). Each run starts with an anchored match so that a
            # failed match is never searched past.
            if src._closed:
                return
            first = match_token(data, pos)
            fallback = pos
            if first is not None:
                fallback = -1
                for m in chain((first,), scan(data, first.end())):
                    if m.start() != pos:
                        # Nothing matches at ``pos``.
                        fallback = pos
                        break
                    kind = m.lastgroup
                    if kind == "op":
                        # An operator or keyword, with the numbers before it.
                        word = m.group(kind)
                        tok = keyword_get(word)
                        if tok is None:
                            if word[0] == 0x49 or word == b"BI":  # 'I' (ID) / BI
                                text = m.group("nums")
                                if text is None:
                                    fallback = pos
                                else:
                                    numbers(text, append)
                                    fallback = m.end("nums")
                                break
                            tok = keywords[word] = word.decode("ascii")
                        pos = m.end()
                        if type(tok) is str_:
                            if counter is not None:
                                counter[0] += 1
                            if wanted is None or tok in wanted:
                                text = m.group("nums")
                                if text is not None:
                                    numbers(text, append)
                                yield tok, operands
                            operands = []
                            append = operands.append
                        else:
                            text = m.group("nums")
                            if text is not None:
                                numbers(text, append)
                            append(tok)
                    elif kind == "num":
                        pos = m.end()
                        numbers(m.group(kind), append)
                    elif kind == "name":
                        pos = m.end()
                        append(get_name(m.group(kind)))
                    elif kind == "str":
                        pos = m.end()
                        append(m.group(kind))
                    elif kind == "aitems":
                        array = array_items(m.group(kind))
                        if array is None:
                            # An out-of-range number: the reference parse
                            # from the '['.
                            fallback = m.start(kind) - 1
                            break
                        append(array)
                        pos = m.end()
                        # The reference parse also skips the comments after
                        # the ``]``.
                        skip = ws_end(data, pos).end()
                        if b"%" in data[pos:skip]:
                            pos = skip
                            break
                    elif kind == "hex":
                        pos = m.end()
                        append(hex_bytes(m.group(kind)))
                    elif kind == "estr":
                        pos = m.end()
                        append(unescape(m.group(kind)))
                    elif kind == "dict1":
                        # ``_fast_dict`` for one integer entry (``<</MCID 3>>``).
                        pos = m.end()
                        dictionary = COSDictionary()
                        dictionary.set_direct(True)
                        value = int_get(int(m.group("dint")))
                        value.set_direct(True)
                        dictionary.set_item(get_name(m.group("dkey")), value)
                        append(dictionary)
                    elif kind == "dict":
                        fast_dict = self._fast_dict(data, m.end())
                        if fast_dict is None:
                            fallback = pos
                        else:
                            append(fast_dict)
                            pos = tell()
                        break
                    elif kind == "array":
                        array = raw_array(data, m.end())
                        if array is None:
                            # Not a plain array: the reference parse from
                            # the '['.
                            fallback = m.start(kind)
                        else:
                            append(array)
                            pos = tell()
                        break
                    elif kind == "quote":
                        pos = m.end()
                        tok = m.group(kind).decode("ascii")
                        if counter is not None:
                            counter[0] += 1
                        if wanted is None or tok in wanted:
                            yield tok, operands
                        operands = []
                        append = operands.append
                    else:  # "eof"
                        seek(m.end())
                        return
            if fallback < 0:
                continue
            seek(fallback)
            tok = self.parse_next_token()
            if tok is None:
                return
            if not src._closed:
                # (A closed source ends the walk after this token.)
                pos = tell()
            if isinstance(tok, Operator):
                name = tok.get_name()
                if counter is not None:
                    counter[0] += 1
                if wanted is None or name in wanted:
                    yield name, operands
                operands = []
                append = operands.append
            else:
                append(tok)

    def _raw_array(self, data: bytes, index: int) -> list[object] | None:
        """:meth:`_fast_array` with its elements in the raw form of
        :meth:`_raw_operations`; ``None`` exactly when it gives ``None``."""
        match_item = _FAST_ARRAY_ITEM
        items: list[object] = []
        append = items.append
        while True:
            m = match_item(data, index)
            if m is None:
                return None
            kind = m.lastgroup
            index = m.end()
            if kind == "num":
                text = m.group(kind)
                if len(text) > 64:
                    # Left to the reference reader.
                    return None
                _raw_numbers(text, append)
            elif kind == "str":
                append(m.group(kind))
            elif kind == "hex":
                append(_fast_hex_bytes(m.group(kind)))
            elif kind == "estr":
                append(_fast_unescape(m.group(kind)))
            else:  # "]"
                break
        src: Any = self._src
        src._buf.seek(_FAST_WS(data, index).end())
        return items

    def _fast_array(self, data: bytes, index: int) -> COSArray | None:
        """Parse an array of numbers and strings starting after its ``[``,
        or return ``None`` (position untouched) when it holds anything else.

        Elements are built as ``BaseParser.parse_cos_array`` builds them: an
        integer through ``COSNumber.get`` and a real as ``COSFloat`` of its
        literal text (``_wrap_number``), strings as ``COSString``."""
        match_item = _FAST_ARRAY_ITEM
        items: list[COSBase] = []
        append = items.append
        float_ = COSFloat
        int_get = COSInteger.get
        while True:
            m = match_item(data, index)
            if m is None:
                return None
            kind = m.lastgroup
            index = m.end()
            if kind == "num":
                # ``_fast_number``, inlined.
                text = m.group(kind)
                if b"." in text:
                    if len(text) > 64:
                        # Leave out-of-range literals to the reference reader.
                        return None
                    append(float_(text.decode("ascii")))
                elif len(text) <= 18:
                    append(int_get(int(text)))
                elif len(text) > 64:
                    return None
                else:
                    append(COSNumber.get(text.decode("ascii")))
            elif kind == "str":
                append(COSString(m.group(kind)))
            elif kind == "hex":
                append(COSString(_fast_hex_bytes(m.group(kind))))
            elif kind == "estr":
                append(COSString(_fast_unescape(m.group(kind))))
            else:  # "]"
                break
        # (``COSArray.add`` on a new array is a plain append.)
        array = COSArray(items)
        # The reference parse skips the whitespace (and comments) after
        # ``]``: ``skip_whitespace`` over the whole in-memory buffer.
        src: Any = self._src
        src._buf.seek(_FAST_WS(data, index).end())
        return array

    def _fast_dict(self, data: bytes, index: int) -> COSDictionary | None:
        """Parse a dictionary of numbers, names and strings starting after
        its ``<<``, or return ``None`` (position untouched) when it holds
        anything else.

        Built as ``BaseParser.parse_cos_dictionary(is_direct=True)`` builds
        it: a direct dictionary whose values are made direct and stored with
        ``set_item`` in source order (a repeated key keeps its last value),
        values read as in :meth:`_fast_array`. The position ends right after
        the ``>>``."""
        match_item = _FAST_DICT_ITEM
        get_name = COSName.get_pdf_name
        entries: list[tuple[COSName, COSBase]] = []
        append = entries.append
        while True:
            m = match_item(data, index)
            if m is None:
                return None
            kind: Any = m.lastgroup
            index = m.end()
            if kind == "end":
                break
            if kind == "num":
                text = m.group(kind)
                if len(text) > 64:
                    return None
                value = _fast_number(text)
            elif kind == "name":
                value = get_name(m.group(kind))
            elif kind == "str":
                value = COSString(m.group(kind))
            elif kind == "hex":
                value = COSString(_fast_hex_bytes(m.group(kind)))
            else:  # "estr"
                value = COSString(_fast_unescape(m.group(kind)))
            append((get_name(m.group("key")), value))
        dictionary = COSDictionary()
        dictionary.set_direct(True)
        set_item = dictionary.set_item
        for key, value in entries:
            value.set_direct(True)
            set_item(key, value)
        src: Any = self._src
        src._buf.seek(index)
        return dictionary

    # ---------- upstream-named aliases ----------

    def get_tokens(self) -> list[COSBase | Operator]:
        """Eager list form — drains the parser. Mirrors PDFBox's
        ``getTokens()`` (which returns ``List<Object>`` of operands and
        operators)."""
        return list(self.tokens())

    def parse_stream(self) -> list[COSBase | Operator]:
        """Alias for :meth:`parse` — the public PDFBox entry point on
        ``PDFStreamParser`` is named ``parse``; some upstream callers
        spelled the action as ``parseStream`` for clarity."""
        return self.parse()

    def is_in_inline_image(self) -> bool:
        """``True`` while the parser is inside a ``BI``/``ID``/``EI``
        inline-image segment. Tracks the same flag PDFBox surfaces via
        its inline-image bookkeeping."""
        return self._inline_image_depth > 0

    def get_inline_image_depth(self) -> int:
        """Return the current inline-image nesting depth. Mirrors
        upstream's private ``inlineImageDepth`` counter — exposed here
        for diagnostics and tests that need to assert the parser
        recovered cleanly after a malformed nested ``BI`` (PDFBOX-6038).
        Always ``0`` outside a ``BI``...``EI`` segment; ``1`` while one
        is open. A value greater than ``1`` is transient — the parser
        immediately raises ``PDFParseError`` and resets the counter."""
        return self._inline_image_depth

    def get_inline_offset(self) -> int:
        """Return the source byte offset where the most recent ``BI``
        opened (``0`` before any inline image has been seen). Mirrors
        upstream's private ``inlineOffset`` field — surfaced here for
        diagnostics and error reporting that needs to point back at the
        opening ``BI`` location after a nested-``BI`` failure."""
        return self._inline_offset

    def seek_to(self, offset: int) -> None:
        """Reposition the underlying source. Wraps :meth:`seek` from
        ``BaseParser``; named to match upstream convenience helpers."""
        self.seek(offset)

    def get_position(self) -> int:
        """Return the current source read position. Mirrors PDFBox's
        ``getPosition()`` accessor."""
        return self.position

    def close(self) -> None:
        """Close the underlying random-access source if it is still
        open. Mirrors PDFBox's public ``close()`` on PDFStreamParser
        which releases the source after parsing finishes. Idempotent —
        repeat calls are no-ops."""
        src = self._src
        if src is not None and not src.is_closed():
            src.close()

    def is_closed(self) -> bool:
        """Return ``True`` once the underlying source has been closed.
        Convenience accessor matching upstream's ``source.isClosed()``
        idiom used throughout PDFBox parsers."""
        return self._src is None or self._src.is_closed()

    # ---------- numbers ----------

    def _parse_number_token(self) -> COSBase:
        """Parse a numeric operand. Content-stream numbers do NOT take
        the ``<n> <m> R`` indirect-reference shape — so we route through
        ``COSNumber.get`` directly rather than ``COSParser._parse_number_or_indirect_reference``.

        Lenient like upstream: an isolated ``+`` becomes ``COSNull.NULL``;
        ``-`` immediately followed by another ``-`` discards the second
        sign (PDFBOX double-negative quirk); ``-`` mid-number is dropped
        (PDFBOX-4064)."""
        buf = bytearray()
        first = self.read_byte()
        buf.append(first)

        # Double-negative quirk: skip a second '-' right after the first.
        if first == 0x2D and self.peek_byte() == 0x2D:
            self.read_byte()

        dot_seen = first == 0x2E
        while True:
            nxt = self.peek_byte()
            if nxt == RandomAccessRead.EOF:
                break
            if self.is_digit(nxt):
                buf.append(self.read_byte())
                continue
            if nxt == 0x2E and not dot_seen:
                buf.append(self.read_byte())
                dot_seen = True
                continue
            if nxt == 0x2D:
                # Drop a stray '-' inside the number (PDFBOX-4064).
                self.read_byte()
                continue
            break

        text = buf.decode("ascii")
        if text == "+":
            # PDFBOX-5906 — isolated '+' is ignored; upstream returns null.
            return COSNull.NULL
        return COSNumber.get(text)

    # ---------- keyword dispatch ----------

    def _parse_n_keyword(self) -> COSBase | Operator:
        kw = self._read_operator_string()
        if kw == "null":
            return COSNull.NULL
        return Operator.get_operator(kw)

    def _parse_tf_keyword(self) -> COSBase | Operator:
        kw = self._read_operator_string()
        if kw == "true":
            return COSBoolean.TRUE
        if kw == "false":
            return COSBoolean.FALSE
        return Operator.get_operator(kw)

    def _parse_b_keyword(self) -> Operator:
        """Handle keywords starting with ``B``. ``BI`` triggers inline-
        image dictionary collection (the actual byte payload is captured
        when the subsequent ``ID`` is parsed)."""
        kw = self._read_operator_string()
        if kw != _OP_BEGIN_INLINE_IMAGE:
            return Operator.get_operator(kw)
        op = Operator(kw)
        # Inline-image: collect /Key value pairs into a dict until we hit
        # the ``ID`` operator (returned as an Operator carrying image_data).
        self._inline_image_depth += 1
        if self._inline_image_depth > 1:
            # Reset and surface the error like upstream (PDFBOX-6038).
            depth = self._inline_image_depth
            offset = self._inline_offset
            self._inline_image_depth = 0
            raise PDFParseError(
                f"Nested '{_OP_BEGIN_INLINE_IMAGE}' operator not allowed at offset "
                f"{self.position}, first: {offset}, depth: {depth}",
                position=self.position,
            )
        self._inline_offset = self.position
        params = COSDictionary()
        op.set_image_parameters(params)
        while True:
            tok = self.parse_next_token()
            if not isinstance(tok, COSName):
                break
            value = self.parse_next_token()
            if not isinstance(value, COSBase):
                # Malformed: bail out, mirror upstream's silent break.
                break
            params.set_item(tok.get_name(), value)
        # ``tok`` is the trailing operator — should be the ``ID`` operator
        # carrying the image bytes. Hand them to the BI op for convenience.
        if isinstance(tok, Operator) and tok.image_data is not None:
            op.set_image_data(tok.image_data)
        self._inline_image_depth -= 1
        return op

    def _parse_id_operator(self) -> Operator:
        """Handle ``ID`` exactly as the inline-image data operator.

        Upstream's ``case 'I'`` reads *exactly two raw bytes* and compares the
        pair to ``ID``; any other ``I``-starting token (``Ix``, ``IZ``, a lone
        ``I`` at EOF) is rejected — the parser closes itself and raises
        ``IOException``. We mirror that byte-for-byte rather than running the
        token through the generic operator reader (which would mis-accept
        ``Ifoo`` as a bogus operator and keep parsing).
        """
        first = self.read_byte()
        second = self.read_byte()
        # Build the two-character id the same way upstream does — a -1 (EOF)
        # becomes Java's ``(char) -1`` == U+FFFF, which never equals ``ID``.
        id_chars = (
            chr(first) if first != RandomAccessRead.EOF else "￿"
        ) + (chr(second) if second != RandomAccessRead.EOF else "￿")
        if id_chars != _OP_BEGIN_INLINE_IMAGE_DATA:
            position = self.position
            self.close()
            raise PDFParseError(
                f"Error: Expected operator 'ID' actual='{id_chars}' "
                f"at stream offset {position}",
                position=position,
            )
        # Consume one line break (CR / LF / CRLF) or any single whitespace
        # byte, mirroring upstream's ``skipLinebreak() || isWhitespace()``.
        if not self._skip_linebreak():
            nxt = self.peek_byte()
            if nxt != RandomAccessRead.EOF and self.is_whitespace(nxt):
                self.read_byte()
        # Walk forward looking for ``EI`` followed by whitespace AND not
        # immediately followed by binary data — same heuristic as upstream
        # so embedded ``EI`` byte pairs inside image bytes don't terminate
        # the segment prematurely. Mirrors upstream's loop condition:
        # ``!(EI && sep && !bin) && !isEOF()`` — note that ``isEOF()``
        # becomes true the moment the read cursor is past the last byte,
        # so a real ``EI`` at the very end of the stream terminates the
        # loop via the EOF guard rather than the ``hasNextSpaceOrReturn``
        # check (which sees -1 and returns false).
        out = bytearray()
        last_byte = self.read_byte()
        cur_byte = self.read_byte()
        while True:
            ei_terminates = (
                last_byte == 0x45  # 'E'
                and cur_byte == 0x49  # 'I'
                and self._next_is_ei_separator()
                and self._has_no_following_bin_data()
            )
            if ei_terminates or self.is_eof():
                break
            # last_byte is guaranteed non-EOF here: cur_byte fell behind it
            # but could only be EOF on the next iteration, which we catch
            # via ``is_eof()`` above.
            if last_byte == RandomAccessRead.EOF:
                break
            out.append(last_byte)
            last_byte = cur_byte
            cur_byte = self.read_byte()
        # PDFBOX-6351: on a premature EOF (no terminating ``EI``) keep the
        # two bytes still held in the look-behind window. Java's
        # ``ByteArrayOutputStream.write(int)`` keeps the low 8 bits, so an
        # EOF marker (-1) lands as 0xFF; mirror that.
        if self.is_eof() and not (last_byte == 0x45 and cur_byte == 0x49):
            out.append(last_byte & 0xFF)
            out.append(cur_byte & 0xFF)
        # The ``EI`` operator itself is intentionally NOT unread — upstream
        # discards it because nothing downstream consumes a separate EI op.
        op = Operator(_OP_BEGIN_INLINE_IMAGE_DATA)
        op.set_image_data(bytes(out))
        return op

    def _skip_linebreak(self) -> bool:
        """Consume one EOL marker (CR, LF, or CRLF). Returns True if any
        bytes were consumed."""
        b = self.peek_byte()
        if b == 0x0D:
            self.read_byte()
            if self.peek_byte() == 0x0A:
                self.read_byte()
            return True
        if b == 0x0A:
            self.read_byte()
            return True
        return False

    def _next_is_ei_separator(self) -> bool:
        b = self.peek_byte()
        return b in self._EI_SEP

    @classmethod
    def is_space_or_return(cls, b: int) -> bool:
        """Return ``True`` if ``b`` is the LF (10), CR (13), or SP (32)
        byte. Mirrors upstream's private ``isSpaceOrReturn(int c)``
        helper used to gate inline-image ``EI`` recognition; exposed
        here for parser introspection in ports of upstream callers."""
        return b in cls._EI_SEP

    def has_next_space_or_return(self) -> bool:
        """``True`` if the next byte at the read cursor is one of the
        three ``EI``-separator bytes (LF, CR, SP). Mirrors upstream's
        ``hasNextSpaceOrReturn()``."""
        return self.is_space_or_return(self.peek_byte())

    def has_no_following_bin_data(self) -> bool:
        """Public alias for :meth:`_has_no_following_bin_data`. Mirrors
        upstream's private ``hasNoFollowingBinData`` — exposed at
        module-public scope so callers porting upstream diagnostic
        tooling (e.g. inline-image recovery scaffolding) can invoke it
        without a leading underscore. Position is preserved across the
        call."""
        return self._has_no_following_bin_data()

    def _has_no_following_bin_data(self) -> bool:
        """Probe up to ``MAX_BIN_CHAR_TEST_LENGTH`` bytes ahead for binary
        garbage. If what follows looks like control bytes (other than the
        recognised whitespace), we're inside the image data and the ``EI``
        we matched isn't the real terminator. Mirrors PDFBox's
        ``hasNoFollowingBinData`` heuristic."""
        start_pos = self.position
        probe = bytearray()
        for _ in range(self.MAX_BIN_CHAR_TEST_LENGTH):
            b = self.read_byte()
            if b == RandomAccessRead.EOF:
                break
            probe.append(b)
        # Restore position regardless of what we found.
        self.seek(start_pos)
        if not probe:
            return True

        no_bin = True
        start_op = -1
        end_op = -1
        for i, byte_val in enumerate(probe):
            if (byte_val != 0 and byte_val < 0x09) or (
                0x0A < byte_val < 0x20 and byte_val != 0x0D
            ) or byte_val > 0x7F:
                no_bin = False
                break
            is_ws = byte_val in (0x00, 0x09, 0x20, 0x0A, 0x0D)
            if start_op == -1 and not is_ws:
                start_op = i
            elif start_op != -1 and end_op == -1 and is_ws:
                end_op = i

        if no_bin and end_op != -1 and start_op != -1:
            tok = probe[start_op:end_op].decode("ascii", errors="replace")
            if tok not in ("Q", "EMC", "S") and not _looks_like_number(tok):
                no_bin = False

        if no_bin and start_op != -1 and len(probe) == self.MAX_BIN_CHAR_TEST_LENGTH:
            slice_end = end_op if end_op != -1 else self.MAX_BIN_CHAR_TEST_LENGTH
            tok_bytes = probe[start_op:slice_end]
            tok_str = tok_bytes.decode("ascii", errors="replace")
            if slice_end - start_op > 3 and not _looks_like_number(tok_str):
                no_bin = False

        return no_bin

    # ---------- generic operator reader ----------

    def _read_operator_token(self) -> Operator:
        return Operator.get_operator(self.read_operator())

    def read_operator(self) -> str:
        """Read an operator keyword and return the keyword text. Mirrors
        upstream's private ``readOperator()`` — exposed publicly so
        ports that reach in for direct keyword reads (without singleton
        ``Operator`` wrapping) keep the same name. Delegates to
        :meth:`_read_operator_string`, which carries the parsing logic.
        """
        return self._read_operator_string()

    def _read_operator_string(self) -> str:
        """Read an operator keyword. PDF operators are short alphabetic
        runs, optionally containing ``*`` (e.g. ``B*``, ``f*``, ``n*``)
        or being one of the apostrophe/quote text-show variants. Numbers
        are NOT consumed, except for the Type 3 glyph operators ``d0`` /
        ``d1`` (PDFBox carries this special case)."""
        self.skip_whitespace()
        out = bytearray()
        # Special case the apostrophe and quotation mark text-show
        # operators (§9.4.3): they're complete operators by themselves.
        first = self.peek_byte()
        if first == 0x27 or first == 0x22:  # ' or "
            out.append(self.read_byte())
            return out.decode("ascii")
        while True:
            b = self.peek_byte()
            if b == RandomAccessRead.EOF:
                break
            if (
                self.is_whitespace(b)
                or b in (0x5B, 0x3C, 0x28, 0x2F, 0x25)  # [ < ( / %
                or self.is_digit(b)
            ):
                break
            cur = self.read_byte()
            out.append(cur)
            # Inline-image-data quirk (PDFBOX-1751): the ``ID`` operator
            # terminates the moment the buffer reads exactly ``ID`` — the
            # very next byte begins the raw binary image payload and must
            # NOT be folded into the operator name, even when it is a
            # regular (non-delimiter) byte. Upstream's ``readOperator``
            # special-cases this so e.g. ``ID\x10...`` (no whitespace after
            # ``ID``) and ``IDX...`` both tokenize as the ``ID`` operator
            # with ``X``/``\x10`` as the first data byte. Without this the
            # binary first byte gets merged into a bogus ``ID<byte>...``
            # keyword and the inline-image segment is never recognised.
            if out == b"ID":
                break
            # Type 3 glyph quirk: ``d0`` / ``d1`` operators include the digit.
            nxt = self.peek_byte()
            if cur == 0x64 and nxt in (0x30, 0x31):  # 'd' followed by '0' or '1'
                out.append(self.read_byte())
        return out.decode("ascii", errors="replace")


def _looks_like_number(s: str) -> bool:
    """Match ``^\\d*(\\.\\d*)?$`` — PDFBox's ``NUMBER_PATTERN``."""
    if not s:
        return True
    saw_dot = False
    for ch in s:
        if ch.isdigit():
            continue
        if ch == "." and not saw_dot:
            saw_dot = True
            continue
        return False
    return True
