"""
File: document_text.py
Description: Extract readable text from stored document bytes via P0/P1 parsers
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-09-17
Modified: 2026-11-29
Version: 0.3.0
Copyright: © 2026 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath

from seismobrain_api.text_decode import decode_best_effort, is_text_like
from seismobrain_core.chunking import SectionInput
from seismobrain_ingest.document_tree import TreeNode
from seismobrain_ingest.parsers_p1 import build_p1_registry
from seismobrain_ingest.sections import ParsedSection, build_sections

_PARSER_REGISTRY = build_p1_registry()


def flatten_paragraphs(nodes: list[TreeNode]) -> list[str]:
    texts: list[str] = []
    for node in nodes:
        if node.type == "table" and node.cells:
            texts.extend(" | ".join(row) for row in node.cells if any(row))
        elif node.text.strip():
            texts.append(node.text.strip())
        if node.children:
            texts.extend(flatten_paragraphs(node.children))
    return texts


def flatten_paragraphs_with_headings(
    nodes: list[TreeNode],
) -> list[tuple[str, tuple[str, ...]]]:
    out: list[tuple[str, tuple[str, ...]]] = []
    for node in nodes:
        if node.type == "table" and node.cells:
            out.extend(
                (" | ".join(row), node.heading_path) for row in node.cells if any(row)
            )
        elif node.text.strip():
            out.append((node.text.strip(), node.heading_path))
        if node.children:
            out.extend(flatten_paragraphs_with_headings(node.children))
    return out


@dataclass(frozen=True, slots=True)
class ExtractedDocument:
    title: str
    sections: list[ParsedSection]
    parser_version: str = ""


def extract_structured_document(filename: str, data: bytes) -> ExtractedDocument:
    """Parse into chunker-ready sections: text runs per heading path, one section per
    table (header + rows), and parser-reported pages where the format has them."""
    stem = PurePosixPath(filename).stem or filename
    if _PARSER_REGISTRY.supports(filename):
        tree = _PARSER_REGISTRY.parse(filename, data)
        sections = build_sections(tree)
        title, version = tree.title or stem, tree.parser_version
    else:
        text = decode_best_effort(data, filename)
        sections = [
            ParsedSection(SectionInput(section_id="s1", heading_path=(), paragraphs=(text,)))
        ] if text.strip() else []
        title, version = stem, "decode"
    if not sections:
        sections = [
            ParsedSection(
                SectionInput(
                    section_id="s1",
                    heading_path=(),
                    paragraphs=(f"({filename} has no extractable text)",),
                )
            )
        ]
    return ExtractedDocument(title=title, sections=sections, parser_version=version)


def extract_document_sections(
    filename: str, data: bytes
) -> list[tuple[tuple[str, ...], list[str]]]:
    """Group extracted paragraphs into (heading_path, paragraphs) runs, document order.

    Consecutive paragraphs sharing a heading_path (as set by the parser — real
    markdown headings, or numbered PDF headings via assign_pdf_heading_paths) become
    one run; text with no detected heading gets heading_path=(). Tables are rendered
    as " | "-joined lines. Prefer `extract_structured_document` for ingest.
    """
    sections: list[tuple[tuple[str, ...], list[str]]] = []
    for parsed in extract_structured_document(filename, data).sections:
        section = parsed.section
        texts = list(section.paragraphs)
        if section.table_rows:
            texts.append(" | ".join(section.table_headers))
            texts.extend(" | ".join(row) for row in section.table_rows)
        if sections and sections[-1][0] == section.heading_path:
            sections[-1][1].extend(texts)
        else:
            sections.append((section.heading_path, texts))
    return sections


def extract_document_text(filename: str, data: bytes) -> tuple[str, bool]:
    """Return (text, best_effort).

    When a P0/P1 parser supports the format, extract real text and set
    best_effort=False. Otherwise fall back to byte decoding.
    """
    if _PARSER_REGISTRY.supports(filename):
        tree = _PARSER_REGISTRY.parse(filename, data)
        paragraphs = flatten_paragraphs(tree.nodes)
        if paragraphs:
            return "\n\n".join(paragraphs), False
        return f"({filename} has no extractable text)", False
    text = decode_best_effort(data, filename)
    return text, not is_text_like(filename)
