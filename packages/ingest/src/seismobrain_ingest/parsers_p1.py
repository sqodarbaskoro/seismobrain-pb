"""
File: parsers_p1.py
Description: P1 parsers for PPTX/XLSX/RTF/ODT/HTML (FR-PARSE-07)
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
from html.parser import HTMLParser
from pathlib import PurePosixPath

from seismobrain_ingest.document_tree import DocumentTree, TreeNode
from seismobrain_ingest.office_parsers import OdtParser, PptxParser, XlsxParser
from seismobrain_ingest.parser_plugins import ParserRegistry
from seismobrain_ingest.parsers_p0 import build_p0_registry


def build_p1_registry() -> ParserRegistry:
    registry = build_p0_registry()
    registry.register(_HtmlParser())
    registry.register(_RtfParser())
    registry.register(PptxParser())
    registry.register(XlsxParser())
    registry.register(OdtParser())
    return registry


_HTML_SKIP = frozenset({"script", "style", "noscript", "template", "svg", "head"})
_HTML_BLOCK = frozenset(
    {
        "p", "div", "li", "dt", "dd", "pre", "blockquote", "section", "article",
        "header", "footer", "main", "aside", "nav", "figure", "figcaption", "caption",
        "address", "ul", "ol", "dl", "br", "hr", "form", "fieldset",
    }
)


class _HtmlTreeBuilder(HTMLParser):
    """Headings h1-h6 open a heading path; block elements end a paragraph; the
    outermost <table> becomes a table node (nested tables flow into their cell)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.nodes: list[TreeNode] = []
        self.title = ""
        self._stack: list[str] = []
        self._buf: list[str] = []
        self._skip = 0
        self._in_title = False
        self._heading_level: int | None = None
        self._table_depth = 0
        self._rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._header_rows = 0
        self._row_is_header = False

    def _flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        self._buf = []
        if not text:
            return
        if self._heading_level is not None:
            del self._stack[self._heading_level - 1 :]
            self._stack.append(text)
            self.nodes.append(
                TreeNode(
                    type="section",
                    text=text,
                    level=self._heading_level,
                    heading_path=tuple(self._stack),
                )
            )
        else:
            self.nodes.append(
                TreeNode(type="paragraph", text=text, heading_path=tuple(self._stack))
            )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
            return
        if tag in _HTML_SKIP:
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "table":
            self._table_depth += 1
            if self._table_depth == 1:
                self._flush()
                self._rows, self._header_rows = [], 0
            return
        if self._table_depth == 1:
            if tag == "tr":
                self._row, self._row_is_header = [], True
            elif tag in {"td", "th"} and self._row is not None:
                self._cell = []
                if tag == "td":
                    self._row_is_header = False
            return
        if self._table_depth:
            return
        if re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self._heading_level = int(tag[1])
        elif tag in _HTML_BLOCK:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
            return
        if tag in _HTML_SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag == "table" and self._table_depth:
            self._table_depth -= 1
            if self._table_depth == 0:
                self._end_table()
            return
        if self._table_depth == 1:
            if tag in {"td", "th"} and self._cell is not None and self._row is not None:
                self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
                self._cell = None
            elif tag == "tr" and self._row is not None:
                if self._row_is_header and self._header_rows == len(self._rows):
                    self._header_rows += 1
                self._rows.append(self._row)
                self._row = None
            return
        if self._table_depth:
            return
        if re.fullmatch(r"h[1-6]", tag) and self._heading_level is not None:
            self._flush()
            self._heading_level = None
        elif tag in _HTML_BLOCK:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return
        if self._skip:
            return
        if self._table_depth:
            if self._cell is not None:
                self._cell.append(data)
            return
        self._buf.append(data)

    def _end_table(self) -> None:
        rows = [row for row in self._rows if any(cell for cell in row)]
        self._rows = []
        if not rows:
            return
        width = max(len(row) for row in rows)
        cells = [row + [""] * (width - len(row)) for row in rows]
        if len(cells) == 1:
            self.nodes.append(
                TreeNode(
                    type="paragraph",
                    text=" | ".join(c for c in cells[0] if c),
                    heading_path=tuple(self._stack),
                )
            )
            return
        self.nodes.append(
            TreeNode(
                type="table",
                cells=cells,
                header_rows=max(1, min(self._header_rows, len(cells))),
                heading_path=tuple(self._stack),
            )
        )

    def finish(self) -> None:
        self.close()
        if self._table_depth:
            self._table_depth = 0
            self._end_table()
        self._flush()


def _decode_html(data: bytes) -> str:
    head = data[:2048].decode("ascii", errors="ignore")
    declared = re.search(r"charset=[\"']?([A-Za-z0-9_-]+)", head)
    for encoding in (declared.group(1) if declared else None, "utf-8"):
        if not encoding:
            continue
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("cp1252", errors="replace")


class _HtmlParser:
    formats = frozenset({"html", "htm"})

    def parse(self, filename: str, data: bytes) -> DocumentTree:
        builder = _HtmlTreeBuilder()
        builder.feed(_decode_html(data))
        builder.finish()
        title = re.sub(r"\s+", " ", builder.title).strip()
        return DocumentTree(
            title=title or PurePosixPath(filename).stem,
            format="html",
            nodes=builder.nodes,
            parser_version="p1-2",
        )


class _RtfParser:
    formats = frozenset({"rtf"})

    def parse(self, filename: str, data: bytes) -> DocumentTree:
        raw = data.decode("latin-1", errors="replace")
        text = re.sub(r"\\[a-z]+\d* ?", "", raw)
        text = text.replace("{", "").replace("}", "")
        text = re.sub(r"\s+", " ", text).strip()
        return DocumentTree(
            title=PurePosixPath(filename).stem,
            format="rtf",
            nodes=[TreeNode(type="paragraph", text=text)],
            parser_version="p1-1",
        )
