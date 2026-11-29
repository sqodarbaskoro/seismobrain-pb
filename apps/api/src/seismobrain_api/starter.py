"""
File: starter.py
Description: Starter-tier single-process app factory and ASGI entry (T0c.6)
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

import logging
import os
import threading
from pathlib import Path

from fastapi import FastAPI

from seismobrain_adapters.authz.deny import DenyAllAuthorizationGuard
from seismobrain_adapters.event_log.in_memory import InMemoryEventLog
from seismobrain_adapters.evidence.inline import InlineEvidenceSnapshotStore
from seismobrain_adapters.metadata.sqlite import SqliteMetadataStore
from seismobrain_adapters.object_store.filesystem import FilesystemObjectStore
from seismobrain_adapters.queue.in_process import InProcessJobQueue
from seismobrain_adapters.rate_limit.in_memory import InMemoryRateLimiter
from seismobrain_api.app import create_app
from seismobrain_api.auth.sqlite_api_tokens import SqliteApiTokenStore
from seismobrain_api.auth.sqlite_users import SqliteUserStore
from seismobrain_api.catalog_hydrate import hydrate_collection_access
from seismobrain_api.collection_access import InMemoryCollectionAccessStore
from seismobrain_api.config import load_settings
from seismobrain_api.container import AppContainer
from seismobrain_api.search_index import InMemorySearchIndex
from seismobrain_api.spa import default_spa_dist, mount_spa
from seismobrain_api.sqlite_admin_catalog import SqliteAdminCatalog
from seismobrain_api.sqlite_conversations import SqliteConversationStore
from seismobrain_api.starter_bind import warn_if_starter_exposed
from seismobrain_api.starter_ingest import (
    enqueue_stale_reindex,
    register_starter_ingest,
    start_ingest_worker,
)
from seismobrain_models.backends import ModelBackend, ResilientBackend
from seismobrain_models.config import ModelsSettings, build_backend


def _wire_model_warm_up(backend: ModelBackend, index: InMemorySearchIndex) -> None:
    """Load (on first run: download) the models in the background at startup, and
    embed any chunk still lacking a vector whenever they become available — chunks
    indexed before dense retrieval existed, or while the models could not load."""
    log = logging.getLogger(__name__)

    def backfill() -> None:
        embedded = index.backfill_vectors()
        if embedded:
            log.info("Embedded %d previously indexed chunks for dense retrieval", embedded)

    if isinstance(backend, ResilientBackend):
        backend.on_ready.append(backfill)
        # Requests arriving during the first load wait for it; if it fails,
        # retrieval is BM25-only and the load is retried in the background.
        threading.Thread(target=backend.warm_up, name="model-warmup", daemon=True).start()


def build_starter_app(
    data_dir: Path | None = None, spa_dir: Path | None = None
) -> FastAPI:
    """Wire Starter adapters and return a FastAPI app bound for loopback use."""
    settings = load_settings()
    warn_if_starter_exposed(settings)
    root = data_dir or Path(os.environ.get("SB_DATA_DIR", "data"))
    root.mkdir(parents=True, exist_ok=True)
    user_store = SqliteUserStore(root / "users.db")
    # fastembed models live in <data>/models (override: SB_MODELS_CACHE_DIR).
    # AIR_GAPPED never downloads; the files must be fetched beforehand with
    # `npm run models:download`.
    model_backend = build_backend(
        ModelsSettings(), data_dir=root, air_gapped=settings.air_gapped
    )
    catalog = SqliteAdminCatalog(root / "catalog.db")
    container = AppContainer(
        settings=settings,
        metadata_store=SqliteMetadataStore(root / "meta.db"),
        job_queue=InProcessJobQueue(root / "jobs"),
        object_store=FilesystemObjectStore(root / "objects"),
        event_log=InMemoryEventLog(),
        rate_limiter=InMemoryRateLimiter(),
        authorization_guard=DenyAllAuthorizationGuard(),
        user_store=user_store,
        admin_catalog=catalog,
        collection_access=InMemoryCollectionAccessStore(db_path=root / "documents.db"),
        search_index=InMemorySearchIndex(
            db_path=root / "search_index.db", embedder=model_backend
        ),
        model_backend=model_backend,
        conversations=SqliteConversationStore(root / "conversations.db"),
        evidence_snapshots=InlineEvidenceSnapshotStore(root / "evidence_snapshots.db"),
        api_tokens=SqliteApiTokenStore(root / "api_tokens.db"),
    )
    hydrate_collection_access(
        catalog=catalog,
        access=container.collection_access,
        user_store=user_store,
    )
    register_starter_ingest(container)
    _wire_model_warm_up(model_backend, container.search_index)
    enqueue_stale_reindex(container)
    start_ingest_worker(container.job_queue)
    app = create_app(container)
    mount_spa(app, spa_dir if spa_dir is not None else default_spa_dist())
    return app
