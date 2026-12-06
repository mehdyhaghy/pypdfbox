"""Wave 1349 coverage-boost tests for :mod:`pypdfbox.tools.extract_images`.

Targets the three uncovered branches left by wave 1319/1332:

* line 66 — soft-mask present but its ``get_group()`` returns ``None`` →
  ``continue`` skips the dispatch.
* lines 70-71 — ``copy_into_graphics_state`` / ``process_soft_mask``
  raise ``AttributeError`` / ``NotImplementedError`` → swallowed by the
  outer ``try``/``except``.
"""

from typing import Any

from pypdfbox.tools import extract_images


def test_run_soft_mask_with_none_group_skipped() -> None:
    """When ``soft_mask.get_group()`` returns ``None``, the loop body
    short-circuits at line 66 without dispatching ``process_soft_mask``."""
    outer = extract_images.ExtractImages()

    class _SoftMaskNoGroup:
        def get_group(self) -> Any:
            return None

    class _ExtGState:
        def get_soft_mask_typed(self) -> _SoftMaskNoGroup:
            return _SoftMaskNoGroup()

    class _Resources:
        def get_ext_g_state_names(self) -> list[str]:
            return ["GS-no-group"]

        def get_ext_g_state(self, _name: str) -> _ExtGState:
            return _ExtGState()

    class _Page:
        def get_resources(self) -> _Resources:
            return _Resources()

    engine = extract_images.ImageGraphicsEngine(page=_Page(), outer=outer)
    engine.process_page = lambda _p: None  # type: ignore[method-assign]
    captured: list[object] = []
    engine.process_soft_mask = lambda g: captured.append(g)  # type: ignore[method-assign]
    engine.get_graphics_state = lambda: object()  # type: ignore[method-assign]
    engine.run()
    # Group was None → process_soft_mask never called.
    assert captured == []


def test_run_soft_mask_copy_into_graphics_state_raises_swallowed() -> None:
    """If ``copy_into_graphics_state`` raises ``AttributeError`` /
    ``NotImplementedError``, the outer try-except at lines 67-71 swallows
    it and the loop continues without crashing."""
    outer = extract_images.ExtractImages()

    class _Group:
        pass

    group = _Group()

    class _SoftMask:
        def get_group(self) -> _Group:
            return group

    class _ExtGState:
        def get_soft_mask_typed(self) -> _SoftMask:
            return _SoftMask()

        def copy_into_graphics_state(self, _state: object) -> None:
            raise AttributeError("synthetic: copy_into_graphics_state unsupported")

    class _Resources:
        def get_ext_g_state_names(self) -> list[str]:
            return ["GS-raises"]

        def get_ext_g_state(self, _name: str) -> _ExtGState:
            return _ExtGState()

    class _Page:
        def get_resources(self) -> _Resources:
            return _Resources()

    engine = extract_images.ImageGraphicsEngine(page=_Page(), outer=outer)
    engine.process_page = lambda _p: None  # type: ignore[method-assign]
    captured: list[object] = []
    engine.process_soft_mask = lambda g: captured.append(g)  # type: ignore[method-assign]
    engine.get_graphics_state = lambda: object()  # type: ignore[method-assign]
    # Should not raise; exception is caught and the loop moves on.
    engine.run()
    # process_soft_mask never reached because copy_into_graphics_state raised first.
    assert captured == []


def test_run_soft_mask_process_soft_mask_raises_swallowed() -> None:
    """If ``process_soft_mask`` raises ``NotImplementedError`` after the
    state copy succeeds, the same outer try-except swallows it."""
    outer = extract_images.ExtractImages()

    class _Group:
        pass

    class _SoftMask:
        def get_group(self) -> _Group:
            return _Group()

    class _ExtGState:
        def get_soft_mask_typed(self) -> _SoftMask:
            return _SoftMask()

        def copy_into_graphics_state(self, _state: object) -> None:
            return None

    class _Resources:
        def get_ext_g_state_names(self) -> list[str]:
            return ["GS"]

        def get_ext_g_state(self, _name: str) -> _ExtGState:
            return _ExtGState()

    class _Page:
        def get_resources(self) -> _Resources:
            return _Resources()

    engine = extract_images.ImageGraphicsEngine(page=_Page(), outer=outer)
    engine.process_page = lambda _p: None  # type: ignore[method-assign]

    def _raise(_g: object) -> None:
        raise NotImplementedError("synthetic: process_soft_mask unsupported")

    engine.process_soft_mask = _raise  # type: ignore[method-assign]
    engine.get_graphics_state = lambda: object()  # type: ignore[method-assign]
    engine.run()  # no exception


def test_run_real_ext_g_state_soft_mask_reaches_group() -> None:
    """With real objects, an ExtGState ``/SMask`` resolves through the typed
    ``PDSoftMask`` and its ``/G`` group is processed. ``run`` used to call
    ``get_group`` on the raw ``COSDictionary`` and raise ``AttributeError``."""
    from pypdfbox.cos import COSDictionary, COSName
    from pypdfbox.pdmodel.common import PDRectangle
    from pypdfbox.pdmodel.graphics.form.pd_form_x_object import PDFormXObject
    from pypdfbox.pdmodel.graphics.state.pd_extended_graphics_state import (
        PDExtendedGraphicsState,
    )
    from pypdfbox.pdmodel.pd_document import PDDocument
    from pypdfbox.pdmodel.pd_page import PDPage
    from pypdfbox.pdmodel.pd_resources import PDResources

    with PDDocument() as doc:
        page = PDPage(PDRectangle(0, 0, 100, 100))
        doc.add_page(page)
        form = PDFormXObject(doc)
        form.set_b_box(PDRectangle(0, 0, 100, 100))
        group = COSDictionary()
        group.set_item(COSName.get_pdf_name("S"), COSName.get_pdf_name("Transparency"))
        form.get_cos_object().set_item(COSName.get_pdf_name("Group"), group)
        smask = COSDictionary()
        smask.set_item(COSName.get_pdf_name("S"), COSName.get_pdf_name("Luminosity"))
        smask.set_item(COSName.get_pdf_name("G"), form.get_cos_object())
        gs = PDExtendedGraphicsState()
        gs.get_cos_object().set_item(COSName.get_pdf_name("SMask"), smask)
        resources = PDResources()
        resources.add(gs)
        page.set_resources(resources)

        engine = extract_images.ImageGraphicsEngine(
            page=page, outer=extract_images.ExtractImages()
        )
        captured: list[object] = []
        engine.process_soft_mask = lambda g: captured.append(g)  # type: ignore[method-assign]
        engine.run()
    assert len(captured) == 1
    assert captured[0].get_cos_object() is form.get_cos_object()
