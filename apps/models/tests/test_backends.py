"""
File: test_backends.py
Description: Model backend selection and degrade-to-deterministic behaviour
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

import os
import threading
from collections.abc import Sequence
from pathlib import Path

import pytest

from seismobrain_models import backends
from seismobrain_models.backends import (
    DeterministicBackend,
    FastEmbedBackend,
    ResilientBackend,
    order_by_scores,
)
from seismobrain_models.config import ModelsSettings, build_backend


class _FlakyPrimary(FastEmbedBackend):
    def __init__(self, failures: int) -> None:
        super().__init__(embed_model="fake/embed", rerank_model="fake/rerank")
        self.failures = failures
        self.loads = 0

    def warm_up(self) -> None:
        self.loads += 1
        if self.failures:
            self.failures -= 1
            raise ValueError("Could not load model fake/embed from any source.")

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return [[1.0, 0.0] for _ in texts]

    def rerank_scores(self, query: str, documents: Sequence[str]) -> list[float]:
        return [float(len(d)) for d in documents]


def test_deterministic_backend_never_claims_semantic_vectors() -> None:
    backend = DeterministicBackend(dim=8)
    assert not backend.supports_dense
    assert len(backend.embed_query("x")) == 8
    assert order_by_scores(backend.rerank_scores("alpha", ["zzz", "alpha well", "b"]))[0] == 1


def test_resilient_backend_degrades_then_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: now[0])
    primary = _FlakyPrimary(failures=1)
    backend = ResilientBackend(primary=primary, retry_seconds=60)

    assert not backend.supports_dense
    assert backend.status()["dense"] is False
    assert "Could not load" in str(backend.status()["error"])
    # Within the retry window the load is not attempted again on every call.
    backend.rerank_scores("q", ["a"])
    assert primary.loads == 1

    now[0] = 61
    # The retry runs in the background; this call is served by the fallback.
    assert not backend.supports_dense
    for _ in range(100):
        if backend.status()["dense"]:
            break
        threading.Event().wait(0.01)
    assert backend.supports_dense
    assert backend.name == "fastembed:fake/embed"
    assert backend.rerank_scores("q", ["a", "bbb"]) == [1.0, 3.0]
    assert backend.status() == {
        "backend": "fastembed:fake/embed",
        "dense": True,
        "embed_model": "fake/embed",
        "rerank_model": "fake/rerank",
        "error": None,
    }


def test_build_backend_honours_settings(tmp_path: Path) -> None:
    deterministic = build_backend(ModelsSettings(backend="deterministic", embed_dim=16))
    assert isinstance(deterministic, DeterministicBackend)

    built = build_backend(ModelsSettings(), data_dir=tmp_path, air_gapped=True)
    assert isinstance(built, ResilientBackend)
    assert built.primary.cache_dir == tmp_path / "models"
    assert built.primary.offline is True
    assert built.primary._kwargs()["local_files_only"] is True  # noqa: SLF001


@pytest.mark.skipif(
    not os.environ.get("SB_FASTEMBED_TEST_CACHE"),
    reason="set SB_FASTEMBED_TEST_CACHE to a directory with downloaded fastembed models",
)
def test_real_fastembed_models_rank_relevant_passage_first() -> None:
    cache = Path(os.environ["SB_FASTEMBED_TEST_CACHE"])
    backend = FastEmbedBackend(cache_dir=cache, offline=True)
    docs = ["The sky is blue today.", "Maximum discharge pressure is 250 bar."]
    query = "what is the pump pressure limit?"

    vectors = backend.embed_passages(docs)
    q = backend.embed_query(query)
    similarity = [sum(a * b for a, b in zip(q, v, strict=True)) for v in vectors]
    assert similarity[1] > similarity[0]
    assert order_by_scores(backend.rerank_scores(query, docs))[0] == 1
    assert backends.DEFAULT_EMBED_MODEL in backend.name


def test_on_ready_callbacks_run_without_the_backend_lock() -> None:
    backend = ResilientBackend(primary=_FlakyPrimary(failures=0))
    seen: list[bool] = []
    # A callback that needs the lock (as a search-index backfill indirectly can)
    # must not deadlock.
    backend.on_ready.append(lambda: seen.append(backend._lock.acquire(timeout=1)))  # noqa: SLF001
    backend.warm_up()
    assert seen == [True]
    backend._lock.release()  # noqa: SLF001


def test_gate_threshold_is_known_for_default_model_and_only_while_serving() -> None:
    assert FastEmbedBackend().answerability_min_similarity == backends.GATE_MIN_SIMILARITY[
        backends.DEFAULT_EMBED_MODEL
    ]
    assert FastEmbedBackend(embed_model="other/model").answerability_min_similarity is None
    assert (
        FastEmbedBackend(embed_model="other/model", gate_min_similarity=0.7)
        .answerability_min_similarity
        == 0.7
    )

    failing = ResilientBackend(primary=_FlakyPrimary(failures=1), retry_seconds=3600)
    failing.warm_up()
    # The fallback's hash vectors carry no meaning: no semantic gate while it serves.
    assert failing.answerability_min_similarity is None
    assert not hasattr(DeterministicBackend(), "answerability_min_similarity")


def test_rerank_gate_threshold_follows_the_rerank_model() -> None:
    assert FastEmbedBackend().answerability_min_rerank_score == -5.0
    assert FastEmbedBackend(rerank_model="other/xenc").answerability_min_rerank_score is None


def test_models_service_honours_air_gapped_and_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from seismobrain_models.app import create_models_app

    monkeypatch.setenv("AIR_GAPPED", "true")
    monkeypatch.setenv("SB_DATA_DIR", str(tmp_path))
    backend = create_models_app().state.backend
    assert isinstance(backend, ResilientBackend)
    assert backend.primary.offline is True
    assert backend.primary.cache_dir == tmp_path / "models"
