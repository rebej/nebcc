"""
Versioned ingest of a parsed code document into Postgres.

Sections are keyed by number within a document. On re-ingest:
- same number, same SHA-256: kept as is
- same number, new SHA-256: the old row is expired and the new one inserted
- number no longer present: expired
- new number: inserted
Nothing is deleted, so snapshots built earlier keep resolving to the exact
section versions they used. The document's Merkle root is recomputed over its
live sections.

Model-code text enters the database only from the user's own downloaded copy
(docs/licensing.md); the database is local.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


from utils.hashing import merkle_root

from controls.review import reopen_for_section

from .content_store import ContentStore
from .pdf_sections import Section
from .snapshot_builder import number_key, section_leaf
from database.connection import tuple_cursor

XREF_RE = re.compile(r"\bSections?\s+((?:[A-Z]{0,2}\d{3,4}(?:\.\d+)+)(?:(?:,\s*|\s+(?:and|or|through)\s+)"
                     r"[A-Z]{0,2}\d{3,4}(?:\.\d+)+)*)")  # fmt: skip
NUM_RE = re.compile(r"[A-Z]{0,2}\d{3,4}(?:\.\d+)+")


@dataclass
class IngestReport:
    document_id: str
    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    expired: list[str] = field(default_factory=list)
    unchanged: int = 0
    merkle_root: str = ""
    controls_reopened: int = 0  # accepted or rejected controls returned to proposed by a changed source

    @property
    def summary(self) -> str:
        return (
            f"{self.document_id}: {len(self.added)} added, {len(self.changed)} changed, "
            f"{len(self.expired)} expired, {self.unchanged} unchanged; root {self.merkle_root[:16]}"
        ) + (f"; {self.controls_reopened} controls returned to proposed" if self.controls_reopened else "")


def section_key(sec: Section) -> str:
    """Number unique within a document: definitions share 'R202', so their term is appended."""
    return f"{sec.number}:{sec.title}" if sec.definition else sec.number


def cross_references(text: str, own: str) -> list[str]:
    refs = []
    for m in XREF_RE.finditer(text):
        for n in NUM_RE.findall(m.group(1)):
            if n != own and n not in refs:
                refs.append(n)
    return refs


def parent_of(number: str, numbers: set[str]) -> str | None:
    parts = number.split(".")
    while len(parts) > 1:
        parts = parts[:-1]
        candidate = ".".join(parts)
        if candidate in numbers:
            return candidate
    return None


def store_source(
    conn, path: Path, origin_url: str | None, licence: str | None, store: ContentStore | None = None
) -> str:
    """Put a source file in the content store and record it; returns its digest."""
    digest = (store or ContentStore()).put(path)
    with tuple_cursor(conn) as cur:
        cur.execute(
            """INSERT INTO source_file (digest, filename, media_type, size_bytes, origin_url, licence_note)
               VALUES (%s, %s, 'application/pdf', %s, %s, %s) ON CONFLICT (digest) DO NOTHING""",
            (digest, path.name, path.stat().st_size, origin_url or None, licence),
        )
    return digest


def ingest_sections(conn, document_id: str, sections: list[Section], source_digest: str | None = None) -> IngestReport:
    """Version one document's sections against what is live. One transaction."""
    report = IngestReport(document_id)
    with conn, tuple_cursor(conn) as cur:
        cur.execute("SELECT 1 FROM document WHERE id = %s", (document_id,))
        if cur.fetchone() is None:
            raise ValueError(f"document {document_id} is not registered; add it to registry/data/records.toml")
        cur.execute(
            "SELECT number, id, sha256 FROM section WHERE document_id = %s AND expired_at IS NULL", (document_id,)
        )
        live = {n: (i, h) for n, i, h in cur.fetchall()}
        parsed = {section_key(s): s for s in sections}
        numbers = {s.number for s in sections}

        for key, sec in sorted(parsed.items(), key=lambda kv: number_key(kv[0])):
            sha = sec.sha256
            old = live.get(key)
            if old and old[1] == sha:
                report.unchanged += 1
                cur.execute(  # heading is not hashed: keep it current without a new version
                    "UPDATE section SET heading = %s WHERE id = %s AND heading IS DISTINCT FROM %s",
                    (sec.heading or None, old[0], sec.heading or None),
                )
                continue
            if old:
                cur.execute("UPDATE section SET expired_at = now() WHERE id = %s", (old[0],))
                report.changed.append(key)
                report.controls_reopened += reopen_for_section(cur, document_id, key, old[1])
            else:
                report.added.append(key)
            cur.execute(
                """INSERT INTO section (document_id, number, parent_number, title, text, sha256, cross_references,
                       page_start, page_end, heading)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (document_id, key, None if sec.definition else parent_of(sec.number, numbers), sec.title, sec.text,
                 sha, cross_references(sec.text, sec.number), sec.page_start, sec.page_end, sec.heading or None),
            )  # fmt: skip
        for key in sorted(set(live) - set(parsed), key=number_key):
            cur.execute("UPDATE section SET expired_at = now() WHERE id = %s", (live[key][0],))
            report.expired.append(key)
            report.controls_reopened += reopen_for_section(cur, document_id, key, live[key][1])

        cur.execute("SELECT number, sha256 FROM section WHERE document_id = %s AND expired_at IS NULL", (document_id,))
        rows = sorted(cur.fetchall(), key=lambda r: number_key(r[0]))
        report.merkle_root = merkle_root(section_leaf(n, h) for n, h in rows)
        cur.execute(
            "UPDATE document SET merkle_root = %s, source_file_digest = COALESCE(%s, source_file_digest) WHERE id = %s",
            (report.merkle_root, source_digest, document_id),
        )
    return report


def ingest_pdf(conn, path: Path, document_id: str, code: str, origin_url: str | None, licence: str | None):
    from .pdf_sections import parse_pdf

    digest = store_source(conn, path, origin_url, licence)
    conn.commit()
    sections = parse_pdf(path, code=code, document_id=document_id)
    return ingest_sections(conn, document_id, sections, digest)


def ingest_ordinance(conn, src) -> IngestReport:
    """A town ordinance (manifest kind "ordinance"): its text by the source's reader, then its table attachments."""
    from .ecode_tables import parse_attachment

    digest = store_source(conn, src.path(), src.url, src.licence)
    if src.reader == "montpelier-udr":
        from .udr_sections import parse_udr

        sections = parse_udr(src.path(), src.code, src.id)
    elif src.reader == "municode-docx":
        from .municode_docx import parse_docx

        sections = parse_docx(src.path(), src.code, src.id)
    else:
        from .ecode_sections import parse_ecode

        sections = parse_ecode(src.path(), src.chapter, src.code, src.id, definitions=src.definitions or None)
    for name in src.tables:
        f = src.file(name)
        store_source(conn, src.path(name), f.url or src.url, src.licence)
        sections.append(parse_attachment(src.path(name), src.code, src.id, src.chapter))
    conn.commit()
    return ingest_sections(conn, src.id, sections, digest)
