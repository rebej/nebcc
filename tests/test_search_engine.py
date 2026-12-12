"""Postgres search: scoping by snapshot or document, shared chunks, amended text. Needs the database."""

import uuid

import numpy as np
import pytest

from conftest import connect_or_skip

from search.engine import Scope, chunk_contents, ensure_indexed, get_section, parent_titles, search


class FakeEmbedder:
    name = "fake-test"
    dim = 64

    def _vec(self, text):
        v = np.zeros(self.dim, dtype=np.float32)
        for w in text.lower().split():
            v[hash(w.strip(".,")) % self.dim] += 1
        n = np.linalg.norm(v)
        return v / n if n else v

    def embed_passages(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


@pytest.fixture(scope="module")
def conn():

    c = connect_or_skip("search_chunk")
    yield c
    with c, c.cursor() as cur:  # test data only
        cur.execute("DELETE FROM search_embedding WHERE model = %s", (FakeEmbedder.name,))
    c.close()


def _sec(number, title, text, doc):
    from corpus.pdf_sections import Section

    s = Section("IRC", number, title, "SECTION R507 EXTERIOR DECKS", "", 1, 1, [text])
    s.document_id = doc
    return s


@pytest.fixture
def two_documents(conn):
    from corpus.ingest import ingest_sections

    ids = [f"TEST-{uuid.uuid4().hex[:8]}" for _ in range(2)]
    with conn, conn.cursor() as cur:
        for d in ids:
            cur.execute("INSERT INTO document (id, publisher, title, edition, code_type) "
                        "VALUES (%s, 'test', 'test', '1', 'residential')", (d,))  # fmt: skip
    a, b = ids
    shared = "Sample guard text shared by both test documents."
    ingest_sections(conn, a, [_sec("R507.9", "Ledger", "Ledgers shall be fastened with zebra bolts.", a),
                              _sec("R312.1.3", "Opening limitations", shared, a)])  # fmt: skip
    ingest_sections(conn, b, [_sec("R507.9", "Ledger", "Ledgers shall be fastened with giraffe screws.", b),
                              _sec("R312.1.3", "Opening limitations", shared, b)])  # fmt: skip
    yield a, b
    with conn, conn.cursor() as cur:
        cur.execute("SELECT sha256 FROM section WHERE document_id = ANY(%s)", (ids,))
        shas = [r["sha256"] for r in cur.fetchall()]
        cur.execute("DELETE FROM search_chunk WHERE text_sha256 = ANY(%s)", (shas,))
        cur.execute("DELETE FROM section WHERE document_id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM document WHERE id = ANY(%s)", (ids,))


def test_scope_must_be_one_snapshot_or_documents():
    with pytest.raises(ValueError):
        Scope()
    with pytest.raises(ValueError):
        Scope(snapshot_id=1, documents=("IRC-2021",))


def test_chunk_label_carries_code_number_title_heading():
    [c] = chunk_contents("IRC-2021", "R507.9", "Ledger", "SECTION R507 EXTERIOR DECKS", "Text.")
    assert c.startswith("IRC R507.9 Ledger. SECTION R507 EXTERIOR DECKS. Text.")


def test_parent_titles_lead_the_label():
    titles = {"R311": "Means of egress", "R311.7": "Stairways", "R311.7.5": "Treads and risers",
              "R311.7.5.1": "Risers", "R311.8": "Ramps"}  # fmt: skip
    assert parent_titles("R311.7.5.1", titles) == ["Means of egress", "Stairways", "Treads and risers"]
    assert parent_titles("R202:DECK", titles) == []
    [c] = chunk_contents(
        "IRC-2021", "R311.7.5.1", "Risers", "SECTION R311", "Text.", ["Stairways", "Treads and risers"]
    )
    assert c.startswith("IRC R311.7.5.1 Stairways > Treads and risers > Risers. SECTION R311. Text.")


def test_search_never_leaves_its_scope(conn, two_documents):
    a, b = two_documents
    emb = FakeEmbedder()
    hits = search(conn, emb, Scope(documents=(a,)), "giraffe screws ledger", k=10)
    assert hits and all(h.document_id == a for h in hits)
    assert all("giraffe" not in h.text for h in hits)
    hits_b = search(conn, emb, Scope(documents=(b,)), "giraffe screws ledger")
    assert hits_b[0].number == "R507.9" and "giraffe" in hits_b[0].text


def test_identical_text_is_chunked_and_embedded_once(conn, two_documents):
    a, b = two_documents
    emb = FakeEmbedder()
    first = ensure_indexed(conn, emb, Scope(documents=(a,)))
    second = ensure_indexed(conn, emb, Scope(documents=(b,)))
    assert first.sections == 2
    assert second.sections == 1  # the shared guard section is already indexed
    assert ensure_indexed(conn, emb, Scope(documents=(a, b))).sections == 0


def test_section_number_in_query_goes_first(conn, two_documents):
    a, _ = two_documents
    hits = search(conn, FakeEmbedder(), Scope(documents=(a,)), "what does R312.1.3 say about ledgers")
    assert hits[0].number == "R312.1.3"


def test_snapshot_scope_returns_amended_text(conn):
    """Bedford's residential snapshot carries NH's R313.2, not the model code's."""
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM snapshot WHERE jurisdiction_id = 'NH-BEDFORD' AND code_type = 'residential' "
                    "ORDER BY id LIMIT 1")  # fmt: skip
        row = cur.fetchone()
    if not row:
        pytest.skip("Bedford snapshot not built (just snapshot NH-BEDFORD --code residential)")
    amended = get_section(conn, Scope(snapshot_id=row["id"]), "R313.2")
    base = get_section(conn, Scope(documents=("IRC-2021",)), "R313.2")
    if amended is None or amended.origin == "base":
        pytest.skip("NH amendments not loaded")
    assert amended.origin == "state" and amended.text != base.text and amended.sha256 != base.sha256
    assert get_section(conn, Scope(snapshot_id=row["id"]), "E3902.1") is None  # NH deleted IRC electrical


class WordReranker:
    """Scores a passage by whether it holds one word: enough to check the reorder plumbing."""

    name = "word-test"

    def __init__(self, word):
        self.word = word

    def scores(self, query, texts):
        return [1.0 if self.word in t else 0.0 for t in texts]


def test_reranker_reorders_candidates_but_named_section_stays_first(conn, two_documents):
    a, _ = two_documents
    emb = FakeEmbedder()
    hits = search(conn, emb, Scope(documents=(a,)), "ledger bolts guards", reranker=WordReranker("shared"))
    assert hits[0].number == "R312.1.3"
    hits = search(conn, emb, Scope(documents=(a,)), "R507.9 guards", reranker=WordReranker("shared"))
    assert hits[0].number == "R507.9"  # a number named in the query outranks the reranker
