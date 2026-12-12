"""
Corpus command line.

    python -m corpus.cli ingest [IRC-2021 ...]     # versioned ingest of downloaded editions into Postgres
    python -m corpus.cli amendments                # load corpus/data/amendments/*.toml
    python -m corpus.cli amendments-report MA-780CMR10-IRC   # how each item was handled
    python -m corpus.cli amendments-expect [--update]        # compare with tests/expected/amendments/
    python -m corpus.cli snapshot NH-BEDFORD --code residential --date 2025-03-01
    python -m corpus.cli snapshot "15 Jenkins Rd, Bedford, NH" --code residential
    python -m corpus.cli section NH-BEDFORD/residential/2025-03-01 R303.7   # or a snapshot id
    python -m corpus.cli amendments-view NH-BEDFORD --code residential --date 2025-03-01 [R303.7] [--html FILE]
    python -m corpus.cli coverage --date 2025-03-01  # every town: snapshot or why not
"""

from __future__ import annotations

import textwrap
from datetime import date

import click

from database.connection import connect
from utils.cli import SNAPSHOT


@click.group()
def cli():
    """Corpus: versioned sections, amendments and snapshots."""


@cli.command()
@click.argument("ids", nargs=-1)
@click.option("--list", "show_list", is_flag=True, help="List every added, changed and expired section.")
def ingest(ids, show_list):
    """Ingest downloaded editions (manifest ids; default all downloaded) with versioning."""
    from sources.manifest import load_manifest

    from .ingest import ingest_ordinance, ingest_pdf

    manifest = {s.id: s for s in load_manifest()}
    unknown = [i for i in ids if i not in manifest]
    if unknown:
        raise click.ClickException(f"not in sources/documents/: {', '.join(unknown)}")
    codes = {i: s for i, s in manifest.items() if s.kind in ("code", "ordinance")}
    not_codes = [i for i in ids if i not in codes]
    if not_codes:
        raise click.ClickException(f"not model codes (load them with `just amendments-load`): {', '.join(not_codes)}")
    targets = [codes[i] for i in ids] if ids else [s for s in codes.values() if s.downloaded()]
    conn = connect()
    for src in targets:
        if not src.downloaded():
            raise click.ClickException(src.how_to_get())
        if src.kind == "ordinance":
            report = ingest_ordinance(conn, src)
        else:
            report = ingest_pdf(conn, src.path(), src.id, src.code, src.url, src.licence)
        click.echo(report.summary)
        if show_list:
            for label, items in (("added", report.added), ("changed", report.changed), ("expired", report.expired)):
                for n in items:
                    click.echo(f"  {label:8} {n}")
        elif report.changed or report.expired:
            click.echo("  changed: " + ", ".join(report.changed[:20]) + (" …" if len(report.changed) > 20 else ""))
            click.echo("  expired: " + ", ".join(report.expired[:20]) + (" …" if len(report.expired) > 20 else ""))


@cli.command()
def amendments():
    """Load the curated amendment sets in corpus/data/amendments/."""
    from .amend.load import load_all

    for res in load_all(connect()):
        click.echo(
            f"{res.adoption}: {res.ops} operations" + (f", {len(res.warnings)} warnings" if res.warnings else "")
        )
        for w in res.warnings:
            click.echo(textwrap.fill(w, 100, initial_indent="  warning: ", subsequent_indent="           "))


def _set_path(name: str):
    from .amend.expect import SETS_DIR, generated_sets

    if name not in generated_sets():
        raise click.ClickException(f"{name} is not a generated set; generated sets: {', '.join(generated_sets())}")
    return SETS_DIR / f"{name}.toml"


@cli.command("amendments-report")
@click.argument("set_name")
@click.option("--outcome", type=click.Choice(["applied", "partial", "skipped", "ignored"]), help="Only these items.")
@click.option("--rule", "rule_name", default=None, help="Only items handled by this rule.")
def amendments_report(set_name, outcome, rule_name):
    """Every item of a generated set: the rule that handled it, or why it was not applied."""
    from .amend.load import generate_set

    gen, _ = generate_set(connect(), _set_path(set_name))
    rules: dict[str, int] = {}
    for t in gen.trace:
        rules[f"{t.rule} ({t.outcome})"] = rules.get(f"{t.rule} ({t.outcome})", 0) + 1
        if (outcome and t.outcome != outcome) or (rule_name and t.rule != rule_name):
            continue
        ident = f" {t.item_id}" if t.item_id else ""
        click.echo(f"p. {t.page:<4}{ident} {t.outcome:8} {t.rule:22} {', '.join(t.targets)[:60]}")
    click.echo(f"\n{len(gen.trace)} items, {len(gen.ops)} operations, {len(gen.warnings)} warnings")
    for k, n in sorted(rules.items(), key=lambda kv: -kv[1]):
        click.echo(f"  {n:5}  {k}")
    if gen.warnings and not (outcome or rule_name):
        click.echo("\nwarnings:")
        for w in gen.warnings:
            click.echo(textwrap.fill(w, 100, initial_indent="  ", subsequent_indent="    "))


@cli.command("amendments-expect")
@click.argument("set_names", nargs=-1)
@click.option("--update", is_flag=True, help="Rewrite the expected summaries from the current output.")
def amendments_expect(set_names, update):
    """Compare generated sets with tests/expected/amendments/ (or rewrite them with --update)."""
    from sources.manifest import sha256_of

    from .amend import expect
    from .amend.load import generate_set

    conn = connect()
    failed = 0
    for name in set_names or expect.generated_sets():
        try:
            gen, inputs = generate_set(conn, _set_path(name))
        except FileNotFoundError as e:
            click.echo(f"{name}: skipped, source not downloaded ({e})")
            continue
        actual = expect.summarize(gen, expect.inputs_sha256([sha256_of(i.path) for i in inputs]))
        if update:
            click.echo(f"{name}: wrote {expect.write(name, actual).relative_to(expect.ROOT)}")
            continue
        old = expect.read(name)
        diffs = ["no expected summary yet; run with --update"] if old is None else expect.compare(old, actual)
        click.echo(f"{name}: {'ok' if not diffs else 'DIFFERS'}")
        for d in diffs:
            click.echo(f"  {d}")
        failed += bool(diffs)
    if failed:
        raise click.ClickException(f"{failed} set(s) differ; review, then `just amendments-expect --update`")


@cli.command()
@click.argument("target")
@click.option("--code", "code_type", type=click.Choice(["residential", "building", "energy", "zoning"]), required=True)
@click.option("--date", "as_of", type=click.DateTime(["%Y-%m-%d"]), help="Permit date (default today).")
def snapshot(target, code_type, as_of):
    """Build the effective code for TARGET (a jurisdiction id or an address) on a date."""
    from .snapshot_builder import NoSnapshot, build_snapshot, jurisdiction_for

    conn = connect()
    as_of = as_of.date() if as_of else date.today()
    try:
        jurisdiction_id = jurisdiction_for(conn, target)
    except ValueError as e:
        raise click.ClickException(str(e))
    try:
        snap = build_snapshot(conn, jurisdiction_id, code_type, as_of)
    except NoSnapshot as e:
        click.secho(f"{e.outcome}: {e}", fg="yellow", bold=True)
        raise SystemExit(0)
    except ValueError as e:
        raise click.ClickException(str(e))
    click.secho(f"snapshot {snap.id}  {snap.label}" + ("  (unchanged, reused)" if snap.reused else ""), bold=True)
    click.echo(f"  base document: {snap.document_id}")
    click.echo(f"  merkle root:   {snap.merkle_root}")
    click.echo(f"  sections:      {snap.sections}  " + ", ".join(f"{k} {v}" for k, v in sorted(snap.origins.items())))
    click.echo(f"  layers:        {', '.join(snap.layers) or 'none'}")
    for w in snap.warnings:
        click.echo(textwrap.fill(w, 100, initial_indent="  warning: ", subsequent_indent="           "))


@cli.command()
@click.argument("snapshot_id", type=SNAPSHOT)
@click.argument("number")
def section(snapshot_id, number):
    """Print one effective section of a snapshot (id or label)."""
    from .snapshot_builder import section_text

    row = section_text(connect(), snapshot_id, number)
    if row is None:
        raise click.ClickException(f"no section {number} in snapshot {snapshot_id}")
    n, title, text, origin = row
    click.secho(f"{n}  {title}  [{origin}]", bold=True)
    click.echo(textwrap.fill(text, 100))


@cli.command("amendments-view")
@click.argument("target")
@click.argument("number", required=False)
@click.option("--code", "code_type", type=click.Choice(["residential", "building"]))
@click.option("--date", "as_of", type=click.DateTime(["%Y-%m-%d"]), help="Permit date (default today).")
@click.option(
    "--html",
    "html_out",
    is_flag=False,
    flag_value="",
    default=None,
    help="Write every change to one HTML page (default data/exports/amendments-<town>-<code>-<date>.html).",
)
@click.option("--full", is_flag=True, help="With NUMBER: print whole texts, not just the changed passages.")
def amendments_view(target, number, code_type, as_of, html_out, full):
    """What the state and town changed in TARGET's code: a summary, or one section's history (NUMBER).

    TARGET is a town or address (with --code and --date), or a stored snapshot: its id or label, e.g.
    NH-BEDFORD/residential/2025-03-01/871fdde50019.
    """
    from pathlib import Path

    from .amend.render import page, print_section, print_summary
    from .amend.view import history, history_of
    from .snapshot_builder import NoSnapshot, jurisdiction_for, snapshot_id_for

    conn = connect()
    is_snapshot = target.isdigit() or "/" in target
    if not is_snapshot and code_type is None:
        raise click.UsageError("give --code, or a snapshot id or label as TARGET")
    try:
        if is_snapshot:
            h = history_of(conn, snapshot_id_for(conn, target))
        else:
            h = history(conn, jurisdiction_for(conn, target), code_type, as_of.date() if as_of else date.today())
        code_type, as_of = h.snapshot.code_type, h.snapshot.as_of
    except NoSnapshot as e:
        raise click.ClickException(f"{e.outcome}: {e}")
    except ValueError as e:
        raise click.ClickException(str(e))
    if html_out is not None:
        out = Path(html_out or f"data/exports/amendments-{h.snapshot.jurisdiction_id}-{code_type}-{as_of}.html")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(page(h))
        click.echo(f"wrote {out} (local only: it holds code text)")
        return
    print_section(h, number, full) if number else print_summary(h)


@cli.command()
@click.option("--date", "as_of", type=click.DateTime(["%Y-%m-%d"]), help="Permit date (default today).")
@click.option("--state", "states", multiple=True, help="Only these states (repeatable), e.g. --state ME.")
@click.option("--code", "code_types", multiple=True, type=click.Choice(["residential", "building", "energy"]))
@click.option(
    "--list",
    "show",
    help="Also list every town with this outcome, e.g. no-adoption-record.",
    type=click.Choice(["snapshot", "no-code-applies", "no-adoption-record", "text-unavailable", "error"]),
)
def coverage(as_of, states, code_types, show):
    """Check that every town resolves to a snapshot or an explicit reason; fails if any town errors.

    Building and residential by default; energy (out of scope, always text-unavailable) only with --code energy.
    """
    from .coverage import OUTCOMES, summarize, sweep
    from .snapshot_builder import SWEPT_CODE_TYPES

    as_of = as_of.date() if as_of else date.today()
    results = sweep(connect(), as_of, code_types or SWEPT_CODE_TYPES, list(states) or None)
    click.secho(f"coverage on {as_of}: {len({r.jurisdiction_id for r in results})} towns", bold=True)
    click.echo(f"  {'state':5} {'code':18} " + " ".join(f"{o:>18}" for o in OUTCOMES))
    for (state, ct), counts in sorted(summarize(results).items()):
        click.echo(f"  {state:5} {ct:18} " + " ".join(f"{counts.get(o, 0):>18}" for o in OUTCOMES))
    reasons: dict[tuple[str, str, str], int] = {}
    for r in results:
        if r.outcome != "error":
            key = (r.state, r.code_type, r.outcome + ": " + _general(r.detail, r.jurisdiction_id))
            reasons[key] = reasons.get(key, 0) + 1
    click.secho("by reason", bold=True)
    for (state, ct, why), n in sorted(reasons.items()):
        click.echo(textwrap.fill(f"{state} {ct} x{n}: {why}", 110, initial_indent="  ", subsequent_indent="      "))
    errors = [r for r in results if r.outcome == "error"]
    for r in results:
        if r.outcome == show or (r.outcome == "error" and show is None):
            click.echo(f"  {r.jurisdiction_id} {r.code_type}: {r.detail}")
    if errors:
        raise click.ClickException(f"{len(errors)} town/code pairs have neither a snapshot nor a reason")


def _general(detail: str, jurisdiction_id: str) -> str:
    """A reason with the town-specific parts (name, population) taken out, so towns can be grouped."""
    import re

    detail = re.sub(r" not required in [^:]+:", " not required:", detail)
    detail = re.sub(r"population [\d,]+ \(\d+ Census estimate\)", "population", detail)
    return detail


if __name__ == "__main__":
    cli()
