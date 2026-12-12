"""
Reader for the Massachusetts State Building Code, 10th edition (780 CMR), as
published by the Secretary of the Commonwealth (sources/documents/ma.toml:
MA-780CMR1, MA-780CMR51).

780 CMR states each change in prose before the new text, e.g.

    Revise and replace section R311.2: Egress Doors as follows:
    R311.2 Egress Doors.  <new text>
    Delete all of section R301.2.1.5 Topographic wind effects.

This module only reads the document: it drops the running page headers, takes
Chapter 1 whole when Massachusetts replaces it ("Chapter 1 Delete in its
entirety", or 780 CMR 1.00, which is Chapter 1 "Unique to Massachusetts"),
follows the chapter and appendix headings, and joins instructions that wrap.
The instructions are interpreted by the shared rules (corpus/amend/rules.py).

Massachusetts-specific handling:
- Chapter 1: every base Chapter 1 section is deleted and Massachusetts' added
- "APPENDIX XX ... - RESERVED": the appendix is not adopted (rule appendix-reserved)
- the residential energy chapter (R11) is ignored: it is answered by the energy code type

The generated text mixes Massachusetts' wording with amended ICC text, so it
is built only from the user's own copy and stays in the local database.
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf

from ...pdf_text import pdf_lines

from .. import register
from ..core import HEAD_RE, Builder, Generated, Item, TraceEntry, body_sections, targets_in, unused_overrides
from ..rules import DEFAULT_RULES, INSTR_RE, NUM, interpret

HEADER_RE = re.compile(
    r"^\s*(780 CMR:\s+STATE BOARD OF BUILDING REGULATIONS AND STANDARDS|[\d.]+:\s+continued"
    # mass.gov's unofficial chapter copies
    r"|THIS IS AN UNOFFICIAL COPY OF THE REGULATIONS.*|COMMONWEALTH"
    r"|780 CMR: MASSACHUSETTS AMENDMENTS TO THE INTERNATIONAL BUILDING CODE 2021)\s*$"
)
# In mass.gov's copies: page numbers and the labels of figures that are images.
VISUAL_NOISE_RE = re.compile(r"^\s*(\d{1,3}|FIGURE\s+\d{3,4}(\.\d+)*)\s*$")
CHAPTER_RE = re.compile(r"^\s*CHAPTERS?\s+R?\d+\b")
APPENDIX_RE = re.compile(r"^\s*APPENDIX\s+(?P<app>[A-Z]{2})\b")
CH1_RE = re.compile(r"^(?:Table\s+)?R?1\d\d(?=[.:(]|$)")  # Chapter 1 sections, not appendix AS101 etc.
RULES = DEFAULT_RULES


def read_lines(path: Path) -> list[tuple[int, str]]:
    """(page, line) without the running page headers.

    mass.gov's chapter copies store some text out of reading order (the end of Table 1604.11 after the
    instruction that follows it), so they are read in visual order. The Secretary of the Commonwealth's
    PDFs read correctly in stored order.
    """
    visual = "UNOFFICIAL COPY" in pymupdf.open(path)[0].get_text()
    return [
        (page, line)
        for page, line in pdf_lines(path, sort=visual)
        if not HEADER_RE.match(line) and not (visual and VISUAL_NOISE_RE.match(line))
    ]


# mass.gov's copies often head an instruction with the section's number and title:
# "406.6.4 Mechanical-access enclosed parking garages. Revise as follows." The title is dropped.
TITLED_RE = re.compile(
    rf"^\s*(?:\[\w+\]\s*)?(?P<num>{NUM})\s+[A-Z][^.]{{0,120}}\.\s+(?P<rest>(?:Revise|Add|Delete|Replace|Insert|Amend"
    r"|Change)\b.*)$"
)


# ...or with a bare number, or a tagged one: "1610 Replace section as follows:", "[F] 508.5.7 Change ...".
NUMBERED_RE = re.compile(
    r"^\s*(?:\[\w+\]\s*)?(?P<num>\d{3,4}(?:\.\d+)*)\s+"
    r"(?P<rest>(?:Revise|Add|Delete|Replace|Insert|Amend|Change(?=(?:[^.]|\.\d)*\sto\s))\b.*)$"
)  # "Change A to B", but not the heading "3001.5 Change in Use."
# "SECTION 1610 LATERAL SOIL AND HYDROSTATIC LOADS 1610.1 General. ..." on one line: keep from "1610.1".
SECTION_RUN_ON_RE = re.compile(r"^\s*SECTION\s+\d{3,4}\s+[A-Z][A-Z0-9 ,&'/-]+?\s+(?P<head>\d{3,4}\.\d+\s+[A-Z].*)$")


def _titled(line: str) -> re.Match | None:
    return TITLED_RE.match(line) or NUMBERED_RE.match(line)


def _is_instruction(line: str) -> bool:
    if _titled(line):
        return True
    if not INSTR_RE.match(line):
        return False
    low = line.lower()
    if re.match(rf"^\s*(?:TABLE\s+)?{NUM}", line) and not re.search(
        r"\b(amend|as follows|subsection|the section)\b", low
    ):
        return False
    return "as follow" in low or line.rstrip().endswith((":", ".", '"')) or '"' in line or len(line) < 100


def _structural(line: str) -> bool:
    return bool(_is_instruction(line) or HEAD_RE.match(line) or APPENDIX_RE.match(line) or CHAPTER_RE.match(line))


def parse_items(lines: list[tuple[int, str]]) -> tuple[list[str], list[Item]]:
    """Chapter 1 text (when Massachusetts replaces it whole) and the instruction items after it."""
    chapter1: list[str] = []
    items: list[Item] = []
    region = ""
    i = 0
    opening = " ".join(ln for _, ln in lines[:2])
    whole_ch1 = re.search(r"Chapter 1 Delete in its entirety|CHAPTER 1:.*Unique to Massachusetts", opening)
    if whole_ch1:
        i = next((n for n, (_, ln) in enumerate(lines) if "PART 1" in ln), 0)
        while i < len(lines) and not re.match(r"^\s*CHAPTER 2\b", lines[i][1]):
            chapter1.append(lines[i][1])
            i += 1
    cur: Item | None = None
    while i < len(lines):
        page, line = lines[i]
        if APPENDIX_RE.match(line) or CHAPTER_RE.match(line) and not INSTR_RE.search(line.split(":")[-1]):
            # A heading may wrap ("APPENDIX AB - ... \n ... - RESERVED"); join until the next structural line.
            head = line
            while i + 1 < len(lines) and not _structural(lines[i + 1][1]) and len(head) < 300:
                i += 1
                head += " " + lines[i][1].strip()
            region = " ".join(head.split())
            if APPENDIX_RE.match(line) and "RESERVED" in region.upper():
                items.append(Item(page, f"Appendix {APPENDIX_RE.match(line).group('app')} reserved", [], region))
            cur = None
            i += 1
            continue
        if (
            cur is not None
            and "definition" in cur.instruction.lower()
            and re.match(r"^\s*(Add|Revise)(\s+as follows|\s+the following)?\s*$", line)
        ):
            i += 1
            continue
        if _is_instruction(line) or CHAPTER_RE.match(line):
            titled = _titled(line)
            text = f"{titled.group('num')} {titled.group('rest').strip()}" if titled else line.strip()
            # An instruction may wrap: join until it ends, its quotes balance, and the next line is not text of it.
            while i + 1 < len(lines) and not re.search(r"as follows?\s*[:.\"]?\s*$", text, re.I) and (
                text.count('"') % 2 == 1
                or (not re.search(r"(as follows?\s*[:.\"]?|:)\s*$", text, re.I) and not text.endswith(".")
                    and not HEAD_RE.match(lines[i + 1][1]) and not _is_instruction(lines[i + 1][1]))
            ):  # fmt: skip
                i += 1
                text += " " + lines[i][1].strip()
                if len(text) > 400:
                    break
            text = " ".join(text.split())
            # mass.gov's copies often run the new text on after "as follows:" on the same line.
            inline = re.match(r"^(.*?\bas follows?\s*[:.])\s+(\S.*)$", text, re.I)
            cur = Item(page, inline.group(1) if inline else text, [inline.group(2)] if inline else [], region)
            items.append(cur)
        elif cur is not None:
            run_on = SECTION_RUN_ON_RE.match(line)
            cur.body.append(run_on.group("head") if run_on else line)
        i += 1
    return chapter1, items


def _energy(item: Item) -> bool:
    return "energy efficiency" in item.region.lower() or "[RE]" in item.region or "[CE]" in item.region


def _iebc(item: Item) -> bool:
    """780 CMR's Chapter 34 amends the International Existing Building Code, not the IBC (whose Chapter 34 is
    reserved), so its section numbers would collide with the IBC's."""
    return "EXISTING BUILDING CODE" in item.region.upper()


def build_ops(
    chapter1: list[str], items: list[Item], code: str, base: dict, label: str, overrides: list[dict] = ()
) -> Generated:
    b = Builder(base, code)
    used = 0
    if chapter1:
        ref = f"{label} Chapter 1 (Unique to Massachusetts)"
        for k in [k for k in base if CH1_RE.match(k)]:
            b.delete(k, ref)
        for num, title, text in body_sections(chapter1):
            if num:
                b.put(b.key(num), title, text, ref)
        used += 1
        b.trace.append(TraceEntry(1, "chapter-1-replaced", ["Chapter 1"], "applied"))
    for item in items:
        targets = [b.key(t) for t in targets_in(item.instruction)]
        if _energy(item):
            b.trace.append(TraceEntry(item.page, "energy-region", targets, "ignored", item.doc))
            continue  # reported once in generate()
        if _iebc(item):
            b.trace.append(TraceEntry(item.page, "iebc-region", targets, "ignored", item.doc))
            continue
        used += 1
        interpret(b, item, targets, label, RULES, overrides)
    b.warnings.extend(unused_overrides(list(overrides), items))
    return Generated(b.ops(), b.warnings, used, b.trace)


@register("ma-780cmr")
def generate(paths: list[Path], code: str, base: dict, label: str, overrides: list[dict] = ()) -> Generated:
    """Every file in order: 780 CMR 1.00 or 51.00, then (for the IBC) mass.gov's chapter files."""
    chapter1: list[str] = []
    items: list[Item] = []
    for path in paths:
        ch1, file_items = parse_items(read_lines(path))
        doc = path.stem.split("-")[0] if len(paths) > 1 else ""  # "780001", "ch16"
        for item in file_items:
            item.doc = doc
        chapter1 += ch1
        items += file_items
    gen = build_ops(chapter1, items, code, base, label, overrides)
    if any(_energy(i) for i in items):
        if code == "IRC":
            gen.warnings.append(
                f"{label}: Chapter R11 (energy) amendments are not applied here: Massachusetts uses "
                "the IECC residential provisions as amended, answered by the energy code type"
            )
        else:
            gen.warnings.append(f"{label}: Chapter 13 (energy efficiency) amendments are not applied here: they "
                                "are answered by the energy code type")  # fmt: skip
    if any(_iebc(i) for i in items):
        gen.warnings.append(f"{label}: Chapter 34 amends the International Existing Building Code, which is not in "
                            "the corpus; its amendments are not applied")  # fmt: skip
    return gen
