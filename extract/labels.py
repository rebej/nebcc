"""
Occupancy groups and construction types in a control's applicability must be
real code labels that the text names. A model sometimes fills these in from
memory (Groups "C", "D" and "K" do not exist; the IRC names no construction
types), and a wrong label hides the control from filters. grounded() checks
each label against the section, its title and its parent sections.

A value that is not a code label at all ("live/work units") is moved to
"other" rather than counted as wrong. When any label of a key is not named, the whole key is cleared, not just that
label: keeping the named part can invert the meaning (a model that lists every
construction type keeps only the two its exception names). A cleared key means
"not limited", so the control shows up in more filters, never in fewer.

A label counts as named when:
- occupancy: "Group A-3" / "Groups A, B and E" lists it, a subgroup such as
  "H-1" appears anywhere (tables print them bare), or the text says "mercantile
  occupancies" (and so on for each group's name). A bare letter such as "I" is
  also named by any of its subgroups.
- construction type: "Type IIA" / "Types I and II" lists it ("Type II" is also
  named by "Type IIA" or "IIB"), or it is "heavy timber" and the text says so.
"""

from __future__ import annotations

import re

_GROUP = r"(?:A|B|E|F|H|I|M|R|S|U)(?:-\d)?"
OCCUPANCY_RE = re.compile(rf"({_GROUP})(?:\s.*)?")  # "R-2 dormitories" -> R-2
_GROUP_LIST = re.compile(rf"(?i:\bgroups?)\s+({_GROUP}(?:\s*(?i:,|and/or|and|or)\s*{_GROUP})*)\b")
_NAMES = {
    "assembly": "A", "business": "B", "educational": "E", "factory": "F", "high-hazard": "H",
    "institutional": "I", "mercantile": "M", "residential": "R", "storage": "S", "utility": "U",
}  # fmt: skip
_NAMED = re.compile(rf"\b({'|'.join(_NAMES)})\s+(?:group\s+)?occupanc", re.I)

_TYPE = r"(?:IV|V|I{1,3})(?:-?(?:A|B|C|HT))?"
CONSTRUCTION_RE = re.compile(rf"(?:Type\s+)?({_TYPE})|(heavy timber)", re.I)  # "Type II-B", or a bare "II-B"
_TYPE_LIST = re.compile(rf"(?i:\btypes?)\s+({_TYPE}(?:\s*(?i:,|and|or)\s*{_TYPE})*)\b")


# What a code label looks like: a capital letter group ("A", "R-2", "Group C") or
# a type ("Type IIB", "heavy timber"). Anything else is a description.
_LABEL_SHAPE = {
    "occupancy": re.compile(r"(?:Group\s+)?[A-Z](?:-\d)?(?:\s|$)"),
    "construction_type": re.compile(r"(?i:type\s|heavy timber|no construction type|(?:I{1,3}|IV|V)(?:-?[AB])?$)"),
}


def _norm_type(t: str) -> str:
    return t.upper().replace("-", "") if not t.upper().endswith("HT") else t.upper()


def named_groups(text: str) -> set[str]:
    out = {g for m in _GROUP_LIST.finditer(text) for g in re.findall(_GROUP, m.group(1))}
    out |= set(re.findall(r"\b[ABEFHIMRSU]-\d\b", text))
    out |= {_NAMES[m.group(1).lower()] for m in _NAMED.finditer(text)}
    return out


def named_types(text: str) -> set[str]:
    out = {_norm_type(t) for m in _TYPE_LIST.finditer(text) for t in re.findall(_TYPE, m.group(1))}
    if re.search(r"heavy timber", text, re.I):
        out.add("HEAVY TIMBER")
    return out


def _occupancy_named(value: str, groups: set[str]) -> bool:
    m = OCCUPANCY_RE.fullmatch(value.removeprefix("Group ").strip())
    g = m.group(1) if m else None
    return bool(g) and (g in groups or ("-" not in g and any(x.split("-")[0] == g for x in groups)))


def _type_named(value: str, types: set[str]) -> bool:
    m = CONSTRUCTION_RE.fullmatch(value.strip())
    if not m:
        return False
    t = _norm_type(m.group(1)) if m.group(1) else "HEAVY TIMBER"
    return t in types or (t in ("I", "II", "III", "IV", "V") and any(x.rstrip("ABC") == t for x in types))


def grounded(applicability: dict, text: str) -> tuple[dict, list[str]]:
    """Applicability with a key cleared when it holds a label the text does not name, and the labels at fault."""
    checks = {
        "occupancy": (_occupancy_named, named_groups(text)),
        "construction_type": (_type_named, named_types(text)),
    }
    out, dropped = dict(applicability), []
    other = list(applicability.get("other") or [])
    for key, (named, vocab) in checks.items():
        values = []
        for v in applicability.get(key) or []:
            if _LABEL_SHAPE[key].match(v.strip()):
                values.append(v)
            elif v not in other:
                other.append(v)
        bad = [v for v in values if not named(v, vocab)]
        if bad:
            dropped += [f"{key} {v!r}" for v in bad]
            values = []
        out[key] = values
    out["other"] = other
    return out, dropped
