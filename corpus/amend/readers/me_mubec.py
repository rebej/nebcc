"""
Maine Uniform Building and Energy Code (16-642 CMR): Chapter 3 amends the 2021
IBC, Chapter 5 the 2021 IRC.

Each rule has a numbered list of revisions. An item names its target, then
gives one or more clauses with the text in quotes:

    12.
    Section 104.8
    Delete all language in Section 104.8; and
    Insert “14 MRSA §8101” in its place.

    2.
    Generally all sections
    Delete all references to “International Fuel Gas Code”; and
    Insert “NFPA 54 National Fuel Gas Code; ...” in its place.

    35.
    Section 1010.2.11
    Insert (within the first paragraph, after “except group H”) “and group E”

"Generally all sections" changes the phrase wherever it occurs. Clauses that
name a place without quoting the words ("Delete language in “Building”
category item #3") cannot be located and are reported, not guessed.
"""

from __future__ import annotations

import re
from pathlib import Path


from ...pdf_text import pdf_lines

from .. import register
from ..core import Builder, Generated, Skip, TraceEntry, resolve_key, sentences
from ..rules import _substitute_printed

ITEM_RE = re.compile(r"^\s*(\d{1,2})\.(?:\s+(?P<target>\S.*))?\s*$")  # "25.       Section 716.2.6.2" too
NOISE_RE = re.compile(r"^\s*(?:16-642 Chapter \d+(?:\s+page \d+)?|page \d+)\s*$")
END_RE = re.compile(r"^\s*STATUTORY AUTHORITY")
# A quoted phrase: “...” (straight quotes are normalized first). The inserted text may quote words inside
# it, so it runs to the first closing quote that ends the clause.
CLAUSE_END = r"(?=\s*(?:in (?:its|their) place)?\s*\.?\s*(?:$|;|\band\b\s+Insert\b|Delete\b|Insert\b))"


def read_items(path: Path) -> list[tuple[int, int, str, str]]:
    """(page, item number, target line, clause text) for each revision."""
    lines: list[tuple[int, str]] = []
    started = False
    for page, line in pdf_lines(path):
        if NOISE_RE.match(line):
            continue
        if re.search(r"REVISIONS TO THE I[BR]C", line):
            started = True
            continue
        if started:
            lines.append((page, line.strip()))
    items: list[list] = []
    for page, s in lines:
        if END_RE.match(s):
            break
        if (m := ITEM_RE.match(s)) is not None and (
            m.group("target") is None or m.group("target").startswith("Section")
        ):
            items.append([page, int(m.group(1)), m.group("target"), []])
        elif items and items[-1][2] is None:
            items[-1][2] = s
        elif items:
            items[-1][3].append(s)
    return [(p, n, t or "", _quotes(" ".join(c))) for p, n, t, c in items]


def _quotes(text: str) -> str:
    """Straight double quotes as curly ones: opening after a space or "(", closing otherwise."""
    out = []
    for i, ch in enumerate(text):
        if ch == '"':
            ch = "“" if i == 0 or text[i - 1] in " (" else "”"
        out.append(ch)
    return "".join(out).replace("””", "”")


def _target(line: str, code: str, keys: set[str]) -> tuple[str, str | None]:
    """(kind, key): kind is all, chapter, section (a whole numbered section such as 103) or key."""
    if re.match(r"^Generally all sections", line, re.I):
        return "all", None
    if re.match(r"^Chapter\s+\d+", line):
        return "chapter", line
    m = re.search(r"\b202\b\s+Definitions\s*-\s*(?P<term>[A-Z][A-Z ,'/-]+)", line)
    if m:
        return "key", f"{'R202' if code == 'IRC' else '202'}:{m.group('term').strip()}"
    m = re.search(r"\b(?P<table>Table\s+)?(?P<num>[A-Z]{0,2}\d{3,4}(?:\.\d+)*)\b(?P<after>\s+Table)?", line)
    if not m:
        return "unknown", None
    num = m.group("num")
    if m.group("table") or m.group("after"):
        return "key", resolve_key(f"Table {num}", keys, code)
    if "." not in num:
        return "section", ("R" + num if code == "IRC" and num[0].isdigit() else num)
    return "key", resolve_key(num, keys, code)


def _phrase_sub(b: Builder, key: str, find: str, repl: str, ref: str) -> None:
    """Replace the phrase; "\0" in repl stands for the words as the base text prints them."""
    title, text = b.current(key) or (None, None)
    if text is None:
        raise Skip(f"{key} is not in the base document")
    new, n = _substitute_printed(text, find, repl.replace("\0", find))
    if n == 0:
        # The rule quotes the words with other spacing, case or symbols ("Group H", "m²", "2 ½"): match the
        # same letters and digits with anything else between them.
        tokens = re.findall(r"[A-Za-z0-9]+", find.replace("²", "2").replace("½", "1/2"))
        tail = re.search(r"[^\w\s]*$", find.replace("²", "2")).group(0)  # "(17.7 m²)": keep the bracket matched
        pattern = r"\W*".join(map(re.escape, tokens)) + (rf"[^\w\s]{{0,{len(tail)}}}" if tail else "")
        m = re.search(pattern, text, re.I) if tokens else None
        if m:
            new, n = text[: m.start()] + repl.replace("\0", m.group(0)) + text[m.end() :], 1
    if n == 0:
        raise Skip(f"{find[:50]!r} not found in {key}")
    b.put(key, title, " ".join(new.split()), ref)


def apply_clause(b: Builder, kind: str, key: str | None, clause: str, ref: str) -> str:
    """Apply one clause; return the rule name. Raises Skip with the reason."""
    c = clause.strip()
    # "Insert new Section “R301.2.5 “Radon Control”: text”"
    m = re.match(r"^Insert (?:a )?new Section\s+(?:“(?P<n1>\S+)\s+“(?P<t1>[^”]+)”:\s*(?P<x1>.*)”|"
                 r"(?P<n2>\S+) to read:\s*“(?P<x2>.*)”)\.?$", c, re.S)  # fmt: skip
    if m:
        num = m.group("n1") or m.group("n2")
        k = resolve_key(num, b.keys, b.code)
        b.put(k, m.group("t1"), (m.group("x1") or m.group("x2")).strip(), ref)
        return "new-section"
    if kind == "section":
        if re.match(r"^Delete Section\b.*\bin (?:its|their) entirety\b", c):
            gone = [k for k in b.base if re.match(rf"^(?:Table\s+)?{key}(?:[.(]|$)", k)]
            if not gone:
                raise Skip(f"Section {key} is not in the base document")
            for k in gone:
                b.delete(k, ref)
            return "delete-section"
        raise Skip("names a whole section without a recognised change")
    if kind == "all":
        m = re.match(
            r"^Delete (?:all references to )?“(?P<a>[^”]+)”"
            r"(?:;?\s*and\s+Insert\s+“(?P<b>.*)”(?: in its place)?| without substitution)\.?$",
            c,
            re.S,
        )
        if not m:
            raise Skip("a statement about all sections that is not a phrase change")
        find, repl = m.group("a"), (m.group("b") or "").strip()
        hits = 0
        for k in list(b.base) + [k for k in b.work if k not in b.base]:
            cur = b.current(k)
            if cur and find in cur[1]:
                new, n = _substitute_printed(cur[1], find, repl)
                if n:
                    b.put(k, cur[0], " ".join(new.split()), ref)
                    hits += 1
        if not hits:
            raise Skip(f"{find!r} not found in any section")
        return "all-sections"
    if key is None or b.current(key) is None and not c.startswith("Insert"):
        raise Skip(f"target {key} not in the base document")
    if re.match(r"^Delete Section \S+.*\bin (?:its|their) entirety\b(?!.*\bInsert\b)", c):
        gone = [k for k in b.base if k == key or k.startswith(key + ".")]
        for k in gone:
            b.delete(k, ref)
        return "delete-section"
    # "Delete all language [after heading] in Section X; and Insert “B”", "Delete Section X; and Insert “B”"
    m = re.match(
        r"^Delete (?:all language|All language|language|Section \S+|Table \S+)(?: after heading)?(?: (?:in|from) "
        r"(?:section |Section )?\S+.*?)?;?\s*and\s+Insert\s+“(?P<b>.*)”(?: in its place)?\.?$",
        c,
        re.S | re.I,
    )
    if m and not re.search(r"\b(?:item|category|exception)\b", c.split("Insert")[0], re.I):
        title = (b.current(key) or (None, ""))[0]
        b.put(key, title, m.group("b").strip(), ref)
        return "replace-text"
    # "Delete [from item 1 | from language | all reference to] “A”[; and Insert “B” in its place]"
    m = re.match(
        r"^Delete (?:from (?:item \d+ |language )?|all references? to )?(?P<a>“[^”]+”|\[[^\]]+\])"
        r"(?: in the first paragraph)?(?:;?\s*and\s+Insert\s+“(?P<b>.*)”(?: in its place)?)?\.?$",
        c,
        re.S,
    )
    if m:
        _phrase_sub(b, key, m.group("a").strip("“”"), (m.group("b") or "").strip(), ref)
        return "phrase"
    # "Insert (after “A”) “B”", "Insert (within the first paragraph, after “A”) “B”", "Insert (before “A” ...) “B”"
    m = re.match(r"^Insert \((?P<where>[^)]*?)\)\s*“(?P<b>.*)”\.?$", c, re.S)
    if m:
        where, add = m.group("where"), m.group("b").strip()
        anchor = re.search(r"\b(after|before)\s+“([^”]+)”", where)
        if anchor:
            a = anchor.group(2)
            _phrase_sub(b, key, a, f"\0 {add}" if anchor.group(1) == "after" else f"{add} \0", ref)
            return "insert-at-phrase"
        title, text = b.current(key)
        if "first sentence" in where:
            sents = sentences(text)
            if sents:
                first = sents[0].rstrip()
                rest = text[len(sents[0]) :] if text.startswith(sents[0]) else " ".join(sents[1:])
                b.put(key, title, f"{first.rstrip('.')} {add}. {rest.strip()}".strip(), ref)
                return "insert-end-of-sentence"
        if re.search(r"at the end|within the paragraph", where):
            b.put(key, title, f"{text.rstrip().rstrip('.')} {add}".rstrip() + ("" if add.endswith(".") else "."), ref)
            return "append"
        raise Skip(f"insertion point {where!r} not recognised")
    # "Insert “B” at the end of the paragraph.", "Insert at end of sentence: “B”", "Insert after section: “B”"
    m = re.match(r"^Insert (?:“(?P<b1>.*)” at the end of the paragraph|(?:at end of sentence|after section"
                 r"(?: language in Sec\. \S+)?):?\s*“(?P<b2>.*)”)\.?$", c, re.S)  # fmt: skip
    if m:
        cur = b.current(key)
        if cur is None:
            raise Skip(f"target {key} not in the base document")
        title, text = cur
        add = (m.group("b1") or m.group("b2")).strip()
        b.put(key, title, f"{text.rstrip()} {add}", ref)
        return "append"
    raise Skip("clause not recognised")


def split_clauses(text: str) -> list[str]:
    """An item's clauses: each starts with Delete, Insert or Reference outside a quotation."""
    out, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        if ch == "“":
            depth += 1
        elif ch == "”":
            depth = max(0, depth - 1)
        elif depth == 0 and i > start and re.match(r"(?:Delete|Insert|Reference to)\b", text[i:]):
            prev = text[start:i].strip()
            if not re.search(r"\band$|;\s*and$", prev):  # "Delete ...; and Insert ..." is one clause
                out.append(prev)
                start = i
    out.append(text[start:].strip())
    return [c for c in out if c]


@register("me-mubec")
def generate(paths: list[Path], code: str, base: dict, label: str, overrides: list[dict] = ()) -> Generated:
    (path,) = paths
    b = Builder(base, code)
    used = 0
    for page, num, target_line, text in read_items(path):
        kind, key = _target(target_line, code, b.keys)
        if kind == "chapter":  # Chapter 44, the referenced standards: not sections
            b.trace.append(TraceEntry(page, "referenced-standards", [], "ignored", f"item {num}"))
            continue
        clauses = split_clauses(re.sub(r"^Exception \d+:\s*", "", text))
        for clause in clauses:
            used += 1
            ref = f"{label} p. {page}, item {num}: {target_line[:40]}"
            if clause.startswith("Reference to"):
                b.warnings.append(f"{ref}: a statement of what a reference means ({clause[:70]!r}); not applied")
                b.trace.append(TraceEntry(page, "reference-means", [], "skipped", f"item {num}"))
                continue
            try:
                rule = apply_clause(b, kind, key, clause, ref)
            except Skip as e:
                b.warnings.append(f"{ref}: {clause[:60]!r}: {e}")
                b.trace.append(TraceEntry(page, "clause", [key or kind], "skipped", f"item {num}"))
                continue
            b.trace.append(TraceEntry(page, rule, [key or kind], "applied", f"item {num}"))
    return Generated(b.ops(), b.warnings, used, b.trace)
