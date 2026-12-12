"""
Import controls from a `just controls-export` file (format nebcc-controls/1).

For each exported control:
- already in the database (same statement, quote and source sections): skipped;
  if the database copy is still proposed and the export holds a review, the
  review is restored onto it (e.g. after re-importing a model's answers);
- source section no longer live at the exported hash (the text changed, or the
  section is gone): imported, but returned to proposed, as re-ingest would do;
- source document has no live sections (not ingested yet): left out, with a
  message, so reviews are not reopened just because the corpus is missing;
- otherwise: inserted with its review state, reviewer, dates and provenance.

Links between controls (target_control_id) are remapped to the new ids. The
whole file is one transaction; a dry run rolls it back.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


from .export import FORMAT
from extract.validate import clean_applicability
from database.connection import tuple_cursor

CHANGED_NOTE = "source section changed since export; review again"


@dataclass
class ImportReport:
    added: int = 0
    restored: int = 0  # review decision applied to an existing proposed control
    duplicates: int = 0  # already present, nothing to do
    reopened: int = 0  # added as proposed because the source text changed
    conflicts: list[str] = field(default_factory=list)  # existing copy reviewed differently: kept as is
    skipped: list[str] = field(default_factory=list)  # left out, with the reason

    @property
    def summary(self) -> str:
        parts = [f"{self.added} added", f"{self.restored} reviews restored", f"{self.duplicates} already present"]
        if self.reopened:
            parts.append(f"{self.reopened} of the added returned to proposed (source changed)")
        if self.conflicts:
            parts.append(f"{len(self.conflicts)} conflicts kept as in the database")
        if self.skipped:
            parts.append(f"{len(self.skipped)} skipped")
        return ", ".join(parts)


def read_export(path: Path) -> list[dict]:
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        raise ValueError(f"{path} is empty")
    header = json.loads(lines[0])
    if header.get("format") != FORMAT:
        raise ValueError(f"{path} is not a {FORMAT} export (header: {lines[0][:80]})")
    records = [json.loads(ln) for ln in lines[1:]]
    if header.get("controls") != len(records):
        raise ValueError(f"{path} says {header.get('controls')} controls but holds {len(records)}: truncated?")
    return records


def _identity(statement: str, quote: str, sources) -> tuple:
    return (statement, quote, frozenset((s[0], s[1], s[2]) for s in sources))


def import_records(conn, records: list[dict], dry_run: bool = False) -> ImportReport:
    report = ImportReport()
    cur = tuple_cursor(conn)
    try:
        cur.execute("""SELECT c.id, c.statement, c.evidence_quote, c.review_state,
                      array_agg(ARRAY[cs.document_id, cs.section_number, cs.section_sha256])
               FROM control c JOIN control_source cs ON cs.control_id = c.id GROUP BY c.id""")
        existing = {_identity(st, q, srcs): (cid, state) for cid, st, q, state, srcs in cur.fetchall()}
        # Live text: the base sections, plus state and town amended text held by a snapshot (controls
        # extracted with `extract run --snapshot` cite those hashes; build snapshots before importing).
        cur.execute("""SELECT document_id, number, sha256 FROM section WHERE expired_at IS NULL
                       UNION SELECT sn.document_id, ss.number, ss.section_sha256
                       FROM snapshot_section ss JOIN snapshot sn ON sn.id = ss.snapshot_id
                       WHERE ss.origin <> 'base'""")
        live: dict[str, dict[str, set[str]]] = {}
        for doc, num, sha in cur.fetchall():
            live.setdefault(doc, {}).setdefault(num, set()).add(sha)

        id_map: dict[int, int] = {}
        pending_links: list[tuple[int, dict, int]] = []  # (new control id, exception, old target id)
        for r in records:
            label = f"#{r.get('id')} {r['sources'][0]['section_number'] if r.get('sources') else '?'}"
            sources = [(s["document_id"], s["section_number"], s["section_sha256"]) for s in r.get("sources", [])]
            if not sources:
                report.skipped.append(f"{label}: no source sections")
                continue
            missing_docs = sorted({d for d, _, _ in sources if d not in live})
            if missing_docs:
                report.skipped.append(f"{label}: {', '.join(missing_docs)} not ingested (just corpus-ingest)")
                continue

            match = existing.get(_identity(r["statement"], r["evidence_quote"], sources))
            if match:
                cid, state = match
                id_map[r["id"]] = cid
                if state == r["review_state"] or r["review_state"] == "proposed":
                    report.duplicates += 1
                elif state == "proposed":
                    cur.execute(
                        """UPDATE control SET review_state = %s, reviewer = %s, reviewed_at = %s,
                               review_note = coalesce(%s, review_note) WHERE id = %s""",
                        (r["review_state"], r["reviewer"], r["reviewed_at"], r["review_note"], cid),
                    )
                    report.restored += 1
                else:
                    report.conflicts.append(f"{label}: {state} in the database, {r['review_state']} in the file")
                continue

            changed = any(sha not in live[d].get(n, ()) for d, n, sha in sources)
            state, reviewer, reviewed_at, note = r["review_state"], r["reviewer"], r["reviewed_at"], r["review_note"]
            if changed and state != "proposed":
                state, reviewer, reviewed_at, note = "proposed", None, None, CHANGED_NOTE
            app = json.dumps(clean_applicability(r.get("applicability")))
            cur.execute(
                """INSERT INTO control (statement, applicability, evidence_quote, review_state, reviewer, reviewed_at,
                       model_name, prompt_version, review_note, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, coalesce(%s::timestamptz, now())) RETURNING id""",
                (r["statement"], app, r["evidence_quote"], state, reviewer,
                 reviewed_at, r.get("model_name"), r.get("prompt_version"), note, r.get("created_at")),
            )  # fmt: skip
            cid = cur.fetchone()[0]
            id_map[r["id"]] = cid
            existing[_identity(r["statement"], r["evidence_quote"], sources)] = (cid, state)
            for d, n, sha in sources:
                cur.execute(
                    "INSERT INTO control_source (control_id, document_id, section_number, section_sha256) "
                    "VALUES (%s, %s, %s, %s)",
                    (cid, d, n, sha),
                )
            for ex in r.get("exceptions", []):
                if ex.get("target_control_id") is not None:
                    pending_links.append((cid, ex, ex["target_control_id"]))
                    continue
                cur.execute(
                    "INSERT INTO control_exception (control_id, document_id, section_number, quote, note) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (cid, ex["document_id"], ex["section_number"], ex.get("quote"), ex.get("note")),
                )
            report.added += 1
            report.reopened += changed and r["review_state"] != "proposed"

        for cid, ex, old_target in pending_links:
            if old_target not in id_map:
                report.skipped.append(f"exception link of control {cid} to #{old_target}: target not in the file")
                continue
            cur.execute(
                "INSERT INTO control_exception (control_id, target_control_id, quote, note) VALUES (%s, %s, %s, %s)",
                (cid, id_map[old_target], ex.get("quote"), ex.get("note")),
            )
        if dry_run:
            conn.rollback()
        else:
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
    return report
