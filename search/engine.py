"""
Hybrid code search in Postgres, scoped to one snapshot or to documents.

Each section text is split into overlapping chunks labelled with code, number,
title and heading. Chunks and their embeddings are keyed by hash, so a text
shared by two editions or many snapshots is indexed once.

A query runs two rankings over the chunks in scope - Postgres full-text search
and exact vector distance (pgvector) - merges them with reciprocal rank fusion,
and lifts any section whose number is named in the query. The scope is a join
on (section number, section hash): a result outside the snapshot cannot be
produced, not merely filtered out.

Sections are indexed on first use, so a new snapshot is searchable straight away.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Iterable, Protocol, Sequence

import numpy as np
import psycopg2.extras
from database.connection import tuple_cursor

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"
CHUNK_CHARS = 1200
CHUNK_OVERLAP = 200
DEFAULT_RERANKER = "jinaai/jina-reranker-v2-base-multilingual"
RRF_K = 60
POOL = 100
FTS_WEIGHT = 0.3  # full text is the weaker ranking on plain-language questions (see search/README.md)
RERANK_POOL = 30  # candidates the cross-encoder re-orders
RERANK_CHARS = 1500
LABEL_VERSION = 2  # 2: parent titles in the label. Bump when the label changes; chunks are rebuilt.
MAX_PARENTS = 4
SECTION_NUMBER_RE = re.compile(r"\b([A-Z]{0,2}\d{3,4}(?:\.\d+)+)\b")
TERM_RE = re.compile(r"[A-Za-z0-9]+")


class Embedder(Protocol):
    name: str
    dim: int

    def embed_passages(self, texts: Sequence[str]) -> Iterable[np.ndarray]: ...

    def embed_query(self, text: str) -> np.ndarray: ...


class BgeEmbedder:
    """BGE via fastembed (ONNX on CPU). The model downloads once into cache_dir."""

    def __init__(self, model: str = DEFAULT_MODEL, cache_dir: str | None = None):
        from fastembed import TextEmbedding

        self.name = model
        self.model = TextEmbedding(model, cache_dir=cache_dir)
        self.dim = len(next(iter(self.model.query_embed("probe"))))

    def embed_passages(self, texts):
        return self.model.passage_embed(list(texts), batch_size=64)

    def embed_query(self, text):
        return next(iter(self.model.query_embed(text)))


class Reranker(Protocol):
    name: str

    def scores(self, query: str, texts: Sequence[str]) -> list[float]: ...


class CrossEncoderReranker:
    """A cross-encoder via fastembed (ONNX on CPU): reads query and passage together."""

    def __init__(self, model: str = DEFAULT_RERANKER, cache_dir: str | None = None):
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        self.name = model
        self.model = TextCrossEncoder(model, cache_dir=cache_dir)

    def scores(self, query, texts):
        return [float(x) for x in self.model.rerank(query, list(texts))]


@dataclass(frozen=True)
class Scope:
    """What a search may return: one snapshot, or the live sections of some documents."""

    snapshot_id: int | None = None
    documents: tuple[str, ...] = ()

    def __post_init__(self):
        if (self.snapshot_id is None) == (not self.documents):
            raise ValueError("a scope is one snapshot or one or more documents")

    def sql(self) -> tuple[str, tuple]:
        """A query yielding (document_id, number, sha, origin) for every section in scope."""
        if self.snapshot_id is not None:
            return (
                "SELECT sn.document_id, ss.number, ss.section_sha256 AS sha, ss.origin FROM snapshot_section ss "
                "JOIN snapshot sn ON sn.id = ss.snapshot_id WHERE ss.snapshot_id = %s",
                (self.snapshot_id,),
            )
        return (
            "SELECT document_id, number, sha256 AS sha, 'base' AS origin FROM section "
            "WHERE document_id = ANY(%s) AND expired_at IS NULL",
            (list(self.documents),),
        )

    @property
    def label(self) -> str:
        return f"snapshot {self.snapshot_id}" if self.snapshot_id is not None else ", ".join(self.documents)


@dataclass
class Hit:
    document_id: str
    number: str
    title: str | None
    heading: str | None
    sha256: str
    origin: str
    text: str
    score: float
    matched_chunk: str
    page_start: int | None = None
    page_end: int | None = None


@dataclass
class IndexStats:
    sections: int = 0  # section texts newly chunked
    chunks: int = 0
    embedded: int = 0  # new embeddings computed
    reused: int = 0  # chunk contents that already had an embedding


def chunk_text(text: str, size: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Split text into overlapping pieces, breaking at whitespace."""
    if len(text) <= size:
        return [text]
    chunks, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            space = text.rfind(" ", start + size // 2, end)
            end = space if space > 0 else end
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def code_of(document_id: str) -> str:
    """'IRC-2021' -> 'IRC'; a town ordinance 'NH-BEDFORD-ZONING' -> 'Bedford zoning §'."""
    parts = document_id.split("-")
    if len(parts) == 3 and len(parts[0]) == 2 and not parts[2].isdigit():
        return f"{parts[1].title()} {parts[2].lower()} §"
    return parts[0]


def parent_titles(number: str, titles: dict[str, str | None]) -> list[str]:
    """Titles of the enclosing sections, outermost first (R311.7.5.1 -> Stairways, Treads and risers)."""
    from corpus.ingest import parent_of

    numbers, out, current = set(titles), [], number
    while (current := parent_of(current, numbers)) is not None and len(out) < MAX_PARENTS:
        if titles.get(current):
            out.append(titles[current])
    return out[::-1]


def chunk_contents(
    document_id: str,
    number: str,
    title: str | None,
    heading: str | None,
    text: str,
    parents: Sequence[str] = (),
) -> list[str]:
    """The label goes into every chunk so titles, parents, numbers and headings are searchable.

    A short subsection ("Risers. The riser height shall be ...") often means
    little without its parents ("Stairways > Treads and risers"), so they lead.
    """
    path = " > ".join([*parents, title or ""])
    label = f"{code_of(document_id)} {number} {path}. {heading or ''}.".replace(" .", ".")
    return [f"{label} {piece}".strip() for piece in (chunk_text(text) if text else [""])]


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _scope_texts(cur, scope: Scope, only_missing: bool = False, numbers: list[str] | None = None):
    """(document, number, sha, origin, title, heading, text, pages) for sections in scope."""
    sql, params = scope.sql()
    missing = (
        "AND NOT EXISTS (SELECT 1 FROM search_chunk c WHERE c.text_sha256 = sc.sha AND c.number = sc.number "
        f"AND c.label_version = {LABEL_VERSION})"
        if only_missing
        else ""
    )
    if numbers is not None:
        missing += " AND sc.number = ANY(%s)"
        params = params + (numbers,)
    cur.execute(
        f"""WITH sc AS ({sql})
            SELECT sc.document_id, sc.number, sc.sha, sc.origin,
                   coalesce(t.title, s.title, b.title), b.heading, coalesce(t.text, s.text),
                   s.page_start, s.page_end
            FROM sc
            LEFT JOIN section_text t ON t.sha256 = sc.sha
            LEFT JOIN section s ON s.document_id = sc.document_id AND s.number = sc.number AND s.sha256 = sc.sha
            LEFT JOIN LATERAL (SELECT title, heading FROM section x WHERE x.document_id = sc.document_id
                               AND x.number = sc.number ORDER BY x.expired_at IS NULL DESC LIMIT 1) b ON true
            WHERE true {missing}""",
        params,
    )
    return cur.fetchall()


def ensure_indexed(conn, embedder: Embedder, scope: Scope, progress=None) -> IndexStats:
    """Chunk and embed every section in scope that is not indexed yet."""
    stats = IndexStats()
    with tuple_cursor(conn) as cur:
        cur.execute("DELETE FROM search_chunk WHERE label_version <> %s", (LABEL_VERSION,))  # stale labels
        if cur.rowcount:  # their embeddings too: a chunk's content includes its label, so none is reused
            cur.execute(
                "DELETE FROM search_embedding e "
                "WHERE NOT EXISTS (SELECT 1 FROM search_chunk c WHERE c.content_sha256 = e.content_sha256)"
            )
        rows = _scope_texts(cur, scope, only_missing=True)
        if not rows:
            conn.commit()
            return stats
        titles = {r[1]: r[4] for r in _scope_texts(cur, scope)}
        chunks = []  # (text sha, number, ord, content, content sha)
        for doc, number, sha, _origin, title, heading, text, *_ in rows:
            if text is None:
                continue  # no text for this hash: nothing to index
            stats.sections += 1
            parents = parent_titles(number, titles)
            for i, content in enumerate(chunk_contents(doc, number, title, heading, text, parents)):
                chunks.append((sha, number, i, content, _sha(content), LABEL_VERSION))
        contents = {c[4]: c[3] for c in chunks}
        cur.execute(
            "SELECT content_sha256 FROM search_embedding WHERE model = %s AND content_sha256 = ANY(%s)",
            (embedder.name, list(contents)),
        )
        have = {r[0] for r in cur.fetchall()}
        # Commit the stale-chunk cleanup and end the read transaction before embedding, which can load or
        # download the model: no transaction stays open through it. The writes below commit together.
        conn.commit()
        new = [(h, t) for h, t in contents.items() if h not in have]
        stats.chunks, stats.reused = len(chunks), len(contents) - len(new)
        batch = 256
        for start in range(0, len(new), batch):
            part = new[start : start + batch]
            vectors = embedder.embed_passages([t for _, t in part])
            psycopg2.extras.execute_values(
                cur,
                "INSERT INTO search_embedding (content_sha256, model, embedding) VALUES %s ON CONFLICT DO NOTHING",
                [(h, embedder.name, _vec(v)) for (h, _), v in zip(part, vectors)],
                template="(%s, %s, %s::vector)",
            )
            stats.embedded += len(part)
            if progress:
                progress(stats.embedded, len(new))
        psycopg2.extras.execute_values(
            cur,
            "INSERT INTO search_chunk (text_sha256, number, ord, content, content_sha256, label_version) VALUES %s "
            "ON CONFLICT (text_sha256, number, ord, label_version) DO NOTHING",
            chunks,
            page_size=1000,
        )
    conn.commit()
    return stats


def _vec(v) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in np.asarray(v, dtype=np.float32)) + "]"


def _tsquery_terms(query: str) -> str:
    """Free text as an OR of terms, safe for to_tsquery."""
    terms = [t for t in TERM_RE.findall(query) if len(t) > 1]
    return " | ".join(terms)


def search(
    conn,
    embedder: Embedder,
    scope: Scope,
    query: str,
    k: int = 5,
    pool: int = POOL,
    reranker: Reranker | None = None,
    glossary: bool = True,
) -> list[Hit]:
    """Hybrid search within the scope, best first; a reranker re-orders the top candidates.
    With glossary, everyday words in the query also bring in the code's terms (search/glossary.toml)."""
    from .glossary import expand

    asked = query
    query = expand(query) if glossary else query
    ensure_indexed(conn, embedder, scope)
    sql, params = scope.sql()
    scores: dict[tuple[str, str], float] = {}
    best: dict[tuple[str, str], tuple[float, str]] = {}

    def add(rows, weight=1.0):
        seen = set()
        for number, sha, content in rows:
            key = (number, sha)
            if key in seen:  # each section counts once per ranking
                continue
            seen.add(key)
            contrib = weight / (RRF_K + len(seen))
            scores[key] = scores.get(key, 0.0) + contrib
            if contrib > best.get(key, (0.0, ""))[0]:
                best[key] = (contrib, content)
            if len(seen) >= pool:
                break

    with tuple_cursor(conn) as cur:
        terms = _tsquery_terms(query)
        if terms:
            cur.execute(
                f"""WITH sc AS ({sql}), q AS (SELECT to_tsquery('english', %s) AS q)
                    SELECT c.number, c.text_sha256, c.content FROM search_chunk c
                    JOIN sc ON sc.sha = c.text_sha256 AND sc.number = c.number AND c.label_version = %s, q
                    WHERE c.tsv @@ q.q ORDER BY ts_rank_cd(c.tsv, q.q) DESC LIMIT %s""",
                params + (terms, LABEL_VERSION, pool * 4),
            )
            add(cur.fetchall(), FTS_WEIGHT)
        cur.execute(
            f"""WITH sc AS ({sql})
                SELECT c.number, c.text_sha256, c.content FROM search_chunk c
                JOIN sc ON sc.sha = c.text_sha256 AND sc.number = c.number AND c.label_version = %s
                JOIN search_embedding e ON e.content_sha256 = c.content_sha256 AND e.model = %s
                ORDER BY e.embedding <=> %s::vector LIMIT %s""",
            params + (LABEL_VERSION, embedder.name, _vec(embedder.embed_query(query)), pool * 4),
        )
        add(cur.fetchall())

        if reranker is not None and scores:
            cands = sorted(scores, key=scores.get, reverse=True)[:RERANK_POOL]
            rr = reranker.scores(query, [best[c][1][:RERANK_CHARS] for c in cands])
            # Reranked candidates come first, in the cross-encoder's order; the rest keep fused order below them.
            scores = {c: 10.0 + r for c, r in zip(cands, _unit(rr))} | {
                c: v for c, v in scores.items() if c not in set(cands)
            }

        named = SECTION_NUMBER_RE.findall(asked)
        if named:
            cur.execute(f"WITH sc AS ({sql}) SELECT number, sha FROM sc WHERE number = ANY(%s)", params + (named,))
            for number, sha in cur.fetchall():  # a section number named in the query goes to the top
                scores[(number, sha)] = scores.get((number, sha), 0.0) + 100.0

        top = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:k]
        if not top:
            return []
        rows = {(r[1], r[2]): r for r in _scope_texts(cur, scope, numbers=[n for (n, _), _ in top])}
    hits = []
    for key, score in top:
        doc, number, sha, origin, title, heading, text, p0, p1 = rows[key]
        hits.append(Hit(doc, number, title, heading, sha, origin, text or "", score,
                        best.get(key, (0, (text or "")[:CHUNK_CHARS]))[1], p0, p1))  # fmt: skip
    return hits


def _unit(xs: list[float]) -> list[float]:
    """Map scores to [0, 1], keeping order."""
    lo, hi = min(xs), max(xs)
    return [(x - lo) / (hi - lo) if hi > lo else 1.0 for x in xs]


def get_section(conn, scope: Scope, number: str) -> Hit | None:
    """One section in scope, with its effective text."""
    with tuple_cursor(conn) as cur:
        for doc, num, sha, origin, title, heading, text, p0, p1 in _scope_texts(cur, scope, numbers=[number]):
            return Hit(doc, num, title, heading, sha, origin, text or "", 1.0, "", p0, p1)
    return None
