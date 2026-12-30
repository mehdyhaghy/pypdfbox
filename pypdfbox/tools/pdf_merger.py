"""``PDFMerger`` class port — mirrors ``org.apache.pdfbox.tools.PDFMerger``.

Upstream Java reference:
    pdfbox/tools/src/main/java/org/apache/pdfbox/tools/PDFMerger.java (lines 38-93)

The upstream class is a picocli ``Callable<Integer>`` wrapping
``PDFMergerUtility``. We keep the class name + ``call`` contract identical
and provide a stdlib-``argparse``-based ``main(args)`` entry point so the
class is invokable standalone for parity.
"""
import argparse
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import TextIO

from pypdfbox.multipdf.pdf_merger_utility import PDFMergerUtility
from pypdfbox.pdmodel.pd_document import PDDocument
from pypdfbox.tools.output_encryption import OutputEncryption


def _merge_files(
    infiles: Iterable[str | Path],
    outfile: str | Path | None,
    password: str | None,
    owner_password: str | None,
    errors: TextIO,
) -> int:
    """Body of upstream ``PDFMerger.call()``, shared with the ``pypdfbox
    merge`` command, which reports errors on stdout."""
    merger = PDFMergerUtility()
    encryption = OutputEncryption(password, owner_password)
    source_password = owner_password if owner_password is not None else password
    try:
        if outfile is None:
            raise OSError("outfile is required")
        with PDDocument() as destination:
            for infile in infiles:
                with PDDocument.load(infile, source_password or "") as source:
                    if owner_password is not None and not OutputEncryption.is_owner(
                        source
                    ):
                        errors.write(
                            f"Error: The owner password is not correct for {infile}\n"
                        )
                        return 1
                    ap = source.get_current_access_permission()
                    if not ap.can_assemble_document():
                        errors.write(
                            f"You do not have permission to merge {infile}\n"
                        )
                        return 1
                    encryption.add_input(source)
                    merger.append_document(destination, source)
            encryption.apply(destination, sys.stderr)
            destination.save(outfile)
    except OSError as ioe:
        errors.write(f"Error merging documents [{type(ioe).__name__}]: {ioe}\n")
        return 4
    return 0


class PDFMerger:
    """Concatenate input PDFs into a single output PDF.

    Mirrors upstream ``PDFMerger`` exactly: ``call()`` returns 0 on
    success, 1 on a wrong owner password or a missing permission, 4 on I/O
    error (``OSError``). Inputs / outputs are exposed
    via attributes so callers may drive the class without the CLI.
    """

    def __init__(self) -> None:
        self.password: str | None = None
        self.owner_password: str | None = None
        self.infiles: list[Path] = []
        self.outfile: Path | None = None

    # --- picocli `Callable.call()` mirror ------------------------------
    def call(self) -> int:
        """Run the merge and return the exit status."""
        return _merge_files(
            self.infiles, self.outfile, self.password, self.owner_password, sys.stderr
        )

    # --- entry point ----------------------------------------------------
    @staticmethod
    def main(args: list[str] | None = None) -> int:
        """Standalone CLI entry point.

        Mirrors upstream ``PDFMerger.main(String[] args)``.
        """
        parser = argparse.ArgumentParser(
            prog="merge", description="Merges multiple PDF documents into one"
        )
        parser.add_argument(
            "-password", default=None, help="the password to decrypt the documents",
        )
        parser.add_argument(
            "-ownerPassword", dest="ownerPassword", default=None,
            help="the owner password of the documents, which the output keeps as "
            "owner password",
        )
        parser.add_argument(
            "-i", "--input", dest="infiles", required=True,
            action="append", nargs="+",
            help="a PDF file to merge; repeat -i for each input",
        )
        parser.add_argument(
            "-o", "--output", dest="outfile", required=True,
            help="the merged PDF file",
        )
        ns = parser.parse_args(args)
        merger = PDFMerger()
        merger.password = ns.password
        merger.owner_password = ns.ownerPassword
        # ``action="append"`` + ``nargs="+"`` gives a list-of-lists; flatten so
        # both ``-i a -i b`` (upstream picocli style) and ``-i a b`` resolve to
        # the same ordered input list.
        merger.infiles = [Path(p) for group in ns.infiles for p in group]
        merger.outfile = Path(ns.outfile)
        return merger.call()


if __name__ == "__main__":  # pragma: no cover — module-as-script entrypoint
    sys.exit(PDFMerger.main(sys.argv[1:]))
