"""
Tables that eCode360 publishes as separate attachments to a town code chapter
(Bedford ch. 275, Tables 1-6), read into one section each.

Each attachment is a landscape PDF with a text layer: a running header, the
table's number, title and amendment history, the table itself and its notes.
A table becomes plain text that search and quote checks can use:

    Table 1. Table of Dimensional Regulations
    [Amended ...]
    RA: Zoning District: RA; Minimum Lot Size (notes 1, 2, 3): 1.5 acres; ...
    Notes: 1 Refer to ...

Column names join every header cell above a column, so a spanned header
("Minimum Structure Setbacks" over "Side yard" over "Abutting a Lot") reads in
full. Footnote markers are printed as superscripts stuck to the value ("305" is
30 with note 5); they are told apart by font size and written as "(note 5)".
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf

from .pdf_sections import Section

TABLE_NO_RE = re.compile(r"^Table\s+(\d+[A-Z]?)\s*$")
RUNNING_RE = re.compile(
    r"^(?:ZONING|BEDFORD CODE|Town of Bedford|\d+ Attachment \d+(?::\d+)?|Supp \d+, \w+ \d{4}"
    r"|:\d+|\d\d - \d\d - \d{4})$"
)  # the last two: a page number and date in the footer
SUPERSCRIPT_RATIO = 0.8  # a span smaller than this share of the cell's largest text is a footnote marker


def _cell_text(page, bbox) -> str:
    """A cell's text with superscript footnote markers written as '(note N)'."""
    if bbox is None:
        return ""
    spans = []
    for b in page.get_text("dict", clip=pymupdf.Rect(bbox))["blocks"]:
        for line in b.get("lines", []):
            for s in line["spans"]:
                if s["text"].strip():
                    spans.append(s)
    if not spans:
        return ""
    big = max(s["size"] for s in spans)
    out = []
    for s in spans:
        text = s["text"].replace("\xa0", " ")
        if s["size"] < big * SUPERSCRIPT_RATIO and re.fullmatch(r"\s*[\d,\s]+\s*", text):
            notes = ", ".join(n for n in re.split(r"[,\s]+", text.strip()) if n)
            out.append(f" (note{'s' if ',' in notes else ''} {notes})")
        else:
            out.append(" " + text)
    return re.sub(r"\s+", " ", "".join(out)).replace(" (note", " (note").strip()


def _columns(table) -> list[tuple[float, float]]:
    """Column extents; slivers under 6 pt (rule artefacts the table finder reads as columns) join their neighbour."""
    xs = sorted({round(c[0], 1) for row in table.rows for c in row.cells if c} | {round(table.bbox[2], 1)})
    kept = [xs[0]]
    for x in xs[1:]:
        if x - kept[-1] >= 6:
            kept.append(x)
        else:
            kept[-1] = kept[-1] if len(kept) == 1 else x
    return list(zip(kept, kept[1:]))


def _cell_at(row, x0: float, x1: float):
    mid = (x0 + x1) / 2
    return next((c for c in row.cells if c and c[0] - 1 <= mid <= c[2] + 1), None)


def _header_rows(table) -> int:
    """The first row, and every row after it whose first cell is merged into the one above."""
    n = 1
    while n < len(table.rows) and table.rows[n].cells[0] is None:
        n += 1
    return n


def read_table(page, table) -> tuple[list[str], list[list[str]]]:
    """(column names, data rows) of one table on one page."""
    cols = _columns(table)
    nhead = _header_rows(table)
    names = []
    for x0, x1 in cols:
        mid = (x0 + x1) / 2
        parts = []
        for row in table.rows[:nhead]:
            for c in row.cells:
                if c and c[0] - 1 <= mid <= c[2] + 1:
                    t = _cell_text(page, c)
                    if t and t not in parts:
                        parts.append(t)
                    break
        names.append(" ".join(parts))
    rows: list[list[str]] = []
    first_box = None  # the previous data row's first cell
    bottom = 0.0  # the previous data row's lowest cell
    for row in table.rows[nhead:]:
        cells = [_cell_at(row, x0, x1) for x0, x1 in cols]
        first = cells[0]
        if rows and row.bbox[3] <= bottom + 1:
            # A sub-row inside the previous row's height: the table finder split its cells. A first cell here
            # is the rest of the previous row's first cell; read the joined box again.
            if first and first_box:
                first_box = pymupdf.Rect(first_box) | pymupdf.Rect(first)
                rows[-1][0] = _box_text(page, first_box)
            continue
        values = [_cell_text(page, c) for c in cells]
        if any(values):
            rows.append(values)
            first_box = first
            bottom = max(c[3] for c in cells if c)
    return names, rows


def _box_text(page, rect) -> str:
    """Words wholly inside a box (a clip would also catch letters of the lines around it)."""
    words = [w for w in page.get_text("words") if pymupdf.Rect(w[:4]) in rect + (-1, -1, 1, 1)]
    return re.sub(r"\s+", " ", " ".join(w[4] for w in sorted(words, key=lambda w: (round(w[3]), w[0])))).strip()


def _row_line(names: list[str], values: list[str]) -> str:
    """'RA: Minimum Frontage: 150; ...': the first column leads; a value repeated across merged cells once."""
    if len({v for v in values if v}) == 1:
        return next(v for v in values if v)  # a row spanning the table: a group heading or a note
    pairs, seen = [], {values[0]}
    for n, v in zip(names[1:], values[1:]):
        if v and (n, v) not in seen and not (v in seen and n == names[0]):
            pairs.append(f"{n}: {v}" if n else v)
            seen.add((n, v))
    return (values[0] + ": " if values[0] else "") + "; ".join(pairs)


def parse_attachment(path: Path, code: str, document_id: str, chapter: str) -> Section:
    """One attachment PDF as one section numbered 'Table N'."""
    doc = pymupdf.open(path)
    number = title = ""
    history: list[str] = []
    lines: list[str] = []
    notes: list[str] = []
    names: list[str] = []
    for page in doc:
        tables = page.find_tables().tables
        boxes = [pymupdf.Rect(t.bbox) for t in tables]
        for t in tables:
            page_names, rows = read_table(page, t)
            if not names or any(page_names):  # a continued table repeats its header, or carries none
                names = page_names if any(page_names) else names
            lines += [_row_line(names, r) for r in rows]
        outside = []
        for b in page.get_text("dict")["blocks"]:
            if any(pymupdf.Rect(b["bbox"]).intersects(box) for box in boxes):
                continue
            for line in b.get("lines", []):
                text = re.sub(r"\s+", " ", "".join(s["text"] for s in line["spans"]).replace("\xa0", " ")).strip()
                if text:
                    outside.append((line["bbox"][1], line["bbox"][0], text))
        # Above the table: number, title, history. A page without a table, after the first, holds notes only.
        top = min((box.y0 for box in boxes), default=0 if number else page.rect.y1)
        mid = page.rect.width / 2
        above = sorted((y, x, t) for y, x, t in outside if y < top)
        # Notes are often set in two columns: read the left column, then the right; a note's number and
        # its text sit side by side on one baseline.
        below = sorted(((x >= mid, round(y), x, t) for y, x, t in outside if y >= top))
        for _, _, text in above:
            if RUNNING_RE.match(text):
                continue
            m = TABLE_NO_RE.match(text)
            if m and not number:
                number = m.group(1)
            elif number and not title:
                title = text
            else:
                history.append(text)  # amendment history, "(All dimensions are in feet ...)"
        notes += [t for *_, t in below if not RUNNING_RE.match(t)]
    if not number:
        raise ValueError(f"{path}: no 'Table N' heading")
    body = [" ".join(history)] if history else []
    body += lines
    if notes:
        note_text = re.sub(r"^FOOTNOTES:\s*", "", re.sub(r"\s+", " ", " ".join(notes)))
        body.append("Notes: " + note_text)
    return Section(code, f"Table {number}", title, "Tables", f"Chapter {chapter}", 1, len(doc), lines=body,
                   document_id=document_id)  # fmt: skip
