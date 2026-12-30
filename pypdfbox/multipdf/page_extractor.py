import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pypdfbox.pdmodel.pd_document import PDDocument


_LOG = logging.getLogger(__name__)


class PageExtractor:
    """Extract one or more sequential pages and create a new
    :class:`PDDocument`. Mirrors
    ``org.apache.pdfbox.multipdf.PageExtractor``.

    Upstream delegates to :class:`Splitter` configured with a single split
    boundary covering ``[startPage..endPage]``, and so does this port now
    that :class:`Splitter` is fully ported (the earlier bespoke page-walk
    was a stop-gap while the ported ``Splitter`` did not yet exist — an
    earlier closed deferral). The extracted
    document therefore inherits all of Splitter's per-page behaviour:
    annotation cloning, ``/B`` bead removal, structure-tree clone,
    cross-chunk destination fix-up, and inherited page-geometry
    materialisation (``/MediaBox`` / ``/CropBox`` / ``/Rotate``).
    Document information and viewer preferences are carried across by
    Splitter's :meth:`Splitter.create_new_document`.

    Page numbers are **1-based and inclusive** at both ends, matching
    upstream:

    - ``startPage < 1``  -> clamped up to 1.
    - ``endPage > N``    -> clamped down to ``source.get_number_of_pages()``.
    - an empty clamped range, such as ``startPage > endPage``, pages 0 to 0
      or a range past the end of the document -> returns an empty
      ``PDDocument`` (PDFBOX-6321).

    The :meth:`_copy_document_information` / :meth:`_copy_viewer_preferences`
    helpers are retained as no-longer-internally-called compatibility
    shims (Splitter now performs the copy); they remain available for
    callers / tests that invoked them directly.
    """

    def __init__(
        self,
        source_document: PDDocument,
        start_page: int = 1,
        end_page: int | None = None,
    ) -> None:
        self._source_document = source_document
        self._start_page = start_page
        # ``end_page=None`` mirrors upstream's no-arg constructor which sets
        # ``endPage = sourceDocument.getNumberOfPages()``.
        self._end_page = (
            source_document.get_number_of_pages() if end_page is None else end_page
        )

    # ---------- accessors (mirror upstream getters/setters) ----------

    def get_start_page(self) -> int:
        return self._start_page

    def set_start_page(self, start_page: int) -> None:
        self._start_page = start_page

    def get_end_page(self) -> int:
        return self._end_page

    def set_end_page(self, end_page: int) -> None:
        self._end_page = end_page

    # ---------- core ----------

    def extract(self) -> PDDocument:
        """Build and return a new :class:`PDDocument` containing the
        ``[start_page..end_page]`` range (1-based, inclusive on both ends).

        Mirrors upstream ``PageExtractor.extract``, including its delegation
        to :class:`Splitter`, so the extracted document inherits Splitter's
        annotation cloning, ``/B`` bead removal, structure-tree clone,
        destination fix-up, and inherited-attribute materialisation. A range
        that covers no page of the source returns an empty document
        (PDFBOX-6321).
        """
        # Local import to dodge an import cycle: ``pypdfbox.pdmodel``
        # transitively imports lots of submodules and we don't want
        # ``import pypdfbox.multipdf`` to drag the entire pdmodel surface
        # in at module-load time.
        from pypdfbox.multipdf.splitter import Splitter
        from pypdfbox.pdmodel.pd_document import PDDocument

        first_page = max(self._start_page, 1)
        last_page = min(self._end_page, self._source_document.get_number_of_pages())
        if first_page > last_page:
            return PDDocument()

        splitter = Splitter()
        splitter.set_start_page(first_page)
        splitter.set_end_page(last_page)
        splitter.set_split_at_page(last_page - first_page + 1)
        split = splitter.split(self._source_document)
        return split[0]

    # ---------- helpers ----------

    def _copy_document_information(self, target: PDDocument) -> None:
        """Best-effort copy of the source ``/Info`` dictionary onto
        ``target``. Mirrors upstream's
        ``extractedDocument.setDocumentInformation(sourceDocument.
        getDocumentInformation())`` — failures are swallowed because
        an extracted document without /Info is still well-formed."""
        try:
            info = self._source_document.get_document_information()
        except Exception as exc:
            _LOG.debug("get_document_information failed: %s", exc)
            return
        if info is None:
            return
        try:
            target.set_document_information(info)
        except Exception as exc:
            _LOG.debug("set_document_information failed: %s", exc)

    def _copy_viewer_preferences(self, target: PDDocument) -> None:
        """Best-effort copy of the source catalog's ``/ViewerPreferences``
        onto ``target``'s catalog. Mirrors upstream's
        ``extractedDocument.getDocumentCatalog().setViewerPreferences(
        sourceDocument.getDocumentCatalog().getViewerPreferences())``."""
        try:
            src_catalog = self._source_document.get_document_catalog()
            dst_catalog = target.get_document_catalog()
        except Exception as exc:
            _LOG.debug("get_document_catalog failed: %s", exc)
            return
        try:
            prefs = src_catalog.get_viewer_preferences()
        except Exception as exc:
            _LOG.debug("get_viewer_preferences failed: %s", exc)
            return
        if prefs is None:
            return
        try:
            dst_catalog.set_viewer_preferences(prefs)
        except Exception as exc:
            _LOG.debug("set_viewer_preferences failed: %s", exc)


__all__ = ["PageExtractor"]
