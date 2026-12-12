"""
Registry command line.

    python -m registry.cli load                          # towns, population, ZIPs, curated records
    python -m registry.cli resolve "12 Main St, Bedford, NH 03110" [--date 2025-01-01] [--json]
    python -m registry.cli resolve --lat 44.26 --lon -72.58
    python -m registry.cli states                        # precedence model and source per state
    python -m registry.cli hazards-load                  # FEMA flood zones and curated design values
    python -m registry.cli hazards "Bedford, NH" [--lat 42.94 --lon -71.52]
    python -m registry.cli zoning-load                   # town zoning maps in registry/data/zoning.toml
    python -m registry.cli zoning "Bedford, NH" [--lat 42.9465 --lon -71.5155]
"""

from __future__ import annotations

import json
import textwrap

import click

from database.connection import connect


@click.group()
def cli():
    """Jurisdiction registry: towns, precedence models, code adoptions."""


@cli.command()
@click.option("--records-only", is_flag=True, help="Reload registry/data/records.toml only.")
def load(records_only):
    """Load Census towns and the curated records into the database."""
    from .adoption_records import load_records
    from .geo_loader import load_all

    conn = connect()
    if not records_only:
        load_all(conn, log=click.echo)
    counts = load_records(conn)
    click.echo("records: " + ", ".join(f"{v} {k}" for k, v in counts.items()))


@cli.command()
@click.argument("address", required=False)
@click.option("--lat", type=float)
@click.option("--lon", type=float)
@click.option("--date", "as_of", type=click.DateTime(["%Y-%m-%d"]), help="Permit date (default today).")
@click.option("--json", "as_json", is_flag=True)
def resolve(address, lat, lon, as_of, as_json):
    """Resolve an ADDRESS (or --lat/--lon) to its jurisdiction chain and codes."""
    from .jurisdiction import JurisdictionRegistry
    from .resolver import resolve as do_resolve

    if not address and (lat is None or lon is None):
        raise click.UsageError("give an ADDRESS or both --lat and --lon")
    reg = JurisdictionRegistry(connect())
    res = do_resolve(address, lat, lon, as_of.date() if as_of else None, registry=reg)
    if as_json:
        click.echo(json.dumps(res.to_dict(), indent=2, default=str))
        return
    for w in res.match.warnings:
        click.secho(f"note: {w}", fg="yellow")
    if not res.resolved:
        click.secho("not resolved", fg="red", bold=True)
        raise SystemExit(1)
    state, town = res.chain[0], res.chain[-1]
    p = state.precedence
    click.secho(" > ".join(f"{j.name} ({j.type})" for j in res.chain), bold=True)
    click.echo(f"  town: {town.census_name}, id {town.id}, GEOID {town.geoid}, matched by {res.match.method}")
    if p:
        click.echo(f"  precedence: {p.model.value}  ({p.citation}) [{p.verification}]")
        click.echo(f"              {p.source_url}")
    click.echo(f"\ncodes in force on {res.as_of}:")
    if not res.codes:
        click.echo("  none recorded")
    for c in res.codes:
        a = c.adoption
        name = a.state_code_name or a.document_title
        click.secho(f"  [{c.status}] {a.document_id}  {name}", bold=c.status == "applies")
        click.echo(
            f"      {c.level}; since {a.in_force_start}" + (f" until {a.in_force_end}" if a.in_force_end else "")
        )
        click.echo(f"      {c.reason}")
        click.echo(f"      source [{a.verification}]: {a.source_url}")
    for n in res.notes:
        click.echo("\n" + textwrap.fill(n, 100, initial_indent="* ", subsequent_indent="  "))


@cli.command()
def states():
    """Each state's precedence model with its citation and verification level."""
    from .jurisdiction import JurisdictionRegistry

    reg = JurisdictionRegistry(connect())
    missing = 0
    for st in ["CT", "ME", "MA", "NH", "RI", "VT"]:
        j = reg.get_jurisdiction(st)
        p = j.precedence if j else None
        if not p:
            click.secho(f"{st}  NO PRECEDENCE RECORD", fg="red")
            missing += 1
            continue
        click.secho(f"{st}  {p.model.value:9} {p.citation}  [{p.verification}]", bold=True)
        click.echo(f"    {p.source_url}")
    raise SystemExit(1 if missing else 0)


@cli.command("hazards-load")
@click.option("--values-only", is_flag=True, help="Reload registry/data/hazards.toml only (no FEMA download).")
def hazards_load(values_only):
    """Download FEMA flood zones for the towns in hazards.toml and load the curated design values."""
    from .hazards import load_all, load_values

    conn = connect()
    if values_only:
        click.echo(f"design values: {load_values(conn)}")
    else:
        load_all(conn, log=click.echo)


@cli.command()
@click.argument("address", required=False)
@click.option("--lat", type=float)
@click.option("--lon", type=float)
@click.option("--json", "as_json", is_flag=True)
def hazards(address, lat, lon, as_json):
    """Hazard attributes for an ADDRESS (its town), and the flood zone at --lat/--lon if given."""
    from .address_lookup import AddressLookup
    from .hazards import hazards_for
    from .jurisdiction import JurisdictionRegistry

    if not address and (lat is None or lon is None):
        raise click.UsageError("give an ADDRESS or both --lat and --lon")
    conn = connect()
    match = AddressLookup(JurisdictionRegistry(conn)).resolve_town(address, lat, lon)
    if match.town is None:
        raise click.ClickException("not resolved: " + "; ".join(match.warnings))
    h = hazards_for(conn, match.town.id, lat, lon)
    if as_json:
        click.echo(json.dumps(h.to_dict(), indent=2, default=str))
        return
    click.secho(f"{match.town.name}, {match.town.state} ({match.town.id})", bold=True)
    for v in h.values:
        click.echo(f"  {v.attribute:24} {v.value} {v.unit or ''}".rstrip() + f"  [{v.verification}] {v.basis}")
    f = h.flood
    if not f.loaded:
        click.echo(f"  flood: {f.note}")
    else:
        if f.point:
            where = f"{f.zone}" + (f" ({f.zone_subtype.lower()})" if f.zone_subtype else "") if f.zone else "none"
            click.echo(f"  flood zone at point      {where}" + ("  SFHA" if f.sfha else "")
                       + (f"  BFE {f.base_flood_elevation:g}" if f.base_flood_elevation else ""))  # fmt: skip
            if f.firm_panel:
                click.echo(f"  FIRM panel               {f.firm_panel} (effective {f.firm_effective})")
        click.echo(f"  town in SFHA             {f.sfha_share:.1%}")
        for z, share in f.zones_in_town.items():
            click.echo(f"    {share:6.1%}  {z}")
        click.echo(textwrap.fill(f.note, 100, initial_indent="  note: ", subsequent_indent="        "))
    for n in h.notes:
        click.echo(textwrap.fill(n, 100, initial_indent="  note: ", subsequent_indent="        "))


@cli.command("zoning-load")
def zoning_load():
    """Download and load the town zoning maps listed in registry/data/zoning.toml."""
    from .zoning import load_all

    load_all(connect(), log=click.echo)


@cli.command()
@click.argument("address", required=False)
@click.option("--lat", type=float)
@click.option("--lon", type=float)
@click.option("--json", "as_json", is_flag=True)
def zoning(address, lat, lon, as_json):
    """Zoning districts for an ADDRESS (its town), and the district at --lat/--lon if given."""
    from .address_lookup import AddressLookup
    from .jurisdiction import JurisdictionRegistry
    from .zoning import zoning_for

    if not address and (lat is None or lon is None):
        raise click.UsageError("give an ADDRESS or both --lat and --lon")
    conn = connect()
    match = AddressLookup(JurisdictionRegistry(conn)).resolve_town(address, lat, lon)
    if match.town is None:
        raise click.ClickException("not resolved: " + "; ".join(match.warnings))
    z = zoning_for(conn, match.town.id, lat, lon)
    if as_json:
        click.echo(json.dumps(z.to_dict(), indent=2, default=str))
        return
    click.secho(f"{match.town.name}, {match.town.state} ({match.town.id})", bold=True)
    if z.loaded and z.point:
        click.echo(f"  district at point  {z.district_label or 'none'}")
        for o in z.overlays:
            click.echo(f"  overlay            {o}")
    for label, share in z.districts_in_town.items():
        click.echo(f"    {share:6.1%}  {label}")
    for n in z.map_notes + [z.note]:
        click.echo(textwrap.fill(n, 100, initial_indent="  note: ", subsequent_indent="        "))


if __name__ == "__main__":
    cli()
