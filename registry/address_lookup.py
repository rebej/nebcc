"""
Resolve a New England address to its town, offline.

The town is read from the address text ("..., Bedford, NH 03110") and matched
against Census town names. A ZIP code is used to break ties (Barre city vs
Barre town) and to place village and post-office names that are not towns
("Dorchester, MA 02124" is in Boston). Coordinates, when given, are placed by
point-in-polygon. There is no street-level geocoding (decided
2026-12-10).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .jurisdiction import Jurisdiction, JurisdictionRegistry
from .names import norm, parse_state

ZIP_RE = re.compile(r"\b(\d{5})(?:-\d{4})?\s*$")
ZIP_MAJORITY = 0.9  # a ZIP alone places an address only if one town has 90% of its land


@dataclass
class Address:
    raw: str
    street: str | None
    town: str | None
    state: str | None
    zip: str | None


@dataclass
class TownMatch:
    town: Jurisdiction | None
    method: str  # name, name+zip, zip, point, or none
    candidates: list[Jurisdiction] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def parse_address(text: str) -> Address:
    """Split '123 Main St, Bedford, NH 03110' into street, town, state and ZIP."""
    raw = text
    s = re.sub(r"\s+", " ", text.strip().rstrip(",. "))
    zip_code = None
    m = ZIP_RE.search(s)
    if m:
        zip_code = m.group(1)
        s = s[: m.start()].rstrip(" ,")

    state = None
    parts = [p.strip() for p in s.split(",") if p.strip()]
    if parts:
        # State is the last part, or the last one or two words of it ("Bedford NH").
        words = parts[-1].split(" ")
        for n in (2, 1):
            if len(words) >= n and (st := parse_state(" ".join(words[-n:]))):
                state = st
                rest = " ".join(words[:-n]).strip()
                parts = parts[:-1] + ([rest] if rest else [])
                break

    street = town = None
    if len(parts) >= 2:
        street, town = ", ".join(parts[:-1]), parts[-1]
    elif parts and re.match(r"^\d", parts[0]):
        street = parts[0]  # "123 Main St Bedford": town is found later from the trailing words
    elif parts:
        town = parts[0]
    return Address(raw=raw, street=street, town=town, state=state, zip=zip_code)


class AddressLookup:
    def __init__(self, registry: JurisdictionRegistry | None = None):
        self.registry = registry or JurisdictionRegistry()

    def parse_address(self, text: str) -> Address:
        return parse_address(text)

    def resolve_town(self, address: str | None = None, lat: float | None = None, lon: float | None = None) -> TownMatch:
        if lat is not None and lon is not None:
            town = self.registry.containing_point(lat, lon)
            if town is None:
                return TownMatch(None, "none", warnings=["point is not inside any New England town"])
            return TownMatch(town, "point")
        if not address:
            raise ValueError("give an address or lat/lon")

        a = parse_address(address)
        warnings: list[str] = []
        if a.state is None and a.zip:
            zip_towns = self.registry.towns_for_zip(a.zip)
            if zip_towns:
                a.state = zip_towns[0][0].state
                warnings.append(f"state taken from ZIP {a.zip}")
        if a.state is None:
            return TownMatch(None, "none", warnings=["no New England state found in the address"])

        zip_towns = self.registry.towns_for_zip(a.zip) if a.zip else []
        zip_ids = {t.id for t, _ in zip_towns}
        if a.zip and not zip_towns:
            warnings.append(f"ZIP {a.zip} is not a Census ZCTA in New England")

        named = self.registry.find_by_name(a.state, a.town) if a.town else []
        if not named and a.street and not a.town:
            named = self._town_in_street(a)

        if len(named) == 1:
            town = named[0]
            if zip_ids and town.id not in zip_ids:
                warnings.append(f"ZIP {a.zip} does not overlap {town.name}; using the town name")
            return TownMatch(town, "name+zip" if town.id in zip_ids else "name", warnings=warnings)

        if len(named) > 1:
            in_zip = [t for t in named if t.id in zip_ids]
            if len(in_zip) == 1:
                return TownMatch(in_zip[0], "name+zip", candidates=named, warnings=warnings)
            names = ", ".join(t.census_name or t.name for t in named)
            hint = f"ZIP {a.zip} covers more than one of them" if len(in_zip) > 1 else "add a ZIP"
            return TownMatch(None, "none", candidates=named, warnings=warnings + [f"ambiguous town: {names}; {hint}"])

        # No town name matched: a village or post-office name. Fall back to the ZIP.
        if a.town:
            warnings.append(f"'{a.town}' is not a town in {a.state}")
        if zip_towns:
            best, share = zip_towns[0]
            if share >= ZIP_MAJORITY:
                return TownMatch(best, "zip", warnings=warnings + [f"placed by ZIP {a.zip} ({share:.0%} of its land)"])
            names = ", ".join(f"{t.name} {s:.0%}" for t, s in zip_towns)
            return TownMatch(
                None,
                "none",
                candidates=[t for t, _ in zip_towns],
                warnings=warnings + [f"ZIP {a.zip} spans several towns: {names}"],
            )
        return TownMatch(None, "none", warnings=warnings)

    def _town_in_street(self, a: Address) -> list[Jurisdiction]:
        """'123 Main St Bedford' with no comma: match the longest trailing words that name a town."""
        words = a.street.split(" ")
        names = self.registry.town_names(a.state)
        for n in range(min(4, len(words) - 1), 0, -1):
            candidate = " ".join(words[-n:])
            if norm(candidate) in names:
                a.town, a.street = candidate, " ".join(words[:-n])
                return self.registry.find_by_name(a.state, candidate)
        return []
