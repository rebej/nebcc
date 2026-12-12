"""
Section parser for a town code downloaded from Municode as Word (.docx),
starting with the Boston Zoning Code (Municode's "Download (Docx)" of a set of
articles in one file).

Municode marks the structure with paragraph styles, so the parser reads the
document body in order and needs no layout guessing:

- Heading1 "ARTICLE 8 REGULATION OF USES" sets the article.
- Section "Section 8-7. Title." starts a section numbered "8-7". A Section-style
  line that is not numbered ("TABLE A: USE REGULATIONS", "SINGLE FAMILY
  DWELLINGS") is a table name or a group within it.
- Heading2/Heading3 "TABLE B DIMENSIONAL REGULATIONS" starts a section
  numbered "13 Table B" (the article and the table's letter).
- Subsect1 "Use Item No. 1A" in a use table starts a section "8 Use Item 1A",
  titled by the use it describes, holding the use's line in the table.
- In Article 2 the defined terms (a bold "Term." at the start of a paragraph)
  become one definition section each, keyed "2-1:TERM".
- HistoryNote paragraphs (amendment citations) are dropped, as the eCode360
  reader drops amendment notes.
- Tables become lines: each column named by every header cell above it,
  each row led by its first cell, a merged row across the table as a heading.
  Superscript text is written "(note N)".
- A named table longer than ROW_SECTIONS_OVER rows also gets one section per row lead
  ("13 Table B R-.5", "8 Table A Cemetery"); the table's own section keeps its key and notes.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .ecode_tables import _row_line
from .pdf_sections import Section

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
ARTICLE_RE = re.compile(r"^ARTICLE\s+(?P<num>\d+[A-Z]?)\s+(?P<title>.+)$")
SECTION_RE = re.compile(r"^Section\s+(?P<num>\d+[A-Z]?-\d+[A-Z]?(?:\.\d+)?)\.\s*(?P<title>.*)$")
TABLE_RE = re.compile(r"^TABLE\s+(?P<letter>[A-Z])\b[:\s]*(?P<title>.*)$")
USE_ITEM_RE = re.compile(r"^Use Item No\.\s*(?P<num>\d+[A-Z]?)\s*$")
DEFINITIONS_SECTION = "2-1"
ROW_SECTIONS_OVER = 20  # a named table with more rows than this gets a section per row


def _style(p) -> str:
    s = p.find(f"{W}pPr/{W}pStyle")
    return s.get(f"{W}val") if s is not None else ""


def _runs_text(el) -> str:
    """Text of a paragraph or cell; superscript runs as '(note N)', tabs and breaks as spaces."""
    out = []
    for r in el.iter(f"{W}r"):
        sup = r.find(f"{W}rPr/{W}vertAlign")
        text = "".join(t.text or "" if t.tag == f"{W}t" else " " for t in r if t.tag in (f"{W}t", f"{W}tab", f"{W}br"))
        if sup is not None and sup.get(f"{W}val") == "superscript" and text.strip():
            out.append(f" (note {text.strip()})")
        else:
            out.append(text)
    return re.sub(r"\s+", " ", "".join(out).replace("\xa0", " ")).strip()


def _bold_lead(p) -> str:
    """The bold text a paragraph starts with ('Abutting.'), or ''.

    A short plain joining word between bold runs stays in the term: "Accessible or Accessible to ... Persons."
    """
    runs = []
    for r in p.iter(f"{W}r"):
        t = "".join(x.text or "" for x in r.iter(f"{W}t"))
        b = r.find(f"{W}rPr/{W}b")
        runs.append((t, b is not None and b.get(f"{W}val") not in ("0", "false")))
    lead = []
    for k, (t, bold) in enumerate(runs):
        if not t.strip() and not lead:
            continue
        joiner = t.strip() in ("or", "and", ",") and k + 1 < len(runs) and runs[k + 1][1]
        if not bold and not joiner:
            break
        lead.append(t)
    return re.sub(r"\s+", " ", "".join(lead).replace("\xa0", " ")).strip()


def _short(text: str, limit: int = 100) -> str:
    """A title cut at a word boundary under the limit, marked with '...' when cut."""
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",;") + " ..."


def table_rows(tbl) -> tuple[list[str], list[tuple[str, str]]]:
    """A Word table as its column-header line and (row lead, row line) pairs; a heading row has lead ""."""
    grid: list[list[dict]] = []
    for tr in tbl.findall(f"{W}tr"):
        row: list[dict] = []
        for tc in tr.findall(f"{W}tc"):
            pr = tc.find(f"{W}tcPr")
            span = pr.find(f"{W}gridSpan") if pr is not None else None
            vm = pr.find(f"{W}vMerge") if pr is not None else None
            cell = {
                "text": _runs_text(tc),
                "span": int(span.get(f"{W}val")) if span is not None else 1,
                "cont": vm is not None and vm.get(f"{W}val") != "restart",
                "restart": vm is not None and vm.get(f"{W}val") == "restart",
                "bold": all(
                    r.find(f"{W}rPr/{W}b") is not None for r in tc.iter(f"{W}r") if "".join(r.itertext()).strip()
                )
                and bool(_runs_text(tc)),
            }
            row += [cell] * cell["span"]
        grid.append(row)
    if not grid:
        return []
    width = max(len(r) for r in grid)
    for r in grid:
        r += [{"text": "", "span": 1, "cont": False, "restart": False, "bold": False} for _ in range(width - len(r))]
    # Word grid columns are layout, not table columns: a grid column whose every cell is empty or the same
    # merged cell as the column to its left belongs to that column.
    keep = [0] + [j for j in range(1, width) if any(r[j] is not r[j - 1] and r[j]["text"] for r in grid)]
    grid = [[r[j] for j in keep] for r in grid]
    width = len(keep)
    # A cell merged down from the row above repeats that row's text.
    for i in range(1, len(grid)):
        for j, c in enumerate(grid[i]):
            if c["cont"]:
                grid[i][j] = {**c, "text": grid[i - 1][j]["text"]}
    # A table titled by one cell over the columns ("DISTRICT" over R | H | L ...): the title leads the table,
    # the next row names the columns, and every value is written with its column's name ("R: A; H: A").
    if len(grid) > 2 and width > 1 and len({id(c) for c in grid[0] if c["text"]}) == 1:
        title = next(c["text"] for c in grid[0] if c["text"])
        if all(c["text"] for c in grid[1]) and not any(c["cont"] for c in grid[1]):
            names = [c["text"] for c in grid[1]]
            lines = [title]
            for r in grid[2:]:
                pairs = [f"{n}: {c['text']}" for n, c in zip(names, r) if c["text"]]
                if pairs:
                    lines.append("; ".join(pairs))
            return [title], [(line.split(":", 1)[0], line) for line in lines[1:]]

    # Header rows. The first row is a header when it is bold, spans or merges down, or names columns of
    # numbers; a row below a header that spans or merges down names the sub-columns, so it is a header too.
    def structural(r):
        cells = len({id(c) for c in r})
        return any(c["restart"] for c in r) or 1 < cells < len(r)

    def numeric(r):
        return any(re.match(r"^[\d.,½—–-]+", c["text"]) for c in r)

    first_header = (
        structural(grid[0])
        or any(c["bold"] for c in grid[0])
        or (not numeric(grid[0]) and any(numeric(r) for r in grid[1:]))
    )
    nhead = 1 if first_header and len(grid) > 1 else 0
    while nhead and nhead < len(grid) - 1 and structural(grid[nhead - 1]) and not numeric(grid[nhead]):
        nhead += 1
    names = []
    for col in range(width):
        parts: list[str] = []
        for r in grid[:nhead]:
            t = r[col]["text"]
            if t and t not in parts:
                parts.append(t)
        names.append(" ".join(parts))
    rows, prev_first = [], ""
    for r in grid[nhead:]:
        values = [c["text"] for c in r]
        if not any(values):
            continue
        if not values[0] and any(values[1:]) and prev_first and nhead:
            values[0] = prev_first  # a row continuing the one above ("Other use" under district S-.3)
        prev_first = values[0] or prev_first
        if nhead and width == 2:
            rows.append((values[0], f"{values[0]}: {values[1]}"))
        elif nhead:
            line = _row_line(names, values)
            rows.append(("" if len(set(values)) == 1 else values[0], line))  # "" marks a heading row
        else:
            rows.append((values[0], " | ".join(v for v in values if v)))
    head = " | ".join(n for n in dict.fromkeys(names) if n)
    return ([head] if head else []), rows


def parse_docx(path: Path, code: str, document_id: str) -> list[Section]:
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    body = root.find(f"{W}body")
    sections: list[Section] = []
    cur: Section | None = None
    article = article_title = table_name = group = section_no = section_heading = ""
    pending_use: Section | None = None  # a use item waiting for its description to become its title

    def start(number: str, title: str, heading: str, **kw) -> Section:
        s = Section(code, number, title, heading, f"Article {article}. {article_title}", 1, 1,
                    document_id=document_id, **kw)  # fmt: skip
        sections.append(s)
        return s

    for el in body:
        if el.tag == f"{W}tbl":
            if cur is None:
                continue
            head, rows = table_rows(el)
            if " Table " in cur.number and len(rows) > ROW_SECTIONS_OVER:
                # A long named table (the use table, the dimensional table): one section per row lead, so
                # a question about one district or one use finds its row. The table's own section keeps
                # the key and notes.
                table, row_group = cur, ""
                cur.lines += head
                by_lead: dict[str, Section] = {}
                for lead, line in rows:
                    if not lead:
                        row_group = line
                        continue
                    row = by_lead.get(lead)
                    if row is None:
                        heading = " - ".join(x for x in (f"{table.number}. {table.title}", row_group.title()) if x)
                        row = by_lead[lead] = start(f"{table.number} {lead}", _short(lead), heading)
                    row.lines.append(line)
                cur = table
            else:
                cur.lines += head + [line for _, line in rows]
            continue
        if el.tag != f"{W}p":
            continue
        style, text = _style(el), _runs_text(el)
        if not text or style == "HistoryNote":
            continue
        m = ARTICLE_RE.match(text) if style in ("Heading1", "Heading2") else None
        if m and style == "Heading1":
            article, article_title = m["num"], m["title"].strip().title()
            table_name = group = ""
            cur = None
            continue
        if style in ("Heading2", "Heading3") and m:
            continue  # "ARTICLE 13 TABLES": a divider
        s = SECTION_RE.match(text) if style == "Section" else None
        if s:
            section_no, table_name, group = s["num"], "", ""
            section_heading = f"Section {section_no}. {s['title'].rstrip('.')}"
            cur = start(section_no, s["title"].rstrip("."), section_heading)
            continue
        t = TABLE_RE.match(text) if style in ("Section", "Heading2", "Heading3") else None
        if t:
            table_name, group = f"Table {t['letter']}", ""
            cur = start(f"{article} {table_name}", t["title"].strip(" :") or table_name, section_heading)
            continue
        if style == "Heading3" and cur is not None:  # "Footnotes to Table B": part of the table's section
            cur.lines.append(text)
            continue
        if style == "Section":  # a group inside a use table ("SINGLE FAMILY DWELLINGS")
            group = text
            if cur is not None and not table_name:
                cur.lines.append(text)
            continue
        u = USE_ITEM_RE.match(text) if style == "Subsect1" else None
        if u:
            heading = " - ".join(x for x in (f"Article {article} {table_name}".strip(), group.title()) if x)
            cur = pending_use = start(f"{article} Use Item {u['num']}", f"Use Item No. {u['num']}", heading)
            continue
        if pending_use is not None and cur is pending_use and not cur.lines:
            cur.title = f"Use Item No. {pending_use.number.split()[-1]}: {_short(text.rstrip('. '))}"
            pending_use = None
            cur.lines.append(text)
            continue
        if cur is None:
            continue
        lead = _bold_lead(el) if section_no == DEFINITIONS_SECTION and style.startswith("Paragraph") else ""
        if lead.endswith(".") and len(lead) < 120:
            term = lead.rstrip(".").strip().upper()
            cur = start(DEFINITIONS_SECTION, term, section_heading, lines=[text], definition=True)
            continue
        cur.lines.append(text)

    for s in sections:
        s.lines = [re.sub(r"\s+", " ", " ".join(s.lines)).strip()]
    seen: dict[str, int] = {}
    for s in sections:
        if s.definition:
            seen[s.title] = seen.get(s.title, 0) + 1
            if seen[s.title] > 1:
                s.title = f"{s.title} ({seen[s.title]})"
    return [s for s in sections if s.lines[0] or s.definition]
