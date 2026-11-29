"""
File: office_parsers.py
Description: Structure-preserving DOCX/PPTX/XLSX/ODT parsers on the standard library (FR-PARSE-*)
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-11-29
Modified: 2026-11-29
Version: 0.1.0
Copyright: © 2026 Sri Yanto Qodarbaskoro

Each parser emits typed `TreeNode`s (section / paragraph / caption / table) with a
heading path and, where the format records it, the source page in `attrs["page"]`.
This replaces stubs that joined a whole file into one paragraph, which threw away
the section structure that chunk headers and citations are built from.

Only `xml.etree` and `zipfile` are used. Element tags are matched by local name so
Transitional and Strict OOXML namespaces both work.
"""

from __future__ import annotations

import io
import posixpath
import re
import zipfile
from collections.abc import Iterator
from html import unescape as html_unescape
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET
from xml.parsers import expat

from seismobrain_ingest.document_tree import DocumentTree, TreeNode

# A legitimate Office part is far below this; a zip bomb is not.
MAX_PART_BYTES = 128 * 1024 * 1024
# Budget for everything read from one package: per-part limits alone let a small
# upload declare hundreds of large, highly compressible parts.
MAX_PACKAGE_BYTES = 256 * 1024 * 1024
MAX_PACKAGE_PARTS = 5000
# Excel's last column is XFD (16384); references beyond it are not real cells.
MAX_XLSX_COLUMNS = 16384

PARSER_VERSION = "office-1"


class OfficeParseError(ValueError):
    """The package is malformed or exceeds safety limits."""


class MalformedXmlError(OfficeParseError):
    """A part is not well-formed XML; parsers fall back to flat text extraction."""


# --- package + XML helpers ------------------------------------------------------------


def _local(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _attr(el: ET.Element, name: str) -> str | None:
    """Attribute by local name, ignoring namespace (w:val, val, r:embed …)."""
    for key, value in el.attrib.items():
        if _local(key) == name:
            return value
    return None


def _rel_attr(el: ET.Element, name: str) -> str | None:
    """Namespaced attribute only — e.g. `r:id` on <p:sldId>, which also has a plain `id`."""
    for key, value in el.attrib.items():
        if key.startswith("{") and _local(key) == name:
            return value
    return None


def _children(el: ET.Element, name: str) -> Iterator[ET.Element]:
    return (child for child in el if _local(child.tag) == name)


def _first(el: ET.Element, name: str) -> ET.Element | None:
    return next((d for d in el.iter() if _local(d.tag) == name), None)


def _reject_dtd(data: bytes, name: str) -> None:
    """Office parts never need a DTD. Refusing any document type declaration rules out
    entity-expansion attacks whatever the expat version. Expat decodes first, so this
    holds for UTF-16 and other encodings a byte search would miss."""

    def deny(*_args: object) -> None:
        raise OfficeParseError(f"{name} declares a DTD")

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = deny
    parser.EntityDeclHandler = deny
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        parser.Parse(data, True)
    except expat.ExpatError:
        pass  # Not well-formed: reported (and handled) by the real parse.


class _Package:
    def __init__(self, data: bytes) -> None:
        try:
            self._zip = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise OfficeParseError("not a zip package") from exc
        infos = self._zip.infolist()
        if len(infos) > MAX_PACKAGE_PARTS:
            raise OfficeParseError(f"package has more than {MAX_PACKAGE_PARTS} parts")
        # Declared sizes can lie, so actual bytes read are also counted in read().
        if sum(info.file_size for info in infos) > MAX_PACKAGE_BYTES:
            raise OfficeParseError(f"package expands beyond {MAX_PACKAGE_BYTES} bytes")
        self._names = {info.filename for info in infos}
        self._bytes_read = 0

    def has(self, name: str) -> bool:
        return name in self._names

    def names(self) -> set[str]:
        return self._names

    def read(self, name: str) -> bytes:
        info = self._zip.getinfo(name)
        if info.file_size > MAX_PART_BYTES:
            raise OfficeParseError(f"{name} exceeds {MAX_PART_BYTES} bytes")
        with self._zip.open(info) as handle:
            data = handle.read(MAX_PART_BYTES + 1)
        if len(data) > MAX_PART_BYTES:
            raise OfficeParseError(f"{name} exceeds {MAX_PART_BYTES} bytes")
        self._bytes_read += len(data)
        if self._bytes_read > MAX_PACKAGE_BYTES:
            raise OfficeParseError(f"package expands beyond {MAX_PACKAGE_BYTES} bytes")
        return data

    def xml(self, name: str) -> ET.Element | None:
        if name not in self._names:
            return None
        data = self.read(name)
        _reject_dtd(data, name)
        try:
            return ET.fromstring(data)
        except ET.ParseError as exc:
            raise MalformedXmlError(f"{name} is not well-formed XML") from exc

    def rels(self, part: str) -> dict[str, str]:
        """Relationship id -> resolved part name for `part`."""
        folder, base = posixpath.split(part)
        root = self.xml(posixpath.join(folder, "_rels", f"{base}.rels"))
        out: dict[str, str] = {}
        if root is None:
            return out
        for rel in root.iter():
            if _local(rel.tag) != "Relationship":
                continue
            rid, target = rel.get("Id"), rel.get("Target")
            if not rid or not target or rel.get("TargetMode") == "External":
                continue
            resolved = (
                target.lstrip("/")
                if target.startswith("/")
                else posixpath.normpath(posixpath.join(folder, target))
            )
            out[rid] = resolved
        return out

    def core_title(self) -> str | None:
        root = self.xml("docProps/core.xml")
        title = _first(root, "title") if root is not None else None
        text = (title.text or "").strip() if title is not None else ""
        return text or None


def _clean(text: str) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", text).strip()


_TAG_RE = re.compile(r"<[^>]+>")
_PARA_END_RE = re.compile(r"</(?:[\w-]+:)?(?:p|h|row|tr|si)>")


def _flat_fallback(
    pkg: _Package, filename: str, fmt: str, parts: list[str]
) -> DocumentTree:
    """Tag-stripped text, one paragraph per XML paragraph/row, for packages whose
    XML is not well-formed. Structure is lost, but the text stays searchable."""
    nodes: list[TreeNode] = []
    for part in parts:
        if not pkg.has(part):
            continue
        xml = pkg.read(part).decode("utf-8", errors="ignore")
        for block in _PARA_END_RE.split(xml):
            text = _clean(html_unescape(_TAG_RE.sub(" ", block)))
            if text:
                nodes.append(TreeNode(type="paragraph", text=text))
    return DocumentTree(
        title=PurePosixPath(filename).stem,
        format=fmt,
        nodes=nodes,
        parser_version=f"{PARSER_VERSION}-flat",
    )


def _parts(pkg: _Package, prefix: str) -> list[str]:
    return sorted(n for n in pkg.names() if n.startswith(prefix) and n.endswith(".xml"))


def _push_heading(stack: list[str], level: int, text: str) -> tuple[str, ...]:
    del stack[max(level - 1, 0) :]
    stack.append(text)
    return tuple(stack)


def _table_node(
    rows: list[list[str]],
    *,
    header_rows: int,
    heading_path: tuple[str, ...],
    attrs: dict[str, str] | None = None,
) -> TreeNode | None:
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        return None
    width = max(len(row) for row in rows)
    cells = [row + [""] * (width - len(row)) for row in rows]
    return TreeNode(
        type="table",
        cells=cells,
        header_rows=max(1, min(header_rows, len(cells))),
        heading_path=heading_path,
        attrs=dict(attrs or {}),
    )


# --- DOCX -----------------------------------------------------------------------------

_HEADING_NAME_RE = re.compile(r"^heading\s*(\d)$", re.IGNORECASE)


def _docx_style_levels(pkg: _Package) -> tuple[dict[str, int], set[str]]:
    """styleId -> heading level (via name "heading N" or outlineLvl, following
    basedOn), plus the ids of caption styles. Style ids are localised by Word
    ("berschrift1"), names are not, so the name is what identifies a heading."""
    root = pkg.xml("word/styles.xml")
    levels: dict[str, int] = {}
    captions: set[str] = set()
    if root is None:
        return levels, captions
    based_on: dict[str, str] = {}
    for style in root.iter():
        if _local(style.tag) != "style" or _attr(style, "type") != "paragraph":
            continue
        style_id = _attr(style, "styleId") or ""
        name_el = next(_children(style, "name"), None)
        name = (_attr(name_el, "val") or "") if name_el is not None else ""
        match = _HEADING_NAME_RE.match(name.strip())
        if match:
            levels[style_id] = int(match.group(1))
        elif name.strip().lower() == "title":
            levels[style_id] = 1
        elif name.strip().lower() == "caption":
            captions.add(style_id)
        else:
            outline = _first(style, "outlineLvl")
            value = _attr(outline, "val") if outline is not None else None
            if value and value.isdigit() and int(value) < 9:
                levels[style_id] = int(value) + 1
        parent = next(_children(style, "basedOn"), None)
        if parent is not None and _attr(parent, "val"):
            based_on[style_id] = _attr(parent, "val") or ""
    for style_id in list(based_on):
        seen: set[str] = set()
        current = style_id
        while current not in levels and current in based_on and current not in seen:
            seen.add(current)
            current = based_on[current]
        if style_id not in levels and current in levels:
            levels[style_id] = levels[current]
    return levels, captions


class DocxParser:
    formats = frozenset({"docx"})

    def parse(self, filename: str, data: bytes) -> DocumentTree:
        try:
            return self._parse(filename, data)
        except MalformedXmlError:
            pkg = _Package(data)
            return _flat_fallback(pkg, filename, "docx", ["word/document.xml"])

    def _parse(self, filename: str, data: bytes) -> DocumentTree:
        pkg = _Package(data)
        raw = pkg.read("word/document.xml") if pkg.has("word/document.xml") else b""
        root = pkg.xml("word/document.xml")
        if root is None:
            raise OfficeParseError("word/document.xml missing")
        levels, caption_styles = _docx_style_levels(pkg)
        # Word writes <w:lastRenderedPageBreak/> where its last layout broke pages.
        # Without any such marker (generated documents), pages are unknown — better
        # a section-only citation than every paragraph cited as page 1.
        paginated = b"lastRenderedPageBreak" in raw or b'type="page"' in raw
        body = _first(root, "body")
        nodes: list[TreeNode] = []
        stack: list[str] = []
        page = 1

        def para_text(p: ET.Element) -> tuple[str, int]:
            nonlocal page
            parts: list[str] = []
            start_page = page
            for el in p.iter():
                tag = _local(el.tag)
                if tag == "t":
                    parts.append(el.text or "")
                elif tag in {"tab", "cr"}:
                    parts.append(" ")
                elif tag == "br":
                    if _attr(el, "type") == "page":
                        page += 1
                        if not "".join(parts).strip():
                            start_page = page
                    parts.append(" ")
                elif tag == "lastRenderedPageBreak":
                    page += 1
                    if not "".join(parts).strip():
                        start_page = page
            return _clean("".join(parts)), start_page

        def walk(container: ET.Element) -> None:
            for el in container:
                tag = _local(el.tag)
                if tag == "sdt":
                    content = next(_children(el, "sdtContent"), None)
                    if content is not None:
                        walk(content)
                elif tag == "p":
                    text, at_page = para_text(el)
                    if not text:
                        continue
                    attrs = {"page": str(at_page)} if paginated else {}
                    style_el = _first(el, "pStyle")
                    style = (_attr(style_el, "val") or "") if style_el is not None else ""
                    level = levels.get(style)
                    if level is None:
                        outline = _first(el, "outlineLvl")
                        value = _attr(outline, "val") if outline is not None else None
                        if value and value.isdigit() and int(value) < 9:
                            level = int(value) + 1
                    if level is not None:
                        path = _push_heading(stack, level, text)
                        nodes.append(
                            TreeNode(
                                type="section",
                                text=text,
                                level=level,
                                heading_path=path,
                                attrs=attrs,
                            )
                        )
                    else:
                        nodes.append(
                            TreeNode(
                                type="caption" if style in caption_styles else "paragraph",
                                text=text,
                                heading_path=tuple(stack),
                                attrs=attrs,
                            )
                        )
                elif tag == "tbl":
                    table_page = page
                    rows: list[list[str]] = []
                    header_rows = 0
                    for tr in _children(el, "tr"):
                        row: list[str] = []
                        for tc in _children(tr, "tc"):
                            cell = " ".join(
                                text for p in tc.iter() if _local(p.tag) == "p"
                                for text in [para_text(p)[0]] if text
                            )
                            row.append(cell)
                        trpr = next(_children(tr, "trPr"), None)
                        if trpr is not None and _first(trpr, "tblHeader") is not None:
                            if header_rows == len(rows):
                                header_rows += 1
                        rows.append(row)
                    node = _table_node(
                        rows,
                        header_rows=header_rows or 1,
                        heading_path=tuple(stack),
                        attrs={"page": str(table_page)} if paginated else None,
                    )
                    if node is not None:
                        nodes.append(node)

        if body is not None:
            walk(body)
        return DocumentTree(
            title=pkg.core_title() or PurePosixPath(filename).stem,
            format="docx",
            nodes=nodes,
            parser_version=PARSER_VERSION,
        )


# --- PPTX -----------------------------------------------------------------------------


def _pptx_slide_parts(pkg: _Package) -> list[str]:
    """Slides in presentation order (sldIdLst), falling back to slideN numbering."""
    root = pkg.xml("ppt/presentation.xml")
    rels = pkg.rels("ppt/presentation.xml")
    ordered: list[str] = []
    if root is not None:
        for sld in root.iter():
            if _local(sld.tag) == "sldId":
                rid = _rel_attr(sld, "id")
                if rid and rels.get(rid) and pkg.has(rels[rid]):
                    ordered.append(rels[rid])
    if ordered:
        return ordered

    def number(name: str) -> int:
        match = re.search(r"(\d+)\.xml$", name)
        return int(match.group(1)) if match else 0

    return sorted(
        (n for n in pkg.names() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
        key=number,
    )


def _shape_paragraphs(shape: ET.Element) -> list[str]:
    out: list[str] = []
    for p in shape.iter():
        if _local(p.tag) != "p":
            continue
        text = _clean(
            "".join(
                (t.text or "") if _local(t.tag) == "t" else " "
                for t in p.iter()
                if _local(t.tag) in {"t", "br"}
            )
        )
        if text:
            out.append(text)
    return out


def _placeholder_type(shape: ET.Element) -> str | None:
    ph = _first(shape, "ph")
    if ph is None:
        return None
    return _attr(ph, "type") or "body"


class PptxParser:
    formats = frozenset({"pptx"})

    def parse(self, filename: str, data: bytes) -> DocumentTree:
        try:
            return self._parse(filename, data)
        except MalformedXmlError:
            pkg = _Package(data)
            return _flat_fallback(pkg, filename, "pptx", _parts(pkg, "ppt/slides/"))

    def _parse(self, filename: str, data: bytes) -> DocumentTree:
        pkg = _Package(data)
        nodes: list[TreeNode] = []
        for number, part in enumerate(_pptx_slide_parts(pkg), start=1):
            root = pkg.xml(part)
            if root is None:
                continue
            title = ""
            body_nodes: list[TreeNode] = []
            for el in root.iter():
                tag = _local(el.tag)
                if tag == "sp":
                    paragraphs = _shape_paragraphs(el)
                    if _placeholder_type(el) in {"title", "ctrTitle"} and not title:
                        title = " ".join(paragraphs)
                        continue
                    body_nodes.extend(
                        TreeNode(type="paragraph", text=text) for text in paragraphs
                    )
                elif tag == "tbl":
                    rows = [
                        [" ".join(_shape_paragraphs(tc)) for tc in _children(tr, "tc")]
                        for tr in _children(el, "tr")
                    ]
                    node = _table_node(rows, header_rows=1, heading_path=())
                    if node is not None:
                        body_nodes.append(node)
            notes = self._notes(pkg, part)
            label = f"Slide {number}: {title}" if title else f"Slide {number}"
            path = (label,)
            attrs = {"page": str(number), "slide": str(number)}
            if not title and not body_nodes and not notes:
                continue
            nodes.append(
                TreeNode(type="section", text=label, level=1, heading_path=path, attrs=attrs)
            )
            for node in body_nodes:
                node.heading_path = path
                node.attrs = {**node.attrs, **attrs}
                nodes.append(node)
            nodes.extend(
                TreeNode(
                    type="paragraph",
                    text=f"Speaker notes: {text}",
                    heading_path=path,
                    attrs=attrs,
                )
                for text in notes
            )
        return DocumentTree(
            title=pkg.core_title() or PurePosixPath(filename).stem,
            format="pptx",
            nodes=nodes,
            parser_version=PARSER_VERSION,
        )

    @staticmethod
    def _notes(pkg: _Package, slide_part: str) -> list[str]:
        notes_part = next(
            (t for t in pkg.rels(slide_part).values() if "notesSlide" in t), None
        )
        root = pkg.xml(notes_part) if notes_part else None
        if root is None:
            return []
        out: list[str] = []
        for shape in root.iter():
            # Only the body placeholder holds the notes; others are the slide
            # thumbnail, slide number and header/footer fields.
            if _local(shape.tag) == "sp" and _placeholder_type(shape) == "body":
                out.extend(_shape_paragraphs(shape))
        return out


# --- XLSX -----------------------------------------------------------------------------

_CELL_REF_RE = re.compile(r"^([A-Z]+)\d*$")


def _column_index(ref: str | None, fallback: int) -> int | None:
    """Zero-based column of a cell reference ("C7" -> 2); None beyond Excel's limit."""
    match = _CELL_REF_RE.match(ref or "")
    if not match:
        return fallback if fallback < MAX_XLSX_COLUMNS else None
    letters = match.group(1)
    if len(letters) > 3:
        return None
    index = 0
    for char in letters:
        index = index * 26 + (ord(char) - ord("A") + 1)
    return index - 1 if index <= MAX_XLSX_COLUMNS else None


def _xlsx_shared_strings(pkg: _Package) -> list[str]:
    root = pkg.xml("xl/sharedStrings.xml")
    if root is None:
        return []
    out: list[str] = []
    for si in _children(root, "si"):
        # rPh holds phonetic guides (furigana); its <t> is not cell text.
        parts = [
            t.text or ""
            for child in si
            if _local(child.tag) != "rPh"
            for t in child.iter()
            if _local(t.tag) == "t"
        ]
        out.append("".join(parts))
    return out


class XlsxParser:
    formats = frozenset({"xlsx"})

    def parse(self, filename: str, data: bytes) -> DocumentTree:
        try:
            return self._parse(filename, data)
        except MalformedXmlError:
            pkg = _Package(data)
            parts = ["xl/sharedStrings.xml", *_parts(pkg, "xl/worksheets/")]
            return _flat_fallback(pkg, filename, "xlsx", parts)

    def _parse(self, filename: str, data: bytes) -> DocumentTree:
        pkg = _Package(data)
        shared = _xlsx_shared_strings(pkg)
        workbook = pkg.xml("xl/workbook.xml")
        rels = pkg.rels("xl/workbook.xml")
        sheets: list[tuple[str, str]] = []
        if workbook is not None:
            for sheet in workbook.iter():
                if _local(sheet.tag) != "sheet":
                    continue
                rid = _rel_attr(sheet, "id")
                part = rels.get(rid or "")
                if part and pkg.has(part):
                    sheets.append((_attr(sheet, "name") or part, part))
        nodes: list[TreeNode] = []
        for name, part in sheets:
            root = pkg.xml(part)
            if root is None:
                continue
            sparse_rows: list[dict[int, str]] = []
            for row in root.iter():
                if _local(row.tag) != "row":
                    continue
                values: dict[int, str] = {}
                for position, cell in enumerate(_children(row, "c")):
                    column = _column_index(_attr(cell, "r"), position)
                    value = self._cell_value(cell, shared) if column is not None else ""
                    if value and column is not None:
                        values[column] = value
                if values:
                    sparse_rows.append(values)
            # Keep only columns that hold data: a sheet with values in A and XFD
            # becomes two columns, not 16384 mostly empty ones per row.
            used = sorted({column for values in sparse_rows for column in values})
            rows = [[values.get(column, "") for column in used] for values in sparse_rows]
            path = (f"Sheet: {name}",)
            nodes.append(TreeNode(type="section", text=path[0], level=1, heading_path=path))
            node = _table_node(rows, header_rows=1, heading_path=path, attrs={"sheet": name})
            if node is not None:
                nodes.append(node)
        return DocumentTree(
            title=pkg.core_title() or PurePosixPath(filename).stem,
            format="xlsx",
            nodes=nodes,
            parser_version=PARSER_VERSION,
        )

    @staticmethod
    def _cell_value(cell: ET.Element, shared: list[str]) -> str:
        kind = _attr(cell, "t")
        if kind == "inlineStr":
            return _clean("".join(t.text or "" for t in cell.iter() if _local(t.tag) == "t"))
        v = next(_children(cell, "v"), None)
        raw = (v.text or "").strip() if v is not None else ""
        if kind == "s":
            try:
                return _clean(shared[int(raw)])
            except (ValueError, IndexError):
                return ""
        if kind == "b":
            return "TRUE" if raw == "1" else "FALSE" if raw == "0" else raw
        # Numbers (dates are serial numbers — their display format lives in
        # styles.xml and is not applied here), formula results, errors.
        return raw


# --- ODT ------------------------------------------------------------------------------


def _odf_text(el: ET.Element) -> str:
    parts: list[str] = []

    def visit(node: ET.Element) -> None:
        tag = _local(node.tag)
        if tag in {"note", "annotation"}:
            if node.tail:
                parts.append(node.tail)
            return
        if node.text:
            parts.append(node.text)
        if tag == "s":
            # Runs of spaces are collapsed later anyway; one space keeps words apart
            # without letting text:c="4000000000" allocate gigabytes.
            parts.append(" ")
        elif tag in {"tab", "line-break"}:
            parts.append(" ")
        for child in node:
            visit(child)
        if node is not el and node.tail:
            parts.append(node.tail)

    visit(el)
    return _clean("".join(parts))


class OdtParser:
    formats = frozenset({"odt"})

    def parse(self, filename: str, data: bytes) -> DocumentTree:
        try:
            return self._parse(filename, data)
        except MalformedXmlError:
            pkg = _Package(data)
            return _flat_fallback(pkg, filename, "odt", ["content.xml"])

    def _parse(self, filename: str, data: bytes) -> DocumentTree:
        pkg = _Package(data)
        root = pkg.xml("content.xml")
        if root is None:
            raise OfficeParseError("content.xml missing")
        meta = pkg.xml("meta.xml")
        title_el = _first(meta, "title") if meta is not None else None
        title = (title_el.text or "").strip() if title_el is not None else ""
        nodes: list[TreeNode] = []
        stack: list[str] = []

        def walk(container: ET.Element) -> None:
            for el in container:
                tag = _local(el.tag)
                if tag == "h":
                    text = _odf_text(el)
                    if not text:
                        continue
                    level_attr = _attr(el, "outline-level")
                    level = int(level_attr) if level_attr and level_attr.isdigit() else 1
                    path = _push_heading(stack, level, text)
                    nodes.append(
                        TreeNode(type="section", text=text, level=level, heading_path=path)
                    )
                elif tag == "p":
                    text = _odf_text(el)
                    if text:
                        nodes.append(
                            TreeNode(type="paragraph", text=text, heading_path=tuple(stack))
                        )
                elif tag in {"list", "list-item", "section", "list-header"}:
                    walk(el)
                elif tag == "table":
                    rows: list[list[str]] = []
                    header_rows = 0
                    for row_el in el.iter():
                        if _local(row_el.tag) != "table-row":
                            continue
                        row = [
                            _odf_text(cell)
                            for cell in _children(row_el, "table-cell")
                        ]
                        rows.append(row)
                    for group in _children(el, "table-header-rows"):
                        header_rows += sum(
                            1 for r in group.iter() if _local(r.tag) == "table-row"
                        )
                    node = _table_node(
                        rows, header_rows=header_rows or 1, heading_path=tuple(stack)
                    )
                    if node is not None:
                        nodes.append(node)

        body = _first(root, "body")
        if body is not None:
            office_text = next(_children(body, "text"), None)
            if office_text is not None:
                walk(office_text)
        return DocumentTree(
            title=title or PurePosixPath(filename).stem,
            format="odt",
            nodes=nodes,
            parser_version=PARSER_VERSION,
        )
