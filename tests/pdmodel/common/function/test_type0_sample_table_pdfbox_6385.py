"""PDFBOX-6385: the sample table of a type 0 function is allocated from the
sample data, not from the declared ``/Size``; missing samples are 0."""

import logging

import pytest

from pypdfbox.cos import COSArray, COSFloat, COSInteger, COSName, COSStream
from pypdfbox.pdmodel.common.function import PDFunctionType0, Rinterpol


def _function(
    size: list[int], data: bytes, bits: int = 8, outputs: int = 1
) -> PDFunctionType0:
    stream = COSStream()
    stream.set_int(COSName.get_pdf_name("FunctionType"), 0)
    domain = COSArray()
    size_array = COSArray()
    for s in size:
        domain.add(COSFloat(0.0))
        domain.add(COSFloat(1.0))
        size_array.add(COSInteger.get(s))
    stream.set_item(COSName.get_pdf_name("Domain"), domain)
    rng = COSArray()
    for _ in range(outputs):
        rng.add(COSFloat(0.0))
        rng.add(COSFloat(float((1 << bits) - 1)))
    stream.set_item(COSName.get_pdf_name("Range"), rng)
    decode = COSArray()
    for _ in range(outputs):
        decode.add(COSFloat(0.0))
        decode.add(COSFloat(float((1 << bits) - 1)))
    stream.set_item(COSName.get_pdf_name("Decode"), decode)
    stream.set_item(COSName.get_pdf_name("Size"), size_array)
    stream.set_int(COSName.get_pdf_name("BitsPerSample"), bits)
    stream.set_raw_data(data)
    return PDFunctionType0(stream)


def test_complete_table_unchanged() -> None:
    fn = _function([4], bytes([0, 85, 170, 255]))
    assert fn.get_samples() == [[0], [85], [170], [255]]
    assert fn.decode_sample_grid() == [[0.0], [85.0], [170.0], [255.0]]


def test_short_stream_allocates_only_present_samples(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fn = _function([1_000_000], bytes([10, 20]))
    with caplog.at_level(logging.ERROR):
        assert fn.get_samples() == [[10], [20]]
    assert "has 2 of 1000000 samples, the missing ones are 0" in caplog.text
    assert len(fn.decode_sample_grid()) == 2


def test_get_sample_out_of_range_is_zero() -> None:
    fn = _function([4], bytes([7, 8]), outputs=1)
    assert fn.get_sample(0) == [7]
    assert fn.get_sample(1) == [8]
    assert fn.get_sample(2) == [0]
    assert fn.get_sample(-1) == [0]


def test_incomplete_sample_with_two_outputs_is_zero() -> None:
    # 3 bytes, 2 outputs per sample: sample 0 complete, sample 1 has only
    # its first output in the stream and is missing entirely.
    fn = _function([2], bytes([11, 22, 33]), outputs=2)
    assert fn.get_samples() == [[11, 22]]
    assert fn.eval([1.0]) == [0.0, 0.0]
    assert fn.eval([0.0]) == [11.0, 22.0]


def test_incomplete_sub_byte_sample_is_zero() -> None:
    # 12 bits per sample: 2 bytes hold one complete sample and 4 bits of
    # the next one, which is missing.
    fn = _function([2], bytes([0xAB, 0xCD]), bits=12)
    assert fn.get_samples() == [[0xABC]]
    assert fn.eval([0.0]) == [float(0xABC)]
    assert fn.eval([1.0]) == [0.0]


def test_rinterpol_reads_missing_samples_as_zero() -> None:
    fn = _function([4], bytes([0, 100]))
    # between sample 1 (100) and the missing sample 2 (0)
    out = Rinterpol(fn, [1.5], [1], [2]).rinterpolate()
    assert out == [pytest.approx(50.0)]
    assert Rinterpol(fn, [3.0], [3], [3]).rinterpolate() == [0.0]
    assert Rinterpol(fn, [0.0], [0], [0]).get_sample(5) == [0]


def test_huge_size_with_tiny_stream_evaluates() -> None:
    fn = _function([65536, 65536], bytes(4))
    assert fn.eval([0.5, 0.5]) == [0.0]
    assert fn.get_samples() == [[0], [0], [0], [0]]
