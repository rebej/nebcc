"""
The six read tools of the NEBCC MCP server, as plain functions.

Every tool except resolve_address takes a snapshot id, and that is how scoping
is enforced: an unknown id is refused, and results come only from that
snapshot. Every result carries the snapshot id, section number and SHA-256 so
a client can cite exactly, and verify_quote lets it check a quote before using it.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from database.connection import tuple_cursor

AUTHORITY_NOTICE = (
    "This is research help, not a code determination. The local building official has the final say "
    "on which code applies and how it is read; confirm with the town before relying on it."
)
CODE_TYPES = ("residential", "building")
MAX_RESULTS = 10
TABLE_RE = re.compile(r"\bTables?\s+([A-Z]{0,2}\d{3,4}(?:\.\d+)*(?:\(\d+\))?)")
EXCEPTION_RE = re.compile(r"\bExceptions?:\s*(.+?)(?=\s+\bExceptions?:|$)", re.S)


class ToolError(ValueError):
    """A request the server refuses; the message says what to do instead."""


def snapshot_info(conn, snapshot_id: Any) -> dict:
    """The snapshot record, or ToolError: this is the scoping check every scoped tool runs first."""
    if isinstance(snapshot_id, bool) or not isinstance(snapshot_id, int) or snapshot_id <= 0:
        raise ToolError("snapshot_id must be a positive integer from resolve_address")
    with tuple_cursor(conn) as cur:
        cur.execute(
            "SELECT id, jurisdiction_id, code_type, as_of, document_id, merkle_root, warnings "
            "FROM snapshot WHERE id = %s",
            (snapshot_id,),
        )
        row = cur.fetchone()
    if row is None:
        raise ToolError(f"unknown snapshot_id {snapshot_id}: call resolve_address to get a snapshot for an address")
    sid, jur, code_type, as_of, doc, root, warnings = row
    return {"snapshot_id": sid, "jurisdiction_id": jur, "code_type": code_type, "as_of": as_of.isoformat(),
            "base_document": doc, "merkle_root": root, "caveats": warnings or []}  # fmt: skip


def _cite(snap: dict, hit) -> dict:
    return {
        "snapshot_id": snap["snapshot_id"],
        "document_id": hit.document_id,
        "section_number": hit.number,
        "title": hit.title,
        "sha256": hit.sha256,
        "origin": hit.origin,  # base, state (state amendment) or town (town amendment)
    }


# ---------------------------------------------------------------- resolve_address


def resolve_address(conn, address: str, as_of: str | None = None, project_type: str | None = None,
                    lat: float | None = None, lon: float | None = None) -> dict:  # fmt: skip
    from corpus.snapshot_builder import NoSnapshot, build_snapshot
    from registry.jurisdiction import JurisdictionRegistry
    from registry.resolver import resolve

    if not address or not address.strip():
        raise ToolError("address is required, e.g. '15 Jenkins Rd, Bedford, NH'")
    try:
        when = date.fromisoformat(as_of) if as_of else date.today()
    except ValueError:
        raise ToolError("as_of must be a date like 2025-03-01")
    if project_type is not None and project_type not in CODE_TYPES:
        raise ToolError(f"project_type must be one of {', '.join(CODE_TYPES)} (residential: one- and two-family "
                        "dwellings and townhouses; building: everything else)")  # fmt: skip

    res = resolve(address, as_of=when, registry=JurisdictionRegistry(conn))
    out: dict = {"query": address, "as_of": when.isoformat(), "resolved": res.resolved,
                 "authority_notice": AUTHORITY_NOTICE}  # fmt: skip
    if not res.resolved:
        out["problems"] = res.match.warnings or ["address not found in the six New England states"]
        return out
    state, town = res.chain[0], res.chain[-1]
    prec = state.precedence
    out["jurisdiction_chain"] = [{"id": j.id, "name": j.name, "type": j.type} for j in res.chain]
    out["precedence"] = (
        {"model": prec.model.value, "params": prec.params, "citation": prec.citation, "source_url": prec.source_url}
        if prec
        else None
    )
    out["adoptions"] = [
        {"document_id": c.adoption.document_id, "code_type": c.adoption.code_type, "level": c.level,
         "status": c.status, "reason": c.reason, "citation": c.adoption.citation,
         "source_url": c.adoption.source_url, "in_force_start": c.adoption.in_force_start.isoformat()}
        for c in res.codes
    ]  # fmt: skip
    out["snapshots"], out["no_code_applies"], out["no_snapshot"] = [], [], []
    for code_type in [project_type] if project_type else CODE_TYPES:
        try:
            snap = build_snapshot(conn, town.id, code_type, when)
        except NoSnapshot as e:
            # outcome: no-code-applies (the law), no-adoption-record (a gap in our records) or
            # text-unavailable (a code applies but its text is not loaded): only the first means "none".
            out["no_code_applies" if e.outcome == "no-code-applies" else "no_snapshot"].append(
                {"code_type": code_type, "outcome": e.outcome, "reason": str(e)}
            )
            continue
        out["snapshots"].append(
            {"snapshot_id": snap.id, "code_type": code_type, "label": snap.label, "base_document": snap.document_id,
             "merkle_root": snap.merkle_root, "sections": snap.sections, "origins": snap.origins,
             "layers": snap.layers, "caveats": snap.warnings}  # fmt: skip
        )
    from registry.hazards import hazards_for

    if (lat is None) != (lon is None):
        raise ToolError("give both lat and lon, or neither")
    if lat is not None:
        here = JurisdictionRegistry(conn).containing_point(lat, lon)
        if here is None or here.id != town.id:
            raise ToolError(f"lat/lon {lat},{lon} is not in {town.name}, {town.state}"
                            + (f" (it is in {here.name}, {here.state})" if here else ""))  # fmt: skip
    out["hazards"] = hazards_for(conn, town.id, lat, lon).to_dict()
    from registry.zoning import zoning_for

    out["zoning"] = zoning_for(conn, town.id, lat, lon).to_dict()
    try:  # the ordinance text, searchable like the codes when the town's ordinance is loaded
        snap = build_snapshot(conn, town.id, "zoning", when)
        out["zoning"]["ordinance"] = {"snapshot_id": snap.id, "label": snap.label, "base_document": snap.document_id,
                                      "sections": snap.sections, "caveats": snap.warnings}  # fmt: skip
    except NoSnapshot as e:
        out["zoning"]["ordinance"] = {"outcome": e.outcome, "reason": str(e)}
    out["notes"] = res.notes
    return out


# ---------------------------------------------------------------- search_code


def search_code(conn, embedder, reranker, snapshot_id: int, query: str, origin: str | None = None,
                limit: int = 5) -> dict:  # fmt: skip
    from search.engine import Scope, search

    snap = snapshot_info(conn, snapshot_id)
    if not query or not query.strip():
        raise ToolError("query is required")
    if origin is not None and origin not in ("base", "state", "town", "amended"):
        raise ToolError("origin filter must be base, state, town or amended")
    limit = max(1, min(int(limit), MAX_RESULTS))
    hits = search(conn, embedder, Scope(snapshot_id=snap["snapshot_id"]), query,
                  k=limit if origin is None else MAX_RESULTS * 3, reranker=reranker)  # fmt: skip
    if origin == "amended":
        hits = [h for h in hits if h.origin != "base"]
    elif origin:
        hits = [h for h in hits if h.origin == origin]
    return {
        "snapshot": snap,
        "query": query,
        "results": [_cite(snap, h) | {"text": h.text, "matched_passage": h.matched_chunk} for h in hits[:limit]],
        "how_to_cite": "Cite as '<section_number> (snapshot <snapshot_id>, sha256 <first 12>)'; "
        "check any quote with verify_quote first.",
    }


# ---------------------------------------------------------------- get_section


def get_section(conn, snapshot_id: int, section_number: str) -> dict:
    from corpus.ingest import cross_references
    from search.engine import Scope
    from search.engine import get_section as engine_get

    snap = snapshot_info(conn, snapshot_id)
    hit = engine_get(conn, Scope(snapshot_id=snap["snapshot_id"]), (section_number or "").strip())
    if hit is None:
        raise ToolError(f"section {section_number!r} is not in snapshot {snapshot_id} (it may not exist in this code "
                        "or may have been deleted by an amendment); use search_code to find it")  # fmt: skip
    with tuple_cursor(conn) as cur:
        cur.execute(
            "SELECT number FROM snapshot_section WHERE snapshot_id = %s AND number LIKE %s",
            (snap["snapshot_id"], hit.number + ".%"),
        )
        children = sorted(r[0] for r in cur.fetchall() if r[0].count(".") == hit.number.count(".") + 1)
    return {
        "snapshot": snap,
        "section": _cite(snap, hit) | {"heading": hit.heading, "text": hit.text},
        "cross_references": cross_references(hit.text, hit.number)
        + list(dict.fromkeys(f"Table {t}" for t in TABLE_RE.findall(hit.text))),
        "exceptions": [m.group(1).strip() for m in EXCEPTION_RE.finditer(hit.text)],
        "subsections": children,
    }


# ---------------------------------------------------------------- controls


def _control_dict(snap: dict, v) -> dict:
    return {
        "control_id": v.id,
        "statement": v.statement,
        "applicability": v.applicability,
        "evidence_quote": v.evidence_quote,
        "sources": [{"snapshot_id": snap["snapshot_id"], "document_id": d, "section_number": n, "sha256": sha}
                    for d, n, sha, _live in v.sources],  # fmt: skip
        "exceptions": [{"section_number": s, "quote": q, "note": note} for s, q, note in v.exceptions],
        "review": {"state": v.review_state, "reviewer": v.reviewer},
    }


def matches(
    applicability: dict, section_numbers: list[str], wanted: dict[str, str], section_prefix: str | None
) -> bool:
    """Whether a control passes the list_controls filters.

    A filter value matches when it is a substring of one of the control's
    applicability values for that key. A control with no values for a key is
    not limited on that key, so it matches every value: a smoke-alarm control
    with no occupancy listed still applies to an R-3 house.
    """
    if section_prefix and not any(n.startswith(section_prefix) for n in section_numbers):
        return False
    for key, want in wanted.items():
        values = applicability.get(key) or []
        if values and not any(want in str(x).lower() for x in values):
            return False
    return True


def list_controls(
    conn,
    snapshot_id: int,
    occupancy: str | None = None,
    construction_type: str | None = None,
    element: str | None = None,
    hazard: str | None = None,
    section_prefix: str | None = None,
) -> dict:
    from controls.review import for_snapshot, load

    snap = snapshot_info(conn, snapshot_id)
    views = load(conn, for_snapshot(conn, snap["snapshot_id"]))
    wanted = {k: v.lower() for k, v in dict(occupancy=occupancy, construction_type=construction_type,
                                            element=element, hazard=hazard).items() if v}  # fmt: skip

    kept = [v for v in views if matches(v.applicability, [n for _, n, _, _ in v.sources], wanted, section_prefix)]
    note = "Only reviewed and accepted controls whose sources are unchanged in this snapshot are listed."
    return {"snapshot": snap, "count": len(kept), "controls": [_control_dict(snap, v) for v in kept], "note": note}


def get_control(conn, snapshot_id: int, control_id: int) -> dict:
    from controls.review import for_snapshot, load

    snap = snapshot_info(conn, snapshot_id)
    if control_id not in for_snapshot(conn, snap["snapshot_id"]):
        raise ToolError(f"control {control_id} is not an accepted control of snapshot {snapshot_id}; "
                        "use list_controls")  # fmt: skip
    return {"snapshot": snap, "control": _control_dict(snap, load(conn, [control_id])[0])}


# ---------------------------------------------------------------- verify_quote


def verify_quote(conn, snapshot_id: int, section_number: str, quote: str) -> dict:
    from search.engine import Scope
    from search.engine import get_section as engine_get

    snap = snapshot_info(conn, snapshot_id)
    if not quote:
        raise ToolError("quote is required")
    hit = engine_get(conn, Scope(snapshot_id=snap["snapshot_id"]), (section_number or "").strip())
    if hit is None:
        return {"snapshot_id": snap["snapshot_id"], "section_number": section_number, "verified": False,
                "reason": "section not in this snapshot"}  # fmt: skip
    exact = quote in hit.text
    out = {"snapshot_id": snap["snapshot_id"], "section_number": hit.number, "sha256": hit.sha256,
           "origin": hit.origin, "verified": exact}  # fmt: skip
    if not exact:
        squash = lambda s: " ".join(s.split())  # noqa: E731
        out["reason"] = (
            "matches only after collapsing whitespace; quote the text exactly"
            if squash(quote) in squash(hit.text)
            else "not a substring of this section's text in this snapshot"
        )
    return out
