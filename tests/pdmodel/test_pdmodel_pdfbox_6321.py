"""PDFBOX-6321 regressions in ``pypdfbox.pdmodel``."""

import logging
import zlib

import pytest

from pypdfbox.cos import COSArray, COSDictionary, COSInteger, COSName, COSStream
from pypdfbox.pdmodel.encryption.pd_encryption import PDEncryption
from pypdfbox.pdmodel.encryption.security_handler_factory import (
    SecurityHandlerFactory,
)
from pypdfbox.pdmodel.encryption.standard_protection_policy import (
    StandardProtectionPolicy,
)
from pypdfbox.pdmodel.encryption.standard_security_handler import (
    StandardSecurityHandler,
)
from pypdfbox.pdmodel.interactive.digitalsignature.signature_options import (
    SignatureOptions,
)
from pypdfbox.pdmodel.pd_page import PDPage


def test_register_handler_rejects_duplicate_policy() -> None:
    factory = SecurityHandlerFactory()
    with pytest.raises(RuntimeError, match="policy is already registered"):
        factory.register_handler(
            "OtherFilter", StandardSecurityHandler, StandardProtectionPolicy
        )
    # Nothing was registered under the new name.
    assert factory.new_security_handler_for_filter("OtherFilter") is None


@pytest.mark.parametrize("value", [None, COSInteger.get(3)], ids=["absent", "int"])
def test_recipients_length_zero_without_array(value: object) -> None:
    d = COSDictionary()
    if value is not None:
        d.set_item(COSName.get_pdf_name("Recipients"), value)
    assert PDEncryption(d).get_recipients_length() == 0


class _Closeable:
    def __init__(self, message: str | None) -> None:
        self.message = message
        self.closed = False

    def close(self) -> None:
        self.closed = True
        if self.message is not None:
            raise OSError(self.message)


def test_signature_options_close_rethrows_first_and_closes_both(
    caplog: pytest.LogCaptureFixture,
) -> None:
    options = SignatureOptions()
    visual = _Closeable("visual failed")
    source = _Closeable("source failed")
    options._visual_signature = visual  # type: ignore[assignment]
    options._pdf_source = source
    with caplog.at_level(logging.WARNING), pytest.raises(OSError, match="visual failed"):
        options.close()
    assert visual.closed
    assert source.closed
    assert "source failed" in caplog.text


def test_signature_options_close_rethrows_source_failure() -> None:
    options = SignatureOptions()
    visual = _Closeable(None)
    source = _Closeable("source failed")
    options._visual_signature = visual  # type: ignore[assignment]
    options._pdf_source = source
    with pytest.raises(OSError, match="source failed"):
        options.close()
    assert visual.closed


def test_flate_content_with_predictor_is_unpredicted() -> None:
    """Upstream's single-stream Flate fast path skipped the predictor; the
    pypdfbox path always runs the full filter chain."""
    content = b"q Q "
    stream = COSStream()
    stream.set_item(COSName.FILTER, COSName.FLATE_DECODE)
    params = COSDictionary()
    params.set_int(COSName.get_pdf_name("Predictor"), 12)
    params.set_int(COSName.get_pdf_name("Columns"), 4)
    stream.set_item(COSName.get_pdf_name("DecodeParms"), params)
    # One PNG row with filter type 0 (None).
    stream.set_raw_data(zlib.compress(b"\x00" + content))
    page = PDPage()
    page.get_cos_object().set_item(COSName.CONTENTS, stream)
    assert page.get_contents() == content
    reader = page.get_contents_for_stream_parsing()
    assert reader.length() == len(content)
    reader.close()


def test_four_colours_pads_to_exactly_four() -> None:
    from pypdfbox.pdmodel.documentinterchange.taggedpdf.pd_four_colours import (
        PDFourColours,
    )

    arr = COSArray()
    arr.add(COSArray())
    PDFourColours(arr)
    assert arr.size() == 4
