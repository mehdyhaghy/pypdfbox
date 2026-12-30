"""``ImportXFDF`` class port — imports XFDF form data into a PDF.

Upstream Java reference:
    pdfbox/tools/src/main/java/org/apache/pdfbox/tools/ImportXFDF.java
    (lines 42-119)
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


class ImportXFDF:
    def __init__(self) -> None:
        self.password: str | None = None
        self.owner_password: str | None = None
        self.infile: Path | None = None
        self.outfile: Path | None = None
        self.xfdffile: Path | None = None

    def import_fdf(self, pdf_document: PDDocument, fdf_document: FDFDocument) -> None:
        """Mirror of ``ImportXFDF.importFDF(PDDocument, FDFDocument)``.

        Note: upstream sets ``cacheFields`` then calls ``importFDF`` —
        no ``setNeedAppearances`` here (vs. plain ImportFDF). A PDF without
        an AcroForm prints an error and exits with status 1.
        """
        doc_catalog = pdf_document.get_document_catalog()
        acro_form = doc_catalog.get_acro_form()
        if acro_form is None:
            # PDFBOX-6321: report and exit with status 1 instead of failing
            # on the missing form.
            sys.stderr.write("Error: This PDF does not contain a form.\n")
            raise SystemExit(1)
        acro_form.set_cache_fields(True)
        acro_form.import_fdf(fdf_document)

    def call(self) -> int:
        if self.infile is None or self.xfdffile is None:
            raise OSError("infile and xfdffile are required")
        importer = ImportXFDF()
        password = (
            self.owner_password if self.owner_password is not None else self.password
        )
        try:
            # Wrap the loaded ``COSDocument`` in a ``PDDocument`` (mirrors
            # the sibling ``ExportXFDF`` tool) so ``get_document_catalog``
            # is available — pypdfbox's ``Loader.load_pdf`` returns a bare
            # ``COSDocument`` whereas upstream returns a ``PDDocument``.
            with PDDocument.load(str(self.infile), password or "") as pdf:
                fdf = Loader.load_xfdf(self.xfdffile)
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
                    if fdf is not None:  # pragma: no branch
                        # Defensive: the with-statement above guarantees
                        # fdf was opened (or an exception bubbled out
                        # before this finally ran); the False arm has
                        # no live caller.
                        with contextlib.suppress(Exception):
                            fdf.close()
        except OSError as ioe:
            sys.stderr.write(
                f"Error importing XFDF data [{type(ioe).__name__}]: {ioe}\n"
            )
            return 4
        return 0

    @staticmethod
    def main(args: list[str] | None = None) -> int:
        parser = argparse.ArgumentParser(
            prog="importxfdf",
            description="Imports AcroForm form data from XFDF",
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
        parser.add_argument("--data", dest="xfdffile", required=True)
        ns = parser.parse_args(args)
        runner = ImportXFDF()
        runner.password = ns.password
        runner.owner_password = ns.ownerPassword
        runner.infile = Path(ns.infile)
        runner.outfile = Path(ns.outfile) if ns.outfile else None
        runner.xfdffile = Path(ns.xfdffile)
        return runner.call()


if __name__ == "__main__":
    sys.exit(ImportXFDF.main(sys.argv[1:]))
