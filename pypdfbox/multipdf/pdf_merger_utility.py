import enum
import logging
import os
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, BinaryIO, Union

from pypdfbox.cos import (
    COSArray,
    COSBase,
    COSBoolean,
    COSDictionary,
    COSName,
    COSNull,
    COSNumber,
    COSObject,
    COSStream,
    COSString,
)
from pypdfbox.io import RandomAccessRead

from .pdf_clone_utility import PDFCloneUtility


class _HashAbort(Exception):
    """Sentinel raised inside :func:`_hash_cos` when a value cannot be
    hashed (cycle, unsupported leaf). Caught by the optimize-mode
    resource cache to skip the affected entry rather than poison the
    digest."""


def _hash_cos(
    value: object,
    hasher: Any,
    seen: set[int],
) -> None:
    """Recursively fold ``value``'s canonical COS representation into
    ``hasher`` (an ``hashlib`` digest builder). Cycles raise
    :class:`_HashAbort` so callers can mark the value un-hashable.

    Used only by the optimize-mode cross-document resource deduplicator;
    we deliberately keep this private to the merger module so we don't
    paint ourselves into a corner with a "canonical hash" public API.
    """
    if value is None:
        hasher.update(b"\x00null")
        return
    if isinstance(value, COSObject):
        _hash_cos(value.get_object(), hasher, seen)
        return
    if isinstance(value, COSNull):
        hasher.update(b"\x00null")
        return
    if isinstance(value, COSBoolean):
        hasher.update(b"\x01" + (b"T" if value.get_value() else b"F"))
        return
    if isinstance(value, COSNumber):
        # Stable text form — ints round-trip exactly; floats use a
        # fixed-precision repr so 1.0 vs 1.000 both hash the same.
        hasher.update(b"\x02")
        # ``isinstance(value, type(value))`` is a tautology kept as a 1:1
        # parity anchor with upstream's ``case COSNumber`` switch arm in
        # the Java ICOSVisitor; the False side is therefore unreachable
        # by construction.
        if isinstance(value, type(value)):  # pragma: no branch
            n = value.int_value() if hasattr(value, "int_value") else 0
            f = value.float_value() if hasattr(value, "float_value") else 0.0
            if float(n) == f:
                hasher.update(str(int(n)).encode("ascii"))
            else:
                hasher.update(f"{f:.10g}".encode("ascii"))
        return
    if isinstance(value, COSName):
        hasher.update(b"\x03")
        nm = value.get_name()
        hasher.update(nm.encode("utf-8"))
        return
    if isinstance(value, COSString):
        hasher.update(b"\x04")
        hasher.update(bytes(value.get_bytes()))
        return
    if isinstance(value, COSStream):
        if id(value) in seen:
            raise _HashAbort
        seen.add(id(value))
        hasher.update(b"\x06stream{")
        for key in sorted(
            (k.get_name() for k in value.key_set()), key=lambda s: s
        ):
            hasher.update(b"\x07")
            hasher.update(key.encode("utf-8"))
            hasher.update(b"=")
            sub = value.get_item(COSName.get_pdf_name(key))
            _hash_cos(sub, hasher, seen)
        hasher.update(b"}")
        if value.has_data():
            try:
                value.ensure_decrypted()
                with value.create_raw_input_stream() as body:
                    while True:
                        chunk = body.read(64 * 1024)
                        if not chunk:
                            break
                        hasher.update(chunk)
            except Exception as exc:
                raise _HashAbort from exc
        return
    if isinstance(value, COSDictionary):
        if id(value) in seen:
            raise _HashAbort
        seen.add(id(value))
        hasher.update(b"\x08dict{")
        for key in sorted(
            (k.get_name() for k in value.key_set()), key=lambda s: s
        ):
            hasher.update(b"\x07")
            hasher.update(key.encode("utf-8"))
            hasher.update(b"=")
            sub = value.get_item(COSName.get_pdf_name(key))
            _hash_cos(sub, hasher, seen)
        hasher.update(b"}")
        return
    if isinstance(value, COSArray):
        if id(value) in seen:
            raise _HashAbort
        seen.add(id(value))
        hasher.update(b"\x09array[")
        for i in range(value.size()):
            _hash_cos(value.get(i), hasher, seen)
            hasher.update(b",")
        hasher.update(b"]")
        return
    # Unknown leaf — abort so the caller skips this entry rather than
    # over-coalescing distinct objects.
    raise _HashAbort

if TYPE_CHECKING:
    from pypdfbox.pdmodel.pd_document import PDDocument


_LOG = logging.getLogger(__name__)


# ---------- COSName cache ----------

_FIELDS: COSName = COSName.get_pdf_name("Fields")
_T: COSName = COSName.get_pdf_name("T")
_ACRO_FORM: COSName = COSName.get_pdf_name("AcroForm")
_NAMES: COSName = COSName.get_pdf_name("Names")
_DESTS: COSName = COSName.get_pdf_name("Dests")
_THREADS: COSName = COSName.get_pdf_name("Threads")
_ID_TREE: COSName = COSName.get_pdf_name("IDTree")
_OUTLINES: COSName = COSName.get_pdf_name("Outlines")
_PAGE_LAYOUT: COSName = COSName.get_pdf_name("PageLayout")
_PAGE_LABELS: COSName = COSName.get_pdf_name("PageLabels")
_NUMS: COSName = COSName.get_pdf_name("Nums")
_METADATA: COSName = COSName.get_pdf_name("Metadata")
_OC_PROPERTIES: COSName = COSName.get_pdf_name("OCProperties")
_LANG: COSName = COSName.get_pdf_name("Lang")
_VIEWER_PREFS: COSName = COSName.get_pdf_name("ViewerPreferences")
_FILTER: COSName = COSName.get_pdf_name("Filter")
_LENGTH: COSName = COSName.get_pdf_name("Length")
_PARENT: COSName = COSName.get_pdf_name("Parent")
_STRUCT_PARENTS: COSName = COSName.get_pdf_name("StructParents")
_STRUCT_PARENT: COSName = COSName.get_pdf_name("StructParent")
_PREV: COSName = COSName.get_pdf_name("Prev")
_NEXT: COSName = COSName.get_pdf_name("Next")
_FIRST: COSName = COSName.get_pdf_name("First")
_LAST: COSName = COSName.get_pdf_name("Last")
_RESOURCES: COSName = COSName.get_pdf_name("Resources")
_TYPE: COSName = COSName.get_pdf_name("Type")
_PAGE: COSName = COSName.get_pdf_name("Page")
_OPEN_ACTION: COSName = COSName.get_pdf_name("OpenAction")
_OUTPUT_INTENTS: COSName = COSName.get_pdf_name("OutputIntents")
_STRUCT_TREE_ROOT: COSName = COSName.get_pdf_name("StructTreeRoot")
_PARENT_TREE: COSName = COSName.get_pdf_name("ParentTree")
_PARENT_TREE_NEXT_KEY: COSName = COSName.get_pdf_name("ParentTreeNextKey")
_ROLE_MAP: COSName = COSName.get_pdf_name("RoleMap")
_K: COSName = COSName.get_pdf_name("K")
_S: COSName = COSName.get_pdf_name("S")
_P: COSName = COSName.get_pdf_name("P")
_PG: COSName = COSName.get_pdf_name("Pg")
_OBJ: COSName = COSName.get_pdf_name("Obj")
_KIDS: COSName = COSName.get_pdf_name("Kids")
_NAMES_TREE: COSName = COSName.get_pdf_name("Names")
_DOCUMENT: COSName = COSName.get_pdf_name("Document")
_PART: COSName = COSName.get_pdf_name("Part")
_ANNOTS: COSName = COSName.get_pdf_name("Annots")


# ---------- enums ----------


@enum.unique
class DocumentMergeMode(enum.Enum):
    """Mirrors ``PDFMergerUtility.DocumentMergeMode``.

    ``OPTIMIZE_RESOURCES_MODE`` clones each source page through a shared
    :class:`PDFCloneUtility` whose identity table coalesces equivalent
    resources (fonts, XObjects, ColorSpaces, ExtGStates, Patterns,
    Shadings, Properties) across every source page — mirroring upstream
    ``optimizedMergeDocuments``. Document-level catalog substructures
    (``/AcroForm``, ``/Outlines``, ``/Names`` ...) are NOT merged in
    this mode; use :data:`PDFBOX_LEGACY_MODE` when they are needed.
    """

    OPTIMIZE_RESOURCES_MODE = "OPTIMIZE_RESOURCES_MODE"
    PDFBOX_LEGACY_MODE = "PDFBOX_LEGACY_MODE"


@enum.unique
class AcroFormMergeMode(enum.Enum):
    """Mirrors ``PDFMergerUtility.AcroFormMergeMode``."""

    JOIN_FORM_FIELDS_MODE = "JOIN_FORM_FIELDS_MODE"
    PDFBOX_LEGACY_MODE = "PDFBOX_LEGACY_MODE"


_DocumentMergeModeT = DocumentMergeMode
_AcroFormMergeModeT = AcroFormMergeMode


# Convenience aliases mirroring upstream's nested "static final" naming so
# ``PDFMergerUtility.DocumentMergeMode.PDFBOX_LEGACY_MODE`` etc. line up.
SourceLike = Union[
    str,
    "os.PathLike[str]",
    BinaryIO,
    "PDDocument",
    RandomAccessRead,
    bytes,
    bytearray,
    memoryview,
]


# ---------- the utility ----------


class PDFMergerUtility:
    """Append the contents of one PDF to another. Mirrors
    ``org.apache.pdfbox.multipdf.PDFMergerUtility``.

    Source documents may be added as file paths, already-opened
    :class:`PDDocument` instances, or file-like binary streams. The
    destination is configured with :meth:`set_destination_file_name` or
    :meth:`set_destination_stream` (one or the other — :meth:`merge_documents`
    raises if neither is set). Page-tree concatenation is performed by
    deep-cloning each source into the destination via :class:`PDFCloneUtility`,
    so the resulting object graph is fully self-contained.

    The content of the source documents is taken over as it is, including
    active content: the document-level JavaScript of the name dictionary, the
    open action if the destination document has none, and the actions of pages,
    annotations and form fields. When documents from different sources are
    merged, the active content of one source applies to the whole merged
    document. Remove it from a source document before merging if that is not
    wanted.

    **Scope notes** (see ``CHANGES.md`` for upstream divergences):

    - Page tree, ``/AcroForm`` fields (with name-uniquification), document
      outlines, ``/Names`` / legacy ``/Dests``, ``/PageLabels`` (with index
      shift), ``/Threads``, ``/Metadata``, ``/OCProperties``, ``/PageMode``,
      ``/Lang``, ``/ViewerPreferences``, document information, and the PDF
      version are merged.
    - Structure-tree merging is supported. ``/StructTreeRoot`` is cloned
      into the destination, ``/ParentTree`` keys are re-keyed by the
      destination's ``/ParentTreeNextKey`` so source/dest never collide,
      ``/StructParents`` on imported pages and ``/StructParent`` on
      imported annotations are bumped by the same offset, ``/IDTree``
      entries are folded in (a duplicated id logs a warning and the
      source entry is dropped, mirroring upstream), and ``/RoleMap`` is
      overlaid (dest wins on conflict). When the destination has no
      tree but a source does, a fresh empty ``/StructTreeRoot`` is
      created on the destination so the source tree can be cloned in.
    - ``OPTIMIZE_RESOURCES_MODE`` clones pages through a shared
      :class:`PDFCloneUtility`; entries under each page's ``/Resources``
      sub-dicts (``/Font``, ``/XObject``, etc.) are cross-document
      deduplicated via a SHA-256 canonical-form cache.
    - Dynamic XFA documents are rejected.
    """

    # Upstream-named nested type aliases — pypdfbox callers typically import
    # these from the module directly, but mirroring the nested form keeps
    # ports of upstream code lexically intact.
    DocumentMergeMode = DocumentMergeMode
    AcroFormMergeMode = AcroFormMergeMode

    def __init__(self) -> None:
        self._sources: list[Any] = []
        self._destination_file_name: str | os.PathLike[str] | None = None
        self._destination_stream: BinaryIO | None = None
        self._destination_document_information: Any = None
        self._destination_metadata: Any = None
        self._ignore_acro_form_errors: bool = False
        self._document_merge_mode: DocumentMergeMode = (
            DocumentMergeMode.PDFBOX_LEGACY_MODE
        )
        self._acro_form_merge_mode: AcroFormMergeMode = (
            AcroFormMergeMode.PDFBOX_LEGACY_MODE
        )
        # Counter used by AcroForm legacy uniquification — preserved
        # across consecutive ``append_document`` calls so a multi-source
        # merge keeps generating fresh ``dummyFieldName`` suffixes.
        self._next_field_num: int = 1
        # Stream-cache creation function for newly-created destination
        # documents. Recorded only — destination ``PDDocument`` construction
        # in this port does not yet thread the function through (mirrors
        # upstream's ``mergeDocuments(StreamCacheCreateFunction)`` overload
        # signature; see ``CHANGES.md``).
        self._stream_cache_create_function: Any = None
        # Compression parameters — same advisory-only treatment as the
        # stream-cache function above.
        self._compress_parameters: Any = None
        # Cache of the destination /ParentTree flattened map across successive
        # append_document() calls. Stored as ``(dest_struct_root_cos, map)``.
        # After _finish_struct_tree_merge writes the rebuilt tree, the very map
        # it wrote is the next append's starting map, so we avoid re-flattening
        # the growing tree on every append (which was O(M^2) across M sources).
        # Keyed by the *identity* of the destination StructTreeRoot COS dict;
        # a different destination invalidates the cache automatically.
        self._parent_tree_map_cache: tuple[COSBase, dict[int, COSBase]] | None = (
            None
        )

    # ---------- properties / config ----------

    def get_document_merge_mode(self) -> _DocumentMergeModeT:
        return self._document_merge_mode

    def set_document_merge_mode(self, mode: _DocumentMergeModeT) -> None:
        self._document_merge_mode = mode

    # Property-style aliases — Python flavour of upstream's getter/setter
    # pairs. Upstream test ports occasionally rely on bean-style access.
    @property
    def document_merge_mode_property(self) -> _DocumentMergeModeT:
        return self._document_merge_mode

    @document_merge_mode_property.setter
    def document_merge_mode_property(self, mode: _DocumentMergeModeT) -> None:
        self._document_merge_mode = mode

    def get_acro_form_merge_mode(self) -> _AcroFormMergeModeT:
        return self._acro_form_merge_mode

    def set_acro_form_merge_mode(self, mode: _AcroFormMergeModeT) -> None:
        self._acro_form_merge_mode = mode

    @property
    def acro_form_merge_mode_property(self) -> _AcroFormMergeModeT:
        return self._acro_form_merge_mode

    @acro_form_merge_mode_property.setter
    def acro_form_merge_mode_property(self, mode: _AcroFormMergeModeT) -> None:
        self._acro_form_merge_mode = mode

    def is_ignore_acro_form_errors(self) -> bool:
        return self._ignore_acro_form_errors

    def set_ignore_acro_form_errors(self, value: bool) -> None:
        self._ignore_acro_form_errors = bool(value)

    def get_destination_file_name(self) -> str | os.PathLike[str] | None:
        return self._destination_file_name

    def set_destination_file_name(
        self, destination: str | os.PathLike[str]
    ) -> None:
        self._destination_file_name = destination

    def get_destination_stream(self) -> BinaryIO | None:
        return self._destination_stream

    def set_destination_stream(self, stream: BinaryIO) -> None:
        self._destination_stream = stream

    def get_destination_document_information(self) -> Any:
        return self._destination_document_information

    def set_destination_document_information(self, info: Any) -> None:
        self._destination_document_information = info

    def get_destination_metadata(self) -> Any:
        return self._destination_metadata

    def set_destination_metadata(self, metadata: Any) -> None:
        self._destination_metadata = metadata

    def get_stream_cache_create_function(self) -> Any:
        """Return the stream-cache creation function staged for destination
        document construction. Mirrors the upstream
        ``mergeDocuments(StreamCacheCreateFunction)`` overload signature —
        recorded but advisory in this port (see ``CHANGES.md``)."""
        return self._stream_cache_create_function

    def set_stream_cache_create_function(self, fn: Any) -> None:
        """Stage a stream-cache creation function for the next merge run.
        Recorded only — destination ``PDDocument`` construction in this
        port does not yet thread the function through (see
        ``CHANGES.md``)."""
        self._stream_cache_create_function = fn

    def get_compress_parameters(self) -> Any:
        """Return the compression parameters staged for destination
        ``PDDocument.save``. Mirrors upstream's
        ``mergeDocuments(StreamCacheCreateFunction, CompressParameters)``
        overload signature — recorded but advisory in this port."""
        return self._compress_parameters

    def set_compress_parameters(self, params: Any) -> None:
        """Stage compression parameters for the next merge run. Recorded
        only — see ``CHANGES.md``."""
        self._compress_parameters = params

    # ---------- source management ----------

    def add_source(self, source: SourceLike) -> None:
        """Add a source document. Accepts a file path, an already-opened
        :class:`PDDocument`, a :class:`RandomAccessRead`, raw bytes-like
        data, or a binary stream.
        """
        self._sources.append(source)

    def add_sources(self, sources: Iterable[SourceLike]) -> None:
        if isinstance(
            sources, (str, os.PathLike, bytes, bytearray, memoryview)
        ) or callable(getattr(sources, "read", None)):
            raise TypeError(
                "PDFMergerUtility.add_sources expected an iterable of sources; "
                f"got a single {type(sources).__name__}. Use add_source(...) "
                "for one source."
            )
        for src in sources:
            self.add_source(src)

    def get_sources(self) -> list[Any]:
        return list(self._sources)

    # Upstream offers an overloaded ``setDestination(File | OutputStream)``;
    # this convenience routes either flavour to the right backing field.
    def set_destination(
        self, destination: str | os.PathLike[str] | BinaryIO
    ) -> None:
        """Set the merge destination.

        Routes path-like inputs to :meth:`set_destination_file_name` and
        binary streams (any object with a ``write`` method) to
        :meth:`set_destination_stream`. Mirrors upstream's overloaded
        ``setDestination``.
        """
        if isinstance(destination, (str, os.PathLike)):
            self.set_destination_file_name(destination)
            return
        if hasattr(destination, "write"):
            self.set_destination_stream(destination)
            return
        raise TypeError(
            f"unsupported destination type: {type(destination).__name__}"
        )

    # ---------- merge entry points ----------

    def merge_documents(
        self,
        memory_usage_setting: Any = None,
        stream_cache_create_function: Any = None,
        compress_parameters: Any = None,
    ) -> None:
        """Run the merge.

        Mirrors upstream's three overloads:

        - ``mergeDocuments()`` (no-args) — default behaviour;
        - ``mergeDocuments(StreamCacheCreateFunction)`` — stages the
          stream-cache function via :meth:`set_stream_cache_create_function`
          for the duration of this run;
        - ``mergeDocuments(StreamCacheCreateFunction, CompressParameters)``
          — also stages compression parameters via
          :meth:`set_compress_parameters`.

        ``memory_usage_setting``, ``stream_cache_create_function``, and
        ``compress_parameters`` are accepted for upstream signature parity
        but currently ignored at the merge level (see ``CHANGES.md``).
        Passing one of the latter two also flips the corresponding setter
        so callers reading back via the getters see the staged value.
        """
        del memory_usage_setting  # parity placeholder — see docstring
        if stream_cache_create_function is not None:
            self.set_stream_cache_create_function(stream_cache_create_function)
        if compress_parameters is not None:
            self.set_compress_parameters(compress_parameters)
        if self._document_merge_mode == DocumentMergeMode.OPTIMIZE_RESOURCES_MODE:
            self.optimized_merge_documents(
                self._stream_cache_create_function, self._compress_parameters
            )
            return
        self.legacy_merge_documents(
            self._stream_cache_create_function, self._compress_parameters
        )

    def merge_documents_random_access_read(
        self,
        sources: Iterable[RandomAccessRead],
        memory_usage_setting: Any = None,
        stream_cache_create_function: Any = None,
        compress_parameters: Any = None,
    ) -> None:
        """Merge a sequence of :class:`RandomAccessRead` sources into the
        configured destination.

        Mirrors upstream ``PDFMergerUtility.mergeDocumentsRandomAccessRead``.
        Each :class:`RandomAccessRead` is registered as a source via
        :meth:`add_source` and the merge is then driven through the same
        :meth:`merge_documents` path. Sources passed in by the caller stay
        owned by the caller — the merger does NOT call ``close()`` on
        them, mirroring upstream's contract that
        ``RandomAccessRead`` ownership belongs to the caller.

        ``memory_usage_setting``, ``stream_cache_create_function``, and
        ``compress_parameters`` are accepted for upstream signature parity
        but are currently ignored at the merge level (see ``CHANGES.md``).
        Passing the latter two also stages the value on this instance so
        callers reading back via the getters see the staged value.
        """
        del memory_usage_setting  # parity placeholder — see docstring
        for src in sources:
            if not isinstance(src, RandomAccessRead):
                raise TypeError(
                    "merge_documents_random_access_read: every source must "
                    "be a RandomAccessRead instance; got "
                    f"{type(src).__name__}"
                )
            self.add_source(src)
        self.merge_documents(
            stream_cache_create_function=stream_cache_create_function,
            compress_parameters=compress_parameters,
        )

    def legacy_merge_documents(
        self,
        stream_cache_create_function: Any = None,
        compress_parameters: Any = None,
    ) -> None:
        """Legacy merge implementation. Mirrors upstream
        ``legacyMergeDocuments(StreamCacheCreateFunction, CompressParameters)``
        — both arguments are advisory in this port (recorded via setters
        but not threaded through ``PDDocument`` construction or ``save``;
        see ``CHANGES.md``)."""
        if stream_cache_create_function is not None:
            self.set_stream_cache_create_function(stream_cache_create_function)
        if compress_parameters is not None:
            self.set_compress_parameters(compress_parameters)
        self._legacy_merge_documents_impl()

    def optimized_merge_documents(
        self,
        stream_cache_create_function: Any = None,
        compress_parameters: Any = None,
    ) -> None:
        """Mirror of upstream ``optimizedMergeDocuments``.

        Each source page is cloned through a *shared* :class:`PDFCloneUtility`
        whose identity table coalesces structurally identical resources
        (fonts, XObjects, ColorSpaces, ExtGStates, Patterns, Shadings)
        across every source page — when two pages reference the same
        source font object, the destination gets a single shared clone.

        Unlike :meth:`legacy_merge_documents`, this path does NOT merge
        document-level structures (``/AcroForm``, ``/Outlines``, ``/Names``,
        ``/StructTreeRoot``, ``/PageLabels``, ``/Metadata`` etc.) and does
        not apply :meth:`set_destination_document_information` or
        :meth:`set_destination_metadata`. Mirrors upstream behaviour —
        callers that need those substructures should use the legacy path.
        """
        if stream_cache_create_function is not None:
            self.set_stream_cache_create_function(stream_cache_create_function)
        if compress_parameters is not None:
            self.set_compress_parameters(compress_parameters)
        self._optimized_merge_documents_impl()

    def _optimized_merge_documents_impl(self) -> None:
        """Page-only merge with cross-document resource dedup.

        Mirrors upstream ``optimizedMergeDocuments`` (Java line 375).
        A single :class:`PDFCloneUtility` is reused across every source
        document so its identity table (``_cloned_version``) coalesces
        repeated references to the same source object into one clone in
        the destination. To strengthen that across *different* source
        documents — where Python ``id()`` keys cannot collapse two
        distinct-but-equivalent fonts — a content-hash side-table maps
        the canonical SHA-256 of each cloned resource entry to the
        clone, so a second source page asking for the same font / image
        bytes points at the already-present destination clone.
        """
        # PDFBOX-6299: validate the destination before the empty-source check.
        if self._destination_file_name is None and self._destination_stream is None:
            raise ValueError(
                "Either set_destination_file_name(...) or set_destination_stream(...) "
                "must be configured before merge_documents()."
            )
        if not self._sources:
            return

        from pypdfbox.pdmodel.pd_document import PDDocument
        from pypdfbox.pdmodel.pd_page import PDPage
        from pypdfbox.pdmodel.pd_resources import PDResources

        destination = PDDocument()
        opened_sources: list[tuple[PDDocument, bool]] = []
        try:
            cloner = PDFCloneUtility(destination)
            # Cross-document resource cache: SHA-256 of canonical COS
            # serialisation -> already-cloned destination object. Lets
            # us coalesce equivalent resources whose source objects
            # have different ``id()`` (e.g. two source PDFs each
            # carrying a copy of the same Type1 font).
            resource_hash_cache: dict[bytes, COSBase] = {}
            # id(cloned COS object) -> canonical digest. The clone utility
            # memoises objects, so a font shared across pages is the SAME
            # object every time; this skips re-hashing its whole subgraph
            # per page. Object identity is stable for the merge's lifetime
            # (the destination keeps every clone alive), so keys never alias.
            hash_memo: dict[int, bytes | None] = {}

            # PDFBOX-6299: use the highest source version for the result.
            max_version = float(destination.get_version())
            for source in self._sources:
                source_doc, owns = self._open_source(source)
                opened_sources.append((source_doc, owns))
                try:
                    max_version = max(max_version, float(source_doc.get_version()))
                    # Upstream copies only pages here: no dynamic XFA check,
                    # no AcroForm merge (that is the legacy path).
                    for page in source_doc.get_pages():
                        old_page_dict = page.get_cos_object()
                        new_page_dict = cloner.clone_for_new_document(
                            old_page_dict
                        )
                        assert isinstance(new_page_dict, COSDictionary)
                        new_page_dict.remove_item(_PARENT)
                        new_page = PDPage(new_page_dict)
                        # Upstream materializes the inheritable attributes
                        # (crop box, media box, rotation, resources) on the
                        # cloned page because /Parent is not carried over.
                        new_page.set_crop_box(page.get_crop_box())
                        new_page.set_media_box(page.get_media_box())
                        new_page.set_rotation(page.get_rotation())
                        resources = page.get_resources()
                        if resources is not None:
                            cloned_resources = cloner.clone_for_new_document(
                                resources.get_cos_object()
                            )
                            assert isinstance(cloned_resources, COSDictionary)
                            new_page.set_resources(PDResources(cloned_resources))
                        else:
                            new_page.set_resources(PDResources())
                        # Resources are folded through the cross-doc
                        # hash-dedup cache so two source pages that
                        # reference the same font / image don't bloat
                        # the destination with duplicate clones.
                        self._dedup_page_resources(
                            new_page_dict, resource_hash_cache, hash_memo
                        )
                        destination.get_pages().add(new_page)
                finally:
                    if owns:
                        try:
                            source_doc.close()
                        except Exception:
                            _LOG.exception("error closing source PDDocument")
                        else:
                            # Only release ownership on a clean close so
                            # the outer-finally retry below picks up the
                            # leak if the close itself raised.
                            opened_sources[-1] = (source_doc, False)

            if max_version > float(destination.get_version()):
                destination.set_version(max_version)

            # Upstream optimizedMergeDocuments applies neither the
            # destination document information nor the destination metadata.

            if self._destination_stream is None:
                assert self._destination_file_name is not None
                destination.save(self._destination_file_name)
            else:
                destination.save(self._destination_stream)
        finally:
            try:
                destination.close()
            except Exception:
                _LOG.exception("error closing destination PDDocument")
            for src_doc, still_owned in opened_sources:
                if still_owned:
                    try:
                        src_doc.close()
                    except Exception:
                        _LOG.exception("error closing source PDDocument")

    # ---------- optimize-mode resource hashing ----------

    _RESOURCE_KEYS: tuple[COSName, ...] = (
        COSName.get_pdf_name("Font"),
        COSName.get_pdf_name("XObject"),
        COSName.get_pdf_name("ColorSpace"),
        COSName.get_pdf_name("ExtGState"),
        COSName.get_pdf_name("Pattern"),
        COSName.get_pdf_name("Shading"),
        COSName.get_pdf_name("Properties"),
    )

    def _dedup_page_resources(
        self,
        page_dict: COSDictionary,
        resource_hash_cache: dict[bytes, COSBase],
        hash_memo: dict[int, bytes | None] | None = None,
    ) -> None:
        """Walk ``page_dict``'s ``/Resources`` and coalesce each entry
        under the canonical resource sub-dicts (``/Font``, ``/XObject``,
        ``/ColorSpace``, ``/ExtGState``, ``/Pattern``, ``/Shading``,
        ``/Properties``) via the SHA-256 ``resource_hash_cache``.

        On a hit, the page's resource-sub-dict entry is rewritten to
        point at the already-present destination clone, so the second
        source page that references "the same" font emits zero extra
        objects in the destination.
        """
        resources = page_dict.get_dictionary_object(_RESOURCES)
        if not isinstance(resources, COSDictionary):
            return
        for category in self._RESOURCE_KEYS:
            sub = resources.get_dictionary_object(category)
            if not isinstance(sub, COSDictionary):
                continue
            for name in list(sub.key_set()):
                value = sub.get_dictionary_object(name)
                if value is None:
                    continue
                key = self._canonical_resource_hash(value, hash_memo)
                if key is None:
                    continue
                existing = resource_hash_cache.get(key)
                if existing is not None and existing is not value:
                    sub.set_item(name, existing)
                else:
                    resource_hash_cache[key] = value

    @staticmethod
    def _canonical_resource_hash(
        value: COSBase, hash_memo: dict[int, bytes | None] | None = None
    ) -> bytes | None:
        """Return a stable SHA-256 over ``value``'s canonical COS
        representation, or ``None`` when the object isn't safe to hash
        (cycles, unsupported leaves).

        The canonical form is a deterministic ``repr``-ish encoding
        that walks dictionaries in sorted key order and arrays in
        index order; ``COSStream`` bodies are hashed via their raw
        bytes. Two resources that serialise byte-for-byte the same way
        produce the same digest regardless of which source document
        produced them.

        When ``hash_memo`` is supplied it caches ``id(value) -> digest`` so a
        resource shared across pages (same clone object) is hashed once rather
        than per page. The memo stores ``None`` for unhashable objects too, so
        those are not re-walked either. Digests are identical with or without
        the memo.
        """
        import hashlib

        if hash_memo is not None:
            memo_key = id(value)
            if memo_key in hash_memo:
                return hash_memo[memo_key]

        hasher = hashlib.sha256()
        try:
            _hash_cos(value, hasher, set())
        except _HashAbort:
            digest: bytes | None = None
        else:
            digest = hasher.digest()

        if hash_memo is not None:
            hash_memo[id(value)] = digest
        return digest

    def _legacy_merge_documents_impl(self) -> None:
        # PDFBOX-6299: validate the destination before the empty-source check.
        if self._destination_file_name is None and self._destination_stream is None:
            raise ValueError(
                "Either set_destination_file_name(...) or set_destination_stream(...) "
                "must be configured before merge_documents()."
            )
        if not self._sources:
            return

        from pypdfbox.pdmodel.pd_document import PDDocument

        destination = PDDocument()
        opened_sources: list[tuple[PDDocument, bool]] = []
        try:
            for source in self._sources:
                source_doc, owns = self._open_source(source)
                opened_sources.append((source_doc, owns))
                try:
                    self.append_document(destination, source_doc)
                finally:
                    # Keep upstream behaviour: a source we opened gets closed
                    # immediately after appending. A caller-provided open
                    # PDDocument stays open.
                    if owns:
                        try:
                            source_doc.close()
                        except Exception:  # best-effort close
                            _LOG.exception("error closing source PDDocument")
                        else:
                            # Only release ownership on a clean close so
                            # the outer-finally retry below picks up the
                            # leak if the close itself raised.
                            opened_sources[-1] = (source_doc, False)

            if self._destination_document_information is not None:
                destination.set_document_information(
                    self._destination_document_information
                )
            if self._destination_metadata is not None:
                destination.get_document_catalog().set_metadata(
                    self._destination_metadata
                )

            if self._destination_stream is None:
                assert self._destination_file_name is not None
                destination.save(self._destination_file_name)
            else:
                destination.save(self._destination_stream)
        finally:
            try:
                destination.close()
            except Exception:
                _LOG.exception("error closing destination PDDocument")
            for src_doc, still_owned in opened_sources:
                if still_owned:
                    try:
                        src_doc.close()
                    except Exception:
                        _LOG.exception("error closing source PDDocument")

    @staticmethod
    def _open_source(source: SourceLike) -> tuple[PDDocument, bool]:
        """Resolve ``source`` to a (PDDocument, owns_doc) pair.

        Accepts a file path, an already-opened :class:`PDDocument`, a
        :class:`RandomAccessRead`, raw ``bytes`` / ``bytearray``, or a
        binary stream. ``owns_doc`` is ``True`` when the merger created
        the :class:`PDDocument` and is responsible for closing it.
        """
        from pypdfbox.pdmodel.pd_document import PDDocument

        if isinstance(source, PDDocument):
            return source, False
        if isinstance(source, RandomAccessRead):
            # Pass through directly — Loader can take a RandomAccessRead
            # without needing to drain it first. Caller retains ownership
            # of the RandomAccessRead per upstream contract.
            return PDDocument.load(source), True
        if isinstance(source, (str, os.PathLike)):
            return PDDocument.load(source), True
        if isinstance(source, (bytes, bytearray, memoryview)):
            return PDDocument.load(bytes(source)), True
        read = getattr(source, "read", None)
        if callable(read):
            data = read()
            if not isinstance(data, (bytes, bytearray, memoryview)):
                raise TypeError(
                    "binary stream source read() must return bytes, "
                    f"bytearray, or memoryview; got {type(data).__name__}"
                )
            return PDDocument.load(bytes(data)), True
        raise TypeError(
            f"unsupported source type: {type(source).__name__}"
        )

    # ---------- core append ----------

    def append_document(
        self, destination: PDDocument, source: PDDocument
    ) -> None:
        """Append every page of ``source`` to ``destination`` and merge
        the supported catalog substructures.

        Mirrors upstream ``PDFMergerUtility.appendDocument`` happy path.
        """
        if source.is_closed():
            raise OSError("Error: source PDF is closed.")
        if destination.is_closed():
            raise OSError("Error: destination PDF is closed.")

        cloner = PDFCloneUtility(destination)

        src_catalog = source.get_document_catalog()
        if self._is_dynamic_xfa(src_catalog.get_acro_form()):
            raise OSError(
                "Error: can't merge source document containing dynamic XFA form content."
            )

        # ----- /Info -----
        dest_info = destination.get_document_information()
        src_info = source.get_document_information()
        self._merge_into(
            src_info.get_cos_object(),
            dest_info.get_cos_object(),
            cloner,
            frozenset(),
        )

        # ----- PDF version bump -----
        try:
            dest_version = float(destination.get_version())
            src_version = float(source.get_version())
            if dest_version < src_version:
                destination.set_version(src_version)
        except Exception:  # version lookup may fail on minimal docs
            _LOG.debug("PDF version bump skipped", exc_info=True)

        dest_catalog = destination.get_document_catalog()

        # ----- /AcroForm -----
        self._merge_acro_form(cloner, dest_catalog, src_catalog)

        # ----- /Threads -----
        self._merge_threads(cloner, src_catalog, dest_catalog)

        # ----- /Names + /Dests -----
        self._merge_names(cloner, src_catalog, dest_catalog)

        # ----- /Outlines -----
        self._merge_outline(cloner, src_catalog, dest_catalog)

        # ----- /PageMode -----
        # PDFBOX-6321: the effective destination mode (spec default UseNone
        # when absent or unrecognised) is replaced by the source's effective
        # mode, unless that is UseNone too. An unrecognised source name is
        # therefore never carried. /Lang and /ViewerPreferences are merged at
        # the end of this method, after the structure-tree block
        # (PDFBOX-6299). There is no /PageLayout merge in upstream at all.
        from pypdfbox.pdmodel.page_mode import PageMode

        if dest_catalog.get_page_mode_or_default() == PageMode.USE_NONE:
            src_page_mode = src_catalog.get_page_mode_or_default()
            if src_page_mode != PageMode.USE_NONE:
                dest_catalog.set_page_mode(src_page_mode)

        # ----- /PageLabels -----
        self._merge_page_labels(cloner, source, destination)

        # ----- /Metadata -----
        self._merge_metadata(cloner, src_catalog, dest_catalog, destination)

        # ----- /OCProperties -----
        self._merge_oc_properties(cloner, src_catalog, dest_catalog)

        # ----- /OutputIntents -----
        self._merge_output_intents(cloner, src_catalog, dest_catalog)

        # ----- structure-tree merge prep -----
        # Decide up-front whether we'll merge the structure tree, and if so
        # what offset to add to imported /StructParents and /StructParent
        # values so they don't collide with the destination's existing
        # parent-tree keys. Mirrors upstream PDFMergerUtility.appendDocument.
        (
            merge_struct_tree,
            dest_parent_tree_next_key,
            src_number_tree_as_map,
            dest_number_tree_as_map,
            src_struct_tree,
            dest_struct_tree,
        ) = self._prepare_struct_tree_merge(src_catalog, dest_catalog, destination)

        # ----- pages -----
        # When merging the structure tree, we offset /StructParents on the
        # cloned page and /StructParent on its annotations by
        # ``dest_parent_tree_next_key`` and record cloned-from / cloned-to
        # mappings so the source ParentTree's /Pg /Obj references can be
        # re-routed afterwards. When NOT merging the structure tree we fall
        # back to the legacy strip-the-keys behaviour so the destination
        # stays structurally consistent.
        from pypdfbox.pdmodel.pd_page import PDPage

        dest_pages = destination.get_pages()
        obj_mapping: dict[int, COSDictionary] = {}
        # PDFBOX-6301: XObjects already visited (by identity of the source
        # stream), so a shared or self-referencing form is offset only once.
        visited_x_objects: set[int] = set()
        for page in src_catalog.get_pages():
            old_page_dict = page.get_cos_object()
            old_annots_dicts: list[COSDictionary] = []
            if merge_struct_tree:
                old_annots_raw = old_page_dict.get_dictionary_object(_ANNOTS)
                if isinstance(old_annots_raw, COSArray):
                    for i in range(old_annots_raw.size()):
                        entry = old_annots_raw.get_object(i)
                        if isinstance(entry, COSDictionary):
                            old_annots_dicts.append(entry)

            new_page_dict = cloner.clone_for_new_document(old_page_dict)
            assert isinstance(new_page_dict, COSDictionary)
            new_page = PDPage(new_page_dict)

            if not merge_struct_tree:
                # PDFBOX-4429: remove bogus StructParent(s). Upstream runs
                # this BEFORE the geometry setters below (Java lines 779-786).
                new_page_dict.remove_item(_STRUCT_PARENTS)
                self._strip_struct_parent_from_annots(new_page_dict)

            # Mirror upstream appendDocument's page-loop geometry setters
            # (Java lines 787-800), run UNCONDITIONALLY in this exact order:
            # setCropBox, setMediaBox, setRotation, setResources. These
            # normalise the cloned page's geometry to the *resolved*
            # (inheritance-flattened) values and, crucially, materialise a
            # /CropBox key when the source page only inherited one — which is
            # why upstream's merged page dictionaries carry a trailing
            # /CropBox the raw clone lacks. setResources re-wraps the
            # already-cloned /Resources (cloneForNewDocument returns the
            # cached clone, so this is an in-place no-op on value but pins the
            # key). Upstream does NOT strip /Parent here: the cloned /Parent
            # stays in its original slot and PDPageTree.add overwrites it in
            # place, so the key keeps its source position rather than being
            # re-appended at the end.
            new_page.set_crop_box(page.get_crop_box())
            new_page.set_media_box(page.get_media_box())
            new_page.set_rotation(page.get_rotation())
            src_resources = page.get_resources()
            if src_resources is not None:
                cloned_res = cloner.clone_for_new_document(
                    src_resources.get_cos_object()
                )
                assert isinstance(cloned_res, COSDictionary)
                new_page.set_resources(cloned_res)
            else:
                new_page.set_resources(COSDictionary())

            if merge_struct_tree:
                self._update_struct_parent_entries(
                    new_page_dict, dest_parent_tree_next_key
                )
                # Build object-mapping rows so updatePageReferences can
                # rewrite /Pg and /Obj on cloned ParentTree leaves to point
                # at the *new* page / annotation dictionaries.
                obj_mapping[id(old_page_dict)] = new_page_dict
                new_annots_raw = new_page_dict.get_dictionary_object(_ANNOTS)
                new_annots_dicts: list[COSDictionary] = []
                if isinstance(new_annots_raw, COSArray):
                    for i in range(new_annots_raw.size()):
                        entry = new_annots_raw.get_object(i)
                        if isinstance(entry, COSDictionary):
                            new_annots_dicts.append(entry)
                for old_a, new_a in zip(
                    old_annots_dicts, new_annots_dicts, strict=False
                ):
                    obj_mapping[id(old_a)] = new_a
                # PDFBOX-6301: offset /StructParent(s) of image and form
                # XObjects reachable from the page resources and map them so
                # ParentTree /Obj references follow the clones.
                self._update_struct_parent_entries_for_resources(
                    page.get_resources(),
                    new_page.get_resources(),
                    dest_parent_tree_next_key,
                    obj_mapping,
                    visited_x_objects,
                )
                # Mirror upstream appendDocument's struct-tree branch, which
                # finishes the per-page annotation handling with
                # ``newPage.setAnnotations(annotations)`` (after the geometry
                # setters above). That write-back MATERIALISES an /Annots key
                # appended at the end of the page dict — even when the source
                # page had none and the resolved list is empty — so a merged
                # struct-tree page always carries a trailing /Annots array.
                # Re-feeding the page's own resolved annotations keeps the
                # array contents (and order) identical to the clone while
                # pinning the key position to match PDFBox byte-for-byte.
                new_page.set_annotations(new_page.get_annotations())

            dest_pages.add(new_page)

        # ----- /OpenAction -----
        self._merge_open_action(cloner, src_catalog, dest_catalog)

        # ----- structure-tree merge proper -----
        if merge_struct_tree:
            self._finish_struct_tree_merge(
                cloner,
                src_struct_tree,
                dest_struct_tree,
                src_number_tree_as_map,
                dest_number_tree_as_map,
                dest_parent_tree_next_key,
                obj_mapping,
            )
            # Upstream merges /MarkInfo (marked/suspect/userprops OR-fold) as
            # the final statement INSIDE the ``if (mergeStructTree)`` block.
            self.merge_mark_info(dest_catalog, src_catalog)
        # PDFBOX-6299: /Lang and /ViewerPreferences are merged whether or not
        # the structure tree is.
        self.merge_language(dest_catalog, src_catalog)
        self.merge_viewer_preferences(dest_catalog, src_catalog, cloner)

    # ---------- helpers ----------

    @staticmethod
    def _is_dynamic_xfa(acro_form: Any) -> bool:
        if acro_form is None:
            return False
        is_dynamic = getattr(acro_form, "xfa_is_dynamic", None)
        if callable(is_dynamic):
            try:
                return bool(is_dynamic())
            except Exception:
                return False
        return False

    @staticmethod
    def _merge_into(
        src: COSDictionary,
        dst: COSDictionary,
        cloner: PDFCloneUtility,
        exclude: frozenset[COSName] | set[COSName],
    ) -> None:
        for key, value in list(src.entry_set()):
            if key in exclude:
                continue
            if dst.contains_key(key):
                continue
            cloned = cloner.clone_for_new_document(value)
            if cloned is not None:
                dst.set_item(key, cloned)

    def _merge_acro_form(
        self,
        cloner: PDFCloneUtility,
        dest_catalog: Any,
        src_catalog: Any,
    ) -> None:
        try:
            dest_form = dest_catalog.get_acro_form()
            src_form = src_catalog.get_acro_form()
            if dest_form is None and src_form is not None:
                cloned = cloner.clone_for_new_document(src_form.get_cos_object())
                if cloned is not None:
                    dest_catalog.get_cos_object().set_item(_ACRO_FORM, cloned)
                return
            if src_form is None:
                return
            if self._acro_form_merge_mode == AcroFormMergeMode.PDFBOX_LEGACY_MODE:
                self._acro_form_legacy_mode(cloner, dest_form, src_form)
            else:
                self._acro_form_join_fields_mode(cloner, dest_form, src_form)
        except Exception as exc:
            if not self._ignore_acro_form_errors:
                raise OSError(str(exc)) from exc
            _LOG.warning("AcroForm merge error ignored", exc_info=True)

    def _acro_form_legacy_mode(
        self,
        cloner: PDFCloneUtility,
        dest_form: Any,
        src_form: Any,
    ) -> None:
        """Field-name uniquification mirrors upstream:
        if a destination already has a field with the source field's
        fully-qualified name, the cloned destination field's ``/T`` is
        rewritten to ``dummyFieldNameN`` with a fresh ``N``.
        """
        src_fields = src_form.get_fields()
        if not src_fields:
            return

        prefix = "dummyFieldName"
        prefix_len = len(prefix)

        # For the real :class:`PDAcroForm`, ``get_field`` re-walks the growing
        # /Fields tree and allocates a fresh ``PDField`` wrapper per destination
        # field per probe — O(F^2) with a huge constant across F source fields.
        # We replace that per-field probe with a ``set[str]`` of existing
        # fully-qualified names, built once here and grown incrementally as
        # fields are appended (below). For the real form this yields
        # byte-identical collision/rename decisions — the set holds exactly the
        # FQNs ``get_field`` could have matched (initial tree plus every
        # appended subtree). A foreign / duck-typed form (whose ``get_field``
        # may be decoupled from ``get_field_tree``) keeps the original
        # ``get_field`` probe so its semantics are preserved verbatim.
        from pypdfbox.pdmodel.interactive.form.pd_acro_form import PDAcroForm

        use_fqn_set = isinstance(dest_form, PDAcroForm)

        # Single walk of the destination field tree does double duty:
        #   (a) bring _next_field_num to "1 above the highest existing
        #       dummyFieldNameN suffix already in dest" so we never collide;
        #   (b) snapshot every existing fully-qualified name into a set.
        existing_fqns: set[str] = set()
        for dest_field in dest_form.get_field_tree():
            if use_fqn_set:
                fqn = dest_field.get_fully_qualified_name()
                if fqn is not None:
                    existing_fqns.add(fqn)
            partial = dest_field.get_partial_name()
            if partial is not None and partial.startswith(prefix):
                suffix = partial[prefix_len:]
                if suffix.isdigit():
                    self._next_field_num = max(
                        self._next_field_num, int(suffix) + 1
                    )

        dest_dict = dest_form.get_cos_object()
        # Resolve the destination /Fields array (following an indirect
        # reference if present). When the destination form has no /Fields
        # array yet, create one and install it on the dest dict
        # *immediately* — upstream PDFBox does the same (it stamps the
        # fresh COSArray before the field loop). The early install is
        # load-bearing for collision detection: ``dest_form.get_field(fqn)``
        # re-walks the live /Fields array, so an array that is only
        # attached to the dest dict after the loop would hide every
        # in-progress addition. That made two duplicate-named source
        # fields land verbatim (both keeping their /T) instead of the
        # second being renamed to ``dummyFieldNameN`` whenever the dest
        # form started with no /Fields key.
        base = dest_dict.get_dictionary_object(_FIELDS)
        if isinstance(base, COSArray):
            dest_fields_array = base
        else:
            dest_fields_array = COSArray()
            dest_dict.set_item(_FIELDS, dest_fields_array)

        for src_field in src_fields:
            cloned = cloner.clone_for_new_document(src_field.get_cos_object())
            assert isinstance(cloned, COSDictionary)
            try:
                fqn = src_field.get_fully_qualified_name()
            except Exception:
                fqn = None
            if use_fqn_set:
                collides = fqn is not None and fqn in existing_fqns
            else:
                collides = fqn is not None and dest_form.get_field(fqn) is not None
            if collides:
                cloned.set_string(_T, f"{prefix}{self._next_field_num}")
                self._next_field_num += 1
            dest_fields_array.add(cloned)
            if use_fqn_set:
                # Record every FQN the just-appended field subtree now
                # contributes to the destination so a later same-named source
                # field collides exactly as it would have under the original
                # ``get_field`` probe (which re-walked the full tree,
                # descendants included).
                self._collect_field_fqns(dest_form, cloned, existing_fqns)

    def _acro_form_join_fields_mode(
        self,
        cloner: PDFCloneUtility,
        dest_form: Any,
        src_form: Any,
    ) -> None:
        """Join-fields mode.

        In PDFBox 3.0.x ``acroFormJoinFieldsMode`` is a thin delegate to
        ``acroFormLegacyMode`` (verified against the live oracle: a
        destination field-name collision is renamed to ``dummyFieldNameN``
        under JOIN exactly as under LEGACY). We mirror that delegation so
        the two modes are byte-for-byte identical, matching upstream.
        """
        self._acro_form_legacy_mode(cloner, dest_form, src_form)

    @staticmethod
    def _collect_field_fqns(
        dest_form: Any, field_cos: COSDictionary, out: set[str]
    ) -> None:
        """Add to ``out`` the fully-qualified names of every field in the
        subtree rooted at ``field_cos`` (a freshly appended top-level
        destination field).

        Wraps ``field_cos`` the same way :meth:`PDAcroForm.get_fields`
        does (parent = ``None``) so the FQNs computed here are identical to
        the ones ``dest_form.get_field`` would have derived when re-walking the
        tree. Best-effort: a malformed clone that cannot be wrapped simply
        contributes nothing (mirroring the source ``get_fully_qualified_name``
        guard).
        """
        from pypdfbox.pdmodel.interactive.form.pd_field_factory import (
            PDFieldFactory,
        )
        from pypdfbox.pdmodel.interactive.form.pd_non_terminal_field import (
            PDNonTerminalField,
        )

        try:
            root = PDFieldFactory.create_field(dest_form, field_cos, None)
        except Exception:
            return
        if root is None:
            return
        stack = [root]
        seen: set[int] = set()
        while stack:
            field = stack.pop()
            key = id(field.get_cos_object())
            if key in seen:
                continue
            seen.add(key)
            try:
                fqn = field.get_fully_qualified_name()
            except Exception:
                fqn = None
            if fqn is not None:
                out.add(fqn)
            if not field.is_terminal() and isinstance(field, PDNonTerminalField):
                stack.extend(field.get_children())

    def _merge_threads(
        self,
        cloner: PDFCloneUtility,
        src_catalog: Any,
        dest_catalog: Any,
    ) -> None:
        src_threads = src_catalog.get_cos_object().get_dictionary_object(_THREADS)
        if not isinstance(src_threads, COSArray):
            return
        cloned_src = cloner.clone_for_new_document(src_threads)
        dest_threads = dest_catalog.get_cos_object().get_dictionary_object(_THREADS)
        if not isinstance(dest_threads, COSArray):
            if cloned_src is not None:
                dest_catalog.get_cos_object().set_item(_THREADS, cloned_src)
            return
        if isinstance(cloned_src, COSArray):
            for i in range(cloned_src.size()):
                dest_threads.add(cloned_src.get(i))

    def _merge_names(
        self,
        cloner: PDFCloneUtility,
        src_catalog: Any,
        dest_catalog: Any,
    ) -> None:
        src_names_dict = src_catalog.get_cos_object().get_dictionary_object(_NAMES)
        dest_dict = dest_catalog.get_cos_object()
        dest_names_dict = dest_dict.get_dictionary_object(_NAMES)

        if isinstance(src_names_dict, COSDictionary):
            if not isinstance(dest_names_dict, COSDictionary):
                cloned = cloner.clone_for_new_document(src_names_dict)
                if cloned is not None:
                    dest_dict.set_item(_NAMES, cloned)
            else:
                cloner._clone_merge_cos_base(
                    src_names_dict, dest_names_dict, set()
                )

        # Re-fetch in case we just installed a /Names dict above.
        dest_names_dict = dest_dict.get_dictionary_object(_NAMES)
        if isinstance(dest_names_dict, COSDictionary) and dest_names_dict.contains_key(
            _ID_TREE
        ):
            dest_names_dict.remove_item(_ID_TREE)
            _LOG.warning(
                "Removed /IDTree from /Names dictionary, doesn't belong there"
            )

        # Legacy /Dests
        src_dests = src_catalog.get_cos_object().get_dictionary_object(_DESTS)
        if isinstance(src_dests, COSDictionary):
            dest_dests = dest_dict.get_dictionary_object(_DESTS)
            if not isinstance(dest_dests, COSDictionary):
                cloned = cloner.clone_for_new_document(src_dests)
                if cloned is not None:
                    dest_dict.set_item(_DESTS, cloned)
            else:
                cloner._clone_merge_cos_base(
                    src_dests, dest_dests, set()
                )

    def _merge_outline(
        self,
        cloner: PDFCloneUtility,
        src_catalog: Any,
        dest_catalog: Any,
    ) -> None:
        from pypdfbox.pdmodel.interactive.documentnavigation.outline import (
            PDDocumentOutline,
            PDOutlineItem,
        )

        src_outline = src_catalog.get_document_outline()
        if src_outline is None:
            return
        dest_outline = dest_catalog.get_document_outline()
        if dest_outline is None or dest_outline.get_first_child() is None:
            cloned_dict = cloner.clone_for_new_document(src_outline.get_cos_object())
            assert isinstance(cloned_dict, COSDictionary)
            dest_catalog.set_document_outline(PDDocumentOutline(cloned_dict))
            return

        # Walk to the last sibling under dest's outline root.
        visited: set[int] = set()
        last = dest_outline.get_first_child()
        assert last is not None
        while True:
            if id(last.get_cos_object()) in visited:
                _LOG.warning("Outline ignored: %s", last.get_cos_object())
                return
            visited.add(id(last.get_cos_object()))
            nxt = last.get_next_sibling()
            if nxt is None:
                break
            last = nxt

        for item in src_outline.children():
            cloned_dict = cloner.clone_for_new_document(item.get_cos_object())
            assert isinstance(cloned_dict, COSDictionary)
            cloned_dict.remove_item(_PREV)
            cloned_dict.remove_item(_NEXT)
            cloned_item = PDOutlineItem(cloned_dict)
            last.insert_sibling_after(cloned_item)
            nxt = last.get_next_sibling()
            if nxt is None:
                break
            last = nxt

    def _merge_page_labels(
        self,
        cloner: PDFCloneUtility,
        source: PDDocument,
        destination: PDDocument,
    ) -> None:
        """Mirror of upstream ``mergePageLabels`` (3.0 branch, PDFBOX-6296,
        PDFBOX-6300).

        Both sides go through :class:`PDPageLabels`, so number trees with
        /Kids are read too. A side without /PageLabels gets a default decimal
        range at page 0 (seeded by the constructor), so neither document's
        numbering leaks into the other's pages.
        """
        from pypdfbox.pdmodel.pd_page_label_range import PDPageLabelRange
        from pypdfbox.pdmodel.pd_page_labels import PDPageLabels

        src_catalog = source.get_document_catalog()
        dest_catalog = destination.get_document_catalog()
        src_page_labels = src_catalog.get_page_labels()
        dst_page_labels = dest_catalog.get_page_labels()
        if src_page_labels is None and dst_page_labels is None:
            return
        # Set default entries so that the documents don't influence each
        # other, and that there is always a range at key 0.
        if src_page_labels is None:
            # PDFBOX-6300: create a mandatory 0 entry
            src_page_labels = PDPageLabels(source)
        if dst_page_labels is None:
            # PDFBOX-6277: create a mandatory 0 entry
            dst_page_labels = PDPageLabels(destination)
        # Page count BEFORE the new pages are added: the index offset for
        # the source ranges.
        dest_page_count = destination.get_number_of_pages()
        for index in src_page_labels.get_page_indices():
            page_label_range = src_page_labels.get_page_label_range(index)
            if page_label_range is None:
                _LOG.warning("page label range at %d ignored, null", index)
                continue
            clone = cloner.clone_for_new_document(
                page_label_range.get_cos_object()
            )
            if not isinstance(clone, COSDictionary):
                continue
            dst_page_labels.set_label_item(
                index + dest_page_count, PDPageLabelRange(clone)
            )
        dest_catalog.set_page_labels(dst_page_labels)

    def _merge_metadata(
        self,
        cloner: PDFCloneUtility,
        src_catalog: Any,
        dest_catalog: Any,
        destination: PDDocument,
    ) -> None:
        dest_dict = dest_catalog.get_cos_object()
        src_dict = src_catalog.get_cos_object()
        dest_metadata = dest_dict.get_dictionary_object(_METADATA)
        src_metadata = src_dict.get_dictionary_object(_METADATA)
        if dest_metadata is not None or not isinstance(src_metadata, COSStream):
            return
        try:
            cloned = cloner.clone_for_new_document(src_metadata)
            if cloned is not None:
                dest_dict.set_item(_METADATA, cloned)
        except Exception:
            _LOG.exception("Metadata skipped because it could not be read")

    def _merge_oc_properties(
        self,
        cloner: PDFCloneUtility,
        src_catalog: Any,
        dest_catalog: Any,
    ) -> None:
        src_dict = src_catalog.get_cos_object().get_dictionary_object(_OC_PROPERTIES)
        if not isinstance(src_dict, COSDictionary):
            return
        dest_dict = dest_catalog.get_cos_object().get_dictionary_object(_OC_PROPERTIES)
        if not isinstance(dest_dict, COSDictionary):
            cloned = cloner.clone_for_new_document(src_dict)
            if cloned is not None:
                dest_catalog.get_cos_object().set_item(_OC_PROPERTIES, cloned)
            return
        cloner._clone_merge_cos_base(src_dict, dest_dict, set())

    def _merge_output_intents(
        self,
        cloner: PDFCloneUtility,
        src_catalog: Any,
        dest_catalog: Any,
    ) -> None:
        # Upstream ``mergeOutputIntents`` (net 3.0.8 shape, PDFBOX-6173):
        # copy output intents to the destination, but skip source intents
        # whose /OutputConditionIdentifier already exists in the destination
        # — except when the identifier is missing or is named "Custom".
        # The 3.0.8 operand order compares the *source* identifier against
        # each destination identifier so a destination intent lacking the
        # identifier is survived rather than crashed on.
        from pypdfbox.pdmodel.graphics.color import PDOutputIntent

        src_oi = src_catalog.get_cos_object().get_dictionary_object(_OUTPUT_INTENTS)
        if not isinstance(src_oi, COSArray):
            return
        dest_cos = dest_catalog.get_cos_object()
        dest_oi = dest_cos.get_dictionary_object(_OUTPUT_INTENTS)
        # Mirror ``destCatalog.getOutputIntents()`` — dictionary entries only.
        dest_intents: list[PDOutputIntent] = []
        if isinstance(dest_oi, COSArray):
            for i in range(dest_oi.size()):
                entry = dest_oi.get_object(i)
                if isinstance(entry, COSDictionary):
                    dest_intents.append(PDOutputIntent(entry))
        for i in range(src_oi.size()):
            entry = src_oi.get_object(i)
            if not isinstance(entry, COSDictionary):
                continue
            src_intent = PDOutputIntent(entry)
            src_oci = src_intent.get_output_condition_identifier()
            if (
                src_oci is not None
                and src_oci != "Custom"
                and any(
                    src_oci == dst_intent.get_output_condition_identifier()
                    for dst_intent in dest_intents
                )
            ):
                continue
            cloned = cloner.clone_for_new_document(entry)
            if not isinstance(cloned, COSDictionary):
                continue
            if not isinstance(dest_oi, COSArray):
                # Mirror ``destCatalog.addOutputIntent`` creating the array.
                dest_oi = COSArray()
                dest_cos.set_item(_OUTPUT_INTENTS, dest_oi)
            dest_oi.add(cloned)
            # Upstream tracks the *source* intent in its local dst list so
            # later duplicates within the same source are also skipped.
            dest_intents.append(src_intent)

    def _merge_open_action(
        self,
        cloner: PDFCloneUtility,
        src_catalog: Any,
        dest_catalog: Any,
    ) -> None:
        # First-source-wins. /OpenAction often points at a page/destination
        # that we just cloned via the page-tree pass, so the cloner's
        # identity table makes the inner page reference resolve correctly.
        if dest_catalog.get_cos_object().get_dictionary_object(_OPEN_ACTION) is not None:
            return
        src_oa = src_catalog.get_cos_object().get_dictionary_object(_OPEN_ACTION)
        if src_oa is None:
            return
        cloned = cloner.clone_for_new_document(src_oa)
        if cloned is not None:
            dest_catalog.get_cos_object().set_item(_OPEN_ACTION, cloned)

    @staticmethod
    def _strip_struct_parent_from_annots(page_dict: COSDictionary) -> None:
        annots = page_dict.get_dictionary_object(COSName.get_pdf_name("Annots"))
        if not isinstance(annots, COSArray):
            return
        for i in range(annots.size()):
            entry = annots.get_object(i)
            if isinstance(entry, COSDictionary):
                entry.remove_item(_STRUCT_PARENT)

    # ---------- structure tree ----------

    @staticmethod
    def get_number_tree_as_map(tree: Any) -> dict[int, COSBase]:
        """Flatten a ``PDNumberTreeNode`` (or anything with ``get_numbers`` /
        ``get_kids``) into an ordered ``int -> COSBase`` map.

        Mirrors 3.0.8 ``PDFMergerUtility.getNumberTreeAsMap`` (removed upstream in
        unreleased 3.0.9 in favor of ``PDNumberTreeNode.get_tree_as_map``; kept here
        for compatibility). Walks the
        node and every kid recursively, returning the union of all leaf
        ``/Nums`` arrays. Returns an empty dict when ``tree`` is ``None``.
        Values are returned as raw COS objects so callers can re-clone them
        without an extra wrapper bounce.
        """
        return PDFMergerUtility._number_tree_as_map(tree, set())

    @staticmethod
    def _tree_node_seen(tree: Any, visited: set[int]) -> bool:
        """Record ``tree``'s node in ``visited``; ``True`` when it was there
        already, i.e. a ``/Kids`` cycle reached it again (PDFBOX-6347)."""
        cos_getter = getattr(tree, "get_cos_object", None)
        if not callable(cos_getter):
            # Duck-typed node without a COS dict: nothing stable to key on.
            return False
        key = id(cos_getter())
        if key in visited:
            return True
        visited.add(key)
        return False

    @staticmethod
    def _number_tree_as_map(tree: Any, visited: set[int]) -> dict[int, COSBase]:
        if tree is None:
            return {}
        if PDFMergerUtility._tree_node_seen(tree, visited):
            _LOG.warning("Skip cycle in number tree")
            return {}
        numbers: dict[int, COSBase] = {}
        getter = getattr(tree, "get_numbers", None)
        if callable(getter):
            local = getter()
            if local:
                for k, v in local.items():
                    numbers[int(k)] = (
                        v.get_cos_object() if hasattr(v, "get_cos_object") else v
                    )
        kids_getter = getattr(tree, "get_kids", None)
        if callable(kids_getter):
            kids = kids_getter()
            if kids:
                for kid in kids:
                    numbers.update(PDFMergerUtility._number_tree_as_map(kid, visited))
        return numbers

    @staticmethod
    def get_id_tree_as_map(tree: Any) -> dict[str, COSBase]:
        """Flatten a name-tree node (typically the ``/IDTree`` of a
        ``PDStructureTreeRoot``) into an ordered ``str -> COSBase`` map.

        Mirrors 3.0.8 ``PDFMergerUtility.getIDTreeAsMap`` (removed upstream in
        unreleased 3.0.9 in favor of ``PDNameTreeNode.get_tree_as_map``; kept here
        for compatibility). Returns raw
        COS values rather than typed ``PDStructureElement`` instances so
        the merger can clone-and-rewrap without losing identity-table
        coalescing in :class:`PDFCloneUtility`.
        """
        return PDFMergerUtility._id_tree_as_map(tree, set())

    @staticmethod
    def _id_tree_as_map(tree: Any, visited: set[int]) -> dict[str, COSBase]:
        if tree is None:
            return {}
        if PDFMergerUtility._tree_node_seen(tree, visited):
            _LOG.warning("Skip cycle in name tree")
            return {}
        names: dict[str, COSBase] = {}
        getter = getattr(tree, "get_names", None)
        if callable(getter):
            local = getter()
            if local:
                for k, v in local.items():
                    names[str(k)] = (
                        v.get_cos_object() if hasattr(v, "get_cos_object") else v
                    )
        kids_getter = getattr(tree, "get_kids", None)
        if callable(kids_getter):
            kids = kids_getter()
            if kids:
                for kid in kids:
                    names.update(PDFMergerUtility._id_tree_as_map(kid, visited))
        return names

    def _cached_dest_parent_tree_map(
        self, dest_struct_tree: Any, dest_parent_tree: Any
    ) -> dict[int, COSBase]:
        """Return the destination ``/ParentTree`` flattened map, reusing the
        cache populated by :meth:`_finish_struct_tree_merge` when the
        destination structure tree is unchanged.

        Without the cache, a multi-source merge re-flattens the whole (growing)
        destination parent tree on every ``append_document`` — quadratic across
        M sources. After a finish, the in-memory map we just wrote IS the
        current tree, so a subsequent append can start from it directly. The
        cache is keyed by the *identity* of the destination StructTreeRoot COS
        dict; a different destination (or the very first append) falls through
        to a single full flatten. Single-append behaviour is unchanged.
        """
        root_cos = dest_struct_tree.get_cos_object()
        cache = self._parent_tree_map_cache
        if cache is not None and cache[0] is root_cos:
            return cache[1]
        flattened = self.get_number_tree_as_map(dest_parent_tree)
        self._parent_tree_map_cache = (root_cos, flattened)
        return flattened

    def _prepare_struct_tree_merge(
        self,
        src_catalog: Any,
        dest_catalog: Any,
        destination: PDDocument,
    ) -> tuple[bool, int, dict[int, COSBase], dict[int, COSBase], Any, Any]:
        """Decide whether a struct-tree merge is needed and build the prep
        state: ``(merge?, dest_parent_tree_next_key, src_map, dest_map,
        src_root, dest_root)``.

        Mirrors the head of upstream ``appendDocument``'s structure-tree
        section verbatim, including the dummy-tree creation when the
        destination has no ``/StructTreeRoot`` but the source does.
        """
        from pypdfbox.pdmodel.documentinterchange.logicalstructure import (
            PDStructureTreeRoot,
        )

        src_struct_tree = src_catalog.get_struct_tree_root()
        dest_struct_tree = dest_catalog.get_struct_tree_root()

        # Bootstrap an empty dest tree when the source has one. We also
        # strip bogus /StructParents on existing dest pages so they don't
        # accidentally point at the brand-new (empty) parent tree
        # (PDFBOX-4429).
        if dest_struct_tree is None and src_struct_tree is not None:
            dest_struct_tree = PDStructureTreeRoot()
            dest_struct_tree.set_parent_tree(COSDictionary())
            dest_catalog.set_struct_tree_root(dest_struct_tree)
            dest_pt = dest_struct_tree.get_parent_tree()
            # ``set_parent_tree(COSDictionary())`` two lines up guarantees
            # ``get_parent_tree()`` round-trips a non-None wrapper; the
            # None arm is a defensive guard kept for parity with the
            # upstream ``if (dpt != null)`` check (Java line ~870) and is
            # unreachable by construction here.
            if dest_pt is not None:  # pragma: no branch
                dest_pt.get_cos_object().set_item(_NUMS, COSArray())
            for page in dest_catalog.get_pages():
                page.get_cos_object().remove_item(_STRUCT_PARENTS)
                annots = page.get_cos_object().get_dictionary_object(_ANNOTS)
                if isinstance(annots, COSArray):
                    for i in range(annots.size()):
                        entry = annots.get_object(i)
                        if isinstance(entry, COSDictionary):
                            entry.remove_item(_STRUCT_PARENT)

        merge_struct_tree = False
        dest_parent_tree_next_key = -1
        src_map: dict[int, COSBase] = {}
        dest_map: dict[int, COSBase] = {}

        if dest_struct_tree is not None:
            dest_parent_tree = dest_struct_tree.get_parent_tree()
            dest_parent_tree_next_key = dest_struct_tree.get_parent_tree_next_key()
            if dest_parent_tree is not None:
                dest_map = self._cached_dest_parent_tree_map(
                    dest_struct_tree, dest_parent_tree
                )
                if dest_parent_tree_next_key < 0:
                    dest_parent_tree_next_key = (
                        0 if not dest_map else max(dest_map.keys()) + 1
                    )
                if src_struct_tree is not None:
                    src_parent_tree = src_struct_tree.get_parent_tree()
                    if src_parent_tree is not None:
                        src_map = self.get_number_tree_as_map(src_parent_tree)
                        if src_map:
                            merge_struct_tree = True

        return (
            merge_struct_tree,
            dest_parent_tree_next_key,
            src_map,
            dest_map,
            src_struct_tree,
            dest_struct_tree,
        )

    def _finish_struct_tree_merge(
        self,
        cloner: PDFCloneUtility,
        src_struct_tree: Any,
        dest_struct_tree: Any,
        src_number_tree_as_map: dict[int, COSBase],
        dest_number_tree_as_map: dict[int, COSBase],
        dest_parent_tree_next_key: int,
        obj_mapping: dict[int, COSDictionary],
    ) -> None:
        """Merge ``/ParentTree``, ``/K``, ``/RoleMap``, and ``/IDTree``
        from ``src_struct_tree`` into ``dest_struct_tree``.

        ``obj_mapping`` maps ``id(old_dict) -> new_dict`` for every page
        and annotation we just imported, used by
        :meth:`_update_page_references` to rewrite ``/Pg`` / ``/Obj``
        references on cloned parent-tree leaves.
        """
        from pypdfbox.pdmodel.documentinterchange.logicalstructure import (
            PDStructureElementNumberTreeNode,
        )

        # Update /Pg, /Obj references on every source ParentTree leaf so
        # they point at the freshly-cloned destination page / annotation
        # dictionaries. We do this BEFORE re-keying so the leaves we
        # promote into dest_number_tree_as_map already carry destination
        # references.
        self._update_page_references_map(
            cloner, src_number_tree_as_map, obj_mapping
        )

        max_src_key = -1
        for src_key, value in src_number_tree_as_map.items():
            max_src_key = max(max_src_key, src_key)
            if value is not None:
                cloned = cloner.clone_for_new_document(value)
                if cloned is not None:
                    dest_number_tree_as_map[
                        dest_parent_tree_next_key + src_key
                    ] = cloned
        dest_parent_tree_next_key += max_src_key + 1

        # Rebuild /ParentTree as a flat /Nums leaf. PDFBox does the same
        # and notes that this is suboptimal for very large files; we
        # follow upstream's choice and document the trade-off in
        # CHANGES.md.
        new_parent_tree = PDStructureElementNumberTreeNode()
        new_parent_tree.set_numbers(dest_number_tree_as_map)
        # Upstream ``PDNumberTreeNode.setNumbers`` unconditionally stamps a
        # ``/Limits [lower upper]`` array (``[null null]`` for an empty map),
        # even on the tree root that ``mergeStructureTree`` builds here. The
        # pypdfbox ``PDNumberTreeNode`` deliberately drops ``/Limits`` from any
        # root node (documented spec-compliant divergence, pinned in
        # ``tests/pdmodel/common/oracle/test_number_tree_setter_oracle.py``), so
        # the rebuilt ParentTree leaf would otherwise lack the ``/Limits``
        # PDFBox writes. Re-stamp it here to keep the merged ParentTree
        # byte-faithful to upstream without perturbing the general number-tree
        # contract.
        self._stamp_parent_tree_limits(new_parent_tree, dest_number_tree_as_map)
        dest_struct_tree.set_parent_tree(new_parent_tree)
        dest_struct_tree.set_parent_tree_next_key(dest_parent_tree_next_key)

        # The map we just wrote is the destination's current /ParentTree state.
        # Cache it (keyed by the destination StructTreeRoot COS identity) so the
        # next append_document reuses it instead of re-flattening the tree.
        self._parent_tree_map_cache = (
            dest_struct_tree.get_cos_object(),
            dest_number_tree_as_map,
        )

        self._merge_k_entries(cloner, src_struct_tree, dest_struct_tree)
        self._merge_role_map(cloner, src_struct_tree, dest_struct_tree)
        self._merge_id_tree(cloner, src_struct_tree, dest_struct_tree)

    @staticmethod
    def _stamp_parent_tree_limits(
        parent_tree: Any, numbers: dict[int, COSBase]
    ) -> None:
        """Stamp ``/Limits`` on the rebuilt ParentTree root the way upstream's
        ``PDNumberTreeNode.setNumbers`` does.

        Upstream unconditionally writes ``/Limits [lower upper]`` (the min/max
        keys) onto the node ``setNumbers`` mutates, even when it is the tree
        root; an empty map yields ``/Limits [null null]``. pypdfbox's
        ``PDNumberTreeNode`` deliberately strips ``/Limits`` from a root node, so
        the merged ParentTree leaf would lack the entry PDFBox always emits.
        This re-creates the upstream shape exactly for the merged root —
        including the key INSERTION ORDER: upstream ``setNumbers`` calls
        ``setUpperLimit``/``setLowerLimit`` (which materialize ``/Limits``)
        *before* ``setItem(NUMS, ...)``, so ``/Limits`` serializes ahead of
        ``/Nums``. We re-key both entries in that order here.
        """
        from pypdfbox.cos import COSInteger

        node = parent_tree.get_cos_object()
        limits_key = COSName.get_pdf_name("Limits")
        nums_key = COSName.get_pdf_name("Nums")

        arr = COSArray()
        if numbers:
            keys = sorted(numbers)
            arr.add(COSInteger.get(keys[0]))
            arr.add(COSInteger.get(keys[-1]))
        else:
            arr.add(COSNull.NULL)
            arr.add(COSNull.NULL)

        # Reproduce upstream insertion order (/Limits before /Nums): pull the
        # /Nums value set by ``set_numbers``, stamp /Limits, then re-insert
        # /Nums so it lands after /Limits in the COSDictionary key order.
        nums_value = node.get_item(nums_key)
        node.remove_item(nums_key)
        node.set_item(limits_key, arr)
        if nums_value is not None:
            node.set_item(nums_key, nums_value)

    def _update_page_references_map(
        self,
        cloner: PDFCloneUtility,
        number_tree_as_map: dict[int, COSBase],
        obj_mapping: dict[int, COSDictionary],
    ) -> None:
        """Walk every value in a flattened parent-tree map and rewrite
        ``/Pg`` / ``/Obj`` references using ``obj_mapping``. Mirrors the
        ``Map<Integer, COSObjectable>`` overload of upstream
        ``updatePageReferences``."""
        for value in number_tree_as_map.values():
            if value is None:
                continue
            if isinstance(value, COSArray):
                self._update_page_references_array(cloner, value, obj_mapping)
            elif isinstance(value, COSDictionary):
                self._update_page_references_dict(cloner, value, obj_mapping)

    def _update_page_references_dict(
        self,
        cloner: PDFCloneUtility,
        parent_tree_entry: COSDictionary,
        obj_mapping: dict[int, COSDictionary],
    ) -> None:
        """Rewrite ``/Pg`` and ``/Obj`` on a single parent-tree dict leaf.
        Recurses into ``/K`` when present."""
        page_dict = parent_tree_entry.get_dictionary_object(_PG)
        if isinstance(page_dict, COSDictionary):
            mapped = obj_mapping.get(id(page_dict))
            if mapped is not None:
                parent_tree_entry.set_item(_PG, mapped)

        obj_dict = parent_tree_entry.get_dictionary_object(_OBJ)
        if isinstance(obj_dict, COSDictionary):
            mapped = obj_mapping.get(id(obj_dict))
            if mapped is not None:
                parent_tree_entry.set_item(_OBJ, mapped)
            else:
                # Orphan reference — clone it into the destination so the
                # new struct-tree leaf doesn't dangle into the source doc.
                if _LOG.isEnabledFor(logging.DEBUG):
                    _LOG.debug(
                        "clone potential orphan object in structure tree: "
                        "Type=%s Subtype=%s",
                        obj_dict.get_name_as_string(_TYPE),
                        obj_dict.get_name_as_string(COSName.get_pdf_name("Subtype")),
                    )
                cloned = cloner.clone_for_new_document(obj_dict)
                if cloned is not None:
                    parent_tree_entry.set_item(_OBJ, cloned)

        k_sub_entry = parent_tree_entry.get_dictionary_object(_K)
        if isinstance(k_sub_entry, COSArray):
            self._update_page_references_array(cloner, k_sub_entry, obj_mapping)
        elif isinstance(k_sub_entry, COSDictionary):
            self._update_page_references_dict(cloner, k_sub_entry, obj_mapping)

    def _update_page_references_array(
        self,
        cloner: PDFCloneUtility,
        parent_tree_entry: COSArray,
        obj_mapping: dict[int, COSDictionary],
    ) -> None:
        for i in range(parent_tree_entry.size()):
            sub_entry = parent_tree_entry.get_object(i)
            if isinstance(sub_entry, COSArray):
                self._update_page_references_array(cloner, sub_entry, obj_mapping)
            elif isinstance(sub_entry, COSDictionary):
                self._update_page_references_dict(cloner, sub_entry, obj_mapping)

    @staticmethod
    def _update_struct_parent_entries(
        page_dict: COSDictionary, struct_parent_offset: int
    ) -> None:
        """Bump ``/StructParents`` on a page and ``/StructParent`` on each
        of its annotations by ``struct_parent_offset`` so the imported
        page now points at the relocated parent-tree slot.

        Mirrors upstream ``updateStructParentEntries``. Negative existing
        values (sentinel "no parent tree entry") are left alone."""
        from pypdfbox.cos import COSInteger, COSNumber

        sp = page_dict.get_dictionary_object(_STRUCT_PARENTS)
        if isinstance(sp, COSNumber):
            current = sp.int_value()
            if current >= 0:
                page_dict.set_item(
                    _STRUCT_PARENTS, COSInteger.get(current + struct_parent_offset)
                )

        annots = page_dict.get_dictionary_object(_ANNOTS)
        if isinstance(annots, COSArray):
            for i in range(annots.size()):
                entry = annots.get_object(i)
                if not isinstance(entry, COSDictionary):
                    continue
                ap = entry.get_dictionary_object(_STRUCT_PARENT)
                if isinstance(ap, COSNumber):
                    current = ap.int_value()
                    if current >= 0:
                        entry.set_item(
                            _STRUCT_PARENT,
                            COSInteger.get(current + struct_parent_offset),
                        )

    @classmethod
    def _update_struct_parent_entries_for_resources(
        cls,
        old_resources: Any,
        new_resources: Any,
        struct_parent_offset: int,
        obj_mapping: dict[int, COSDictionary],
        visited: set[int],
    ) -> None:
        """Offset ``/StructParent`` of image XObjects and ``/StructParents``
        of form XObjects (recursing into form resources) by
        ``struct_parent_offset`` and record old-to-new mappings.

        Mirrors the ``updateStructParentEntries(PDResources, PDResources,
        ...)`` overload upstream added for PDFBOX-6301. ``visited`` holds the
        identities of source XObject streams already handled, which both
        prevents a shared XObject from being offset twice and stops endless
        recursion on a form that references itself."""
        from pypdfbox.pdmodel.graphics.form.pd_form_x_object import (
            PDFormXObject,
        )
        from pypdfbox.pdmodel.graphics.image.pd_image_x_object import (
            PDImageXObject,
        )

        if old_resources is None or new_resources is None:
            return
        for name in new_resources.get_x_object_names():
            new_x_object = new_resources.get_x_object(name)
            old_x_object = old_resources.get_x_object(name)
            if old_x_object is None:
                continue
            old_cos = old_x_object.get_cos_object()
            if id(old_cos) in visited:
                continue
            visited.add(id(old_cos))
            if isinstance(new_x_object, PDImageXObject):
                struct_parent = new_x_object.get_struct_parent()
                if struct_parent >= 0:
                    new_x_object.set_struct_parent(
                        struct_parent + struct_parent_offset
                    )
                    obj_mapping[id(old_cos)] = new_x_object.get_cos_object()
            elif isinstance(new_x_object, PDFormXObject):
                struct_parents = new_x_object.get_struct_parents()
                if struct_parents >= 0:
                    new_x_object.set_struct_parents(
                        struct_parents + struct_parent_offset
                    )
                    obj_mapping[id(old_cos)] = new_x_object.get_cos_object()
                old_form_resources = (
                    old_x_object.get_resources()
                    if isinstance(old_x_object, PDFormXObject)
                    else None
                )
                cls._update_struct_parent_entries_for_resources(
                    old_form_resources,
                    new_x_object.get_resources(),
                    struct_parent_offset,
                    obj_mapping,
                    visited,
                )

    def _merge_k_entries(
        self,
        cloner: PDFCloneUtility,
        src_struct_tree: Any,
        dest_struct_tree: Any,
    ) -> None:
        """Merge ``/K`` arrays under the destination ``/StructTreeRoot``.

        Mirrors upstream ``mergeKEntries``: if the destination's existing
        top-level /K is a single ``/Document`` whose own /K is a list of
        only Documents-or-Parts, the source's /K children are appended
        directly. Otherwise the source and destination /K entries are
        wrapped under a fresh top-level ``/Document`` dict."""
        src_root = src_struct_tree.get_cos_object()
        dest_root = dest_struct_tree.get_cos_object()
        src_k_entry = src_root.get_dictionary_object(_K)

        src_k_array = COSArray()
        cloned_src_k = cloner.clone_for_new_document(src_k_entry)
        if isinstance(cloned_src_k, COSArray):
            for i in range(cloned_src_k.size()):
                src_k_array.add(cloned_src_k.get(i))
        elif isinstance(cloned_src_k, COSDictionary):
            src_k_array.add(cloned_src_k)

        if src_k_array.size() == 0:
            return

        dst_k_array = COSArray()
        dst_k_entry = dest_root.get_dictionary_object(_K)
        if isinstance(dst_k_entry, COSArray):
            for i in range(dst_k_entry.size()):
                dst_k_array.add(dst_k_entry.get(i))
        elif isinstance(dst_k_entry, COSDictionary):
            dst_k_array.add(dst_k_entry)

        if dst_k_array.size() == 1 and isinstance(
            dst_k_array.get_object(0), COSDictionary
        ):
            top_k_dict = dst_k_array.get_object(0)
            assert isinstance(top_k_dict, COSDictionary)
            if top_k_dict.get_name(_S) == _DOCUMENT.get_name():
                k_level_one = top_k_dict.get_dictionary_object(_K)
                if isinstance(
                    k_level_one, COSArray
                ) and self._has_only_documents_or_parts(k_level_one):
                    for i in range(src_k_array.size()):
                        k_level_one.add(src_k_array.get(i))
                    self._update_parent_entry(k_level_one, top_k_dict, _PART)
                    return

        if dst_k_array.size() == 0:
            self._update_parent_entry(src_k_array, dest_root, None)
            dest_root.set_item(_K, src_k_array)
            return

        for i in range(src_k_array.size()):
            dst_k_array.add(src_k_array.get(i))
        k_level_zero = COSDictionary()
        new_struct_type = (
            _PART if self._has_only_documents_or_parts(dst_k_array) else None
        )
        self._update_parent_entry(dst_k_array, k_level_zero, new_struct_type)
        k_level_zero.set_item(_K, dst_k_array)
        k_level_zero.set_item(_P, dest_root)
        k_level_zero.set_item(_S, _DOCUMENT)
        dest_root.set_item(_K, k_level_zero)

    @staticmethod
    def _has_only_documents_or_parts(k_array: COSArray) -> bool:
        for i in range(k_array.size()):
            base = k_array.get_object(i)
            if not isinstance(base, COSDictionary):
                return False
            s = base.get_name(_S)
            if s != _DOCUMENT.get_name() and s != _PART.get_name():
                return False
        return True

    @staticmethod
    def _update_parent_entry(
        k_array: COSArray,
        new_parent: COSDictionary,
        new_structure_type: COSName | None,
    ) -> None:
        """Re-point each ``/P`` entry under ``k_array``'s child dicts at
        ``new_parent``, and (when given) overwrite their ``/S`` with
        ``new_structure_type``. Mirrors upstream ``updateParentEntry``."""
        for i in range(k_array.size()):
            sub = k_array.get_object(i)
            if isinstance(sub, COSDictionary):
                sub.set_item(_P, new_parent)
                if new_structure_type is not None:
                    sub.set_item(_S, new_structure_type)

    def _merge_role_map(
        self,
        cloner: PDFCloneUtility,
        src_struct_tree: Any,
        dest_struct_tree: Any,
    ) -> None:
        """Overlay the source ``/RoleMap`` on the destination's. The
        destination wins on conflict — duplicate keys log a warning and
        the source value is dropped, matching upstream
        ``mergeRoleMap``."""
        src_dict = src_struct_tree.get_cos_object().get_dictionary_object(_ROLE_MAP)
        if not isinstance(src_dict, COSDictionary):
            return
        dest_root = dest_struct_tree.get_cos_object()
        dest_dict = dest_root.get_dictionary_object(_ROLE_MAP)
        if not isinstance(dest_dict, COSDictionary):
            cloned = cloner.clone_for_new_document(src_dict)
            if cloned is not None:
                dest_root.set_item(_ROLE_MAP, cloned)
            return
        for key, value in list(src_dict.entry_set()):
            existing = dest_dict.get_dictionary_object(key)
            if existing is not None and existing == value:
                continue
            if dest_dict.contains_key(key):
                _LOG.warning(
                    "key '%s' already exists in destination RoleMap", key
                )
            else:
                cloned = cloner.clone_for_new_document(value)
                if cloned is not None:
                    dest_dict.set_item(key, cloned)

    def _merge_id_tree(
        self,
        cloner: PDFCloneUtility,
        src_struct_tree: Any,
        dest_struct_tree: Any,
    ) -> None:
        """Fold the source ``/IDTree`` into the destination's. Duplicate
        keys log a warning and the source entry is dropped (dest wins),
        matching upstream ``mergeIDTree``."""
        from pypdfbox.pdmodel.documentinterchange.logicalstructure.pd_structure_tree_root import (
            PDStructureElementNameTreeNode,
        )

        src_id_tree = src_struct_tree.get_id_tree()
        if src_id_tree is None:
            return
        dest_id_tree = dest_struct_tree.get_id_tree()
        src_names = self.get_id_tree_as_map(src_id_tree)
        dest_names = (
            self.get_id_tree_as_map(dest_id_tree) if dest_id_tree is not None else {}
        )
        for key, value in src_names.items():
            if key in dest_names:
                _LOG.warning(
                    "key '%s' already exists in destination IDTree", key
                )
                continue
            if value is None:
                continue
            cloned = cloner.clone_for_new_document(value)
            if cloned is not None:
                dest_names[key] = cloned
        new_id_tree = PDStructureElementNameTreeNode()
        # set_names on a name-tree wraps into PDStructureElement; feed it
        # the raw COS dict so the wrap step is a no-op.
        from pypdfbox.pdmodel.documentinterchange.logicalstructure import (
            PDStructureElement,
        )

        wrapped: dict[str, PDStructureElement] = {}
        for key, value in dest_names.items():
            if isinstance(value, COSDictionary):
                wrapped[key] = PDStructureElement(value)
        new_id_tree.set_names(wrapped)
        dest_struct_tree.set_id_tree(new_id_tree)

    # ---------- catalog scalar / wrapper helpers (upstream parity) ----------

    def merge_language(self, dest_catalog: Any, src_catalog: Any) -> None:
        """Carry ``/Lang`` from ``src_catalog`` to ``dest_catalog`` when the
        destination has none. Mirrors upstream ``mergeLanguage`` (Java
        line 943)."""
        getter = getattr(dest_catalog, "get_language", None)
        setter = getattr(dest_catalog, "set_language", None)
        src_getter = getattr(src_catalog, "get_language", None)
        if not (callable(getter) and callable(setter) and callable(src_getter)):
            return
        if getter() is None:
            src_lang = src_getter()
            if src_lang is not None:
                setter(src_lang)

    def merge_mark_info(self, dest_catalog: Any, src_catalog: Any) -> None:
        """Merge ``/MarkInfo``. Mirrors upstream ``mergeMarkInfo`` including
        the PDFBOX-6276 fixes (3.0 branch, unreleased 3.0.9): nothing is
        done when neither catalog has ``/MarkInfo``; otherwise ``Marked``,
        ``Suspects`` and ``UserProperties`` are each the OR of both inputs."""
        from pypdfbox.pdmodel.documentinterchange.logicalstructure.pd_mark_info import (
            PDMarkInfo,
        )

        dest_get = getattr(dest_catalog, "get_mark_info", None)
        dest_set = getattr(dest_catalog, "set_mark_info", None)
        src_get = getattr(src_catalog, "get_mark_info", None)
        if not (callable(dest_get) and callable(dest_set) and callable(src_get)):
            return
        dest_mark = dest_get()
        src_mark = src_get()
        if src_mark is None and dest_mark is None:
            return
        if dest_mark is None:
            dest_mark = PDMarkInfo()
        if src_mark is None:
            src_mark = PDMarkInfo()
        dest_mark.set_marked(bool(src_mark.is_marked()) or bool(dest_mark.is_marked()))
        dest_mark.set_suspect(bool(src_mark.is_suspect()) or bool(dest_mark.is_suspect()))
        dest_mark.set_user_properties(
            bool(src_mark.uses_user_properties())
            or bool(dest_mark.uses_user_properties())
        )
        dest_set(dest_mark)

    def merge_viewer_preferences(
        self,
        dest_catalog: Any,
        src_catalog: Any,
        cloner: PDFCloneUtility,
    ) -> None:
        """Merge ``/ViewerPreferences``. Mirrors upstream
        ``mergeViewerPreferences`` (Java line 899): when source has a
        ``/ViewerPreferences``, ensure destination has one too, fold the
        dictionaries together, and OR-merge the boolean toggles
        (``HideToolbar``, ``HideMenubar``, ``HideWindowUI``, ``FitWindow``,
        ``CenterWindow``, ``DisplayDocTitle``)."""
        from pypdfbox.pdmodel.pd_viewer_preferences import PDViewerPreferences

        src_getter = getattr(src_catalog, "get_viewer_preferences", None)
        if not callable(src_getter):
            return
        src_vp = src_getter()
        if src_vp is None:
            return
        dest_getter = getattr(dest_catalog, "get_viewer_preferences", None)
        dest_setter = getattr(dest_catalog, "set_viewer_preferences", None)
        if not (callable(dest_getter) and callable(dest_setter)):
            return
        dest_vp = dest_getter()
        if dest_vp is None:
            dest_vp = PDViewerPreferences()
            dest_setter(dest_vp)
        self.merge_into(
            src_vp.get_cos_object(),
            dest_vp.get_cos_object(),
            cloner,
            frozenset(),
        )

        def _maybe(get_name: str, set_name: str) -> None:
            getter = getattr(src_vp, get_name, None) or getattr(
                src_vp, get_name.replace("get_", ""), None
            )
            d_getter = getattr(dest_vp, get_name, None) or getattr(
                dest_vp, get_name.replace("get_", ""), None
            )
            d_setter = getattr(dest_vp, set_name, None)
            if not (callable(getter) and callable(d_getter) and callable(d_setter)):
                return
            try:
                if bool(getter()) or bool(d_getter()):
                    d_setter(True)
            except Exception:
                _LOG.debug("viewer-prefs toggle merge skipped", exc_info=True)

        _maybe("get_hide_toolbar", "set_hide_toolbar")
        _maybe("get_hide_menubar", "set_hide_menubar")
        _maybe("get_hide_window_ui", "set_hide_window_ui")
        _maybe("get_fit_window", "set_fit_window")
        _maybe("get_center_window", "set_center_window")
        _maybe("get_display_doc_title", "set_display_doc_title")

    def update_page_references(
        self,
        cloner: PDFCloneUtility,
        target: Any,
        obj_mapping: dict[int, COSDictionary],
    ) -> None:
        """Dispatch over upstream's three overloads of ``updatePageReferences``
        (Java lines 1403, 1432, 1482).

        - ``Map<Integer, COSObjectable>`` -> :meth:`_update_page_references_map`
        - ``COSDictionary``               -> :meth:`_update_page_references_dict`
        - ``COSArray``                    -> :meth:`_update_page_references_array`
        """
        if isinstance(target, dict):
            self._update_page_references_map(cloner, target, obj_mapping)
        elif isinstance(target, COSArray):
            self._update_page_references_array(cloner, target, obj_mapping)
        elif isinstance(target, COSDictionary):
            self._update_page_references_dict(cloner, target, obj_mapping)
        else:
            raise TypeError(
                "update_page_references: target must be a Mapping, COSArray, "
                f"or COSDictionary; got {type(target).__name__}"
            )

    # ---------- public-named aliases (upstream parity) ----------
    #
    # The implementations above keep the underscore-prefixed names because
    # existing wave tests bind to them with the SLF001-suppression marker.
    # Mirror each under its upstream-Java snake_case name so an external
    # port can call ``util.merge_acro_form(...)`` directly.

    def is_dynamic_xfa(self, acro_form: Any) -> bool:
        return self._is_dynamic_xfa(acro_form)

    def merge_into(
        self,
        src: COSDictionary,
        dst: COSDictionary,
        cloner: PDFCloneUtility,
        exclude: frozenset[COSName] | set[COSName],
    ) -> None:
        return self._merge_into(src, dst, cloner, exclude)

    def merge_acro_form(
        self,
        cloner: PDFCloneUtility,
        dest_catalog: Any,
        src_catalog: Any,
    ) -> None:
        return self._merge_acro_form(cloner, dest_catalog, src_catalog)

    def acro_form_legacy_mode(
        self,
        cloner: PDFCloneUtility,
        dest_form: Any,
        src_form: Any,
    ) -> None:
        return self._acro_form_legacy_mode(cloner, dest_form, src_form)

    def acro_form_join_fields_mode(
        self,
        cloner: PDFCloneUtility,
        dest_form: Any,
        src_form: Any,
    ) -> None:
        return self._acro_form_join_fields_mode(cloner, dest_form, src_form)

    def merge_open_action(
        self,
        cloner: PDFCloneUtility,
        src_catalog: Any,
        dest_catalog: Any,
    ) -> None:
        return self._merge_open_action(cloner, src_catalog, dest_catalog)

    def merge_role_map(
        self,
        cloner: PDFCloneUtility,
        src_struct_tree: Any,
        dest_struct_tree: Any,
    ) -> None:
        return self._merge_role_map(cloner, src_struct_tree, dest_struct_tree)

    def merge_id_tree(
        self,
        cloner: PDFCloneUtility,
        src_struct_tree: Any,
        dest_struct_tree: Any,
    ) -> None:
        return self._merge_id_tree(cloner, src_struct_tree, dest_struct_tree)

    def merge_k_entries(
        self,
        cloner: PDFCloneUtility,
        src_struct_tree: Any,
        dest_struct_tree: Any,
    ) -> None:
        return self._merge_k_entries(cloner, src_struct_tree, dest_struct_tree)

    def merge_output_intents(
        self,
        cloner: PDFCloneUtility,
        src_catalog: Any,
        dest_catalog: Any,
    ) -> None:
        return self._merge_output_intents(cloner, src_catalog, dest_catalog)

    def has_only_documents_or_parts(self, k_array: COSArray) -> bool:
        return self._has_only_documents_or_parts(k_array)

    def update_parent_entry(
        self,
        k_array: COSArray,
        new_parent: COSDictionary,
        new_structure_type: COSName | None,
    ) -> None:
        return self._update_parent_entry(k_array, new_parent, new_structure_type)

    def update_struct_parent_entries(
        self, page_dict: COSDictionary, struct_parent_offset: int
    ) -> None:
        return self._update_struct_parent_entries(page_dict, struct_parent_offset)


__all__ = [
    "AcroFormMergeMode",
    "DocumentMergeMode",
    "PDFMergerUtility",
]
