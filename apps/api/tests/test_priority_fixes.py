"""
File: test_priority_fixes.py
Description: Regressions for air-gap egress, header login, strict mode, Gemini key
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

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from chat_fixtures import seed_grounded_chat
from fastapi.testclient import TestClient

from seismobrain_adapters.llm.transport import RecordingTransport
from seismobrain_api.auth import deps
from seismobrain_api.container import AppContainer
from seismobrain_api.starter import build_starter_app

_ORIGINAL_ANONYMOUS = deps._principal_without_token
ADMIN = {"X-System-Role": "system_admin", "X-User-Id": "alice"}
ALICE = {"X-User-Id": "alice"}


@pytest.fixture
def app_container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, AppContainer]:
    monkeypatch.setenv("JWT_SECRET", "a" * 64)
    monkeypatch.setenv("MASTER_KEY", "b" * 64)
    (tmp_path / "spa").mkdir()
    (tmp_path / "spa" / "index.html").write_text("x")
    app = build_starter_app(data_dir=tmp_path / "data", spa_dir=tmp_path / "spa")
    return app, app.state.container


def _reply(text: str) -> RecordingTransport:
    return RecordingTransport(response={"choices": [{"message": {"content": text}}]})


def _add_provider(container: AppContainer, kind: str, url: str, locality: str) -> str:
    return container.admin_catalog.create_provider(
        kind=kind,
        name=kind,
        models=["m"],
        api_key="secret-key-123",
        master_key=container.settings.master_key,
        actor="test",
        base_url=url,
        locality=locality,
    ).id


def _ask(client: TestClient, **body: Any) -> dict[str, list[dict[str, Any]]]:
    conv = client.post("/api/v1/conversations", headers=ALICE, json={}).json()["id"]
    response = client.post(
        f"/api/v1/conversations/{conv}/messages",
        headers=ALICE,
        json={"content": "What is the torque for flange P2/94?", **body},
    )
    events: dict[str, list[dict[str, Any]]] = {}
    for block in response.text.split("\n\n"):
        fields = dict(x.split(": ", 1) for x in block.splitlines() if ": " in x)
        if "event" in fields:
            events.setdefault(fields["event"], []).append(json.loads(fields["data"]))
    return events


# 1. Air-gapped


def test_air_gapped_never_calls_an_external_provider(
    app_container: tuple[Any, AppContainer],
) -> None:
    app, container = app_container
    seed_grounded_chat(container)  # configures an openrouter.ai provider
    transport = container.llm_transport
    assert isinstance(transport, RecordingTransport)
    external_id = container.admin_catalog.list_providers()[0].id
    # A local kind declared external is not local either.
    _add_provider(container, "ollama_vllm", "https://llm.example.com/v1", "external")
    container.settings.air_gapped = True
    client = TestClient(app)

    events = _ask(client)
    probe = client.post(f"/admin/providers/{external_id}/test", headers=ADMIN).json()

    assert events["final"][0]["refusal"]["type"] == "provider_error"
    assert probe["ok"] is False and "AIR_GAPPED" in probe["error"]
    assert transport.calls == []


def test_air_gapped_still_uses_a_local_provider(
    app_container: tuple[Any, AppContainer],
) -> None:
    app, container = app_container
    seed_grounded_chat(container)
    _add_provider(container, "ollama_vllm", "http://127.0.0.1:11434/v1", "local")
    container.settings.air_gapped = True
    transport = container.llm_transport
    assert isinstance(transport, RecordingTransport)

    events = _ask(TestClient(app))

    assert events["final"][0]["answer"]
    assert [c["url"] for c in transport.calls] == ["http://127.0.0.1:11434/v1/chat/completions"]


# 2. Header login


def test_identity_headers_without_a_token_are_rejected(
    app_container: tuple[Any, AppContainer], monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = app_container
    monkeypatch.setattr(deps, "_principal_without_token", _ORIGINAL_ANONYMOUS)
    client = TestClient(app)

    for headers in (ADMIN, {"X-System-Role": "system_admin"}, ALICE):
        assert client.get("/admin/providers", headers=headers).status_code == 401
        assert client.get("/api/v1/conversations", headers=headers).status_code == 401


# 3. Strict mode


@pytest.mark.parametrize(("mode", "kept", "removed"), [("strict", 1, 2), ("balanced", 3, 0)])
def test_grounding_mode_is_applied_and_reported_truthfully(
    app_container: tuple[Any, AppContainer], mode: str, kept: int, removed: int
) -> None:
    app, container = app_container
    seed_grounded_chat(container)
    container.llm_transport = _reply(
        "Torque for flange P2/94 is 40 Nm [E1]. "
        "Torque for flange P2/94 is 90 Nm [E1]. "
        "Bananas orbit quietly."
    )

    final = _ask(TestClient(app), grounding_mode=mode)["final"][0]

    assert len(final["answer"]) == kept
    assert final["grounding"]["mode"] == mode
    assert final["grounding"]["supported"] == 1
    assert final["grounding"]["removed"] == removed


def test_strict_mode_refuses_when_nothing_is_supported(
    app_container: tuple[Any, AppContainer],
) -> None:
    app, container = app_container
    seed_grounded_chat(container)
    container.llm_transport = _reply("Torque for flange P2/94 is 90 Nm [E1].")

    final = _ask(TestClient(app), grounding_mode="strict")["final"][0]

    assert final["refusal"]["type"] == "insufficient_evidence"


# 6. Gemini key


class _Unauthorized:
    def __init__(self) -> None:
        self.url = ""
        self.headers: dict[str, str] = {}

    def post_json(
        self, url: str, *, headers: dict[str, str], body: dict[str, Any]
    ) -> dict[str, Any]:
        self.url, self.headers = url, headers
        httpx.Response(401, request=httpx.Request("POST", url)).raise_for_status()
        raise AssertionError("unreachable")


def test_gemini_key_is_sent_in_a_header_and_never_echoed(
    app_container: tuple[Any, AppContainer],
) -> None:
    app, container = app_container
    transport = _Unauthorized()
    container.llm_transport = transport
    provider_id = _add_provider(
        container, "gemini", "https://generativelanguage.googleapis.com", "external"
    )

    result = TestClient(app).post(f"/admin/providers/{provider_id}/test", headers=ADMIN).json()

    assert result["ok"] is False
    assert "secret-key-123" not in result["error"] + transport.url
    assert transport.headers["x-goog-api-key"] == "secret-key-123"
