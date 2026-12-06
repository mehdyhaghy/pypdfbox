from pypdfbox.cos import COSBase, COSDictionary, COSName, COSStream

from .pd_appearance_stream import PDAppearanceStream


class PDAppearanceEntry:
    """
    An entry in an appearance dictionary. Mirrors
    ``org.apache.pdfbox.pdmodel.interactive.annotation.PDAppearanceEntry``.

    Per PDF 32000-1:2008 §12.5.5 an appearance entry is *either*:

    - a single appearance stream (``COSStream``) — a "direct" appearance, or
    - an appearance subdictionary (``COSDictionary``) mapping a state name
      (e.g. ``/On``, ``/Off``, ``/Yes``) to a per-state appearance stream.

    The wrapper inspects the COS object's runtime type to dispatch
    :meth:`is_stream` vs :meth:`is_sub_dictionary`. Note that ``COSStream``
    extends ``COSDictionary``, so the stream check must come *first*.
    """

    def __init__(self, entry: COSBase | None = None) -> None:
        if entry is not None and not isinstance(entry, (COSStream, COSDictionary)):
            raise TypeError(
                "PDAppearanceEntry requires a COSStream, COSDictionary, or None; "
                f"got {type(entry).__name__}"
            )
        self._entry: COSStream | COSDictionary | None = entry

    def get_cos_object(self) -> COSBase:
        if self._entry is None:
            raise ValueError("PDAppearanceEntry has no underlying COS object")
        return self._entry

    def is_stream(self) -> bool:
        """True when this entry is an appearance stream."""
        return isinstance(self._entry, COSStream)

    def is_sub_dictionary(self) -> bool:
        """True when this entry is an appearance subdictionary (state-mapped)."""
        return isinstance(self._entry, COSDictionary) and not isinstance(
            self._entry, COSStream
        )

    def is_empty(self) -> bool:
        """True when this entry has no usable appearance content.

        Returns True when the entry is ``None`` or when it is a
        subdictionary whose state mapping yields no streams (e.g. the
        ``/N`` placeholder seeded by :class:`PDAppearanceDictionary`'s
        no-arg constructor, or the PDFBOX-1599 file whose only entries
        are ``/null``). A direct stream entry is never empty.
        """
        if self._entry is None:
            return True
        if isinstance(self._entry, COSStream):
            return False
        # Subdictionary: check whether any value is a COSStream.
        for name in self._entry.key_set():
            if isinstance(self._entry.get_dictionary_object(name), COSStream):
                return False
        return True

    def get_appearance_stream(self) -> PDAppearanceStream | None:
        """Return the wrapped appearance stream.

        Raises ``ValueError`` (mirrors upstream's ``IllegalStateException``)
        when this entry is a subdictionary instead of a stream.
        """
        if self._entry is None:
            return None
        if not self.is_stream():
            raise ValueError("This entry is not an appearance stream")
        assert isinstance(self._entry, COSStream)
        return PDAppearanceStream(self._entry)

    def get_sub_dictionary(self) -> dict[str, PDAppearanceStream]:
        """Return the state -> appearance-stream mapping.

        Raises ``ValueError`` (mirrors upstream's ``IllegalStateException``)
        when this entry is a single stream instead of a subdictionary.
        Non-stream values are skipped — matches upstream's PDFBOX-1599
        guard against a ``/null`` value among the state entries.
        """
        if not self.is_sub_dictionary():
            raise ValueError("This entry is not an appearance subdictionary")
        assert isinstance(self._entry, COSDictionary)
        found: list[tuple[COSName, COSStream]] = []
        for name in self._entry.key_set():
            value = self._entry.get_dictionary_object(name)
            if isinstance(value, COSStream):
                found.append((name, value))
        # Upstream collects the states into a ``HashMap``, so callers that take
        # the "first" non-Off state (``PDCheckBox.getOnValue``,
        # ``PDButton.getOnValueForWidget``) see the HashMap iteration order,
        # not the dictionary order. Reproduce it.
        out: dict[str, PDAppearanceStream] = {}
        for name, value in _java_hash_map_order(found):
            out[name.get_name()] = PDAppearanceStream(value)
        return out


def _java_hash_map_order(
    entries: list[tuple[COSName, COSStream]],
) -> list[tuple[COSName, COSStream]]:
    """Order ``entries`` (distinct keys, in insertion order) the way a
    ``java.util.HashMap<COSName, ?>`` filled in that order iterates them:
    by bucket ``(h ^ (h >>> 16)) & (capacity - 1)``, insertion order within a
    bucket. ``COSName.hashCode()`` is ``Arrays.hashCode(byte[])`` over the
    name bytes (signed); the table starts at 16 buckets and doubles once the
    size exceeds three quarters of the capacity."""
    capacity = 16
    while len(entries) > capacity * 3 // 4:
        capacity *= 2

    def bucket(name: COSName) -> int:
        h = 1
        for b in name.get_bytes():
            h = (31 * h + (b - 256 if b > 127 else b)) & 0xFFFFFFFF
        return (h ^ (h >> 16)) & (capacity - 1)

    return sorted(entries, key=lambda item: bucket(item[0]))


__all__ = ["PDAppearanceEntry"]
