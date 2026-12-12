"""
Section parser for municipal codes downloaded from eCode360 (General Code),
starting with Bedford NH Town Code ch. 275, Zoning.

The download is the whole town code as one PDF (Prince XML). The parser:

1. Finds the chapter by its "Chapter N" title page and stops at the next chapter.
2. Keeps only body text (11 pt): page headers and footers, editor's notes and
   footnote markers are smaller and are dropped by size.
3. Reads blocks in vertical order (the PDF's own block order puts lettered
   items after the following heading).
4. Splits at "§ N-M. Title." headings; definitions ("TERM — meaning") in the
   definitions section become one section per term, like the ICC parser's.

Tables and figures that eCode360 publishes as separate attachments are not in
the PDF; the chapter text says where each would be.
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf

from .pdf_sections import Section
from .pdf_text import rows_by_baseline

BODY_MIN_SIZE = 10.0  # body text is 11 pt; headers, footers, notes 8 pt; footnote markers 6.6 pt
TOP, BOTTOM = 62, 742
REF = (
    "\x00"  # marks a line that starts with a non-bold "§": never a heading  # running header and footer bands (points)
)
HEADING_RE = re.compile(r"^§\s*(?P<num>\d+-\d+(?:\.\d+)?[A-Z]?)\.\s+(?P<rest>.*)$")
ARTICLE_RE = re.compile(r"^ARTICLE\s+[IVXLC]+[A-Z]?$")
CHAPTER_RE = re.compile(r"^Chapter\s+(\S+)\s*$")
TERM_RE = re.compile(r"^(?P<term>[A-Z0-9][A-Z0-9 ,'()/&.\-]{1,120}?)\s+—(?:\s+(?P<body>.*))?$")


def _page_lines(page) -> list[str]:
    """Body-text lines of one page in reading order.

    Lines are sorted by position, not by the PDF's block order, and pieces on one baseline are joined left to
    right: an item label ("A.", "(1)") is a separate piece beside its text.
    """
    pieces = []
    for b in page.get_text("dict")["blocks"]:
        for line in b.get("lines", []):
            x0, y0, _, y1 = line["bbox"]
            if y0 < TOP or y0 > BOTTOM:
                continue
            spans = [s for s in line["spans"] if s["size"] >= BODY_MIN_SIZE]
            text = "".join(s["text"] for s in spans).replace("\xa0", " ").strip()
            if text and text.startswith("§") and not (spans[0]["flags"] & 16):
                text = REF + text  # a cross-reference wrapped to the start of a line, not a (bold) heading
            if text:
                pieces.append(((y0 + y1) / 2, x0, text))
    return [" ".join(t for _, t in parts) for _, parts in rows_by_baseline(pieces)]


def chapter_pages(doc, chapter: str) -> range:
    start = end = None
    for i, page in enumerate(doc):
        first = page.get_text().lstrip().split("\n", 1)[0].strip()
        m = CHAPTER_RE.match(first)
        if not m:
            continue
        if start is None and m.group(1) == chapter:
            start = i
        elif start is not None:
            end = i
            break
    if start is None:
        raise ValueError(f"chapter {chapter} not found")
    return range(start, end if end is not None else len(doc))


def _title(rest: str) -> tuple[str, str]:
    """'Dimensional regulations. [Amended 3-9-2010]' -> ('Dimensional regulations', '[Amended 3-9-2010]')."""
    m = re.match(r"(?P<title>.*?\.)(?P<after>\s*(?:\[.*)?)$", rest)
    if not m:
        return rest.strip().rstrip("."), ""
    return m.group("title").strip().rstrip("."), m.group("after").strip()


def parse_ecode(path: Path, chapter: str, code: str, document_id: str, definitions: str | None = None) -> list[Section]:
    """Sections of one chapter. `definitions` is the section number holding defined terms (e.g. 275-6)."""
    doc = pymupdf.open(path)
    sections: list[Section] = []
    article = ""
    pending_article = False
    cur: Section | None = None
    open_bracket = False  # an amendment note that wraps onto the next line
    for i in chapter_pages(doc, chapter):
        for line in _page_lines(doc[i]):
            if ARTICLE_RE.match(line):
                article, pending_article = line, True
                continue
            if pending_article:  # the article's name follows its number
                article, pending_article = f"{article} {line}", False
                continue
            ref = line.startswith(REF)
            line = line.lstrip(REF)
            m = None if ref else HEADING_RE.match(line)
            if m:
                title, after = _title(m.group("rest"))
                cur = Section(code, m.group("num"), title, article, f"Chapter {chapter}", i + 1, i + 1,
                              document_id=document_id)  # fmt: skip
                sections.append(cur)
                open_bracket = after.startswith("[") and not after.endswith("]")
                continue
            if cur is None:
                continue
            cur.page_end = i + 1
            if open_bracket:  # rest of an amendment history: not section text
                open_bracket = not line.rstrip().endswith("]")
                continue
            t = TERM_RE.match(line) if definitions and cur.number == definitions else None
            if t:
                cur = Section(code, definitions, t.group("term").strip(), article, f"Chapter {chapter}", i + 1, i + 1,
                              lines=[t.group("body") or ""], definition=True, document_id=document_id)  # fmt: skip
                sections.append(cur)
                continue
            cur.lines.append(line)
    for s in sections:
        s.lines = [_join(s.lines)]
    # Repeated terms (a term defined twice) keep the first; later ones get a numeric suffix to stay unique.
    seen: dict[str, int] = {}
    for s in sections:
        if s.definition:
            seen[s.title] = seen.get(s.title, 0) + 1
            if seen[s.title] > 1:
                s.title = f"{s.title} ({seen[s.title]})"
    return [s for s in sections if s.lines[0] or s.definition]


def _join(lines: list[str]) -> str:
    """Flowing text. Prince does not hyphenate words, so a trailing hyphen is kept ('water- and sewer')."""
    return re.sub(r"\s+", " ", " ".join(line.strip() for line in lines)).strip()
