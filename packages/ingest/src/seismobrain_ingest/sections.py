"""
File: sections.py
Description: Turn a parsed DocumentTree into chunker sections (text runs, tables, pages)
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-11-29
Modified: 2026-11-29
Version: 0.1.0
Copyright: © 2026 Sri Yanto Qodarbaskoro

Consecutive text nodes under the same heading path form one text section. Every
table becomes a section of its own so `chunk_document` cuts it into row groups with
the header repeated, instead of flattening rows into prose. A short caption or
lead-in sentence next to the table travels with it, so a row group retrieved on its
own still says which table it belongs to, and parser-reported pages are kept per
paragraph so chunk citations do not have to be re-derived by fuzzy text matching.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from seismobrain_core.chunking import SectionInput
from seismobrain_ingest.document_tree import DocumentTree, TreeNode

_TABLE_LABEL_RE = re.compile(r"^(tab(?:le|\.)\s*[A-Za-z]?[\d.\-]+)", re.IGNORECASE)
_CAPTION_MAX_WORDS = 30


@dataclass(frozen=True, slots=True)
class ParsedSection:
    section: SectionInput
    # "Table 3" — the document's own label when the caption has one, else a
    # sequential label so citations can still point at a specific table.
    table_ref: str | None = None


def _walk(nodes: list[TreeNode]) -> Iterator[TreeNode]:
    for node in nodes:
        yield node
        if node.children:
            yield from _walk(node.children)


def _page(node: TreeNode) -> int | None:
    value = node.attrs.get("page", "")
    return int(value) if value.isdigit() and int(value) > 0 else None


def _is_caption(node: TreeNode) -> bool:
    text = node.text.strip()
    if not text or len(text.split()) > _CAPTION_MAX_WORDS:
        return False
    return (
        node.type == "caption"
        or bool(_TABLE_LABEL_RE.match(text))
        or text.endswith(":")
    )


def _merge_header(cells: list[list[str]], header_rows: int) -> tuple[str, ...]:
    """Multi-row headers ("Pressure" over "min | max") become "Pressure / min"."""
    header = cells[:header_rows]
    width = len(cells[0])
    merged: list[str] = []
    for col in range(width):
        parts: list[str] = []
        for row in header:
            value = row[col].strip() if col < len(row) else ""
            if value and (not parts or parts[-1] != value):
                parts.append(value)
        merged.append(" / ".join(parts) or f"Column {col + 1}")
    return tuple(merged)


def build_sections(tree: DocumentTree) -> list[ParsedSection]:
    nodes = [n for n in _walk(tree.nodes) if n.type != "list"]
    out: list[ParsedSection] = []
    texts: list[str] = []
    # A run made only of heading lines ("Sheet: Empty", a heading directly above a
    # table) is dropped: the heading already sits in every chunk's contextual header,
    # so a chunk holding just the heading adds noise to retrieval and nothing else.
    has_body = False
    pages: list[int | None] = []
    run_path: tuple[str, ...] | None = None
    table_count = 0

    def flush() -> None:
        nonlocal texts, pages, run_path, has_body
        if texts and run_path is not None and has_body:
            out.append(
                ParsedSection(
                    SectionInput(
                        section_id=f"s{len(out) + 1}",
                        heading_path=run_path,
                        paragraphs=tuple(texts),
                        paragraph_pages=tuple(pages),
                    )
                )
            )
        texts, pages, run_path, has_body = [], [], None, False

    for index, node in enumerate(nodes):
        if node.type == "table" and node.cells:
            header_rows = max(1, min(node.header_rows or 1, len(node.cells)))
            data_rows = node.cells[header_rows:]
            if not data_rows:
                # A lone header row carries no records; keep it as text.
                line = " | ".join(c for c in node.cells[0] if c.strip())
                if line:
                    if run_path is not None and run_path != node.heading_path:
                        flush()
                    run_path = node.heading_path
                    texts.append(line)
                    pages.append(_page(node))
                    has_body = True
                continue
            table_count += 1
            caption: str | None = None
            before = nodes[index - 1] if index > 0 else None
            after = nodes[index + 1] if index + 1 < len(nodes) else None
            if before is not None and before.type != "table" and _is_caption(before):
                caption = before.text.strip().rstrip(":")
            elif after is not None and after.type == "caption" and _is_caption(after):
                caption = after.text.strip()
            label_match = _TABLE_LABEL_RE.match(caption or "")
            table_ref = label_match.group(1) if label_match else f"Table {table_count}"
            flush()
            out.append(
                ParsedSection(
                    SectionInput(
                        section_id=f"s{len(out) + 1}",
                        heading_path=node.heading_path,
                        table_headers=_merge_header(node.cells, header_rows),
                        table_rows=tuple(tuple(row) for row in data_rows),
                        table_page=_page(node),
                        table_caption=caption or table_ref,
                    ),
                    table_ref=table_ref,
                )
            )
            continue
        text = node.text.strip()
        if node.type == "figure":
            # The node text is the image path; the alt text arrives as a caption node.
            continue
        if not text:
            continue
        if run_path is not None and run_path != node.heading_path:
            flush()
        run_path = node.heading_path
        texts.append(text)
        pages.append(_page(node))
        has_body = has_body or node.type != "section"
    flush()
    return out
