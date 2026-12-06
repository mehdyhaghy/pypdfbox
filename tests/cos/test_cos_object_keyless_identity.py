"""Keyless ``COSObject`` references compare by identity.

``COSObject`` equality is by ``(object number, generation)`` in pypdfbox, but
a reference whose key was never set or was cleared (``set_key(None)``, as
``reset_imported_object_keys`` does on page import) reports ``0 0 R``.
Upstream compares ``COSObject`` by identity, so two such references must not
collide in caches keyed by ``COSObject``.
"""

from __future__ import annotations

from pypdfbox.cos import COSInteger, COSObject


def test_keyed_references_compare_by_number() -> None:
    a = COSObject(7, 0, resolved=COSInteger.get(1))
    b = COSObject(7, 0, resolved=COSInteger.get(1))
    assert a == b
    assert hash(a) == hash(b)


def test_keyless_references_compare_by_identity() -> None:
    a = COSObject(7, 0, resolved=COSInteger.get(1))
    b = COSObject(8, 0, resolved=COSInteger.get(2))
    a.set_key(None)
    b.set_key(None)
    assert a.get_object_number() == b.get_object_number() == 0
    assert a != b
    assert a == a
    cache = {a: "first", b: "second"}
    assert cache[a] == "first"
    assert cache[b] == "second"

