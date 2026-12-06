"""PDFBOX-6391: shared objects are cloned / merged only once when merging
and splitting."""

from pypdfbox.cos import COSArray, COSDictionary, COSInteger, COSName
from pypdfbox.multipdf import PDFCloneUtility
from pypdfbox.multipdf.splitter import Splitter
from pypdfbox.pdmodel import PDDocument, PDPage
from pypdfbox.pdmodel.documentinterchange.logicalstructure.pd_structure_tree_root import (
    PDStructureTreeRoot,
)

_K = COSName.get_pdf_name("K")


def _element(page: PDPage | None, kids) -> COSDictionary:  # type: ignore[no-untyped-def]
    element = COSDictionary()
    element.set_item(COSName.TYPE, COSName.get_pdf_name("StructElem"))
    element.set_item(COSName.get_pdf_name("S"), COSName.P)
    if page is not None:
        element.set_item(COSName.get_pdf_name("Pg"), page)
    element.set_item(_K, kids)
    return element


def test_split_shared_k_array_cloned_once_per_parent() -> None:
    # The same /K array referenced twice under the same parent yields one
    # clone, referenced twice, as upstream's KCloner.arrayClones does.
    doc = PDDocument()
    page = PDPage()
    doc.add_page(page)
    shared = COSArray()
    shared.add(_element(page, COSInteger.ZERO))
    k = COSArray()
    k.add(shared)
    k.add(shared)
    root = PDStructureTreeRoot()
    root.set_k(k)
    doc.get_document_catalog().set_structure_tree_root(root)
    (split,) = Splitter().split(doc)
    try:
        dst_k = split.get_document_catalog().get_struct_tree_root().get_cos_object()
        cloned = dst_k.get_dictionary_object(_K)
        assert isinstance(cloned, COSArray)
        assert cloned.size() == 2
        first = cloned.get_object(0)
        assert isinstance(first, COSArray)
        assert first is not shared
        assert cloned.get_object(1) is first
    finally:
        split.close()
        doc.close()


def test_split_k_array_cycle_terminates() -> None:
    # An array that contains itself: the in-progress entry stops the cycle.
    doc = PDDocument()
    page = PDPage()
    doc.add_page(page)
    k = COSArray()
    k.add(_element(page, COSInteger.ZERO))
    k.add(k)
    root = PDStructureTreeRoot()
    root.set_k(k)
    doc.get_document_catalog().set_structure_tree_root(root)
    (split,) = Splitter().split(doc)
    try:
        cloned = (
            split.get_document_catalog()
            .get_struct_tree_root()
            .get_cos_object()
            .get_dictionary_object(_K)
        )
        assert isinstance(cloned, COSArray)
        assert cloned.size() == 1
    finally:
        split.close()
        doc.close()


def test_split_shared_dropped_element_not_cloned_again(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # An element that is dropped for a chunk (its kids belong to another
    # page) is remembered, so a second reference does not walk it again.
    doc = PDDocument()
    page1 = PDPage()
    page2 = PDPage()
    doc.add_page(page1)
    doc.add_page(page2)
    leaf = _element(page2, COSInteger.ZERO)
    kids = COSArray()
    kids.add(leaf)
    div = _element(None, kids)
    k = COSArray()
    k.add(_element(page1, COSInteger.ZERO))
    k.add(div)
    k.add(div)
    root = PDStructureTreeRoot()
    root.set_k(k)
    doc.get_document_catalog().set_structure_tree_root(root)

    visits: dict[int, int] = {}
    original = Splitter._k_clone_head

    def counting(self, info, *args):  # type: ignore[no-untyped-def]
        visits[id(info[0])] = visits.get(id(info[0]), 0) + 1
        return original(self, info, *args)

    monkeypatch.setattr(Splitter, "_k_clone_head", counting)
    result = Splitter().split(doc)
    try:
        assert len(result) == 2
        # once per destination document
        assert visits[id(div)] == 2
    finally:
        for split in result:
            split.close()
        doc.close()


def test_clone_merge_skips_value_shared_with_target() -> None:
    # Upstream cloneMerge returns when the source value is the target value
    # itself; merging it into itself would duplicate its elements.
    with PDDocument() as doc:
        shared = COSArray()
        shared.add(COSInteger.ONE)
        source = COSDictionary()
        source.set_item(_K, shared)
        target = COSDictionary()
        target.set_item(_K, shared)
        PDFCloneUtility(doc).clone_merge(source, target)
        assert shared.size() == 1
