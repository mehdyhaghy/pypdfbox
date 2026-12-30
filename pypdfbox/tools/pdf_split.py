"""``PDFSplit`` class port — mirrors ``org.apache.pdfbox.tools.PDFSplit``.

Upstream Java reference:
    pdfbox/tools/src/main/java/org/apache/pdfbox/tools/PDFSplit.java (lines 42-156)

A picocli ``Callable<Integer>`` that wraps ``Splitter``. Splits a PDF
into N-page chunks (or a single-page-per-file default) and writes the
output files with the configured prefix.
"""
import argparse
import contextlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pypdfbox.cos import COSDocument
from pypdfbox.loader import Loader
from pypdfbox.multipdf.splitter import Splitter
from pypdfbox.pdmodel.pd_document import PDDocument
from pypdfbox.tools.output_encryption import OutputEncryption


@contextlib.contextmanager
def _open_doc(infile: Any, password: str | None) -> Iterator[PDDocument]:
    """Open ``infile`` and yield a :class:`PDDocument`. See
    :func:`pypdfbox.tools.extract_text._open_doc`."""
    result = Loader.load_pdf(infile, password)
    if isinstance(result, COSDocument):
        pd = PDDocument(result)
        try:
            yield pd
        finally:
            pd.close()
        return
    with result as doc:
        yield doc


class PDFSplit:
    """Split a PDF document into multiple smaller PDFs.

    Mirrors upstream behavior:
      - default split-at-page is 1
      - if ``-startPage`` set, also set ``splitAtPage`` to number_of_pages
      - if ``-endPage`` set, also set ``splitAtPage`` to ``endPage``
      - explicit ``-split`` always wins
    """

    def __init__(self) -> None:
        self.password: str | None = None
        self.owner_password: str | None = None
        self.split: int = -1
        self.start_page: int = -1
        self.end_page: int = -1
        self.output_prefix: str | None = None
        self.infile: Path | None = None

    def call(self) -> int:
        if self.infile is None:
            raise OSError("infile is required")
        splitter = Splitter()
        if self.output_prefix is None:
            self.output_prefix = str(Path(self.infile).resolve().with_suffix(""))
        password = (
            self.owner_password if self.owner_password is not None else self.password
        )
        documents: list[Any] = []
        try:
            with _open_doc(self.infile, password or "") as document:
                if self.owner_password is not None and not OutputEncryption.is_owner(
                    document
                ):
                    sys.stderr.write("Error: The owner password is not correct.\n")
                    return 1
                if not document.get_current_access_permission().can_assemble_document():
                    sys.stderr.write(
                        "You do not have permission to split the document\n"
                    )
                    return 1
                encryption = OutputEncryption(self.password, self.owner_password)
                encryption.add_input(document)
                start_end_page_set = False
                if self.start_page != -1:
                    splitter.set_start_page(self.start_page)
                    start_end_page_set = True
                    if self.split == -1:
                        splitter.set_split_at_page(document.get_number_of_pages())
                if self.end_page != -1:
                    splitter.set_end_page(self.end_page)
                    start_end_page_set = True
                    if self.split == -1:
                        splitter.set_split_at_page(self.end_page)
                if self.split != -1:
                    splitter.set_split_at_page(self.split)
                else:
                    if not start_end_page_set:
                        splitter.set_split_at_page(1)
                documents = splitter.split(document)
                for i, doc in enumerate(documents):
                    encryption.apply(doc, sys.stderr)
                    doc.save(f"{self.output_prefix}-{i + 1}.pdf")
        except OSError as ioe:
            sys.stderr.write(
                f"Error splitting document [{type(ioe).__name__}]: {ioe}\n"
            )
            return 4
        finally:
            for doc in documents:
                with contextlib.suppress(Exception):
                    doc.close()
        return 0

    @staticmethod
    def main(args: list[str] | None = None) -> int:
        parser = argparse.ArgumentParser(
            prog="pdfsplit",
            description="Splits a PDF document into number of new documents",
        )
        parser.add_argument(
            "-password", default=None, help="the password to decrypt the document",
        )
        parser.add_argument(
            "-ownerPassword", dest="ownerPassword", default=None,
            help="the owner password of the document, which the output keeps as "
            "owner password",
        )
        parser.add_argument("-split", type=int, default=-1)
        parser.add_argument("-startPage", dest="startPage", type=int, default=-1)
        parser.add_argument("-endPage", dest="endPage", type=int, default=-1)
        parser.add_argument(
            "-outputPrefix", dest="outputPrefix", default=None,
        )
        parser.add_argument("-i", "--input", dest="infile", required=True)
        ns = parser.parse_args(args)
        runner = PDFSplit()
        runner.password = ns.password
        runner.owner_password = ns.ownerPassword
        runner.split = ns.split
        runner.start_page = ns.startPage
        runner.end_page = ns.endPage
        runner.output_prefix = ns.outputPrefix
        runner.infile = Path(ns.infile)
        return runner.call()


if __name__ == "__main__":
    sys.exit(PDFSplit.main(sys.argv[1:]))
