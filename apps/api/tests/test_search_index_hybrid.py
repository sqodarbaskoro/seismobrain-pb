"""
File: test_search_index_hybrid.py
Description: Hybrid BM25 + dense retrieval, ACL scoping of the dense arm, persistence, backfill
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

from seismobrain_api.search_index import IndexedHit, InMemorySearchIndex

# Concept axes: synonyms share an axis, so "maximum discharge pressure" and
# "how hard can the pump push" land close together with no word in common.
_CONCEPTS = {
    "pressure": 0, "bar": 0, "push": 0, "hard": 0,
    "pump": 1, "discharge": 1,
    "battery": 2, "charge": 2, "charging": 2, "power": 2,
    "geophone": 3, "sensor": 3, "spike": 3,
}


class ConceptEmbedder:
    def __init__(self, name: str = "fake:concepts", dense: bool = True) -> None:
        self._name = name
        self._dense = dense
        self.passage_calls = 0

    @property
    def name(self) -> str:
        return self._name

    @property
    def supports_dense(self) -> bool:
        return self._dense

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * 5
        for word in re.findall(r"[a-z]+", text.lower()):
            v[_CONCEPTS.get(word, 4)] += 1.0 if word in _CONCEPTS else 0.05
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        self.passage_calls += len(texts)
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def _hit(doc: str, text: str, collection: str = "c1", n: int = 1) -> IndexedHit:
    return IndexedHit(
        document_id=doc,
        version_id=f"{doc}:v1",
        text=text,
        collection_id=collection,
        score=1.0,
        metadata={"chunk_id": f"{doc}:chunk-{n}"},
    )


_PUMP = "Maximum discharge pressure of the pump is 250 bar."
_BATTERY = "Charging the battery takes four hours from empty."
_GEOPHONE = "Geophone spike must be planted vertically."


def test_dense_arm_finds_paraphrase_with_no_shared_terms() -> None:
    idx = InMemorySearchIndex(embedder=ConceptEmbedder())
    idx.replace_document("d1", [_hit("d1", _PUMP)])
    idx.replace_document("d2", [_hit("d2", _BATTERY)])
    idx.replace_document("d3", [_hit("d3", _GEOPHONE)])

    # No query word appears in the pump chunk; BM25 alone has nothing to rank.
    hits = idx.query(text="how hard can it push")
    assert hits[0].document_id == "d1"

    bm25_only = InMemorySearchIndex()
    for doc, text in (("d1", _PUMP), ("d2", _BATTERY), ("d3", _GEOPHONE)):
        bm25_only.replace_document(doc, [_hit(doc, text)])
    # Without a dense arm this falls back to unranked scoped docs.
    assert [h.document_id for h in bm25_only.query(text="how hard can it push")] == [
        "d1",
        "d2",
        "d3",
    ]


def test_fusion_keeps_exact_identifier_matches_on_top() -> None:
    idx = InMemorySearchIndex(embedder=ConceptEmbedder())
    idx.replace_document("d1", [_hit("d1", "Error E-4711 means the pressure sensor failed.")])
    idx.replace_document("d2", [_hit("d2", "Pressure sensor pressure sensor overview.")])
    assert idx.query(text="E-4711")[0].document_id == "d1"


def test_dense_arm_respects_collection_scope() -> None:
    idx = InMemorySearchIndex(embedder=ConceptEmbedder())
    idx.replace_document("secret", [_hit("secret", _PUMP, collection="restricted")])
    idx.replace_document("open", [_hit("open", _BATTERY, collection="public")])
    hits = idx.query(text="how hard can it push", collection_ids=["public"])
    assert {h.document_id for h in hits} == {"open"}
    assert idx.query(text="how hard can it push", collection_ids=[]) == []


def test_non_semantic_embedder_is_never_indexed() -> None:
    embedder = ConceptEmbedder(dense=False)
    idx = InMemorySearchIndex(embedder=embedder)
    idx.replace_document("d1", [_hit("d1", _PUMP)])
    assert embedder.passage_calls == 0
    assert idx.query(text="pump")[0].document_id == "d1"


def test_vectors_persist_and_other_models_are_ignored(tmp_path: Path) -> None:
    db = tmp_path / "search_index.db"
    embedder = ConceptEmbedder()
    InMemorySearchIndex(db_path=db, embedder=embedder).replace_document(
        "d1", [_hit("d1", _PUMP)]
    )

    restarted_embedder = ConceptEmbedder()
    restarted = InMemorySearchIndex(db_path=db, embedder=restarted_embedder)
    assert restarted.query(text="how hard can it push")[0].document_id == "d1"
    assert restarted_embedder.passage_calls == 0  # loaded, not re-embedded

    other = InMemorySearchIndex(db_path=db, embedder=ConceptEmbedder(name="fake:other"))
    # Vectors from another model are not compared against this model's queries.
    prepared = other._prepare_query("how hard can it push")  # noqa: SLF001
    assert other._dense_arm(prepared, [0]) == []  # noqa: SLF001


def test_backfill_embeds_chunks_indexed_without_vectors(tmp_path: Path) -> None:
    db = tmp_path / "search_index.db"
    InMemorySearchIndex(db_path=db).replace_document(
        "d1", [_hit("d1", _PUMP), _hit("d1", _BATTERY, n=2)]
    )
    embedder = ConceptEmbedder()
    idx = InMemorySearchIndex(db_path=db, embedder=embedder)
    assert idx.backfill_vectors(batch_size=1) == 2
    assert idx.backfill_vectors() == 0

    fresh = ConceptEmbedder()
    reopened = InMemorySearchIndex(db_path=db, embedder=fresh)
    assert reopened.query(text="how hard can it push")[0].text == _PUMP
    assert reopened.backfill_vectors() == 0
    assert fresh.passage_calls == 0


def test_writer_in_another_instance_is_seen_without_full_reload_per_query(
    tmp_path: Path,
) -> None:
    db = tmp_path / "search_index.db"
    reader = InMemorySearchIndex(db_path=db)
    writer = InMemorySearchIndex(db_path=db)
    writer.replace_document("d1", [_hit("d1", _PUMP)])
    assert reader.query(text="pump")[0].document_id == "d1"
    generation = reader._generation  # noqa: SLF001
    reader.query(text="pump")
    assert reader._generation == generation  # noqa: SLF001

    writer.update_document_collection("d1", "c2")
    assert reader.query(text="pump", collection_ids=["c1"]) == []
    assert reader.query(text="pump", collection_ids=["c2"])[0].document_id == "d1"


def test_collection_move_keeps_vectors(tmp_path: Path) -> None:
    db = tmp_path / "search_index.db"
    idx = InMemorySearchIndex(db_path=db, embedder=ConceptEmbedder())
    idx.replace_document("d1", [_hit("d1", _PUMP)])
    idx.update_document_collection("d1", "c2")
    reopened = InMemorySearchIndex(db_path=db, embedder=ConceptEmbedder())
    hits = reopened.query(text="how hard can it push", collection_ids=["c2"])
    assert hits and hits[0].document_id == "d1"


def test_write_racing_another_process_marks_memory_stale(tmp_path: Path) -> None:
    db = tmp_path / "search_index.db"
    mine = InMemorySearchIndex(db_path=db)
    other = InMemorySearchIndex(db_path=db)
    mine.query(text="anything")
    # The other process commits between this instance's reload and its own write.
    other.replace_document("y", [_hit("y", _BATTERY)])
    mine._reload_if_changed = lambda: None  # type: ignore[method-assign]  # noqa: SLF001
    mine.replace_document("x", [_hit("x", _PUMP)])
    del mine._reload_if_changed  # noqa: SLF001
    # Its counter did not land on "mine + 1", so the copy is stale and reloads.
    assert {h.document_id for h in mine.query(text="battery pump")} == {"x", "y"}


def test_similarity_is_withheld_until_every_in_scope_chunk_has_a_vector() -> None:
    idx = InMemorySearchIndex()
    idx.replace_document("d1", [_hit("d1", _PUMP)])
    idx.embedder = ConceptEmbedder()
    idx.replace_document("d2", [_hit("d2", _BATTERY)])
    # d1 has no vector yet: a low score here could hide the chunk with the answer.
    assert idx.top_dense_similarity("how hard can it push") is None
    assert idx.backfill_vectors() == 1
    assert idx.top_dense_similarity("how hard can it push") is not None


def test_queries_do_not_wait_for_a_loading_model() -> None:
    import threading
    import time

    from seismobrain_models.backends import FastEmbedBackend, ResilientBackend

    release = threading.Event()

    class SlowPrimary(FastEmbedBackend):
        def warm_up(self) -> None:
            release.wait(10)

        def embed_passages(self, texts):  # type: ignore[no-untyped-def]
            return [[1.0, 0.0] for _ in texts]

        def embed_query(self, text: str) -> list[float]:
            return [1.0, 0.0]

    backend = ResilientBackend(primary=SlowPrimary())
    idx = InMemorySearchIndex(embedder=backend)
    idx.hits.append(_hit("d1", _PUMP))
    idx._vectors.append(None)  # noqa: SLF001
    idx._rowids.append(None)  # noqa: SLF001
    loader = threading.Thread(target=backend.warm_up)
    loader.start()
    try:
        started = time.monotonic()
        hits = idx.query(text="pump pressure")
        assert time.monotonic() - started < 2.0  # keyword-only, not blocked on the load
        assert hits[0].document_id == "d1"
        assert idx.top_dense_similarity("pump pressure") is None
    finally:
        release.set()
        loader.join()
    assert backend.ready_nowait()
