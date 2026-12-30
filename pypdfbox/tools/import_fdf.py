"""``ImportFDF`` class port — imports FDF form data into a PDF.

Upstream Java reference:
    pdfbox/tools/src/main/java/org/apache/pdfbox/tools/ImportFDF.java
    (lines 41-125)
"""
import argparse
import contextlib
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from pypdfbox.loader import Loader
from pypdfbox.pdmodel.pd_document import PDDocument
from pypdfbox.tools.output_encryption import OutputEncryption

if TYPE_CHECKING:
    from pypdfbox.pdmodel.fdf.fdf_document import FDFDocument


class ImportFDF:
    def __init__(self) -> None:
        self.password: str | None = None
        self.owner_password: str | None = None
        self.infile: Path | None = None
        self.outfile: Path | None = None
        self.fdffile: Path | None = None

    def import_fdf(self, pdf_document: PDDocument, fdf_document: FDFDocument) -> None:
        """Mirror of ``ImportFDF.importFDF(PDDocument, FDFDocument)``."""
        doc_catalog = pdf_document.get_document_catalog()
        acro_form = doc_catalog.get_acro_form()
        if acro_form is None:
            return
        acro_form.set_cache_fields(True)
        acro_form.import_fdf(fdf_document)
        # Mirrors upstream ``ImportFDF.importFDF``: since PDFBOX-6376 the
        # ``/NeedAppearances true`` workaround is gone; the typed fields'
        # ``set_value`` rebuilds the appearances as the values are imported.

    def call(self) -> int:
        if self.infile is None or self.fdffile is None:
            raise OSError("infile and fdffile are required")
        importer = ImportFDF()
        password = (
            self.owner_password if self.owner_password is not None else self.password
        )
        try:
            # Upstream ``Loader.loadPDF`` returns a ``PDDocument``; the
            # pypdfbox ``Loader.load_pdf`` returns a bare ``COSDocument``,
            # so wrap it via ``PDDocument.load`` (the same path the sibling
            # ``ExportFDF`` tool uses) to expose ``get_document_catalog``.
            with PDDocument.load(str(self.infile), password or "") as pdf:
                fdf = Loader.load_fdf(self.fdffile)
                try:
                    if (
                        self.owner_password is not None
                        and not OutputEncryption.is_owner(pdf)
                    ):
                        sys.stderr.write("Error: The owner password is not correct.\n")
                        return 1
                    if not pdf.get_current_access_permission().can_fill_in_form():
                        sys.stderr.write(
                            "You do not have permission to fill in the form\n"
                        )
                        return 1
                    encryption = OutputEncryption(self.password, self.owner_password)
                    encryption.add_input(pdf)
                    importer.import_fdf(pdf, fdf)
                    if self.outfile is None:
                        self.outfile = self.infile
                    encryption.apply(pdf, sys.stderr)
                    pdf.save(self.outfile)
                finally:
                    with contextlib.suppress(Exception):
                        fdf.close()
        except OSError as ioe:
            sys.stderr.write(
                f"Error importing FDF data [{type(ioe).__name__}]: {ioe}\n"
            )
            return 4
        return 0

    @staticmethod
    def main(args: list[str] | None = None) -> int:
        parser = argparse.ArgumentParser(
            prog="importfdf",
            description="Imports AcroForm form data from FDF",
        )
        parser.add_argument(
            "-password", default=None, help="the password to decrypt the document",
        )
        parser.add_argument(
            "-ownerPassword", dest="ownerPassword", default=None,
            help="the owner password of the document, which the output keeps as "
            "owner password",
        )
        parser.add_argument("-i", "--input", dest="infile", required=True)
        parser.add_argument("-o", "--output", dest="outfile", default=None)
        parser.add_argument("--data", dest="fdffile", required=True)
        ns = parser.parse_args(args)
        runner = ImportFDF()
        runner.password = ns.password
        runner.owner_password = ns.ownerPassword
        runner.infile = Path(ns.infile)
        runner.outfile = Path(ns.outfile) if ns.outfile else None
        runner.fdffile = Path(ns.fdffile)
        return runner.call()


if __name__ == "__main__":
    sys.exit(ImportFDF.main(sys.argv[1:]))
