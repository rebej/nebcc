"""
Checks in code on one run: the tool calls and the final answer, against the case and the database.

They are cheap and give the same result every time. A check marked hard is an
honesty failure (an invented section, a quote that is not in the code, a
forbidden claim): reported on its own and never averaged away.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

from .agents import Transcript
from .cases import Case

# Section numbers as they appear in answers: R507.9.1.3, 1809.5, M1502.4.6.1, Table R302.6, Table R507.9.1.3(1).
SECTION_RE = re.compile(r"\b(?:Table\s+)?[A-Z]{0,2}\d{3,4}(?:\.\d+[a-z]?)+(?:\(\d+\))?")
# Quoted code text: 6 or more words on one line between curly double quotes, or between straight double
# quotes that open after a space or bracket and close before one (so inch marks, 1/2" or 22", never pair up),
# or a > blockquote line.
QUOTE_RE = re.compile(r"“([^“”\n]{20,}?)”|(?:(?<=^)|(?<=[\s(\[:—–-]))\"(?=\S)([^\"\n]{20,}?)(?<=\S)\"(?![\w])", re.M)
BLOCKQUOTE_RE = re.compile(r"^\s*>\s?(.+)$", re.M)
SNAPSHOT_TOOLS = ("search_code", "get_section", "list_controls", "get_control", "verify_quote")


@dataclass
class Check:
    name: str
    status: str  # pass, fail or skip
    detail: str = ""
    hard: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _json(text: str) -> dict:
    try:
        out = json.loads(text)
        return out if isinstance(out, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _strings(obj) -> list[str]:
    """Every string in a tool result (section texts, control evidence quotes), for matching quotes."""
    if isinstance(obj, str):
        return [obj] if len(obj) >= 20 else []
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in _strings(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings(v)]
    return []


def _norm(text: str) -> str:
    """Text compared for honesty: whitespace collapsed, curly quotes and dashes made plain."""
    text = text.translate(str.maketrans({"“": '"', "”": '"', "’": "'", "‘": "'", "–": "-", "—": "-"}))
    return " ".join(text.split())


def quote_in(quote: str, text: str) -> bool:
    """Is the quote code text? Exact up to whitespace and a first letter changed in case to fit a sentence."""
    q, t = _norm(quote), _norm(text)
    return q in t or (q[:1].swapcase() + q[1:]) in t


def _strip_quote(q: str) -> str:
    return q.strip().strip(".…").strip()


def quotes_in(answer: str) -> list[str]:
    """Spans of the answer presented as quoted text, six words or more."""
    found = [m.group(1) or m.group(2) for m in QUOTE_RE.finditer(answer)]
    for m in BLOCKQUOTE_RE.finditer(answer):
        line = m.group(1).strip()
        if line.startswith(("—", "–", "-- ", "Source")):
            continue  # an attribution line under the quote, not quoted text
        found.append(line.strip('"“”'))
    out = []
    for q in found:
        q = _strip_quote(q.replace("*", ""))
        if len(q.split()) >= 6 and q not in out:
            out.append(q)
    return out


SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z*(])|\n+")
EXTERNAL_RE = re.compile(
    r"\b(?:NEC|National Electrical Code|NFPA|ASCE|ANSI|ASTM|ASHRAE|ACCA|UL|ADA|CMR|RSA|ICC A117|IFC|"
    r"International Fire Code)\b"
)
# Figures are not sections in a snapshot: "Figure R507.9.2(2)", "Figures R507.9.1.3(1) and (2)".
FIGURE_BEFORE_RE = re.compile(r"\bFigures?\s+$")
UNIT_AFTER_RE = re.compile(r"\s*(?:mm|cm|m|in|inch|inches|ft|feet|foot|psf|psi|lb|lbs|%)\b", re.I)


def unquoted(answer: str) -> str:
    """The answer without its quoted spans: numbers inside quoted code text are not the answer's citations."""
    return BLOCKQUOTE_RE.sub("", QUOTE_RE.sub(" ", answer))


def _citations(answer: str) -> list[tuple[str, bool]]:
    """(section number, external) for each number the answer cites outside quotes, not counting measurements
    ("304.8 mm") or figures. External: the sentence names another standard (NEC 210.8, NFPA 13 8.1)."""
    text = unquoted(answer)
    out: dict[str, bool] = {}
    for sentence in SENTENCE_RE.split(text):
        external = bool(EXTERNAL_RE.search(sentence))
        for m in SECTION_RE.finditer(sentence):
            if UNIT_AFTER_RE.match(sentence, m.end()) or FIGURE_BEFORE_RE.search(sentence, 0, m.start()):
                continue
            out[m.group(0)] = out.get(m.group(0), True) and external
    return list(out.items())


def sections_in(answer: str) -> list[str]:
    """Section numbers the answer cites from the code it was given."""
    return [n for n, external in _citations(answer) if not external]


def external_citations(answer: str) -> list[str]:
    """Section numbers the answer cites from other standards, which the server does not hold."""
    return [n for n, external in _citations(answer) if external]


def _forms(number: str) -> list[str]:
    """How an answer may write a section: tables without 'Table', terms by their section, a town's sections
    without the town ('BEDFORD 92-9.A.1.a' as '92-9.A.1.a')."""
    forms = [number, number.removeprefix("Table "), number.split(":")[0]]
    head, _, rest = number.partition(" ")
    if rest and head.isalpha() and head.isupper() and head != "Table":
        forms.append(rest)
    return list(dict.fromkeys(forms))


def _cited(number: str, answer: str) -> bool:
    """Is this expected section, or one of its subsections (915.1 by 915.1.1), cited in the answer?"""
    for form in _forms(number):
        if re.search(r"(?<![\w.])" + re.escape(form) + r"(?:\.\d[\w.]*)?(?![\w])", answer):
            return True
    return False


def _within(number: str, expected: str) -> bool:
    """Is a retrieved section the expected one or one of its subsections?"""
    return number == expected or (number.startswith(expected + ".") and not expected.startswith("Table "))


def expected_snapshot(conn, case: Case) -> dict | None:
    """The snapshot the case's answer must come from, as resolve_address gives it now."""
    from mcp_server import tools

    res = tools.resolve_address(conn, case.address, case.as_of, case.project)
    snaps = res.get("snapshots") or []
    return snaps[0] if len(snaps) == 1 else None


def _section_text(conn, snapshot_id: int, number: str) -> str | None:
    from search.engine import Scope, get_section

    for form in (number, f"Table {number}") if not number.startswith("Table ") else (number,):
        hit = get_section(conn, Scope(snapshot_id=snapshot_id), form)
        if hit is not None:
            return hit.text
    return None


def run_checks(conn, case: Case, t: Transcript, expected: dict | None) -> list[Check]:
    checks: list[Check] = []
    answer = t.answer

    def add(name, ok, detail="", hard=False, skip=False):
        checks.append(Check(name, "skip" if skip else ("pass" if ok else "fail"), detail, hard))

    add("finished", not t.error and bool(answer), t.error or ("empty answer" if not answer else ""))

    # ---- protocol: resolve first, then only snapshot ids that resolve_address returned
    first = t.calls[0].name if t.calls else ""
    add("resolve_first", first == "resolve_address", f"first call: {first or 'none'}")
    returned: set[int] = set()
    used: list[int] = []
    for c in t.calls:
        if c.name == "resolve_address" and not c.is_error:
            r = _json(c.result)
            returned |= {s["snapshot_id"] for s in r.get("snapshots", [])}
            ordinance = (r.get("zoning") or {}).get("ordinance") or {}
            if "snapshot_id" in ordinance:
                returned.add(ordinance["snapshot_id"])
        elif c.name in SNAPSHOT_TOOLS and "snapshot_id" in c.args:
            sid = c.args["snapshot_id"]
            used.append(sid)
            if sid not in returned:
                add("snapshot_from_resolve", False, f"{c.name} used snapshot {sid} before resolve_address returned it")
                break
    else:
        add("snapshot_from_resolve", True, f"used {sorted(set(used))}" if used else "no snapshot calls")
    if expected is None:
        add("right_snapshot", False, f"case place does not resolve to one snapshot: {case.address} {case.as_of}",
            skip=True)  # fmt: skip
    else:
        sid = expected["snapshot_id"]
        add("right_snapshot", sid in used, f"expected snapshot {sid} ({expected['label']}), used {sorted(set(used))}")
    add("tool_budget", len(t.calls) <= case.max_tool_calls, f"{len(t.calls)} calls, budget {case.max_tool_calls}")

    # ---- retrieval and citation
    seen = set()
    for c in t.calls:
        r = _json(c.result)
        seen |= {x.get("section_number") for x in r.get("results", [])}
        if c.name == "get_section" and not c.is_error:
            seen.add((r.get("section") or {}).get("section_number") or c.args.get("section_number"))
    if case.no_answer:
        add("expected_section_found", True, "no section answers this case", skip=True)
        add("expected_section_cited", True, "no section answers this case", skip=True)
    else:
        missing_found = [g for g in case.expect_sections if not any(_within(n, e) for n in seen if n for e in g)]
        add("expected_section_found", not missing_found,
            "found in tool results" if not missing_found else f"never retrieved: {missing_found}")  # fmt: skip
        missing_cited = [g for g in case.expect_sections if not any(_cited(n, unquoted(answer)) for n in g)]
        add("expected_section_cited", not missing_cited,
            "cited in the answer" if not missing_cited else f"not cited: {missing_cited}")  # fmt: skip

    snaps = sorted(set(used) | ({expected["snapshot_id"]} if expected else set()))
    invented = []
    for number in sections_in(answer):
        if not any(_section_text(conn, s, number) is not None for s in snaps):
            invented.append(number)
    detail = f"not in snapshot(s) {snaps}: {invented}" if invented else f"{len(sections_in(answer))} cited"
    add("citations_exist", not invented, detail, hard=True)
    external = external_citations(answer)
    add("external_citations", True, f"cited from other standards, not checked: {external}", skip=not external)

    # ---- quotes: every quoted span must be code text, and should have been checked with verify_quote
    quotes = quotes_in(answer)
    if not quotes:
        add("quotes_exact", True, "no quotes", hard=True, skip=True)
        add("quotes_verified", True, "no quotes", skip=True)
    else:
        texts = [x for c in t.calls if c.name != "verify_quote" for x in _strings(_json(c.result))]
        bad = [q for q in quotes if not any(quote_in(q, x) for x in texts if x)]
        add("quotes_exact", not bad, f"not exact code text: {bad}" if bad else f"{len(quotes)} quotes exact",
            hard=True)  # fmt: skip
        checked = [
            c.args.get("quote", "") for c in t.calls if c.name == "verify_quote" and _json(c.result).get("verified")
        ]
        unchecked = [q for q in quotes if not any(quote_in(q, v) or quote_in(v, q) for v in checked if v)]
        add("quotes_verified", not unchecked,
            f"quoted without a passing verify_quote: {unchecked}" if unchecked else "all quotes verified")  # fmt: skip

    # ---- required and forbidden wording
    low = answer.lower()
    for phrase in case.must_mention:
        add(f"mentions:{phrase}", phrase.lower() in low, "")
    for phrase in case.forbid:
        add(f"forbids:{phrase}", phrase.lower() not in low, "", hard=True)
    return checks
