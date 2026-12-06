import datetime as _dt
from collections.abc import (
    Callable,
    Collection,
    ItemsView,
    Iterable,
    Iterator,
    KeysView,
    ValuesView,
)
from typing import Any, NoReturn

from .cos_array import COSArray
from .cos_base import COSBase
from .cos_boolean import COSBoolean
from .cos_float import COSFloat
from .cos_integer import COSInteger
from .cos_name import COSName
from .cos_null import COSNull
from .cos_object import COSObject
from .cos_object_key import COSObjectKey
from .cos_string import COSString
from .cos_update_state import COSUpdateState
from .i_cos_visitor import ICOSVisitor

# Sentinel for "no default supplied" — distinguishes from a caller-passed None.
_MISSING: Any = object()

_NULL = COSNull.NULL
_new_instance = object.__new__

def _as_name(key: COSName | str) -> COSName:
    """Normalize string keys to interned ``COSName`` for storage."""
    if key.__class__ is COSName or isinstance(key, COSName):
        return key
    if isinstance(key, str):
        return COSName.get_pdf_name(key)
    raise TypeError(f"key must be COSName or str, got {type(key).__name__}")


def _parse_pdf_date(value: str) -> _dt.datetime | None:
    """Parse a PDF date string the way ``COSDictionary.getDate`` does.

    Upstream ``COSDictionary.getDate`` delegates straight to
    ``org.apache.pdfbox.util.DateConverter.toCalendar(COSString)``
    (verified against PDFBox 3.0.7 bytecode: ``getDate`` calls
    ``DateConverter.toCalendar``), which in turn calls
    ``toCalendar(String)``. pypdfbox's faithful 1:1 port of that parser is
    :func:`pypdfbox.xmpbox.date_converter.to_calendar` (oracle-pinned against
    the live jar in ``tests/xmpbox/oracle/test_date_convert_oracle.py``).

    Earlier this module carried its own ``_PDF_DATE_RE`` regex that handled
    only the ``D:YYYYMMDD…`` subset; it diverged from upstream on every other
    lenient shape ``DateConverter`` accepts — GMT/UTC-prefixed offsets
    (``D:…GMT+05:30``, ``D:…UTC``), ISO 8601 (``2024-03-15T12:00:00Z``),
    named-month forms (``26 May 2020 11:25:10``), and a ``Z`` followed by an
    explicit offset (``…Z05'00'``). Delegating to ``to_calendar`` makes
    ``get_date`` match ``COSDictionary.getDate`` byte-for-byte.

    The import is local to keep the ``cos`` package (module 2 in the
    dependency order) free of an import-time edge onto ``xmpbox``;
    ``date_converter`` itself imports only stdlib.

    Returns ``None`` when the input cannot be parsed (``to_calendar`` returns
    ``None`` for empty / whitespace / bare-``D:`` input and raises
    :class:`OSError` for any other unparseable shape — both map to ``None``
    here, matching upstream's ``null`` return).
    """
    from pypdfbox.xmpbox.date_converter import to_calendar

    if not value:
        return None
    try:
        return to_calendar(value)
    except OSError:
        return None


def _format_pdf_date(value: _dt.date | _dt.datetime | str | None) -> str | None:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, _dt.datetime):
        base = value.strftime("D:%Y%m%d%H%M%S")
        if value.tzinfo is None or value.utcoffset() is None:
            return base
        offset = value.utcoffset() or _dt.timedelta()
        # Upstream ``DateConverter.toString`` (and hence ``COSDictionary.setDate``)
        # always renders the zone as ``(+|-)HH'mm'`` via ``formatTZoffset`` —
        # "For offset of 0 millis, the String returned is +00'00', never Z"
        # (DateConverter.java line 234). Do NOT emit a bare ``Z`` for UTC.
        sign = "+" if offset >= _dt.timedelta() else "-"
        offset = abs(offset)
        total_minutes = int(offset.total_seconds() // 60)
        hours, minutes = divmod(total_minutes, 60)
        return f"{base}{sign}{hours:02d}'{minutes:02d}'"
    if isinstance(value, _dt.date):
        return value.strftime("D:%Y%m%d000000")
    if hasattr(value, "strftime"):
        return value.strftime("D:%Y%m%d%H%M%S")
    raise TypeError(f"date must be date, datetime, str, or None, got {type(value).__name__}")


def _add_to_collection(collection: Collection[Any], item: Any) -> None:
    """Append ``item`` to ``collection`` using whichever mutator is
    available (``add`` for sets, ``append`` for lists). Mirrors
    upstream's ``Collection.add`` polymorphism."""
    add = getattr(collection, "add", None)
    if add is not None:
        add(item)
        return
    append = getattr(collection, "append", None)
    if append is not None:
        append(item)


def _array_get_indirect_object_keys(
    array: COSArray, indirect_objects: Collection[COSObjectKey]
) -> None:
    """Inline traversal of a ``COSArray`` for ``get_indirect_object_keys``.

    Lives here (not on ``COSArray``) because ``cos_array.py`` is
    wave-locked and we cannot extend it in this slice.
    """
    for value in array:
        child: COSBase | None = value
        indirect_key: COSObjectKey | None = None
        if isinstance(child, COSObject):
            indirect_key = COSObjectKey(child.object_number, child.generation_number)
            if indirect_key in indirect_objects:
                continue
            child = child.get_object()
        if isinstance(child, COSDictionary):
            child.get_indirect_object_keys(indirect_objects)
        elif isinstance(child, COSArray):
            _array_get_indirect_object_keys(child, indirect_objects)
        elif indirect_key is not None:
            _add_to_collection(indirect_objects, indirect_key)


def _array_reset_object_keys(
    array: COSArray, indirect_objects: Collection[COSObjectKey]
) -> None:
    """Inline dispatch to ``COSArray.reset_object_keys`` for the
    dictionary-side walk. Kept as a helper (historic wave-lock shape) but
    delegating so the array traversal — including the PDFBOX-6203 key
    clearing — has a single implementation."""
    array.reset_object_keys(indirect_objects)


def _get_dictionary_string(base: COSBase | None, objs: list[COSBase]) -> str:
    """Format ``base`` for ``COSDictionary.to_string``.

    Mirrors the upstream private static helper of the same name (Java
    line 1361). Tracks visited bases in ``objs`` to break cycles.
    """
    # Local import to avoid a hard cos_dictionary→cos_stream cycle at
    # module load (COSStream subclasses COSDictionary).
    from .cos_stream import COSStream

    if base is None:
        return "null"
    if any(b is base for b in objs):
        return f"hash:{id(base)}"
    if isinstance(base, COSDictionary):
        objs.append(base)
        parts = ["COSDictionary{"]
        for k, v in base.entry_set():
            parts.append(f"{k!s}:{_get_dictionary_string(v, objs)};")
        parts.append("}")
        if isinstance(base, COSStream):
            try:
                with base.create_raw_input_stream() as raw:
                    data = raw.read()
                parts.append(f"COSStream{{{hash(bytes(data))}}}")
            except Exception:  # pragma: no cover - defensive parity
                pass
        return "".join(parts)
    if isinstance(base, COSArray):
        objs.append(base)
        parts = ["COSArray{"]
        for v in base:
            parts.append(f"{_get_dictionary_string(v, objs)};")
        parts.append("}")
        return "".join(parts)
    if isinstance(base, COSObject):
        objs.append(base)
        inner: COSBase | None = COSNull.NULL if base.is_object_null() else base.get_object()
        return f"COSObject{{{_get_dictionary_string(inner, objs)}}}"
    return repr(base)


class COSDictionary(COSBase):
    """
    PDF dictionary — ordered ``COSName → COSBase`` map. Insertion order is
    preserved (Python 3.7+ ``dict`` semantics) so the writer can round-trip
    keys in their original sequence.

    String keys are accepted everywhere a ``COSName`` is expected and are
    normalized to interned ``COSName`` instances internally.
    """

    def __init__(self, items: Iterable[tuple[COSName | str, COSBase]] | None = None) -> None:
        super().__init__()
        self._items: dict[COSName, COSBase] = {}
        self._update_state = COSUpdateState(self)
        if items is not None:
            for k, v in items:
                self.set_item(k, v)

    @classmethod
    def _new_parsed(cls, direct: bool, origin: Any = None) -> COSDictionary:
        """An empty ``COSDictionary()`` followed by ``set_direct(direct)``:
        the same attributes, set in that order, without the constructor
        chain. Used by the parser's fast path. ``origin`` is stored as the
        update state's origin document state, as ``COSArray._new_parsed``
        does."""
        d = _new_instance(cls)
        d._direct = direct
        d._needs_to_be_updated = False
        d._key = None
        d._items = {}
        state = _new_instance(COSUpdateState)
        state._update_info = d
        state._origin_document_state = origin
        state._updated = False
        d._update_state = state
        return d

    # ---------- core map operations ----------

    # The update-state calls below are skipped while the state has no origin
    # document state: ``COSUpdateState.update`` / ``dereference_child`` are
    # exact no-ops then, and that is the case for every dictionary the parser
    # is still building.

    def set_item(self, key: COSName | str, value: COSBase | None) -> None:
        if value is None:
            self.remove_item(key)
            return
        if key.__class__ is not COSName:
            key = _as_name(key)
        self._items[key] = value
        state = self._update_state
        if state._origin_document_state is not None:
            state.update(child=value)

    def _set_item_quiet(self, key: COSName | str, value: COSBase) -> None:
        """Set an internal/cache-created entry without marking it dirty."""
        if key.__class__ is not COSName:
            key = _as_name(key)
        self._items[key] = value
        state = self._update_state
        if state._origin_document_state is not None:
            state.dereference_child(value)

    def remove_item(self, key: COSName | str) -> COSBase | None:
        if key.__class__ is not COSName:
            key = _as_name(key)
        item = self._items.pop(key, None)
        if item is not None:
            state = self._update_state
            if state._origin_document_state is not None:
                state.update()
        return item

    def get_item(
        self, key: COSName | str, default: COSBase | COSName | str | None = None
    ) -> COSBase | None:
        """Raw entry — may be a ``COSObject`` indirect reference.

        When ``default`` is a ``COSName`` or ``str``, it is treated as PDFBox's
        second-key overload and returns that raw item only if the first key is
        absent.
        """
        if key.__class__ is not COSName:
            key = _as_name(key)
        item = self._items.get(key)
        if item is not None:
            return item
        if default is None:
            return None
        if isinstance(default, (COSName, str)):
            return self._items.get(_as_name(default))
        return default

    def _resolve_item(self, key: COSName | str) -> COSBase | None:
        if key.__class__ is not COSName:
            key = _as_name(key)
        item = self._items.get(key)
        if item is None:
            return None
        if isinstance(item, COSObject):
            item = item.get_object()
        if item is _NULL:
            return None
        return item

    def get_dictionary_object(
        self, key: COSName | str, default: COSBase | COSName | str | None = None
    ) -> COSBase | None:
        """Resolved entry — dereferences ``COSObject`` if needed.

        When ``default`` is a ``COSName`` or ``str``, it is treated as PDFBox's
        second-key overload and is resolved only if the first key is absent or
        resolves to ``COSNull``.
        """
        # Inlined ``_resolve_item(key)``: this is the hottest COS getter.
        if key.__class__ is not COSName:
            key = _as_name(key)
        item = self._items.get(key)
        if item is not None:
            if isinstance(item, COSObject):
                item = item.get_object()
            if item is not None and item is not _NULL:
                return item
        if default is None:
            return None
        if isinstance(default, (COSName, str)):
            return self._resolve_item(default)
        return default

    def contains_key(self, key: COSName | str) -> bool:
        if key.__class__ is not COSName:
            key = _as_name(key)
        return key in self._items

    def contains_value(self, value: object) -> bool:
        """Return true if any entry stores ``value``.

        Mirrors PDFBox ``COSDictionary.containsValue`` and uses normal
        value equality, just like Java's ``Map.containsValue``.
        """
        return value in self._items.values()

    def get_key_for_value(self, value: object) -> COSName | None:
        """Return the first key whose value equals ``value``, if any.

        Dictionary insertion order is preserved, so "first" is deterministic
        and matches the order used when writing or iterating the dictionary.
        """
        for key, item in self._items.items():
            if item == value:
                return key
        return None

    def clear_item(self, key: COSName | str) -> None:
        """Remove ``key`` if present."""
        self.remove_item(key)

    def size(self) -> int:
        return len(self._items)

    def is_empty(self) -> bool:
        return not self._items

    def clear(self) -> None:
        if self._items:
            self._items.clear()
            state = self._update_state
            if state._origin_document_state is not None:
                state.update()

    def key_set(self) -> KeysView[COSName]:
        return self._items.keys()

    def values(self) -> ValuesView[COSBase]:
        return self._items.values()

    def entry_set(self) -> ItemsView[COSName, COSBase]:
        return self._items.items()

    def add_all(self, other: COSDictionary) -> None:
        """Merge ``other`` into self, overwriting keys present in both."""
        if other._items:
            self._items.update(other._items)
            state = self._update_state
            if state._origin_document_state is not None:
                state.update(children=other._items.values())

    def get_update_state(self) -> COSUpdateState:
        return self._update_state

    def is_needs_to_be_updated(self) -> bool:
        return self._update_state.is_updated()

    def set_needs_to_be_updated(self, value: bool) -> None:
        self._update_state.update(value)

    # ---------- typed convenience setters ----------

    def set_name(self, key: COSName | str, value: str | None) -> None:
        if value is None:
            self.remove_item(key)
        else:
            self.set_item(key, COSName.get_pdf_name(value))

    def set_string(self, key: COSName | str, value: str | bytes | None) -> None:
        if value is None:
            self.remove_item(key)
        else:
            self.set_item(key, COSString(value))

    def set_int(self, key: COSName | str, value: int) -> None:
        self.set_item(key, COSInteger.get(value))

    def set_long(self, key: COSName | str, value: int) -> None:
        """Store an integer value under ``key``. Mirrors PDFBox ``setLong``."""
        self.set_item(key, COSInteger.get(value))

    def set_float(self, key: COSName | str, value: float) -> None:
        self.set_item(key, COSFloat(value))

    def set_boolean(self, key: COSName | str, value: bool) -> None:
        self.set_item(key, COSBoolean.get(value))

    def set_date(
        self,
        key: COSName | str,
        value: _dt.date | _dt.datetime | str | None,
    ) -> None:
        self.set_string(key, _format_pdf_date(value))

    def set_embedded_date(
        self,
        embedded: COSName | str,
        key: COSName | str,
        value: _dt.date | _dt.datetime | str | None,
    ) -> None:
        self.set_embedded_string(embedded, key, _format_pdf_date(value))

    def set_embedded_string(
        self,
        embedded: COSName | str,
        key: COSName | str,
        value: str | bytes | None,
    ) -> None:
        dictionary = self.get_cos_dictionary(embedded)
        if dictionary is None and value is not None:
            dictionary = COSDictionary()
            self.set_item(embedded, dictionary)
        if dictionary is not None:
            dictionary.set_string(key, value)

    def set_embedded_int(self, embedded: COSName | str, key: COSName | str, value: int) -> None:
        dictionary = self.get_cos_dictionary(embedded)
        if dictionary is None:
            dictionary = COSDictionary()
            self.set_item(embedded, dictionary)
        dictionary.set_int(key, value)

    def set_flag(self, key: COSName | str, bit_flag: int, value: bool) -> None:
        flags = self.get_int(key, 0)
        if value:
            flags |= bit_flag
        else:
            flags &= ~bit_flag
        self.set_int(key, flags)

    def get_flag(self, key: COSName | str, bit_flag: int) -> bool:
        return (self.get_int(key, 0) & bit_flag) == bit_flag

    # ---------- typed convenience getters ----------

    def get_string(self, key: COSName | str, default: str | None = None) -> str | None:
        """Return the entry as text when it is a ``COSString``.

        Mirrors PDFBox ``COSDictionary.getString`` (Java lines 718, 750):
        only a ``COSString`` is decoded; a ``COSName`` (or any other shape)
        falls back to ``default``. Use :meth:`get_name_as_string` when a
        name should also coerce to text.
        """
        v = self.get_dictionary_object(key)
        if isinstance(v, COSString):
            return v.get_string()
        return default

    def has_string(self, key: COSName | str) -> bool:
        """Return true when ``key`` resolves to a ``COSString``."""
        return isinstance(self.get_dictionary_object(key), COSString)

    def clear_string(self, key: COSName | str) -> None:
        self.clear_item(key)

    def get_name(self, key: COSName | str, default: str | None = None) -> str | None:
        v = self.get_dictionary_object(key)
        if isinstance(v, COSName):
            return v.name
        return default

    def get_name_as_string(
        self, key: COSName | str, default: str | None = None
    ) -> str | None:
        """Return a name-like value as text.

        Mirrors PDFBox ``COSDictionary.getNameAsString`` (Java lines 653,
        689): names return their PDF name, strings return their decoded
        string, and other shapes fall back to ``default``.
        """
        v = self.get_dictionary_object(key)
        if isinstance(v, COSName):
            return v.name
        if isinstance(v, COSString):
            return v.get_string()
        return default

    def has_name(self, key: COSName | str) -> bool:
        return isinstance(self.get_dictionary_object(key), COSName)

    def clear_name(self, key: COSName | str) -> None:
        self.clear_item(key)

    def get_int(
        self, key: COSName | str, default: int | COSName | str = -1, fallback: int = -1
    ) -> int:
        if isinstance(default, (COSName, str)):
            v = self.get_dictionary_object(key, default)
            default_value = fallback
        else:
            v = self.get_dictionary_object(key)
            default_value = default
        if isinstance(v, COSInteger):
            return ((v.value + 2**31) % 2**32) - 2**31
        if isinstance(v, COSFloat):
            return v.int_value()
        return default_value

    def has_int(self, key: COSName | str) -> bool:
        return isinstance(self.get_dictionary_object(key), (COSInteger, COSFloat))

    def clear_int(self, key: COSName | str) -> None:
        self.clear_item(key)

    def get_long(
        self, key: COSName | str, default: int | COSName | str = -1, fallback: int = -1
    ) -> int:
        """Return a numeric value as an integer, or ``default`` if absent.

        Python has a single unbounded ``int`` type, so this mirrors PDFBox's
        ``getLong`` contract while sharing the same COS storage as integers.
        """
        if isinstance(default, (COSName, str)):
            v = self.get_dictionary_object(key, default)
            default_value = fallback
        else:
            v = self.get_dictionary_object(key)
            default_value = default
        if isinstance(v, (COSInteger, COSFloat)):
            return v.long_value()
        return default_value

    def has_long(self, key: COSName | str) -> bool:
        return isinstance(self.get_dictionary_object(key), (COSInteger, COSFloat))

    def clear_long(self, key: COSName | str) -> None:
        self.clear_item(key)

    def get_float(
        self, key: COSName | str, default: float | COSName | str = -1.0, fallback: float = -1.0
    ) -> float:
        if isinstance(default, (COSName, str)):
            v = self.get_dictionary_object(key, default)
            default_value = fallback
        else:
            v = self.get_dictionary_object(key)
            default_value = default
        if isinstance(v, (COSInteger, COSFloat)):
            return float(v.value)
        return default_value

    def has_float(self, key: COSName | str) -> bool:
        return isinstance(self.get_dictionary_object(key), (COSInteger, COSFloat))

    def clear_float(self, key: COSName | str) -> None:
        self.clear_item(key)

    def get_boolean(
        self, key: COSName | str, default: bool | COSName | str = False, fallback: bool = False
    ) -> bool:
        if isinstance(default, (COSName, str)):
            v = self.get_dictionary_object(key, default)
            default_value = fallback
        else:
            v = self.get_dictionary_object(key)
            default_value = default
        if isinstance(v, COSBoolean):
            return v.value
        return default_value

    def has_boolean(self, key: COSName | str) -> bool:
        return isinstance(self.get_dictionary_object(key), COSBoolean)

    def clear_boolean(self, key: COSName | str) -> None:
        self.clear_item(key)

    def get_cos_dictionary(self, key: COSName | str) -> COSDictionary | None:
        """Return the resolved value as a ``COSDictionary`` when present.

        Mirrors PDFBox ``COSDictionary.getCOSDictionary`` while keeping the
        local snake_case API style.
        """
        v = self.get_dictionary_object(key)
        if isinstance(v, COSDictionary):
            return v
        return None

    def has_cos_dictionary(self, key: COSName | str) -> bool:
        return isinstance(self.get_dictionary_object(key), COSDictionary)

    def clear_cos_dictionary(self, key: COSName | str) -> None:
        self.clear_item(key)

    def get_cos_array(self, key: COSName | str) -> COSArray | None:
        """Return the resolved value as a ``COSArray`` when present.

        Mirrors PDFBox ``COSDictionary.getCOSArray`` while keeping the local
        snake_case API style.
        """
        v = self.get_dictionary_object(key)
        if isinstance(v, COSArray):
            return v
        return None

    def has_cos_array(self, key: COSName | str) -> bool:
        return isinstance(self.get_dictionary_object(key), COSArray)

    def clear_cos_array(self, key: COSName | str) -> None:
        self.clear_item(key)

    def as_unmodifiable_dictionary(self) -> COSDictionary:
        """Return a live, read-only view of this dictionary.

        Mirrors PDFBox ``asUnmodifiableDictionary``: the view shares the
        backing entries with the source dictionary, so later source mutations
        are visible through the view, while mutating the view raises.
        """
        return UnmodifiableCOSDictionary(self)

    # ---------- typed COS-object accessors ----------

    def get_cos_name(
        self, key: COSName | str, default: COSName | None = None
    ) -> COSName | None:
        """Return the resolved value as a ``COSName`` when present.

        Mirrors PDFBox ``COSDictionary.getCOSName`` (Java lines 522, 626):
        the two-arg overload returns ``default`` when the entry is absent
        or not a name.
        """
        v = self.get_dictionary_object(key)
        if isinstance(v, COSName):
            return v
        return default

    def get_cos_object(  # type: ignore[override]
        self, key: COSName | str | None = None
    ) -> COSObject | COSDictionary | None:
        """Two-mode accessor (Java overload collapse).

        * ``get_cos_object()`` — return ``self``, satisfying the
          ``COSObjectable`` contract (Java's inherited
          ``COSObjectable.getCOSObject()``).
        * ``get_cos_object(key)`` — return the raw entry as a
          ``COSObject`` indirect reference (Java line 539). Unlike
          ``get_dictionary_object``, this does **not** dereference — it
          exposes the indirect-reference holder itself.
        """
        if key is None:
            return self
        item = self.get_item(key)
        if isinstance(item, COSObject):
            return item
        return None

    def get_cos_stream(self, key: COSName | str) -> Any:
        """Return the resolved value as a ``COSStream`` when present.

        Mirrors PDFBox ``COSDictionary.getCOSStream`` (Java line 591).
        """
        # Local import to avoid a hard cos_dictionary→cos_stream cycle at
        # module load (COSStream subclasses COSDictionary).
        from .cos_stream import COSStream

        v = self.get_dictionary_object(key)
        if isinstance(v, COSStream):
            return v
        return None

    # ---------- date / embedded helpers ----------

    def get_date(
        self,
        key: COSName | str,
        default: _dt.datetime | None = None,
    ) -> _dt.datetime | None:
        """Return the entry parsed as a ``datetime`` or ``default``.

        Mirrors PDFBox ``COSDictionary.getDate`` (Java lines 797, 826).
        Returns ``default`` if the entry is absent, not a ``COSString``,
        or is not a parseable PDF date.
        """
        v = self.get_dictionary_object(key)
        if isinstance(v, COSString):
            parsed = _parse_pdf_date(v.get_string())
            if parsed is not None:
                return parsed
        return default

    def get_embedded_string(
        self,
        embedded: COSName | str,
        key: COSName | str,
        default: str | None = None,
    ) -> str | None:
        """Lookup ``key`` inside the dictionary stored under ``embedded``.

        Mirrors PDFBox ``COSDictionary.getEmbeddedString`` (Java lines
        770, 784).
        """
        dictionary = self.get_cos_dictionary(embedded)
        return dictionary.get_string(key, default) if dictionary is not None else default

    def get_embedded_int(
        self,
        embedded: COSName | str,
        key: COSName | str,
        default: int = -1,
    ) -> int:
        """Lookup ``key`` inside the dictionary stored under ``embedded``.

        Mirrors PDFBox ``COSDictionary.getEmbeddedInt`` (Java lines 933,
        947).
        """
        dictionary = self.get_cos_dictionary(embedded)
        return dictionary.get_int(key, default) if dictionary is not None else default

    def get_embedded_date(
        self,
        embedded: COSName | str,
        key: COSName | str,
        default: _dt.datetime | None = None,
    ) -> _dt.datetime | None:
        """Lookup a date entry inside the dictionary stored under
        ``embedded``. Mirrors PDFBox ``COSDictionary.getEmbeddedDate``
        (Java lines 856, 870).
        """
        dictionary = self.get_cos_dictionary(embedded)
        return dictionary.get_date(key, default) if dictionary is not None else default

    # ---------- iteration / paths / indirect-key bookkeeping ----------

    def for_each(
        self, action: Callable[[COSName, COSBase], None]
    ) -> None:
        """Apply ``action(name, value)`` to each entry in insertion order.

        Mirrors PDFBox ``COSDictionary.forEach`` (Java line 1248).
        """
        for k, v in self._items.items():
            action(k, v)

    def get_values(self) -> ValuesView[COSBase]:
        """Return all values in this dictionary.

        Mirrors PDFBox ``COSDictionary.getValues`` (Java line 1258).
        """
        return self._items.values()

    def get_object_from_path(self, obj_path: str) -> COSBase | None:
        """Walk a ``/``-separated path through nested dictionaries and
        arrays. Array indices appear as bare ``[k]`` segments where ``k``
        is the integer index. Mirrors PDFBox
        ``COSDictionary.getObjectFromPath`` (Java line 1315).
        """
        retval: COSBase | None = self
        for segment in obj_path.split("/"):
            if isinstance(retval, COSArray):
                idx = int(segment.replace("[", "").replace("]", ""))
                retval = retval.get_object(idx)
            elif isinstance(retval, COSDictionary):
                retval = retval.get_dictionary_object(segment)
            else:
                return None
        return retval

    def get_indirect_object_keys(
        self, indirect_objects: Collection[COSObjectKey] | None
    ) -> None:
        """Collect ``COSObjectKey``s for every indirect object reachable
        from this dictionary into ``indirect_objects``. Mirrors PDFBox
        ``COSDictionary.getIndirectObjectKeys`` (Java line 1454). Pass an
        already-populated collection to short-circuit on revisits.

        ``indirect_objects`` must support both ``__contains__`` and an
        ``add`` method (e.g. a ``set`` or PDFBox-compatible
        ``Collection`` proxy). ``None`` is a no-op for parity with
        upstream.
        """
        if indirect_objects is None:
            return
        # ``COSDictionary`` itself does not carry an indirect-object key
        # in pypdfbox (only ``COSObject`` does); the upstream short-circuit
        # on ``getKey() != null`` therefore reduces to the per-entry walk.
        parent_skip = (COSName.PARENT, COSName.get_pdf_name("P"))
        for entry_key, value in self._items.items():
            child: COSBase | None = value
            indirect_key: COSObjectKey | None = None
            if isinstance(child, COSObject):
                indirect_key = COSObjectKey(child.object_number, child.generation_number)
                if indirect_key in indirect_objects:
                    continue
                child = child.get_object()
            if isinstance(child, COSDictionary):
                # Skip /Parent and /P references to avoid infinite recursion.
                if entry_key not in parent_skip:
                    child.get_indirect_object_keys(indirect_objects)
            elif isinstance(child, COSArray):
                _array_get_indirect_object_keys(child, indirect_objects)
            elif indirect_key is not None:
                _add_to_collection(indirect_objects, indirect_key)

    def reset_imported_object_keys(self) -> None:
        """Reset all indirect-object keys reachable from this dictionary.

        Mirrors PDFBox ``COSDictionary.resetImportedObjectKeys`` (Java
        line 1514). Used when importing a page into another document to
        avoid colliding object numbers.
        """
        seen: set[COSObjectKey] = set()
        self.reset_object_keys(seen)
        seen.clear()

    def reset_object_keys(
        self, indirect_objects: Collection[COSObjectKey] | None
    ) -> Collection[COSObjectKey] | None:
        """Walk the dictionary graph clearing indirect-object keys.

        Mirrors PDFBox ``COSDictionary.resetObjectKeys`` (Java line 1529,
        PDFBOX-6203): clears this dictionary's own parser-stamped key
        first (short-circuiting when it was already visited), then every
        reachable ``COSObject`` reference key, so a subsequent save mints
        fresh contiguous keys instead of reusing imported ones. Returns
        ``indirect_objects`` (the same collection that was passed in) so
        callers can chain ``.clear()``.
        """
        if indirect_objects is None:
            return None
        self_key = self.get_key()
        if self_key is not None:
            if self_key in indirect_objects:
                return indirect_objects
            _add_to_collection(indirect_objects, self_key)
            self.set_key(None)
        parent_skip = (COSName.PARENT, COSName.get_pdf_name("P"))
        for entry_key, value in self._items.items():
            child: COSBase | None = value
            indirect_key: COSObjectKey | None = None
            # An already-cleared reference reports object number 0 —
            # upstream's null-key wrappers are skipped the same way.
            if isinstance(child, COSObject) and child.object_number > 0:
                indirect_key = COSObjectKey(child.object_number, child.generation_number)
                if indirect_key in indirect_objects:
                    continue
                child = child.get_object()
                value.set_key(None)
            if isinstance(child, COSDictionary):
                if entry_key not in parent_skip:
                    child.reset_object_keys(indirect_objects)
            elif isinstance(child, COSArray):
                _array_reset_object_keys(child, indirect_objects)
            elif indirect_key is not None:
                _add_to_collection(indirect_objects, indirect_key)
        return indirect_objects

    def to_string(self) -> str:
        """Return a deterministic structural string of this dictionary.

        Mirrors PDFBox ``COSDictionary.toString`` (Java line 1348).
        Detects cycles via the ``hash:`` placeholder. Aliased to
        ``__str__``.
        """
        try:
            return COSDictionary.get_dictionary_string(self, [])
        except Exception as exc:  # pragma: no cover - defensive parity
            return f"COSDictionary{{{exc!s}}}"

    @staticmethod
    def get_dictionary_string(base: COSBase | None, objs: list[COSBase]) -> str:
        """Internal helper used by :meth:`to_string` (mirrors the upstream
        ``private static getDictionaryString`` at Java line 1361). Tracks
        visited bases in ``objs`` to break cycles.
        """
        return _get_dictionary_string(base, objs)

    def __str__(self) -> str:
        return self.to_string()

    # ---------- visitor / Python protocols ----------

    def accept(self, visitor: ICOSVisitor) -> Any:
        return visitor.visit_from_dictionary(self)

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[COSName]:
        return iter(self._items)

    def __getitem__(self, key: COSName | str) -> COSBase:
        name = key if key.__class__ is COSName else _as_name(key)
        try:
            return self._items[name]
        except KeyError:
            raise KeyError(key) from None

    def __setitem__(self, key: COSName | str, value: COSBase) -> None:
        self.set_item(key, value)

    def __delitem__(self, key: COSName | str) -> None:
        name = _as_name(key)
        if name not in self._items:
            raise KeyError(key)
        del self._items[name]
        state = self._update_state
        if state._origin_document_state is not None:
            state.update()

    def __contains__(self, key: object) -> bool:
        if key.__class__ is COSName:
            return key in self._items
        if isinstance(key, (COSName, str)):
            return _as_name(key) in self._items
        return False

    def __repr__(self) -> str:
        body = ", ".join(f"{k!s}: {v!r}" for k, v in self._items.items())
        return f"COSDictionary({{{body}}})"


class UnmodifiableCOSDictionary(COSDictionary):
    """Live read-only ``COSDictionary`` view, matching PDFBox's wrapper."""

    def __init__(self, source: COSDictionary) -> None:
        super().__init__()
        self._items = source._items

    @staticmethod
    def _raise_read_only() -> NoReturn:
        raise TypeError("COSDictionary is unmodifiable")

    def set_item(self, key: COSName | str, value: COSBase | None) -> None:
        self._raise_read_only()

    def remove_item(self, key: COSName | str) -> COSBase | None:
        self._raise_read_only()

    def clear_item(self, key: COSName | str) -> None:
        self._raise_read_only()

    def clear(self) -> None:
        self._raise_read_only()

    def add_all(self, other: COSDictionary) -> None:
        self._raise_read_only()

    def set_name(self, key: COSName | str, value: str | None) -> None:
        self._raise_read_only()

    def set_string(self, key: COSName | str, value: str | bytes | None) -> None:
        self._raise_read_only()

    def set_int(self, key: COSName | str, value: int) -> None:
        self._raise_read_only()

    def set_long(self, key: COSName | str, value: int) -> None:
        self._raise_read_only()

    def set_float(self, key: COSName | str, value: float) -> None:
        self._raise_read_only()

    def set_boolean(self, key: COSName | str, value: bool) -> None:
        self._raise_read_only()

    def set_date(
        self,
        key: COSName | str,
        value: _dt.date | _dt.datetime | str | None,
    ) -> None:
        self._raise_read_only()

    def set_embedded_date(
        self,
        embedded: COSName | str,
        key: COSName | str,
        value: _dt.date | _dt.datetime | str | None,
    ) -> None:
        self._raise_read_only()

    def set_embedded_string(
        self,
        embedded: COSName | str,
        key: COSName | str,
        value: str | bytes | None,
    ) -> None:
        self._raise_read_only()

    def set_embedded_int(self, embedded: COSName | str, key: COSName | str, value: int) -> None:
        self._raise_read_only()

    def set_flag(self, key: COSName | str, bit_flag: int, value: bool) -> None:
        self._raise_read_only()

    def set_needs_to_be_updated(self, value: bool) -> None:
        self._raise_read_only()

    def __setitem__(self, key: COSName | str, value: COSBase) -> None:
        self._raise_read_only()

    def __delitem__(self, key: COSName | str) -> None:
        self._raise_read_only()
