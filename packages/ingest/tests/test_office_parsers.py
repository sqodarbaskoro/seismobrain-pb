"""
File: test_office_parsers.py
Description: Structure-preserving DOCX/PPTX/XLSX/ODT/HTML/Markdown parsing (FR-PARSE-*)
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

import pytest

from seismobrain_ingest import office_parsers
from seismobrain_ingest.office_parsers import OfficeParseError
from seismobrain_ingest.parsers_p1 import build_p1_registry

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
P = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
REL = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'
X = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def _zip(parts: dict[str, str] | dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in parts.items():
            zf.writestr(name, content)
    return buf.getvalue()


def _wp(text: str, style: str | None = None, extra: str = "") -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{ppr}<w:r>{extra}<w:t>{text}</w:t></w:r></w:p>"


def _docx(body: str, *, title: str | None = None) -> bytes:
    styles = (
        f"<w:styles {W}>"
        # Localised style id (German Word); the name is what marks it a heading.
        '<w:style w:type="paragraph" w:styleId="Berschrift1"><w:name w:val="heading 1"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="MyH2">'
        '<w:name w:val="Custom Sub"/><w:basedOn w:val="Heading2"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Caption"><w:name w:val="caption"/></w:style>'
        "</w:styles>"
    )
    parts = {
        "word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>",
        "word/styles.xml": styles,
    }
    if title:
        parts["docProps/core.xml"] = (
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/'
            'metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f"<dc:title>{title}</dc:title></cp:coreProperties>"
        )
    return _zip(parts)


def _tr(cells: list[str], header: bool = False) -> str:
    trpr = "<w:trPr><w:tblHeader/></w:trPr>" if header else ""
    tcs = "".join(f"<w:tc>{_wp(c)}</w:tc>" for c in cells)
    return f"<w:tr>{trpr}{tcs}</w:tr>"


def test_docx_keeps_headings_tables_captions_and_pages() -> None:
    body = (
        _wp("Pump Manual", "Berschrift1")
        + _wp("General description of the pump.")
        + _wp("Limits", "MyH2")
        + _wp("Table 2 - Operating limits", "Caption")
        + "<w:tbl>"
        + _tr(["Parameter", "Max"], header=True)
        + _tr(["Pressure", "250 bar"])
        + _tr(["Temperature", "80 C"])
        + "</w:tbl>"
        + _wp("Exceeding limits voids the warranty.", extra="<w:lastRenderedPageBreak/>")
    )
    tree = build_p1_registry().parse("pump.docx", _docx(body, title="Pump P-100 Manual"))

    assert tree.title == "Pump P-100 Manual"
    sections = [n for n in tree.nodes if n.type == "section"]
    assert [s.heading_path for s in sections] == [
        ("Pump Manual",),
        ("Pump Manual", "Limits"),
    ]
    caption = next(n for n in tree.nodes if n.type == "caption")
    assert caption.text == "Table 2 - Operating limits"
    table = next(n for n in tree.nodes if n.type == "table")
    assert table.cells == [["Parameter", "Max"], ["Pressure", "250 bar"], ["Temperature", "80 C"]]
    assert table.header_rows == 1
    assert table.heading_path == ("Pump Manual", "Limits")
    last = tree.nodes[-1]
    assert last.text == "Exceeding limits voids the warranty."
    assert last.attrs["page"] == "2"
    assert tree.nodes[0].attrs["page"] == "1"


def test_docx_without_rendered_page_breaks_reports_no_pages() -> None:
    tree = build_p1_registry().parse("gen.docx", _docx(_wp("Generated text only.")))
    assert tree.nodes[0].text == "Generated text only."
    assert "page" not in tree.nodes[0].attrs


def test_docx_with_dtd_is_refused_not_parsed() -> None:
    evil = (
        '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]>'
        f"<w:document {W}><w:body>{_wp('&a;')}</w:body></w:document>"
    )
    with pytest.raises(OfficeParseError, match="DTD"):
        build_p1_registry().parse("evil.docx", _zip({"word/document.xml": evil}))


def test_oversized_part_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(office_parsers, "MAX_PART_BYTES", 64)
    data = _docx(_wp("x" * 200))
    with pytest.raises(OfficeParseError, match="exceeds"):
        build_p1_registry().parse("big.docx", data)


def _slide(title: str, body: list[str], table: list[list[str]] | None = None) -> str:
    def sp(texts: list[str], ph: str | None) -> str:
        nv = f'<p:nvSpPr><p:nvPr><p:ph type="{ph}"/></p:nvPr></p:nvSpPr>' if ph else ""
        paras = "".join(f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>" for t in texts)
        return f"<p:sp>{nv}<p:txBody>{paras}</p:txBody></p:sp>"

    frame = ""
    if table:
        rows = "".join(
            "<a:tr>"
            + "".join(f"<a:tc><a:txBody><a:p><a:r><a:t>{c}</a:t></a:r></a:p></a:txBody></a:tc>"
                      for c in row)
            + "</a:tr>"
            for row in table
        )
        frame = f"<p:graphicFrame><a:graphic><a:graphicData><a:tbl>{rows}</a:tbl>" \
                "</a:graphicData></a:graphic></p:graphicFrame>"
    return (
        f"<p:sld {P} {A}><p:cSld><p:spTree>"
        f"{sp([title], 'title')}{sp(body, None)}{frame}"
        "</p:spTree></p:cSld></p:sld>"
    )


def test_pptx_slides_follow_presentation_order_with_titles_tables_and_notes() -> None:
    parts = {
        "ppt/presentation.xml": (
            f"<p:presentation {P} {R}><p:sldIdLst>"
            '<p:sldId id="256" r:id="rId2"/><p:sldId id="257" r:id="rId1"/>'
            "</p:sldIdLst></p:presentation>"
        ),
        "ppt/_rels/presentation.xml.rels": (
            f"<Relationships {REL}>"
            '<Relationship Id="rId1" Type="slide" Target="slides/slide1.xml"/>'
            '<Relationship Id="rId2" Type="slide" Target="slides/slide2.xml"/>'
            "</Relationships>"
        ),
        "ppt/slides/slide1.xml": _slide(
            "Torque values", ["Use a calibrated wrench."], [["Bolt", "Nm"], ["M8", "25"]]
        ),
        "ppt/slides/slide2.xml": _slide("Overview", ["Agenda for the session."]),
        "ppt/slides/_rels/slide2.xml.rels": (
            f"<Relationships {REL}>"
            '<Relationship Id="rId9" Type="notesSlide" Target="../notesSlides/notesSlide1.xml"/>'
            "</Relationships>"
        ),
        "ppt/notesSlides/notesSlide1.xml": (
            f"<p:notes {P} {A}><p:cSld><p:spTree>"
            '<p:sp><p:nvSpPr><p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr></p:sp>'
            '<p:sp><p:nvSpPr><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
            "<p:txBody><a:p><a:r><a:t>Mention the recall.</a:t></a:r></a:p></p:txBody></p:sp>"
            "</p:spTree></p:cSld></p:notes>"
        ),
    }
    tree = build_p1_registry().parse("deck.pptx", _zip(parts))
    sections = [n for n in tree.nodes if n.type == "section"]
    assert [s.text for s in sections] == ["Slide 1: Overview", "Slide 2: Torque values"]
    notes = [n for n in tree.nodes if n.text.startswith("Speaker notes:")]
    assert [n.text for n in notes] == ["Speaker notes: Mention the recall."]
    assert notes[0].attrs["page"] == "1"
    table = next(n for n in tree.nodes if n.type == "table")
    assert table.cells == [["Bolt", "Nm"], ["M8", "25"]]
    assert table.heading_path == ("Slide 2: Torque values",)
    assert table.attrs["page"] == "2"


def test_xlsx_sheets_become_tables_with_shared_and_inline_strings() -> None:
    parts = {
        "xl/workbook.xml": (
            f'<workbook {X} {R}><sheets><sheet name="Parts" sheetId="1" r:id="rId1"/>'
            "</sheets></workbook>"
        ),
        "xl/_rels/workbook.xml.rels": (
            f"<Relationships {REL}>"
            '<Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/>'
            "</Relationships>"
        ),
        "xl/sharedStrings.xml": (
            f"<sst {X}><si><t>Part</t></si><si><t>Qty</t></si>"
            "<si><r><t>Seal </t></r><r><t>kit</t></r></si></sst>"
        ),
        "xl/worksheets/sheet1.xml": (
            f"<worksheet {X}><sheetData>"
            '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="s"><v>1</v></c></row>'
            '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="C2"><v>4</v></c></row>'
            '<row r="3"><c r="A3" t="inlineStr"><is><t>O-ring</t></is></c>'
            '<c r="B3" t="b"><v>1</v></c><c r="C3"><v>12</v></c></row>'
            "</sheetData></worksheet>"
        ),
    }
    tree = build_p1_registry().parse("parts.xlsx", _zip(parts))
    table = next(n for n in tree.nodes if n.type == "table")
    assert table.heading_path == ("Sheet: Parts",)
    assert table.cells == [
        ["Part", "", "Qty"],
        ["Seal kit", "", "4"],
        ["O-ring", "TRUE", "12"],
    ]


def test_odt_headings_lists_and_tables() -> None:
    office = 'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
    text = 'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"'
    table = 'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"'
    content = (
        f"<office:document-content {office} {text} {table}><office:body><office:text>"
        '<text:h text:outline-level="1">Setup</text:h>'
        "<text:p>Unpack<text:s text:c=\"2\"/>the unit.</text:p>"
        '<text:h text:outline-level="2">Wiring</text:h>'
        "<text:list><text:list-item><text:p>Connect L1.</text:p></text:list-item></text:list>"
        "<table:table><table:table-header-rows><table:table-row>"
        "<table:table-cell><text:p>Wire</text:p></table:table-cell>"
        "<table:table-cell><text:p>Colour</text:p></table:table-cell>"
        "</table:table-row></table:table-header-rows>"
        "<table:table-row><table:table-cell><text:p>L1</text:p></table:table-cell>"
        "<table:table-cell><text:p>Brown</text:p></table:table-cell></table:table-row>"
        "</table:table></office:text></office:body></office:document-content>"
    )
    tree = build_p1_registry().parse("setup.odt", _zip({"content.xml": content}))
    paragraphs = [(n.text, n.heading_path) for n in tree.nodes if n.type == "paragraph"]
    # <text:s c="2"/> spaces are collapsed like any other run of whitespace.
    assert ("Unpack the unit.", ("Setup",)) in paragraphs
    assert ("Connect L1.", ("Setup", "Wiring")) in paragraphs
    table_node = next(n for n in tree.nodes if n.type == "table")
    assert table_node.cells == [["Wire", "Colour"], ["L1", "Brown"]]
    assert table_node.header_rows == 1


def test_html_headings_tables_and_skipped_scripts() -> None:
    html = (
        b"<html><head><title>Valve Guide</title><script>var x = 'ignore me';</script></head>"
        b"<body><h1>Valves</h1><p>Inspect monthly.</p><h2>Specs</h2>"
        b"<table><tr><th>Size</th><th>Torque</th></tr><tr><td>DN50</td><td>40 Nm</td></tr>"
        b"</table><div>After &amp; table</div></body></html>"
    )
    tree = build_p1_registry().parse("valves.html", html)
    assert tree.title == "Valve Guide"
    assert all("ignore me" not in n.text for n in tree.nodes)
    paragraph = next(n for n in tree.nodes if n.text == "Inspect monthly.")
    assert paragraph.heading_path == ("Valves",)
    table = next(n for n in tree.nodes if n.type == "table")
    assert table.cells == [["Size", "Torque"], ["DN50", "40 Nm"]]
    assert table.heading_path == ("Valves", "Specs")
    assert any(n.text == "After & table" for n in tree.nodes)


def test_markdown_table_rows_form_one_table_without_separator_paragraph() -> None:
    md = b"# Parts\n\n| Part | Qty |\n|---|---:|\n| Seal | 2 |\n| Ring | 4 |\n\nAfter.\n"
    tree = build_p1_registry().parse("parts.md", md)
    tables = [n for n in tree.nodes if n.type == "table"]
    assert len(tables) == 1
    assert tables[0].cells == [["Part", "Qty"], ["Seal", "2"], ["Ring", "4"]]
    assert tables[0].header_rows == 1
    assert not any("---" in n.text for n in tree.nodes)


def test_malformed_office_xml_falls_back_to_flat_text() -> None:
    data = _zip({"word/document.xml": "<w:p><w:t>Loose text</w:t></w:p>"})
    tree = build_p1_registry().parse("broken.docx", data)
    assert tree.parser_version.endswith("-flat")
    assert any("Loose text" in n.text for n in tree.nodes)


def _xlsx(sheet_cells: str) -> bytes:
    return _zip(
        {
            "xl/workbook.xml": (
                f'<workbook {X} {R}><sheets><sheet name="S" sheetId="1" r:id="rId1"/>'
                "</sheets></workbook>"
            ),
            "xl/_rels/workbook.xml.rels": (
                f"<Relationships {REL}>"
                '<Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/>'
                "</Relationships>"
            ),
            "xl/worksheets/sheet1.xml": (
                f"<worksheet {X}><sheetData>{sheet_cells}</sheetData></worksheet>"
            ),
        }
    )


def test_xlsx_cell_reference_beyond_excel_limit_is_ignored_not_allocated() -> None:
    cells = (
        '<row r="1"><c r="A1" t="inlineStr"><is><t>Head</t></is></c>'
        '<c r="XFD1" t="inlineStr"><is><t>Last</t></is></c>'
        '<c r="ZZZZZZZZZZZZ1" t="inlineStr"><is><t>bomb</t></is></c></row>'
        '<row r="2"><c r="A2" t="inlineStr"><is><t>a</t></is></c>'
        '<c r="XFD2" t="inlineStr"><is><t>z</t></is></c></row>'
    )
    tree = build_p1_registry().parse("wide.xlsx", _xlsx(cells))
    table = next(n for n in tree.nodes if n.type == "table")
    # Only columns holding data are kept (A and XFD); the out-of-range cell is dropped.
    assert table.cells == [["Head", "Last"], ["a", "z"]]


def test_odt_huge_space_count_does_not_allocate() -> None:
    office = 'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
    text = 'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"'
    content = (
        f"<office:document-content {office} {text}><office:body><office:text>"
        '<text:p>a<text:s text:c="4000000000"/>b</text:p>'
        "</office:text></office:body></office:document-content>"
    )
    tree = build_p1_registry().parse("s.odt", _zip({"content.xml": content}))
    assert tree.nodes[0].text == "a b"


def test_package_total_size_and_part_count_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    slides = {f"ppt/slides/slide{i}.xml": _slide(f"T{i}", ["x" * 400]) for i in range(1, 6)}
    monkeypatch.setattr(office_parsers, "MAX_PACKAGE_BYTES", 1500)
    with pytest.raises(OfficeParseError, match="expands beyond"):
        build_p1_registry().parse("deck.pptx", _zip(slides))
    monkeypatch.setattr(office_parsers, "MAX_PACKAGE_BYTES", 10**9)
    monkeypatch.setattr(office_parsers, "MAX_PACKAGE_PARTS", 3)
    with pytest.raises(OfficeParseError, match="more than 3 parts"):
        build_p1_registry().parse("deck.pptx", _zip(slides))


def test_utf16_document_with_dtd_is_refused() -> None:
    evil = (
        '<?xml version="1.0" encoding="UTF-16"?>'
        '<!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
        f"<w:document {W}><w:body>{_wp('&b;')}</w:body></w:document>"
    ).encode("utf-16")
    assert b"<!DOCTYPE" not in evil  # a byte search would have missed it
    with pytest.raises(OfficeParseError, match="DTD"):
        build_p1_registry().parse("evil.docx", _zip({"word/document.xml": evil}))
