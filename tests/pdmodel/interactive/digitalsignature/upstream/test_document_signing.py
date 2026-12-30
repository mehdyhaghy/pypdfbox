"""Ported upstream tests for signing documents.

Upstream: ``pdfbox/src/test/java/org/apache/pdfbox/pdmodel/interactive/
digitalsignature/DocumentSigningTest.java`` (3.0 branch, 3a4649a5).

``testSignEncryptedFileKeepsPlaceholderUnencrypted`` is in
``tests/examples/signature/upstream/test_create_signature.py``. The tests that
need sample files which aren't shipped (``PDFBOX-2469``, ``PDFBOX-5521``,
``sign_me_protected.pdf``, ``stamp.jpg``) use generated files or are left out.
"""
import datetime
import hashlib
import io

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.x509.oid import NameOID
from PIL import Image, ImageChops

from pypdfbox.cos import COSName
from pypdfbox.io import RandomAccessReadBuffer
from pypdfbox.pdmodel import PDDocument, PDPage, PDRectangle, PDResources
from pypdfbox.pdmodel.encryption import AccessPermission, StandardProtectionPolicy
from pypdfbox.pdmodel.font import PDFontFactory
from pypdfbox.pdmodel.interactive.digitalsignature import PDSignature, Pkcs7Signature
from pypdfbox.pdmodel.interactive.digitalsignature.signature_options import (
    SignatureOptions,
)
from pypdfbox.pdmodel.interactive.digitalsignature.visible.pd_visible_sig_properties import (
    PDVisibleSigProperties,
)
from pypdfbox.pdmodel.interactive.digitalsignature.visible.pd_visible_sign_designer import (
    PDVisibleSignDesigner,
)
from pypdfbox.pdmodel.interactive.form.pd_acro_form import PDAcroForm
from pypdfbox.pdmodel.interactive.form.pd_text_field import PDTextField
from pypdfbox.rendering import PDFRenderer
from tests._rsa_key_pool import pooled_rsa_key

EXTERNALLY_SIGN = pytest.mark.parametrize(
    "externally_sign", [False, True], ids=["internal", "external"]
)


@pytest.fixture(scope="module")
def signer() -> Pkcs7Signature:
    key = pooled_rsa_key()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test signer")])
    now = datetime.datetime.now(tz=datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return Pkcs7Signature(cert, key)


@EXTERNALLY_SIGN
def test_sign_detached_with_sha256(signer, externally_sign: bool) -> None:
    pdf = _simple_form()
    _check_signature(pdf, _sign_detached(pdf, signer, externally_sign))


@EXTERNALLY_SIGN
def test_add_second_visible_signature_to_encrypted_file(
    signer, externally_sign: bool
) -> None:
    """PDFBOX-5243: sign an encrypted file visibly twice; both signature
    widgets must be on the page."""
    out = io.BytesIO()
    with PDDocument() as doc:
        doc.add_page(PDPage())
        doc.protect(StandardProtectionPolicy("owner", "", AccessPermission()))
        doc.save(out)
    pdf = out.getvalue()
    signed1 = _sign_visible(pdf, signer, 0, 0, externally_sign)
    _check_signature(pdf, signed1)
    signed2 = _sign_visible(signed1, signer, 200, 100, externally_sign)
    _check_signature(signed1, signed2)
    with PDDocument.load(signed2, "") as doc:
        assert len(doc.get_page(0).get_annotations()) == 2


@EXTERNALLY_SIGN
def test_change_field_after_signing_keeps_signature_valid(
    signer, externally_sign: bool
) -> None:
    """Create a simple form PDF, sign it, reload it, change a field value,
    incrementally save it. This must not break the signature, and the value and
    its display must have changed as expected. Do this both for the old and new
    incremental save methods."""
    form = _simple_form()
    signed = _sign_detached(form, signer, externally_sign)
    _check_signature(form, signed)
    with PDDocument.load(signed) as doc:
        old_image = PDFRenderer(doc).render_image(0)

    for new_style in (False, True):
        value = f"New Value {new_style}"
        out = io.BytesIO()
        with PDDocument.load(signed) as doc:
            acro_form = doc.get_document_catalog().get_acro_form()
            field = acro_form.get_field("SampleField")
            field.set_value(value)
            appearance = field.get_widgets()[0].get_appearance()
            normal = appearance.get_normal_appearance()
            # PDFBOX-4509: only "Helv" font should be there
            fonts = normal.get_appearance_stream().get_resources().get_font_names()
            assert [name.get_name() for name in fonts] == ["Helv"]
            expected_image = PDFRenderer(doc).render_image(0)
            assert ImageChops.difference(old_image, expected_image).getbbox()
            changed = [
                field.get_cos_object(),
                appearance.get_cos_object(),
                normal.get_cos_object(),
            ]
            if new_style:
                # add only the objects that have changed
                doc.save_incremental(out, set(changed))
            else:
                # create a "path" from the root to the objects that need an
                # update
                changed.append(doc.get_document_catalog().get_cos_object())
                changed.append(acro_form.get_cos_object())
                for cos_object in changed:
                    cos_object.set_needs_to_be_updated(True)
                doc.save_incremental(out)
        _check_signature(form, out.getvalue(), covers=False)
        with PDDocument.load(out.getvalue()) as doc:
            field = doc.get_document_catalog().get_acro_form().get_field("SampleField")
            assert field.get_value_as_string() == value
            # equality proves that the appearance has been updated too
            image = PDFRenderer(doc).render_image(0)
            assert not ImageChops.difference(expected_image, image).getbbox()


def test_repeated_external_signing_save_gives_same_result() -> None:
    """PDFBOX-3811. Upstream wants the reserved byte range to be set again
    before the second call; pypdfbox does that itself."""
    out = io.BytesIO()
    with PDDocument() as doc:
        doc.add_page(PDPage())
        doc.save(out)

    digests = []
    with PDDocument.load(out.getvalue()) as doc:
        doc.set_document_id(12345)  # for stable digest
        doc.add_signature(_create_signature())
        for _ in range(2):
            support = doc.save_incremental_for_external_signing(io.BytesIO())
            digests.append(hashlib.sha256(support.get_content()).hexdigest())
    assert digests[0] == digests[1]


def _create_signature() -> PDSignature:
    signature = PDSignature()
    signature.set_filter(PDSignature.FILTER_ADOBE_PPKLITE)
    signature.set_sub_filter(PDSignature.SUBFILTER_ADBE_PKCS7_DETACHED)
    signature.set_name("Test User")
    return signature


def _content(external) -> bytes:
    content = external.get_content()
    return content if isinstance(content, bytes) else content.read()


def _add_signature_and_save(doc, options, signer, externally_sign: bool) -> bytes:
    output = io.BytesIO()
    if externally_sign:
        doc.add_signature(_create_signature(), None, options)
        external = doc.save_incremental_for_external_signing(output)
        external.set_signature(signer.sign(io.BytesIO(_content(external))))
    else:
        doc.add_signature(_create_signature(), signer, options)
        doc.save_incremental(output)
    return output.getvalue()


def _sign_detached(pdf: bytes, signer, externally_sign: bool) -> bytes:
    with PDDocument.load(pdf) as doc, SignatureOptions() as options:
        return _add_signature_and_save(doc, options, signer, externally_sign)


def _sign_visible(pdf: bytes, signer, x: int, y: int, externally_sign: bool) -> bytes:
    stamp = io.BytesIO()
    Image.new("RGB", (100, 50), "red").save(stamp, "JPEG")
    stamp.seek(0)
    with PDDocument.load(pdf, "") as doc, SignatureOptions() as options:
        designer = PDVisibleSignDesigner(doc, stamp, 1)
        designer.x_axis(x).y_axis(y).zoom(-50).adjust_for_rotation()
        properties = PDVisibleSigProperties()
        properties.signer_name("name").signer_location("location")
        properties.signature_reason("Security").preferred_size(0).page(1)
        properties.visual_sign_enabled(True).set_pd_visible_signature(designer)
        properties.build_signature()
        options.set_visual_signature(properties)
        options.set_page(properties.get_page() - 1)
        return _add_signature_and_save(doc, options, signer, externally_sign)


def _simple_form() -> bytes:
    out = io.BytesIO()
    with PDDocument() as doc:
        page = PDPage(PDRectangle.A4)
        doc.add_page(page)
        resources = PDResources()
        resources.put(COSName.get_pdf_name("Helv"), PDFontFactory.create_default_font())
        acro_form = PDAcroForm(doc)
        doc.get_document_catalog().set_acro_form(acro_form)
        acro_form.set_default_resources(resources)
        acro_form.set_default_appearance("/Helv 0 Tf 0 g")
        text_box = PDTextField(acro_form)
        text_box.set_partial_name("SampleField")
        text_box.set_default_appearance("/Helv 12 Tf 0 0 1 rg")
        acro_form.set_fields([text_box])
        widget = text_box.get_widgets()[0]
        widget.set_rectangle(PDRectangle(50, 750, 200, 50))
        widget.set_page(page)
        widget.set_printed(True)
        page.set_annotations([widget])
        text_box.set_value("Sample field content")
        doc.save(out)
    return out.getvalue()


def _check_signature(orig: bytes, signed: bytes, *, covers: bool = True) -> None:
    """Check the page structure and every signature of the signed file."""
    pages = COSName.get_pdf_name("Pages")
    with PDDocument.load(orig, "") as doc:
        orig_pages = str(doc.get_document_catalog().get_cos_object().get_item(pages))
    with PDDocument.load(signed, "") as doc, RandomAccessReadBuffer(signed) as pdf_file:
        page_tree = doc.get_pages()
        for p, page in enumerate(page_tree):
            assert page_tree.index_of(page) == p
        # PDFBOX-4261: check that object number stays the same
        catalog = doc.get_document_catalog().get_cos_object()
        assert str(catalog.get_item(pages)) == orig_pages
        signatures = doc.get_signature_dictionaries()
        assert signatures, "no signature found"
        for signature in signatures:
            assert signature.is_byte_range_valid(pdf_file)
            contents = signature.get_contents()
            assert signature.get_contents_from_bytes(signed) == contents
            result = signature.verify(signed)
            assert result.is_valid, result.errors
        assert signatures[-1].covers_whole_document(pdf_file) is covers
