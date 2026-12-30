"""``OverlayPDF`` class port — adds an overlay to a PDF document.

Upstream Java reference:
    pdfbox/tools/src/main/java/org/apache/pdfbox/tools/OverlayPDF.java
    (lines 42-175)
"""
import argparse
import sys
from pathlib import Path

from pypdfbox.multipdf.overlay import Overlay, Position
from pypdfbox.pdmodel.pd_document import PDDocument
from pypdfbox.tools.output_encryption import OutputEncryption


class OverlayPDF:
    def __init__(self) -> None:
        self.odd_page_overlay: Path | None = None
        self.even_page_overlay: Path | None = None
        self.first_page_overlay: Path | None = None
        self.last_page_overlay: Path | None = None
        self.use_all_pages: Path | None = None
        self.adjust_rotation: bool = False
        self.specific_page_overlay_file: dict[int, str] = {}
        self.default_overlay: Path | None = None
        self.position: Position = Position.BACKGROUND
        self.password: str | None = None
        self.owner_password: str | None = None
        self.infile: Path | None = None
        self.outfile: Path | None = None

    def call(self) -> int:
        if self.infile is None or self.outfile is None:
            raise OSError("infile and outfile are required")
        retcode = 0
        overlayer = Overlay()
        overlayer.set_overlay_position(self.position)
        overlayer.set_adjust_rotation(self.adjust_rotation)

        encryption = OutputEncryption(self.password, self.owner_password)
        # the input document comes first, the overlay documents follow
        documents: list[tuple[PDDocument, str | Path]] = []
        try:
            input_pdf = self._load_pdf(self.infile, documents)
            overlayer.set_input_pdf(input_pdf)
            for overlay_file, set_overlay_pdf in (
                (self.first_page_overlay, overlayer.set_first_page_overlay_pdf),
                (self.last_page_overlay, overlayer.set_last_page_overlay_pdf),
                (self.odd_page_overlay, overlayer.set_odd_page_overlay_pdf),
                (self.even_page_overlay, overlayer.set_even_page_overlay_pdf),
                (self.use_all_pages, overlayer.set_all_pages_overlay_pdf),
                (self.default_overlay, overlayer.set_default_overlay_pdf),
            ):
                if overlay_file is not None:
                    set_overlay_pdf(self._load_pdf(overlay_file, documents))
            specific_page_overlays: dict[int, PDDocument] = {}
            specific_page_documents: dict[str, PDDocument] = {}
            for page_number, file_name in self.specific_page_overlay_file.items():
                doc = specific_page_documents.get(file_name)
                if doc is None:
                    doc = self._load_pdf(file_name, documents)
                    specific_page_documents[file_name] = doc
                specific_page_overlays[page_number] = doc

            for doc, file in documents:
                if self.owner_password is not None and not OutputEncryption.is_owner(doc):
                    sys.stderr.write(
                        f"Error: The owner password is not correct for {file}\n"
                    )
                    return 1
                ap = doc.get_current_access_permission()
                if doc is input_pdf and not ap.can_modify():
                    sys.stderr.write(f"You do not have permission to modify {file}\n")
                    return 1
                if doc is not input_pdf and not ap.can_extract_content():
                    sys.stderr.write(
                        f"You do not have permission to use {file} as overlay\n"
                    )
                    return 1
                encryption.add_input(doc)

            result = overlayer.overlay_documents(specific_page_overlays)
            encryption.apply(result, sys.stderr)
            result.save(self.outfile)
        except OSError as ioe:
            self._report(ioe)
            retcode = 4
        finally:
            # close the input files AFTER saving the resulting file as some
            # streams are shared among the input and the output files
            for doc, _ in documents:
                try:
                    doc.close()
                except OSError as ioe:
                    self._report(ioe)
                    retcode = 4
        return retcode

    def _load_pdf(
        self, file: str | Path, documents: list[tuple[PDDocument, str | Path]]
    ) -> PDDocument:
        """Mirror of upstream private ``loadPDF``."""
        password = (
            self.owner_password if self.owner_password is not None else self.password
        )
        document = PDDocument.load(file, password or "")
        documents.append((document, file))
        return document

    @staticmethod
    def _report(ioe: OSError) -> None:
        sys.stderr.write(
            f"Error adding overlay(s) to PDF [{type(ioe).__name__}]: {ioe}\n"
        )

    @staticmethod
    def main(args: list[str] | None = None) -> int:
        parser = argparse.ArgumentParser(
            prog="overlaypdf",
            description="Adds an overlay to a PDF document",
        )
        parser.add_argument("-odd", default=None)
        parser.add_argument("-even", default=None)
        parser.add_argument("-first", default=None)
        parser.add_argument("-last", default=None)
        parser.add_argument("-useAllPages", dest="useAllPages", default=None)
        parser.add_argument(
            "-adjustRotation", dest="adjustRotation", action="store_true", default=False,
        )
        parser.add_argument("-default", dest="default_overlay", default=None)
        parser.add_argument("-position", default="BACKGROUND")
        # Upstream picocli ``-page`` is a Map<Integer,String> — accept the
        # ``<page>=<file>`` syntax once per occurrence, mirroring the
        # picocli rendering.
        parser.add_argument(
            "-page", dest="page", action="append", default=[],
            metavar="N=FILE",
            help="overlay file used for the given page number, may occur more than once",
        )
        parser.add_argument(
            "-password", default=None, help="the password to decrypt the documents",
        )
        parser.add_argument(
            "-ownerPassword", dest="ownerPassword", default=None,
            help="the owner password of the documents, which the output keeps as "
            "owner password",
        )
        parser.add_argument("-i", "--input", dest="infile", required=True)
        parser.add_argument("-o", "--output", dest="outfile", required=True)
        ns = parser.parse_args(args)
        runner = OverlayPDF()
        runner.odd_page_overlay = Path(ns.odd) if ns.odd else None
        runner.even_page_overlay = Path(ns.even) if ns.even else None
        runner.first_page_overlay = Path(ns.first) if ns.first else None
        runner.last_page_overlay = Path(ns.last) if ns.last else None
        runner.use_all_pages = Path(ns.useAllPages) if ns.useAllPages else None
        runner.adjust_rotation = ns.adjustRotation
        runner.default_overlay = Path(ns.default_overlay) if ns.default_overlay else None
        runner.position = Position.value_of(ns.position)
        runner.password = ns.password
        runner.owner_password = ns.ownerPassword
        runner.infile = Path(ns.infile)
        runner.outfile = Path(ns.outfile)
        # Parse ``page`` map entries (one per ``-page N=file``).
        page_map: dict[int, str] = {}
        for entry in ns.page:
            if "=" not in entry:
                raise SystemExit(
                    f"-page expects N=FILE format, got: {entry!r}"
                )
            num_str, _, file_path = entry.partition("=")
            page_map[int(num_str)] = file_path
        runner.specific_page_overlay_file = page_map
        return runner.call()


if __name__ == "__main__":
    sys.exit(OverlayPDF.main(sys.argv[1:]))
