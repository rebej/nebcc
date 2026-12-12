"""
Rhode Island State Building Code (510-RICR-00-00): SBC-1 amends the 2021 IBC,
SBC-2 the 2021 IRC.

The regulation goes chapter by chapter ("Chapter 4 is adopted with the
following changes.") and words each change in a few fixed ways:

    906 Delete IBC section 906 in its entirety (including 906.1 through 906.10) and
    substitute the following:
    906 Portable Fire Extinguishers
    Portable Fire Extinguishers shall be provided in accordance with ...

    R309.5 Delete IRC section R309.5 without substitution.
    R703.18 Add the following new section:
    Chapter 27 is deleted and not adopted as part of the Rhode Island Building Code.
    Section R313 Automatic Fire Sprinkler Systems is deleted without substitution; ...
    The following Appendices to IBC 2021 are adopted: C, E, F, G, H, and I.

This reader rewrites the "Delete ... and substitute" wording into the shared
rules' "Replace ... as follows:", joins a heading's number and title onto one
line, and handles the chapter, appendix and table statements itself. The
snow, wind and frost table (section 1.4 or 2.4 of the regulation) replaces the
IBC or IRC table the regulation names.
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf

from ...pdf_text import pdf_lines

from .. import register
from ..core import (
    NUM,
    Builder,
    Generated,
    Item,
    TraceEntry,
    appendix_of,
    chapter_keys,
    is_appendix,
    targets_in,
    unused_overrides,
)
from ..rules import DEFAULT_RULES, interpret

RULES = DEFAULT_RULES

# Section numbers as Rhode Island prints them, bare ones included ("103", "906").
RNUM = rf"(?:(?:Table\s+)?{NUM}(?:\(\d+\))?|\d{{3,4}})"
LEAD_RE = re.compile(rf"^\s*(?P<lead>{RNUM}(?:(?:\s*(?:,|and|through))+\s*{RNUM})*,?)\s+(?P<rest>.*)$")
NUMS_ONLY_RE = re.compile(rf"^(?:{RNUM}|,|and|through|\s)+$")
VERB_RE = re.compile(r"^(?:Delete|Add|Insert|Replace|Revise|Amend)\b")
LONE_NUM_RE = re.compile(rf"^\s*{RNUM}\s*$")
CHAPTER_HEAD_RE = re.compile(r"^\s*Chapter\s+(\d+)\s*:?\s+\S")
CHAPTER_STATUS_RE = re.compile(r"^\s*Chapter\s+(\d+)\s+is\s+(adopted|deleted)\b", re.I)
SECTION_DELETED_RE = re.compile(r"^\s*Section\s+([A-Z]?\d{3,4})\b.*?\bis deleted without substitution", re.I)
APPENDICES_RE = re.compile(r"Appendices\s+(?:to\s+I[BR]C\s+2021\s+)?are adopted:\s*(?P<list>.+?)\.?\s*$", re.I)
TABLE_START_RE = re.compile(r"^\s*(?:[12]\.4\s*$|[12]\.4\s+Rhode Island Snow)")
PART_RE = re.compile(r"^\s*Part\s+[IVX]+\s+[–-]")


def read_lines(path: Path) -> list[tuple[int, str]]:
    return list(pdf_lines(path))


def table_text(path: Path) -> tuple[int, str] | None:
    """The regulation's snow, wind and frost table, read in visual order: (page, text)."""
    doc = pymupdf.open(path)
    for i, page in enumerate(doc):
        text = page.get_text(sort=True)
        m = re.search(r"Rhode Island Snow Load, Wind Speed and Frost Depth Table", text)
        if not m:
            continue
        parts = [text[m.start() :]]
        for later in doc.pages(i + 1):
            t = later.get_text(sort=True)
            stop = re.search(r"510-RICR-00-00-\d\s*\n\s*TITLE 510", t)
            parts.append(t[: stop.start()] if stop else t)
            if stop:
                break
        return i + 1, " ".join(" ".join(parts).split())
    return None


def _instruction(text: str) -> str:
    """Rhode Island's wording in the shared rules' terms."""
    m = LEAD_RE.match(text)
    lead, rest = (m.group("lead").rstrip(","), m.group("rest")) if m and VERB_RE.match(m.group("rest")) else ("", text)
    t = rest
    subst = re.match(
        r"^Delete\s+(?:(?:IBC|IRC)\s+)?(?:sections?\s+|Table\s+)?(?P<what>.*?)\s*(?P<whole>in its entirety\b.*?)?"
        r"\s*and substitute(?: with)? the following\s*:?$",
        t,
        re.I,
    )
    if subst:
        what = subst.group("what").strip().rstrip(",")
        # "Delete IBC section 101.1 Title and ...": the section's title is not a target; "Delete the only
        # exception to IRC section R311.3 and substitute": the new text is the whole of the lead section.
        what = what if what and NUMS_ONLY_RE.match(what) else (targets_in(what)[:1] or [lead])[0] if what else lead
        if "exception" in subst.group("what").lower() and lead:
            what = lead
        if subst.group("whole"):
            return f"Replace the entirety of section {what} as follows:"
        return f"Replace section {what} as follows:"
    if re.match(r"^Delete and substitute the following\s*:?$", t, re.I):
        return f"Replace section {lead} as follows:"
    plain = re.match(r"^Delete\s+(?:(?:IBC|IRC)\s+)?sections?\s+(?P<what>.+?)\s+without substitution\.?$", t, re.I)
    if plain:
        return f"Delete sections {plain.group('what')}."
    if re.match(r"^Add the following (?:new )?sections?\b", t, re.I) and lead and not targets_in(t):
        return f"{lead} {t}"
    return f"{lead} {t}".strip()


def _heading_lines(body: list[str]) -> list[str]:
    """Join a heading split over lines ("429" / "Manufactured Homes." or "R101.1 Title" / text) into one."""
    out: list[str] = []
    i = 0
    while i < len(body):
        line = re.sub(r"^([A-Z]?\d{3,4}(?:\.\d+)+)([A-Z][a-z])", r"\1 \2", body[i].strip())  # "P2603.5.1Sewer"
        nxt = body[i + 1].strip() if i + 1 < len(body) else ""
        if LONE_NUM_RE.match(line) and nxt and re.match(r"^[A-Z][^.]{0,80}\.?$", nxt) and len(nxt) < 80:
            out.append(f"{line} {nxt.rstrip('.')}.")
            i += 2
            continue
        m = re.match(rf"^((?:Section\s+)?{RNUM})\s+([A-Z][A-Za-z ,'/&()-]{{1,80}}?)[.:]?$", line)
        if m and nxt and not nxt[:1].islower() and (out == [] or out[-1].rstrip().endswith((".", ":"))):
            out.append(f"{m.group(1)} {m.group(2)}.")
            i += 1
            continue
        out.append(line)
        i += 1
    return out


def _names_state_table(item: Item) -> bool:
    return bool(re.search(r"substitute the Table (?:below )?in § [12]\.4", item.instruction, re.I))


def parse(lines: list[tuple[int, str]]) -> tuple[list[Item], list[tuple[int, str, str]]]:
    """Instruction items, and the reader's own statements: (page, kind, value), kind chapter-deleted,
    section-deleted, appendices or table-at."""
    items: list[Item] = []
    stmts: list[tuple[int, str, str]] = []
    cur: Item | None = None
    region = ""
    started = False
    i = 0
    while i < len(lines):
        page, line = lines[i]
        s = line.strip()
        if not started:
            started = bool(re.match(r"^I[BR]C 2021 is Adopted with the Following", s, re.I))
            i += 1
            continue
        if TABLE_START_RE.match(s):
            break
        if (m := CHAPTER_STATUS_RE.match(s)) is not None:
            if m.group(2).lower() == "deleted":
                stmts.append((page, "chapter-deleted", m.group(1)))
            cur = None
        elif (m := SECTION_DELETED_RE.match(s)) is not None:
            stmts.append((page, "section-deleted", m.group(1)))
            cur = None
        elif CHAPTER_HEAD_RE.match(s) or PART_RE.match(s) or re.match(r"^Appendi(?:x|ces)\b", s):
            if (m := APPENDICES_RE.search(" ".join(x for _, x in lines[i : i + 2]))) is not None:
                stmts.append((page, "appendices", m.group("list")))
            region = s
            cur = None
        elif re.match(r"^(?:All other|Refer to)\b", s):
            cur = None
        else:
            text, j = s, i
            if LONE_NUM_RE.match(s) and i + 1 < len(lines) and VERB_RE.match(lines[i + 1][1].strip()):
                j, text = i + 1, f"{s} {lines[i + 1][1].strip()}"
            m = LEAD_RE.match(text)
            if VERB_RE.match(text) or (m and VERB_RE.match(m.group("rest"))):
                while (
                    not text.rstrip().endswith((":", "."))
                    and j + 1 < len(lines)
                    and j - i < 3
                    and not re.match(rf"^\s*(?:{RNUM}(?:\s+[A-Z]|\s*$)|Exceptions?\b)", lines[j + 1][1])  # new text
                ):
                    j += 1
                    text += " " + lines[j][1].strip()
                cur = Item(page, _instruction(" ".join(text.split())), [], region, bare_heads=True)
                items.append(cur)
                i = j
            elif cur is not None:
                cur.body.append(s)
        i += 1
    for item in items:
        item.body = _heading_lines(item.body)
    return items, stmts


def build_ops(
    items: list[Item],
    stmts: list[tuple[int, str, str]],
    table: tuple[int, str] | None,
    code: str,
    base: dict,
    label: str,
    overrides: list[dict] = (),
) -> Generated:
    b = Builder(base, code)
    used = 0
    for page, kind, value in stmts:
        ref = f"{label} p. {page}"
        if kind == "chapter-deleted":
            for k in chapter_keys(base, code, int(value)):
                b.delete(k, f"{ref}: Chapter {value} is deleted")
            b.trace.append(TraceEntry(page, "chapter-deleted", [f"Chapter {value}"], "applied"))
        elif kind == "section-deleted":
            gone = [k for k in base if re.match(rf"^(?:Table\s+)?{re.escape(value)}(?:[.(]|$)", k)]
            for k in gone:
                b.delete(k, f"{ref}: Section {value} is deleted")
            b.trace.append(TraceEntry(page, "section-deleted", [value], "applied" if gone else "skipped"))
            if not gone:
                b.warnings.append(f"{ref}: Section {value} is deleted, but it is not in the base document")
        elif kind == "appendices":
            kept = {a.strip().upper() for a in re.split(r",|\band\b", value) if a.strip()}
            for k in [k for k in base if is_appendix(k, code) and appendix_of(k, code) not in kept]:
                b.delete(k, f"{ref}: appendix not adopted")
            b.trace.append(TraceEntry(page, "appendices-adopted", sorted(kept), "applied"))
        used += 1
    table_key = None
    # State-table items go last: SBC-2 also replaces the same table with its own climatic criteria, and the
    # town-by-town table then follows that text instead of being overwritten by it.
    items = [i for i in items if not _names_state_table(i)] + [i for i in items if _names_state_table(i)]
    for item in items:
        targets = [b.key(t) for t in targets_in(item.instruction)]
        if len(targets) > 1 and targets[0] not in base and any(t in base for t in targets[1:]):
            targets = targets[1:]  # "2303.11 Add the following exception to IBC section 2303.1.1": a misprint
        whole = re.match(r"^Replace the entirety of section (\d{3,4}) as follows", item.instruction)
        if whole:  # a bare number is not a target the shared rules see: remove the old subsections here
            for k in [k for k in base if re.match(rf"^(?:Table\s+)?{whole.group(1)}(?:[.(]|$)", k)]:
                b.delete(k, f"{label} {item.ref}")
        bare = re.match(r"^Delete sections (\d{3,4})\.$", item.instruction)
        if bare:  # "Delete IBC section 103 without substitution": the whole section
            used += 1
            gone = [k for k in base if re.match(rf"^(?:Table\s+)?{bare.group(1)}(?:[.(]|$)", k)]
            for k in gone:
                b.delete(k, f"{label} {item.ref}")
            b.trace.append(TraceEntry(item.page, "section-deleted", [bare.group(1)], "applied" if gone else "skipped"))
            continue
        for gone in re.findall(rf"Delete without substitution section ({RNUM})", " ".join(item.body)):
            key = b.key(gone if gone in base or code != "IRC" else f"R{gone}")  # in a table note: "section 302.13"
            if b.current(key) is not None:
                b.delete(key, f"{label} {item.ref} (in the new text)")
                b.trace.append(TraceEntry(item.page, "embedded-delete", [key], "applied"))
        if _names_state_table(item):
            used += 1
            key = next((t for t in targets if t.startswith("Table")), None) or next(
                (k for k in (f"Table {t}" for t in targets) if k in base), None
            )
            if table and key:
                ref = f"{label} p. {table[0]}: snow, wind and frost table"
                changed = key in b.work and b.work[key]["text"] is not None
                cur = b.current(key)
                b.put(
                    key,
                    cur[0] if changed and cur else None,
                    f"{cur[1]} {table[1]}" if changed and cur else table[1],
                    ref,
                )
                b.trace.append(TraceEntry(item.page, "state-table", [key], "applied"))
                table_key = key
            elif table_key:  # wind speeds (IBC 1609.3 has figures, no table): in the one state table
                b.trace.append(TraceEntry(item.page, "state-table", [table_key], "ignored"))
            else:
                b.warnings.append(f"{label} {item.ref}: the state table could not be placed")
                b.trace.append(TraceEntry(item.page, "state-table", targets, "skipped"))
            continue
        used += 1
        interpret(b, item, targets, label, RULES, overrides)
    b.warnings.extend(unused_overrides(list(overrides), items))
    return Generated(b.ops(), b.warnings, used, b.trace)


@register("ri-sbc")
def generate(paths: list[Path], code: str, base: dict, label: str, overrides: list[dict] = ()) -> Generated:
    (path,) = paths
    items, stmts = parse(read_lines(path))
    return build_ops(items, stmts, table_text(path), code, base, label, overrides)
