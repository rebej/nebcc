"""
Reader and interpreter for the New Hampshire Building Code Review
Board's courtesy summary of amendments (a PDF the user downloads; see
sources/documents/nh.toml, NH-AMEND-2021).

The summary has one part per code ("International Residential Code® 2021
amendments" ... "End of ..."), and in each part items such as

    Amend Section R313.2 as follows (RE-21-07-23):
    <the section reprinted, deletions struck through, insertions underlined>

Each item becomes operations on the base document's sections:
- a reprinted section that exists in the base: its marked changes are applied
  to the base text (corpus.amend.markup.apply_markup) -> ``replace``
- a section or definition that does not exist and is all inserted -> ``add``
- "Delete Chapter(s) N" -> ``delete`` for every section in those chapters,
  then ``add`` for any sections that follow
- reprinted text with no marks (context) is ignored

The generated text mixes NH's amendments with reprinted ICC text, so it is
built only from the user's own copy and stays in the local database
(docs/licensing.md). The committed set file (corpus/data/amendments/) holds
only the adoption, the source id, overrides and caveats.

Anything that cannot be applied becomes a warning; nothing is dropped silently.

The summary marks its changes instead of describing them in prose, so it has
its own interpreter here rather than the shared rules (corpus/amend/rules.py).
Each item's outcome goes in the trace: rule "markup" (marked changes applied),
"delete-chapters", or "override" (skipped by the set file's [[override]] id).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from ..markup import apply_markup
from ..ops import AmendmentOp
from ...pdf_markup import MarkedLine, Segment, read_marked
from ...snapshot_builder import chapter_of
from .. import register
from ..core import Generated, TraceEntry, resolve_key

PARTS = {
    "International Residential Code": "IRC",
    "International Building Code": "IBC",
}
ID = r"[A-Z]{2}-\d\d-\d\d-\d\d(?:-R\d)?"
PART_RE = re.compile(r"^(International [A-Za-z ]+?Code|NFPA 70)\W*\s*(\d{4}) amendments\s*$")
HEAD_RE = re.compile(rf"^(Amend|Add|Delete)\b(.*?)\(({ID}(?:\s*(?:,|and)\s*{ID})*)\)\s*:?\s*$")
HEAD_START_RE = re.compile(r"^(Amend|Add|Delete)\b.*(as follows|in its entirety)")
TARGET_RE = re.compile(
    r"\b(Section|Table|TABLE|Chapter|Appendix)\s+([A-Z]{0,2}\d{1,4}(?:\.\d+)*(?:\(\d+\))?|[A-Z]{1,2}\b)"
)
NUM = r"[A-Z]{0,2}\d{3,4}(?:\.\d+)+"
SECTION_LINE_RE = re.compile(rf"^\s*(?:\[[A-Z]+\]\s*)?(?:TABLE\s+)?({NUM})\.?(?=\s|[A-Z])\s*([A-Z].*)$")
# "TABLE 307.1(1)", "[F] TABLE 414.5.1 EXPLOSION CONTROL REQUIREMENTS"
TABLE_LINE_RE = re.compile(rf"^\s*(?:\[[A-Z]+\]\s*)?TABLE\s+({NUM}(?:\(\d+\))?)(?:\s.*)?$")
DEF_LINE_RE = re.compile(r"^\s*(?:\[[A-Z]+\]\s*)?([A-Z][A-Za-z0-9’'/\- ]{1,60}?)\.\s+\S")
CHAPTERS_RE = re.compile(r"Chapters?\s+(\d+)(?:\s*[–-]\s*(\d+))?")
WRAPPED_REF_RE = re.compile(r"\b(?:Sections?|Tables?|Figures?|Chapters?|through|and|or)\s*$")
SKIP_LINE_RE = re.compile(r"^\s*(\d+|\[[^\]]*(unchanged|no change)[^\]]*\]|CHAPTER \d+.*|End of .*)\s*$", re.I)
INSTRUCTION_RE = re.compile(r"^\s*Delete Chapters? .* (entirety|refer)", re.I)


@dataclass
class Item:
    code: str
    verb: str
    heading: str
    ids: list[str]
    page: int
    lines: list[MarkedLine] = field(default_factory=list)

    @property
    def ref(self) -> str:
        return f"NH {' and '.join(self.ids)} (summary p. {self.page})"

    @property
    def default_target(self) -> str | None:
        m = TARGET_RE.search(self.heading)
        if not m:
            return None
        kind, num = m.groups()
        return f"Table {num}" if kind.lower() == "table" else (f"Chapter {num}" if kind == "Chapter" else num)

    @property
    def effective(self) -> date | None:
        """Amendments approved in 2025 (ID suffix -25) took effect with HB 134-2025 on 2025-07-01."""
        years = [int(i.split("-")[3]) for i in self.ids]
        return date(2025, 7, 1) if max(years) >= 25 else None


def parse_items(lines: list[MarkedLine]) -> list[Item]:
    """Split the summary into items, keeping only the parts in PARTS."""
    items: list[Item] = []
    code = None
    pending = ""
    for ln in lines:
        text = ln.plain.strip()
        part = PART_RE.match(text)
        if part:
            code = PARTS.get(part.group(1))
            continue
        if text.startswith("End of "):
            code = None
            continue
        if code is None:
            continue
        if pending:
            text, pending = pending + ("" if pending.endswith("-") else " ") + text, ""
        head = HEAD_RE.match(text)
        if head:
            ids = re.findall(ID, head.group(3))
            items.append(Item(code, head.group(1), text, ids, ln.page))
            continue
        if HEAD_START_RE.match(text) and not ln.marked and "(" in text and ")" not in text.split("(")[-1]:
            pending = text  # heading whose amendment ids wrap onto the next line
            continue
        if items:
            items[-1].lines.append(ln)
    return items


@dataclass
class Chunk:
    key: str
    title: str | None
    segments: list[Segment]
    old_key: str | None = None  # set when the item renumbers the section (old number struck, new underlined)
    number_inserted: bool = False  # the section number itself is underlined: a new section
    struck: bool = False  # the section number itself is struck: the section is deleted
    raw: list[str] = field(default_factory=list)  # the new wording of each line, heading included

    @property
    def marked(self) -> bool:
        return any(k != "eq" and t.strip() for k, t in self.segments)

    @property
    def all_inserted(self) -> bool:
        return all(k == "ins" or not t.strip() for k, t in self.segments)

    @property
    def mostly_inserted(self) -> bool:
        """At least 80% underlined: a new section whose heading or superscripts escaped the underline."""
        ins = sum(len("".join(t.split())) for k, t in self.segments if k == "ins")
        total = sum(len("".join(t.split())) for _, t in self.segments)
        return total > 0 and ins / total >= 0.8

    @property
    def new_text(self) -> str:
        return " ".join("".join(t for k, t in self.segments if k != "del").split())


def _def_prefix(target: str | None, base_keys: set[str]) -> str | None:
    """The definitions section a target belongs to (R202, AQ102), if the base stores definitions under it."""
    if not target:
        return None
    for cand in (target, target.rsplit(".", 1)[0]):
        if any(k.startswith(cand + ":") for k in base_keys):
            return cand
    return None


def _strip_title(chunk: Chunk) -> tuple[str | None, str]:
    """An added section's title and body (the heading was cut off when the chunk was made)."""
    text = chunk.new_text
    if chunk.title:
        return chunk.title, text
    if chunk.key.startswith("Table "):
        # A table's heading is its leading all-capitals words; a footnote letter or a cell ends it.
        words = text.split()
        n = next((i for i, w in enumerate(words) if w != w.upper() or not any(ch.isalpha() for ch in w)), len(words))
        if 0 < n < len(words):
            return " ".join(words[:n]), " ".join(words[n:])
        return None, text
    m = re.match(rf"^(?:\[[A-Z]+\]\s*)?(?:TABLE\s+)?(?:{NUM})?\.?\s*([^.]{{1,120}}?)\.\s*(.*)$", text)
    if m and m.group(2):
        return m.group(1).strip(), m.group(2).strip()
    return chunk.title, text


def chunk_item(item: Item, base_keys: set[str]) -> list[Chunk]:
    """Cut an item's body at each section number or defined term."""
    chunks: list[Chunk] = []
    target = item.default_target
    current = Chunk(resolve_key(target, base_keys, item.code) if target else "", None, [])
    prefix = _def_prefix(current.key, base_keys)
    prev_plain = ""
    for ln in item.lines:
        plain = ln.plain
        # A number at the start of a line that continues "... in accordance with Section" is a wrapped
        # reference, not a new section heading.
        wrapped_ref = bool(WRAPPED_REF_RE.search(prev_plain))
        prev_plain = plain
        if SKIP_LINE_RE.match(plain) or INSTRUCTION_RE.match(plain):
            continue
        old_line = "".join(t for k, t in ln.segments if k != "ins")
        sec = None if wrapped_ref else TABLE_LINE_RE.match(ln.new) or SECTION_LINE_RE.match(ln.new)
        sec_old = None if wrapped_ref else TABLE_LINE_RE.match(old_line) or SECTION_LINE_RE.match(old_line)
        is_table = bool(TABLE_LINE_RE.match(ln.new if sec else old_line))
        first_kind = next((k for k, t in ln.segments if t.strip()), "eq")
        if sec_old and not sec and first_kind == "del":  # a whole section struck out
            chunks.append(current)
            num = sec_old.group(1)
            key = resolve_key(f"Table {num}" if is_table else num, base_keys, item.code)
            current = Chunk(key, None, [], struck=True)
            prefix = None
            current.segments.extend(ln.segments)
            continue
        dfn = DEF_LINE_RE.match(plain) if prefix and not sec else None
        resolved = resolve_key(sec.group(1), base_keys, item.code) if sec else ""
        if sec and (resolved in base_keys or resolved[:2] == (target or "")[:2] or item.verb != "Amend"):
            chunks.append(current)
            num = sec.group(1)
            key = resolve_key(f"Table {num}" if is_table else num, base_keys, item.code)
            title = None if is_table else sec.group(2).split(".")[0].strip()
            title = title if _is_title(title) else None
            current = Chunk(key, title, [], number_inserted=first_kind == "ins")
            if sec_old and sec_old.group(1) != sec.group(1):
                current.old_key = resolve_key(sec_old.group(1), base_keys, item.code)
            prefix = _def_prefix(key, base_keys)
        elif dfn and (dfn.group(1).isupper() or len(dfn.group(1).split()) <= 4):
            chunks.append(current)
            term = dfn.group(1).strip().upper()
            current = Chunk(f"{prefix}:{term}", term, [])
            current.raw.append(ln.new)
            current.segments.extend(_cut(list(ln.segments), dfn.end(1) + 1))  # base text omits the term
            continue
        current.raw.append(ln.new)
        segs = list(ln.segments)
        if (sec or sec_old) and not current.segments:
            segs = _drop_heading(segs)
        if current.segments:
            last_kind, last_text = current.segments[-1]
            joiner = "" if last_text.rstrip().endswith("-") and plain[:1].islower() else " "
            current.segments[-1] = (last_kind, last_text.rstrip() + joiner)
        current.segments.extend(segs)
    chunks.append(current)
    return [c for c in chunks if c.segments or c.old_key or c.struck or c.title]


HEADING_RE = re.compile(rf"^\s*(?:\[[A-Z]+\]\s*)?(?:TABLE\s+)?(?:{NUM}(?:\(\d+\))?)+\.?\s*(?:([^.]{{1,120}}?)\.\s+|$)")
NUMBER_RE = re.compile(rf"^\s*(?:\[[A-Z]+\]\s*)?(?:TABLE\s+)?(?:{NUM}(?:\(\d+\))?)+\.?\s*")


def _is_title(text: str | None) -> bool:
    """Section titles are short labels, not sentences."""
    return text is not None and len(text.split()) <= 12 and " shall " not in f" {text} "


def _drop_heading(segs: list[Segment]) -> list[Segment]:
    """Remove a reprinted section's number and title: base text stores neither."""
    plain = "".join(t for _, t in segs)
    m = HEADING_RE.match(plain)
    if not m or (m.group(1) is not None and not _is_title(m.group(1))):
        m = NUMBER_RE.match(plain)
    if not m:
        return segs
    return _cut(segs, m.end())


def _cut(segs: list[Segment], cut: int) -> list[Segment]:
    """Drop the first ``cut`` characters of a line's segments."""
    out = []
    for k, t in segs:
        if cut >= len(t):
            cut -= len(t)
            continue
        out.append((k, t[cut:]))
        cut = 0
    return out


def build_ops(
    items: list[Item],
    code: str,
    base: dict[str, tuple[str | None, str, str]],
    skip_ids: dict[str, str] | None = None,
) -> Generated:
    """
    Turn items for one code into operations against ``base``
    ({key: (title, text, sha256)}). Edits to the same section compose.
    """
    skip_ids = skip_ids or {}
    keys = set(base)
    work: dict[str, dict] = {}  # key -> {"title", "text", "added", "refs", "effective"}
    deleted: dict[str, str] = {}  # key -> ref
    renumbered: list[tuple[str, str]] = []  # (old key, ref)
    warnings: list[str] = []
    trace: list[TraceEntry] = []
    used = 0

    def touch(key, ref, effective):
        w = work.setdefault(key, {"title": None, "text": None, "added": False, "refs": [], "effective": effective})
        if ref not in w["refs"]:
            w["refs"].append(ref)
        if effective and (w["effective"] is None or effective > w["effective"]):
            w["effective"] = effective
        return w

    for item in (i for i in items if i.code == code):
        skipped = [i for i in item.ids if i in skip_ids]
        item_id = " and ".join(item.ids)
        if skipped:
            warnings.append(f"{item.ref}: not applied ({skip_ids[skipped[0]]})")
            trace.append(TraceEntry(item.page, "override", [], "skipped", item_id))
            continue
        used += 1
        chunks = chunk_item(item, keys)
        n_warn = len(warnings)
        if item.verb == "Delete" and "Chapter" in item.heading:
            m = CHAPTERS_RE.search(item.heading)
            first, last = int(m.group(1)), int(m.group(2) or m.group(1))
            gone = [k for k in keys if (c := chapter_of(k)) is not None and first <= c <= last]
            for k in gone:
                deleted[k] = item.ref
            added = [c for c in chunks if c.key and c.raw and chapter_of(c.key) is not None]
            for c in added:
                text = re.sub(rf"^\s*{NUM}\.?\s*", "", " ".join(" ".join(c.raw).split()))
                w = touch(c.key, item.ref, item.effective)
                w.update(title=f"Chapter {first} (New Hampshire)", text=text, added=c.key not in base)
            if not added:
                note = " ".join(ln.new.strip() for ln in item.lines if ln.marked)
                key = f"Chapter {first}" + (f"-{last}" if last != first else "") + " (NH)"
                w = touch(key, item.ref, item.effective)
                w.update(title=f"Chapter{'s' if last != first else ''} deleted by New Hampshire", text=note, added=True)
            trace.append(TraceEntry(item.page, "delete-chapters", [f"Chapter {first}-{last}"], "applied", item_id))
            continue
        marked = [c for c in chunks if c.marked or c.old_key or c.struck]
        vacated = {c.old_key for c in chunks if c.old_key and c.old_key != c.key}
        if not marked:
            warnings.append(f"{item.ref}: no marked changes found; nothing applied")
        for c in marked:
            if not c.key:
                warnings.append(f"{item.ref}: marked text with no section to attach it to: {c.new_text[:60]!r}")
                continue
            if c.old_key and c.old_key in base and c.key != c.old_key:  # renumbered
                new, failed = apply_markup(base[c.old_key][1], c.segments)
                for f in failed:
                    warnings.append(f"{item.ref}: {c.old_key} -> {c.key}: {f}")
                renumbered.append((c.old_key, item.ref))
                w = touch(c.key, item.ref, item.effective)
                w.update(title=c.title or base[c.old_key][0], text=new, added=c.key not in base)
                continue
            current = work.get(c.key)
            if c.struck:
                if c.key in base:
                    deleted[c.key] = item.ref
                else:
                    warnings.append(f"{item.ref}: struck section {c.key} is not in the base document")
                continue
            if c.key in vacated and (c.all_inserted or item.verb == "Add" or c.number_inserted):
                title, text = _strip_title(c)
                w = touch(c.key, item.ref, item.effective)
                w.update(title=title, text=text, added=False)
                continue
            if c.key in base or (current and current["text"] is not None):
                title, text = (current["title"], current["text"]) if current and current["text"] else base[c.key][:2]
                if c.all_inserted and c.key not in base:
                    warnings.append(f"{item.ref}: {c.key} added twice; the second text replaces the first")
                    title, text = _strip_title(c)
                    new, failed = text, []
                else:
                    new, failed = apply_markup(text, c.segments, title)
                for f in failed:
                    warnings.append(f"{item.ref}: {c.key}: {f}")
                if new == " ".join(text.split()) and not failed:
                    continue
                w = touch(c.key, item.ref, item.effective)
                w.update(title=title, text=new)
            elif c.all_inserted or item.verb == "Add" or c.number_inserted or c.mostly_inserted:
                title, text = _strip_title(c)
                w = touch(c.key, item.ref, item.effective)
                w.update(title=title, text=text, added=True)
            else:
                warnings.append(f"{item.ref}: {c.key} is not in the base document; its changes were not applied")
        outcome = "applied" if len(warnings) == n_warn else ("partial" if marked else "skipped")
        trace.append(TraceEntry(item.page, "markup", [c.key for c in marked if c.key], outcome, item_id))

    for old, ref in renumbered:
        if old not in work:
            deleted[old] = ref
    ops: list[AmendmentOp] = []
    for k in sorted(deleted):
        if k not in work:
            ops.append(AmendmentOp(len(ops) + 1, "delete", k, source_ref=deleted[k], target_sha256=base[k][2]))
    for k, w in work.items():
        op = "add" if w["added"] and k not in base else "replace"
        ops.append(
            AmendmentOp(
                len(ops) + 1, op, k, new_title=w["title"], new_text=w["text"], source_ref="; ".join(w["refs"]),
                target_sha256=base[k][2] if k in base else None, in_force_start=w["effective"],
            )  # fmt: skip
        )
    return Generated(ops, warnings, used, trace)


@register("nh-summary")
def generate(paths: list[Path], code: str, base: dict, label: str, overrides: list[dict] = ()) -> Generated:
    """Set-file overrides here are keyed by amendment id: [[override]] id = "RE-21-07-23", skip = "reason"."""
    skips = {o["id"]: o["skip"] for o in overrides if "id" in o and "skip" in o}
    (path,) = paths
    return build_ops(parse_items(read_marked(path)), code, base, skips)
