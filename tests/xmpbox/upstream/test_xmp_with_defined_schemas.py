"""Port of xmpbox/src/test/java/org/apache/xmpbox/TestXMPWithDefinedSchemas.java

Upstream baseline: PDFBox 3.0.x. Fixtures bundled under
``tests/fixtures/xmpbox/validxmp/``.

Parametrised round-trip parsing of XMP packets carrying well-defined
schemas — the parser must produce a non-empty schema list for each.
"""
from pathlib import Path

import pytest

from pypdfbox.xmpbox import DomXmpParser

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "xmpbox" / "validxmp"


@pytest.mark.parametrize(
    "path",
    [
        "override_ns.rdf",
        "ghost2.xmp",
        "history2.rdf",
        "Notepad++_A1b.xmp",
        "metadata.rdf",
        "PDFBOX-6099.xmp",
    ],
)
def test_main(path: str) -> None:
    fixture_path = _FIXTURES / path
    with fixture_path.open("rb") as is_:
        builder = DomXmpParser()
        # Upstream's default (strict) parser: properties declared in the
        # packet's ``pdfaExtension:schemas`` (e.g. ``pdf:Trapped``) are
        # accepted.
        rxmp = builder.parse(is_)
        # ensure basic parsing was OK
        assert rxmp.get_all_schemas()
