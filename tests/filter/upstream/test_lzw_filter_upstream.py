"""
Port of upstream PDFBox LZW filter tests.

Source:
- ``pdfbox/src/test/java/org/apache/pdfbox/filter/TestFilters.java`` —
  the LZW-relevant pieces are ``testFilters()`` (random round-trip
  smoke test across all reversible filters) and ``testPDFBOX1977()``
  (regression test for an off-by-one in the encoder's final-chunk
  width). PDFBox doesn't have a standalone ``LzwFilterTest.java`` in
  the 3.0 branch.

The PDFBOX-1977 binary fixture is not redistributed with this port;
the regression is exercised here by a deterministic synthetic input
that drives the same code-table edge case (the encoder's final code
crossing a width boundary).
"""

import random
from io import BytesIO

import pytest

from pypdfbox.cos import COSDictionary, COSName
from pypdfbox.filter import FilterFactory, LZWDecode


def _check_encode_decode(data: bytes) -> None:
    f = LZWDecode()
    enc = BytesIO()
    f.encode(BytesIO(data), enc, None)
    dec = BytesIO()
    f.decode(BytesIO(enc.getvalue()), dec, None)
    assert dec.getvalue() == data


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_filters_random_roundtrip(seed: int) -> None:
    """Mirror of upstream ``testFilters()`` — random byte arrays of
    10_000 to 30_000 bytes, deterministic per seed."""
    rng = random.Random(seed)
    size = rng.randrange(10_000, 30_000)
    data = bytes(rng.randrange(256) for _ in range(size))
    _check_encode_decode(data)


def test_pdfbox_1977_regression_synthetic() -> None:
    """Mirror of upstream ``testPDFBOX1977()`` — exercises the
    encoder's final-code-width adjustment. We synthesize an input
    long enough to push the table size past at least one width
    boundary so the closing EOD must be emitted at the post-growth
    width."""
    # A pseudo-random 16k blob blows past the 9->10 boundary several
    # times; if the encoder failed to widen for the final EOD, the
    # decoder would misinterpret the trailing bits.
    rng = random.Random(0xB1977)
    data = bytes(rng.randrange(256) for _ in range(16_000))
    _check_encode_decode(data)


def test_filter_factory_resolves_lzw_decode() -> None:
    """Mirror of upstream's ``FilterFactory.INSTANCE.getFilter(COSName.LZW_DECODE)``."""
    inst = FilterFactory.get(COSName.get_pdf_name("LZWDecode"))
    assert isinstance(inst, LZWDecode)


def _create_run_stream(early_change: bool, repeats: int) -> bytes:
    """An LZW stream of a run of ``a``: its code followed by the codes 258 to
    4095, each of them adds an entry one byte longer than the previous one, so
    that the table is full. Then the last code is repeated without a clear
    table code."""
    bits = f"{ord('a'):09b}"
    chunk = 9
    for table_size, code in enumerate(range(258, 4096), 259):
        bits += f"{code:0{chunk}b}"
        chunk = LZWDecode.calculate_chunk(table_size, early_change)
    bits += f"{4095:0{chunk}b}" * repeats + f"{LZWDecode.EOD:0{chunk}b}"
    bits += "0" * (-len(bits) % 8)
    return int(bits, 2).to_bytes(len(bits) // 8)


@pytest.mark.parametrize("early_change", [True, False])
def test_full_code_table(early_change: bool) -> None:
    """Port of ``LZWFilterTest.testFullCodeTable`` (PDFBOX-6400): a stream
    which fills the code table and continues without a clear table code uses
    the existing entries."""
    parameters = COSDictionary()
    parameters.set_item("Filter", COSName.get_pdf_name("LZWDecode"))
    if not early_change:
        decode_params = COSDictionary()
        decode_params.set_int("EarlyChange", 0)
        parameters.set_item("DecodeParms", decode_params)
    decoded = BytesIO()
    encoded = _create_run_stream(early_change, 100)
    FilterFactory.get("LZWDecode").decode(BytesIO(encoded), decoded, parameters, 0)

    last_entry_length = 4095 - 256
    expected = last_entry_length * (last_entry_length + 1) // 2 + 100 * last_entry_length
    assert decoded.getvalue() == b"a" * expected
