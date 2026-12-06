"""Live differential: ``getObjectFromPool(key).getObject()`` for listed,
unlisted (brute-forced), absent and wrong-generation keys must match PDFBox
3.0.8 (``ObjectFromPoolProbe``)."""

from pypdfbox.cos import COSInteger, COSObjectKey, COSString
from pypdfbox.loader import Loader
from tests.cos.test_cos_document_pool_parser_backed import unlisted_object_pdf
from tests.oracle.harness import requires_oracle, run_probe_text

KEYS = ("1:0", "2:0", "4:0", "4:1", "9:0")


def _describe(value: object) -> str:
    if value is None:
        return "null -"
    if isinstance(value, COSString):
        return f"string {value.get_string()}"
    if isinstance(value, COSInteger):
        return f"int {value.long_value()}"
    return f"{type(value).__name__} -"


@requires_oracle
def test_object_from_pool_matches_pdfbox(tmp_path) -> None:
    data = unlisted_object_pdf()
    path = tmp_path / "unlisted.pdf"
    path.write_bytes(data)
    java = run_probe_text("ObjectFromPoolProbe", str(path), *KEYS).splitlines()
    doc = Loader.load_pdf(data)
    try:
        ours = []
        for item in KEYS:
            num, gen = (int(x) for x in item.split(":"))
            value = doc.get_object_from_pool(COSObjectKey(num, gen)).get_object()
            ours.append(f"{num} {gen} {_describe(value)}")
    finally:
        doc.close()
    assert ours == java
