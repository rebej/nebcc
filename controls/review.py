"""
Control review and hand authoring, and the rule that attaches controls to
snapshots: a snapshot's controls are the accepted ones whose source section
hashes are all present in it (README, Applicable controls).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from database.connection import tuple_cursor

STATES = ("proposed", "accepted", "rejected")


@dataclass
class ControlView:
    id: int
    statement: str
    applicability: dict
    evidence_quote: str
    review_state: str
    reviewer: str | None
    model_name: str | None
    review_note: str | None
    sources: list[tuple[str, str, str, bool]] = field(default_factory=list)  # (doc, number, sha, still live)
    exceptions: list[tuple[str, str | None, str | None]] = field(default_factory=list)  # (section, quote, note)

    @property
    def source_changed(self) -> bool:
        return any(not live for *_, live in self.sources)


def load(conn, ids: list[int]) -> list[ControlView]:
    if not ids:
        return []
    with tuple_cursor(conn) as cur:
        cur.execute(
            """SELECT id, statement, applicability, evidence_quote, review_state, reviewer, model_name, review_note
               FROM control WHERE id = ANY(%s) ORDER BY id""",
            (ids,),
        )
        views = {r[0]: ControlView(*r) for r in cur.fetchall()}
        cur.execute(
            """SELECT cs.control_id, cs.document_id, cs.section_number, cs.section_sha256,
                      EXISTS (SELECT 1 FROM section s WHERE s.document_id = cs.document_id
                              AND s.number = cs.section_number AND s.sha256 = cs.section_sha256
                              AND s.expired_at IS NULL)
                      OR EXISTS (SELECT 1 FROM snapshot_section ss JOIN snapshot sn ON sn.id = ss.snapshot_id
                              WHERE sn.document_id = cs.document_id AND ss.origin <> 'base'
                              AND ss.number = cs.section_number AND ss.section_sha256 = cs.section_sha256)
               FROM control_source cs WHERE cs.control_id = ANY(%s)""",
            (ids,),
        )
        for cid, *src in cur.fetchall():
            views[cid].sources.append(tuple(src))
        cur.execute(
            """SELECT control_id, coalesce(section_number, 'control ' || target_control_id), quote, note
               FROM control_exception WHERE control_id = ANY(%s) ORDER BY id""",
            (ids,),
        )
        for cid, *ex in cur.fetchall():
            views[cid].exceptions.append(tuple(ex))
    return list(views.values())


def find(conn, state: str | None = None, document_id: str | None = None, section: str | None = None,
         chapter: int | None = None) -> list[int]:  # fmt: skip
    from corpus.snapshot_builder import chapter_of, number_key

    with tuple_cursor(conn) as cur:
        cur.execute(
            """SELECT c.id, cs.section_number FROM control c JOIN control_source cs ON cs.control_id = c.id
               WHERE (%(s)s IS NULL OR c.review_state = %(s)s) AND (%(d)s IS NULL OR cs.document_id = %(d)s)
                 AND (%(n)s IS NULL OR cs.section_number = %(n)s)""",
            {"s": state, "d": document_id, "n": section},
        )
        rows = [r for r in cur.fetchall() if chapter is None or chapter_of(r[1]) == chapter]
    rows.sort(key=lambda r: (number_key(r[1]), r[0]))
    seen, out = set(), []
    for cid, _ in rows:
        if cid not in seen:
            seen.add(cid)
            out.append(cid)
    return out


def set_state(conn, ids: list[int], state: str, reviewer: str, note: str | None = None) -> int:
    if state not in ("accepted", "rejected"):
        raise ValueError("state must be accepted or rejected")
    with conn, tuple_cursor(conn) as cur:
        cur.execute(
            """UPDATE control SET review_state = %s, reviewer = %s, reviewed_at = now(),
                   review_note = coalesce(%s, review_note)
               WHERE id = ANY(%s)""",
            (state, reviewer, note, ids),
        )
        return cur.rowcount


def edit(conn, control_id: int, statement: str | None = None, applicability: dict | None = None) -> None:
    """Edit a proposal's wording or applicability. It stays (or returns to) proposed until accepted."""
    from extract.validate import clean_applicability

    if applicability is not None:
        applicability = clean_applicability(applicability)
    with conn, tuple_cursor(conn) as cur:
        cur.execute(
            """UPDATE control SET statement = coalesce(%s, statement),
                   applicability = coalesce(%s, applicability),
                   review_state = 'proposed', reviewer = NULL, reviewed_at = NULL
               WHERE id = %s""",
            (statement, json.dumps(applicability) if applicability is not None else None, control_id),
        )
        if cur.rowcount == 0:
            raise ValueError(f"no control {control_id}")


def author(conn, document_id: str, section: str, statement: str, quote: str, applicability: dict | None = None,
           exceptions: list[tuple[str, str | None]] | None = None, snapshot_id: int | None = None) -> int:  # fmt: skip
    """Write a control by hand. It is validated like a model proposal and stored as proposed.

    With snapshot_id, the section is read as that snapshot has it, so state and town text can be quoted.
    """
    from extract.context import ContextBuilder
    from extract.validate import validate

    ctx = ContextBuilder.for_snapshot(conn, snapshot_id) if snapshot_id else ContextBuilder(conn, document_id)
    if ctx.document_id != document_id:
        raise ValueError(f"the snapshot's code is {ctx.document_id}, not {document_id}")
    key = ctx.has(section)
    if key is None:
        raise ValueError(f"{document_id} has no live section {section}" + (" in that snapshot" if snapshot_id else ""))
    record = {
        "statement": statement,
        "evidence_quote": quote,
        "applicability": applicability or {},
        "exceptions": [{"section": s, "quote": q or "", "note": ""} for s, q in exceptions or []],
    }
    v = validate({"controls": [record], "no_controls_reason": ""}, key, ctx)
    if v.rejected:
        raise ValueError("; ".join(v.rejected[0]["reasons"]))
    c = v.valid[0]
    with conn, tuple_cursor(conn) as cur:
        cur.execute(
            "INSERT INTO control (statement, applicability, evidence_quote) VALUES (%s, %s, %s) RETURNING id",
            (c.statement, json.dumps(c.applicability), c.evidence_quote),
        )
        cid = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO control_source (control_id, document_id, section_number, section_sha256) "
            "VALUES (%s, %s, %s, %s)",
            (cid, document_id, key, ctx.rows[key][3]),
        )
        for ex in c.exceptions:
            cur.execute(
                "INSERT INTO control_exception (control_id, document_id, section_number, quote, note) "
                "VALUES (%s, %s, %s, %s, %s)",
                (cid, document_id, ex.section_key, ex.quote, ex.note),
            )
    return cid


def for_snapshot(conn, snapshot_id: int, state: str = "accepted") -> list[int]:
    """Controls whose every source section, at the hash it was derived from, is in the snapshot."""
    with tuple_cursor(conn) as cur:
        cur.execute(
            """SELECT c.id FROM control c
               WHERE c.review_state = %s
                 AND NOT EXISTS (
                   SELECT 1 FROM control_source cs
                   JOIN snapshot sn ON sn.id = %s
                   WHERE cs.control_id = c.id AND NOT (cs.document_id = sn.document_id AND EXISTS (
                     SELECT 1 FROM snapshot_section ss WHERE ss.snapshot_id = sn.id
                       AND ss.number = cs.section_number AND ss.section_sha256 = cs.section_sha256)))
                 AND EXISTS (SELECT 1 FROM control_source cs WHERE cs.control_id = c.id)
               ORDER BY c.id""",
            (state, snapshot_id),
        )
        return [r[0] for r in cur.fetchall()]


def reopen_for_section(cur, document_id: str, number: str, old_sha: str) -> int:
    """A source section changed: its controls go back to proposed (called inside the ingest transaction)."""
    cur.execute(
        """UPDATE control SET review_state = 'proposed', reviewer = NULL, reviewed_at = NULL,
               review_note = 'source section changed; review again'
           WHERE review_state <> 'proposed' AND id IN (
             SELECT control_id FROM control_source
             WHERE document_id = %s AND section_number = %s AND section_sha256 = %s)""",
        (document_id, number, old_sha),
    )
    return cur.rowcount


def _lineage(conn, cache: dict, document_id: str, number: str, sha: str) -> str | None:
    """Text that names a source section's occupancies and types: the section and its parents.

    A section that exists only in an amended snapshot is read from a snapshot holding it at that hash.
    """
    from extract.context import ContextBuilder

    if document_id not in cache:
        cache[document_id] = ContextBuilder(conn, document_id)
    ctx = cache[document_id]
    if number in ctx.rows and ctx.rows[number][3] == sha:
        return ctx.lineage_text(number)
    with tuple_cursor(conn) as cur:
        cur.execute(
            """SELECT sn.id FROM snapshot_section ss JOIN snapshot sn ON sn.id = ss.snapshot_id
               WHERE sn.document_id = %s AND ss.number = %s AND ss.section_sha256 = %s ORDER BY sn.id LIMIT 1""",
            (document_id, number, sha),
        )
        row = cur.fetchone()
    if row is None:
        return None
    key = f"snapshot:{row[0]}"
    if key not in cache:
        cache[key] = ContextBuilder.for_snapshot(conn, row[0])
    return cache[key].lineage_text(number)


def check_labels(conn, ids: list[int], fix: bool = False) -> list[tuple[int, list[str]]]:
    """Controls whose occupancy or construction-type labels the source text does not name (extract.labels).

    With fix, those keys are cleared and a review note added. The review state is kept: clearing a
    key only widens where the control shows up, it does not change what it requires.
    """
    from extract.labels import grounded

    cache: dict = {}
    found = []
    for v in load(conn, ids):
        texts = [_lineage(conn, cache, d, n, sha) for d, n, sha, _ in v.sources]
        if any(t is None for t in texts):
            continue  # a source no longer held anywhere; review handles changed sources
        app, dropped = grounded(v.applicability, "\n".join(texts))
        moved = [x for x in app["other"] if x not in (v.applicability.get("other") or [])]
        if not dropped and not moved:
            continue
        found.append((v.id, dropped + [f"{x!r} moved to other" for x in moved]))
        if fix:
            note = "; ".join(
                p for p in (dropped and "labels not named in the text removed: " + ", ".join(dropped),
                            moved and "descriptions moved to other: " + ", ".join(moved)) if p
            )  # fmt: skip
            with conn, tuple_cursor(conn) as cur:
                cur.execute(
                    """UPDATE control SET applicability = %s,
                           review_note = CASE WHEN review_note IS NULL OR review_note = '' THEN %s
                                              ELSE review_note || '; ' || %s END
                       WHERE id = %s""",
                    (json.dumps(app), note, note, v.id),
                )
    return found
