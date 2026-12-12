"""
Registry: New England towns, address lookup, precedence models and code adoptions.

Data lives in Postgres (see database/migrations). Load it with `just registry-load`.
"""

from .address_lookup import AddressLookup, parse_address
from .adoption_records import AdoptionRegistry
from .jurisdiction import JurisdictionRegistry, PrecedenceModel
from .resolver import resolve

__all__ = ["AddressLookup", "AdoptionRegistry", "JurisdictionRegistry", "PrecedenceModel", "parse_address", "resolve"]
