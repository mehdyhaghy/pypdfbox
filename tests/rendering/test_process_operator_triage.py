"""``PDFRenderer.process_operator`` runs upstream's ``operatorException``
triage instead of swallowing every error.

Upstream ``PDFStreamEngine.processOperator`` catches only ``IOException``
(``OSError`` here) and hands it to ``operatorException``: the recoverable
kinds are logged and processing continues, any other ``IOException`` is
rethrown, and unchecked exceptions are never caught.
"""

import logging
import zlib
from typing import Any

import pytest

from pypdfbox.contentstream.operator import Operator
from pypdfbox.contentstream.operator.state.empty_graphics_stack_exception import (
    EmptyGraphicsStackException,
)
from pypdfbox.contentstream.operator_processor import MissingOperandException
from pypdfbox.cos import COSDictionary, COSName, COSStream
from pypdfbox.filter.missing_image_reader_exception import (
    MissingImageReaderException,
)
from pypdfbox.pdmodel import PDDocument, PDPage, PDRectangle
from pypdfbox.pdmodel.missing_resource_exception import MissingResourceException
from pypdfbox.rendering import PDFRenderer
from pypdfbox.rendering import pdf_renderer as renderer_module
from pypdfbox.rendering.pdf_renderer import _GState

_LOGGER = "pypdfbox.contentstream.pdf_stream_engine"


def _prepared_renderer() -> tuple[PDDocument, PDFRenderer]:
    doc = PDDocument()
    doc.add_page(PDPage(PDRectangle(0.0, 0.0, 20.0, 20.0)))
    renderer = PDFRenderer(doc)
    renderer._gs_stack = [_GState()]
    renderer._device_ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    return doc, renderer


def _raising(exc: BaseException) -> Any:
    def handler(_renderer: Any, _op: Any, _operands: list[Any]) -> None:
        raise exc

    return handler


def _corrupt_inflate() -> OSError:
    try:
        zlib.decompress(b"not a zlib stream")
    except zlib.error as cause:
        err = OSError("inflate failed")
        err.__cause__ = cause
        return err
    raise AssertionError("zlib accepted garbage")


@pytest.mark.parametrize(
    ("exc", "level"),
    [
        (MissingOperandException(Operator.get_operator("rg"), []), logging.ERROR),
        (MissingResourceException("Missing XObject: Im9"), logging.ERROR),
        (MissingImageReaderException("no JPX reader"), logging.ERROR),
        (EmptyGraphicsStackException(), logging.WARNING),
    ],
    ids=["missing_operand", "missing_resource", "missing_image_reader", "empty_stack"],
)
def test_recoverable_exceptions_are_logged_and_swallowed(
    monkeypatch: pytest.MonkeyPatch, caplog: Any, exc: OSError, level: int
) -> None:
    doc, renderer = _prepared_renderer()
    try:
        monkeypatch.setitem(renderer_module._DISPATCH, "rg", _raising(exc))
        caplog.set_level(logging.DEBUG, logger=_LOGGER)
        renderer.process_operator("rg", [])
        records = [r for r in caplog.records if r.name == _LOGGER]
        assert [r.levelno for r in records] == [level]
        assert str(exc) in records[0].getMessage()
    finally:
        doc.close()


def test_any_os_error_from_do_is_logged_as_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    doc, renderer = _prepared_renderer()
    try:
        monkeypatch.setitem(
            renderer_module._DISPATCH, "Do", _raising(OSError("broken form"))
        )
        caplog.set_level(logging.DEBUG, logger=_LOGGER)
        renderer.process_operator("Do", [COSName.get_pdf_name("Fm0")])
        assert any(
            r.levelno == logging.WARNING and "broken form" in r.getMessage()
            for r in caplog.records
        )
    finally:
        doc.close()


def test_os_error_caused_by_corrupt_inflate_is_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc, renderer = _prepared_renderer()
    try:
        monkeypatch.setitem(renderer_module._DISPATCH, "BI", _raising(_corrupt_inflate()))
        renderer.process_operator("BI", [])
    finally:
        doc.close()


def test_other_os_error_is_rethrown(monkeypatch: pytest.MonkeyPatch) -> None:
    doc, renderer = _prepared_renderer()
    try:
        monkeypatch.setitem(
            renderer_module._DISPATCH, "Tf", _raising(OSError("font stream broken"))
        )
        with pytest.raises(OSError, match="font stream broken"):
            renderer.process_operator("Tf", [])
    finally:
        doc.close()


@pytest.mark.parametrize(
    "exc",
    [ValueError("v"), TypeError("t"), IndexError("i"), KeyError("k")],
    ids=["value", "type", "index", "key"],
)
def test_non_os_errors_propagate_even_from_do(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    """Upstream catches only IOException; a RuntimeException escapes the
    engine even for ``Do``."""
    doc, renderer = _prepared_renderer()
    try:
        monkeypatch.setitem(renderer_module._DISPATCH, "Do", _raising(exc))
        with pytest.raises(type(exc)):
            renderer.process_operator("Do", [COSName.get_pdf_name("Fm0")])
    finally:
        doc.close()


def test_unbalanced_restore_raises_empty_stack_and_is_triaged(caplog: Any) -> None:
    doc, renderer = _prepared_renderer()
    try:
        with pytest.raises(EmptyGraphicsStackException):
            renderer._op_restore(None, [])
        caplog.set_level(logging.DEBUG, logger=_LOGGER)
        renderer.process_operator("Q", [])
        assert len(renderer._gs_stack) == 1
        assert any(
            r.levelno == logging.WARNING and "graphics stack is empty" in r.getMessage()
            for r in caplog.records
        )
    finally:
        doc.close()


def _page_doc(content: bytes) -> PDDocument:
    doc = PDDocument()
    page = PDPage(PDRectangle(0.0, 0.0, 20.0, 20.0))
    doc.add_page(page)
    stream = COSStream()
    stream.set_raw_data(content)
    page.get_cos_object().set_item(COSName.CONTENTS, stream)
    page.get_cos_object().set_item(COSName.RESOURCES, COSDictionary())
    return doc


def test_page_with_missing_xobject_and_extra_restore_still_renders(
    caplog: Any,
) -> None:
    """End-to-end: both recoverable faults are logged and the fill after
    them still paints (PDFBox 3.0.8 RenderProbe renders the same page as
    solid red, luminance 76 in every cell)."""
    doc = _page_doc(b"/Missing Do Q Q 1 0 0 rg 0 0 20 20 re f")
    try:
        caplog.set_level(logging.DEBUG, logger=_LOGGER)
        image = PDFRenderer(doc).render_image(0)
        assert image.convert("RGB").getpixel((10, 10)) == (255, 0, 0)
        messages = [r.getMessage() for r in caplog.records if r.name == _LOGGER]
        assert any("Missing XObject: Missing" in m for m in messages)
        assert sum("graphics stack is empty" in m for m in messages) == 2
    finally:
        doc.close()
