"""
Export controls to JSON Lines: one control per line, with its sources and
exceptions, so the file stands alone as a backup or for review elsewhere.

Evidence and exception quotes are verbatim code text, so exports of model-code
controls stay local like the downloads (default folder data/exports/, untracked).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


from corpus.snapshot_builder import chapter_of, number_key
from database.connection import tuple_cursor

FORMAT = "nebcc-controls/1"
EXPORT_DIR = Path(__file__).resolve().parent.parent / "data" / "exports"


def _iso(v):
    return v.isoformat() if v is not None else None


def export_records(conn, state: str | None = None, document_id: str | None = None,
                   chapter: int | None = None) -> list[dict]:  # fmt: skip
    """Controls as dicts, in section order. A control matches if any of its sources matches the filters."""
    with tuple_cursor(conn) as cur:
        cur.execute(
            """SELECT id, statement, applicability, evidence_quote, review_state, reviewer, reviewed_at,
                      model_name, prompt_version, review_note, created_at
               FROM control WHERE %(s)s IS NULL OR review_state = %(s)s""",
            {"s": state},
        )
        controls = {
            r[0]: {
                "id": r[0], "statement": r[1], "applicability": r[2], "evidence_quote": r[3],
                "review_state": r[4], "reviewer": r[5], "reviewed_at": _iso(r[6]), "model_name": r[7],
                "prompt_version": r[8], "review_note": r[9], "created_at": _iso(r[10]),
                "sources": [], "exceptions": [],
            }  # fmt: skip
            for r in cur.fetchall()
        }
        ids = list(controls)
        cur.execute(
            "SELECT control_id, document_id, section_number, section_sha256 FROM control_source "
            "WHERE control_id = ANY(%s)",
            (ids,),
        )
        for cid, doc, num, sha in cur.fetchall():
            controls[cid]["sources"].append({"document_id": doc, "section_number": num, "section_sha256": sha})
        cur.execute(
            "SELECT control_id, document_id, section_number, target_control_id, quote, note "
            "FROM control_exception WHERE control_id = ANY(%s) ORDER BY id",
            (ids,),
        )
        for cid, doc, num, target, quote, note in cur.fetchall():
            controls[cid]["exceptions"].append(
                {"document_id": doc, "section_number": num, "target_control_id": target, "quote": quote, "note": note}
            )

    def matches(c):
        return any(
            (document_id is None or s["document_id"] == document_id)
            and (chapter is None or chapter_of(s["section_number"]) == chapter)
            for s in c["sources"]
        )

    unfiltered = document_id is None and chapter is None
    out = [c for c in controls.values() if unfiltered or matches(c)]
    out.sort(key=_sort_key)
    return out


def _sort_key(c: dict) -> tuple:
    src = c["sources"][0] if c["sources"] else {"document_id": "", "section_number": ""}
    return (src["document_id"], number_key(src["section_number"]), c["id"])


def write_export(records: list[dict], path: Path | None) -> Path | None:
    """Write a header line and one line per control. path None means stdout; returns the file written."""
    header = {"format": FORMAT, "exported_at": datetime.now().astimezone().isoformat(), "controls": len(records)}
    lines = [json.dumps(header)] + [json.dumps(r, ensure_ascii=False) for r in records]
    if path is None:
        print("\n".join(lines))
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def default_path() -> Path:
    return EXPORT_DIR / f"controls-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
