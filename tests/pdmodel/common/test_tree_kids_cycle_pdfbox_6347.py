"""PDFBOX-6347: a ``/Kids`` cycle in a name or number tree is skipped by
``get_tree_as_map`` instead of recursing forever."""

import logging

import pytest

from pypdfbox.cos import COSArray, COSBase, COSDictionary, COSInteger, COSName, COSString
from pypdfbox.pdmodel.common.pd_number_tree_node import PDNumberTreeNode
from pypdfbox.pdmodel.common.pd_string_name_tree_node import PDStringNameTreeNode


class _IntNumberTreeNode(PDNumberTreeNode[int]):
    def convert_cos_to_value(self, base: COSBase) -> int:
        assert isinstance(base, COSInteger)
        return int(base.value)

    def convert_value_to_cos(self, value: int) -> COSBase:
        return COSInteger.get(value)

    def create_child_node(self, dic: COSDictionary) -> _IntNumberTreeNode:
        return _IntNumberTreeNode(dic)


def _name_leaf(key: str, value: str) -> COSDictionary:
    leaf = COSDictionary()
    names = COSArray()
    names.add(COSString(key))
    names.add(COSString(value))
    leaf.set_item(COSName.get_pdf_name("Names"), names)
    return leaf


def _num_leaf(key: int, value: int) -> COSDictionary:
    leaf = COSDictionary()
    nums = COSArray()
    nums.add(COSInteger.get(key))
    nums.add(COSInteger.get(value))
    leaf.set_item(COSName.get_pdf_name("Nums"), nums)
    return leaf


def test_name_tree_self_cycle_logs_and_returns(caplog: pytest.LogCaptureFixture) -> None:
    node = PDStringNameTreeNode()
    node.set_kids([node])
    with caplog.at_level(logging.WARNING):
        assert node.get_tree_as_map() == {}
    assert "Skip cycle in name tree" in caplog.text


def test_name_tree_indirect_cycle_keeps_leaf_values() -> None:
    # root -> mid -> (leaf, root): the leaf is read once, the cycle skipped
    root_dict = COSDictionary()
    mid = COSDictionary()
    mid_kids = COSArray()
    mid_kids.add(_name_leaf("a", "1"))
    mid_kids.add(root_dict)
    mid.set_item(COSName.KIDS, mid_kids)
    root_kids = COSArray()
    root_kids.add(mid)
    root_dict.set_item(COSName.KIDS, root_kids)

    assert PDStringNameTreeNode(root_dict).get_tree_as_map() == {"a": "1"}


def test_name_tree_get_kids_is_not_affected_by_previous_walks() -> None:
    node = PDStringNameTreeNode()
    node.set_kids([node])
    node.get_tree_as_map()
    kids = node.get_kids()
    assert kids is not None
    assert len(kids) == 1


def test_number_tree_self_cycle_logs_and_returns(caplog: pytest.LogCaptureFixture) -> None:
    node = _IntNumberTreeNode()
    node.set_kids([node])
    with caplog.at_level(logging.WARNING):
        assert node.get_tree_as_map() == {}
    assert "Skip cycle in number tree" in caplog.text


def test_number_tree_indirect_cycle_keeps_leaf_values() -> None:
    root_dict = COSDictionary()
    mid = COSDictionary()
    mid_kids = COSArray()
    mid_kids.add(_num_leaf(7, 70))
    mid_kids.add(root_dict)
    mid.set_item(COSName.KIDS, mid_kids)
    root_kids = COSArray()
    root_kids.add(mid)
    root_dict.set_item(COSName.KIDS, root_kids)

    assert _IntNumberTreeNode(root_dict).get_tree_as_map() == {7: 70}


def test_shared_kids_array_is_read_once() -> None:
    # Java's visited set keys on the /Kids array: two nodes sharing one
    # array expand it only once.
    shared = COSArray()
    shared.add(_num_leaf(1, 10))
    a = COSDictionary()
    a.set_item(COSName.KIDS, shared)
    b = COSDictionary()
    b.set_item(COSName.KIDS, shared)
    root_kids = COSArray()
    root_kids.add(a)
    root_kids.add(b)
    root = COSDictionary()
    root.set_item(COSName.KIDS, root_kids)

    assert _IntNumberTreeNode(root).get_tree_as_map() == {1: 10}
