"""Top-level pytest configuration for pypdfbox.

Houses the cross-cutting hooks that need to apply to every test
module:

* the auto-applied ``live_oracle`` marker (see below; the ``serial`` and
  ``live_oracle`` markers themselves are registered in ``pyproject.toml``);
* an opt-out for Tk-based tests via the ``PYPDFBOX_SKIP_TK`` env var.
  Setting ``PYPDFBOX_SKIP_TK=1`` makes every ``tk_root`` fixture
  (defined across the debugger subpackage conftests) skip the test.
  This is useful for headless CI and for running multiple ``pytest``
  invocations concurrently from independent shells on macOS, where
  two processes contending for the same WindowServer connection can
  push one of them into a fatal NSAlert modal loop (observed during
  waves 1300-1302).

The actual ``tk_root`` fixtures live under ``tests/debugger/*/conftest.py``;
this module only provides the global skip hook and the marker hook.
"""

import os
import pathlib
import re

import pytest

# The ``serial`` and ``live_oracle`` markers are registered in
# ``pyproject.toml`` (``[tool.pytest.ini_options] markers``), so runs that
# never load this file (``pytest -m live_oracle archive/tests/...``) know
# them too.


# Auto-marking the live-differential tests
# ---------------------------------------
# ~44 hand-written test modules embed a live differential against
# ``archive/oracle/jars/pdfbox-app-*.jar``. They are NOT under a
# ``*/oracle/*`` path, so the ``--ignore-glob='*/oracle/*'`` filter never
# excluded them, and each one pays JVM start-up -- which is what turned the
# "fast" suite into a multi-minute, CPU-saturating run.
#
# Detection is by module source rather than by a decorator because the
# modules reach the harness through several idioms (``requires_oracle``,
# a bare ``run_probe``, a try/except import fallback). One substring check
# per file, cached, catches all of them and cannot drift out of sync with
# a decorator someone forgets to apply.
_ORACLE_HARNESS_IMPORT = "oracle.harness"
_uses_live_oracle: dict[str, bool] = {}


def _module_uses_live_oracle(path: pathlib.Path) -> bool:
    key = str(path)
    cached = _uses_live_oracle.get(key)
    if cached is None:
        try:
            cached = _ORACLE_HARNESS_IMPORT in path.read_text(encoding="utf-8")
        except OSError:  # pragma: no cover - unreadable/synthetic module
            cached = False
        _uses_live_oracle[key] = cached
    return cached


_TK_IMPORT = re.compile(r"^\s*(?:import tkinter|from tkinter)", re.MULTILINE)
_uses_tk: dict[str, bool] = {}
# Fixtures in the debugger conftests that create a real Tk root.
_TK_FIXTURES = frozenset({"tk_root", "_shared_tk_root", "_tk_root_session"})


def _module_uses_tk(path: pathlib.Path) -> bool:
    """True when the test module imports tkinter (it may open real Tk
    windows), detected by source like ``live_oracle``."""
    key = str(path)
    cached = _uses_tk.get(key)
    if cached is None:
        try:
            cached = _TK_IMPORT.search(path.read_text(encoding="utf-8")) is not None
        except OSError:
            cached = False
        _uses_tk[key] = cached
    return cached


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        path = getattr(item, "path", None)
        if path is None:
            continue
        if _module_uses_live_oracle(path):
            item.add_marker(pytest.mark.live_oracle)
        fixtures = getattr(item, "fixturenames", ())
        if _module_uses_tk(path) or any(f in _TK_FIXTURES for f in fixtures):
            item.add_marker(pytest.mark.tk)


@pytest.fixture(autouse=True, scope="session")
def _pypdfbox_skip_tk_env_var() -> None:
    """No-op session fixture; exists only to centralise the env-var
    contract documented at the top of this module. Actual skipping is
    performed in the per-subpackage ``tk_root`` fixtures, which call
    :func:`should_skip_tk` (re-exported below).
    """
    return


def should_skip_tk() -> bool:
    """Return ``True`` if the caller should skip Tk-based tests.

    Triggered by ``PYPDFBOX_SKIP_TK=1`` in the environment. Used by
    ``tk_root`` fixtures throughout ``tests/debugger/`` so callers can
    opt out of Tk-heavy tests without editing every conftest.
    """
    return os.environ.get("PYPDFBOX_SKIP_TK", "") == "1"


# Shared RSA test keys
# --------------------
# ``tests/_rsa_key_pool.pooled_rsa_key`` reuses RSA keys across tests (key
# generation was ~10 s of the suite). These hooks tell it where it is
# running: inside a test (keys distinct per call, reused across tests) or
# in an import / class-, module-, package-, session-scoped fixture (key
# reserved, never handed to another test).
from tests import _rsa_key_pool  # noqa: E402


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    _rsa_key_pool.begin_test()
    try:
        yield
    finally:
        _rsa_key_pool.end_test()


@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(fixturedef, request):
    wide = _rsa_key_pool.enter_fixture(fixturedef.scope)
    try:
        yield
    finally:
        _rsa_key_pool.exit_fixture(wide)
