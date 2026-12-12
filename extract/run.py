"""
Extraction runs (docs/extraction.md, pipeline): select sections, assemble
context, propose, validate, store. Runs are keyed by (section hash, model,
prompt version) so a repeat does no new work.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


from .context import ContextBuilder
from .prompt import INSTRUCTIONS, PROMPT_VERSION, SCHEMA, render
from .validate import validate
from database.connection import tuple_cursor


@dataclass
class RunStats:
    sections: int = 0
    skipped: int = 0  # already run for this hash, model and prompt
    proposed: int = 0
    rejected: int = 0
    empty: int = 0  # sections where the model found no requirement
    errors: list[str] = field(default_factory=list)


def pending(conn, ctx: ContextBuilder, model_name: str, chapter: int | None, limit: int | None = None) -> list[str]:
    """Section keys not yet run at their current hash for this model and prompt version."""
    with tuple_cursor(conn) as cur:
        cur.execute(
            "SELECT section_sha256 FROM extraction_run WHERE model_name = %s AND prompt_version = %s",
            (model_name, PROMPT_VERSION),
        )
        done = {r[0] for r in cur.fetchall()}
    keys = [k for k in ctx.keys(chapter) if ctx.rows[k][3] not in done]
    return keys[:limit] if limit else keys


def store(conn, ctx: ContextBuilder, key: str, response: dict, model_name: str) -> tuple[int, int, bool]:
    """Validate one answer and store it. Returns (proposed, rejected, empty)."""
    v = validate(response, key, ctx)
    sha = ctx.rows[key][3]
    with conn, tuple_cursor(conn) as cur:
        cur.execute(
            """INSERT INTO extraction_run (document_id, section_number, section_sha256, model_name, prompt_version,
                   proposed, rejected, no_controls_reason, rejections)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (section_sha256, model_name, prompt_version) DO NOTHING RETURNING id""",
            (ctx.document_id, key, sha, model_name, PROMPT_VERSION, len(v.valid), len(v.rejected),
             v.no_controls_reason, json.dumps(v.rejected)),
        )  # fmt: skip
        if cur.fetchone() is None:  # stored by an earlier run
            return 0, 0, False
        _insert_controls(cur, ctx.document_id, key, sha, v.valid, model_name, PROMPT_VERSION)
    return len(v.valid), len(v.rejected), v.no_controls_reason is not None


def _insert_controls(cur, document_id: str, key: str, sha: str, controls, model_name: str, prompt_version: str):
    for c in controls:
        cur.execute(
            """INSERT INTO control (statement, applicability, evidence_quote, model_name, prompt_version)
               VALUES (%s, %s, %s, %s, %s) RETURNING id""",
            (c.statement, json.dumps(c.applicability), c.evidence_quote, model_name, prompt_version),
        )
        control_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO control_source (control_id, document_id, section_number, section_sha256) "
            "VALUES (%s, %s, %s, %s)",
            (control_id, document_id, key, sha),
        )
        for ex in c.exceptions:
            cur.execute(
                "INSERT INTO control_exception (control_id, document_id, section_number, quote, note) "
                "VALUES (%s, %s, %s, %s, %s)",
                (control_id, document_id, ex.section_key, ex.quote, ex.note),
            )


def revalidate(conn, source: str, model_name: str | None = None) -> tuple[int, int, int]:
    """Validate the stored rejected answers again, with today's validator, for sections whose text is unchanged.

    The answers that now pass are stored as proposed, under the run's own model and prompt version; the run keeps
    the rest. No model is called. Returns (runs checked, controls recovered, still rejected).
    """
    ctx = ContextBuilder.from_label(conn, source)
    with tuple_cursor(conn) as cur:
        cur.execute(
            """SELECT id, section_number, section_sha256, model_name, prompt_version, rejections FROM extraction_run
               WHERE document_id = %s AND rejected > 0 AND (%s::text IS NULL OR model_name = %s) ORDER BY id""",
            (ctx.document_id, model_name, model_name),
        )
        runs = [r for r in cur.fetchall() if r[1] in ctx.rows and ctx.rows[r[1]][3] == r[2]]
    checked = recovered = still = 0
    for run_id, key, sha, model, prompt_version, rejections in runs:
        records = [r.get("record") for r in rejections or [] if isinstance(r, dict)]
        v = validate({"controls": records}, key, ctx)
        checked += 1
        recovered, still = recovered + len(v.valid), still + len(v.rejected)
        if not v.valid:
            continue
        with conn, tuple_cursor(conn) as cur:
            _insert_controls(cur, ctx.document_id, key, sha, v.valid, model, prompt_version)
            cur.execute(
                "UPDATE extraction_run SET proposed = proposed + %s, rejected = %s, rejections = %s WHERE id = %s",
                (len(v.valid), len(v.rejected), json.dumps(v.rejected), run_id),
            )
    return checked, recovered, still


def run_model(conn, model, source: str, chapter: int | None, limit: int | None = None, progress=None):
    """source: a document id, or "snapshot:N" for the state and town amended sections of a snapshot."""
    ctx = ContextBuilder.from_label(conn, source)
    stats = RunStats()
    keys = pending(conn, ctx, model.name, chapter, limit)
    stats.skipped = len(ctx.keys(chapter)) - len(keys)
    conn.commit()  # end the read transaction: no transaction stays open while a model call runs
    for i, key in enumerate(keys, 1):
        prompt = render(ctx.build(key))  # a database error here stops the run instead of failing every key
        try:
            response = model.propose(INSTRUCTIONS, prompt, SCHEMA)
        except Exception as e:  # one failed model call should not stop the run; it is retried next time
            stats.errors.append(f"{key}: {e}")
            continue
        p, r, empty = store(conn, ctx, key, response, model.name)
        stats.sections += 1
        stats.proposed, stats.rejected, stats.empty = stats.proposed + p, stats.rejected + r, stats.empty + empty
        if progress:
            progress(i, len(keys), key, p, r)
    return stats


# ------------------------------------------------------------------ file round trip


def prepare(conn, source: str, chapter: int | None, model_name: str, out: Path, limit: int | None = None) -> int:
    """Write tasks.jsonl, instructions.md and schema.json for the sections still pending."""
    ctx = ContextBuilder.from_label(conn, source)
    keys = pending(conn, ctx, model_name, chapter, limit)
    out.mkdir(parents=True, exist_ok=True)
    (out / "instructions.md").write_text(INSTRUCTIONS)
    (out / "schema.json").write_text(json.dumps(SCHEMA, indent=2))
    with open(out / "tasks.jsonl", "w") as f:
        for key in keys:
            task = {"task_id": f"{ctx.label}|{key}|{ctx.rows[key][3]}", "prompt": render(ctx.build(key))}
            f.write(json.dumps(task) + "\n")
    return len(keys)


def import_answers(conn, path: Path, model_name: str) -> RunStats:
    """Import answers.jsonl lines {"task_id": ..., "response": {...}} produced from prepare's tasks."""
    stats = RunStats()
    builders: dict[str, ContextBuilder] = {}
    for n, line in enumerate(open(path), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            source, key, sha = rec["task_id"].split("|", 2)
        except (ValueError, KeyError) as e:
            stats.errors.append(f"line {n}: {e}")
            continue
        if source not in builders:
            builders[source] = ContextBuilder.from_label(conn, source)
        ctx = builders[source]
        if key not in ctx.rows or ctx.rows[key][3] != sha:
            stats.errors.append(f"line {n}: {key} changed since the task was written; prepare again")
            continue
        p, r, empty = store(conn, ctx, key, rec.get("response"), model_name)
        stats.sections += 1
        stats.proposed, stats.rejected, stats.empty = stats.proposed + p, stats.rejected + r, stats.empty + empty
    return stats
