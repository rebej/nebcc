"""
Control review command line.

    python -m controls.cli list --state proposed --document IBC-2021 --chapter 8
    python -m controls.cli show 12 13
    python -m controls.cli accept 12 13 [--reviewer NAME] [--note TEXT]
    python -m controls.cli reject 14 --note "not a requirement"
    python -m controls.cli edit 12 --statement "..."
    python -m controls.cli add IBC-2021 803.4 --statement "..." --quote "..." --exception 2603.9
    python -m controls.cli snapshot NH-BEDFORD/residential/2025-03-01   # accepted controls there (or an id)
    python -m controls.cli check-labels [--fix] # occupancy/type labels the text does not name
    python -m controls.cli export [--state accepted] [--document IBC-2021] [--chapter 8] [--out FILE|-]
    python -m controls.cli import data/exports/controls-....jsonl [--dry-run]
"""

from __future__ import annotations

import getpass
import textwrap

import click

from database.connection import connect
from utils.cli import SNAPSHOT

from . import review


def _print(v: review.ControlView, full: bool):
    src = ", ".join(f"{d} {n}" for d, n, _, _ in v.sources)
    flag = "  [source changed]" if v.source_changed else ""
    click.secho(f"#{v.id} [{v.review_state}] {src}{flag}", bold=True)
    click.echo(textwrap.fill(v.statement, 100, initial_indent="  ", subsequent_indent="  "))
    for sec, quote, note in v.exceptions:
        what = f'"{quote}"' if quote else (note or "")
        click.echo(textwrap.fill(f"except {sec}: {what}", 100, initial_indent="    ", subsequent_indent="      "))
    if full:
        click.echo(textwrap.fill(f'quote: "{v.evidence_quote}"', 100, initial_indent="  ", subsequent_indent="    "))
        app = {k: x for k, x in (v.applicability or {}).items() if x}
        if app:
            click.echo(f"  applies to: {app}")
        click.echo(f"  by: {v.model_name or 'hand'}" + (f"; reviewed by {v.reviewer}" if v.reviewer else ""))
        if v.review_note:
            click.echo(f"  note: {v.review_note}")


@click.group()
def cli():
    """Review, accept, reject and author control tests."""


@cli.command("list")
@click.option("--state", type=click.Choice(review.STATES))
@click.option("--document")
@click.option("--section")
@click.option("--chapter", type=int)
@click.option("--full", is_flag=True, help="Show quotes, applicability and provenance.")
def list_cmd(state, document, section, chapter, full):
    """List controls in section order."""
    conn = connect()
    views = review.load(conn, review.find(conn, state, document, section, chapter))
    for v in views:
        _print(v, full)
    click.echo(f"{len(views)} controls")


@cli.command()
@click.argument("ids", nargs=-1, type=int, required=True)
def show(ids):
    """Show controls in full."""
    for v in review.load(connect(), list(ids)):
        _print(v, True)


def _decide(ids, state, reviewer, note):
    n = review.set_state(connect(), list(ids), state, reviewer or getpass.getuser(), note)
    click.echo(f"{n} controls {state}")


@cli.command()
@click.argument("ids", nargs=-1, type=int, required=True)
@click.option("--reviewer")
@click.option("--note")
def accept(ids, reviewer, note):
    """Accept controls: only accepted controls are served."""
    _decide(ids, "accepted", reviewer, note)


@cli.command()
@click.argument("ids", nargs=-1, type=int, required=True)
@click.option("--reviewer")
@click.option("--note")
def reject(ids, reviewer, note):
    """Reject controls."""
    _decide(ids, "rejected", reviewer, note)


@cli.command()
@click.argument("control_id", type=int)
@click.option("--statement")
def edit(control_id, statement):
    """Edit a control's statement; it returns to proposed until accepted."""
    review.edit(connect(), control_id, statement=statement)
    click.echo(f"#{control_id} edited; accept it to serve it")


@cli.command()
@click.argument("document_id")
@click.argument("section")
@click.option("--statement", required=True)
@click.option("--quote", required=True, help="Exact words from the section.")
@click.option("--exception", "exceptions", multiple=True, help="Section number that lifts the requirement.")
@click.option("--snapshot", "snapshot_id", type=SNAPSHOT,
              help="Quote the section as this snapshot has it (state or town text).")  # fmt: skip
def add(document_id, section, statement, quote, exceptions, snapshot_id):
    """Author a control by hand (validated like a proposal, stored as proposed)."""
    try:
        cid = review.author(connect(), document_id, section, statement, quote,
                            exceptions=[(e, None) for e in exceptions], snapshot_id=snapshot_id)  # fmt: skip
    except ValueError as e:
        raise click.ClickException(str(e))
    click.echo(f"#{cid} stored as proposed")


@cli.command()
@click.argument("snapshot_id", type=SNAPSHOT)
@click.option("--state", type=click.Choice(review.STATES), default="accepted")
def snapshot(snapshot_id, state):
    """Controls that apply to a snapshot (id or label): every source section present at the same hash."""
    conn = connect()
    views = review.load(conn, review.for_snapshot(conn, snapshot_id, state))
    for v in views:
        _print(v, False)
    click.echo(f"{len(views)} {state} controls apply to snapshot {snapshot_id}")


@cli.command("check-labels")
@click.option("--fix", is_flag=True, help="Clear the keys at fault and add a review note.")
def check_labels(fix):
    """List controls with occupancy groups or construction types their source text does not name."""
    conn = connect()
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM control ORDER BY id")
        ids = [r["id"] for r in cur.fetchall()]
    found = review.check_labels(conn, ids, fix=fix)
    for cid, dropped in found:
        click.echo(f"#{cid}: {', '.join(dropped)}")
    verb = "cleared" if fix else "would be cleared (run with --fix)"
    click.echo(f"{len(found)} of {len(ids)} controls: labels {verb}")


@cli.command()
@click.option("--state", type=click.Choice(review.STATES))
@click.option("--document")
@click.option("--chapter", type=int)
@click.option("--out", help="File to write; '-' for stdout. Default data/exports/controls-<timestamp>.jsonl.")
def export(state, document, chapter, out):
    """Export controls (with sources and exceptions) to JSON Lines."""
    from pathlib import Path

    from .export import default_path, export_records, write_export

    records = export_records(connect(), state, document, chapter)
    if out == "-":
        write_export(records, None)
        return
    path = write_export(records, Path(out) if out else default_path())
    states = {}
    for r in records:
        states[r["review_state"]] = states.get(r["review_state"], 0) + 1
    detail = ", ".join(f"{k} {v}" for k, v in sorted(states.items())) or "none"
    click.echo(f"{len(records)} controls ({detail}) written to {path}", err=True)


@cli.command("import")
@click.argument("path", type=click.Path(exists=True, dir_okay=False))
@click.option("--dry-run", is_flag=True, help="Report what would happen and change nothing.")
def import_cmd(path, dry_run):
    """Import a controls export: add missing controls, restore review decisions, keep conflicts as they are."""
    from pathlib import Path

    from .importer import import_records, read_export

    try:
        records = read_export(Path(path))
    except ValueError as e:
        raise click.ClickException(str(e))
    report = import_records(connect(), records, dry_run=dry_run)
    click.echo(("dry run, nothing changed: " if dry_run else "") + report.summary)
    for c in report.conflicts:
        click.echo(f"  conflict: {c}")
    for s in report.skipped:
        click.echo(f"  skipped: {s}")


if __name__ == "__main__":
    cli()
