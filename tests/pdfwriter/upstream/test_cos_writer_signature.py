"""Ported from ``org.apache.pdfbox.pdfwriter.COSWriterSignatureTest``.

Tests that the signature is written into the signature dictionary added with
``PDDocument.add_signature``.
"""

import io
from typing import BinaryIO

import pytest

from pypdfbox.cos import COSArray, COSDictionary, COSString
from pypdfbox.io import RandomAccessReadBuffer
from pypdfbox.pdfwriter import COSWriter
from pypdfbox.pdmodel import PDDocument, PDPage
from pypdfbox.pdmodel.interactive.digitalsignature.pd_signature import PDSignature
from pypdfbox.pdmodel.interactive.digitalsignature.signature_interface import (
    SignatureInterface,
)
from pypdfbox.pdmodel.interactive.form.pd_acro_form import PDAcroForm

SIGNATURE_BYTES = bytes((0x30, 0x82, 0x01, 0xAB, 0x7F))
OTHER_FIELD = "Other"
# the placeholders PDDocument uses for the added signature
OTHER_CONTENTS = bytes(PDDocument._CONTENTS_PLACEHOLDER_HEX_LEN // 2)
OTHER_BYTE_RANGE = [0, 9999999999, 9999999999, 9999999999]


class _Signer(SignatureInterface):
    def sign(self, content: BinaryIO) -> bytes:
        content.read()
        return SIGNATURE_BYTES


def _create_document_with_unsigned_field() -> bytes:
    """A document with an unsigned signature field whose signature dictionary
    is a direct object of the AcroForm and of the page annotations, so that it
    is written again in the incremental update, before and after the added
    signature. It has the same placeholders as the added one."""
    with PDDocument() as doc:
        page = PDPage()
        doc.add_page(page)
        acro_form = PDAcroForm(doc)
        doc.get_document_catalog().set_acro_form(acro_form)

        signature = COSDictionary()
        signature.set_name("Type", "Sig")
        signature.set_name("Filter", "Adobe.PPKLite")
        signature.set_name("SubFilter", "adbe.pkcs7.detached")
        signature.set_item("ByteRange", COSArray.of_cos_integers(OTHER_BYTE_RANGE))
        signature.set_item("Contents", COSString(OTHER_CONTENTS, force_hex=True))
        signature.set_direct(True)

        field = COSDictionary()
        field.set_name("Type", "Annot")
        field.set_name("Subtype", "Widget")
        field.set_item("Rect", COSArray())
        field.set_name("FT", "Sig")
        field.set_string("T", OTHER_FIELD)
        field.set_item("V", signature)
        field.set_direct(True)

        acro_form.get_cos_object().set_item("Fields", COSArray([field]))
        page.get_cos_object().set_item("Annots", COSArray([field]))
        output = io.BytesIO()
        doc.save(output)
        return output.getvalue()


def test_signature_written_into_added_dictionary() -> None:
    output = io.BytesIO()
    with PDDocument.load(_create_document_with_unsigned_field()) as doc:
        signature = PDSignature()
        signature.set_filter(PDSignature.FILTER_ADOBE_PPKLITE)
        signature.set_sub_filter(PDSignature.SUBFILTER_ADBE_PKCS7_DETACHED)
        doc.add_signature(signature, _Signer())
        # one more unsigned dictionary, written after the added one
        page = doc.get_page(0).get_cos_object()
        last = COSDictionary()
        last.set_item("V", page.get_object_from_path("Annots/[0]/V"))
        page.set_item("Last", last)
        page.set_needs_to_be_updated(True)
        doc.save_incremental(output)
    signed = output.getvalue()

    with PDDocument.load(signed) as doc:
        signatures = {
            field.get_partial_name(): field.get_signature()
            for field in doc.get_signature_fields()
        }
        assert len(signatures) == 2
        other = signatures.pop(OTHER_FIELD)
        (added,) = signatures.values()

        contents = added.get_contents()
        assert contents[: len(SIGNATURE_BYTES)] == SIGNATURE_BYTES
        start1, len1, start2, len2 = added.get_byte_range()
        assert start1 == 0
        assert start2 + len2 == len(signed)
        assert signed[len1 : len1 + 1] + signed[start2 - 1 : start2] == b"<>"

        assert other.get_byte_range() == OTHER_BYTE_RANGE
        assert other.get_contents() == OTHER_CONTENTS


def test_signing_requires_added_signature() -> None:
    with (
        PDDocument.load(_create_document_with_unsigned_field()) as doc,
        pytest.raises(RuntimeError, match="must be called before"),
    ):
        doc.save_incremental_for_external_signing(io.BytesIO())


def test_signature_dictionary_must_be_written() -> None:
    pdf = _create_document_with_unsigned_field()
    output = io.BytesIO()
    with PDDocument.load(pdf) as doc:
        source = RandomAccessReadBuffer(pdf)
        with COSWriter(output, incremental=True, incremental_input=source) as writer:
            writer.set_signature_dictionary(COSDictionary())
            with pytest.raises(OSError, match="signature dictionary wasn't written"):
                writer.write(doc)
    assert output.getvalue() == b""


def test_incremental_save_without_added_signature() -> None:
    pdf = _create_document_with_unsigned_field()
    output = io.BytesIO()
    with PDDocument.load(pdf) as doc:
        catalog = doc.get_document_catalog()
        catalog.get_acro_form().get_cos_object().set_needs_to_be_updated(True)
        catalog.get_cos_object().set_needs_to_be_updated(True)
        doc.save_incremental(output)
    updated = output.getvalue()
    assert len(updated) > len(pdf)
    with PDDocument.load(updated) as doc:
        (field,) = doc.get_signature_fields()
        assert field.get_signature().get_byte_range() == OTHER_BYTE_RANGE
        assert field.get_signature().get_contents() == OTHER_CONTENTS
