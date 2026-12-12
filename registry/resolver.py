"""
Resolve an address (or point) and date to its jurisdiction chain, the state's
precedence model, and the codes that apply there, each with its source.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date

from .address_lookup import AddressLookup, TownMatch
from .adoption_records import Adoption, AdoptionRegistry
from .jurisdiction import Jurisdiction, JurisdictionRegistry, PrecedenceModel


@dataclass
class AppliedCode:
    adoption: Adoption
    level: str  # state or town
    status: str  # applies, applies-limited, not-required
    reason: str


@dataclass
class Resolution:
    query: str
    as_of: date
    match: TownMatch
    chain: list[Jurisdiction] = field(default_factory=list)
    codes: list[AppliedCode] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def resolved(self) -> bool:
        return bool(self.chain)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["resolved"] = self.resolved
        return d


def resolve(
    address: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
    as_of: date | None = None,
    registry: JurisdictionRegistry | None = None,
    adoptions: AdoptionRegistry | None = None,
) -> Resolution:
    registry = registry or JurisdictionRegistry()
    adoptions = adoptions or AdoptionRegistry(registry.conn)
    as_of = as_of or date.today()
    match = AddressLookup(registry).resolve_town(address, lat, lon)
    res = Resolution(query=address or f"{lat},{lon}", as_of=as_of, match=match)
    if match.town is None:
        return res

    res.chain = registry.get_chain(match.town.id)
    state, town = res.chain[0], res.chain[-1]
    prec = state.precedence
    if prec is None:
        res.notes.append(f"No precedence record for {state.name}.")
        return res

    for a in adoptions.get_adoptions([j.id for j in res.chain], as_of):
        level = "state" if a.jurisdiction_id == state.id else "town"
        res.codes.append(_apply(prec.model, prec.params, a, level, town))

    if not any(c.level == "state" for c in res.codes):
        res.notes.append(f"No statewide code adoption is recorded as in force in {state.name} on {as_of}.")
    if prec.model is PrecedenceModel.PARTIAL:
        res.notes.append(
            f"{state.name} has no state building code for some building classes; "
            "check each code's scope before relying on it."
        )
    if town.local_notes:
        res.notes.append(f"{town.name}: {town.local_notes} [{town.local_verification}: {town.local_source_url}]")
    return res


def _apply(model: PrecedenceModel, params: dict, a: Adoption, level: str, town: Jurisdiction) -> AppliedCode:
    if level == "town":
        reason = {
            PrecedenceModel.UNIFORM: "local option allowed under the state code",
            PrecedenceModel.FLOOR: "local adoption on top of the state code",
        }.get(model, "local adoption")
        return AppliedCode(a, level, "applies", reason)

    if model is PrecedenceModel.THRESHOLD:
        threshold = int(params["population_threshold"])
        if town.population is None:
            return AppliedCode(a, level, "not-required", "town population unknown; cannot apply the threshold")
        pop = f"population {town.population:,} ({town.population_year} Census estimate)"
        if town.population > threshold:
            return AppliedCode(a, level, "applies", f"must be enforced: {pop} is more than {threshold:,}")
        return AppliedCode(
            a,
            level,
            "not-required",
            f"{pop} is not more than {threshold:,}: the town need not enforce it, and may adopt it by reference",
        )

    if a.applies_to:
        return AppliedCode(a, level, "applies-limited", a.applies_to)
    return AppliedCode(a, level, "applies", f"statewide code ({model.value} model)")
