"""
Load amendment set files (corpus/data/amendments/*.toml) into the database.

A curated set lists its operations. A generated set names a `generator` and the manifest source(s) it reads;
the operations are generated from the user's own downloaded copy and never committed (docs/licensing.md).
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from database.connection import tuple_cursor
from sources.manifest import load_manifest

from ..ingest import store_source
from . import get
from .ops import OP_COLUMNS, AmendmentOp

AMENDMENTS_DIR = Path(__file__).resolve().parent.parent / "data" / "amendments"


class SourceNotDownloaded(Exception):
    """A generated set's source file is not in downloads/; the message says how to get it."""


@dataclass
class LoadResult:
    adoption: str
    ops: int
    warnings: list[str] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)


@dataclass
class SetInput:
    """One file a generated set reads."""

    source_id: str
    name: str
    path: Path
    url: str
    licence: str


def set_inputs(spec: dict) -> list[SetInput]:
    """The files a set reads: `source` is one id or a list; `file` picks one file of a single source, or
    a list of them, in that order.

    A source listed in a list contributes all its files, in manifest order.
    """
    manifest = {s.id: s for s in load_manifest()}
    ids = spec["source"] if isinstance(spec["source"], list) else [spec["source"]]
    out = []
    for sid in ids:
        src = manifest[sid]
        if isinstance(spec["source"], list):
            files = src.files
        elif isinstance(spec.get("file"), list):
            files = [src.file(name) for name in spec["file"]]
        else:
            files = [src.file(spec.get("file"))]
        for f in files:
            if not src.downloaded(f.name):
                raise SourceNotDownloaded(src.how_to_get())
            out.append(SetInput(sid, f.name, src.path(f.name), f.url or src.page, src.licence))
    return out


def read_set(path: Path) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def generate_set(conn, path: Path, data: dict | None = None):
    """Run a generated set file's generator on the user's copies of its sources, without loading it.

    Returns (Generated, inputs). The base sections are read from the database.
    """
    data = data or read_set(path)
    spec = data["set"]
    generate = get(spec["generator"])
    inputs = set_inputs(spec)
    with tuple_cursor(conn) as cur:
        cur.execute("SELECT document_id FROM adoption WHERE record_key = %s", (spec["adoption"],))
        document_id = cur.fetchone()[0]
        cur.execute(
            "SELECT number, title, text, sha256 FROM section WHERE document_id = %s AND expired_at IS NULL",
            (document_id,),
        )
        base = {n: (t, x, h) for n, t, x, h in cur.fetchall()}
    if not base:
        raise ValueError(f"no live sections for {document_id}; run `just corpus-ingest {document_id}` first")
    first = {s.id: s for s in load_manifest()}[inputs[0].source_id]
    label = spec.get("label", first.id)
    gen = generate([i.path for i in inputs], spec["code"], base, label, data.get("override", []))
    return gen, inputs


def _generated_ops(conn, data: dict, path: Path) -> tuple[list[AmendmentOp], list[str], str, str, list[dict]]:
    """Operations from a generator set: read the source documents the user downloaded."""
    gen, inputs = generate_set(conn, path, data)
    files = []
    for i in inputs:
        digest = store_source(conn, i.path, i.url, i.licence)
        files.append({"digest": digest, "url": i.url, "source": i.source_id, "name": i.name})
    return gen.ops, gen.warnings, files[0]["digest"], files[0]["url"], files


def load_amendment_file(conn, path: Path) -> LoadResult:
    """Make a set file (curated, or generated from a source) the adoption's live operations; unchanged sets
    keep their rows, and replaced operations are expired, not deleted."""
    data = read_set(path)
    spec = data["set"]
    adoption_key = spec["adoption"]
    warnings: list[str] = []
    digest, source_url, files = None, spec.get("source_url"), []
    if spec.get("generator"):
        ops, warnings, digest, source_url, files = _generated_ops(conn, data, path)
        conn.commit()
    else:
        ops = [
            AmendmentOp(
                ord=o["ord"], operation=o["operation"], target_number=o["target"], new_title=o.get("title"),
                new_text=o.get("text"), find_text=o.get("find"), until_text=o.get("until"),
                occurrences=o.get("occurrences"), target_sha256=o.get("target_sha256"), source_ref=o.get("ref"),
                note=o.get("note"), in_force_start=o.get("in_force_start"),
            )  # fmt: skip
            for o in data.get("op", [])
        ]
    caveats = list(spec.get("caveats", [])) + [f"not fully applied: {w}" for w in warnings]
    with conn, tuple_cursor(conn) as cur:
        cur.execute("SELECT id FROM adoption WHERE record_key = %s AND expired_at IS NULL", (adoption_key,))
        row = cur.fetchone()
        if row is None:
            raise ValueError(f"{path.name}: adoption {adoption_key} not found; run `just registry-records`")
        # Operations are never deleted: a changed set expires the live ones, so snapshots built from them
        # can still be replayed (corpus.amend.view).
        cur.execute(
            f"SELECT {', '.join(OP_COLUMNS)} FROM amendment_op WHERE adoption_id = %s AND expired_at IS NULL "
            "ORDER BY ord",
            (row[0],),
        )
        live = [tuple(r) for r in cur.fetchall()]
        if live != [tuple(getattr(op, c) for c in OP_COLUMNS) for op in ops]:
            cur.execute(
                "UPDATE amendment_op SET expired_at = now() WHERE adoption_id = %s AND expired_at IS NULL", (row[0],)
            )
            insert = (
                f"INSERT INTO amendment_op (adoption_id, {', '.join(OP_COLUMNS)}) "
                f"VALUES (%s{', %s' * len(OP_COLUMNS)})"
            )
            for op in ops:
                cur.execute(insert, (row[0], *(getattr(op, c) for c in OP_COLUMNS)))
        cur.execute(
            """INSERT INTO amendment_set (adoption_id, generator, source_digest, source_url, caveats, source_files)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (adoption_id) DO UPDATE SET generator = EXCLUDED.generator,
                   source_digest = EXCLUDED.source_digest, source_url = EXCLUDED.source_url,
                   caveats = EXCLUDED.caveats, source_files = EXCLUDED.source_files, loaded_at = now()""",
            (row[0], spec.get("generator"), digest, source_url, json.dumps(caveats), json.dumps(files)),
        )
    return LoadResult(adoption_key, len(ops), warnings, caveats)


def load_all(conn, directory: Path = AMENDMENTS_DIR) -> list[LoadResult]:
    """Load every set file. A generated set whose source is not downloaded is skipped, with the reason."""
    results = []
    for p in sorted(directory.glob("*.toml")):
        try:
            results.append(load_amendment_file(conn, p))
        except SourceNotDownloaded as e:
            conn.rollback()
            results.append(LoadResult(p.stem, 0, [f"skipped, source not downloaded: {e}"]))
    return results
