"""``PDPageTree.get`` only takes the flat-``/Kids`` shortcut when every kid is a
leaf page, so a ``/Count`` that happens to equal the ``/Kids`` length cannot
map an index onto the wrong page (PDFBox 3.0.8 ``PageTreeCycleFuzzProbe`` P22).
"""

import pytest

from pypdfbox.cos import COSArray, COSDictionary, COSInteger, COSName
from pypdfbox.pdmodel.pd_page_tree import PDPageTree

_TYPE = COSName.get_pdf_name("Type")
_KIDS = COSName.get_pdf_name("Kids")
_COUNT = COSName.get_pdf_name("Count")
_ID = COSName.get_pdf_name("ProbeID")


def _node(count: int) -> COSDictionary:
    node = COSDictionary()
    node.set_item(_TYPE, COSName.get_pdf_name("Pages"))
    node.set_item(_KIDS, COSArray())
    node.set_int(_COUNT, count)
    return node


def _leaf(identifier: str) -> COSDictionary:
    leaf = COSDictionary()
    leaf.set_item(_TYPE, COSName.get_pdf_name("Page"))
    leaf.set_string(_ID, identifier)
    return leaf


def test_empty_pages_kid_with_matching_count_is_not_a_flat_array() -> None:
    # /Count 2 == two /Kids, but the first kid is a /Pages node with /Count 0:
    # only one page is reachable, so get(1) is "not found", as upstream.
    root = _node(2)
    hidden = _node(0)
    hidden.get_dictionary_object(_KIDS).add(_leaf("hidden"))
    root.get_dictionary_object(_KIDS).add(hidden)
    root.get_dictionary_object(_KIDS).add(_leaf("direct"))
    tree = PDPageTree(root)
    assert tree.get(0).get_cos_object().get_string(_ID) == "direct"
    with pytest.raises(RuntimeError, match="not found"):
        tree.get(1)


def test_non_dictionary_kid_shifts_positions() -> None:
    # A non-dictionary /Kids entry is skipped, so page 2 does not exist.
    root = _node(2)
    root.get_dictionary_object(_KIDS).add(COSInteger.get(7))
    root.get_dictionary_object(_KIDS).add(_leaf("only"))
    tree = PDPageTree(root)
    assert tree.get(0).get_cos_object().get_string(_ID) == "only"
    with pytest.raises(RuntimeError, match="not found"):
        tree.get(1)


def test_flat_tree_lookups_stay_correct_after_growth() -> None:
    root = _node(0)
    tree = PDPageTree(root)
    for i in range(5):
        tree.add(_leaf(f"p{i}"))
    assert [tree.get(i).get_cos_object().get_string(_ID) for i in range(5)] == [
        f"p{i}" for i in range(5)
    ]
    tree.add(_leaf("p5"))
    assert tree.get(5).get_cos_object().get_string(_ID) == "p5"
