"""
Amendment operations: the patch format and how it is applied to base sections.

An amendment set belongs to one adoption (a state or town adopting a code)
and is an ordered list of operations on that code's sections:

- ``add``        insert a new section with the amending body's own text
- ``replace``    replace a section's text with the amending body's own text
- ``append``     add the amending body's text to the end of a section
- ``substitute`` rewrite the span from ``find`` to ``until`` (or just ``find``)
                 inside a section; ``find``/``until`` are short locator phrases
- ``delete``     remove a section

Operations never carry model-code text beyond short locator phrases, so the
curated files can be committed (docs/licensing.md). Each operation may record
the SHA-256 of the section text it was written against; applying it to
different text is reported as a warning.

Set files live in corpus/data/amendments/*.toml and load with `just amendments-load`
(corpus/amend/load.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import date

from utils.hashing import section_sha256

OPERATIONS = ("add", "replace", "append", "substitute", "delete")


@dataclass
class AmendmentOp:
    ord: int
    operation: str
    target_number: str
    new_title: str | None = None
    new_text: str | None = None
    find_text: str | None = None
    until_text: str | None = None
    occurrences: int | None = None
    target_sha256: str | None = None
    source_ref: str | None = None
    note: str | None = None
    in_force_start: date | None = None  # later than the adoption's start: the op applies only from this date

    def __post_init__(self):
        if self.operation not in OPERATIONS:
            raise ValueError(f"unknown operation {self.operation!r}")
        if (self.operation == "delete") != (self.new_text is None):
            raise ValueError(f"op {self.ord}: delete has no text; every other operation needs text")
        if (self.operation == "substitute") != (self.find_text is not None):
            raise ValueError(f"op {self.ord}: substitute needs find (and only substitute uses it)")


@dataclass
class EffectiveSection:
    number: str
    title: str | None
    text: str
    origin: str  # base, state or town

    @property
    def sha256(self) -> str:
        return section_sha256(self.text)


@dataclass
class ApplyResult:
    sections: dict[str, EffectiveSection]
    warnings: list[str] = field(default_factory=list)
    applied: int = 0
    not_yet: int = 0  # operations whose in_force_start is after the snapshot date


def substitute(text: str, find: str, until: str | None, replacement: str, occurrences: int | None) -> tuple[str, int]:
    """Replace each span find..until (inclusive) with replacement. Returns new text and count."""
    out, pos, count = [], 0, 0
    while occurrences is None or count < occurrences:
        start = text.find(find, pos)
        if start < 0:
            break
        end = start + len(find)
        if until is not None:
            u = text.find(until, end)
            if u < 0:
                break
            end = u + len(until)
        out.append(text[pos:start])
        out.append(replacement)
        pos = end
        count += 1
    out.append(text[pos:])
    return "".join(out), count


OP_COLUMNS = tuple(f.name for f in fields(AmendmentOp))  # amendment_op columns, in dataclass order


def apply_ops(
    sections: dict[str, EffectiveSection],
    ops: list[AmendmentOp],
    origin: str,
    label: str = "",
    as_of: date | None = None,
) -> ApplyResult:
    """Apply operations in order to a copy of the sections. Failures become warnings, never silent."""
    result = ApplyResult(dict(sections))
    secs = result.sections
    for op in sorted(ops, key=lambda o: o.ord):
        if as_of and op.in_force_start and op.in_force_start > as_of:
            result.not_yet += 1
            continue
        where = f"{label} op {op.ord} ({op.operation} {op.target_number})"
        cur = secs.get(op.target_number)
        if op.operation == "add":
            if cur is not None:
                result.warnings.append(f"{where}: section already exists; replaced it")
            secs[op.target_number] = EffectiveSection(op.target_number, op.new_title, op.new_text, origin)
            result.applied += 1
            continue
        if cur is None:
            result.warnings.append(f"{where}: target section not found; skipped")
            continue
        if op.target_sha256 and cur.origin == "base" and cur.sha256 != op.target_sha256:
            result.warnings.append(f"{where}: base text differs from the version the amendment was written against")
        if op.operation == "delete":
            del secs[op.target_number]
        elif op.operation == "replace":
            secs[op.target_number] = EffectiveSection(op.target_number, op.new_title or cur.title, op.new_text, origin)
        elif op.operation == "append":
            secs[op.target_number] = EffectiveSection(
                op.target_number, cur.title, f"{cur.text} {op.new_text}".strip(), origin
            )
        elif op.operation == "substitute":
            new_text, n = substitute(cur.text, op.find_text, op.until_text, op.new_text, op.occurrences)
            if n == 0:
                result.warnings.append(f"{where}: locator {op.find_text!r} not found; skipped")
                continue
            if op.occurrences and n < op.occurrences:
                result.warnings.append(f"{where}: expected {op.occurrences} matches, found {n}")
            secs[op.target_number] = EffectiveSection(op.target_number, cur.title, new_text, origin)
        result.applied += 1
    return result
