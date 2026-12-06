"""PDFBOX-6347 follow-up: the pypdfbox tree walks beyond ``get_kids`` /
``get_tree_as_map`` (``get_numbers``, ``get_value``, ``flatten``,
``get_number_of_values`` and the merger's tree-as-map helpers) skip a
``/Kids`` cycle instead of recursing forever."""

import logging

import pytest

from pypdfbox.cos import COSArray, COSBase, COSDictionary, COSInteger, COSName, COSString
from pypdfbox.multipdf.pdf_merger_utility import PDFMergerUtility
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


def _num_leaf(key: int, value: int) -> COSDictionary:
    leaf = COSDictionary()
    nums = COSArray()
    nums.add(COSInteger.get(key))
    nums.add(COSInteger.get(value))
    leaf.set_item(COSName.get_pdf_name("Nums"), nums)
    return leaf


def _name_leaf(key: str, value: str) -> COSDictionary:
    leaf = COSDictionary()
    names = COSArray()
    names.add(COSString(key))
    names.add(COSString(value))
    leaf.set_item(COSName.get_pdf_name("Names"), names)
    return leaf


def _cyclic_root(leaf: COSDictionary) -> COSDictionary:
    # root -> mid -> (leaf, root); no /Limits, so lookups visit every kid
    root = COSDictionary()
    mid = COSDictionary()
    mid_kids = COSArray()
    mid_kids.add(leaf)
    mid_kids.add(root)
    mid.set_item(COSName.KIDS, mid_kids)
    root_kids = COSArray()
    root_kids.add(mid)
    root.set_item(COSName.KIDS, root_kids)
    return root


def _self_cycle() -> COSDictionary:
    node = COSDictionary()
    kids = COSArray()
    kids.add(node)
    node.set_item(COSName.KIDS, kids)
    return node


# ---------- number tree ----------


def test_get_numbers_self_cycle_logs_and_returns(caplog: pytest.LogCaptureFixture) -> None:
    node = _IntNumberTreeNode(_self_cycle())
    with caplog.at_level(logging.WARNING):
        assert node.get_numbers() == {}
    assert "Skip cycle in number tree" in caplog.text


def test_get_numbers_indirect_cycle_keeps_leaf_values() -> None:
    node = _IntNumberTreeNode(_cyclic_root(_num_leaf(7, 70)))
    assert node.get_numbers() == {7: 70}


def test_get_numbers_still_flattens_kids_only_tree() -> None:
    # The reason pypdfbox keeps the /Kids descent: a split tree has no
    # /Nums on its root, and merge() / build_parent_tree read it whole.
    tree = _IntNumberTreeNode()
    tree.set_numbers({i: i * 10 for i in range(100)})
    assert tree.get_cos_object().get_dictionary_object(COSName.get_pdf_name("Nums")) is None
    numbers = tree.get_numbers()
    assert numbers is not None
    assert len(numbers) == 100
    assert numbers[99] == 990


def test_number_get_value_cycle_finds_leaf_and_misses_cleanly() -> None:
    node = _IntNumberTreeNode(_cyclic_root(_num_leaf(7, 70)))
    assert node.get_value(7) == 70
    assert node.get_value(8) is None
    assert 8 not in node


def test_number_get_value_self_cycle_logs(caplog: pytest.LogCaptureFixture) -> None:
    node = _IntNumberTreeNode(_self_cycle())
    with caplog.at_level(logging.WARNING):
        assert node.get_value(1) is None
    assert "Skip cycle in number tree" in caplog.text
    assert "does not have" not in caplog.text


def test_number_get_number_of_values_cycle() -> None:
    node = _IntNumberTreeNode(_cyclic_root(_num_leaf(7, 70)))
    assert node.get_number_of_values() == 1


def test_number_merge_from_cyclic_tree() -> None:
    target = _IntNumberTreeNode()
    target.merge(_IntNumberTreeNode(_cyclic_root(_num_leaf(7, 70))))
    assert target.get_numbers() == {7: 70}


# ---------- name tree ----------


def test_name_get_value_cycle_finds_leaf_and_misses_cleanly() -> None:
    node = PDStringNameTreeNode(_cyclic_root(_name_leaf("a", "1")))
    assert node.get_value("a") == "1"
    assert node.get_value("b") is None
    assert "b" not in node


def test_name_get_value_self_cycle_logs(caplog: pytest.LogCaptureFixture) -> None:
    node = PDStringNameTreeNode(_self_cycle())
    with caplog.at_level(logging.WARNING):
        assert node.get_value("a") is None
    assert "Skip cycle in name tree" in caplog.text
    assert "does not have" not in caplog.text


def test_name_flatten_and_count_cycle() -> None:
    node = PDStringNameTreeNode(_cyclic_root(_name_leaf("a", "1")))
    assert node.flatten() == {"a": "1"}
    assert node.get_number_of_values() == 1


def test_name_get_names_is_one_level_only() -> None:
    # get_names already matches upstream: no /Kids descent, so no cycle risk.
    assert PDStringNameTreeNode(_self_cycle()).get_names() is None


def test_name_merge_from_cyclic_tree() -> None:
    target = PDStringNameTreeNode()
    target.merge(PDStringNameTreeNode(_cyclic_root(_name_leaf("a", "1"))))
    assert target.get_names() == {"a": "1"}


# ---------- merger helpers ----------


def test_merger_number_tree_as_map_cycle(caplog: pytest.LogCaptureFixture) -> None:
    tree = _IntNumberTreeNode(_cyclic_root(_num_leaf(7, 70)))
    with caplog.at_level(logging.WARNING):
        result = PDFMergerUtility.get_number_tree_as_map(tree)
    assert result == {7: 70}
    assert "Skip cycle in number tree" in caplog.text


def test_merger_id_tree_as_map_cycle(caplog: pytest.LogCaptureFixture) -> None:
    tree = PDStringNameTreeNode(_cyclic_root(_name_leaf("a", "1")))
    with caplog.at_level(logging.WARNING):
        result = PDFMergerUtility.get_id_tree_as_map(tree)
    assert list(result) == ["a"]
    assert "Skip cycle in name tree" in caplog.text
