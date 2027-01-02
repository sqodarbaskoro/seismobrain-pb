"""
File: test_message_controls.py
Description: Stop, regenerate, copy with citations (T3.16)
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-09-16
Modified: 2026-09-16
Version: 0.1.0
Copyright: © 2026 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from chat_fixtures import seed_grounded_chat
from fastapi.testclient import TestClient
from httpx import Response

from seismobrain_adapters.authz.deny import DenyAllAuthorizationGuard
from seismobrain_adapters.event_log.in_memory import InMemoryEventLog
from seismobrain_adapters.metadata.sqlite import SqliteMetadataStore
from seismobrain_adapters.object_store.filesystem import FilesystemObjectStore
from seismobrain_adapters.queue.in_process import InProcessJobQueue
from seismobrain_adapters.rate_limit.in_memory import InMemoryRateLimiter
from seismobrain_api.app import create_app
from seismobrain_api.auth.users import InMemoryUserStore
from seismobrain_api.config import Settings
from seismobrain_api.container import AppContainer
from seismobrain_api.conversations import MessageRecord
from seismobrain_api.routes import conversations as conversations_route
from seismobrain_core.typed_refusals import RefusalType, make_refusal


@pytest.fixture
def container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppContainer:
    monkeypatch.setenv("JWT_SECRET", "a" * 64)
    monkeypatch.setenv("MASTER_KEY", "b" * 64)
    monkeypatch.setenv("SB_TIER", "starter")
    c = AppContainer(
        settings=Settings(),  # type: ignore[call-arg]
        metadata_store=SqliteMetadataStore(tmp_path / "meta.db"),
        job_queue=InProcessJobQueue(tmp_path / "jobs"),
        object_store=FilesystemObjectStore(tmp_path / "objects"),
        event_log=InMemoryEventLog(),
        rate_limiter=InMemoryRateLimiter(),
        authorization_guard=DenyAllAuthorizationGuard(),
        user_store=InMemoryUserStore(),
    )
    seed_grounded_chat(c)
    return c


def test_stop_regenerate_copy(container: AppContainer) -> None:
    client = TestClient(create_app(container))
    headers = {"X-User-Id": "u1"}
    conv_id = client.post(
        "/api/v1/conversations", json={"workspace_id": "ws"}, headers=headers
    ).json()["id"]
    stream = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": "What is torque for P2/94?"},
        headers=headers,
    )
    assert "final" in stream.text
    # Extract message id from store
    conv = container.conversations.get(conv_id)
    assert conv is not None
    assistant = [m for m in conv.messages if m.role == "assistant"][-1]

    stopped = client.post(
        f"/api/v1/conversations/{conv_id}/messages/{assistant.id}/stop",
        headers=headers,
    )
    # Nothing left to stop once the answer is saved.
    assert stopped.json()["status"] == "final"

    regen = client.post(
        f"/api/v1/conversations/{conv_id}/messages/{assistant.id}/regenerate",
        headers=headers,
    )
    assert regen.status_code == 200
    assert regen.json()["id"] != assistant.id

    copied = client.get(
        f"/api/v1/conversations/{conv_id}/messages/{assistant.id}/copy",
        headers=headers,
    )
    assert copied.status_code == 200
    assert "Ops Manual" in copied.json()["markdown"]


def _ask(client: TestClient, conv_id: str, headers: dict[str, str], **extra: object) -> str:
    return client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": "What is torque for P2/94?", **extra},
        headers=headers,
    ).text


def _start(container: AppContainer) -> tuple[TestClient, dict[str, str], str]:
    client = TestClient(create_app(container))
    headers = {"X-User-Id": "u1"}
    conv_id = client.post(
        "/api/v1/conversations", json={"workspace_id": "ws"}, headers=headers
    ).json()["id"]
    return client, headers, conv_id


def test_stop_during_generation_discards_the_answer(
    container: AppContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers, conv_id = _start(container)
    real = conversations_route.run_conversation_doc_qa
    stopped: list[str] = []

    def stop_midway(*args: object, **kwargs: object) -> object:
        result = real(*args, **kwargs)  # type: ignore[arg-type]
        message_id = next(iter(container.generations._running))
        stopped.append(
            client.post(
                f"/api/v1/conversations/{conv_id}/messages/{message_id}/stop",
                headers=headers,
            ).json()["status"]
        )
        # Recorded at once, not when the provider call eventually returns.
        saved = _assistants(container, conv_id)
        assert [(m.status, m.grounding_mode) for m in saved] == [("interrupted", "balanced")]
        return result

    monkeypatch.setattr(conversations_route, "run_conversation_doc_qa", stop_midway)
    stream = _ask(client, conv_id, headers)

    assert stopped == ["interrupted"]
    assert "event: sentence" not in stream
    conv = container.conversations.get(conv_id)
    assert conv is not None
    assert [m.status for m in conv.messages] == ["final", "interrupted"]
    assert conv.messages[-1].answer == []
    assert container.generations._running == {}


def test_regenerate_asks_again_with_the_same_settings(
    container: AppContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers, conv_id = _start(container)
    _ask(client, conv_id, headers, grounding_mode="strict", scope={"collections": ["c-x"]})
    _ask(client, conv_id, headers, grounding_mode="strict", scope={"collections": ["c-x"]})
    conv = container.conversations.get(conv_id)
    assert conv is not None
    older, latest = [m.id for m in conv.messages if m.role == "assistant"]

    real = conversations_route.run_conversation_doc_qa
    calls: list[dict[str, object]] = []

    def record(*args: object, **kwargs: object) -> object:
        calls.append(kwargs)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(conversations_route, "run_conversation_doc_qa", record)
    url = f"/api/v1/conversations/{conv_id}/messages"
    assert client.post(f"{url}/{older}/regenerate", headers=headers).status_code == 409
    assert calls == []
    assert client.post(f"{url}/{latest}/regenerate", headers=headers).status_code == 200

    assert calls[0]["mode"] == "strict"
    assert calls[0]["collection_ids"] == []  # still scoped to c-x, not widened
    conv = container.conversations.get(conv_id)
    assert conv is not None
    assert [m.role for m in conv.messages].count("user") == 2


def test_history_returns_trace_and_generation_record(container: AppContainer) -> None:
    client, headers, conv_id = _start(container)
    _ask(client, conv_id, headers)
    history = client.get(f"/api/v1/conversations/{conv_id}/messages", headers=headers)
    assistant = history.json()["messages"][-1]
    assert assistant["trace"]["route"]
    assert assistant["generation_record"]["prompt_context_hash"]


def test_copy_leaves_out_a_missing_page(container: AppContainer) -> None:
    client, headers, conv_id = _start(container)
    container.conversations.add_message(
        conv_id,
        "u1",
        MessageRecord(
            id="m-no-page",
            conversation_id=conv_id,
            role="assistant",
            content="",
            answer=[{"text": "Torque is 40 Nm.", "citations": ["C1"]}],
            citations={"C1": {"title": "Ops Manual", "section": "", "page": None}},
        ),
    )
    copied = client.get(
        f"/api/v1/conversations/{conv_id}/messages/m-no-page/copy", headers=headers
    )
    assert copied.json()["markdown"] == "Torque is 40 Nm. (Ops Manual)"


def test_copy_drops_evidence_tags(container: AppContainer) -> None:
    client, headers, conv_id = _start(container)
    container.conversations.add_message(
        conv_id,
        "u1",
        MessageRecord(
            id="m-tags",
            conversation_id=conv_id,
            role="assistant",
            content="",
            answer=[
                {"text": "Torque is 40 Nm [E1].", "citations": ["C1"]},
                {"text": "[E1]", "citations": ["C1"]},
            ],
            citations={"C1": {"title": "Ops Manual", "page": 3}},
        ),
    )
    copied = client.get(
        f"/api/v1/conversations/{conv_id}/messages/m-tags/copy", headers=headers
    )
    assert copied.json()["markdown"] == "Torque is 40 Nm. (Ops Manual p.3)"


def _assistants(container: AppContainer, conv_id: str) -> list[MessageRecord]:
    conv = container.conversations.get(conv_id)
    assert conv is not None
    return [m for m in conv.messages if m.role == "assistant"]


def _regenerate(client: TestClient, conv_id: str, message_id: str) -> Response:
    return client.post(
        f"/api/v1/conversations/{conv_id}/messages/{message_id}/regenerate",
        headers={"X-User-Id": "u1"},
    )


def test_record_holds_what_was_sent_even_when_nothing_is_cited(
    container: AppContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers, conv_id = _start(container)
    real = conversations_route.run_conversation_doc_qa

    def uncited(*args: object, **kwargs: object) -> object:
        result = real(*args, **kwargs)  # type: ignore[arg-type]
        assert result.grounding is not None
        sentences = tuple(replace(s, evidence_ids=()) for s in result.grounding.sentences)
        return replace(
            result,
            citations=(),
            grounding=replace(result.grounding, sentences=sentences),
            evidence_texts={"E1": "first chunk", "E2": "second chunk"},
        )

    monkeypatch.setattr(conversations_route, "run_conversation_doc_qa", uncited)
    _ask(client, conv_id, headers)

    (answer,) = _assistants(container, conv_id)
    assert {
        eid: container.evidence_snapshots.get(uri)
        for eid, uri in answer.evidence_snapshot_uris.items()
    } == {"E1": "first chunk", "E2": "second chunk"}


def test_refused_regenerate_keeps_the_old_answer(
    container: AppContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers, conv_id = _start(container)
    _ask(client, conv_id, headers)
    (answer,) = _assistants(container, conv_id)
    real = conversations_route.run_conversation_doc_qa

    def provider_down(*args: object, **kwargs: object) -> object:
        return replace(
            real(*args, **kwargs),  # type: ignore[arg-type]
            refusal=make_refusal(RefusalType.PROVIDER_ERROR),
        )

    monkeypatch.setattr(conversations_route, "run_conversation_doc_qa", provider_down)
    response = _regenerate(client, conv_id, answer.id)

    assert response.json()["refusal"]["type"] == "provider_error"
    assert response.json()["id"] == answer.id
    assert [m.id for m in _assistants(container, conv_id)] == [answer.id]


def test_regenerate_overtaken_by_a_new_question_saves_nothing(
    container: AppContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers, conv_id = _start(container)
    _ask(client, conv_id, headers)
    (answer,) = _assistants(container, conv_id)
    real = conversations_route.run_conversation_doc_qa

    def asked_meanwhile(*args: object, **kwargs: object) -> object:
        container.conversations.add_message(
            conv_id,
            "u1",
            MessageRecord(id="q2", conversation_id=conv_id, role="user", content="Next?"),
        )
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(conversations_route, "run_conversation_doc_qa", asked_meanwhile)

    assert _regenerate(client, conv_id, answer.id).status_code == 409
    assert [m.id for m in _assistants(container, conv_id)] == [answer.id]


def test_regenerate_refuses_an_answer_with_unknown_settings(container: AppContainer) -> None:
    client, _headers, conv_id = _start(container)
    for message_id, role in (("q", "user"), ("a", "assistant")):
        container.conversations.add_message(
            conv_id,
            "u1",
            MessageRecord(id=message_id, conversation_id=conv_id, role=role, content="x"),
        )
    assert _regenerate(client, conv_id, "a").status_code == 409


def test_selecting_no_collections_searches_nothing(container: AppContainer) -> None:
    client, headers, conv_id = _start(container)
    stream = _ask(client, conv_id, headers, scope={"collections": []})
    assert '"collection_ids": []' in stream
    assert "event: refusal" in stream


def test_replay_of_a_stopped_turn_does_not_return_the_one_before(
    container: AppContainer,
) -> None:
    client, headers, conv_id = _start(container)
    _ask(client, conv_id, headers)
    for message_id, role, status in (("q2", "user", "final"), ("a2", "assistant", "interrupted")):
        container.conversations.add_message(
            conv_id,
            "u1",
            MessageRecord(
                id=message_id,
                conversation_id=conv_id,
                role=role,
                content="x",
                status=status,
            ),
        )
    container.event_log = InMemoryEventLog()  # the stream is gone, as after a restart
    stream = _ask(client, conv_id, {**headers, "Last-Event-ID": "gone"})
    assert "event: final" not in stream
    assert "event: interrupted" in stream
    assert '"message_id": "a2"' in stream


def test_history_summary_skips_stopped_and_superseded_answers() -> None:
    def message(role: str, content: str, status: str = "final") -> MessageRecord:
        return MessageRecord(
            id=content, conversation_id="c", role=role, content=content, status=status
        )

    summary = conversations_route._history_summary(
        [
            message("user", "q1"),
            message("assistant", "old"),
            message("assistant", "new"),
            message("user", "q2"),
            message("assistant", "stopped", "interrupted"),
        ]
    )
    assert summary == "user: q1\nassistant: new\nuser: q2"


def test_stop_on_a_chat_deleted_meanwhile_is_not_found(container: AppContainer) -> None:
    client, headers, conv_id = _start(container)
    marker = MessageRecord(id="m1", conversation_id=conv_id, role="assistant", content="x")
    container.generations.start("m1", conv_id, "u1", marker)
    container.conversations.delete(conv_id, "u1")
    url = f"/api/v1/conversations/{conv_id}/messages/m1/stop"
    assert client.post(url, headers=headers).status_code == 404
