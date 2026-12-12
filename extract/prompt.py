"""
The extraction prompt and the JSON schema a model must answer with.

Bump PROMPT_VERSION whenever INSTRUCTIONS or SCHEMA change: runs are keyed by
(section hash, model, prompt version), so a new version re-proposes sections.
"""

from __future__ import annotations

PROMPT_VERSION = "ctl-v1"

INSTRUCTIONS = """\
You extract control tests from one section of a building code.

A control test is a short, checkable statement of ONE requirement that a plan
reviewer or inspector could verify, for example "Foam plastics shall not be used
as interior finish". Write the statement in plain words, starting from what must
or must not be done.

For the section you are given:

1. Propose one control per distinct requirement in the section text. Do not
   invent requirements, and do not take requirements from the context sections:
   they are there only to help you understand the section.
2. evidence_quote: copy the words from the SECTION TEXT that state the
   requirement, character for character (same punctuation, numbers and
   spacing). It is checked by exact substring match; a paraphrase is rejected.
   Keep it to the shortest span that states the requirement.
3. applicability: when the requirement applies, as short labels taken from the
   text: occupancy groups (e.g. "A-2", "R-3"), construction types (e.g. "Type
   IIB"), building elements (e.g. "interior finish", "stairway"), hazards (e.g.
   "flood hazard area"), and anything else in "other". Use [] when the text does
   not limit it.
4. exceptions: every way the requirement can be lifted.
   - A reference to another section ("except as provided in Section 2603.9"):
     section = that number, quote = "".
   - An exception printed in this section ("Exception: ..."): section = this
     section's number, quote = the exception's words copied exactly.
   A control that leaves out its exception is wrong.
5. Definitions, scope statements, lists of referenced standards and sections
   that only point elsewhere usually state no requirement. Then return no
   controls and say why in no_controls_reason. Otherwise no_controls_reason is "".

Answer with JSON matching the schema, nothing else.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "controls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "statement": {"type": "string"},
                    "evidence_quote": {"type": "string"},
                    "applicability": {
                        "type": "object",
                        "properties": {
                            k: {"type": "array", "items": {"type": "string"}}
                            for k in ("occupancy", "construction_type", "element", "hazard", "other")
                        },
                        "required": ["occupancy", "construction_type", "element", "hazard", "other"],
                        "additionalProperties": False,
                    },
                    "exceptions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "section": {"type": "string"},
                                "quote": {"type": "string"},
                                "note": {"type": "string"},
                            },
                            "required": ["section", "quote", "note"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["statement", "evidence_quote", "applicability", "exceptions"],
                "additionalProperties": False,
            },
        },
        "no_controls_reason": {"type": "string"},
    },
    "required": ["controls", "no_controls_reason"],
    "additionalProperties": False,
}


def render(ctx) -> str:
    """The user message for one section (ctx: extract.context.Context)."""
    parts = [f"DOCUMENT: {ctx.document_id}"]
    if ctx.parents:
        parts.append("PARENT HEADINGS:\n" + "\n".join(f"  {n} {t}" for n, t in ctx.parents))
    parts.append(f"SECTION {ctx.number} {ctx.title or ''}\nSECTION TEXT:\n{ctx.text}")
    if ctx.references:
        parts.append(
            "CONTEXT - SECTIONS IT REFERENCES (do not extract from these):\n"
            + "\n\n".join(f"[{n}] {t}\n{x}" for n, t, x in ctx.references)
        )
    if ctx.definitions:
        parts.append(
            "CONTEXT - DEFINED TERMS IT USES:\n" + "\n".join(f"{term}: {text}" for term, text in ctx.definitions)
        )
    return "\n\n".join(parts)
