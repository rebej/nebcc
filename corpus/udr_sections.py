"""
Section parser for the Montpelier, VT Unified Development Regulations (the
city's posted PDF, as amended through 2025-07-09).

The PDF is Word printed to PDF, one column. The parser:

1. Skips the cover and table of contents (pages headed "TABLE OF CONTENTS").
2. Drops the running header (part and chapter, above 62 pt) and footer
   (title, page number and adoption date, below 705 pt), and the explanatory
   boxes marked with an "i" icon (italic text that is not part of the rule).
3. Splits at "Section NNNN. Title" (bold) and at "NNNN.A" subsections. A
   subsection's title is its run-in heading ("2105.A Purpose. The ..."), or
   the section's title when it has none.
4. In Chapter 510 (Defined Terms), each bold "TERM means ..." item becomes a
   definition section keyed under its section, like the ICC parser's.
5. Tables (the use table, dimensional standards, parking ratios) are read with
   the attachment table reader and placed where they sit on the page; their
   cells are not read again as body text.
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf

from .ecode_tables import _row_line, read_table
from .pdf_sections import Section
from .pdf_text import BASELINE_TOLERANCE, rows_by_baseline

TOP, FOOT = 62, 87  # running header band from the top, footer band from the bottom (points)
SECTION_RE = re.compile(r"^Section\s+(?P<num>\d{4})\.\s*(?P<title>.*)$")
SUBSECTION_RE = re.compile(r"^(?P<num>\d{4}\.[A-Z]{1,2})(?:\s+(?P<rest>.*))?$")
RUNIN_RE = re.compile(r"^(?P<title>[A-Z][^.:]{1,80}?)[.:]\s+(?P<body>.*)$")  # "Purpose. The district ..."
CHAPTER_RE = re.compile(r"^Chapter\s+(?P<num>\d{3})\.\s*(?P<title>.+)$")
DEFINED_CHAPTER = "510"
TERM_RE = re.compile(r"^(?:\(\d+\)\s+)?(?P<term>[A-Z0-9][A-Z0-9 ,'’()/&.\-]{1,100}?)\s+means\b\s*(?P<body>.*)$")


def _lines(page) -> tuple[list[tuple[float, str, bool, float, bool]], str]:
    """(y, text, bold, x, table row) body lines of one page in reading order, tables as row lines; the chapter."""
    tables = page.find_tables().tables
    boxes = [pymupdf.Rect(t.bbox) for t in tables]
    chapter = ""
    pieces = []
    for b in page.get_text("dict")["blocks"]:
        for line in b.get("lines", []):
            x0, y0, _, y1 = line["bbox"]
            spans = [s for s in line["spans"] if s["text"].strip()]
            if not spans:
                continue
            text = "".join(s["text"] for s in line["spans"]).replace("\xa0", " ").strip()
            if y0 < TOP:
                m = CHAPTER_RE.match(text)
                chapter = f"Chapter {m['num']}. {m['title'].strip()}" if m else chapter
                continue
            if y0 > page.rect.height - FOOT or any(pymupdf.Rect(line["bbox"]).intersects(box) for box in boxes):
                continue
            if all(s["flags"] & 2 for s in spans) or (spans[0]["text"].strip() == "i" and spans[0]["size"] > 14):
                continue  # an explanatory box: its icon and italic text
            # Bold at the start, or right after an item label ("(3) BASEMENT means ...").
            labelled = len(spans) > 1 and spans[0]["text"].strip().startswith("(")
            bold = bool(spans[0]["flags"] & 16) or bool(labelled and spans[1]["flags"] & 16)
            pieces.append(((y0 + y1) / 2, x0, text, bold))
    out = []
    for mid, parts in rows_by_baseline(pieces):
        text = re.sub(r"\s+", " ", " ".join(t for _, t, _ in parts)).strip()
        out.append((mid, text, any(b for *_, b in parts), parts[0][0], False))
    use_table = _use_table(page, boxes)
    if use_table is not None:
        return sorted(out + use_table), chapter
    for t, box in zip(tables, boxes):
        names, data = read_table(page, t)
        out.append((box.y0, " | ".join(n for n in names if n), False, box.x0, True))
        out += [(box.y0 + 0.01 * (i + 1), _row_line(names, r), False, box.x0, True) for i, r in enumerate(data)]
    return sorted(out), chapter


DISTRICT_RE = re.compile(r"^(?:UC \d|RIV|EG|WG|MUR|RES \d(?:\.\d)?|UR|RL|MUN)$")


def _use_table(page, boxes) -> list | None:
    """The use table (Figure 2-15) read by position: the table finder merges its header and some columns.

    Columns are the district labels on the header line; each row is a use, its values the marks under each
    district. A superscript note number is written '(note N)'. None on pages without the table.
    """
    if not boxes or "= Permitted Use" not in page.get_text():
        return None
    spans = []
    for b in page.get_text("dict")["blocks"]:
        for line in b.get("lines", []):
            for sp in line["spans"]:
                t = sp["text"].replace("\xa0", " ").strip()
                if t:
                    x0, y0, x1, y1 = sp["bbox"]
                    spans.append({"x0": x0, "x1": x1, "y": (y0 + y1) / 2, "t": t, "size": sp["size"]})
    # District labels from words ("UC" + "1", "RES" + "1.5"): one span can hold several labels.
    words = sorted(page.get_text("words"), key=lambda w: (round((w[1] + w[3]) / 2), w[0]))
    labels = []
    for k, w in enumerate(words):
        nxt = words[k + 1] if k + 1 < len(words) else None
        if w[4] in ("UC", "RES") and nxt and abs(nxt[1] - w[1]) < 2 and nxt[0] - w[2] < 6:
            labels.append(((w[0] + nxt[2]) / 2, (w[1] + w[3]) / 2, f"{w[4]} {nxt[4]}"))
        elif DISTRICT_RE.match(w[4]):
            labels.append(((w[0] + w[2]) / 2, (w[1] + w[3]) / 2, w[4]))
    if len(labels) < 10:
        return None
    header_y = min(y for _, y, _ in labels)
    cols = sorted((x, t) for x, y, t in labels if abs(y - header_y) < BASELINE_TOLERANCE)
    step = (cols[-1][0] - cols[0][0]) / (len(cols) - 1)
    boundary = cols[0][0] - step / 2
    box = boxes[0]
    body = [sp for sp in spans if header_y + 5 < sp["y"] < box.y1 and box.x0 - 2 <= sp["x0"] <= box.x1]
    big = max(sp["size"] for sp in body) if body else 0
    rows: list[dict] = []
    for sp in sorted((sp for sp in body if sp["size"] >= big * 0.8), key=lambda sp: (sp["y"], sp["x0"])):
        if not rows or abs(rows[-1]["y"] - sp["y"]) > 4:
            rows.append({"y": sp["y"], "spans": []})
        rows[-1]["spans"].append(sp)
    for sp in (sp for sp in body if sp["size"] < big * 0.8):  # superscripts: to the nearest row
        if rows:
            min(rows, key=lambda r: abs(r["y"] - sp["y"]))["spans"].append(sp)
    out = []
    for r in rows:
        name, values = [], {label: "" for _, label in cols}
        for sp in sorted(r["spans"], key=lambda sp: sp["x0"]):
            small = sp["size"] < big * 0.8
            if (sp["x0"] + sp["x1"]) / 2 < boundary:
                name.append(f"(note {sp['t']})" if small else sp["t"])
                continue
            label = min(cols, key=lambda c: abs(c[0] - (sp["x0"] + sp["x1"]) / 2))[1]
            values[label] += f" (note {sp['t']})" if small else (" " if values[label] else "") + sp["t"]
        text = " ".join(name)
        marks = "; ".join(f"{k}: {v.strip()}" for k, v in values.items() if v.strip())
        if out and not marks and text[:1].islower():
            out[-1] = (out[-1][0], out[-1][1] + " " + text, False, box.x0, True)
        else:
            out.append((r["y"], f"{text}: {marks}" if marks else text, False, box.x0, True))
    return out


MARGIN = 80  # headings start at the left margin (72 pt); wrapped and list lines are indented
FIGURE_RE = re.compile(r"^Figure\s+(?P<num>\d-\d{2})\.\s*(?P<title>.+)$")


def parse_udr(path: Path, code: str, document_id: str) -> list[Section]:
    doc = pymupdf.open(path)
    sections: list[Section] = []
    cur: Section | None = None
    section_no = section_title = section_heading = chapter = ""
    for i, page in enumerate(doc):
        if "TABLE OF CONTENTS" in page.get_text()[:200] or i == 0:
            continue
        lines, page_chapter = _lines(page)
        chapter = page_chapter or chapter
        table_tops = [y for y, _, _, _, is_table in lines if is_table]
        for y, line, bold, x, is_table in lines:
            if not line or (x < MARGIN and bold and (CHAPTER_RE.match(line) or line.startswith("PART "))):
                continue  # a chapter's or part's title page heading: the running header names it
                continue
            m = SECTION_RE.match(line) if bold and x < MARGIN else None
            if m and not line.rstrip().endswith((",", ";")):
                section_no, section_title = m["num"], m["title"].strip().rstrip(".")
                section_heading = f"Section {section_no}. {section_title}"
                cur = Section(code, section_no, section_title, section_heading, chapter, i + 1, i + 1,
                              document_id=document_id)  # fmt: skip
                sections.append(cur)
                continue
            s = SUBSECTION_RE.match(line) if x < MARGIN and not is_table else None
            if s:
                if s["num"].split(".")[0] != section_no:  # a subsection with no section heading (Chapter 510)
                    section_no = s["num"].split(".")[0]
                    section_title = re.sub(r"^Chapter \d+\.\s*", "", chapter)
                    section_heading = f"Section {section_no}. {section_title}"
                r = RUNIN_RE.match(s["rest"] or "")
                title, body = (
                    (r["title"], r["body"]) if r and len(r["title"].split()) <= 8 else (section_title, s["rest"] or "")
                )
                cur = Section(code, s["num"], title, section_heading, chapter, i + 1, i + 1, lines=[body],
                              document_id=document_id)  # fmt: skip
                sections.append(cur)
                continue
            f = FIGURE_RE.match(line) if not is_table else None  # captions may be indented
            if f and any(0 <= t - y <= 80 for t in table_tops):
                # A figure that is a table (dimensional standards, the use table): its own section, so its rows
                # are not read as part of the subsection that refers to it.
                cur = Section(code, f"Figure {f['num']}", f["title"].strip(), section_heading, chapter, i + 1, i + 1,
                              document_id=document_id)  # fmt: skip
                sections.append(cur)
                continue
            if cur is None:
                continue
            t = TERM_RE.match(line) if bold and chapter.startswith(f"Chapter {DEFINED_CHAPTER}") else None
            if t:
                cur = Section(code, section_no, t["term"].strip().rstrip(","), section_heading, chapter, i + 1, i + 1,
                              lines=[f"{t['term'].strip()} means {t['body']}".strip()], definition=True,
                              document_id=document_id)  # fmt: skip
                sections.append(cur)
                continue
            cur.page_end = i + 1
            cur.lines.append(line)
    for s in sections:
        s.lines = [re.sub(r"\s+", " ", " ".join(s.lines)).strip()]
    seen: dict[str, int] = {}
    for s in sections:
        if s.definition:
            seen[s.title] = seen.get(s.title, 0) + 1
            if seen[s.title] > 1:
                s.title = f"{s.title} ({seen[s.title]})"
    return [s for s in sections if s.lines[0] or s.definition]
