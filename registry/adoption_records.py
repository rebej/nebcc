"""
Code adoption records: which code each jurisdiction adopted, in force when,
on what source. Curated in registry/data/records.toml and loaded into the
database; adoptions dropped from the file are expired, never deleted.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

RECORDS = Path(__file__).resolve().parent / "data" / "records.toml"


@dataclass
class Adoption:
    record_key: str
    jurisdiction_id: str
    document_id: str
    document_title: str
    edition: str
    code_type: str
    state_code_name: str | None
    in_force_start: date
    in_force_end: date | None
    adopted_date: date | None
    applies_to: str | None
    citation: str | None
    source_url: str
    verification: str
    notes: str | None
    scope: str | None = None  # residential or commercial; None covers all buildings

    def in_force(self, on: date) -> bool:
        return self.in_force_start <= on and (self.in_force_end is None or on < self.in_force_end)


def load_records(conn, path: Path = RECORDS) -> dict[str, int]:
    """Upsert curated states, documents, adoptions and town notes. One transaction."""
    with open(path, "rb") as f:
        data = tomllib.load(f)
    with conn, conn.cursor() as cur:
        for s in data.get("state", []):
            cur.execute(
                """UPDATE jurisdiction SET precedence_model = %s, precedence_citation = %s,
                       precedence_source_url = %s, precedence_quote = %s, precedence_verification = %s,
                       precedence_notes = %s, precedence_params = %s
                   WHERE id = %s AND type = 'state'""",
                (
                    s["precedence_model"],
                    s["citation"],
                    s["source_url"],
                    s.get("quote"),
                    s["verification"],
                    s.get("notes"),
                    json.dumps(s.get("params", {})),
                    s["id"],
                ),
            )
            if cur.rowcount != 1:
                raise ValueError(f"state {s['id']} not in jurisdiction table; run the geo load first")
        for d in data.get("document", []):
            cur.execute(
                """INSERT INTO document (id, publisher, title, edition, code_type) VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET publisher = EXCLUDED.publisher, title = EXCLUDED.title,
                       edition = EXCLUDED.edition, code_type = EXCLUDED.code_type""",
                (d["id"], d["publisher"], d["title"], d["edition"], d["code_type"]),
            )
        keys = []
        for a in data.get("adoption", []):
            keys.append(a["key"])
            cur.execute(
                """INSERT INTO adoption (record_key, jurisdiction_id, document_id, state_code_name, in_force_start,
                       in_force_end, adopted_date, citation, source_url, applies_to, verification, notes, scope)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (record_key) DO UPDATE SET
                       jurisdiction_id = EXCLUDED.jurisdiction_id, document_id = EXCLUDED.document_id,
                       state_code_name = EXCLUDED.state_code_name, in_force_start = EXCLUDED.in_force_start,
                       in_force_end = EXCLUDED.in_force_end, adopted_date = EXCLUDED.adopted_date,
                       citation = EXCLUDED.citation, source_url = EXCLUDED.source_url,
                       applies_to = EXCLUDED.applies_to, verification = EXCLUDED.verification,
                       notes = EXCLUDED.notes, scope = EXCLUDED.scope, expired_at = NULL""",
                (
                    a["key"],
                    a["jurisdiction"],
                    a["document"],
                    a.get("state_code_name"),
                    a["in_force_start"],
                    a.get("in_force_end"),
                    a.get("adopted_date"),
                    a.get("citation"),
                    a["source_url"],
                    a.get("applies_to"),
                    a["verification"],
                    a.get("notes"),
                    a.get("scope"),
                ),
            )
        cur.execute(
            "UPDATE adoption SET expired_at = now() WHERE record_key IS NOT NULL AND expired_at IS NULL "
            "AND NOT (record_key = ANY(%s))",
            (keys,),
        )
        expired = cur.rowcount
        for t in data.get("town", []):
            cur.execute(
                """UPDATE jurisdiction SET local_notes = %s, local_source_url = %s, local_verification = %s
                   WHERE id = %s AND type <> 'state'""",
                (t["notes"], t["source_url"], t["verification"], t["id"]),
            )
            if cur.rowcount != 1:
                raise ValueError(f"town {t['id']} not in jurisdiction table")
    return {
        "states": len(data.get("state", [])),
        "documents": len(data.get("document", [])),
        "adoptions": len(keys),
        "expired": expired,
        "towns": len(data.get("town", [])),
    }


class AdoptionRegistry:
    def __init__(self, conn=None):
        self._conn = conn

    @property
    def conn(self):
        if self._conn is None:
            from database.connection import connect

            self._conn = connect()
        return self._conn

    def get_adoptions(self, jurisdiction_ids: list[str], on: date | None = None) -> list[Adoption]:
        """Live adoption records for these jurisdictions; only those in force on a date if one is given."""
        with self.conn.cursor() as cur:
            cur.execute(
                """SELECT a.record_key, a.jurisdiction_id, a.document_id, d.title AS document_title, d.edition,
                          d.code_type, a.state_code_name, a.in_force_start, a.in_force_end, a.adopted_date,
                          a.applies_to, a.citation, a.source_url, a.verification, a.notes, a.scope
                   FROM adoption a JOIN document d ON d.id = a.document_id
                   WHERE a.jurisdiction_id = ANY(%s) AND a.expired_at IS NULL
                   ORDER BY a.jurisdiction_id, d.code_type, a.in_force_start""",
                (jurisdiction_ids,),
            )
            rows = [Adoption(**r) for r in cur.fetchall()]
        return [a for a in rows if on is None or a.in_force(on)]

    def get_adoptions_for_jurisdiction(self, jurisdiction_id: str, on: date | None = None) -> list[Adoption]:
        return self.get_adoptions([jurisdiction_id], on)
