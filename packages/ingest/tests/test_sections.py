"""
File: test_sections.py
Description: DocumentTree -> chunker sections: tables, captions, page provenance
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

from seismobrain_core.chunking import chunk_document
from seismobrain_ingest.document_tree import DocumentTree, TreeNode
from seismobrain_ingest.sections import build_sections


def _p(text: str, path: tuple[str, ...], page: int | None = None) -> TreeNode:
    attrs = {"page": str(page)} if page else {}
    return TreeNode(type="paragraph", text=text, heading_path=path, attrs=attrs)


def test_tables_become_own_sections_with_caption_and_ref() -> None:
    path = ("Limits",)
    tree = DocumentTree(
        title="Manual",
        format="docx",
        nodes=[
            _p("Intro text.", path, 3),
            TreeNode(type="caption", text="Table 4.2 - Operating limits", heading_path=path),
            TreeNode(
                type="table",
                cells=[["Parameter", "Max"], ["Pressure", "250 bar"]],
                header_rows=1,
                heading_path=path,
                attrs={"page": "4"},
            ),
            _p("Closing text.", path, 4),
            TreeNode(
                type="table",
                cells=[["A", "B"], ["1", "2"]],
                header_rows=1,
                heading_path=path,
            ),
        ],
    )
    parsed = build_sections(tree)
    kinds = ["table" if p.table_ref else "text" for p in parsed]
    assert kinds == ["text", "table", "text", "table"]

    first_table = parsed[1]
    assert first_table.table_ref == "Table 4.2"
    assert first_table.section.table_caption == "Table 4.2 - Operating limits"
    assert first_table.section.table_headers == ("Parameter", "Max")
    assert first_table.section.table_rows == (("Pressure", "250 bar"),)
    assert first_table.section.table_page == 4
    # A table with no caption still gets a citable, sequential label.
    assert parsed[3].table_ref == "Table 2"
    # The caption paragraph also stays in the running text.
    assert parsed[0].section.paragraphs == ("Intro text.", "Table 4.2 - Operating limits")


def test_multi_row_header_is_merged_per_column() -> None:
    tree = DocumentTree(
        title="t",
        format="html",
        nodes=[
            TreeNode(
                type="table",
                cells=[["Pressure", "Pressure"], ["min", "max"], ["1 bar", "9 bar"]],
                header_rows=2,
            )
        ],
    )
    (parsed,) = build_sections(tree)
    assert parsed.section.table_headers == ("Pressure / min", "Pressure / max")
    assert parsed.section.table_rows == (("1 bar", "9 bar"),)


def test_header_only_table_stays_text() -> None:
    tree = DocumentTree(
        title="t", format="md", nodes=[TreeNode(type="table", cells=[["Only", "Header"]])]
    )
    (parsed,) = build_sections(tree)
    assert parsed.table_ref is None
    assert parsed.section.paragraphs == ("Only | Header",)


def test_chunk_pages_come_from_parser_pages() -> None:
    path = ("Ops",)
    tree = DocumentTree(
        title="t",
        format="pdf",
        nodes=[
            _p("Start the pump slowly.", path, 2),
            _p("Check the gauge reading.", path, 3),
            _p("Record the value.", path, 3),
        ],
    )
    sections = [p.section for p in build_sections(tree)]

    result = chunk_document(sections, document_title="t", child_max_tokens=7)
    spans = [(c.text, c.page_start, c.page_end) for c in result.children]
    assert spans == [
        ("Start the pump slowly.", 2, 2),
        ("Check the gauge reading. Record the value.", 3, 3),
    ]
    assert (result.parents[0].page_start, result.parents[0].page_end) == (2, 3)

    # A chunk that packs sentences from two pages reports the whole span.
    wide = chunk_document(sections, document_title="t", child_max_tokens=8)
    assert (wide.children[0].page_start, wide.children[0].page_end) == (2, 3)
