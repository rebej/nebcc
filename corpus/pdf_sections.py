"""
Split an ICC model code PDF (IBC, IRC) into numbered sections.

ICC codes number every provision at the start of a line, e.g.
``[A] 112.1 Connection of service utilities. A person shall ...`` or
``R507.9.1 Deck ledger. ...``. Each such line starts a new section; the text
runs until the next one. Running heads, page numbers and the license footer
are stripped first, and front matter and the index are skipped using the
PDF's bookmarks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from utils.hashing import section_sha256

# A provision: optional [A]/[BS]/[F]/[P] tag, a dotted number, an optional
# cross-reference such as "(R403.8)", and a title ending in a period.
_TAG = r"(?:\[[A-Z]{1,3}\]\s*)?"
_NUM = r"(?P<number>[A-Z]{0,2}\d{3,4}(?:\.\d+)+)\s+(?:\([A-Z]{0,2}\d[\d.]*\)\s+)?"
_TITLE_START = r"(?![A-Z]*\d)[A-Z]"
SECTION_RE = re.compile("^" + _TAG + _NUM + r"(?P<title>" + _TITLE_START + r"[^.]{1,150}?)\.(?:\s+|$)(?P<rest>.*)$")
# A line that starts like a provision but whose title wraps onto the next line.
SECTION_START_RE = re.compile("^" + _TAG + _NUM + _TITLE_START + r"[^.]*$")
# A table heading: "TABLE R301.2(1)", "TABLE 1607.1 MINIMUM UNIFORMLY DISTRIBUTED ..." or
# "[F] TABLE 414.5.1" (IBC tables can carry the same [A]/[BS]/[F] tag as provisions).
TABLE_RE = re.compile(
    "^" + _TAG + r"TABLE\s+(?P<number>[A-Z]{0,2}\d{3,4}(?:\.\d+)*(?:\(\d+\))?)(?:\s*—\s*continued)?\s*(?P<title>.*)$"
)
# A definition in a DEFINITIONS section: "[BS] DANGEROUS. Any building ..."
DEFINITION_RE = re.compile(r"^" + _TAG + r"(?P<term>[A-Z][A-Z0-9 ,’'/()&-]{1,80}?)\.(?:\s+|$)(?P<rest>.*)$")
HEADING_RE = re.compile(r"^SECTION\s+(?P<number>[A-Z]{0,2}\d{3,4})$")
CODE_TITLE_RE = re.compile(r"^20\d\d INTERNATIONAL [A-Z ]+CODE®?$")
# A printed page number: "5-12" in a chapter, "AA-3" in an appendix. Table cells
# look the same (spans are written feet-inches, "12-6"), so only the one line
# that is the page's own number is dropped; see page_label.
PAGE_NO_RE = re.compile(r"^(?:APPENDIX\s+)?[A-Z]{0,2}\d{0,2}-\d{1,3}$")
CHAPTER_KEY_RE = re.compile(r"^(?:CHAPTER|APPENDIX)\s+(?P<key>[A-Z0-9]+)\b", re.IGNORECASE)
FOOTER_START = "Copyright ©"


@dataclass
class Section:
    code: str  # "IBC" or "IRC"
    number: str  # "R507.9.1"
    title: str  # "Deck ledger"
    heading: str  # parent "SECTION R507 DECKS"
    chapter: str  # "CHAPTER 5 FLOORS"
    page_start: int  # 1-based PDF page
    page_end: int
    lines: list[str] = field(default_factory=list)
    definition: bool = False  # a defined term in Section 202 / R202
    document_id: str = ""  # edition-specific document, e.g. "IRC-2021"

    @property
    def id(self) -> str:
        if self.definition:
            return f"{self.document_id}-{self.number}:{self.title}"
        return f"{self.document_id}-{self.number}"

    @property
    def text(self) -> str:
        return normalize(self.lines)

    @property
    def sha256(self) -> str:
        return section_sha256(self.text)


def normalize(lines: list[str]) -> str:
    """Join PDF lines into flowing text, undoing end-of-line hyphenation."""
    out = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if out.endswith("-") and line[:1].islower():
            out = out[:-1] + line
        elif out:
            out += " " + line
        else:
            out = line
    return re.sub(r"\s+", " ", out)


def page_label(chapter: str, page_in_chapter: int) -> str | None:
    """The printed page number, "5-3", of the n-th (1-based) PDF page of a chapter."""
    m = CHAPTER_KEY_RE.match(chapter.strip())
    return f"{m['key'].upper()}-{page_in_chapter}" if m else None


def clean_page(text: str, label: str | None = None) -> list[str]:
    """Drop the running head, page number and license footer from one page.

    label is the page's printed number (see page_label). Only the first line
    equal to it is dropped: every other number on the page is table data.
    Without a label, a page-number-shaped line right below the running head is
    taken as the page number.
    """
    lines = [ln.rstrip() for ln in text.splitlines()]
    if FOOTER_START in text:
        for i, ln in enumerate(lines):
            if ln.startswith(FOOTER_START):
                lines = lines[:i]
                break
    page_no = {label, f"APPENDIX {label}"} if label else set()
    kept = []
    dropped_page_no = False
    for i, ln in enumerate(lines):
        s = ln.strip()
        if CODE_TITLE_RE.match(s):
            continue
        if not dropped_page_no:
            if label:
                is_page_no = s in page_no
            else:
                is_page_no = bool(PAGE_NO_RE.match(s)) and i > 0 and bool(CODE_TITLE_RE.match(lines[i - 1].strip()))
            if is_page_no:
                dropped_page_no = True
                continue
        # Running chapter head: an all-caps line right above the code title.
        if i + 1 < len(lines) and CODE_TITLE_RE.match(lines[i + 1].strip()) and s.isupper():
            continue
        kept.append(ln)
    return kept


def body_page_range(doc: pymupdf.Document) -> tuple[int, int, dict[int, str]]:
    """First and last body page (0-based) and a page -> chapter map, from bookmarks."""
    toc = doc.get_toc()
    chapters = [
        (page - 1, title.strip()) for _lvl, title, page in toc if title.upper().startswith(("CHAPTER ", "APPENDIX "))
    ]
    if not chapters:
        return 0, doc.page_count - 1, {}
    start = chapters[0][0]
    end = doc.page_count - 1
    for _lvl, title, page in toc:
        if title.strip().upper() == "INDEX" and page - 1 > start:
            end = page - 2
            break
    chapter_of: dict[int, str] = {}
    for idx, (page, title) in enumerate(chapters):
        nxt = chapters[idx + 1][0] if idx + 1 < len(chapters) else end + 1
        for p in range(page, nxt):
            chapter_of[p] = title
    return start, end, chapter_of


def code_of(path: Path) -> str:
    name = path.name.lower()
    if "residential" in name or "irc" in name:
        return "IRC"
    if "building" in name or "ibc" in name:
        return "IBC"
    return path.stem.upper()


def split_lines(
    code: str, paged_lines: list[tuple[int, str, list[str]]], document_id: str | None = None
) -> list[Section]:
    """Turn (page, chapter, lines) tuples into sections of one document (default id: the code)."""
    document_id = document_id or code
    flat = [(page, chapter, ln.strip()) for page, chapter, lines in paged_lines for ln in lines if ln.strip()]
    sections: list[Section] = []
    current: Section | None = None
    heading = heading_number = ""
    in_heading_title = False
    in_table_title = False
    last_provision: Section | None = None  # last numbered provision, for _plausible
    last_chapter = None
    i = 0
    while i < len(flat):
        page, chapter, s = flat[i]
        i += 1
        if chapter != last_chapter:
            # Never run a section across a chapter boundary.
            current, heading, heading_number, last_chapter = None, "", "", chapter
            last_provision = None
        m = HEADING_RE.match(s)
        if m:
            heading_number = m["number"]
            heading = f"SECTION {heading_number}"
            in_heading_title = True
            continue
        if in_heading_title:
            # The heading title follows "SECTION N" on the next all-caps line(s).
            if s.isupper() and not DEFINITION_RE.match(s):
                heading = f"{heading} {s}"
                continue
            in_heading_title = False

        t = TABLE_RE.match(s)
        if t:
            current = Section(
                code,
                f"Table {t['number']}",
                t["title"].strip(),
                heading,
                chapter,
                page + 1,
                page + 1,
            )
            sections.append(current)
            in_table_title = not t["title"].strip()
            continue
        if in_table_title:
            # A table title that sits on the line(s) after "TABLE N".
            if s.isupper():
                current.title = f"{current.title} {s}".strip()
                continue
            in_table_title = False

        m = SECTION_RE.match(s)
        if not m and SECTION_START_RE.match(s):
            # Title wraps: try joining up to two following lines.
            joined = s
            for extra in range(1, 3):
                if i - 1 + extra >= len(flat):
                    break
                joined = normalize([joined, flat[i - 1 + extra][2]])
                m = SECTION_RE.match(joined)
                if m:
                    i += extra
                    break
        if m and _plausible(m["number"], last_provision):
            current = Section(
                code,
                m["number"],
                m["title"].strip(),
                heading,
                chapter,
                page + 1,
                page + 1,
                [m["rest"]] if m["rest"] else [],
            )
            sections.append(current)
            last_provision = current
            continue

        d = DEFINITION_RE.match(s) if "DEFINITIONS" in heading else None
        if d and any(c.isalpha() for c in d["term"]):
            current = Section(
                code,
                heading_number,
                d["term"].strip(),
                heading,
                chapter,
                page + 1,
                page + 1,
                [d["rest"]] if d["rest"] else [],
                definition=True,
            )
            sections.append(current)
        elif current is not None:
            current.lines.append(s)
            current.page_end = page + 1
    for sec in sections:
        sec.document_id = document_id
    return _dedupe(sections)


def _split_number(number: str) -> tuple[str, int]:
    m = re.match(r"([A-Z]*)(\d+)", number)
    return m[1], int(m[2])


def _plausible(number: str, current: Section | None) -> bool:
    """Reject numbers that jump backwards a whole section, e.g. a quoted reference."""
    if current is None:
        return True
    prefix, top = _split_number(number)
    cur_prefix, cur = _split_number(current.number)
    if prefix != cur_prefix:
        return True
    return top >= cur or cur - top <= 1


def _dedupe(sections: list[Section]) -> list[Section]:
    """Keep the first occurrence of a number; fold repeats into it."""
    seen: dict[str, Section] = {}
    out = []
    for sec in sections:
        if sec.id in seen:
            first = seen[sec.id]
            first.lines.extend([f"{sec.number} {sec.title}."] + sec.lines)
            first.page_end = max(first.page_end, sec.page_end)
        else:
            seen[sec.id] = sec
            out.append(sec)
    return out


def document_id_for(path: Path, code: str) -> str:
    """'IRC-2021' from a file name containing the edition year; error if there is none."""
    m = re.search(r"(?<!\d)(19|20)\d\d(?!\d)", path.name)
    if not m:
        raise ValueError(f"no edition year in {path.name}; pass document_id (e.g. {code}-2021)")
    return f"{code}-{m.group(0)}"


def parse_pdf(path: str | Path, code: str | None = None, document_id: str | None = None) -> list[Section]:
    """Sections of one code PDF. document_id defaults to CODE-YEAR from the file name."""
    path = Path(path)
    code = code or code_of(path)
    document_id = document_id or document_id_for(path, code)
    doc = pymupdf.open(path)
    start, end, chapter_of = body_page_range(doc)
    paged = []
    chapter_start: dict[str, int] = {}
    for p in range(start, end + 1):
        chapter = chapter_of.get(p, "")
        first = chapter_start.setdefault(chapter, p)
        label = page_label(chapter, p - first + 1)
        paged.append((p, chapter, clean_page(doc[p].get_text(sort=False), label)))
    return split_lines(code, paged, document_id)
