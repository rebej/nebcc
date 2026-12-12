"""
Command line for code search.

    python -m search.cli ask --at "Bedford, NH" "deck ledger"         # the effective code there today
    python -m search.cli ask --document IRC-2021 "deck ledger"        # one unamended edition
    python -m search.cli eval                                         # the retrieval gold set
"""

from __future__ import annotations

import json
import sys
import textwrap
from dataclasses import asdict
from pathlib import Path

import click

from utils.cli import SNAPSHOT

ROOT = Path(__file__).resolve().parent.parent
MODEL_CACHE = ROOT / ".cache" / "fastembed"


@click.group()
def cli():
    """Code search scoped to a snapshot or an edition."""


def _excerpt(hit, limit: int = 700) -> str:
    if len(hit.text) <= limit:
        return hit.text
    chunk = hit.matched_chunk
    label_end = chunk.find(f"{hit.heading}.") + len(hit.heading) + 1 if hit.heading else 0
    body = chunk[label_end:].strip() if label_end > 0 else chunk
    return body[:limit] + " …"


@cli.command()
@click.argument("query", nargs=-1, required=True)
@click.option("--at", "target", help="Address, town or jurisdiction id: search the effective code there.")
@click.option("--code", "code_type", type=click.Choice(["residential", "building", "zoning"]), default="residential",
              show_default=True, help="Which code, with --at.")  # fmt: skip
@click.option("--date", "as_of", type=click.DateTime(["%Y-%m-%d"]), help="Permit date, with --at (default today).")
@click.option("--snapshot", "snapshot_id", type=SNAPSHOT, help="Search one snapshot, by id or label.")
@click.option("--document", "documents", multiple=True, help="Search unamended edition(s), e.g. IRC-2021.")
@click.option("-k", "--top", default=5, show_default=True)
@click.option("--full", is_flag=True, help="Print whole section text instead of the matching excerpt.")
@click.option("--json", "as_json", is_flag=True, help="Emit JSON (for piping into a model or script).")
@click.option("--no-rerank", is_flag=True, help="Skip the cross-encoder (faster, less accurate).")
def ask(query, target, code_type, as_of, snapshot_id, documents, top, full, as_json, no_rerank):
    """Search the effective code at a place (--at), a snapshot, or an edition, and print cited sections."""
    from datetime import date

    from corpus.snapshot_builder import NoSnapshot, snapshot_for
    from database.connection import connect

    from .engine import Scope, search

    if sum(map(bool, (target, snapshot_id, documents))) != 1:
        raise click.UsageError("give exactly one of --at, --snapshot or --document")
    conn = connect()
    query = " ".join(query)
    label, warnings = None, []
    if target:
        try:
            snap = snapshot_for(conn, target, code_type, as_of.date() if as_of else date.today())
        except NoSnapshot as e:
            raise click.ClickException(f"{e.outcome}: {e}")
        except ValueError as e:
            raise click.ClickException(str(e))
        scope, label, warnings = Scope(snapshot_id=snap.id), f"snapshot {snap.id} {snap.label}", snap.warnings
    elif snapshot_id:
        scope = Scope(snapshot_id=snapshot_id)
    else:
        scope = Scope(documents=tuple(documents))
    hits = search(conn, _engine_embedder(), scope, query, k=top, reranker=None if no_rerank else _engine_reranker())
    if as_json:
        out = {"query": query, "scope": label or scope.label, "snapshot_id": scope.snapshot_id,
               "warnings": warnings, "results": [asdict(h) for h in hits]}  # fmt: skip
        json.dump(out, sys.stdout, indent=2)
        click.echo()
        return
    click.secho(f"searching {label or scope.label}", dim=True)
    for w in warnings:
        click.secho(textwrap.fill(w, 100, initial_indent="warning: ", subsequent_indent="         "), fg="yellow")
    click.echo()
    if not hits:
        click.echo("no results")
    for i, h in enumerate(hits, 1):
        origin = "" if h.origin == "base" else f"  [{h.origin} amendment]"
        click.secho(f"[{i}] {h.document_id} {h.number}  {h.title or ''}{origin}", bold=True)
        click.echo(f"    {h.heading or ''} | sha256 {h.sha256[:12]}")
        body = h.text if full else _excerpt(h)
        click.echo(textwrap.indent(textwrap.fill(body, 100), "    "))
        click.echo()


@cli.command("eval")
@click.option(
    "--gold", "gold_path", type=click.Path(exists=True, dir_okay=False), help="Gold file (default tests/gold)."
)
@click.option("--snapshot", type=SNAPSHOT, help="Only questions for this snapshot (id or label).")
@click.option("--misses", is_flag=True, help="Print every question whose answer is not in the top five.")
@click.option("--no-rerank", is_flag=True, help="Fusion only, without the cross-encoder (for comparison).")
@click.option("--no-glossary", is_flag=True, help="Do not add code terms for everyday words (for comparison).")
def eval_cmd(gold_path, snapshot, misses, no_rerank, no_glossary):
    """Run the retrieval gold set against Postgres search (exit 1 below the accepted 82%, or on any leak)."""
    from pathlib import Path

    from database.connection import connect

    from . import gold

    conn = connect()
    questions = gold.load(Path(gold_path) if gold_path else gold.GOLD)
    if snapshot is not None:
        ids = gold.resolve(conn, questions)
        questions = [q for q in questions if ids[str(q["snapshot"])] == snapshot]
    results = gold.run(
        conn, _engine_embedder(), questions, reranker=None if no_rerank else _engine_reranker(),
        glossary=not no_glossary,
    )  # fmt: skip
    for r in results:
        if r.out_of_scope:
            click.echo(f"  LEAK {r.id}: {', '.join(r.out_of_scope)} not in snapshot {r.snapshot_id} {r.snapshot}")
        elif misses and r.rank is None and not r.no_answer:
            click.echo(f"  miss {r.id} ({r.snapshot}): expected {', '.join(r.expect)}; got {', '.join(r.got)}")
    s = gold.summary(results)
    click.echo(
        f"top-5 {s['top5']}/{s['questions']} ({s['rate']:.0%}), top-1 {s['top1']}/{s['questions']}, "
        f"out-of-snapshot results: {s['leaks']}  -> {'PASS' if s['pass'] else 'FAIL'} "
        f"(target {gold.TARGET:.0%}, 0 leaks)"
    )
    raise SystemExit(0 if s["pass"] else 1)


@cli.command("glossary-check")
def glossary_check():
    """List glossary code terms that occur in no live section (search/glossary.toml)."""
    from database.connection import connect

    from .glossary import code_terms

    conn = connect()
    missing = []
    with conn.cursor() as cur:
        for term in code_terms():
            cur.execute(
                "SELECT 1 FROM section WHERE expired_at IS NULL AND (text ILIKE %s OR title ILIKE %s) LIMIT 1",
                (f"%{term}%", f"%{term}%"),
            )
            if cur.fetchone() is None:
                missing.append(term)
    click.echo(f"{len(code_terms()) - len(missing)} of {len(code_terms())} code terms found in the code text")
    for term in missing:
        click.echo(f"  not found: {term}")
    raise SystemExit(1 if missing else 0)


def _engine_embedder():
    from .engine import BgeEmbedder

    return BgeEmbedder(cache_dir=str(MODEL_CACHE))


def _engine_reranker():
    from .engine import CrossEncoderReranker

    return CrossEncoderReranker(cache_dir=str(MODEL_CACHE))


if __name__ == "__main__":
    cli()
