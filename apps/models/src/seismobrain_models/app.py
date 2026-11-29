"""
File: app.py
Description: FastAPI models service exposing embed/sparse/rerank/verify (T0c.9)
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-09-16
Modified: 2026-11-29
Version: 0.2.0
Copyright: © 2026 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel, Field

from seismobrain_models.backends import DeterministicBackend, ModelBackend, order_by_scores
from seismobrain_models.config import ModelsSettings, build_backend
from seismobrain_models.runtime import sparse_encode, verify_claim

# Model ids of the original deterministic stand-ins; requests naming them keep
# getting the deterministic behaviour regardless of the configured backend.
_DETERMINISTIC_IDS = frozenset({"cpu-hash", "cpu-rerank"})


class EmbedRequest(BaseModel):
    texts: list[str] = Field(min_length=1)
    model_id: str = "default"
    # Retrieval models embed questions and passages differently.
    kind: Literal["passage", "query"] = "passage"


class SparseRequest(BaseModel):
    texts: list[str] = Field(min_length=1)
    model_id: str = "cpu-sparse"


class RerankRequest(BaseModel):
    query: str
    documents: list[str] = Field(min_length=1)
    model_id: str = "default"


class VerifyRequest(BaseModel):
    claim: str
    evidence: str
    model_id: str = "cpu-verify"


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def create_models_app(
    settings: ModelsSettings | None = None, *, backend: ModelBackend | None = None
) -> FastAPI:
    cfg = settings or ModelsSettings()
    # Same inputs as the Starter app: AIR_GAPPED forbids downloads, and model files
    # live under <SB_DATA_DIR>/models unless SB_MODELS_CACHE_DIR says otherwise.
    model_backend = backend or build_backend(
        cfg,
        data_dir=Path(os.environ.get("SB_DATA_DIR", "data")),
        air_gapped=_env_flag("AIR_GAPPED"),
    )
    deterministic = DeterministicBackend(dim=cfg.embed_dim)
    app = FastAPI(title="SeismoBrain Models", version="0.0.0")
    app.state.settings = cfg
    app.state.backend = model_backend

    def pick(model_id: str) -> ModelBackend:
        return deterministic if model_id in _DETERMINISTIC_IDS else model_backend

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "device": cfg.device}

    @app.post("/v1/embed")
    def embed(body: EmbedRequest) -> dict[str, object]:
        chosen = pick(body.model_id)
        if body.kind == "query":
            vectors = [chosen.embed_query(text) for text in body.texts]
        else:
            vectors = chosen.embed_passages(body.texts)
        return {"vectors": vectors, "model": chosen.name}

    @app.post("/v1/sparse")
    def sparse(body: SparseRequest) -> dict[str, object]:
        _ = body.model_id
        return {"vectors": sparse_encode(body.texts)}

    @app.post("/v1/rerank")
    def rerank_route(body: RerankRequest) -> dict[str, object]:
        scores = pick(body.model_id).rerank_scores(body.query, body.documents)
        return {"indices": order_by_scores(scores), "scores": scores}

    @app.post("/v1/verify")
    def verify_route(body: VerifyRequest) -> dict[str, object]:
        _ = body.model_id
        return {"label": verify_claim(body.claim, body.evidence)}

    return app
