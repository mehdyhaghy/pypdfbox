"""Ported upstream tests for the byte range checks of ``PDSignature``.

Upstream: ``pdfbox/src/test/java/org/apache/pdfbox/pdmodel/interactive/
digitalsignature/PDSignatureTest.java`` (3.0 branch, 3a4649a5).
"""
import io
from collections.abc import Iterator

import pytest

from pypdfbox.cos import COSArray, COSInteger, COSName
from pypdfbox.io import RandomAccessReadBuffer
from pypdfbox.pdmodel import PDDocument, PDPage
from pypdfbox.pdmodel.interactive.digitalsignature import (
    PDSignature,
    SignatureInterface,
)

SIGNATURE_BYTES = b"\x30\x82\x01\xab\x7f"


class _Signer(SignatureInterface):
    def sign(self, content) -> bytes:
        return SIGNATURE_BYTES


@pytest.fixture(scope="module")
def signed_pdf() -> bytes:
    baos = io.BytesIO()
    with PDDocument() as doc:
        doc.add_page(PDPage())
        doc.save(baos)
    with PDDocument.load(baos.getvalue()) as doc:
        signature = PDSignature()
        signature.set_filter(PDSignature.FILTER_ADOBE_PPKLITE)
        signature.set_sub_filter(PDSignature.SUBFILTER_ADBE_PKCS7_DETACHED)
        doc.add_signature(signature, _Signer())
        baos = io.BytesIO()
        doc.save_incremental(baos)
    return baos.getvalue()


@pytest.fixture
def signature(signed_pdf: bytes) -> Iterator[PDSignature]:
    with PDDocument.load(signed_pdf) as doc:
        signature = doc.get_last_signature_dictionary()
        assert signature is not None
        yield signature


def test_signed_document(signed_pdf: bytes, signature: PDSignature) -> None:
    with RandomAccessReadBuffer(signed_pdf) as pdf_file:
        assert signature.is_byte_range_valid(pdf_file)
        assert signature.covers_whole_document(pdf_file)
        assert signature.get_contents().startswith(SIGNATURE_BYTES)


def test_appended_update(signed_pdf: bytes, signature: PDSignature) -> None:
    with RandomAccessReadBuffer(signed_pdf + b"\n% appended update\n") as pdf_file:
        assert signature.is_byte_range_valid(pdf_file)
        assert not signature.covers_whole_document(pdf_file)


def test_invalid_byte_range(signed_pdf: bytes, signature: PDSignature) -> None:
    a, b, c, d = signature.get_byte_range()
    with RandomAccessReadBuffer(signed_pdf) as pdf_file:
        for invalid_range in (
            [a, b, c],
            [a, b, c, d, 0, 0],
            [1, b - 1, c, d],
            [a, b + 1, c, d],
            [a, b, c - 1, d + 1],
            [a, b, c, d + 1],
            [a, b, c, -1],
            [a, -b, c, d],
            [a, c, b, d],
        ):
            _set_byte_range(signature, invalid_range)
            assert not signature.is_byte_range_valid(pdf_file), invalid_range
            assert not signature.covers_whole_document(pdf_file), invalid_range
        _set_byte_range(signature, [a, b, c, d])
        assert signature.is_byte_range_valid(pdf_file)


def test_missing_byte_range_or_contents(
    signed_pdf: bytes, signature: PDSignature
) -> None:
    """Not in upstream: the accessors return ``None`` here."""
    with RandomAccessReadBuffer(signed_pdf) as pdf_file:
        contents = signature.get_contents()
        signature.set_contents(None)
        assert not signature.is_byte_range_valid(pdf_file)
        signature.set_contents(contents)
        signature.set_byte_range(None)
        assert not signature.is_byte_range_valid(pdf_file)
        assert not signature.covers_whole_document(pdf_file)


def test_contents_different_from_gap(
    signed_pdf: bytes, signature: PDSignature
) -> None:
    contents = bytearray(signature.get_contents())
    contents[1] ^= 1
    signature.set_contents(bytes(contents))
    with RandomAccessReadBuffer(signed_pdf) as pdf_file:
        assert not signature.is_byte_range_valid(pdf_file)


def test_gap_not_hex(signed_pdf: bytes, signature: PDSignature) -> None:
    gap_start = signature.get_byte_range()[1]
    for offset, char in ((3, b"G"), (0, b"(")):
        modified = bytearray(signed_pdf)
        modified[gap_start + offset : gap_start + offset + 1] = char
        with RandomAccessReadBuffer(bytes(modified)) as pdf_file:
            assert not signature.is_byte_range_valid(pdf_file)


def _set_byte_range(signature: PDSignature, byte_range: list[int]) -> None:
    array = COSArray()
    for value in byte_range:
        array.add(COSInteger.get(value))
    signature.get_cos_object().set_item(COSName.get_pdf_name("ByteRange"), array)
