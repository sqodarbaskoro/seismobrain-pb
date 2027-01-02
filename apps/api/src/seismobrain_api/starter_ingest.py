"""
File: starter_ingest.py
Description: Starter-tier ingest handler — parse documents, index chunks for chat retrieval
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-09-17
Modified: 2026-11-29
Version: 0.7.0
Copyright: © 2026 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

import dataclasses
import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING

from seismobrain_api.document_text import ExtractedDocument, extract_structured_document
from seismobrain_api.search_index import IndexedHit
from seismobrain_core.chunking import (
    CHUNKER_VERSION,
    DEFAULT_CHILD_MAX_TOKENS,
    chunk_document,
)
from seismobrain_core.job_execution import (
    NoExtractableText,
    ingestion_publication,
    ingestion_stage,
)
from seismobrain_ingest.jobs import INGEST_JOB_NAME
from seismobrain_ingest.page_mapping import PageText, map_chunk_to_page
from seismobrain_ingest.parsers_p0 import extract_pdf_page_texts

if TYPE_CHECKING:
    from seismobrain_api.container import AppContainer
    from seismobrain_core.ports import JobQueue


def build_hits(
    *,
    document_id: str,
    collection_id: str,
    title: str,
    document: ExtractedDocument,
    pages: list[PageText],
    child_max_tokens: int = DEFAULT_CHILD_MAX_TOKENS,
) -> list[IndexedHit]:
    """Chunk a parsed document into index entries (contextual header + chunk text)."""
    # The header names the document by its file stem (what users see in citations)
    # plus the title stored inside the file when it says more.
    header_title = title
    if document.title and document.title.casefold() != title.casefold():
        header_title = f"{title} ({document.title})"
    table_refs = {p.section.section_id: p.table_ref for p in document.sections if p.table_ref}
    chunk_result = chunk_document(
        [
            replace(p.section, heading_path=p.section.heading_path or (title,))
            for p in document.sections
        ],
        document_title=header_title,
        child_max_tokens=child_max_tokens,
    )
    hits: list[IndexedHit] = []
    for index, child in enumerate(chunk_result.children):
        # chunk_document() numbers chunks fresh per call (one call per document here),
        # so a bare chunk_id collides across documents in the shared search index;
        # namespace it with document_id to keep it globally unique.
        chunk_id = f"{document_id}:{child.chunk_id}"
        page, page_end = child.page_start, child.page_end
        if page is None and pages:
            page = map_chunk_to_page(chunk_id=chunk_id, chunk_text=child.text, pages=pages).page
            page_end = page
        metadata: dict[str, object] = {
            "chunk_id": chunk_id,
            "title": title,
            "section_path": " / ".join(child.heading_path) if child.heading_path else "1",
            "page": page,
            "page_end": page_end,
            "chunk_type": child.chunk_type,
            "extraction_method": "digital",
            "evidence_label": f"E{index + 1}",
            "chunker_version": child.chunker_version,
        }
        if child.section_id in table_refs:
            metadata["table_ref"] = table_refs[child.section_id]
        hits.append(
            IndexedHit(
                document_id=document_id,
                version_id=f"{document_id}:v1",
                text=f"{child.contextual_header}\n{child.text}".strip(),
                collection_id=collection_id,
                score=1.0,
                metadata=metadata,
            )
        )
    return hits


def _current_record(container: AppContainer, document_id: str) -> dict[str, object] | None:
    doc = container.collection_access.get_document(document_id)
    return None if doc is None or doc.get("deleted") else doc


def _publish_reindex(container: AppContainer, document_id: str, hits: list[IndexedHit]) -> None:
    """Re-chunked chunks are published under the document's collection as it is *now*,
    not as it was when the job was queued: a move or delete in between must not put
    content back where its ACL no longer allows it. The record is not re-created, so
    tags and corrected metadata survive.

    Moves update the record before rescoping the index, so re-reading the record after
    publishing closes the remaining window: a move that landed meanwhile is applied
    here, and one that lands later rescopes these chunks itself."""
    doc = _current_record(container, document_id)
    if doc is None:
        return
    collection_id = str(doc["collection_id"])
    container.search_index.replace_document(
        document_id, [dataclasses.replace(h, collection_id=collection_id) for h in hits]
    )
    latest = _current_record(container, document_id)
    if latest is None:
        container.search_index.replace_document(document_id, [])
    elif str(latest["collection_id"]) != collection_id:
        container.search_index.update_document_collection(
            document_id, str(latest["collection_id"])
        )


def make_ingest_handler(container: AppContainer) -> Callable[[Mapping[str, object]], None]:
    def handle(payload: Mapping[str, object]) -> None:
        document_id = str(payload["document_id"])
        collection_id = str(payload["collection_id"])
        object_key = str(payload.get("object_key", ""))
        filename = str(payload.get("filename", "document.txt"))
        if not object_key:
            raise ValueError("object_key required")
        with ingestion_stage("PARSED") as counts:
            raw = container.object_store.get(object_key)
            title = filename.rsplit(".", 1)[0] or filename
            document = extract_structured_document(filename, raw)
            # Fallback only: PDF paragraphs already carry the page they came from.
            pages = extract_pdf_page_texts(raw) if filename.lower().endswith(".pdf") else []
            counts["pages"] = len(pages)
            counts["sections"] = len(document.sections)
            counts["tables"] = sum(1 for p in document.sections if p.table_ref)
        with ingestion_stage("CHUNKED") as counts:
            hits = build_hits(
                document_id=document_id,
                collection_id=collection_id,
                title=title,
                document=document,
                pages=pages,
            )
            counts["chunks"] = len(hits)
            if not hits:
                if payload.get("reindex"):
                    # Drop anything an older parser scraped out of this file.
                    with ingestion_publication():
                        container.search_index.replace_document(document_id, [])
                raise NoExtractableText(document_id)

        with ingestion_stage("INDEXED") as counts:
            with ingestion_publication():
                if payload.get("reindex"):
                    _publish_reindex(container, document_id, hits)
                else:
                    container.collection_access.add_document(
                        document_id=document_id,
                        collection_id=collection_id,
                        title=title,
                        doc_type=(
                            filename.rsplit(".", 1)[-1].lower() if "." in filename else "txt"
                        ),
                        source_path=filename,
                        object_key=object_key,
                    )
                    container.search_index.replace_document(document_id, hits)
            counts["chunks"] = len(hits)

    return handle


def enqueue_stale_reindex(container: AppContainer) -> int:
    """Re-ingest documents whose chunks were cut by an older chunker version (or
    before versions were recorded), so a chunking change reaches existing documents
    without anyone re-uploading them. Ingest is idempotent per document."""
    stale = container.search_index.documents_not_matching("chunker_version", CHUNKER_VERSION)
    queued = 0
    for document_id in sorted(stale):
        doc = container.collection_access.get_document(document_id)
        if not doc or doc.get("deleted") or not doc.get("object_key"):
            continue
        container.job_queue.enqueue(
            INGEST_JOB_NAME,
            {
                "document_id": document_id,
                "collection_id": str(doc["collection_id"]),
                "object_key": str(doc["object_key"]),
                "filename": str(doc.get("source_path") or doc.get("title") or document_id),
                "reindex": True,
            },
        )
        queued += 1
    if queued:
        logging.getLogger(__name__).info(
            "Queued %d documents for re-chunking (%s)", queued, CHUNKER_VERSION
        )
    return queued


def register_starter_ingest(container: AppContainer) -> None:
    container.job_queue.register(INGEST_JOB_NAME, make_ingest_handler(container))


def start_ingest_worker(queue: JobQueue, *, poll_seconds: float = 0.25) -> threading.Thread:
    def loop() -> None:
        while True:
            try:
                queue.run_pending(timeout_seconds=1.0)
            except Exception:
                logging.getLogger(__name__).error("Ingestion worker polling failed")
            time.sleep(poll_seconds)

    thread = threading.Thread(target=loop, name="starter-ingest", daemon=True)
    thread.start()
    return thread
