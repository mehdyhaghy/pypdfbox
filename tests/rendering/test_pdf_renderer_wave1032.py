
import pytest

from tests.rendering import test_pdf_renderer_wave922 as wave922


def test_wave922_local_handler_is_invoked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def call_wave922_handler(_monkeypatch: pytest.MonkeyPatch) -> None:
        wave922.wave591.renderer_module._DISPATCH["W591"](None, object(), [])

    monkeypatch.setattr(
        wave922.wave591,
        "test_process_operator_rethrows_plain_handler_os_error",
        call_wave922_handler,
    )

    with pytest.raises(
        AssertionError,
        match="original handler should only be restored",
    ):
        wave922.test_wave591_dispatch_restore_else_branch(monkeypatch)
