"""
2022 Connecticut State Building Code: the amendments to the 2021 IBC and IRC
(one PDF, one part per model code), and the errata published after it.

The code marks every change and prints the whole new text after the mark:

    (Add) 107.8 Lift-slab construction. Pursuant to subsection (b) ...
    (Amd) 108.1 General. The building official may issue a permit ...
    (Del) 109.4 Work commencing before permit issuance. Delete without substitution.
    (Add) ACCESSORY STRUCTURE. A structure that is accessory to ...      (a definition)
    (Del) Table 1608.2. Delete table.
    (Del) SECTION 103 – CODE COMPLIANCE AGENCY. Delete Section 103 in its entirety and ...
    (Del) CHAPTER 35 – ELECTRICAL DEFINITIONS.  Delete chapter in its entirety.

So this reader does not use the prose rules. Untagged lines continue the
entry above them. The PDF already includes Errata #1 ("w/ Errata #1"); later
errata files are read as corrections to the amended text (`read_errata`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from ...pdf_text import pdf_lines

from .. import register
from ..core import (
    Builder,
    Generated,
    TraceEntry,
    body_sections,
    chapter_keys,
    resolve_key,
)
from ..rules import _substitute_printed
from ...pdf_sections import normalize

PART = {"IBC": "International Building Code", "IRC": "International Residential Code"}
TAG_RE = re.compile(r"^\s*\((?P<tag>Add|Amd|Del)\)\s*(?P<rest>.*)$")
HEADER_RE = re.compile(
    r"^\s*(?:2022 Connecticut State Building Code|ED:\s|Amendments to (?:the )?\S|Page\s*-\s*\d+|Table of Contents)"
)
PART_RE = re.compile(r"Amendments to (?:the )?\d{4} (?P<part>[^\n]+?)\s*\n")
UNTAGGED_HEAD_RE = re.compile(r"^\s*(?:SECTION|CHAPTER|APPENDIX|PART)\s+[A-Z]?\d*\b[^a-z]*$")


@dataclass
class Entry:
    page: int
    tag: str
    lines: list[str] = field(default_factory=list)
    region: str = ""  # the last unchanged CHAPTER heading above it

    @property
    def first(self) -> str:
        return self.lines[0]

    @property
    def ref(self) -> str:
        return f"p. {self.page}: ({self.tag}) {self.first[:80]}"


def read_entries(path: Path, code: str) -> list[Entry]:
    """The tagged entries of one model code's part of the PDF."""
    entries: list[Entry] = []
    cur: Entry | None = None
    region = ""
    for i, page in enumerate(pymupdf.open(path)):
        text = page.get_text()
        m = PART_RE.search(text)
        if not m or PART[code] not in m.group("part"):
            cur = None
            continue
        for line in text.split("\n"):
            if not line.strip() or HEADER_RE.match(line):
                continue
            t = TAG_RE.match(line)
            if t:
                if re.match(r"^(?:CHAPTER|APPENDIX)\b", t.group("rest")):
                    region = t.group("rest").strip()
                cur = Entry(i + 1, t.group("tag"), [t.group("rest").strip()], region)
                entries.append(cur)
            elif UNTAGGED_HEAD_RE.match(line):
                cur = None  # an unchanged section or chapter heading printed for context
                if re.match(r"^\s*(?:CHAPTER|APPENDIX)\b", line):
                    region = line.strip()
            elif cur is not None:
                cur.lines.append(line.strip())
    return entries


def _def_prefix(code: str) -> str:
    return {"IRC": "R202", "IBC": "202"}[code]


def apply_entry(b: Builder, e: Entry, code: str, label: str) -> tuple[str, list[str], str]:
    """(rule, targets, outcome) for one entry."""
    ref = f"{label} {e.ref}"
    first = e.first
    if "REFERENCED STANDARDS" in e.region.upper():
        return "referenced-standard", [], "ignored"  # rows of the standards list, not sections
    low = first.lower()
    if re.match(r"^(?:chapter|appendix)\b", low):
        m = re.match(r"^chapter\s+r?(\d+)", low)
        if m and "delete chapter" in " ".join(e.lines).lower():
            for k in chapter_keys(b.base, code, int(m.group(1))):
                b.delete(k, ref)
            return "delete-chapter", [f"Chapter {m.group(1)}"], "applied"
        a = re.match(r"^APPENDIX\s+([A-Z]{1,2})\s+(.*)$", first)
        if a and e.tag == "Add" and len(e.lines) > 1 and not any(TAG_RE.match(x) for x in e.lines[1:3]):
            # A whole new appendix printed as one table, without section numbers (Appendix P: the
            # municipality-specific wind, snow and seismic values that 1608.2 points to).
            key = f"Appendix {a.group(1)}"
            b.put(key, a.group(2).strip().title(), normalize(e.lines[1:]), ref)
            return "appendix-table", [key], "applied"
        return "heading", [], "ignored"
    if low.startswith("section"):
        m = re.match(r"^section\s+([A-Z]{0,2}\d{3,4})\b", first)
        if m and re.search(r"delete (?:section \S+|this section) in its entirety", " ".join(e.lines), re.I):
            stem = m.group(1)
            gone = [k for k in b.base if re.match(rf"^(?:Table\s+)?{stem}(?:[.(]|$)", k)]
            for k in gone:
                b.delete(k, ref)
            return "delete-section", [stem], "applied"
        return "heading", [], "ignored"
    if re.match(r"^figures?\b", low):
        return "figure", [], "ignored"  # figures are not in the corpus
    if low.startswith("table"):
        m = re.match(r"^TABLE\s+([A-Z]{0,2}\d{3,4}(?:\.\d+)*(?:\s?\(\d+\))?)[.,]?\s*(.*)$", first, re.I)
        key = b.key("Table " + re.sub(r"\s+\(", "(", m.group(1)))
        if re.match(r"^footnote\b", m.group(2), re.I):
            b.warnings.append(
                f"{ref}: changes one footnote of {key}, which cannot be located automatically; not applied"
            )
            return "table-footnote", [key], "skipped"
        if e.tag == "Del" or re.search(r"\bDelete (?:table|without substitution)\b", first, re.I):
            return "delete", [key], "applied" if b.delete(key, ref) else "skipped"
        title = m.group(2).strip() or None
        b.put(key, title, normalize(e.lines[1:]) or (title or ""), ref)
        return "table", [key], "applied"
    sections = body_sections(e.lines)
    if sections and sections[0][0]:
        targets = []
        for num, title, text in sections:
            if not num:
                continue
            key = b.key(num)
            targets.append(key)
            if e.tag == "Del" and num == sections[0][0]:
                if not b.delete(key, ref):
                    b.warnings.append(f"{ref}: {key} is not in the base document")
                    return "delete", targets, "skipped"
            else:
                b.put(key, title, text, ref)
        return ("delete" if e.tag == "Del" else e.tag.lower()), targets, "applied"
    # a defined term: "ACCESSORY STRUCTURE. A structure ..."
    m = re.match(r"^(?P<term>[A-Z][A-Z0-9 ,'/&\-]{1,80}?)(?P<aka>\s*\([^)]*\))?\.\s*(?P<body>.*)$", first) or re.match(
        r"^(?P<term>[A-Z][a-z]+(?: [A-Z][a-z]+){0,4})(?P<aka>)\.\s+(?P<body>.*)$", first
    )
    if m:
        key = f"{_def_prefix(code)}:{m.group('term').strip().upper()}"
        if e.tag == "Del":
            ok = b.delete(key, ref)
            if not ok:
                b.warnings.append(f"{ref}: the definition is not in the base document")
            return "definition", [key], "applied" if ok else "skipped"
        body = normalize([m.group("body")] + e.lines[1:])
        aka = (m.group("aka") or "").strip()
        b.put(key, m.group("term").strip().upper(), f"{aka} {body}".strip(), ref)
        return "definition", [key], "applied"
    b.warnings.append(f"{ref}: entry not recognised; not applied")
    return "unrecognised", [], "skipped"


# --- errata --------------------------------------------------------------------------

ERRATA_PART_RE = re.compile(r"^AMENDMENTS TO THE 2021 INTERNATIONAL (?P<part>[A-Z ]+?) CODE\s*$")
ERRATA_SKIP_RE = re.compile(
    r"^\s*(?:2022 Connecticut State Building Code|Errata #\d|[A-Z][a-z]+ \d{1,2}, \d{4}|Page \d+|Chapter \d+\b"
    r"|Appendix [A-Z]{1,2}\b|The following corrections)"
)
ERRATA_HEAD_RE = re.compile(r"^(?P<num>[A-Z]{0,2}\d{3,4}(?:\.\d+)+)\s+(?P<title>.+?)\.?\s*$")
ERRATA_TERM_RE = re.compile(r"^(?P<term>[A-Z][a-z]+(?: [A-Z]?[a-z]+){0,4})\.\s*$")


@dataclass
class Correction:
    page: int
    target: str  # a section number, or "term:Technically Infeasible"
    text: str


def read_errata(path: Path, code: str) -> list[Correction]:
    wanted = {"IBC": "BUILDING", "IRC": "RESIDENTIAL"}[code]
    out: list[Correction] = []
    part = ""
    cur: Correction | None = None
    for page, line in pdf_lines(path):
        s = line.strip()
        if m := ERRATA_PART_RE.match(s):
            part, cur = m.group("part"), None
            continue
        if part != wanted or ERRATA_SKIP_RE.match(s):
            continue
        if (m := ERRATA_HEAD_RE.match(s)) and len(s) < 90 and not s.startswith("(Add)"):
            cur = Correction(page, m.group("num"), "")
            out.append(cur)
        elif (m := ERRATA_TERM_RE.match(s)) is not None and (cur is None or cur.text.rstrip().endswith((".", "”"))):
            cur = Correction(page, f"term:{m.group('term')}", "")
            out.append(cur)
        elif cur is not None:
            cur.text += " " + s
    for c in out:
        c.text = " ".join(c.text.split())
    return out


def apply_correction(b: Builder, c: Correction, code: str, label: str) -> tuple[str, list[str], str]:
    ref = f"{label} errata p. {c.page}: {c.target}"
    if c.target.startswith("term:"):
        key = f"{_def_prefix(code)}:{c.target[5:].upper()}"
    else:
        key = resolve_key(c.target, b.keys, code)
    cur = b.current(key)
    if cur is None:
        b.warnings.append(f"{ref}: {key} is not in the amended text; correction not applied")
        return "errata", [key], "skipped"
    title, text = cur
    t = c.text
    new_title = re.search(r"new title should read:\s*“([^”]+?)\.?”", t)
    reads = re.search(r"(?:should now read|in it[’']?s entirety)\s*:\s*“(.+)”\s*$", t)
    section_reads = re.search(r"Section should read:\s*\(\w+\)\s*\S+\s+[^.]+\.\s*(.+)$", t)
    if reads or section_reads:
        new = (reads or section_reads).group(1).strip()
        b.put(key, new_title.group(1) if new_title else title, new, ref)
        return "errata-replace", [key], "applied"
    sub = re.match(
        r"^(?:In (?P<where>[^,]+), )?(?:Reference to )?(?P<find>.+?)(?: in exception \d+)? should "
        r"(?:read|be|reference)(?: to)?:?\s*(?P<repl>.+?)\.?$",
        t,
        re.I,
    )
    if sub:
        find, repl = sub.group("find").strip("“” "), sub.group("repl").strip("“” ")
        if not re.match(r"^Section\b", find) and re.match(r"^Section\b", repl):
            find = f"Section {find}"
        new, n = _substitute_printed(text, find, repl)
        if n == 0 and find.startswith("Section "):  # "Reference to 1609" printed as "Section 1609" or bare
            new, n = _substitute_printed(text, find[8:], re.sub(r"^Section\s+", "", repl))
        if n:
            b.put(key, title, " ".join(new.split()), ref)
            return "errata-substitute", [key], "applied"
        b.warnings.append(f"{ref}: {find!r} not found in {key}; correction not applied")
        return "errata-substitute", [key], "skipped"
    b.warnings.append(f"{ref}: correction not recognised; not applied")
    return "errata", [key], "skipped"


@register("ct-sbc")
def generate(paths: list[Path], code: str, base: dict, label: str, overrides: list[dict] = ()) -> Generated:
    """The code PDF first, then each errata file in order."""
    b = Builder(base, code)
    used = 0
    code_pdf, *errata = paths
    for e in read_entries(code_pdf, code):
        rule, targets, outcome = apply_entry(b, e, code, label)
        b.trace.append(TraceEntry(e.page, rule, targets, outcome, "code"))
        used += outcome != "ignored"
    for path in errata:
        doc = path.stem
        for c in read_errata(path, code):
            rule, targets, outcome = apply_correction(b, c, code, label)
            b.trace.append(TraceEntry(c.page, rule, targets, outcome, doc))
            used += 1
    return Generated(b.ops(), b.warnings, used, b.trace)
