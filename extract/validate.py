"""
Validation of proposed controls (docs/extraction.md, pipeline step 4). Code, not
the model, decides what is stored: a record whose evidence quote is not an
exact substring of the section, or whose exception links do not point to real
sections, is rejected with a reason.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .context import ContextBuilder
from .labels import grounded

MAX_STATEMENT = 300
APPLICABILITY_KEYS = ("occupancy", "construction_type", "element", "hazard", "other")
# Words a model writes when it means "not limited". Stored, they would read as a
# real label and break filters, so they are dropped and the list left empty.
_PLACEHOLDER = re.compile(
    r"(?:|none|all|any|n/?a|other|unspecified|(?:none|not) specified"
    r"|no(?: specific)? \w+(?: \w+ specified| specified)?"
    r"|[\W_]+|types?|any type|not applicable.*|(?:none|not) (?:mentioned|given|stated).*|no \w+ mentioned"
    r"|all (?:elements|groups|types|requirements.*)|other and undefined types|undef\w*|same throughout.*)"
)
# Roman numerals outside construction_type are construction types put in the wrong key ("VI" is not one).
_STRAY_NUMERAL = re.compile(r"(?:[ivx]+)(?:-?[abc])?")
# What a model writes for "no exception": dropped, not rejected.
_NO_EXCEPTION = re.compile(r"(?:|none|n/?a|not specified|not applicable|no exceptions?.*)", re.I | re.S)
# An exception said to be in this section, without its number.
_THIS_SECTION = re.compile(r"(?:this section|same section|exceptions?|here)", re.I)


def clean_applicability(app: dict | None) -> dict:
    """Applicability as a list of real labels per key: brackets stripped, placeholders dropped.

    An empty list means the text does not limit the control on that key.
    """
    out = {}
    for key in APPLICABILITY_KEYS:
        values = []
        for raw in (app or {}).get(key) or []:
            v = str(raw).strip().strip("[]").strip()
            if key != "construction_type" and _STRAY_NUMERAL.fullmatch(v.lower()):
                continue
            if v and not _PLACEHOLDER.fullmatch(v.lower()) and v not in values:
                values.append(v)
        out[key] = values
    return out


@dataclass
class Exception_:
    section_key: str
    quote: str | None
    note: str | None


@dataclass
class ValidControl:
    statement: str
    evidence_quote: str
    applicability: dict
    exceptions: list[Exception_] = field(default_factory=list)


@dataclass
class Validation:
    valid: list[ValidControl] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)  # {"record": ..., "reasons": [...]}
    no_controls_reason: str | None = None


def validate(response: dict, key: str, ctx: ContextBuilder) -> Validation:
    out = Validation()
    if not isinstance(response, dict) or not isinstance(response.get("controls"), list):
        out.rejected.append({"record": response, "reasons": ["response is not an object with a controls list"]})
        return out
    text = ctx.text_of(key)
    for rec in response["controls"]:
        reasons = []
        if not isinstance(rec, dict):
            out.rejected.append({"record": rec, "reasons": ["record is not an object"]})
            continue
        statement = str(rec.get("statement") or "").strip()
        quote = str(rec.get("evidence_quote") or "")
        if not statement:
            reasons.append("empty statement")
        elif len(statement) > MAX_STATEMENT:
            reasons.append(f"statement longer than {MAX_STATEMENT} characters")
        if not quote.strip():
            reasons.append("empty evidence quote")
        elif quote not in text:
            reasons.append("evidence quote is not an exact substring of the section text")
        applicability, _ = grounded(clean_applicability(rec.get("applicability")), ctx.lineage_text(key))
        exceptions = []
        for ex in rec.get("exceptions") or []:
            if not isinstance(ex, dict):
                reasons.append("an exception is not an object")
                continue
            section = str(ex.get("section") or "").strip()
            ex_quote = str(ex.get("quote") or "") or None
            if _NO_EXCEPTION.fullmatch(section) and (ex_quote is None or _NO_EXCEPTION.fullmatch(ex_quote.strip())):
                continue  # {"section": "", "quote": ""}: the model's way of saying there is none
            if (not section or _NO_EXCEPTION.fullmatch(section) or _THIS_SECTION.fullmatch(section)) and ex_quote:
                section = key  # a quoted exception with no number given is read in this section
            target = ctx.has(section)
            if target is None:
                reasons.append(f"exception points to {ex.get('section')!r}, which is not a section of the document")
                continue
            if ex_quote and ex_quote not in ctx.text_of(target):
                reasons.append(f"exception quote is not an exact substring of {target}")
                continue
            if target == key and not ex_quote:
                reasons.append("an exception in the same section needs its quote")
                continue
            exceptions.append(Exception_(target, ex_quote, str(ex.get("note") or "") or None))
        if reasons:
            out.rejected.append({"record": rec, "reasons": reasons})
        else:
            out.valid.append(ValidControl(statement, quote, applicability, exceptions))
    if not response["controls"]:
        out.no_controls_reason = str(response.get("no_controls_reason") or "") or "none given"
    return out
