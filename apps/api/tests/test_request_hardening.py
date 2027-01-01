"""
File: test_request_hardening.py
Description: Host allowlist, Bearer support and login requirements on API routes
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2027-01-01
Modified: 2027-01-01
Version: 0.1.0
Copyright: © 2027 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_auth_bearer import _client

_ADMIN_HEADER = {"X-System-Role": "system_admin"}


def _login(client: TestClient) -> dict[str, str]:
    creds = {"email": "admin@example.com", "password": "a-long-test-password-1"}
    client.post("/auth/register", json={**creds, "name": "Admin"})
    token = client.post("/auth/token", json=creds).json()["access_token"]
    client.cookies.clear()
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    return _client(tmp_path, monkeypatch)


@pytest.mark.parametrize("host", ["127.0.0.1:8080", "localhost:5173", "[::1]:8080"])
def test_local_hosts_are_accepted(client: TestClient, host: str) -> None:
    assert client.get("/auth/status", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1.evil.example:8080", ""])
def test_foreign_host_is_rejected_even_with_admin_header(client: TestClient, host: str) -> None:
    response = client.get("/admin/users", headers={**_ADMIN_HEADER, "Host": host})
    assert response.status_code == 400


def test_health_probes_ignore_host(client: TestClient) -> None:
    assert client.get("/health", headers={"Host": "10.0.0.7"}).status_code == 200


def test_public_url_and_extra_hosts_are_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALLOWED_HOSTS", "nas.local, 192.168.1.20")
    client = _client(tmp_path, monkeypatch)
    for host in ("nas.local:8080", "192.168.1.20"):
        assert client.get("/auth/status", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("path", ["/admin/audit", "/admin/audit/export"])
def test_audit_log_accepts_admin_token(client: TestClient, path: str) -> None:
    assert client.get(path, headers=_login(client)).status_code == 200
    assert client.get(path, headers=_ADMIN_HEADER).status_code == 200
    assert client.get(path).status_code == 401


def test_search_and_export_accept_token(client: TestClient) -> None:
    bearer = _login(client)
    search = client.post("/api/v1/search", json={"query": "x"}, headers=bearer)
    assert search.status_code == 200
    export = client.get("/api/v1/conversations/c/messages/m/export", headers=bearer)
    assert export.status_code == 404


def test_feedback_requires_login(client: TestClient) -> None:
    body = {"message_id": "m", "rating": "down", "reason": "other"}
    assert client.post("/api/v1/feedback", json=body).status_code == 401
    assert client.post("/api/v1/feedback/x/promote").status_code == 401
    assert client.post("/api/v1/feedback", json=body, headers=_login(client)).status_code == 201
