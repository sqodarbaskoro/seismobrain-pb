"""
File: chunking.py
Description: Hierarchical section-aware chunking with no silent truncation (FR-CHK-*)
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

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

# v2: chunks carry parser-native page ranges, table chunks are grouped by token
# budget as well as row count, and the contextual header omits an unknown revision.
# v3: child chunks up to 100 words (was 50).
CHUNKER_VERSION = "chunker-v3"

# Child chunk budget in whitespace words (the unit `whitespace_token_count` counts).
# 100 measured best on eval/results/starter-retrieval-v1.md (chunk-size sweep):
# retrieval accuracy is flat from 50 to 300 words, but at 100 the 20 reranked chunks
# fill the 2,000-word context budget with twice the surrounding text of 50-word
# chunks, while larger sizes overflow the budget and drop top-ranked evidence.
# Stays well inside the 512-token input limit of the embedding and rerank models.
DEFAULT_CHILD_MAX_TOKENS = 100

TokenCounter = Callable[[str], int]


def whitespace_token_count(text: str) -> int:
    return len(text.split()) if text.strip() else 0


@dataclass(frozen=True, slots=True)
class SectionInput:
    section_id: str
    heading_path: tuple[str, ...]
    paragraphs: tuple[str, ...] = ()
    procedure_title: str | None = None
    steps: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # steps: (step_text, warnings_for_step)
    table_headers: tuple[str, ...] = ()
    table_rows: tuple[tuple[str, ...], ...] = ()
    # Source page of each entry in `paragraphs` (same length), as reported by the
    # parser. Empty, or None entries, when the format has no reliable pagination.
    paragraph_pages: tuple[int | None, ...] = ()
    table_page: int | None = None
    # Caption or lead-in sentence for the table ("Table 3 - Operating limits"),
    # carried into the contextual header of every chunk cut from the table so a
    # row group retrieved on its own still says which table it belongs to.
    table_caption: str | None = None


@dataclass(frozen=True, slots=True)
class Chunk:
    chunk_id: str
    section_id: str
    chunk_type: str
    text: str
    contextual_header: str
    parent_section_id: str | None
    chunker_version: str = CHUNKER_VERSION
    heading_path: tuple[str, ...] = ()
    page_start: int | None = None
    page_end: int | None = None


@dataclass
class ChunkingResult:
    children: list[Chunk] = field(default_factory=list)
    parents: list[Chunk] = field(default_factory=list)
    overflow_splits: int = 0
    truncations: int = 0


def build_contextual_header(
    *,
    document_title: str,
    revision: str | None,
    heading_path: tuple[str, ...],
    label: str | None = None,
) -> str:
    """`revision` is omitted when unknown: a constant placeholder ("Revision: 1" on
    every upload) adds a token to every chunk without discriminating any of them."""
    section = " / ".join(heading_path) if heading_path else ""
    parts = [f"Document: {document_title}"]
    if revision:
        parts.append(f"Revision: {revision}")
    parts.append(f"Section: {section}")
    if label:
        parts.append(label)
    return " | ".join(parts)


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p for p in parts if p]


def _page_span(pages: Iterable[int | None]) -> tuple[int | None, int | None]:
    known = [p for p in pages if p is not None]
    return (min(known), max(known)) if known else (None, None)


def _pack_units(
    units: list[tuple[str, int | None]],
    *,
    max_tokens: int,
    token_count: TokenCounter,
) -> tuple[list[tuple[str, tuple[int | None, int | None]]], int]:
    """Pack (sentence, page) units into chunks without truncation; overflow splits at
    sentence boundaries, then commas. Each chunk keeps the page span of its units."""
    chunks: list[tuple[str, tuple[int | None, int | None]]] = []
    current: list[str] = []
    current_pages: list[int | None] = []
    overflow_splits = 0

    def flush() -> None:
        chunks.append((" ".join(current), _page_span(current_pages)))

    for sentence, page in units:
        candidate = " ".join(current + [sentence]).strip()
        if current and token_count(candidate) > max_tokens:
            flush()
            current, current_pages = [sentence], [page]
            overflow_splits += 1
            if token_count(sentence) > max_tokens:
                # Split long sentence on commas as secondary boundary; never truncate.
                pieces = [p.strip() for p in re.split(r",\s*", sentence) if p.strip()]
                if len(pieces) > 1:
                    current, current_pages = [], []
                    for piece in pieces:
                        cand = " ".join(current + [piece]).strip()
                        if current and token_count(cand) > max_tokens:
                            flush()
                            current, current_pages = [piece], [page]
                            overflow_splits += 1
                        else:
                            current.append(piece)
                            current_pages.append(page)
        else:
            current.append(sentence)
            current_pages.append(page)
    if current:
        flush()
    return chunks, overflow_splits


def _pack_sentences(
    sentences: list[str],
    *,
    max_tokens: int,
    token_count: TokenCounter,
) -> tuple[list[str], int]:
    """Pack sentences into chunks without truncation; overflow splits at boundaries."""
    packed, splits = _pack_units(
        [(s, None) for s in sentences], max_tokens=max_tokens, token_count=token_count
    )
    return [text for text, _ in packed], splits


def _group_table_rows(
    rows: tuple[tuple[str, ...], ...],
    *,
    header_line: str,
    max_rows: int,
    max_tokens: int,
    token_count: TokenCounter,
) -> list[tuple[tuple[str, ...], ...]]:
    """Whole rows only: a group closes at `max_rows` rows or when the next row would
    push header + rows past `max_tokens`. A single row larger than the budget gets a
    group of its own rather than being cut mid-row."""
    groups: list[tuple[tuple[str, ...], ...]] = []
    current: list[tuple[str, ...]] = []
    used = token_count(header_line)
    for row in rows:
        row_tokens = token_count(" | ".join(row))
        if current and (len(current) >= max_rows or used + row_tokens > max_tokens):
            groups.append(tuple(current))
            current, used = [], token_count(header_line)
        current.append(row)
        used += row_tokens
    if current:
        groups.append(tuple(current))
    return groups


def chunk_document(
    sections: list[SectionInput],
    *,
    document_title: str,
    revision: str | None = None,
    child_max_tokens: int = DEFAULT_CHILD_MAX_TOKENS,
    parent_max_tokens: int = 200,
    table_row_group_size: int = 15,
    table_max_tokens: int = 300,
    token_count: TokenCounter = whitespace_token_count,
) -> ChunkingResult:
    result = ChunkingResult()
    counter = 0

    def next_id(prefix: str) -> str:
        nonlocal counter
        counter += 1
        return f"{prefix}-{counter}"

    for section in sections:
        header = build_contextual_header(
            document_title=document_title,
            revision=revision,
            heading_path=section.heading_path,
            label=section.table_caption,
        )
        parent_id = next_id("parent")
        parent_parts: list[str] = []
        section_pages: list[int | None] = []
        pending: list[tuple[str, str, tuple[int | None, int | None]]] = []

        # Procedure steps: never split mid-step; warnings stay with step.
        if section.steps:
            title = section.procedure_title or (
                section.heading_path[-1] if section.heading_path else "Procedure"
            )
            for step_text, warnings in section.steps:
                body = f"{title}: {step_text}"
                if warnings:
                    body = body + " " + " ".join(warnings)
                pending.append(("procedure_step", body, (None, None)))

        # Table: row groups with repeated header + one summary.
        if section.table_headers and section.table_rows:
            header_line = " | ".join(section.table_headers)
            table_pages = (section.table_page, section.table_page)
            for group in _group_table_rows(
                section.table_rows,
                header_line=header_line,
                max_rows=table_row_group_size,
                max_tokens=table_max_tokens,
                token_count=token_count,
            ):
                lines = [header_line] + [" | ".join(row) for row in group]
                pending.append(("table_rows", "\n".join(lines), table_pages))
            row_count = len(section.table_rows)
            summary = (
                f"Table with columns {header_line}; "
                f"{row_count} data {'row' if row_count == 1 else 'rows'}."
            )
            if section.table_caption:
                summary = f"{section.table_caption}. {summary}"
            pending.append(("table_summary", summary, table_pages))

        # Paragraphs packed within section only.
        pages_known = len(section.paragraph_pages) == len(section.paragraphs)
        units: list[tuple[str, int | None]] = []
        for index, paragraph in enumerate(section.paragraphs):
            page = section.paragraph_pages[index] if pages_known else None
            units.extend((sentence, page) for sentence in _split_sentences(paragraph))
        packed, splits = _pack_units(
            units, max_tokens=child_max_tokens, token_count=token_count
        )
        result.overflow_splits += splits
        pending.extend(("text", text, pages) for text, pages in packed)

        for chunk_type, text, pages in pending:
            result.children.append(
                Chunk(
                    chunk_id=next_id("chunk"),
                    section_id=section.section_id,
                    chunk_type=chunk_type,
                    text=text,
                    contextual_header=header,
                    parent_section_id=parent_id,
                    heading_path=section.heading_path,
                    page_start=pages[0],
                    page_end=pages[1],
                )
            )
            parent_parts.append(text)
            section_pages.extend(pages)

        parent_text = "\n\n".join(parent_parts)
        if token_count(parent_text) > parent_max_tokens:
            # Cap parent by taking leading sentences; never truncate mid-sentence.
            # This does drop trailing section content from the parent chunk (the
            # full text stays retrievable via the child chunks above), so count it
            # rather than pretend nothing was cut — see the trailing comment this
            # replaces, which used to force `truncations` back to 0 unconditionally.
            parent_sentences = _split_sentences(parent_text)
            capped, _ = _pack_sentences(
                parent_sentences,
                max_tokens=parent_max_tokens,
                token_count=token_count,
            )
            parent_text = capped[0] if capped else ""
            result.truncations += 1
        parent_start, parent_end = _page_span(section_pages)
        result.parents.append(
            Chunk(
                chunk_id=parent_id,
                section_id=section.section_id,
                chunk_type="parent_section",
                text=parent_text,
                contextual_header=header,
                parent_section_id=None,
                heading_path=section.heading_path,
                page_start=parent_start,
                page_end=parent_end,
            )
        )

    return result
