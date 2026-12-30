"""``PDFToImage`` class port — renders PDF pages to image files.

Upstream Java reference:
    pdfbox/tools/src/main/java/org/apache/pdfbox/tools/PDFToImage.java
    (lines 52-221)

We use the existing pypdfbox renderer and the ``ImageIOUtil`` codec
helper. Pillow + ``ImageIOUtil`` cover JPEG / PNG / TIFF output.
"""
import argparse
import contextlib
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pypdfbox.cos import COSDocument
from pypdfbox.loader import Loader
from pypdfbox.pdmodel.pd_document import PDDocument
from pypdfbox.pdmodel.pd_rectangle import PDRectangle
from pypdfbox.rendering.image_type import ImageType
from pypdfbox.rendering.pdf_renderer import PDFRenderer
from pypdfbox.tools.imageio.image_io_util import ImageIOUtil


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


class PDFToImage:
    def __init__(self) -> None:
        self.password: str | None = None
        self.image_format: str = "jpg"
        self.output_prefix: str | None = None
        self.page: int = -1
        self.start_page: int = 1
        self.end_page: int = 2**31 - 1
        self.image_type: str = "RGB"
        self.dpi: int = 0
        self.quality: float = -1.0
        self.cropbox: list[int] | None = None
        self.show_time: bool = False
        self.subsampling: bool = False
        self.hinting: bool = False
        self.infile: Path | None = None

    def call(self) -> int:
        if self.infile is None:
            raise OSError("infile is required")
        if self.output_prefix is None:
            self.output_prefix = str(Path(self.infile).resolve().with_suffix(""))

        supported = ImageIOUtil.get_writer_format_names()
        if self.image_format not in supported:
            sys.stderr.write(
                f"Error: Invalid image format {self.image_format} - "
                f"supported formats: {', '.join(supported)}\n"
            )
            return 2

        if self.quality < 0:  # pragma: no branch
            # Defensive: the CLI default leaves quality at the sentinel -1
            # so this branch always fires; the False arm has no live caller.
            self.quality = 0.0 if self.image_format == "png" else 1.0

        if self.dpi == 0:
            # Headless environments default to 96 (matches upstream HeadlessException branch).
            self.dpi = 96

        try:
            with _open_doc(self.infile, self.password or "") as document:
                if not document.get_current_access_permission().can_extract_content():
                    sys.stderr.write(
                        "You do not have permission to render the document\n"
                    )
                    return 1
                try:
                    form = document.get_document_catalog().get_acro_form()
                    if form is not None and getattr(form, "get_need_appearances", lambda: False)():
                        form.refresh_appearances()
                except (AttributeError, NotImplementedError):
                    pass

                if self.cropbox is not None and len(self.cropbox) == 4:
                    self.change_crop_box(document, *self.cropbox)

                start = time.perf_counter_ns()
                if self.page != -1:
                    self.start_page = self.page
                    self.end_page = self.page
                success = True
                end_page = min(self.end_page, document.get_number_of_pages())
                renderer = PDFRenderer(document)
                with contextlib.suppress(AttributeError):
                    renderer.set_subsampling_allowed(self.subsampling)
                with contextlib.suppress(AttributeError):
                    renderer.set_hinting_enabled(self.hinting)
                # Resolve string ``-color`` to the ``ImageType`` enum the
                # renderer expects (upstream picocli auto-converts).
                if isinstance(self.image_type, str):
                    try:
                        resolved_image_type = ImageType[self.image_type.upper()]
                    except KeyError:
                        sys.stderr.write(
                            f"Error: Invalid color value '{self.image_type}'\n"
                        )
                        return 2
                else:
                    resolved_image_type = self.image_type
                for i in range(self.start_page - 1, end_page):
                    image = renderer.render_image_with_dpi(i, self.dpi, resolved_image_type)
                    filename = f"{self.output_prefix}-{i + 1}.{self.image_format}"
                    ok = ImageIOUtil.write_image(image, filename, self.dpi, self.quality)
                    success = success and ok

                end = time.perf_counter_ns()
                duration_ms = (end - start) // 1_000_000
                count = 1 + end_page - self.start_page
                if self.show_time:
                    plural = "" if count == 1 else "s"
                    sys.stderr.write(
                        f"Rendered {count} page{plural} in {duration_ms}ms\n"
                    )
                if not success:
                    sys.stderr.write(
                        f"Error: no writer found for image format '{self.image_format}'\n"
                    )
                    return 1
        except OSError as ioe:
            sys.stderr.write(
                f"Error converting document [{type(ioe).__name__}]: {ioe}\n"
            )
            return 4
        return 0

    @staticmethod
    def change_crop_box(document: PDDocument, a: float, b: float, c: float, d: float) -> None:
        """Mirror of upstream private static ``changeCropBox``."""
        for page in document.get_pages():
            rect = PDRectangle()
            rect.set_lower_left_x(a)
            rect.set_lower_left_y(b)
            rect.set_upper_right_x(c)
            rect.set_upper_right_y(d)
            page.set_crop_box(rect)

    @staticmethod
    def main(args: list[str] | None = None) -> int:
        parser = argparse.ArgumentParser(
            prog="pdftoimage", description="Converts a PDF document to image(s)",
        )
        parser.add_argument("-password", default=None)
        parser.add_argument("-format", dest="format", default="jpg")
        parser.add_argument("-prefix", "-outputPrefix", dest="prefix", default=None)
        parser.add_argument("-page", type=int, default=-1)
        parser.add_argument("-startPage", dest="startPage", type=int, default=1)
        parser.add_argument(
            "-endPage", dest="endPage", type=int, default=2**31 - 1,
        )
        parser.add_argument("-color", dest="color", default="RGB")
        parser.add_argument("-dpi", "-resolution", dest="dpi", type=int, default=0)
        parser.add_argument("-quality", type=float, default=-1.0)
        parser.add_argument("-cropbox", nargs=4, type=int, default=None)
        parser.add_argument("-time", action="store_true", dest="show_time")
        parser.add_argument("-subsampling", action="store_true")
        parser.add_argument("-hinting", action="store_true")
        parser.add_argument("-i", "--input", dest="infile", required=True)
        ns = parser.parse_args(args)
        runner = PDFToImage()
        runner.password = ns.password
        runner.image_format = ns.format
        runner.output_prefix = ns.prefix
        runner.page = ns.page
        runner.start_page = ns.startPage
        runner.end_page = ns.endPage
        runner.image_type = ns.color
        runner.dpi = ns.dpi
        runner.quality = ns.quality
        runner.cropbox = ns.cropbox
        runner.show_time = ns.show_time
        runner.subsampling = ns.subsampling
        runner.hinting = ns.hinting
        runner.infile = Path(ns.infile)
        return runner.call()


if __name__ == "__main__":
    sys.exit(PDFToImage.main(sys.argv[1:]))
