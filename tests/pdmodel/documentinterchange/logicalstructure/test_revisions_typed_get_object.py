"""``Revisions.get_object`` returns the typed value as added, like upstream's
``Revisions<T>`` (``List<T>`` storage), not the backing COS object."""

from pypdfbox.cos import COSArray, COSDictionary, COSName
from pypdfbox.pdmodel.documentinterchange.logicalstructure import (
    PDAttributeObject,
    PDStructureElement,
)
from pypdfbox.pdmodel.documentinterchange.logicalstructure.revisions import (
    Revisions,
)
from pypdfbox.pdmodel.documentinterchange.taggedpdf import PDTableAttributeObject


def test_get_object_returns_added_wrapper() -> None:
    attr = PDTableAttributeObject()
    revs: Revisions[PDAttributeObject] = Revisions()
    revs.add_object(attr, 3)
    assert revs.get_object(0) is attr
    assert revs.get_object_at(0) is attr
    assert list(revs) == [attr]
    # The backing array still holds the COS dictionary for serialization.
    assert revs.to_cos_array().get_object(0) is attr.get_cos_object()


def test_set_object_at_and_remove_at_keep_wrapper() -> None:
    first = PDTableAttributeObject()
    second = PDTableAttributeObject()
    revs: Revisions[PDAttributeObject] = Revisions()
    revs.add_object(first, 0)
    revs.set_object_at(0, second)
    assert revs.get_object(0) is second
    assert revs.remove_at(0) is second
    assert revs.size() == 0


def test_wrapped_array_without_wrappers_returns_raw_cos() -> None:
    raw = COSDictionary()
    arr = COSArray()
    arr.add(raw)
    revs: Revisions[COSDictionary] = Revisions(arr)
    assert revs.get_object(0) is raw


def test_structure_element_attributes_are_typed() -> None:
    table = COSDictionary()
    table.set_name(COSName.get_pdf_name("O"), "Table")
    elem = PDStructureElement(structure_type="TD")
    elem.get_cos_object().set_item(COSName.get_pdf_name("A"), table)
    obj = elem.get_attributes().get_object(0)
    assert isinstance(obj, PDTableAttributeObject)
    assert obj.get_cos_object() is table
