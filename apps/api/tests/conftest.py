"""
File: conftest.py
Description: API test defaults — deterministic model backend (no model downloads)
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-11-29
Modified: 2026-11-29
Version: 0.1.0
Copyright: © 2026 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _deterministic_models(monkeypatch: pytest.MonkeyPatch) -> None:
    # build_starter_app() would otherwise load (and on first run download) the
    # fastembed models in a background thread. Tests that need real-model behaviour
    # inject a backend explicitly.
    monkeypatch.setenv("SB_MODELS_BACKEND", "deterministic")


@pytest.fixture(autouse=True)
def _test_client_host(monkeypatch: pytest.MonkeyPatch) -> None:
    # TestClient sends "Host: testserver", which the host check would reject.
    monkeypatch.setenv("ALLOWED_HOSTS", "testserver")
