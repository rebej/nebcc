"""
The shared interpreter for amendment instructions written in prose.

Each rule recognises one kind of instruction and turns it into edits on the
Builder. Rules are tried in order; the first that handles an item wins, and
one that raises Skip ends the search with a warning. A reader's generator
passes the rule list to use: DEFAULT_RULES, or a copy with rules added or
removed for that publisher (`with_rules`, `without_rules`).

Rule names appear in the trace, the report and the committed expected
summaries, so rename one only together with those files
(`just amendments-expect --update`).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property

from .ops import substitute
from ..pdf_sections import normalize
from ..snapshot_builder import number_key
from .core import HEAD_RE, TERM_RE, Builder, Item, Skip, TraceEntry, body_sections, override_for, sentences

VERB = r"(?:Add|Adding|Revise|Replace|Delete|Amend|Insert)"
NUM = r"(?:[A-Z]{1,2}\s?\d{3,4}(?:\.\d+)*|\d{3,4}(?:\.\d+)+)"
# An instruction may open with its target(s): "1605.2 Delete ...", "1604.11 and Table 1604.11 Add ...".
INSTR_RE = re.compile(
    rf"^\s*(?:(?:TABLE\s+)?{NUM}(?:\s+(?:and|through)\s+(?:TABLE\s+)?{NUM})?\.?\s*-?\s*)?{VERB}\b(?!\w)", re.I
)
LEAD_NUM_RE = re.compile(
    rf"^\s*(?:(?:TABLE|Table)\s+)?{NUM}(?:\s*(?:and|,|through)\s*(?:(?:TABLE|Table)\s+)?{NUM})*\.?\s*-?\s*"
    rf"(?=(?:{VERB}|Change)\b)",
    re.I,
)
# New text that is itself an instruction ("Strike ...", "304.1. Replace ...") is not section text.
LEAD_VERB_RE = re.compile(rf"^\s*(?:{NUM}\.?\s*)?(?:{VERB}|Strike|Change|Retain)\b", re.I)
QUOTED_REPLACE = r'deleting\s+"([^"]+)"\s+and\s+(?:replacing(?:\s+it)?\s+with|adding|replace\s+with)\s+"([^"]+)"'
QUOTED_CELL = r'delete\s+"([^"]+)"\s+in the first cell and replace with\s+"([^"]+)"'


APPENDIX_REGION_RE = re.compile(r"^\s*APPENDIX\s+(?P<app>[A-Z]{1,2})\b")


class Ctx:
    """An item being interpreted, with the values most rules need."""

    def __init__(self, b: Builder, item: Item, targets: list[str]):
        self.b, self.item = b, item
        self.ins = item.instruction
        # Rules match on the verb: drop a leading "1605.2 " or "1604.11 and Table 1604.11 " (the target is
        # still read from the whole instruction).
        self.low = LEAD_NUM_RE.sub("", self.ins, count=1).lower()
        self.targets = targets
        self.target = targets[0] if targets else None
        self.ref = item.ref

    @cached_property
    def sections(self) -> list[tuple[str, str | None, str]]:
        return body_sections(self.item.body, bare=self.item.bare_heads)

    @cached_property
    def lead(self) -> str:
        """New text before the first section heading."""
        return " ".join(t for n, _, t in self.sections if not n).strip()

    def need_target(self) -> tuple[str | None, str]:
        """The target's current title and text, or Skip."""
        if not self.target or self.b.current(self.target) is None:
            raise Skip(f"target {self.target} not in the base document")
        return self.b.current(self.target)


@dataclass(frozen=True)
class Rule:
    name: str
    apply: Callable[[Ctx], bool]  # True: handled. Raises Skip: not applicable, with the reason.
    doc: str = ""


# --- the rules, in the order they are tried ------------------------------------------


def appendix_reserved(c: Ctx) -> bool:
    if not (c.ins.startswith("Appendix ") and c.ins.endswith("reserved")):
        return False
    app = c.ins.split()[1]
    gone = [k for k in c.b.base if re.match(rf"^(?:Table\s+)?{app}\d", k)]
    for k in gone:
        c.b.delete(k, c.ref)
    if not gone:
        raise Skip(f"appendix {app} has no sections in the base document")
    return True


def pointer_to_other_code(c: Ctx) -> bool:
    if re.search(r"amend as follows", c.low) and re.match(r"^chapters?\s+r?\d+", c.low):
        raise Skip("a pointer to another Massachusetts code (248 CMR / 527 CMR); the IRC provisions are kept where "
                   "they do not conflict, so nothing is deleted")  # fmt: skip
    return False


def definitions(c: Ctx) -> bool:
    """The definitions section: R202 / 202, or an appendix's (AF102). Each term is its own section."""
    if "definition" not in c.low:
        return False
    prefix = "AF102" if "AF102" in c.ins else {"IRC": "R202", "IBC": "202"}[c.b.code]
    terms: list[list] = []
    prev_end = True  # a mixed-case term ("Building Official.") only starts a paragraph
    for line in c.item.body:
        if INSTR_RE.match(line):  # "Add as follows", "Revise the following" between terms
            prev_end = True
            continue
        m = TERM_RE.match(line)
        upper = bool(m) and m.group("term").upper() == m.group("term")
        titled = bool(m) and prev_end and m.group("term").istitle() and len(m.group("term").split()) <= 4
        if upper or titled:
            terms.append([m.group("term").strip().upper(), [m.group("body")]])
        elif terms:
            terms[-1][1].append(line)
        prev_end = line.rstrip().endswith((".", ":"))
    if not terms:
        c.b.warnings.append(f"{c.ref}: no defined terms found; nothing applied")
    for term, raw in terms:
        c.b.put(f"{prefix}:{term}", term, normalize(raw), c.ref)
    return True


def replace_to_read(c: Ctx) -> bool:
    """'Revise R322.1.1 to read - "..."': the quoted text is the whole new section."""
    m = re.search(r'to read\s*-?\s*"([^"]+)"\s*\.?$', c.ins, re.I)
    if not m or not c.target:
        return False
    if c.target in c.b.work:
        raise Skip(f"{c.target} was already replaced by an earlier instruction (the PDF reuses the number); "
                   "the earlier text is kept")  # fmt: skip
    if c.b.current(c.target) is None:
        return False
    c.b.put(c.target, c.b.current(c.target)[0], m.group(1).strip().rstrip("."), c.ref)
    return True


def _quoted_edit(c: Ctx):
    m = re.search(QUOTED_REPLACE, c.ins, re.I) or re.search(QUOTED_CELL, c.ins, re.I)
    m_after = re.search(r'after\s+"([^"]+)"\s*-?\s*insert\s+"([^"]+)"', c.ins, re.I)
    m_del = re.match(r'^(?:Revise\s+.*?by\s+deleting|Delete)\s+"([^"]+)"\s+from\b', c.ins, re.I) or \
        re.search(r'by deleting\s+"([^"]+)"\s+from\b', c.ins, re.I)  # fmt: skip
    return m, m_after, m_del


def append_quoted(c: Ctx) -> bool:
    """'Add after the last sentence of X - "..."'."""
    m = re.search(r'Add after the last sentence of .*?-\s*"(.+)"\s*$', c.ins, re.I)
    if not m:
        return False
    title, text = c.need_target()
    c.b.put(c.target, title, f"{text} {m.group(1).strip()}", c.ref)
    return True


def substitute_quoted(c: Ctx) -> bool:
    """'by deleting "A" and replacing with "B"', 'after "A" insert "B"', 'Delete "A" from X'."""
    m, m_after, m_del = _quoted_edit(c)
    if not (m or m_after or m_del):
        return False
    title, text = c.need_target()
    if m:
        find, repl = m.group(1), m.group(2)
    elif m_after:
        find, repl = m_after.group(1), f"{m_after.group(1)} {m_after.group(2)}"
    else:
        find, repl = m_del.group(1), ""
    new, n = _substitute_printed(text, find, repl)
    if n == 0:
        raise Skip(f"locator {find!r} not found in {c.target}")
    c.b.put(c.target, title, " ".join(new.split()), c.ref)
    return True


def _printed(c: Ctx) -> str:
    """The instruction as printed, without a leading target number (c.low is the same, lower-cased)."""
    m = LEAD_NUM_RE.match(c.ins)
    return c.ins[m.end() :] if m else c.ins.strip()


def _substitute_printed(text: str, find: str, repl: str) -> tuple[str, int]:
    """substitute(), also matching the base text's extraction of "2½" as "21/2"."""
    new, n = substitute(text, find, None, repl, None)
    if n == 0 and "½" in find:
        new, n = substitute(text, find.replace("½", "1/2"), None, repl, None)
    return new, n


def _unquote(s: str) -> str:
    return s.strip().strip("\"“”'").strip()


def words(c: Ctx) -> bool:
    """'Add the words X to end of section', 'Delete the words X [and] replace with Y',
    'Delete the words X at the end'."""
    p = _printed(c)
    add = re.match(r"^add the words\s+(.+?)\s+(?:to|at)\s+(?:the\s+)?end of (?:the\s+)?section\.?$", p, re.I)
    rep = re.match(r"^delete the words\s+(.+?)\s+(?:and\s+)?replace(?:d)?\s+(?:it\s+)?with\s+(.+?)\.?$", p, re.I)
    dele = re.match(r"^delete the words\s+(.+?)(?:\s+at the end\b.*|\.?)$", p, re.I)
    if not (add or rep or dele):
        return False
    title, text = c.need_target()
    if add:
        c.b.put(c.target, title, f"{text.rstrip().rstrip('.')} {_unquote(add.group(1))}.", c.ref)
        return True
    find, repl = (_unquote(rep.group(1)), _unquote(rep.group(2))) if rep else (_unquote(dele.group(1)), "")
    new, n = _substitute_printed(text, find, repl)
    if n == 0:
        raise Skip(f"locator {find!r} not found in {c.target}")
    c.b.put(c.target, title, " ".join(new.split()), c.ref)
    return True


def change_text(c: Ctx) -> bool:
    """'Change "2½ years" to "2.9 years"', 'Change International Fire Code to 527 CMR 1.00: Chapter 12.'"""
    m = re.match(r"^change\s+(?:the\s+)?(.+?)\s+to\s+(.+?)(?:\s+and\s+((?:add|revise|delete)\b.*))?\.?\s*$", c.low)
    if not m:
        return False
    title, text = c.need_target()
    # Take the phrases from the instruction as printed (c.low is lower case), without quotes.
    pm = re.match(
        r"^change\s+references?\s+to\s+(.+?)\s+(?:in\s+\w+\s+places\s+)?"
        r"to\s+instead\s+(?:read|reference)\s+(.+?)\.?\s*$",
        _printed(c),
        re.I,
    ) or re.match(
        r"^change\s+(?:the\s+)?(.+?)\s+to\s+(.+?)(?:\s+and\s+(?:add|revise|delete)\b.*)?\.?\s*$", _printed(c), re.I
    )
    find, repl = (_unquote(x) for x in pm.groups())
    repl = re.sub(r"\s+at (?:the )?end of (?:the )?section$", "", repl, flags=re.I)
    new, n = _substitute_printed(text, find, repl)
    if n == 0:
        raise Skip(f"locator {find!r} not found in {c.target}")
    c.b.put(c.target, title, " ".join(new.split()), c.ref)
    if m.group(3):
        c.b.warnings.append(f"{c.ref}: only the change was applied; the rest ({m.group(3)[:50]!r}) was not")
    return True


def delete_following(c: Ctx) -> bool:
    """'Delete the following from X:' with the phrase quoted on the next line."""
    if not re.match(r"^delete the following from\b", c.low):
        return False
    q = re.search(r'"([^"]+)"', " ".join(c.item.body))
    if not q or not c.target or c.b.current(c.target) is None:
        raise Skip("no quoted text to delete, or the target is not in the base document")
    title, text = c.b.current(c.target)
    new, n = substitute(text, " ".join(q.group(1).split()), None, "", None)
    if n == 0:
        raise Skip(f"locator {q.group(1)[:50]!r} not found in {c.target}")
    c.b.put(c.target, title, " ".join(new.split()), c.ref)
    return True


def table(c: Ctx) -> bool:
    """A table: the whole body is one table's text (its cells cite other tables, which are not headings)."""
    first = next((m for m in map(HEAD_RE.match, c.item.body) if m), None)
    named = re.sub(r"\s+", " ", first.group("num")).replace("TABLE", "Table") if first else None
    if not (
        re.match(r"^(add|adding|replace|revise)", c.low)
        and c.item.body
        and ((c.target or "").startswith("Table") or (named or "").startswith("Table"))
    ):
        return False
    lines, title = list(c.item.body), None
    if first and HEAD_RE.match(lines[0]):
        title, lines = first.group("rest").strip() or None, lines[1:]
    k = c.target if c.target and c.target in c.b.base else c.b.key(named or c.target)
    if named and c.b.key(named) != k:  # "Replace TABLE R301.2 ... with New Table R301.2(1)"
        title = f"{title or ''} (Massachusetts {named})".strip()
    c.b.put(k, title, normalize(lines), c.ref)
    return True


def first_last_sentence(c: Ctx) -> bool:
    if not (re.search(r"\b(first|last) sentence\b", c.low) and re.match(r"^(revise|replace)", c.low)):
        return False
    which = re.search(r"\b(first|last) sentence\b", c.low).group(1)
    title, text = c.need_target()
    new_sentence = next((t for n, _, t in c.sections if n == c.target or c.b.key(n) == c.target), None) or c.lead
    if not new_sentence:
        raise Skip("no replacement sentence found")
    parts = sentences(text)
    if which == "first":
        parts[0] = new_sentence
    else:
        parts[-1] = new_sentence
    c.b.put(c.target, title, " ".join(parts), c.ref)
    return True


def figure(c: Ctx) -> bool:
    if re.search(r"\bfigure\b", c.low):
        raise Skip("a figure or figure note, which is not a section in the corpus")
    return False


def append_text(c: Ctx) -> bool:
    """'Add an item / exception / note / sentence to the end of X'."""
    if not re.match(
        r"^(add|adding)\b.*\b(last sentence|sentence to the end|to the end of|item|exception|notes?\b|footnote)", c.low
    ):
        return False
    title, text = c.need_target()
    extra = " ".join(" ".join(x for x in (n if n and n != c.target else "", t) if x) for n, _, t in c.sections).strip()
    if not extra:
        raise Skip("nothing to add")
    c.b.put(c.target, title, f"{text} {extra}", c.ref)
    return True


def replace_exception(c: Ctx) -> bool:
    """'Revise and replace section X - Exception as follows:' + one new exception: the section's only exception is
    replaced, found from its "Exception:" to the words the new one ends with. Otherwise it is a partial edit."""
    if not (re.match(r"^(revise|replace)\b.*[-\u2013]\s*exception\s+as follows", c.low) and c.target):
        return False
    new = c.lead
    cur = c.b.current(c.target)
    if not (new.startswith("Exception:") and cur and cur[1].count("Exception:") == 1):
        return False  # left to partial-edit
    title, text = cur
    start = text.index("Exception:")
    tail = " ".join(new.split()[-5:])
    end = text.find(tail, start)
    if end < 0:
        return False
    c.b.put(c.target, title, text[:start] + new + text[end + len(tail) :], c.ref)
    return True


def partial_edit(c: Ctx) -> bool:
    if (
        re.search(r"\b(item|exception|note)\s*(#|\"|\d|s\b|\")", c.low)
        and re.match(r"^(revise|replace|delete)", c.low)
        or re.match(r"^delete\b.*\bexceptions?\b", c.low)
    ):
        raise Skip("changes part of a section (an item or exception) that cannot be located "
                   "automatically; not applied")  # fmt: skip
    return False


def delete_sections(c: Ctx) -> bool:
    """'Delete X', 'Delete X through Y'."""
    if not (re.match(r"^delete\b", c.low) and "replace" not in c.low):
        return False
    if " through " in c.low and len(c.targets) >= 2:
        lo, hi = number_key(c.targets[0]), number_key(c.targets[1])
        stem = re.sub(r"\.\d+$", "", c.targets[0])
        gone = [k for k in c.b.base if k.startswith(stem) and lo <= number_key(k) <= hi]
    else:
        gone = c.targets
    missing = [k for k in gone if not c.b.delete(k, c.ref)]
    if missing:
        raise Skip(f"not in the base document: {', '.join(missing)}")
    if not gone:
        raise Skip("no section named")
    return True


def replace_sections(c: Ctx) -> bool:
    """The new text's headed sections replace or add sections; 'in its entirety' removes the old subsections."""
    whole = re.search(r"\b(entirety of|all portions of|all of chapter)\b", c.low)
    m_ch = re.search(r"all of chapter\s+r?(\d+)", c.low)
    if m_ch:  # "Delete all of Chapter R22 and replace": the IRC's mechanical chapter R22 is M22xx
        gone = [k for k in c.b.base if re.match(rf"^(?:Table\s+)?M{int(m_ch.group(1))}\d\d", k)]
    elif whole and c.target:
        gone = [k for k in c.b.base if k == c.target or k.startswith(c.target + ".")]
    else:
        gone = []
    for k in gone:
        c.b.delete(k, c.ref)

    headed = [(n, t, x) for n, t, x in c.sections if n]
    if not headed:
        # "Revise section X ... to read:" + text; "406.5.2.2 Add subsection as follows." + unnumbered text
        if c.target and c.lead and re.match(r"^(revise|replace|add)", c.low) and not LEAD_VERB_RE.match(c.lead):
            cur = c.b.current(c.target)
            c.b.put(c.target, cur[0] if cur else None, c.lead, c.ref)
            return True
        raise Skip("no section text found after the instruction")
    if c.lead and len(c.lead) > 40 and not whole:
        named = c.target and c.target not in {c.b.key(n) for n, _, _ in headed}
        if named and re.match(r"^(add|revise|replace)\b", c.low) and not LEAD_VERB_RE.match(c.lead):
            # "406.5.2.2 Add subsection as follows." + unnumbered text: the text is that subsection
            cur = c.b.current(c.target)
            c.b.put(c.target, cur[0] if cur else None, c.lead, c.ref)
        else:
            c.b.warnings.append(f"{c.ref}: text before the first heading not placed: {c.lead[:60]!r}")
    app = APPENDIX_REGION_RE.match(c.item.region)
    single = re.match(r"^(revise and replace|replace) section\b", c.low) and len(c.targets) == 1 and not whole
    for num, title, text in headed:  # "Add" over an existing section replaces it, like "Replace"
        if app and re.match(r"^\d", num):  # "107.1" under "APPENDIX AQ" is AQ107.1, not the IRC's R107.1
            num = app.group("app") + num
        k = c.b.key(num)
        if single and k.split(".")[0] != c.target.split(".")[0]:
            # "Replace section R404.1.7" followed by a heading from another section (780 CMR prints an
            # energy-code R405.3 there) is not placed. One in the same section (R322.1 then R322.2.1, or a
            # misnumbered R502.2 printed as R502.3) still is.
            c.b.warnings.append(f"{c.ref}: {k} follows the text of {c.target} but the instruction does not name it")
            continue
        cur = c.b.current(k)
        lead_in = re.search(r"(?:one|all|each|any) of the following:\s*$", text)
        if lead_in and cur and lead_in.group(0).strip() in cur[1]:
            # The new text stops at "one of the following:" (780 CMR R324.6.2.1): it changes the lead-in and keeps
            # the list.
            text = text.rstrip() + cur[1][cur[1].index(lead_in.group(0).strip()) + len(lead_in.group(0).strip()) :]
        c.b.put(k, title, text, c.ref)
    return True


DEFAULT_RULES: tuple[Rule, ...] = (
    Rule("appendix-reserved", appendix_reserved, "an appendix the state does not adopt: its sections are deleted"),
    Rule("pointer-to-other-code", pointer_to_other_code, "a chapter handed to another state code: nothing deleted"),
    Rule("definitions", definitions, "terms added or replaced in the definitions section"),
    Rule("replace-to-read", replace_to_read, 'the quoted text becomes the whole section ("to read - "...")'),
    Rule("append-quoted", append_quoted, "quoted text added after the last sentence"),
    Rule("substitute-quoted", substitute_quoted, "a quoted phrase replaced, inserted after, or deleted"),
    Rule("change-text", change_text, 'a phrase changed ("Change A to B")'),
    Rule("words", words, '"Add the words X to end of section", "Delete the words X [and replace with Y]"'),
    Rule("delete-following", delete_following, "the quoted phrase on the next line deleted from the section"),
    Rule("table", table, "a table replaced or added whole"),
    Rule("first-last-sentence", first_last_sentence, "the first or last sentence replaced"),
    Rule("figure", figure, "a figure note: not a section, so not applied"),
    Rule("append-text", append_text, "an item, exception, note or sentence added to the end"),
    Rule("replace-exception", replace_exception, "a section's only exception replaced"),
    Rule("partial-edit", partial_edit, "one item or exception changed: cannot be located, not applied"),
    Rule("delete-sections", delete_sections, "sections deleted, singly or as a range"),
    Rule("replace-sections", replace_sections, "the new text's headed sections replace or add sections"),
)


def with_rules(rules: tuple[Rule, ...], *extra: Rule, before: str | None = None) -> tuple[Rule, ...]:
    """A copy with extra rules inserted before the named rule (default: at the end)."""
    if before is None:
        return (*rules, *extra)
    i = [r.name for r in rules].index(before)
    return (*rules[:i], *extra, *rules[i:])


def without_rules(rules: tuple[Rule, ...], *names: str) -> tuple[Rule, ...]:
    unknown = set(names) - {r.name for r in rules}
    if unknown:
        raise ValueError(f"no such rules: {', '.join(sorted(unknown))}")
    return tuple(r for r in rules if r.name not in names)


def interpret(
    b: Builder, item: Item, targets: list[str], label: str, rules: tuple[Rule, ...], overrides: list[dict] = ()
) -> None:
    """Apply the first rule that handles the item; record the outcome in b.trace (and b.warnings on Skip).

    An [[override]] for the item can `skip` it (with the reason), give its `target`, or name the `rule`.
    """
    o = override_for(item, list(overrides))
    if o and "target" in o:
        targets = [b.key(o["target"])]
    c = Ctx(b, item, targets)
    if o and "skip" in o:
        b.warnings.append(f"{label} {item.ref}: not applied ({o['skip']})")
        b.trace.append(TraceEntry(item.page, "override", targets, "skipped", item.doc))
        return
    chosen = rules
    if o and "rule" in o:
        chosen = tuple(r for r in rules if r.name == o["rule"])
        if not chosen:
            raise ValueError(f"override names unknown rule {o['rule']!r}")
    for rule in chosen:
        try:
            handled = rule.apply(c)
        except Skip as e:
            b.warnings.append(f"{label} {item.ref}: {e}")
            b.trace.append(TraceEntry(item.page, rule.name, targets, "skipped", item.doc))
            return
        if handled:
            b.trace.append(TraceEntry(item.page, rule.name, targets, "applied", item.doc))
            return
    b.warnings.append(f"{label} {item.ref}: instruction not recognised; not applied")
    b.trace.append(TraceEntry(item.page, "unrecognised", targets, "skipped", item.doc))
