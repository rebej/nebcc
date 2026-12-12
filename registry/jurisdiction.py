"""Jurisdictions: states and towns, their chain and precedence model."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .names import norm


class PrecedenceModel(Enum):
    """How a state's code combines with local codes (docs/registry.md, Precedence models)."""

    UNIFORM = "uniform"  # state code as written; towns cannot amend technical provisions
    FLOOR = "floor"  # state code is the minimum; towns may add (NH: administrative only)
    THRESHOLD = "threshold"  # state code enforced only above a town population threshold
    PARTIAL = "partial"  # no general code for some building classes


@dataclass
class Precedence:
    model: PrecedenceModel
    citation: str
    source_url: str
    verification: str
    quote: str | None = None
    notes: str | None = None
    params: dict = field(default_factory=dict)


@dataclass
class Jurisdiction:
    id: str
    name: str
    type: str
    state: str
    parent_id: str | None
    census_name: str | None = None
    geoid: str | None = None
    population: int | None = None
    population_year: int | None = None
    source_url: str | None = None
    precedence: Precedence | None = None
    local_notes: str | None = None
    local_source_url: str | None = None
    local_verification: str | None = None

    @classmethod
    def from_row(cls, r: dict) -> "Jurisdiction":
        prec = None
        if r.get("precedence_model"):
            prec = Precedence(
                model=PrecedenceModel(r["precedence_model"]),
                citation=r["precedence_citation"],
                source_url=r["precedence_source_url"],
                verification=r["precedence_verification"],
                quote=r["precedence_quote"],
                notes=r["precedence_notes"],
                params=r["precedence_params"] or {},
            )
        return cls(
            id=r["id"],
            name=r["name"],
            type=r["type"],
            state=r["state"],
            parent_id=r["parent_id"],
            census_name=r["census_name"],
            geoid=r["geoid"],
            population=r["population"],
            population_year=r["population_year"],
            source_url=r["source_url"],
            precedence=prec,
            local_notes=r["local_notes"],
            local_source_url=r["local_source_url"],
            local_verification=r["local_verification"],
        )


_COLUMNS = """id, name, type, state, parent_id, census_name, geoid, population, population_year, source_url,
    precedence_model, precedence_citation, precedence_source_url, precedence_verification, precedence_quote,
    precedence_notes, precedence_params, local_notes, local_source_url, local_verification"""


class JurisdictionRegistry:
    """Read access to the jurisdiction table. Connects lazily from DATABASE_URL if no conn is given."""

    def __init__(self, conn=None):
        self._conn = conn
        self._names: dict[str, dict[str, list[str]]] = {}

    @property
    def conn(self):
        if self._conn is None:
            from database.connection import connect

            self._conn = connect()
        return self._conn

    def _query(self, sql: str, args=()) -> list[Jurisdiction]:
        with self.conn.cursor() as cur:
            cur.execute(f"SELECT {_COLUMNS} FROM jurisdiction {sql}", args)
            return [Jurisdiction.from_row(r) for r in cur.fetchall()]

    def get_jurisdiction(self, jurisdiction_id: str) -> Jurisdiction | None:
        rows = self._query("WHERE id = %s", (jurisdiction_id,))
        return rows[0] if rows else None

    def get_chain(self, jurisdiction_id: str) -> list[Jurisdiction]:
        """State first, then town."""
        chain = []
        j = self.get_jurisdiction(jurisdiction_id)
        while j is not None:
            chain.insert(0, j)
            j = self.get_jurisdiction(j.parent_id) if j.parent_id else None
        return chain

    def get_precedence_model(self, jurisdiction_id: str) -> PrecedenceModel | None:
        chain = self.get_chain(jurisdiction_id)
        return chain[0].precedence.model if chain and chain[0].precedence else None

    def find_by_name(self, state: str, name: str) -> list[Jurisdiction]:
        """Towns in a state whose name matches, ignoring case, punctuation and Saint/St."""
        if state not in self._names:
            index: dict[str, list[str]] = {}
            with self.conn.cursor() as cur:
                cur.execute("SELECT id, name FROM jurisdiction WHERE state = %s AND type <> 'state'", (state,))
                for r in cur.fetchall():
                    index.setdefault(norm(r["name"]), []).append(r["id"])
            self._names[state] = index
        ids = self._names[state].get(norm(name), [])
        return [self.get_jurisdiction(i) for i in sorted(ids)]

    def town_names(self, state: str) -> set[str]:
        self.find_by_name(state, "")
        return set(self._names[state])

    def containing_point(self, lat: float, lon: float) -> Jurisdiction | None:
        rows = self._query(
            "WHERE type <> 'state' AND ST_Contains(geometry, ST_SetSRID(ST_MakePoint(%s, %s), 4326))", (lon, lat)
        )
        return rows[0] if rows else None

    def towns_for_zip(self, zcta: str) -> list[tuple[Jurisdiction, float]]:
        """Towns overlapping a ZIP (Census ZCTA), with each one's share of the ZIP's land area."""
        with self.conn.cursor() as cur:
            cur.execute(
                """SELECT jurisdiction_id, land_m2::float / sum(land_m2) OVER () AS share
                   FROM zcta_town WHERE zcta = %s ORDER BY land_m2 DESC""",
                (zcta,),
            )
            rows = cur.fetchall()
        return [(self.get_jurisdiction(r["jurisdiction_id"]), r["share"]) for r in rows]
