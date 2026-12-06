"""PDFBOX-6361: the operators executed per page in streams nested deeper than
a form or Type 3 glyph called from the page are limited in proportion to the
operators executed above them (at least 10,000,000).

The tests lower the module-level minimum so the limit is reached quickly.
"""

import logging

import pytest

from pypdfbox.contentstream import pdf_stream_engine as engine_module
from pypdfbox.contentstream.operator import Operator
from pypdfbox.contentstream.operator.draw_object import DrawObject
from pypdfbox.contentstream.pdf_stream_engine import PDFStreamEngine
from pypdfbox.cos import COSBase, COSName
from pypdfbox.io.random_access_read_buffer import RandomAccessReadBuffer
from pypdfbox.pdfparser.pdf_stream_parser import PDFStreamParser
from pypdfbox.pdmodel import PDDocument, PDPage, PDRectangle, PDResources
from pypdfbox.pdmodel.common.pd_stream import PDStream
from pypdfbox.pdmodel.font import PDType1Font
from pypdfbox.pdmodel.font.standard14_fonts import Standard14Fonts
from pypdfbox.pdmodel.graphics.form.pd_form_x_object import PDFormXObject
from pypdfbox.rendering import PDFRenderer
from pypdfbox.text import PDFTextStripper
from pypdfbox.text import pdf_text_stripper as stripper_module


def _stream(doc: PDDocument, content: str) -> PDStream:
    stream = PDStream(doc)
    with stream.create_output_stream() as os:
        os.write(content.encode("ascii"))
    return stream


def _fan_out_page(
    doc: PDDocument, depth: int, page_content: str = "/X0 Do", padding: int = 10
) -> PDPage:
    """A page whose form draws the next form four times, ``depth`` levels
    deep; each form starts with ``padding`` cheap ``w`` operators."""
    page = PDPage()
    doc.add_page(page)
    form: PDFormXObject | None = None
    for _ in range(depth):
        content = "0 0 1 1 re f" if form is None else "/N Do /N Do /N Do /N Do"
        outer = PDFormXObject(_stream(doc, "1 w " * padding + content))
        outer.set_b_box(PDRectangle(10, 10))
        if form is not None:
            form_resources = PDResources()
            form_resources.put(COSName.get_pdf_name("N"), form)
            outer.set_resources(form_resources)
        form = outer
    resources = PDResources()
    resources.put(COSName.get_pdf_name("X0"), form)
    resources.put(
        COSName.get_pdf_name("F1"),
        PDType1Font(Standard14Fonts.FontName.HELVETICA),
    )
    page.set_resources(resources)
    page.set_contents(_stream(doc, page_content))
    return page


class _CountingEngine(PDFStreamEngine):
    def __init__(self) -> None:
        super().__init__()
        self.add_operator(DrawObject())
        self.processed: dict[int, int] = {}

    def process_operator(
        self, operator: Operator | str, operands: list[COSBase] | None
    ) -> None:
        level = self.get_level()
        self.processed[level] = self.processed.get(level, 0) + 1
        super().process_operator(operator, operands)


# ---------- PDFStreamEngine ----------


def test_engine_stops_nested_streams_at_the_limit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(engine_module, "_MIN_NESTED_OPERATORS", 1000)
    with PDDocument() as doc:
        page = _fan_out_page(doc, 8)
        engine = _CountingEngine()
        with caplog.at_level(logging.ERROR):
            engine.process_page(page)
        assert engine._nested_operator_limit_reached
        assert "too many operators in nested streams on this page" in caplog.text
        # Page (1 operator) + first form (14 operators) are level <= 1. The
        # limit is reached in the nested streams of the first form's first
        # ``Do``, when 12 of them were executed: max(1000, 100 * 12).
        assert engine._operator_count == 15
        nested = sum(n for level, n in engine.processed.items() if level > 1)
        assert nested == 1200
        assert engine._nested_operator_count == 1201
        assert engine.get_level() == 0


def test_engine_limit_scales_with_top_level_operators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_module, "_MIN_NESTED_OPERATORS", 1000)
    with PDDocument() as doc:
        # 200 operators on the page before the form: the limit is
        # 100 * (201 + 11) when the first nested stream runs
        page = _fan_out_page(doc, 8, "1 w " * 200 + "/X0 Do")
        engine = _CountingEngine()
        engine.process_page(page)
        assert engine._operator_count == 215
        assert engine._nested_operator_count == 21_201


def test_engine_shallow_forms_are_not_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine_module, "_MIN_NESTED_OPERATORS", 10)
    with PDDocument() as doc:
        # page -> form (level 1) -> 4 forms of 14 operators (level 2) ->
        # 16 forms of 12 operators (level 3), within max(10, 100 * 15)
        page = _fan_out_page(doc, 3)
        engine = _CountingEngine()
        engine.process_page(page)
        assert not engine._nested_operator_limit_reached
        assert engine._nested_operator_count == 4 * 14 + 16 * 12


def test_engine_counters_are_reset_for_each_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine_module, "_MIN_NESTED_OPERATORS", 1000)
    with PDDocument() as doc:
        page = _fan_out_page(doc, 8)
        engine = _CountingEngine()
        engine.process_page(page)
        assert engine._nested_operator_limit_reached
        engine.processed.clear()
        engine.process_page(page)
        assert engine._nested_operator_count == 1201
        assert sum(n for level, n in engine.processed.items() if level > 1) == 1200


# ---------- PDFRenderer ----------


def test_renderer_stops_nested_forms_at_the_limit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(engine_module, "_MIN_NESTED_OPERATORS", 1000)
    with PDDocument() as doc:
        _fan_out_page(doc, 8)
        renderer = PDFRenderer(doc)
        with caplog.at_level(logging.ERROR):
            assert renderer.render_image_with_dpi(0, 10) is not None
        assert renderer._nested_operator_limit_reached
        assert renderer._nested_operator_count == 1201
        assert renderer._get_nesting_level() == 0
        assert "too many operators in nested streams" in caplog.text


# ---------- PDFTextStripper ----------


class _SlowPathStripper(PDFTextStripper):
    """Overrides a raw-walk hook so the stripper takes the token loop."""

    def _dispatch(self, *args: object) -> None:  # type: ignore[override]
        super()._dispatch(*args)  # type: ignore[arg-type]


@pytest.mark.parametrize("stripper_class", [PDFTextStripper, _SlowPathStripper])
def test_text_stripper_stops_nested_forms_at_the_limit(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    stripper_class: type[PDFTextStripper],
) -> None:
    monkeypatch.setattr(stripper_module, "_MIN_NESTED_OPERATORS", 1000)
    with PDDocument() as doc:
        _fan_out_page(doc, 8, "/X0 Do BT /F1 12 Tf 10 10 Td (Hello) Tj ET")
        stripper = stripper_class()
        assert stripper._raw_operands_ok() is (stripper_class is PDFTextStripper)
        with caplog.at_level(logging.ERROR):
            text = stripper.get_text(doc)
        # the page's own text after the skipped nested streams is kept
        assert text.strip() == "Hello"
        assert stripper._nested_operator_limit_reached
        assert stripper._nested_operator_count == 1201
        # page (6 operators) + first form (14 operators)
        assert stripper._operator_counter[0] == 20
        assert "too many operators in nested streams" in caplog.text


def test_text_stripper_counters_reset_for_each_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stripper_module, "_MIN_NESTED_OPERATORS", 1000)
    with PDDocument() as doc:
        _fan_out_page(doc, 8)
        _fan_out_page(doc, 2)
        stripper = PDFTextStripper()
        stripper.get_text(doc)
        # the counters are those of the second page: 4 nested forms of 12
        # operators, within the limit
        assert not stripper._nested_operator_limit_reached
        assert stripper._nested_operator_count == 48
        assert stripper._operator_counter[0] == 15


# ---------- PDFStreamParser._raw_operations counter ----------


def test_raw_operations_counter_counts_dropped_operators() -> None:
    data = b"1 w 2 w q BT (a) Tj ET Q 0 0 1 1 re f"
    counter = [0]
    with RandomAccessReadBuffer(data) as src:
        parser = PDFStreamParser(src)
        ops = [op for op, _ in parser._raw_operations(frozenset({"Tj"}), counter)]
    assert ops == ["Tj"]
    assert counter == [9]
