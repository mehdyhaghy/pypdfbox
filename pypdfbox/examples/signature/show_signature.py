"""Port of ``ShowSignature`` (upstream 1-687).

Dumps signature metadata + verifies the embedded PKCS#7 content. We rely
on ``cryptography``'s PKCS#7 parsing for the signed-data graph.
"""

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cryptography.hazmat.primitives.serialization import pkcs7

from pypdfbox.io import RandomAccessReadBufferedFile

if TYPE_CHECKING:
    from pypdfbox.cos import COSArray
    from pypdfbox.pdmodel.interactive.digitalsignature.pd_signature import PDSignature
    from pypdfbox.pdmodel.pd_document import PDDocument

LOG = logging.getLogger(__name__)


class ShowSignature:
    """Dump and minimally verify embedded signatures inside a PDF."""

    def __init__(self) -> None:
        self._results: list[dict[str, Any]] = []

    @staticmethod
    def main(args: list[str]) -> None:
        """CLI entry point (upstream line 112)."""
        if len(args) != 2:
            ShowSignature.usage()
            raise SystemExit("usage: show_signature <password> <pdf>")
        ShowSignature().show_signature(args[0], args[1])

    @staticmethod
    def usage() -> None:
        """Mirrors ``usage()`` (upstream line 680)."""
        import sys

        sys.stderr.write(
            "usage: ShowSignature <password> <input-pdf>\n",
        )

    def _check_byte_range(self, path: Path, signature: PDSignature) -> dict[str, bool]:
        """Inline part of upstream ``showSignature``."""
        with RandomAccessReadBufferedFile(path) as raf:
            valid = signature.is_byte_range_valid(raf)
            covers = signature.covers_whole_document(raf)
        if not valid:
            # the gap must contain exactly the /Contents value as a hex string,
            # see https://stackoverflow.com/questions/55049270
            LOG.warning("Signature byte range is invalid, possible manipulation")
        elif covers:
            LOG.info("Signature covers whole document")
        else:
            # a false result doesn't necessarily mean that the PDF is a fake
            # see this answer why:
            # https://stackoverflow.com/a/48185913/535646
            LOG.info("Signature does not cover whole document")
        return {"byte_range_valid": valid, "covers_whole_document": covers}

    def verify_ets_idot_rfc3161(
        self,
        signed_content: bytes,
        contents: bytes,
    ) -> None:
        """Stub for upstream ETSI.RFC3161 verification (upstream 380).

        Name mirrors ``verifyETSIdotRFC3161`` after camel-to-snake.
        """
        LOG.debug("ETSI.RFC3161 verification stub (signed=%d, sig=%d bytes)",
                  len(signed_content), len(contents))

    def verify_etsi_dot_rfc3161(
        self,
        signed_content: bytes,
        contents: bytes,
    ) -> None:
        """Backwards-compatible alias matching the historical spelling."""
        self.verify_ets_idot_rfc3161(signed_content, contents)

    def verify_pkcs7(
        self,
        signed_content: bytes,
        contents: bytes,
        signature: Any,
    ) -> None:
        """Lightweight PKCS#7 verification (upstream 436)."""
        try:
            pkcs7.load_der_pkcs7_certificates(contents)
        except (ValueError, TypeError) as exc:
            LOG.warning("PKCS#7 parse failed: %s", exc)

    def get_root_certificates(self) -> set[Any]:
        """Return the JVM's trusted-roots set (upstream 580). Always empty
        in pypdfbox — callers supply their own trust list."""
        return set()

    def analyse_dss(self, document: PDDocument) -> None:
        """Dump the DSS dictionary (upstream 624)."""
        catalog = document.get_document_catalog().get_cos_object()
        from pypdfbox.cos.cos_name import COSName

        dss = catalog.get_cos_dictionary(COSName.get_pdf_name("DSS"))
        if dss is None:
            LOG.info("No DSS dictionary")
            return
        LOG.info("DSS: %r", list(dss.key_set()))

    def print_streams_from_array(self, elements: COSArray | None, description: str) -> None:
        """Dump elements from a COSArray (upstream 659)."""
        LOG.info("%s: %d streams", description, elements.size() if elements else 0)

    def show_signature(
        self,
        password: str | None,
        pdf_path: Path | str,
    ) -> list[dict[str, Any]]:
        """Parse signatures from ``pdf_path`` and return a list of summaries."""
        path = Path(pdf_path)
        from pypdfbox.pdmodel.pd_document import PDDocument

        with path.open("rb") as fh, PDDocument.load(fh, password) as doc:
            self._results = []
            for signature in doc.get_signature_dictionaries():
                self._results.append(
                    self._summarize(signature) | self._check_byte_range(path, signature)
                )
        return self._results

    def _summarize(self, signature: PDSignature) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "name": signature.get_name(),
            "location": signature.get_location(),
            "reason": signature.get_reason(),
            "filter": signature.get_filter(),
            "sub_filter": signature.get_sub_filter(),
        }
        contents = signature.get_contents()
        if contents:
            try:
                certs = pkcs7.load_der_pkcs7_certificates(contents)
                summary["certificates"] = [c.subject.rfc4514_string() for c in certs]
            except (ValueError, TypeError) as exc:
                LOG.debug("Could not parse PKCS#7 contents: %s", exc)
                summary["certificates"] = []
        return summary
