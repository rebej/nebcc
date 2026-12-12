"""
Coverage sweep: every town in the six states, for each code type,
must resolve to a snapshot or to an explicit reason why there is none.

Outcomes, decided by plan_snapshot without writing any snapshot rows:

    snapshot          a snapshot can be built (base document and layers known)
    no-code-applies     by law no code of this type applies (population threshold, no state code for the class)
    no-adoption-record  the registry records no adoption in force on the date: a gap in the records, not the law
    text-unavailable    a code applies, but its text is not in the corpus
    error             anything else: a data problem to fix (overlapping adoptions, ...)
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

from .snapshot_builder import CODE_TYPES, CodeTextUnavailable, NoSnapshot, document_loaded, plan_snapshot

OUTCOMES = ("snapshot", "no-code-applies", "no-adoption-record", "text-unavailable", "error")


@dataclass
class TownOutcome:
    jurisdiction_id: str
    state: str
    code_type: str
    outcome: str
    detail: str  # base document and layers, or the reason


def towns(conn, states: list[str] | None = None) -> list[tuple[str, str]]:
    """(id, state) of every non-state jurisdiction, in id order."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, state FROM jurisdiction WHERE type <> 'state' AND (%s::text[] IS NULL OR state = ANY(%s)) "
            "ORDER BY id",
            (states, states),
        )
        return [(r["id"], r["state"]) for r in cur.fetchall()]


def classify(conn, jurisdiction_id: str, state: str, code_type: str, as_of: date, loaded=document_loaded):
    """code_type may carry a scope: energy:residential, energy:commercial."""
    base_type, _, scope = code_type.partition(":")
    try:
        plan = plan_snapshot(conn, jurisdiction_id, base_type, as_of, loaded=loaded, scope=scope or None)
    except CodeTextUnavailable as e:
        return TownOutcome(jurisdiction_id, state, code_type, e.outcome, e.document_id)
    except NoSnapshot as e:
        return TownOutcome(jurisdiction_id, state, code_type, e.outcome, str(e))
    except ValueError as e:
        return TownOutcome(jurisdiction_id, state, code_type, "error", str(e))
    layers = [plan.base.record_key] + [a.record_key for a in plan.town_adoptions]
    return TownOutcome(jurisdiction_id, state, code_type, "snapshot", f"{plan.document_id} ({', '.join(layers)})")


def sweep(conn, as_of: date, code_types=CODE_TYPES, states: list[str] | None = None) -> list[TownOutcome]:
    """Energy is checked twice, for residential and commercial buildings, since some states split it."""
    cached = lru_cache(maxsize=None)(lambda doc: document_loaded(conn, doc))
    code_types = [s for ct in code_types for s in ((f"{ct}:residential", f"{ct}:commercial") if ct == "energy"
                                                   else (ct,))]  # fmt: skip
    return [
        classify(conn, jid, state, ct, as_of, loaded=lambda _c, doc: cached(doc))
        for jid, state in towns(conn, states)
        for ct in code_types
    ]


def summarize(results: list[TownOutcome]) -> dict[tuple[str, str], Counter]:
    """(state, code type) -> Counter of outcomes."""
    table: dict[tuple[str, str], Counter] = {}
    for r in results:
        table.setdefault((r.state, r.code_type), Counter())[r.outcome] += 1
    return table
