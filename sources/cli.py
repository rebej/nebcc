"""
The documents the project reads: where to get each one, and whether you have it.

    python -m sources.cli status [--state nh] [--missing] [--adopt ~/Downloads]
    python -m sources.cli fetch [ID ...]
"""

from __future__ import annotations

from pathlib import Path

import click


@click.group()
def cli():
    """The source manifest in sources/documents/ and sources/datasets.toml."""


def _select(scope: str | None, ids: tuple[str, ...] = ()):
    from .manifest import check_manifest, load_manifest

    all_sources = load_manifest()
    problems = check_manifest(all_sources)
    if problems:
        raise click.ClickException("sources/documents/ has problems:\n  " + "\n  ".join(problems))
    chosen = all_sources
    if scope:
        chosen = [s for s in chosen if s.manifest == f"{scope.lower()}.toml"]
        if not chosen:
            scopes = sorted({s.manifest.removesuffix(".toml") for s in all_sources})
            raise click.ClickException(f"no sources for {scope!r}; scopes: {', '.join(scopes)}")
    if ids:
        known = {s.id for s in all_sources}
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise click.ClickException(f"unknown source id(s): {', '.join(unknown)}")
        chosen = [s for s in chosen if s.id in ids]
    return chosen


@cli.command("status")
@click.option("--state", "scope", default=None, help="One manifest scope: icc, ct, ma, me, nh, ri, vt.")
@click.option("--missing", is_flag=True, help="Only sources with a missing or changed file.")
@click.option(
    "--adopt",
    "inbox",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="First move hand-downloaded files from this folder into place (matched by the publisher's file name).",
)
def sources(scope, missing, inbox):
    """Every document in sources/documents/: where to get it, where it goes, and whether you have it."""
    from .manifest import DOWNLOADS, adopt, dataset_status, status

    chosen = _select(scope)
    if inbox:
        moved = adopt(chosen, inbox, log=click.echo)
        click.echo(f"adopted {len(moved)} file(s) from {inbox}\n")
    rows = status(chosen)
    by_source: dict[str, list] = {}
    for r in rows:
        by_source.setdefault(r.source.id, []).append(r)
    counts = {"ok": 0, "missing": 0, "changed": 0, "optional": 0}
    for r in rows:
        counts[r.state] += 1
    for s in chosen:
        files = by_source[s.id]
        bad = [r for r in files if r.state in ("missing", "changed")]
        if missing and not bad:
            continue
        mark = (
            ("ok     " if all(r.state == "ok" for r in files) else "-      ")
            if not bad
            else ("CHANGED" if all(r.state == "changed" for r in bad) else "MISSING")
        )
        click.echo(f"{mark} {s.id}  ({s.get}) {s.title}")
        click.echo(f"        page:   {s.page}")
        click.echo(f"        folder: {DOWNLOADS / s.dir}/")
        click.echo(f"        status: {s.status or '-'}")
        for r in files:
            if missing and r.state in ("ok", "optional"):
                continue
            note = "" if r.state == "ok" else f"  [{r.state}{': ' + r.detail if r.detail else ''}]"
            if r.state == "optional":
                note = "  [not downloaded; optional]"
            how = r.source.get_of(r.file)
            click.echo(f"          {r.file.name}{note}")
            if r.state == "missing":
                if r.file.url:
                    click.echo(f"            url:  {r.file.url}" + ("" if how == "direct" else f"  ({how})"))
                if r.file.original:
                    click.echo(f"            publisher's name: {r.file.original}")
                if r.file.role:
                    click.echo(f"            {r.file.role}")
    click.echo(
        f"\nfiles: {counts['ok']} ok, {counts['missing']} missing, {counts['changed']} changed"
        + (f", {counts['optional']} optional not downloaded" if counts["optional"] else "")
    )
    if counts["missing"]:
        click.echo(
            "direct files: `just fetch`; manual ones: download from the page, then `just sources --adopt ~/Downloads`"
        )
    if not scope:
        click.echo("\ndatasets (downloaded by their loaders into downloads/_datasets/):")
        for name, count, command, config in dataset_status():
            click.echo(f"  {name:12} {count:3} file(s)  {command}  ({config})")


@cli.command()
@click.argument("ids", nargs=-1)
@click.option("--state", "scope", default=None, help="One manifest scope: icc, ct, ma, me, nh, ri, vt.")
@click.option("--force", is_flag=True, help="Download again even if the file is present.")
def fetch(ids, scope, force):
    """Download the sources marked `direct` (default: every missing one). Manual sources are never tried."""
    from .manifest import fetch as fetch_files

    problems = fetch_files(_select(scope, ids), force=force, log=click.echo)
    for p in problems:
        click.echo(f"failed: {p}", err=True)
    if problems:
        raise click.ClickException(f"{len(problems)} download(s) failed")
    click.echo("done; `just sources` shows what is still missing")


if __name__ == "__main__":
    cli()
