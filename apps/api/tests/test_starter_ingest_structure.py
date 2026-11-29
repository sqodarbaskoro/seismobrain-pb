"""
File: test_starter_ingest_structure.py
Description: Starter ingest indexes DOCX headings and tables as structured, citable chunks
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

import io
import zipfile
from pathlib import Path

import pytest

from seismobrain_adapters.authz.deny import DenyAllAuthorizationGuard
from seismobrain_adapters.event_log.in_memory import InMemoryEventLog
from seismobrain_adapters.metadata.sqlite import SqliteMetadataStore
from seismobrain_adapters.object_store.filesystem import FilesystemObjectStore
from seismobrain_adapters.queue.in_process import InProcessJobQueue
from seismobrain_adapters.rate_limit.in_memory import InMemoryRateLimiter
from seismobrain_api.auth.users import InMemoryUserStore
from seismobrain_api.config import Settings
from seismobrain_api.container import AppContainer
from seismobrain_api.starter_ingest import register_starter_ingest
from seismobrain_ingest.jobs import INGEST_JOB_NAME

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _para(text: str, style: str | None = None) -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>"


def _row(cells: list[str]) -> str:
    return "<w:tr>" + "".join(f"<w:tc>{_para(c)}</w:tc>" for c in cells) + "</w:tr>"


def _docx() -> bytes:
    body = (
        _para("Hydraulic Pump", "Heading1")
        + _para("The pump supplies the main hydraulic circuit.")
        + _para("Operating Limits", "Heading2")
        + _para("Table 3 - Pump operating limits", "Caption")
        + "<w:tbl>"
        + _row(["Parameter", "Limit"])
        + _row(["Discharge pressure", "250 bar"])
        + _row(["Oil temperature", "80 C"])
        + "</w:tbl>"
    )
    styles = (
        f"<w:styles {_W}>"
        '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Caption"><w:name w:val="caption"/></w:style>'
        "</w:styles>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", f"<w:document {_W}><w:body>{body}</w:body></w:document>")
        zf.writestr("word/styles.xml", styles)
    return buf.getvalue()


@pytest.fixture
def container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppContainer:
    monkeypatch.setenv("JWT_SECRET", "a" * 64)
    monkeypatch.setenv("MASTER_KEY", "b" * 64)
    built = AppContainer(
        settings=Settings(),  # type: ignore[call-arg]
        metadata_store=SqliteMetadataStore(tmp_path / "meta.db"),
        job_queue=InProcessJobQueue(tmp_path / "jobs"),
        object_store=FilesystemObjectStore(tmp_path / "objects"),
        event_log=InMemoryEventLog(),
        rate_limiter=InMemoryRateLimiter(),
        authorization_guard=DenyAllAuthorizationGuard(),
        user_store=InMemoryUserStore(),
    )
    register_starter_ingest(built)
    return built


def test_docx_table_is_indexed_as_table_chunks_with_ref_and_section(
    container: AppContainer,
) -> None:
    key = "collections/col1/documents/d1/pump.docx"
    container.object_store.put(key, _docx())
    job_id = container.job_queue.enqueue(
        INGEST_JOB_NAME,
        {"document_id": "d1", "collection_id": "col1", "object_key": key, "filename": "pump.docx"},
    )
    container.job_queue.run_pending(timeout_seconds=5)
    assert container.job_queue.get_status(job_id) == "succeeded"

    hits = container.search_index.query(text="discharge pressure limit")
    assert hits
    top = hits[0]
    assert top.metadata["chunk_type"] == "table_rows"
    assert top.metadata["table_ref"] == "Table 3"
    assert top.metadata["section_path"] == "Hydraulic Pump / Operating Limits"
    # The row group keeps its column header and says which table it came from.
    assert "Parameter | Limit" in top.text
    assert "Discharge pressure | 250 bar" in top.text
    assert "Table 3 - Pump operating limits" in top.text

    prose = container.search_index.query(text="main hydraulic circuit")
    assert prose[0].metadata["section_path"] == "Hydraulic Pump"
    assert prose[0].metadata["chunk_type"] == "text"


def test_documents_chunked_by_an_older_chunker_are_reindexed_keeping_metadata(
    container: AppContainer,
) -> None:
    import dataclasses

    from seismobrain_api.starter_ingest import enqueue_stale_reindex
    from seismobrain_core.chunking import CHUNKER_VERSION

    key = "collections/col1/documents/d1/pump.docx"
    container.object_store.put(key, _docx())
    container.job_queue.enqueue(
        INGEST_JOB_NAME,
        {"document_id": "d1", "collection_id": "col1", "object_key": key, "filename": "pump.docx"},
    )
    container.job_queue.run_pending(timeout_seconds=5)
    container.collection_access.retag_document("d1", ["hydraulics"])
    assert enqueue_stale_reindex(container) == 0

    # Simulate an index written by an older release: chunks without a version.
    old = [
        dataclasses.replace(
            h, metadata={k: v for k, v in h.metadata.items() if k != "chunker_version"}
        )
        for h in container.search_index.hits
    ]
    container.search_index.replace_document("d1", old)

    assert enqueue_stale_reindex(container) == 1
    container.job_queue.run_pending(timeout_seconds=5)
    assert {h.metadata["chunker_version"] for h in container.search_index.hits} == {
        CHUNKER_VERSION
    }
    doc = container.collection_access.get_document("d1")
    assert doc is not None and doc["tag"] == "hydraulics"
    assert enqueue_stale_reindex(container) == 0


def _ingest_d1(container: AppContainer) -> None:
    key = "collections/col1/documents/d1/pump.docx"
    container.object_store.put(key, _docx())
    container.job_queue.enqueue(
        INGEST_JOB_NAME,
        {"document_id": "d1", "collection_id": "col1", "object_key": key, "filename": "pump.docx"},
    )
    container.job_queue.run_pending(timeout_seconds=5)


def _make_stale(container: AppContainer) -> None:
    import dataclasses

    old = [
        dataclasses.replace(
            h, metadata={k: v for k, v in h.metadata.items() if k != "chunker_version"}
        )
        for h in container.search_index.hits
    ]
    container.search_index.replace_document("d1", old)


def test_reindex_publishes_under_the_collection_current_when_the_job_runs(
    container: AppContainer,
) -> None:
    from seismobrain_api.starter_ingest import enqueue_stale_reindex

    _ingest_d1(container)
    _make_stale(container)
    assert enqueue_stale_reindex(container) == 1  # payload says col1
    # Moved to a restricted collection while the job waits in the queue.
    container.collection_access.move_document("d1", "restricted")
    container.search_index.update_document_collection("d1", "restricted")
    container.job_queue.run_pending(timeout_seconds=5)

    assert {h.collection_id for h in container.search_index.hits} == {"restricted"}
    assert container.search_index.query(text="discharge pressure", collection_ids=["col1"]) == []


def test_reindex_of_a_document_deleted_meanwhile_publishes_nothing(
    container: AppContainer,
) -> None:
    from seismobrain_api.starter_ingest import enqueue_stale_reindex

    _ingest_d1(container)
    _make_stale(container)
    assert enqueue_stale_reindex(container) == 1
    container.collection_access.delete_document("d1")
    before = list(container.search_index.hits)
    container.job_queue.run_pending(timeout_seconds=5)
    # Nothing re-published: the chunks are exactly the stale ones the delete left.
    assert container.search_index.hits == before
