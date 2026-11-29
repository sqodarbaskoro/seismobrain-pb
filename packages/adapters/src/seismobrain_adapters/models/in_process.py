"""
File: in_process.py
Description: In-process CPU ModelGateway for Starter tier (T0c.8 / T0c.9)
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-09-16
Modified: 2026-11-29
Version: 0.3.0
Copyright: © 2026 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

from seismobrain_core.ports import ModelGatewayKind
from seismobrain_models.backends import DeterministicBackend, ModelBackend, order_by_scores
from seismobrain_models.runtime import verify_claim


class InProcessModelGateway:
    """Starter ModelGateway running CPU models in-process.

    Without `backend` it uses the deterministic stand-ins (offline tests, smoke
    runs). The Starter app passes its shared fastembed backend so embeddings and
    reranking are real; claim verification stays lexical either way."""

    def __init__(self, *, embed_dim: int = 32, backend: ModelBackend | None = None) -> None:
        self._embed_dim = embed_dim
        self._backend: ModelBackend = backend or DeterministicBackend(dim=embed_dim)

    @property
    def kind(self) -> ModelGatewayKind:
        return ModelGatewayKind.IN_PROCESS

    def embed(self, texts: list[str], *, model_id: str) -> list[list[float]]:
        _ = model_id
        return self._backend.embed_passages(texts)

    def rerank(
        self, query: str, documents: list[str], *, model_id: str
    ) -> list[int]:
        _ = model_id
        return order_by_scores(self._backend.rerank_scores(query, documents))

    def rerank_scores(self, query: str, documents: list[str]) -> list[float]:
        return self._backend.rerank_scores(query, documents)

    def verify(self, claim: str, evidence: str, *, model_id: str) -> str:
        _ = model_id
        return verify_claim(claim, evidence)
