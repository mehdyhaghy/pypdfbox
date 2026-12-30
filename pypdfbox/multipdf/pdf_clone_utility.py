import logging
from typing import TYPE_CHECKING

from pypdfbox.cos import (
    COSArray,
    COSBase,
    COSBoolean,
    COSDictionary,
    COSFloat,
    COSInteger,
    COSName,
    COSNull,
    COSObject,
    COSStream,
    COSString,
)
from pypdfbox.io import copy as io_copy

if TYPE_CHECKING:
    from pypdfbox.pdmodel.pd_document import PDDocument


_LOG = logging.getLogger(__name__)

# Exact leaf classes ``clone_cos_base_for_new_document`` returns unchanged.
# A leaf clones to itself, so memoising it (which is all the generic path
# does for one) cannot change any result; the cloner skips the memo for
# them. Subclasses are not in the set and take the generic path.
_LEAF_TYPES: frozenset[type] = frozenset(
    (COSBoolean, COSFloat, COSInteger, COSName, COSNull, COSString)
)

# Marks a dictionary clone whose entry loop has not started.
_UNSTARTED = object()


class PDFCloneUtility:
    """
    Utility class used to clone PDF objects from a source ``PDDocument``
    into a destination ``PDDocument`` while preserving the indirect-
    reference graph. Mirrors
    ``org.apache.pdfbox.multipdf.PDFCloneUtility``.

    The cloner keeps two side tables:

    - ``_cloned_version`` maps a source ``COSBase`` to its already-built
      destination clone, so cyclic / shared subgraphs collapse to a
      single clone in the destination.
    - ``_cloned_values`` is the set of *destination* clones; if the user
      hands one back to :meth:`clone_for_new_document` the cloner
      recognises it and returns it verbatim ("don't clone a clone").
    """

    def __init__(self, dest: PDDocument) -> None:
        self._destination = dest
        self._cloned_version: dict[int, COSBase] = {}
        self._cloned_values: set[int] = set()
        # The memo is keyed by ``id()``; keep every source alive for the
        # cloner's lifetime (as upstream's IdentityHashMap keys do), or a
        # freed source's id could be reused by a new object that would then
        # be handed the old clone.
        self._cloned_sources: list[COSBase] = []

    def get_destination(self) -> PDDocument:
        """Return the destination ``PDDocument`` this cloner targets.

        Mirrors ``PDFCloneUtility#getDestination`` (Java line 68)."""
        return self._destination

    def clone_for_new_document(self, base: COSBase | None) -> COSBase | None:
        """Deep-clone ``base`` for inclusion in :attr:`destination`.

        Already-cloned source objects short-circuit to their existing
        clone. If the caller passes back an already-produced clone, it
        is returned unchanged ("don't clone a clone").

        Mirrors ``PDFCloneUtility#cloneForNewDocument`` (Java line 84)."""
        if base is None:
            return None
        if base.__class__ in _LEAF_TYPES:
            return base
        # Identity-based lookup: COSDictionary defines __eq__ via the
        # default object identity, but to mirror Java's IdentityHashMap-
        # like semantics safely we key by id(). Two equal-but-distinct
        # COSDictionary instances must not collapse during cloning.
        key = id(base)
        existing = self._cloned_version.get(key)
        if existing is not None:
            return existing
        if key in self._cloned_values:
            # Don't clone a clone.
            return base
        cls = base.__class__
        # Exact-class shortcuts for the generic dispatch below; the
        # container cloners register ``base`` themselves.
        if cls is COSDictionary:
            retval: COSBase | None = self.clone_cos_dictionary(base)  # type: ignore[arg-type]
        elif cls is COSArray:
            retval = self.clone_cos_array(base)  # type: ignore[arg-type]
        else:
            if cls is COSObject:
                retval = self.clone_for_new_document(base.get_object())  # type: ignore[attr-defined]
            else:
                retval = self.clone_cos_base_for_new_document(base)
            if retval is None:
                return None
            self._cloned_version[key] = retval
            self._cloned_sources.append(base)
        self._cloned_values.add(id(retval))
        return retval

    def clone_cos_base_for_new_document(self, base: COSBase) -> COSBase | None:
        """Dispatch ``base`` to the type-specific cloner.

        Mirrors ``PDFCloneUtility#cloneCOSBaseForNewDocument`` (Java
        line 107). Visible (no leading underscore) so the parity audit
        recognises it as a 1:1 port of the upstream private helper."""
        if isinstance(base, COSObject):
            return self.clone_for_new_document(base.get_object())
        if isinstance(base, COSArray):
            return self.clone_cos_array(base)
        if isinstance(base, COSStream):
            return self.clone_cos_stream(base)
        if isinstance(base, COSDictionary):
            return self.clone_cos_dictionary(base)
        return base

    def clone_cos_array(self, array: COSArray) -> COSArray:
        """Clone a ``COSArray``.

        Mirrors ``PDFCloneUtility#cloneCOSArray`` (Java line 128).
        Self-references through indirect refs are detected via
        :meth:`has_self_reference` and rewritten to the new array."""
        new_array = COSArray()
        # DIVERGENCE (hardening): register the clone before iterating.
        # Upstream ``cloneCOSArray`` does NOT pre-register the in-progress
        # array clone (only ``cloneCOSDictionary`` / ``cloneCOSStream``
        # do), so an indirect cycle that loops back to an *array* ancestor
        # — ``A = [1, B]``, ``B = [ref->A]`` — recurses forever and
        # PDFBox 3.0.7 throws ``StackOverflowError`` (confirmed live via
        # oracle/probes/CloneArrayCycleOverflowProbe.java). Registering
        # here mirrors the dict/stream codepath, terminates the recursion,
        # and preserves the cycle shape — strictly more robust. ``has_self_
        # reference`` still handles the direct ``[ref->this-array]`` case.
        self._cloned_version[id(array)] = new_array
        self._cloned_sources.append(array)
        # A fresh array has no origin document state, so ``add`` reduces to
        # the list append done here directly.
        # Leaves and already-cloned values are resolved inline, exactly as
        # ``clone_for_new_document`` would resolve them.
        append = new_array._items.append
        clone = self.clone_for_new_document
        cloned_get = self._cloned_version.get
        leaf = _LEAF_TYPES
        for value in tuple(array._items):
            if value.__class__ in leaf:
                append(value)
                continue
            if (
                isinstance(value, COSObject)
                and value.get_object() is array
                and self.has_self_reference(array, value)
            ):
                append(new_array)
                continue
            cloned = cloned_get(id(value))
            if cloned is None:
                cloned = clone(value)
                if cloned is None:
                    continue
            append(cloned)
        return new_array

    def clone_cos_stream(self, stream: COSStream) -> COSStream:
        """Clone a ``COSStream``: copy raw body bytes and recurse over
        its dictionary entries.

        Mirrors ``PDFCloneUtility#cloneCOSStream`` (Java line 146)."""
        # Use the destination document's scratch file for the new stream
        # so its body bytes spill alongside the rest of the dest doc.
        cos_doc = self._destination.get_document()
        new_stream = COSStream(cos_doc.scratch_file)
        # Copy raw (still-encoded) body bytes verbatim — /Filter / /Length
        # come along via the dictionary copy below. Empty source streams
        # (no body set) skip the copy: ``create_raw_input_stream`` raises
        # ``OSError`` on an empty body, which would otherwise abort the
        # clone for a perfectly valid (header-only) stream object.
        if stream.has_data():
            # Streams of an encrypted source are deciphered on first decode;
            # the copy has no security handler, so undo the cipher now.
            stream.ensure_decrypted()
            with (
                stream.create_raw_input_stream() as src,
                new_stream.create_raw_output_stream() as dst,
            ):
                io_copy(src, dst)
        self._cloned_version[id(stream)] = new_stream
        self._cloned_sources.append(stream)
        for key, value in list(stream.entry_set()):
            if self.has_self_reference(stream, value):
                new_stream.set_item(key, new_stream)
            else:
                cloned = self.clone_for_new_document(value)
                if cloned is not None:
                    new_stream.set_item(key, cloned)
        return new_stream

    def clone_cos_dictionary(self, dictionary: COSDictionary) -> COSDictionary:
        """Clone a ``COSDictionary`` recursively.

        Mirrors ``PDFCloneUtility#cloneCOSDictionary`` (Java line 170).
        Self-references (a dict whose value resolves back to the dict
        itself) are rewritten to the new dictionary clone."""
        new_dictionary = COSDictionary()
        # Register the clone before iterating so cyclic references
        # encountered during recursion resolve to ``new_dictionary``.
        self._cloned_version[id(dictionary)] = new_dictionary
        self._cloned_sources.append(dictionary)
        self._clone_entries_into(dictionary, new_dictionary)
        return new_dictionary

    def _clone_entries_into(
        self, dictionary: COSDictionary, new_dictionary: COSDictionary
    ) -> None:
        """Fill the fresh ``new_dictionary`` with clones of ``dictionary``'s
        entries, in source order, as ``set_item`` per entry would.

        A fresh dictionary has no origin document state, so ``set_item``
        reduces to a plain map store. The map is built as a copy of the
        source map (which reuses the stored key hashes; ``COSName`` hashes
        in Python) with only the non-leaf values replaced, and is installed
        when complete. If a clone raises, the entries stored before the
        failing one are installed, exactly as per-entry ``set_item`` calls
        would have left them."""
        items = dictionary._items.copy()
        clone = self.clone_for_new_document
        cloned_get = self._cloned_version.get
        leaf = _LEAF_TYPES
        key: object = _UNSTARTED
        try:
            for key, value in list(dictionary.entry_set()):
                if value.__class__ in leaf:
                    continue
                if (
                    isinstance(value, COSObject)
                    and value.get_object() is dictionary
                    and self.has_self_reference(dictionary, value)
                ):
                    items[key] = new_dictionary
                    continue
                cloned = cloned_get(id(value))
                if cloned is None:
                    cloned = clone(value)
                    if cloned is None:
                        del items[key]
                        continue
                items[key] = cloned
        except BaseException:
            partial: dict[COSName, COSBase] = {}
            if key is not _UNSTARTED:
                for done_key, done_value in items.items():
                    if done_key is key:
                        break
                    partial[done_key] = done_value
            new_dictionary._items = partial
            raise
        new_dictionary._items = items

    # ---------- merge ----------

    def clone_merge(self, base: object, target: object) -> None:
        """Merge two ``COSObjectable``-like values by deep-cloning members.

        Mirrors ``PDFCloneUtility#cloneMerge`` (Java line 197). ``base``
        and ``target`` must expose ``get_cos_object()`` returning a
        ``COSBase``. ``None``-or-identical pairs are skipped."""
        if base is None or base is target:
            return
        source_cos = base.get_cos_object()  # type: ignore[attr-defined]
        target_cos = target.get_cos_object()  # type: ignore[attr-defined]
        if source_cos is target_cos:
            return
        self.clone_merge_cos_base(source_cos, target_cos, set())

    def clone_merge_cos_base(
        self,
        source: COSBase,
        target: COSBase,
        seen_pairs: set[tuple[int, int]] | None = None,
    ) -> None:
        """Merge ``source`` into ``target`` element-wise, deep-cloning
        the source side.

        Mirrors ``PDFCloneUtility#cloneMergeCOSBase`` (Java line 206).
        ``seen_pairs`` is a Python-side guard against pathological
        cycles between matching source/target subgraphs (Java relies on
        the recursion bottoming out via direct equality, but we make
        the cycle break explicit)."""
        if seen_pairs is None:
            seen_pairs = set()
        source_base: COSBase | None = (
            source.get_object() if isinstance(source, COSObject) else source
        )
        target_base: COSBase | None = (
            target.get_object() if isinstance(target, COSObject) else target
        )
        if source_base is None or target_base is None:
            return
        pair = (id(source_base), id(target_base))
        if pair in seen_pairs:
            return
        seen_pairs.add(pair)
        if isinstance(source_base, COSArray) and isinstance(target_base, COSArray):
            for i in range(source_base.size()):
                cloned = self.clone_for_new_document(source_base.get(i))
                if cloned is not None:
                    target_base.add(cloned)
        elif isinstance(source_base, COSDictionary) and isinstance(
            target_base, COSDictionary
        ):
            for key, value in list(source_base.entry_set()):
                existing = target_base.get_item(key)
                if existing is not None:
                    # Both sides present — recurse into the pair so nested
                    # dictionaries/arrays are merged element-wise (upstream
                    # ``cloneMerge`` skips a value that is the target itself).
                    if value is not existing:
                        self.clone_merge_cos_base(value, existing, seen_pairs)
                else:
                    cloned = self.clone_for_new_document(value)
                    if cloned is not None:
                        target_base.set_item(key, cloned)

    # ---------- self-reference detection ----------

    @staticmethod
    def has_self_reference(parent: COSBase, value: COSBase) -> bool:
        """``True`` when ``value`` is an indirect reference whose
        resolved target is ``parent`` itself.

        Mirrors ``PDFCloneUtility#hasSelfReference`` (Java line 247).
        Guards the cloners against infinite recursion through
        pathological self-pointing dictionaries (PDFBOX-4477 family)."""
        if isinstance(value, COSObject):
            actual = value.get_object()
            if actual is parent:
                _LOG.warning(
                    "%s object has a reference to itself: %s %s R",
                    type(parent).__name__,
                    value.get_object_number(),
                    value.get_generation_number(),
                )
                return True
        return False

    # ---------- private back-compat shims ----------
    #
    # Several existing callers (pdf_merger_utility.py, prior wave tests)
    # reach into ``_clone_merge_cos_base`` / ``_has_self_reference`` /
    # ``_clone_cos_*`` directly. Keep these names alive as thin pass-
    # throughs so the rename to public, parity-visible methods does not
    # break those callers.

    def _clone_cos_base_for_new_document(self, base: COSBase) -> COSBase | None:
        return self.clone_cos_base_for_new_document(base)

    def _clone_cos_array(self, array: COSArray) -> COSArray:
        return self.clone_cos_array(array)

    def _clone_cos_stream(self, stream: COSStream) -> COSStream:
        return self.clone_cos_stream(stream)

    def _clone_cos_dictionary(self, dictionary: COSDictionary) -> COSDictionary:
        return self.clone_cos_dictionary(dictionary)

    def _clone_merge_cos_base(
        self,
        source: COSBase,
        target: COSBase,
        seen_pairs: set[tuple[int, int]] | None = None,
    ) -> None:
        self.clone_merge_cos_base(source, target, seen_pairs)

    @staticmethod
    def _has_self_reference(parent: COSBase, value: COSBase) -> bool:
        return PDFCloneUtility.has_self_reference(parent, value)
