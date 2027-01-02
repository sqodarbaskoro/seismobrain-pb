"""
File: backends.py
Description: Embedding + reranking backends: fastembed (ONNX, CPU) with a deterministic fallback
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-11-29
Modified: 2026-11-29
Version: 0.1.0
Copyright: © 2026 Sri Yanto Qodarbaskoro

`FastEmbedBackend` runs a small bi-encoder (default BAAI/bge-small-en-v1.5, 384 dims)
and a cross-encoder reranker (default Xenova/ms-marco-MiniLM-L-6-v2) through ONNX
Runtime: no PyTorch, CPU only, about 150 MB of model files
(the entailment model in `nli.py` adds about 330 MB).

`DeterministicBackend` is the previous hash/lexical stand-in. It reports
`supports_dense = False`, so callers never index or search its hash vectors as if
they carried meaning — retrieval falls back to BM25 only.

Models load lazily on first use (or eagerly via `warm_up()` in a background thread).
If loading fails — no network on first run, air-gapped without pre-downloaded files —
`ResilientBackend` logs once and serves the deterministic fallback instead of failing
ingestion or chat.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from seismobrain_models.nli import NliChecker
from seismobrain_models.runtime import dense_embed, rerank

_log = logging.getLogger(__name__)

DEFAULT_EMBED_MODEL = "BAAI/bge-small-en-v1.5"
DEFAULT_RERANK_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"

# Minimum question-to-closest-chunk cosine similarity for the answerability gate,
# per embedding model (scales differ between models). Calibrated in
# eval/results/answerability-gate-v1.md; models without an entry fall back to the
# word-overlap gate unless SB_MODELS_GATE_MIN_SIMILARITY is set.
GATE_MIN_SIMILARITY: dict[str, float] = {
    DEFAULT_EMBED_MODEL: 0.55,
}
# Reranker score that also lets a question through the gate, per reranker model
# (raw cross-encoder logits; same calibration source).
GATE_MIN_RERANK_SCORE: dict[str, float] = {
    DEFAULT_RERANK_MODEL: -5.0,
}


class ModelBackend(Protocol):
    @property
    def name(self) -> str:
        """Identifies the embedding space; vectors from different names never mix."""

    @property
    def supports_dense(self) -> bool:
        """True when embeddings carry semantic meaning and may be indexed."""

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...

    def rerank_scores(self, query: str, documents: Sequence[str]) -> list[float]:
        """Higher is more relevant; one score per document, input order."""


def _normalize(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [float(v) / norm for v in vector]


@dataclass
class DeterministicBackend:
    """Hash embeddings + whole-query lexical rerank. Offline, instant, no meaning."""

    dim: int = 32

    @property
    def name(self) -> str:
        return f"deterministic-hash-{self.dim}"

    @property
    def supports_dense(self) -> bool:
        return False

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return dense_embed(list(texts), dim=self.dim)

    def embed_query(self, text: str) -> list[float]:
        return dense_embed([text], dim=self.dim)[0]

    def rerank_scores(self, query: str, documents: Sequence[str]) -> list[float]:
        order = rerank(query, list(documents))
        scores = [0.0] * len(order)
        for rank, index in enumerate(order):
            scores[index] = float(len(order) - rank)
        return scores


@dataclass
class FastEmbedBackend:
    embed_model: str = DEFAULT_EMBED_MODEL
    rerank_model: str = DEFAULT_RERANK_MODEL
    cache_dir: Path | None = None
    threads: int | None = None
    # Air-gapped: never reach the network; model files must already be in cache_dir.
    offline: bool = False
    batch_size: int = 32
    gate_min_similarity: float | None = None
    gate_min_rerank_score: float | None = None
    _embedder: Any = field(default=None, init=False, repr=False)
    _reranker: Any = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    @property
    def name(self) -> str:
        return f"fastembed:{self.embed_model}"

    @property
    def supports_dense(self) -> bool:
        return True

    @property
    def answerability_min_similarity(self) -> float | None:
        if self.gate_min_similarity is not None:
            return self.gate_min_similarity
        return GATE_MIN_SIMILARITY.get(self.embed_model)

    @property
    def answerability_min_rerank_score(self) -> float | None:
        if self.gate_min_rerank_score is not None:
            return self.gate_min_rerank_score
        return GATE_MIN_RERANK_SCORE.get(self.rerank_model)

    def _kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"threads": self.threads}
        if self.cache_dir is not None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            kwargs["cache_dir"] = str(self.cache_dir)
        if self.offline:
            kwargs["local_files_only"] = True
        return kwargs

    def _get_embedder(self) -> Any:
        with self._lock:
            if self._embedder is None:
                from fastembed import TextEmbedding

                self._embedder = TextEmbedding(self.embed_model, **self._kwargs())
            return self._embedder

    def _get_reranker(self) -> Any:
        with self._lock:
            if self._reranker is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                self._reranker = TextCrossEncoder(self.rerank_model, **self._kwargs())
            return self._reranker

    def warm_up(self) -> None:
        self._get_embedder()
        self._get_reranker()

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._get_embedder().passage_embed(list(texts), batch_size=self.batch_size)
        return [_normalize(v.tolist()) for v in vectors]

    def embed_query(self, text: str) -> list[float]:
        (vector,) = list(self._get_embedder().query_embed(text))
        return _normalize(vector.tolist())

    def rerank_scores(self, query: str, documents: Sequence[str]) -> list[float]:
        if not documents:
            return []
        scores = self._get_reranker().rerank(
            query, list(documents), batch_size=self.batch_size
        )
        return [float(s) for s in scores]


@dataclass
class ResilientBackend:
    """Serves `primary` once it loads; serves `fallback` while it cannot.

    A failed load is retried in the background at most every `retry_seconds`, so a
    first start without network degrades to BM25-only retrieval instead of failing,
    and recovers on its own once the model files become available.
    """

    primary: FastEmbedBackend
    fallback: DeterministicBackend = field(default_factory=DeterministicBackend)
    retry_seconds: float = 300.0
    # Loads on its own: without it retrieval still works.
    nli: NliChecker | None = None
    _ready: bool = field(default=False, init=False)
    _failed_at: float | None = field(default=None, init=False)
    _error: str | None = field(default=None, init=False)
    _retrying: bool = field(default=False, init=False)
    # Called once, after the primary models load (e.g. backfill vectors for chunks
    # indexed while the fallback was serving).
    on_ready: list[Callable[[], object]] = field(default_factory=list, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def _load(self) -> bool:
        import time

        try:
            self.primary.warm_up()
        except Exception as exc:  # noqa: BLE001 — any load failure degrades
            self._failed_at = time.monotonic()
            self._error = f"{type(exc).__name__}: {exc}"
            _log.warning(
                "Embedding/reranker models unavailable (%s); using BM25-only "
                "retrieval and lexical rerank until they load.",
                self._error,
            )
            return False
        self._ready = True
        self._error = None
        _log.info("Loaded %s and %s", self.primary.embed_model, self.primary.rerank_model)
        return True

    def _run_on_ready(self) -> None:
        # Never called with self._lock held: callbacks take other locks (the search
        # index), and a query holding the index lock may be waiting on this one.
        for callback in self.on_ready:
            try:
                callback()
            except Exception:
                _log.exception("on_ready callback failed")

    def _load_once(self, *, first_only: bool = False) -> None:
        with self._lock:
            loaded = (
                not self._ready
                and not (first_only and self._failed_at is not None)
                and self._load()
            )
        if loaded:
            self._run_on_ready()

    def _retry_in_background(self) -> None:
        try:
            self._load_once()
        finally:
            self._retrying = False

    def _active(self) -> ModelBackend:
        if self._ready:
            return self.primary
        import time

        if self._failed_at is None:
            # First load: callers wait for it, so documents ingested during
            # startup get vectors instead of silently missing the dense arm.
            self._load_once(first_only=True)
            return self.primary if self._ready else self.fallback
        # After a failure, retry off the request path: an unreachable model hub can
        # take tens of seconds to give up, and no request should wait for that.
        if time.monotonic() - self._failed_at >= self.retry_seconds:
            self._start_background_load()
        return self.fallback

    def _start_background_load(self) -> None:
        # A held lock means a load is already running (warm-up or a first-load
        # caller); a set flag means a background load is already queued.
        if self._retrying or self._lock.locked():
            return
        self._retrying = True
        threading.Thread(
            target=self._retry_in_background, name="model-retry", daemon=True
        ).start()

    def ready_nowait(self) -> bool:
        """True when the primary models are serving, without ever waiting for a load.

        Callers on a request path (search, chat) use this so a first-run download or a
        hub timeout never blocks them: while loading they serve keyword-only results.
        If no load is in progress and one is due, it is started in the background."""
        if self._ready:
            return True
        import time

        if self._failed_at is None or time.monotonic() - self._failed_at >= self.retry_seconds:
            self._start_background_load()
        return False

    @property
    def answerability_min_similarity(self) -> float | None:
        """Only while the primary models serve: fallback vectors carry no meaning."""
        return self.primary.answerability_min_similarity if self._ready else None

    @property
    def answerability_min_rerank_score(self) -> float | None:
        return self.primary.answerability_min_rerank_score if self._ready else None

    def warm_up(self) -> None:
        """Load now (blocking); after an earlier failure, try again immediately."""
        self._load_once()
        if self.nli is not None:
            self.nli.load()

    def contradicts(self, claim: str, evidence: str) -> bool | None:
        return None if self.nli is None else self.nli.contradicts(claim, evidence)

    def status(self) -> dict[str, object]:
        status: dict[str, object] = {
            "backend": self.primary.name if self._ready else self.fallback.name,
            "dense": self._ready,
            "embed_model": self.primary.embed_model,
            "rerank_model": self.primary.rerank_model,
            "error": self._error,
        }
        if self.nli is not None:
            status["nli"] = self.nli.ready
        return status

    @property
    def name(self) -> str:
        return self._active().name

    @property
    def supports_dense(self) -> bool:
        return self._active().supports_dense

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return self._active().embed_passages(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._active().embed_query(text)

    def rerank_scores(self, query: str, documents: Sequence[str]) -> list[float]:
        return self._active().rerank_scores(query, documents)


def order_by_scores(scores: Sequence[float]) -> list[int]:
    """Indices sorted by descending score; ties keep input order."""
    return sorted(range(len(scores)), key=lambda i: (-scores[i], i))
