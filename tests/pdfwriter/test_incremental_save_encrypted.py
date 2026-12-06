"""Incremental save of an encrypted document enciphers the appended revision.

Upstream ``COSWriter.write(PDDocument, SignatureInterface)`` sets
``willEncrypt`` for incremental updates too (it only skips
``prepareDocumentForEncryption``), so strings and streams in the increment
are encrypted with the document's own key. pypdfbox used to append them in
the clear, so a reload deciphered plaintext: AES failed with "initialization
vector not fully read" and RC4 produced garbage.
"""

import io
import re

import pytest

from pypdfbox.cos import COSName, COSStream
from pypdfbox.pdfwriter.compress import CompressParameters
from pypdfbox.pdmodel import PDDocument, PDPage
from pypdfbox.pdmodel.encryption.access_permission import AccessPermission
from pypdfbox.pdmodel.encryption.standard_protection_policy import (
    StandardProtectionPolicy,
)

_XSTREAM = COSName.get_pdf_name("XStream")
_ORIGINAL_CONTENT = b"BT /F1 12 Tf (original page) Tj ET"
_NEW_CONTENT = b"BT /F1 12 Tf (rewritten page) Tj ET"
_ADDED_STREAM = b"added stream payload"

# (key length, prefer AES)
_CIPHERS = {
    "rc4-40": (40, False),
    "rc4-128": (128, False),
    "aes-128": (128, True),
    "aes-256": (256, True),
}
_LAYOUTS = {
    "classic": CompressParameters.NO_COMPRESSION,
    "xref-stream": CompressParameters.DEFAULT_COMPRESSION,
}
_CASES = [(c, layout) for c in _CIPHERS for layout in _LAYOUTS]
_IDS = [f"{c}-{layout}" for c, layout in _CASES]


def _encrypted_source(cipher: str, layout: str) -> bytes:
    key_length, prefer_aes = _CIPHERS[cipher]
    doc = PDDocument()
    try:
        page = PDPage()
        contents = COSStream()
        contents.set_data(_ORIGINAL_CONTENT)
        page.set_contents(contents)
        doc.add_page(page)
        doc.get_document_information().set_title("original title")
        policy = StandardProtectionPolicy("owner", "user", AccessPermission())
        policy.set_encryption_key_length(key_length)
        policy.set_prefer_aes(prefer_aes)
        doc.protect(policy)
        buf = io.BytesIO()
        doc.save(buf, _LAYOUTS[layout])
        return buf.getvalue()
    finally:
        doc.close()


def _incremental_update(source: bytes) -> bytes:
    doc = PDDocument.load(source, "user")
    try:
        # Modify an existing string.
        info = doc.get_document_information()
        info.set_title("changed title")
        info.get_cos_object().set_needs_to_be_updated(True)
        # Modify an existing stream.
        contents = doc.get_page(0).get_cos_object().get_dictionary_object(
            COSName.CONTENTS
        )
        assert isinstance(contents, COSStream)
        contents.set_data(_NEW_CONTENT)
        contents.set_needs_to_be_updated(True)
        # Add a new stream.
        added = COSStream()
        added.set_data(_ADDED_STREAM)
        catalog = doc.get_document_catalog().get_cos_object()
        catalog.set_item(_XSTREAM, added)
        catalog.set_needs_to_be_updated(True)
        out = io.BytesIO()
        doc.save_incremental(out)
        return out.getvalue()
    finally:
        doc.close()


def _read_back(data: bytes, password: str) -> tuple[str | None, bytes, bytes]:
    doc = PDDocument.load(data, password)
    try:
        added = doc.get_document_catalog().get_cos_object().get_dictionary_object(
            _XSTREAM
        )
        assert isinstance(added, COSStream)
        return (
            doc.get_document_information().get_title(),
            added.create_input_stream().read(),
            doc.get_page(0).get_contents(),
        )
    finally:
        doc.close()


@pytest.mark.parametrize(("cipher", "layout"), _CASES, ids=_IDS)
@pytest.mark.parametrize("password", ["user", "owner"])
def test_increment_round_trips(cipher: str, layout: str, password: str) -> None:
    source = _encrypted_source(cipher, layout)
    data = _incremental_update(source)
    assert data.startswith(source)
    title, added, contents = _read_back(data, password)
    assert title == "changed title"
    assert added == _ADDED_STREAM
    assert contents == _NEW_CONTENT


@pytest.mark.parametrize(("cipher", "layout"), _CASES, ids=_IDS)
def test_increment_is_not_plaintext(cipher: str, layout: str) -> None:
    source = _encrypted_source(cipher, layout)
    appended = _incremental_update(source)[len(source) :]
    assert b"changed title" not in appended
    assert _ADDED_STREAM not in appended
    assert _NEW_CONTENT not in appended
    # The appended revision chains to the original one.
    assert re.search(rb"/Prev \d+", appended)
