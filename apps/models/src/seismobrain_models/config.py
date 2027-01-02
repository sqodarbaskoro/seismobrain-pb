"""
File: config.py
Description: Models service settings with CPU-only default (NFR-PORT-02) and backend selection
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

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from seismobrain_models.backends import (
    DEFAULT_EMBED_MODEL,
    DEFAULT_RERANK_MODEL,
    DeterministicBackend,
    FastEmbedBackend,
    ModelBackend,
    ResilientBackend,
)
from seismobrain_models.nli import DEFAULT_NLI_MODEL, NliChecker


def default_device(*, tier: str = "starter") -> Literal["cpu"]:
    _ = tier
    return "cpu"


class ModelsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SB_MODELS_", extra="ignore")

    device: Literal["cpu"] = Field(default_factory=lambda: default_device())
    allow_gpu: bool = False
    embed_dim: int = 32
    # "fastembed": real ONNX embedding + cross-encoder rerank (falls back to the
    # deterministic stand-in while models cannot load). "deterministic": hash
    # vectors + lexical rerank only — offline tests and smoke runs.
    backend: Literal["fastembed", "deterministic"] = "fastembed"
    embed_model: str = DEFAULT_EMBED_MODEL
    rerank_model: str = DEFAULT_RERANK_MODEL
    # Entailment model for claim verification; empty disables it.
    nli_model: str = DEFAULT_NLI_MODEL
    # Where model files are downloaded / looked up. Unset: <SB_DATA_DIR>/models.
    cache_dir: Path | None = None
    threads: int | None = None
    # Never download; model files must already be in cache_dir (air-gapped).
    offline: bool = False
    # Answerability gate: minimum similarity between a question and its closest
    # chunk. Unset: the calibrated value for the embedding model, if known.
    gate_min_similarity: float | None = None
    # Reranker score that also passes the gate. Unset: calibrated value, if known.
    gate_min_rerank_score: float | None = None


def build_backend(
    settings: ModelsSettings | None = None,
    *,
    data_dir: Path | None = None,
    air_gapped: bool = False,
) -> ModelBackend:
    cfg = settings or ModelsSettings()
    if cfg.backend == "deterministic":
        return DeterministicBackend(dim=cfg.embed_dim)
    cache_dir = cfg.cache_dir or ((data_dir / "models") if data_dir is not None else None)
    return ResilientBackend(
        primary=FastEmbedBackend(
            embed_model=cfg.embed_model,
            rerank_model=cfg.rerank_model,
            cache_dir=cache_dir,
            threads=cfg.threads,
            offline=cfg.offline or air_gapped,
            gate_min_similarity=cfg.gate_min_similarity,
            gate_min_rerank_score=cfg.gate_min_rerank_score,
        ),
        fallback=DeterministicBackend(dim=cfg.embed_dim),
        nli=NliChecker(
            model=cfg.nli_model,
            cache_dir=cache_dir,
            offline=cfg.offline or air_gapped,
            threads=cfg.threads,
        )
        if cfg.nli_model
        else None,
    )
