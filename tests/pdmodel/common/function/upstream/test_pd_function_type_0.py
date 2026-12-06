"""Tests ported from upstream PDFBox 3.0
``pdfbox/src/test/java/org/apache/pdfbox/pdmodel/common/function/TestPDFunctionType0.java``
(added with PDFBOX-6385, 3.0 branch, unreleased 3.0.9).

The sample table of a type 0 function must not be allocated from the
declared ``/Size`` alone. Upstream measures the allocated bytes with
``com.sun.management.ThreadMXBean``; the port uses ``tracemalloc``.

More hand-written eval coverage lives in
``tests/pdmodel/common/function/test_pd_function_type0_eval.py`` and
``tests/pdmodel/common/function/test_pd_function_type_0.py``.
"""

import tracemalloc

from pypdfbox.cos import COSArray, COSFloat, COSInteger, COSName, COSStream
from pypdfbox.pdmodel.common.function import PDFunctionType0


def _create_function(size: list[int], data: bytes) -> PDFunctionType0:
    """Creates a type 0 function with the given /Size, one output value and
    8 bits per sample."""
    stream = COSStream()
    stream.set_int(COSName.get_pdf_name("FunctionType"), 0)
    domain = COSArray()
    size_array = COSArray()
    for s in size:
        domain.add(COSInteger.ZERO)
        domain.add(COSInteger.ONE)
        size_array.add(COSInteger.get(s))
    stream.set_item(COSName.get_pdf_name("Domain"), domain)
    range_array = COSArray()
    range_array.add(COSInteger.ZERO)
    range_array.add(COSFloat(1))
    stream.set_item(COSName.get_pdf_name("Range"), range_array)
    stream.set_item(COSName.get_pdf_name("Size"), size_array)
    stream.set_int(COSName.get_pdf_name("BitsPerSample"), 8)
    with stream.create_output_stream() as out:
        out.write(data)
    return PDFunctionType0(stream)


def test_size_larger_than_sample_data() -> None:
    """Port of ``testSizeLargerThanSampleData``: a function that declares a
    million samples, but has no sample data."""
    # load and initialize first
    _create_function([2], b"").eval([0.5])

    function = _create_function([1_000_000], b"")
    tracemalloc.start()
    try:
        result = function.eval([0.5])
        function.get_samples()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert result[0] == 0
    assert peak < 1024 * 1024, f"{peak} bytes allocated"


def test_size_overflow() -> None:
    """Port of ``testSizeOverflow``: a function whose number of samples
    overflows an int."""
    function = _create_function([65536, 65536], bytes(4))

    assert function.eval([0.5, 0.5])[0] == 0
