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
from fastapi import HTTPException, Request

from seismobrain_api.auth import deps
from seismobrain_core.roles import SystemRole


def _header_principal(request: Request) -> deps.AuthPrincipal:
    """Test-only fake login: X-User-Id / X-System-Role stand in for a token."""
    user_id = request.headers.get("X-User-Id")
    try:
        role = SystemRole(request.headers.get("X-System-Role", SystemRole.USER.value))
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="invalid system role") from exc
    if not user_id:
        if role is SystemRole.SYSTEM_ADMIN:
            return deps.AuthPrincipal(user_id="test-admin", system_role=role)
        raise HTTPException(status_code=401, detail="authentication required")
    user = deps._container(request).user_store.get_by_id(user_id)
    return deps.AuthPrincipal(
        user_id=user_id,
        system_role=role,
        email=user.email if user else None,
        name=user.name if user else None,
    )


@pytest.fixture(autouse=True)
def _header_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deps, "_principal_without_token", _header_principal)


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
