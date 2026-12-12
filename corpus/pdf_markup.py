"""
Read legislative markup from a PDF: text struck through is deleted, text
underlined is inserted. Both are drawn as thin filled rectangles, not font
styles, so each character is classified by where a rectangle crosses it: near
the middle of the glyph is a strike, near the bottom an underline.

A line comes back as segments [(kind, text), ...] with kind "eq", "del" or "ins".
"""

from __future__ import annotations

from dataclasses import dataclass

Segment = tuple[str, str]

STRIKE_MAX = 0.75  # rectangle centre as a fraction of glyph height: below is strike, above is underline


@dataclass
class MarkedLine:
    page: int  # 1-based
    segments: list[Segment]

    @property
    def plain(self) -> str:
        """The line as printed, deletions included."""
        return "".join(t for _, t in self.segments)

    @property
    def new(self) -> str:
        """The line after the amendment: deletions removed."""
        return "".join(t for k, t in self.segments if k != "del")

    @property
    def marked(self) -> bool:
        return any(k != "eq" and t.strip() for k, t in self.segments)


def _rules(page) -> list:
    return [
        it[1]
        for dr in page.get_drawings()
        for it in dr["items"]
        if it[0] == "re" and it[1].height < 1.5 and it[1].width > 3
    ]


def _kind(bbox, rules) -> str:
    x0, y0, x1, y1 = bbox
    cx, h = (x0 + x1) / 2, max(y1 - y0, 1.0)
    for r in rules:
        ym = (r.y0 + r.y1) / 2
        if r.x0 - 0.5 <= cx <= r.x1 + 0.5 and y0 - 1 <= ym <= y1 + 2:
            return "del" if (ym - y0) / h < STRIKE_MAX else "ins"
    return "eq"


def page_lines(page, page_no: int) -> list[MarkedLine]:
    rules = _rules(page)
    out = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            segs: list[list] = []
            for span in line["spans"]:
                for ch in span["chars"]:
                    c = ch["c"]
                    # Whitespace takes the kind of the text around it: the rules under spaces are unreliable.
                    kind = segs[-1][0] if c.isspace() and segs else ("eq" if c.isspace() else _kind(ch["bbox"], rules))
                    if segs and segs[-1][0] == kind:
                        segs[-1][1] += c
                    else:
                        segs.append([kind, c])
            if segs:
                out.append(MarkedLine(page_no, [(k, t) for k, t in segs]))
    return out


def read_marked(path, first: int = 1, last: int | None = None) -> list[MarkedLine]:
    import pymupdf

    doc = pymupdf.open(path)
    last = min(last or doc.page_count, doc.page_count)
    lines: list[MarkedLine] = []
    for i in range(first - 1, last):
        lines.extend(page_lines(doc[i], i + 1))
    return lines
