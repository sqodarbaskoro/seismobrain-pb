"""
File: test_chat_semantic_gate.py
Description: Chat answerability gate uses embedding similarity when a calibrated model serves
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

import math
import re
from pathlib import Path

import pytest

from seismobrain_adapters.authz.deny import DenyAllAuthorizationGuard
from seismobrain_adapters.event_log.in_memory import InMemoryEventLog
from seismobrain_adapters.llm.transport import RecordingTransport
from seismobrain_adapters.metadata.sqlite import SqliteMetadataStore
from seismobrain_adapters.object_store.filesystem import FilesystemObjectStore
from seismobrain_adapters.queue.in_process import InProcessJobQueue
from seismobrain_adapters.rate_limit.in_memory import InMemoryRateLimiter
from seismobrain_api.auth.users import InMemoryUserStore
from seismobrain_api.chat_doc_qa import run_conversation_doc_qa
from seismobrain_api.config import Settings
from seismobrain_api.container import AppContainer
from seismobrain_api.search_index import IndexedHit, InMemorySearchIndex
from seismobrain_core.typed_refusals import RefusalType

_CONCEPTS = {"pressure": 0, "push": 0, "hard": 0, "bar": 0, "pump": 1, "vibe": 1}


class _ConceptBackend:
    """Embeds by concept axes so a paraphrase lands near its chunk; scores rerank by
    concept overlap. Exposes a gate threshold like a calibrated real model."""

    name = "fake:concepts"
    supports_dense = True
    answerability_min_similarity = 0.5

    def _vec(self, text: str) -> list[float]:
        v = [0.0, 0.0, 0.0]
        for word in re.findall(r"[a-z]+", text.lower()):
            v[_CONCEPTS.get(word, 2)] += 1.0 if word in _CONCEPTS else 0.1
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)

    def rerank_scores(self, query: str, documents: list[str]) -> list[float]:
        q = self._vec(query)
        return [sum(a * b for a, b in zip(q, self._vec(d), strict=True)) for d in documents]


@pytest.fixture
def container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppContainer:
    monkeypatch.setenv("JWT_SECRET", "a" * 64)
    monkeypatch.setenv("MASTER_KEY", "b" * 64)
    backend = _ConceptBackend()
    built = AppContainer(
        settings=Settings(),  # type: ignore[call-arg]
        metadata_store=SqliteMetadataStore(tmp_path / "meta.db"),
        job_queue=InProcessJobQueue(tmp_path / "jobs"),
        object_store=FilesystemObjectStore(tmp_path / "objects"),
        event_log=InMemoryEventLog(),
        rate_limiter=InMemoryRateLimiter(),
        authorization_guard=DenyAllAuthorizationGuard(),
        user_store=InMemoryUserStore(),
        llm_transport=RecordingTransport(
            response={
                "choices": [{"message": {"content": "The limit is 250 bar. [E1]"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 8},
            }
        ),
        search_index=InMemorySearchIndex(embedder=backend),
        model_backend=backend,
    )
    built.admin_catalog.create_provider(
        kind="openai_compatible",
        name="test-llm",
        models=["test-model"],
        api_key="sk-test",
        master_key=built.settings.master_key,
        actor="test",
        base_url="https://llm.example/v1",
        locality="external",
    )
    built.search_index.replace_document(
        "d1",
        [
            IndexedHit(
                document_id="d1",
                version_id="d1:v1",
                text="The maximum discharge pressure of the pump is 250 bar.",
                collection_id="ops",
                score=1.0,
                metadata={"chunk_id": "d1:1", "title": "Pump_Manual"},
            )
        ],
    )
    return built


def _llm_calls(container: AppContainer) -> int:
    transport = container.llm_transport
    assert isinstance(transport, RecordingTransport)
    return len(transport.calls)


def test_paraphrase_with_no_shared_content_words_reaches_the_model(
    container: AppContainer,
) -> None:
    # "hard", "vibe", "push" never occur in the chunk: the word-overlap gate refused
    # this before; the semantic gate sees the chunk is about the same thing.
    result = run_conversation_doc_qa(
        container, question="How hard can the vibe push?", collection_ids=["ops"]
    )
    assert _llm_calls(container) == 1
    assert result.refusal is None


def test_off_topic_question_is_refused_without_calling_the_model(
    container: AppContainer,
) -> None:
    result = run_conversation_doc_qa(
        container, question="Recommend a good novel to read tonight", collection_ids=["ops"]
    )
    assert result.refusal is not None
    assert result.refusal.type is RefusalType.INSUFFICIENT_EVIDENCE
    assert _llm_calls(container) == 0
