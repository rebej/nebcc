"""
Check a project against the accepted controls of its code snapshot.

    python -m checks.cli examples/bedford-pv-basement.toml
    python -m checks.cli examples/bedford-pv-basement.toml --manual   # also list controls checked by hand
    python -m checks.cli examples/bedford-pv-basement.toml --json     # machine-readable, for CI
    python -m checks.cli examples/bedford-deck.toml --proposed        # try rules on unreviewed controls

Exits 1 when a check fails, so it can gate a build.
"""

from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path

import click

from database.connection import connect

from .run import ORDER, Report, load_project, run

COLOURS = {"FAIL": "red", "NEEDS DATA": "yellow", "STALE": "magenta", "WAIVED": "cyan", "PASS": "green"}


def _source(o) -> str:
    if o.control is None:
        return o.rule.section
    _doc, number, sha, _ = o.control.sources[0]
    return f"{number} @{sha[:8]} {o.origin or '?'}"


def _to_dict(r: Report) -> dict:
    snap = r.snapshot or {}
    return {
        "project": {k: r.project.get(k) for k in ("name", "address", "permit_date", "project_type")},
        "snapshot": {k: snap.get(k) for k in ("snapshot_id", "label", "base_document", "merkle_root", "layers")},
        "problem": r.problem,
        "counts": r.counts(),
        "outcomes": [
            {
                "status": o.status,
                "rule": o.rule.title if o.rule else None,
                "control_id": o.control.id if o.control else None,
                "review_state": o.control.review_state if o.control else None,
                "statement": o.control.statement if o.control else None,
                "sources": (
                    [{"document_id": d, "section_number": n, "sha256": s} for d, n, s, _ in o.control.sources]
                    if o.control
                    else []
                ),
                "origin": o.origin,
                "detail": o.detail,
                "waived_by": o.cite,
            }
            for o in r.outcomes
        ],
    }


def _print(r: Report, manual: bool) -> None:
    p, res = r.project, r.resolution
    click.secho(p.get("name") or p["address"], bold=True)
    click.echo(f"  {p['address']}; permit {p.get('permit_date', 'today')}; {p['project_type']}")
    if r.problem:
        click.secho(f"  cannot check: {r.problem}", fg="red")
        return
    s = r.snapshot
    chain = " > ".join(j["name"] for j in res["jurisdiction_chain"])
    click.echo(f"  {chain}: {s['base_document']} with {', '.join(s['layers']) or 'no amendments'}")
    o = s["origins"]
    click.echo(f"  snapshot {s['snapshot_id']} {s['label']} ({s['sections']:,} sections: "
               f"{o.get('state', 0)} state, {o.get('town', 0)} town)")  # fmt: skip
    click.echo()
    for out in r.outcomes:
        if out.status == "MANUAL" and not manual:
            continue
        what = out.control.statement if out.control else out.rule.title
        click.secho(f"{out.status:<11}", fg=COLOURS.get(out.status), bold=out.status == "FAIL", nl=False)
        unreviewed = out.control is not None and out.control.review_state != "accepted"
        click.echo(f" {_source(out)}" + (f"  #{out.control.id}" if out.control else "")
                   + ("  [proposed: not reviewed]" if unreviewed else ""))  # fmt: skip
        click.echo(textwrap.fill(what, 100, initial_indent="            ", subsequent_indent="            "))
        if out.status == "WAIVED":
            click.echo(f"            waived by the exception in {out.cite}: {out.detail}")
        elif out.status != "MANUAL":
            click.echo(
                textwrap.fill(out.detail, 100, initial_indent="            ", subsequent_indent="              ")
            )
        if out.status == "FAIL":
            click.echo(textwrap.fill(f'code text: "{out.control.evidence_quote}"', 100,
                                     initial_indent="            ", subsequent_indent="              "))  # fmt: skip
    counts = r.counts()
    click.echo()
    click.echo("  ".join(f"{counts[k]} {k.lower()}" for k in ORDER if k in counts))
    unreviewed = sum(1 for o in r.outcomes if o.control is not None and o.control.review_state != "accepted")
    if unreviewed:
        click.secho(f"{unreviewed} results use proposed controls that no one has reviewed: accept them "
                    "(just controls accept ...) before relying on this report", fg="yellow")  # fmt: skip
    if counts.get("MANUAL") and not manual:
        click.echo(f"{counts['MANUAL']} applicable controls have no automated check: --manual lists them")
    if res.get("authority_notice"):
        click.echo(textwrap.fill(res["authority_notice"], 100))


@click.command()
@click.argument("project_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--manual", is_flag=True, help="Also list applicable controls that have no automated check.")
@click.option("--json", "as_json", is_flag=True, help="Print the report as JSON.")
@click.option("--proposed", is_flag=True, help="Also use unreviewed (proposed) controls, to try rules before review.")
def main(project_file, manual, as_json, proposed):
    """Check a project's facts against the accepted controls of its code snapshot."""
    try:
        report = run(connect(), load_project(project_file), proposed=proposed)
    except ValueError as e:
        raise click.ClickException(str(e))
    if as_json:
        click.echo(json.dumps(_to_dict(report), indent=2, default=str))
    else:
        _print(report, manual)
    sys.exit(1 if report.failed or report.problem else 0)


if __name__ == "__main__":
    main()
