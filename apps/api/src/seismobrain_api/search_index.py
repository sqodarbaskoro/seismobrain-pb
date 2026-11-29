"""
File: search_index.py
Description: Starter hybrid search index (BM25 + dense, RRF-fused) with ACL scoping (FR-RET-11)
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-09-16
Modified: 2026-11-29
Version: 0.6.0
Copyright: © 2026 Sri Yanto Qodarbaskoro

Two retrieval arms over the same ACL-scoped chunk set:

* BM25 with IDF over the scoped corpus (exact terms, identifiers, part numbers).
* Dense cosine similarity, when the embedder produces meaningful vectors
  (`supports_dense`). Vectors are tagged with the embedder's name; a chunk embedded
  by a different model is simply not in the dense arm until it is re-ingested.

Results are fused with weighted reciprocal rank fusion. Scoping happens before
either arm scores anything, so neither arm can surface an out-of-scope chunk.

With `db_path`, chunks and vectors persist to SQLite. Another process (the Team
worker) may write; a generation counter tells readers when to reload, instead of
re-reading and re-parsing the whole table on every query.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import sqlite3
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

from seismobrain_core.fusion import weighted_rrf
from seismobrain_core.sparse_bm25_text import Bm25Params, bm25_tf, tokenize_bm25_text

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_-]{1,}", re.IGNORECASE)
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "is",
        "are",
        "was",
        "were",
        "be",
        "my",
        "our",
        "your",
        "what",
        "whats",
        "which",
        "who",
        "how",
        "when",
        "where",
        "why",
        "does",
        "do",
        "did",
        "can",
        "could",
        "would",
        "should",
        "about",
        "with",
        "from",
        "into",
        "this",
        "that",
        "these",
        "those",
        "me",
        "we",
        "you",
        "it",
        "its",
        "please",
        "tell",
        "show",
        "give",
        "list",
        "document",
        "documents",
        "doc",
        "docs",
        "file",
        "files",
    }
)

# Candidates each arm contributes to fusion. The chat path reranks a pool drawn
# from the fused list, so the arms only need to be deep enough to feed it.
ARM_DEPTH = 100
ARM_WEIGHTS = {"bm25": 1.0, "dense": 1.0}


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(text.casefold()) if len(t) > 2 and t not in _STOPWORDS]


class Embedder(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def supports_dense(self) -> bool: ...

    def embed_passages(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


@dataclass(frozen=True, slots=True)
class IndexedHit:
    document_id: str
    version_id: str
    text: str
    collection_id: str
    score: float
    metadata: dict[str, Any] = field(default_factory=dict)


def _bm25_counts(hit: IndexedHit) -> Counter[str]:
    return Counter(
        tokenize_bm25_text(f"{hit.text} {hit.document_id} {hit.metadata.get('title', '')}")
    )


@dataclass
class InMemorySearchIndex:
    """Chunks indexed for retrieval. Optionally write-through persists to SQLite via
    `db_path` — otherwise every chunk is lost on a Starter restart (T7.29), since
    ingest never writes them anywhere else."""

    hits: list[IndexedHit] = field(default_factory=list)
    db_path: Path | None = None
    embedder: Embedder | None = None
    _vectors: list[tuple[str, NDArray[np.float32]] | None] = field(
        default_factory=list, init=False, repr=False
    )
    _rowids: list[int | None] = field(default_factory=list, init=False, repr=False)
    _counts: list[Counter[str]] | None = field(default=None, init=False, repr=False)
    _matrix: NDArray[np.float32] | None = field(default=None, init=False, repr=False)
    _matrix_model: str | None = field(default=None, init=False, repr=False)
    _matrix_rows: NDArray[np.bool_] | None = field(default=None, init=False, repr=False)
    _generation: int = field(default=-1, init=False, repr=False)
    _query_cache: dict[tuple[str, str], NDArray[np.float32]] = field(
        default_factory=dict, init=False, repr=False
    )
    _cache_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)

    def __post_init__(self) -> None:
        self._vectors = [None] * len(self.hits)
        self._rowids = [None] * len(self.hits)
        if self.db_path is None:
            return
        with self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS hits "
                "(rowid INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)"
            )
            columns = {row[1] for row in conn.execute("PRAGMA table_info(hits)")}
            if "vec" not in columns:
                conn.execute("ALTER TABLE hits ADD COLUMN vec BLOB")
            if "vec_model" not in columns:
                conn.execute("ALTER TABLE hits ADD COLUMN vec_model TEXT")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL)"
            )
            conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('generation', 0)")
            conn.commit()
        self._reload_if_changed()

    # --- persistence -------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        assert self.db_path is not None
        return sqlite3.connect(self.db_path)

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """One write transaction that also bumps the shared generation counter.

        The counter is read and bumped under BEGIN IMMEDIATE, so no other process can
        commit in between. If it was not at the value this instance last loaded,
        another process wrote since, so the in-memory copy is marked stale (reloaded
        on the next read) instead of silently skipping that process's changes."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT value FROM meta WHERE key = 'generation'").fetchone()
            before = int(row[0]) if row else 0
            yield conn
            conn.execute("UPDATE meta SET value = value + 1 WHERE key = 'generation'")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        self._generation = before + 1 if before == self._generation else -1

    def _reload_if_changed(self) -> None:
        if self.db_path is None:
            return
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'generation'").fetchone()
            generation = int(row[0]) if row else 0
            if generation == self._generation:
                return
            hits: list[IndexedHit] = []
            rowids: list[int | None] = []
            vectors: list[tuple[str, NDArray[np.float32]] | None] = []
            for rowid, data, vec, vec_model in conn.execute(
                "SELECT rowid, data, vec, vec_model FROM hits ORDER BY rowid"
            ):
                hits.append(IndexedHit(**json.loads(data)))
                rowids.append(int(rowid))
                vectors.append(
                    (vec_model, np.frombuffer(vec, dtype=np.float32))
                    if vec is not None and vec_model
                    else None
                )
        self.hits, self._vectors, self._rowids = hits, vectors, rowids
        self._generation = generation
        self._invalidate()

    def _invalidate(self) -> None:
        self._counts = None
        self._matrix = None
        self._matrix_model = None
        self._matrix_rows = None

    def _embed(self, hits: list[IndexedHit]) -> list[tuple[str, NDArray[np.float32]] | None]:
        embedder = self.embedder
        if embedder is None or not hits or not embedder.supports_dense:
            return [None] * len(hits)
        model = embedder.name
        vectors = embedder.embed_passages([hit.text for hit in hits])
        return [(model, np.asarray(v, dtype=np.float32)) for v in vectors]

    @staticmethod
    def _row(hit: IndexedHit, vec: tuple[str, NDArray[np.float32]] | None) -> tuple[Any, ...]:
        return (
            json.dumps(dataclasses.asdict(hit)),
            vec[1].tobytes() if vec is not None else None,
            vec[0] if vec is not None else None,
        )

    # --- writes ------------------------------------------------------------------------

    def add(self, hit: IndexedHit) -> None:
        (vec,) = self._embed([hit])
        with self._lock:
            self._reload_if_changed()
            rowid: int | None = None
            if self.db_path is not None:
                with self._write() as conn:
                    rowid = conn.execute(
                        "INSERT INTO hits (data, vec, vec_model) VALUES (?, ?, ?)",
                        self._row(hit, vec),
                    ).lastrowid
            self.hits.append(hit)
            self._vectors.append(vec)
            self._rowids.append(rowid)
            self._invalidate()

    def replace_document(self, document_id: str, hits: list[IndexedHit]) -> None:
        """Publish one document atomically; replaying a job never appends duplicates."""
        if any(hit.document_id != document_id for hit in hits):
            raise ValueError("Replacement chunks must belong to the document")
        # Embed outside the lock: it is the slow part and touches no shared state.
        vectors = self._embed(hits)
        with self._lock:
            self._reload_if_changed()
            new_rowids: list[int | None] = [None] * len(hits)
            if self.db_path is not None:
                with self._write() as conn:
                    conn.execute(
                        "DELETE FROM hits WHERE json_extract(data, '$.document_id') = ?",
                        (document_id,),
                    )
                    new_rowids = [
                        conn.execute(
                            "INSERT INTO hits (data, vec, vec_model) VALUES (?, ?, ?)",
                            self._row(hit, vec),
                        ).lastrowid
                        for hit, vec in zip(hits, vectors, strict=True)
                    ]
            kept = [
                entry
                for entry in zip(self.hits, self._vectors, self._rowids, strict=True)
                if entry[0].document_id != document_id
            ]
            self.hits = [hit for hit, _, _ in kept] + hits
            self._vectors = [vec for _, vec, _ in kept] + vectors
            self._rowids = [rowid for _, _, rowid in kept] + new_rowids
            self._invalidate()

    def backfill_vectors(self, *, batch_size: int = 64) -> int:
        """Embed chunks that have no vector from the current embedder: documents
        indexed before dense retrieval existed, while models were unavailable, or by
        a different embedding model. Returns how many chunks were embedded."""
        embedder = self.embedder
        if embedder is None or not embedder.supports_dense:
            return 0
        model = embedder.name
        with self._lock:
            self._reload_if_changed()
            targets = [
                (i, hit)
                for i, (hit, vec) in enumerate(zip(self.hits, self._vectors, strict=True))
                if vec is None or vec[0] != model
            ]
        done = 0
        for start in range(0, len(targets), batch_size):
            batch = targets[start : start + batch_size]
            vectors = embedder.embed_passages([hit.text for _, hit in batch])
            with self._lock:
                updates: list[tuple[bytes, str, int]] = []
                for (i, hit), raw in zip(batch, vectors, strict=True):
                    # Skip rows replaced or reloaded while this batch was embedding.
                    if i >= len(self.hits) or self.hits[i] is not hit:
                        continue
                    vec = np.asarray(raw, dtype=np.float32)
                    self._vectors[i] = (model, vec)
                    rowid = self._rowids[i]
                    if rowid is not None:
                        updates.append((vec.tobytes(), model, rowid))
                    done += 1
                if updates and self.db_path is not None:
                    with self._write() as conn:
                        conn.executemany(
                            "UPDATE hits SET vec = ?, vec_model = ? WHERE rowid = ?", updates
                        )
                self._matrix = None
                self._matrix_model = None
                self._matrix_rows = None
        return done

    def update_document_collection(self, document_id: str, collection_id: str) -> None:
        """Re-scope a moved document's chunks so retrieval ACL filtering follows the
        move (T7.30) — otherwise chunks stay attributed to the collection they were
        moved out of forever, since `add()` is the only other way hits change."""
        with self._lock:
            self._reload_if_changed()
            for i, hit in enumerate(self.hits):
                if hit.document_id == document_id and hit.collection_id != collection_id:
                    self.hits[i] = dataclasses.replace(hit, collection_id=collection_id)
            if self.db_path is None:
                return
            # Always update the table: another process may have written chunks of
            # this document that the in-memory copy has not loaded yet.
            with self._write() as conn:
                conn.execute(
                    "UPDATE hits SET data = json_set(data, '$.collection_id', ?) "
                    "WHERE json_extract(data, '$.document_id') = ? "
                    "AND json_extract(data, '$.collection_id') != ?",
                    (collection_id, document_id, collection_id),
                )

    # --- reads -------------------------------------------------------------------------

    def documents_not_matching(self, key: str, value: object) -> set[str]:
        """Documents with at least one chunk whose metadata[key] != value."""
        with self._lock:
            self._reload_if_changed()
            return {h.document_id for h in self.hits if h.metadata.get(key) != value}

    def _bm25_counts(self) -> list[Counter[str]]:
        if self._counts is None:
            self._counts = [_bm25_counts(hit) for hit in self.hits]
        return self._counts

    def _dense_matrix(
        self, model: str
    ) -> tuple[NDArray[np.float32], NDArray[np.bool_]] | None:
        """All vectors from `model` stacked once (rows without one are zero and masked
        out), so a query is one matrix-vector product instead of a per-query copy."""
        if self._matrix is None or self._matrix_model != model:
            dim = next(
                (len(v[1]) for v in self._vectors if v is not None and v[0] == model), 0
            )
            if dim == 0:
                return None
            matrix = np.zeros((len(self.hits), dim), dtype=np.float32)
            rows = np.zeros(len(self.hits), dtype=bool)
            for i, vec in enumerate(self._vectors):
                if vec is not None and vec[0] == model and len(vec[1]) == dim:
                    matrix[i] = vec[1]
                    rows[i] = True
            self._matrix, self._matrix_rows, self._matrix_model = matrix, rows, model
        assert self._matrix is not None and self._matrix_rows is not None
        return self._matrix, self._matrix_rows

    def _bm25_arm(self, text: str, scoped: list[int]) -> list[tuple[int, float]]:
        query_terms = set(tokenize_bm25_text(text))
        if not query_terms:
            return []
        counts = self._bm25_counts()
        params = Bm25Params()
        # IDF over the scoped corpus: without it, a term repeated in every chunk's
        # contextual header (e.g. a word from the document title) scores the same
        # as a rare, genuinely discriminative term — flattening exactly the signal
        # the contextual header is meant to add. Standard BM25 IDF, clamped at 0
        # so a term appearing in most of the corpus never scores negative.
        doc_count = len(scoped)
        idf: dict[str, float] = {}
        for term in query_terms:
            doc_freq = sum(1 for i in scoped if term in counts[i])
            idf[term] = max(
                0.0, math.log(1.0 + (doc_count - doc_freq + 0.5) / (doc_freq + 0.5))
            )
        scored: list[tuple[int, float]] = []
        for i in scoped:
            hit_counts = counts[i]
            # Token-set match, not `token in hay.casefold()`: a raw substring
            # check matches "log" inside "catalog" or "pump" inside "pumpjack",
            # letting unrelated documents into the ranked results.
            if not (query_terms & hit_counts.keys()):
                continue
            doc_len = sum(hit_counts.values())
            score = sum(
                idf[term] * bm25_tf(tf=hit_counts[term], doc_len=doc_len, params=params)
                for term in query_terms
                if term in hit_counts
            )
            scored.append((i, score))
        scored.sort(key=lambda pair: (pair[1], self.hits[pair[0]].score), reverse=True)
        return scored

    def _prepare_query(self, text: str) -> tuple[str, NDArray[np.float32]] | None:
        """(model name, query vector) for the dense arm, computed WITHOUT the index lock:
        embedding can wait on a model load, and holding the lock meanwhile would stall
        every search, chat and ingest. None when there is no usable dense arm right now
        (no embedder, fallback backend, or models still loading — then retrieval is
        keyword-only instead of waiting)."""
        embedder = self.embedder
        if embedder is None or not text.strip():
            return None
        ready_nowait = getattr(embedder, "ready_nowait", None)
        if callable(ready_nowait) and not ready_nowait():
            return None
        if not embedder.supports_dense:
            return None
        name = embedder.name
        key = (name, text)
        with self._cache_lock:
            vector = self._query_cache.get(key)
        if vector is None:
            # Cached briefly: chat embeds the same question for the dense arm and
            # again for the answerability gate.
            vector = np.asarray(embedder.embed_query(text), dtype=np.float32)
            with self._cache_lock:
                if len(self._query_cache) >= 64:
                    self._query_cache.pop(next(iter(self._query_cache)))
                self._query_cache[key] = vector
        return name, vector

    def _dense_arm(
        self, prepared: tuple[str, NDArray[np.float32]] | None, scoped: list[int]
    ) -> list[tuple[int, float]]:
        if prepared is None:
            return []
        model, query = prepared
        stacked = self._dense_matrix(model)
        if stacked is None:
            return []
        matrix, rows = stacked
        if query.shape[0] != matrix.shape[1]:
            return []
        candidates = np.asarray([i for i in scoped if rows[i]], dtype=np.int64)
        if candidates.size == 0:
            return []
        scores = matrix[candidates] @ query
        depth = min(ARM_DEPTH, candidates.size)
        top = np.argpartition(-scores, depth - 1)[:depth]
        top = top[np.argsort(-scores[top], kind="stable")]
        return [(int(candidates[j]), float(scores[j])) for j in top]

    def top_dense_similarity(
        self, text: str, *, collection_ids: list[str] | None = None
    ) -> float | None:
        """Highest cosine similarity between the query and any in-scope chunk.

        None when it would not be trustworthy: no dense arm right now, or some
        in-scope chunk has no vector from the current model yet (backfill or re-chunk
        still running) — a chunk the arm cannot see may hold the answer, so callers
        must not refuse on this number."""
        prepared = self._prepare_query(text)
        if prepared is None:
            return None
        with self._lock:
            self._reload_if_changed()
            scoped = self._scoped(collection_ids=collection_ids, filters=None)
            if not scoped:
                return None
            stacked = self._dense_matrix(prepared[0])
            if stacked is None or not all(stacked[1][i] for i in scoped):
                return None
            dense = self._dense_arm(prepared, scoped)
            return dense[0][1] if dense else None

    def query(
        self,
        *,
        text: str,
        collection_ids: list[str] | None = None,
        filters: dict[str, Any] | None = None,
        fallback_limit: int = 20,
    ) -> list[IndexedHit]:
        prepared = self._prepare_query(text)
        with self._lock:
            self._reload_if_changed()
            scoped = self._scoped(collection_ids=collection_ids, filters=filters)
            if not scoped:
                return []
            bm25 = self._bm25_arm(text, scoped) if _tokens(text) else []
            dense = self._dense_arm(prepared, scoped)
            if dense:
                fused = weighted_rrf(
                    {
                        "bm25": [(str(i), s) for i, s in bm25[:ARM_DEPTH]],
                        "dense": [(str(i), s) for i, s in dense],
                    },
                    weights=ARM_WEIGHTS,
                )
                return [
                    dataclasses.replace(self.hits[int(c.doc_id)], score=c.score)
                    for c in fused
                ]
            if bm25:
                return [self.hits[i] for i, _ in bm25]
            # No discriminative keywords (or none matched) and no dense arm: still
            # return scoped docs so Starter chat can answer "what's in my documents?"
            # instead of an empty-scope refusal.
            ranked = sorted(scoped, key=lambda i: self.hits[i].score, reverse=True)
            return [self.hits[i] for i in ranked[:fallback_limit]]

    def _scoped(
        self,
        *,
        collection_ids: list[str] | None,
        filters: dict[str, Any] | None,
    ) -> list[int]:
        results: list[int] = []
        for i, hit in enumerate(self.hits):
            # `collection_ids=None` means "no scope filter" (internal/admin callers).
            # `collection_ids=[]` must deny everything, not fall through as if no
            # filter was requested — otherwise a caller that fails to resolve any
            # readable collection (e.g. an ACL-scoped query with zero grants) would
            # get every hit in the index instead of none.
            if collection_ids is not None and hit.collection_id not in collection_ids:
                continue
            if filters and any(hit.metadata.get(k) != v for k, v in filters.items()):
                continue
            results.append(i)
        return results
