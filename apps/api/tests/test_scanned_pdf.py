"""
File: test_scanned_pdf.py
Description: A PDF without a text layer must not index its internal structure
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2027-01-01
Modified: 2027-01-01
Version: 0.1.0
Copyright: © 2027 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from pypdf import PdfWriter

from seismobrain_api.document_text import extract_structured_document
from seismobrain_api.starter import build_starter_app
from seismobrain_ingest.jobs import INGEST_JOB_NAME


def _blank_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_pdf_without_text_yields_no_sections() -> None:
    assert extract_structured_document("scan.pdf", _blank_pdf()).sections == []


def test_ingesting_it_fails_with_an_ocr_message_and_indexes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JWT_SECRET", "a" * 64)
    monkeypatch.setenv("MASTER_KEY", "b" * 64)
    # Run the job here instead of in the background worker.
    monkeypatch.setattr("seismobrain_api.starter.start_ingest_worker", lambda queue: None)
    (tmp_path / "spa").mkdir()
    (tmp_path / "spa" / "index.html").write_text("x")
    container = build_starter_app(
        data_dir=tmp_path / "data", spa_dir=tmp_path / "spa"
    ).state.container
    container.object_store.put("k/scan.pdf", _blank_pdf())
    job_id = container.job_queue.enqueue(
        INGEST_JOB_NAME,
        {
            "document_id": "d1",
            "collection_id": "c1",
            "object_key": "k/scan.pdf",
            "filename": "scan.pdf",
        },
    )

    container.job_queue.run_pending(timeout_seconds=0.5)

    job = container.job_queue.get_job(job_id)
    assert job.status != "succeeded"
    assert "OCR" in str(job.error)
    assert container.search_index.hits == []
