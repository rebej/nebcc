"""
Shared pieces of the amendment generators: the item a reader produces, the
builder that accumulates operations against the base sections, the trace of
how each item was handled, overrides, and helpers for section numbers and the
headed sections in new text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .ops import AmendmentOp
from ..pdf_sections import normalize
from ..snapshot_builder import number_key

# Section numbers: R311.7.5.1, AF103, 1001.2.1 (not bare years or page numbers).
NUM = r"(?:[A-Z]{1,2}\s?\d{3,4}(?:\.\d+)*|\d{3,4}(?:\.\d+)+)"
TABLE_NUM = r"(?:TABLE|Table)\s+R?\d{3,4}(?:\.\d+)*(?:\(\d+\))?"
HEAD_RE = re.compile(
    rf"^\s*(?:\[\w+\]\s*)?(?P<num>{TABLE_NUM}|{NUM})(?![\w(]|\.(?!\s+\S))(?!(?<!\.\d)(?<!\.\d\d)(?<!\.\d{3})\.)"
    r"\.?\s*:?\s*(?P<rest>.*)$"
)  # "903.2.2. Title" too, but not "R301.2(2)" cut to "R301.2", nor a wrapped "R322.4.6." or "R322. For the"
# A section title: a few words starting with a capital and ending in a period, or nothing more on the line.
TITLE_RE = re.compile(
    r"^(?:\[\w+\]\s*)?(?:\([A-Z]{1,2}\d[^)]*\)\s*)?(?:-\s*)?"  # "[RB]", "(RB101.1)", "- "
    r"[\"'“]?[A-Z](?:(?! shall )[^.]){0,120}?(?:\.(?:\s|$)|\s+-\s|$)|^\s*$"
)
TERM_RE = re.compile(r"^\s*(?:\[\w+\]\s*)?(?P<term>[A-Z][A-Za-z0-9 ,'()/&\-]{1,80}?)\.\s+(?P<body>.*)$")
TARGET_RE = re.compile(rf"(?:TABLE|Table)\s+T?\s*R?\d{{3,4}}(?:\.\d+)*(?:\(\d+\))?|{NUM}")


@dataclass
class Item:
    """One instruction from an amendment document and the new text after it."""

    page: int
    instruction: str
    body: list[str] = field(default_factory=list)
    region: str = ""  # the chapter or part heading the item is under
    doc: str = ""  # which file of a several-file set it is in ("ch16"); empty for a one-file set
    bare_heads: bool = False  # the document heads whole sections with a bare number ("906 Portable Fire ...")

    @property
    def ref(self) -> str:
        where = f"{self.doc} p. {self.page}" if self.doc else f"p. {self.page}"
        return f"{where}: {self.instruction[:90]}"


@dataclass
class TraceEntry:
    """How one item was handled. Holds no text, so a summary of it can be committed."""

    page: int
    rule: str  # the rule that handled it, or that decided not to
    targets: list[str]
    outcome: str  # applied, skipped (a warning says why), ignored (by design, e.g. another code type's region)
    item_id: str = ""  # a stable id from the document (NH's RE-21-07-23), or the file it is in ("ch16")


@dataclass
class Generated:
    ops: list[AmendmentOp]
    warnings: list[str]
    used: int
    trace: list[TraceEntry] = field(default_factory=list)


class Skip(Exception):
    """An item that cannot be applied; the message becomes a warning and a caveat."""


def resolve_key(key: str, base_keys: set[str], code: str) -> str:
    """Match a number as printed in an amendment document to a base section key."""
    cands = [key]
    if key.startswith("Table "):
        cands.append(re.sub(r"\(\d+\)$", "", key))
    else:
        cands.append(f"Table {key}")
    if code == "IRC" and key[:1].isdigit():  # documents sometimes drop the R ("102.5.1")
        cands.append("R" + key)
    for c in cands:
        if c in base_keys:
            return c
    return cands[-1] if code == "IRC" and key[:1].isdigit() else key


def targets_in(instruction: str) -> list[str]:
    """Section and table numbers named in an instruction, ignoring any inside quotes."""
    out = []
    for t in TARGET_RE.findall(re.sub(r'"[^"]*"', " ", instruction)):
        t = re.sub(r"\s+", " ", t).replace("TABLE", "Table").replace("Table T ", "Table ")
        t = re.sub(r"^([A-Z]{1,2}) (\d)", r"\1\2", t)
        out.append(t)
    return out


def sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.:])\s+(?=[A-Z(])", text.strip())


BARE_HEAD_RE = re.compile(r"^\s*(?:SECTION\s+|Section\s+)?(?P<num>[A-Z]?\d{3,4})\s+(?P<rest>[A-Z].{0,80})$")


def body_sections(lines: list[str], bare: bool = False) -> list[tuple[str, str | None, str]]:
    """Split new text at section headings: [(number, title, text)]. Text before any heading has number ''.

    bare: the first line may head a whole section with a bare number ("906 Portable Fire Extinguishers").
    """
    out: list[list] = []
    if bare and lines and (m := BARE_HEAD_RE.match(lines[0])) and TITLE_RE.match(m.group("rest")):
        rest = m.group("rest").rstrip()
        out.append([m.group("num"), [rest if rest.endswith((".", ":")) else rest + "."]])
        lines = lines[1:]
    prev_end = True  # the previous line ended a sentence: a numbered line after it starts a section
    for line in lines:
        m = HEAD_RE.match(line)
        if (
            m
            and not m.group("num").upper().startswith("TABLE")
            and not TITLE_RE.match(m.group("rest"))
            and not (prev_end and m.group("rest")[:1].isalpha())
        ):
            m = None  # a wrapped reference ("R322. For the purpose ..."), not a heading
        prev_end = line.rstrip().endswith((".", ":"))
        if m and not re.match(r"^\s*SECTION\b", line) and (m.group("num")[0].isalpha() or "." in m.group("num")):
            num = re.sub(r"\s+", " ", m.group("num")).replace("TABLE", "Table")
            num = re.sub(r"^([A-Z]{1,2}) (\d)", r"\1\2", num)
            out.append([num, [m.group("rest")]])
        elif re.match(r"^\s*SECTION\s+[A-Z]{0,2}\d{3,4}\b", line):
            continue
        elif out:
            out[-1][1].append(line)
        else:
            out.append(["", [line]])
    result = []
    for num, raw in out:
        text = normalize(raw)
        text = re.sub(r"^(?:\([A-Z]{1,2}\d[^)]*\)\s*)?(?:-\s*)?", "", text)  # "(RB101.1)", "- Reserved"
        text = re.sub(r"^([A-Z][^.]{0,120}?)\s+-\s+", r"\1. ", text)  # "General - In general ..."
        title = None
        if num and not num.startswith("Table"):
            m = re.match(r"^(?P<title>[^.:]{1,120}?)[.:]\s+(?P<text>.*)$", text)
            m = m or re.match(r"^(?P<title>[^.]{1,120}?)\.?$", text)
            if m and m.group("title")[:1].isupper():
                title, text = m.group("title").strip(), (m.groupdict().get("text") or "").strip()
                if not text and title.lower() == "reserved":  # "R105.9 - Reserved"
                    text = "Reserved."
        result.append((num, title, text))
    return result


class Builder:
    """Accumulates edits to the base sections; later edits see earlier ones."""

    def __init__(self, base: dict[str, tuple[str | None, str, str]], code: str):
        self.base, self.code, self.keys = base, code, set(base)
        self.work: dict[str, dict] = {}
        self.deleted: dict[str, str] = {}
        self.warnings: list[str] = []
        self.trace: list[TraceEntry] = []

    def key(self, num: str) -> str:
        k = resolve_key(num, self.keys, self.code)
        if k not in self.keys and self.code == "IRC" and k.startswith("Table ") and not k[6:].startswith("R"):
            alt = "Table R" + k[6:]
            k = alt if alt in self.keys or re.sub(r"\(\d+\)$", "", alt) in self.keys else alt
        return k

    def current(self, k: str) -> tuple[str | None, str] | None:
        if k in self.work and self.work[k]["text"] is not None:
            return self.work[k]["title"], self.work[k]["text"]
        if k in self.base and k not in self.deleted:
            return self.base[k][:2]
        return None

    def put(self, k: str, title: str | None, text: str, ref: str):
        w = self.work.setdefault(k, {"title": None, "text": None, "refs": []})
        if ref not in w["refs"]:
            w["refs"].append(ref)
        cur = self.current(k)
        w["title"] = title or (cur[0] if cur else None)
        w["text"] = text
        self.deleted.pop(k, None)

    def delete(self, k: str, ref: str) -> bool:
        if k in self.base:
            self.deleted[k] = ref
            self.work.pop(k, None)
            return True
        if k in self.work:
            self.work.pop(k)
            return True
        return False

    def ops(self) -> list[AmendmentOp]:
        """Deletes first, then replacements and additions with their full text, in section order."""
        ops: list[AmendmentOp] = []
        for k in sorted(self.deleted, key=number_key):
            ops.append(
                AmendmentOp(len(ops) + 1, "delete", k, source_ref=self.deleted[k], target_sha256=self.base[k][2])
            )
        for k in sorted(self.work, key=number_key):
            w = self.work[k]
            ops.append(
                AmendmentOp(
                    len(ops) + 1, "replace" if k in self.base else "add", k, new_title=w["title"], new_text=w["text"],
                    source_ref="; ".join(w["refs"])[:500], target_sha256=self.base[k][2] if k in self.base else None,
                )  # fmt: skip
            )
        return ops


# --- overrides -----------------------------------------------------------------


def override_for(item: Item, overrides: list[dict]) -> dict | None:
    """The set file's [[override]] for an item: matched by `page` (optional) and a `match` substring."""
    for o in overrides:
        if "match" not in o:
            continue
        if o.get("page") not in (None, item.page):
            continue
        if o["match"] in item.instruction:
            return o
    return None


def unused_overrides(overrides: list[dict], items: list[Item]) -> list[str]:
    """Overrides that matched nothing: probably stale after the document or reader changed."""
    out = []
    for o in overrides:
        if "match" in o and not any(override_for(i, [o]) for i in items):
            out.append(f"override {o['match']!r} matched no item")
    return out


def is_appendix(key: str, code: str) -> bool:
    """IBC appendix sections are lettered (G105.1); the IRC's main chapters are lettered too (R, N, M, G, P, E),
    so its appendices are the two-letter A-prefixed ones (AJ101)."""
    k = key.removeprefix("Table ")
    return bool(re.match(r"^A[A-Z]\d", k) if code == "IRC" else re.match(r"^[A-Z]\d", k))


def appendix_of(key: str, code: str) -> str | None:
    k = key.removeprefix("Table ")
    m = re.match(r"^(A[A-Z])\d" if code == "IRC" else r"^([A-Z])\d", k)
    return m.group(1) if m else None


def chapter_keys(base: dict, code: str, first: int, last: int | None = None) -> list[str]:
    """The base keys in chapters first..last (appendices excluded)."""
    from ..snapshot_builder import chapter_of

    last = first if last is None else last
    return [k for k in base if not is_appendix(k, code) and (c := chapter_of(k)) is not None and first <= c <= last]
