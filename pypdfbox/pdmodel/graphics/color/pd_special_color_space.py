from pypdfbox.cos import COSArray, COSBase, COSName

from .pd_color_space import PDColorSpace


def nested_color_space_name(entry: COSBase | None) -> str | None:
    """Return the kind of an array color space nested in another one, or
    ``None`` if ``entry`` is not a color space array. The special color spaces
    check it before they create the nested color space, so that a color space
    that contains itself can't recurse endlessly (PDFBOX-6421)."""
    if isinstance(entry, COSArray) and entry.size() >= 1:
        head = entry.get_object(0)
        if isinstance(head, COSName):
            name = head.get_name()
            return "Indexed" if name == "I" else name
    return None


class PDSpecialColorSpace(PDColorSpace):
    """Special colour spaces add features or properties to an underlying
    colour space. Mirrors PDFBox
    ``org.apache.pdfbox.pdmodel.graphics.color.PDSpecialColorSpace``.

    Upstream declares no members of its own — it is an intermediate abstract
    marker between ``PDColorSpace`` and the concrete special color spaces
    (``PDSeparation``, ``PDDeviceN``, ``PDIndexed``, ``PDPattern``). The
    constructor simply forwards to ``PDColorSpace`` so the array-form slot is
    populated identically.
    """


__all__ = ["PDSpecialColorSpace"]
