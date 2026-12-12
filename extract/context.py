"""
Assemble what the model sees for one section (docs/extraction.md, pipeline step 2):
the section, its parent headings, the sections it cross-references and the
defined terms it uses.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


from corpus.snapshot_builder import chapter_of, number_key
from database.connection import tuple_cursor

MAX_REFERENCES = 8
MAX_REFERENCE_CHARS = 1500
MAX_DEFINITIONS = 12
MAX_DEFINITION_CHARS = 600


@dataclass
class Context:
    document_id: str
    number: str
    title: str | None
    text: str
    sha256: str
    parents: list[tuple[str, str]] = field(default_factory=list)
    references: list[tuple[str, str, str]] = field(default_factory=list)
    definitions: list[tuple[str, str]] = field(default_factory=list)


class ContextBuilder:
    """Loads one document's live sections once and builds contexts from memory.

    With for_snapshot, the rows are a snapshot's effective sections (state and
    town amendments applied, deleted sections gone) and keys() lists only the
    amended ones, so extraction covers text the base document does not hold.
    """

    def __init__(self, conn, document_id: str):
        self.document_id = document_id
        self.snapshot_id: int | None = None
        self.amended: set[str] | None = None  # set for a snapshot: the keys keys() is limited to
        with tuple_cursor(conn) as cur:
            cur.execute(
                """SELECT number, title, text, sha256, parent_number, cross_references
                   FROM section WHERE document_id = %s AND expired_at IS NULL""",
                (document_id,),
            )
            self.rows = {r[0]: r for r in cur.fetchall()}
        self._index_definitions()

    @classmethod
    def for_snapshot(cls, conn, snapshot_id: int) -> ContextBuilder:
        from corpus.ingest import cross_references, parent_of

        with tuple_cursor(conn) as cur:
            cur.execute("SELECT document_id FROM snapshot WHERE id = %s", (snapshot_id,))
            row = cur.fetchone()
            if row is None:
                raise ValueError(f"no snapshot {snapshot_id}")
            b = cls(conn, row[0])
            cur.execute(
                """SELECT ss.number, ss.origin, st.title, st.text, ss.section_sha256
                   FROM snapshot_section ss LEFT JOIN section_text st ON st.sha256 = ss.section_sha256
                   WHERE ss.snapshot_id = %s""",
                (snapshot_id,),
            )
            effective = cur.fetchall()
        numbers = {n for n, *_ in effective}
        b.rows = {k: r for k, r in b.rows.items() if k in numbers}  # deleted sections are gone
        b.amended = set()
        for number, origin, title, text, sha in effective:
            if origin == "base" or text is None:
                continue
            old = b.rows.get(number)
            parent = old[4] if old else (None if ":" in number else parent_of(number, numbers))
            b.rows[number] = (number, title, text, sha, parent, cross_references(text, number))
            b.amended.add(number)
        b.snapshot_id = snapshot_id
        b._index_definitions()
        return b

    @property
    def label(self) -> str:
        """What the sections come from: "snapshot:7" or a document id. Task ids start with it."""
        return f"snapshot:{self.snapshot_id}" if self.snapshot_id is not None else self.document_id

    @classmethod
    def from_label(cls, conn, label: str) -> ContextBuilder:
        if label.startswith("snapshot:"):
            return cls.for_snapshot(conn, int(label.split(":", 1)[1]))
        return cls(conn, label)

    def _index_definitions(self) -> None:
        self.definitions = {k.split(":", 1)[1]: r[2] for k, r in self.rows.items() if ":" in k and chapter_of(k) == 2}
        self._term_res = [
            (term, re.compile(rf"\b{re.escape(term)}\b", re.I))
            for term in sorted(self.definitions, key=len, reverse=True)
            if len(term) > 3
        ]

    def keys(self, chapter: int | None = None) -> list[str]:
        pool = self.rows if self.amended is None else self.amended
        keys = [k for k in pool if chapter is None or chapter_of(k) == chapter]
        return sorted(keys, key=number_key)

    def has(self, number: str) -> str | None:
        """The key a cited section number resolves to, or None."""
        number = re.sub(r"^(Section|Sections)\s+", "", number.strip())
        for cand in (number, f"Table {number}", re.sub(r"^Table\s+", "", number)):
            if cand in self.rows:
                return cand
        return None

    def text_of(self, key: str) -> str:
        return self.rows[key][2]

    def lineage_text(self, key: str) -> str:
        """The section's title and text with its parents' titles and text: what names its occupancies and types."""
        parts, seen = [], 0
        while key and key in self.rows and seen < 8:
            number, title, text, _sha, parent, _x = self.rows[key]
            parts.append(f"{title or ''}\n{text or ''}")
            if not parent and number.startswith("Table "):  # a table belongs to the section it is numbered after
                parent = re.sub(r"\(.*$", "", number.removeprefix("Table ")).strip()
            key, seen = parent, seen + 1
        return "\n".join(parts)

    def build(self, key: str) -> Context:
        number, title, text, sha, parent, xrefs = self.rows[key]
        ctx = Context(self.document_id, number, title, text, sha)
        while parent and parent in self.rows and len(ctx.parents) < 6:
            ctx.parents.insert(0, (parent, self.rows[parent][1] or ""))
            parent = self.rows[parent][4]
        for ref in (xrefs or [])[:MAX_REFERENCES]:
            k = self.has(ref)
            if k and k != key:
                r = self.rows[k]
                ctx.references.append((k, r[1] or "", r[2][:MAX_REFERENCE_CHARS]))
        own_term = key.split(":", 1)[1] if ":" in key else None
        for term, rx in self._term_res:
            if len(ctx.definitions) >= MAX_DEFINITIONS:
                break
            if term != own_term and rx.search(text):
                ctx.definitions.append((term, self.definitions[term][:MAX_DEFINITION_CHARS]))
        return ctx
