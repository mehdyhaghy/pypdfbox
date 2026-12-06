"""Live differential: PDFBox 3.0.8 reads an encrypted document's
incremental update written by pypdfbox (RC4 and AES, classic and xref
stream, user and owner password)."""

from pathlib import Path

import pytest

from tests.oracle.harness import requires_oracle, run_probe_text
from tests.pdfwriter.test_incremental_save_encrypted import (
    _ADDED_STREAM,
    _CASES,
    _IDS,
    _NEW_CONTENT,
    _encrypted_source,
    _incremental_update,
)


@requires_oracle
@pytest.mark.parametrize(("cipher", "layout"), _CASES, ids=_IDS)
@pytest.mark.parametrize("password", ["user", "owner"])
def test_pdfbox_reads_increment(
    cipher: str, layout: str, password: str, tmp_path: Path
) -> None:
    data = _incremental_update(_encrypted_source(cipher, layout))
    path = tmp_path / "increment.pdf"
    path.write_bytes(data)
    java = run_probe_text("EncryptedIncrementReadProbe", str(path), password)
    lines = dict(line.split(" ", 1) for line in java.splitlines())
    assert lines["encrypted"] == "true"
    assert lines["title"] == "changed title"
    assert lines["xstream"] == _ADDED_STREAM.decode("latin-1")
    assert lines["contents"] == _NEW_CONTENT.decode("latin-1")
