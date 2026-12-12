"""
Load New England towns from public Census data into the jurisdiction table.

- Boundaries and identity: TIGER/Line county subdivisions (one row per town).
- Population: Census subcounty estimates (needed for Maine's threshold model).
- ZIP lookup: Census ZCTA to county subdivision relationship file.

Every dataset is downloaded once into downloads/_datasets/census/, added to the content
store, and recorded in source_file with its URL, retrieval date and licence.
Loading is idempotent: rows are upserted by id; curated state fields
(precedence model and citations) are never overwritten here.
"""

from __future__ import annotations

import csv
import tomllib
import urllib.request
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import shapefile
from shapely.geometry import MultiPolygon, Polygon, shape

from corpus.content_store import ContentStore

from .names import FIPS_TO_STATE, STATES, slug
from database.connection import tuple_cursor

ROOT = Path(__file__).resolve().parent.parent
DATASETS = ROOT / "sources" / "datasets.toml"
CENSUS_DIR = ROOT / "downloads" / "_datasets" / "census"

# TIGER county subdivision CLASSFP -> jurisdiction type. Z9 ("not defined",
# mostly water) is skipped.
CLASS_TYPES = {
    "C5": "city",
    "T1": "town",
    "T5": "town",
    "T9": "town",
    "Z1": "unorganized",  # gores, grants, purchases, locations, townships (NH, VT, ME)
    "Z2": "reservation",
    "Z3": "unorganized",  # Maine unorganized territories
}
LSAD_PLANTATION = "39"


@dataclass
class Dataset:
    id: str
    kind: str
    title: str
    url: str
    filename: str
    licence: str
    year: int | None = None

    def files(self) -> list[tuple[str, str]]:
        """(url, filename) pairs; per-state datasets expand {statefp}."""
        if "{statefp}" in self.url:
            return [
                (self.url.format(statefp=fips), self.filename.format(statefp=fips))
                for fips, _ in sorted(STATES.values())
            ]
        return [(self.url, self.filename)]


def load_datasets(path: Path = DATASETS) -> dict[str, Dataset]:
    with open(path, "rb") as f:
        return {d["id"]: Dataset(**d) for d in tomllib.load(f)["dataset"]}


def fetch(conn, ds: Dataset, directory: Path = CENSUS_DIR, store: ContentStore | None = None, log=print) -> list[Path]:
    """Download missing files, store them by SHA-256 and record their provenance."""
    store = store or ContentStore()
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for url, filename in ds.files():
        path = directory / filename
        if not path.exists():
            log(f"downloading {url}")
            tmp = path.with_suffix(path.suffix + ".part")
            with urllib.request.urlopen(url, timeout=120) as resp, open(tmp, "wb") as out:
                while chunk := resp.read(1 << 20):
                    out.write(chunk)
            tmp.rename(path)
        retrieved = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        digest = store.put(path)
        with tuple_cursor(conn) as cur:
            cur.execute(
                """INSERT INTO source_file (digest, filename, size_bytes, origin_url, licence_note, retrieved_at)
                   VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (digest) DO NOTHING""",
                (digest, filename, path.stat().st_size, url, ds.licence, retrieved),
            )
        paths.append(path)
    return paths


@dataclass
class Town:
    id: str
    name: str
    census_name: str
    type: str
    state: str
    geoid: str
    county_fips: str
    geometry: MultiPolygon


def read_towns(zip_paths: list[Path]) -> list[Town]:
    """Parse TIGER county subdivision shapefiles into towns with unique ids."""
    raw = []
    for path in zip_paths:
        reader = shapefile.Reader(str(path))
        for sr in reader.iterShapeRecords():
            rec = sr.record.as_dict()
            if rec["CLASSFP"] not in CLASS_TYPES or rec["COUSUBFP"] == "00000":
                continue
            kind = "plantation" if rec["LSAD"] == LSAD_PLANTATION else CLASS_TYPES[rec["CLASSFP"]]
            geom = shape(sr.shape.__geo_interface__)
            if isinstance(geom, Polygon):
                geom = MultiPolygon([geom])
            raw.append((rec, kind, geom))

    # Ids are STATE-NAME; names repeated in a state (Barre city / Barre town)
    # use the Census name with its type, and the county if still ambiguous.
    def key(rec, level):
        st = FIPS_TO_STATE[rec["STATEFP"]]
        if level == 0:
            return f"{st}-{slug(rec['NAME'])}"
        if level == 1:
            return f"{st}-{slug(rec['NAMELSAD'])}"
        return f"{st}-{slug(rec['NAMELSAD'])}-{rec['COUNTYFP']}"

    ids = {}
    for level in range(3):
        counts = Counter(key(rec, level) for rec, _, _ in raw if rec["GEOID"] not in ids)
        for rec, _, _ in raw:
            if rec["GEOID"] not in ids and counts[key(rec, level)] == 1:
                ids[rec["GEOID"]] = key(rec, level)

    # A town split across counties (rare, e.g. a reservation) keeps one row per
    # GEOID; merge any that still collide by id.
    towns: dict[str, Town] = {}
    for rec, kind, geom in raw:
        tid = ids.get(rec["GEOID"]) or key(rec, 2)
        if tid in towns:
            towns[tid].geometry = MultiPolygon(list(towns[tid].geometry.geoms) + list(geom.geoms))
            continue
        towns[tid] = Town(
            id=tid,
            name=rec["NAME"],
            census_name=rec["NAMELSAD"],
            type=kind,
            state=FIPS_TO_STATE[rec["STATEFP"]],
            geoid=rec["GEOID"],
            county_fips=rec["COUNTYFP"],
            geometry=geom,
        )
    return list(towns.values())


def upsert_states(conn) -> None:
    with tuple_cursor(conn) as cur:
        for st, (fips, name) in STATES.items():
            cur.execute(
                """INSERT INTO jurisdiction (id, name, type, state, geoid, source_url)
                   VALUES (%s, %s, 'state', %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, geoid = EXCLUDED.geoid""",
                (st, name, st, fips, None),
            )


def upsert_towns(conn, towns: list[Town], source_url: str) -> None:
    with tuple_cursor(conn) as cur:
        for t in towns:
            cur.execute(
                """INSERT INTO jurisdiction
                       (id, name, type, parent_id, state, geoid, census_name, county_fips, geometry, source_url)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                           ST_Transform(ST_SetSRID(ST_GeomFromWKB(%s), 4269), 4326), %s)
                   ON CONFLICT (id) DO UPDATE SET
                       name = EXCLUDED.name, type = EXCLUDED.type, geoid = EXCLUDED.geoid,
                       census_name = EXCLUDED.census_name, county_fips = EXCLUDED.county_fips,
                       geometry = EXCLUDED.geometry, source_url = EXCLUDED.source_url""",
                (
                    t.id,
                    t.name,
                    t.type,
                    t.state,
                    t.state,
                    t.geoid,
                    t.census_name,
                    t.county_fips,
                    t.geometry.wkb,
                    source_url.format(statefp=STATES[t.state][0]),
                ),
            )
        # State outline = union of its towns.
        cur.execute("""UPDATE jurisdiction s SET geometry = u.g FROM (
                   SELECT parent_id, ST_Multi(ST_Union(geometry)) AS g FROM jurisdiction
                   WHERE type <> 'state' GROUP BY parent_id) u
               WHERE s.id = u.parent_id""")


def load_population(conn, csv_path: Path, year: int) -> int:
    col = f"POPESTIMATE{year}"
    by_geoid = {}
    with open(csv_path, encoding="latin-1", newline="") as f:
        for row in csv.DictReader(f):
            if row["SUMLEV"] == "061" and row["STATE"] in FIPS_TO_STATE:
                by_geoid[row["STATE"] + row["COUNTY"] + row["COUSUB"]] = int(row[col])
    with tuple_cursor(conn) as cur:
        cur.execute("SELECT id, geoid FROM jurisdiction WHERE type <> 'state'")
        rows = [(by_geoid[g], year, jid) for jid, g in cur.fetchall() if g in by_geoid]
        cur.executemany("UPDATE jurisdiction SET population = %s, population_year = %s WHERE id = %s", rows)
    return len(rows)


def load_zcta(conn, rel_path: Path) -> int:
    """Map ZIPs to towns by (state, Census name): CT town GEOIDs changed in 2022."""
    with tuple_cursor(conn) as cur:
        cur.execute("SELECT state, census_name, id FROM jurisdiction WHERE type <> 'state'")
        by_name = {(st, cn): jid for st, cn, jid in cur.fetchall()}
        rows = {}
        with open(rel_path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f, delimiter="|"):
                zcta, geoid = row["GEOID_ZCTA5_20"], row["GEOID_COUSUB_20"]
                st = FIPS_TO_STATE.get(geoid[:2])
                if not zcta or not st:
                    continue
                jid = by_name.get((st, row["NAMELSAD_COUSUB_20"]))
                land = int(row["AREALAND_PART"] or 0)
                if jid and land > 0:
                    rows[(zcta, jid)] = rows.get((zcta, jid), 0) + land
        cur.execute("DELETE FROM zcta_town")
        cur.executemany(
            "INSERT INTO zcta_town (zcta, jurisdiction_id, land_m2) VALUES (%s, %s, %s)",
            [(z, j, land) for (z, j), land in rows.items()],
        )
    return len(rows)


def load_all(conn, log=print) -> dict[str, int]:
    ds = load_datasets()
    with conn:
        cousub = fetch(conn, ds["tiger-cousub-2025"], log=log)
        towns = read_towns(cousub)
        upsert_states(conn)
        upsert_towns(conn, towns, ds["tiger-cousub-2025"].url)
        log(f"towns: {len(towns)}")
        pop = ds["popest-sub-2025"]
        n_pop = load_population(conn, fetch(conn, pop, log=log)[0], pop.year)
        log(f"population: {n_pop} towns")
        n_zip = load_zcta(conn, fetch(conn, ds["zcta-cousub-2020"], log=log)[0])
        log(f"zip-town pairs: {n_zip}")
    return {"towns": len(towns), "population": n_pop, "zcta": n_zip}
