"""Readers for town ordinance tables (eCode360 attachments) and the Montpelier regulations, on made-up PDFs."""

from __future__ import annotations

import pymupdf

from corpus.ecode_tables import _row_line, parse_attachment
from corpus.udr_sections import parse_udr


def _grid(page, x0, y0, widths, heights):
    """Rules for a table: one rectangle per cell."""
    y = y0
    for h in heights:
        x = x0
        for w in widths:
            page.draw_rect(pymupdf.Rect(x, y, x + w, y + h), color=(0, 0, 0), width=0.7)
            x += w
        y += h


def test_row_line_leads_with_the_first_column_and_folds_spanning_rows():
    names = ["District", "Lot", "Height"]
    assert _row_line(names, ["XA", "2 acres", "30"]) == "XA: Lot: 2 acres; Height: 30"
    assert _row_line(names, ["Widgets", "Widgets", "Widgets"]) == "Widgets"  # a group heading across the table
    assert _row_line(names, ["XB", "", "40 (note 2)"]) == "XB: Height: 40 (note 2)"


def test_attachment_table_with_superscript_notes(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page(width=792, height=612)
    page.insert_text((360, 40), "ZONING", fontsize=8)
    page.insert_text((360, 60), "Table 9", fontsize=12)
    page.insert_text((300, 76), "Table of Widget Sizes", fontsize=12)
    page.insert_text((300, 92), "[Amended 1-2-2003]", fontsize=10)
    widths, heights = [120, 120, 120], [24, 24, 24]
    _grid(page, 100, 110, widths, heights)
    for col, text in enumerate(["District", "Lot Size", "Height"]):
        page.insert_text((106 + 120 * col, 126), text, fontsize=10)
    for row, (d, lot, h) in enumerate([("XA", "2 acres", "30"), ("XB", "1 acre", "40")]):
        y = 150 + 24 * row
        page.insert_text((106, y), d, fontsize=10)
        page.insert_text((226, y), lot, fontsize=10)
        page.insert_text((346, y), h, fontsize=10)
    page.insert_text((358, 172), "5", fontsize=6)  # superscript note marker after "40"
    page.insert_text((100, 240), "1 First note on the left.", fontsize=9)
    page.insert_text((450, 240), "5 Fifth note on the right.", fontsize=9)
    page.insert_text((100, 252), "2 Second note on the left.", fontsize=9)
    path = tmp_path / "table-9.pdf"
    doc.save(path)

    sec = parse_attachment(path, "TOWN-ZONING", "XX-TOWN-ZONING", "999")
    assert (sec.number, sec.title) == ("Table 9", "Table of Widget Sizes")
    assert sec.lines[0] == "[Amended 1-2-2003]"
    assert sec.lines[1] == "XA: Lot Size: 2 acres; Height: 30"
    assert sec.lines[2] == "XB: Lot Size: 1 acre; Height: 40 (note 5)"
    # Two-column notes: the left column first, then the right; the running header is dropped.
    assert sec.lines[3] == "Notes: 1 First note on the left. 2 Second note on the left. 5 Fifth note on the right."
    assert "ZONING" not in sec.text


def test_montpelier_style_sections_subsections_and_terms(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 60), "TABLE OF CONTENTS", fontsize=11)
    page = doc.new_page(width=612, height=792)  # page 2 (the cover is page 1)
    page = doc.new_page(width=612, height=792)
    page.insert_text((400, 40), "PART 9. WIDGETS", fontname="hebo", fontsize=11)
    page.insert_text((400, 52), "Chapter 900. Widget Rules", fontname="hebo", fontsize=10)
    page.insert_text((72, 100), "Section 9001. Widget Sizes", fontname="hebo", fontsize=11)
    page.insert_text((72, 120), "9001.A Purpose. Widgets shall be no larger than", fontsize=11)
    page.insert_text((108, 134), "a breadbox. See 9001.B below.", fontsize=11)
    page.insert_text((90, 154), "An explainer that is not part of the rule.", fontname="heit", fontsize=10)
    page.insert_text((72, 174), "9001.B Each widget shall carry a label.", fontsize=11)
    page.insert_text((72, 740), "MONTPELIER-STYLE REGULATIONS pg. 9-1", fontsize=11)
    page = doc.new_page(width=612, height=792)
    page.insert_text((400, 52), "Chapter 510. Defined Terms", fontname="hebo", fontsize=10)
    page.insert_text((72, 100), "5101.A", fontsize=10)
    page.insert_text((108, 120), "(1)", fontsize=10)
    page.insert_text((130, 120), "WIDGET", fontname="hebo", fontsize=11)
    page.insert_text((175, 120), " means a small device of no fixed purpose.", fontsize=11)
    path = tmp_path / "udr.pdf"
    doc.save(path)

    secs = {(s.number, s.title): s for s in parse_udr(path, "TOWN-ZONING", "XX-TOWN-ZONING")}
    a = secs[("9001.A", "Purpose")]
    assert a.text == "Widgets shall be no larger than a breadbox. See 9001.B below."  # wrapped line, explainer dropped
    assert a.chapter == "Chapter 900. Widget Rules" and a.heading == "Section 9001. Widget Sizes"
    assert secs[("9001.B", "Widget Sizes")].text == "Each widget shall carry a label."  # no run-in title
    term = secs[("5101", "WIDGET")]
    assert term.definition and term.text == "WIDGET means a small device of no fixed purpose."
    assert not any("pg. 9-1" in s.text for s in secs.values())


def _docx(path, body_xml):
    """A minimal Word file whose body is the given XML."""
    import zipfile

    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f"<w:document {ns}><w:body>{body_xml}</w:body></w:document>")
    return path


def _p(style, *runs):
    """A paragraph: runs are text, or (text, 'b') for bold, or (text, 'sup') for superscript."""
    out = []
    for r in runs:
        text, fmt = (r, "") if isinstance(r, str) else r
        pr = {"b": "<w:rPr><w:b/></w:rPr>", "sup": '<w:rPr><w:vertAlign w:val="superscript"/></w:rPr>'}.get(fmt, "")
        out.append(f'<w:r>{pr}<w:t xml:space="preserve">{text}</w:t></w:r>')
    sp = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{sp}{''.join(out)}</w:p>"


def _tbl(rows):
    """A table: each cell is text, or (text, span) for a cell across grid columns, or (text, 'restart'/'cont')."""
    trs = []
    for row in rows:
        tcs = []
        for c in row:
            text, extra = (c, None) if isinstance(c, str) else c
            pr = ""
            if isinstance(extra, int):
                pr = f'<w:tcPr><w:gridSpan w:val="{extra}"/></w:tcPr>'
            elif extra == "restart":
                pr = '<w:tcPr><w:vMerge w:val="restart"/></w:tcPr>'
            elif extra == "cont":
                pr = "<w:tcPr><w:vMerge/></w:tcPr>"
            tcs.append(f"<w:tc>{pr}{_p('', text) if text else '<w:p/>'}</w:tc>")
        trs.append(f"<w:tr>{''.join(tcs)}</w:tr>")
    return f"<w:tbl>{''.join(trs)}</w:tbl>"


def test_municode_docx_sections_terms_use_items_and_tables(tmp_path):
    from corpus.municode_docx import parse_docx

    body = "".join(
        [
            _p("Heading1", "ARTICLE 2 DEFINITIONS"),
            _p("Section", "Section 2-1. Meaning of certain words."),
            _p("List1", "(a) As used in this code:"),
            _p("Paragraph1", ("Widget Yard.", "b"), " A yard for widgets."),
            _p("Paragraph1", ("Blue", "b"), " or ", ("Green Lot.", "b"), " A lot painted blue or green."),
            _p("HistoryNote", "(Text Amd. No. 1, 1-1-2000)"),
            _p("Heading1", "ARTICLE 8 REGULATION OF USES"),
            _p("Section", "TABLE B: USE REGULATIONS"),
            _p("Block1", "Key: A = Allowed, F = Forbidden"),
            _p("Section", "WIDGET USES"),
            _p("Subsect1", "Use Item No. 7A"),
            _p("Block1", "Widget repair shop"),
            _tbl([[("DISTRICT", 3)], ["X", "Y", "Z"], ["A", "F", "A*"]]),
            _p("Heading1", "ARTICLE 13 DIMENSIONAL REQUIREMENTS"),
            _p("Section", "Section 13-1. Table."),
            _p("Heading3", "TABLE B DIMENSIONAL REGULATIONS"),
            _tbl(
                [
                    [("DISTRICT", "restart"), ("HEIGHT", 2)],
                    [("", "cont"), "stories", "feet"],
                    ["X-1", "2", "35"],
                ]
            ),
            _p("Section", "Section 13-2. Setbacks."),
            _p("Block1", "Setbacks are as follows", ("2", "sup"), ":"),
            _tbl([["Below a Height of", "Ratio"], ["40 ft.", "1.0"]]),
        ]
    )
    secs = parse_docx(_docx(tmp_path / "z.docx", body), "TOWN-ZONING", "XX-TOWN-ZONING")
    by = {(s.number, s.title) if s.definition else s.number: s for s in secs}
    assert by[("2-1", "WIDGET YARD")].text == "Widget Yard. A yard for widgets."
    assert ("2-1", "BLUE OR GREEN LOT") in by  # a plain "or" between bold runs stays in the term
    assert "Text Amd" not in " ".join(s.text for s in secs)  # history notes are dropped
    use = by["8 Use Item 7A"]
    assert use.title == "Use Item No. 7A: Widget repair shop"
    assert use.heading == "Article 8 Table B - Widget Uses"
    assert "DISTRICT X: A; Y: F; Z: A*" in use.text
    assert "X-1: HEIGHT stories: 2; HEIGHT feet: 35" in by["13 Table B"].text
    assert by["13-2"].text == "Setbacks are as follows (note 2): Below a Height of | Ratio 40 ft.: 1.0"
    assert by["13-2"].chapter == "Article 13. Dimensional Requirements"
    assert "13-1" not in by  # a section with no text of its own (its table has its own section) is left out


def test_municode_docx_long_table_gets_a_section_per_row(tmp_path):
    from corpus.municode_docx import ROW_SECTIONS_OVER, parse_docx

    rows = [["DISTRICT", "TYPE", "LOT"]] + [["WIDGETS", "WIDGETS", "WIDGETS"]]
    for k in range(ROW_SECTIONS_OVER):
        rows += [[f"X-{k}", "one family", f"{k},000"], ["", "other use", f"{k},500"]]
    body = _p("Heading1", "ARTICLE 13 DIMENSIONAL REQUIREMENTS") + _p("Heading3", "TABLE B DIMENSIONAL") + _tbl(rows)
    secs = {s.number: s for s in parse_docx(_docx(tmp_path / "t.docx", body), "TOWN-ZONING", "XX-TOWN-ZONING")}
    assert secs["13 Table B"].text == "DISTRICT | TYPE | LOT"
    row = secs["13 Table B X-3"]
    assert row.heading == "13 Table B. DIMENSIONAL - Widgets"
    assert row.text == "X-3: TYPE: one family; LOT: 3,000 X-3: TYPE: other use; LOT: 3,500"
