"""
Run the retrieval gold set: each question against its snapshot, expected section in the top k.

The exit criteria are checked here: at least 82% of answerable questions have an
expected section in the top five (the accepted demo bar; the spec aims for 90%, see
search/README.md), and no result comes from outside its snapshot
(every hit is re-checked against snapshot_section by number and hash).
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .engine import Scope, search

GOLD = Path(__file__).resolve().parent.parent / "tests" / "gold" / "retrieval.toml"
TARGET = 0.82  # accepted for the demo on 2026-12-10; the spec aims for 0.90


@dataclass
class Result:
    id: str
    snapshot: str  # the question's label; snapshot_id is what it resolved to
    snapshot_id: int
    question: str
    expect: list[str]
    got: list[str]
    rank: int | None  # 1-based rank of the first expected section, None if missing
    out_of_scope: list[str] = field(default_factory=list)
    no_answer: bool = False


def load(path: Path = GOLD) -> list[dict]:
    return tomllib.loads(path.read_text(encoding="utf-8"))["question"]


def resolve(conn, questions: list[dict]) -> dict[str, int]:
    """Each snapshot label the questions use, resolved (built if needed) to a snapshot id."""
    from corpus.snapshot_builder import snapshot_id_for

    return {label: snapshot_id_for(conn, label) for label in dict.fromkeys(str(q["snapshot"]) for q in questions)}


def run(conn, embedder, questions: list[dict], k: int = 5, reranker=None, glossary: bool = True) -> list[Result]:
    results = []
    ids = resolve(conn, questions)
    with conn.cursor() as cur:
        for q in questions:
            sid = ids[str(q["snapshot"])]
            hits = search(
                conn, embedder, Scope(snapshot_id=sid), q["question"], k=k, reranker=reranker,
                glossary=glossary,
            )  # fmt: skip
            got = [h.number for h in hits]
            cur.execute(
                "SELECT number, section_sha256 FROM snapshot_section WHERE snapshot_id = %s AND number = ANY(%s)",
                (sid, got),
            )
            inside = {(r["number"], r["section_sha256"]) for r in cur.fetchall()}
            outside = [h.number for h in hits if (h.number, h.sha256) not in inside]
            rank = next((i + 1 for i, n in enumerate(got) if n in q["expect"]), None)
            results.append(Result(q["id"], str(q["snapshot"]), sid, q["question"], q["expect"], got, rank, outside,
                                  q.get("no_answer", False)))  # fmt: skip
    return results


def summary(results: list[Result]) -> dict:
    graded = [r for r in results if not r.no_answer]
    top1 = sum(r.rank == 1 for r in graded)
    top5 = sum(r.rank is not None for r in graded)
    leaks = sum(bool(r.out_of_scope) for r in results)
    rate = top5 / len(graded) if graded else 0.0
    return {"questions": len(graded), "top1": top1, "top5": top5, "rate": rate, "leaks": leaks,
            "pass": rate >= TARGET and leaks == 0}  # fmt: skip
