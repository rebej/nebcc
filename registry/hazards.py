"""
Hazard overlays: flood zone, ground snow load, wind speed, seismic
design category, climate zone and the other location-dependent design values.

- Flood zones and FIRM panels: FEMA National Flood Hazard Layer (public
  domain), downloaded once per town into downloads/_datasets/fema/ through the NFHL map
  service, stored in the content store, clipped to the town and loaded into
  PostGIS. A flood zone needs a point: the address lookup stops at the town,
  so without lat/lon the answer lists the zones mapped in the town instead.
- Design values: curated per town in registry/data/hazards.toml, each with
  the code or standard it is for, a source and a verification level.
"""

from __future__ import annotations

import http.client
import json
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path


from corpus.content_store import ContentStore
from database.connection import tuple_cursor

ROOT = Path(__file__).resolve().parent.parent
HAZARDS = Path(__file__).resolve().parent / "data" / "hazards.toml"
FEMA_DIR = ROOT / "downloads" / "_datasets" / "fema"
NFHL = "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer"
NFHL_LICENCE = "Public domain, FEMA National Flood Hazard Layer"
LAYERS = {
    "zones": (28, "DFIRM_ID,FLD_ZONE,ZONE_SUBTY,SFHA_TF,STATIC_BFE"),
    "panels": (3, "DFIRM_ID,FIRM_PAN,EFF_DATE,PANEL_TYP"),
}
PAGE = 100  # larger pages of detailed polygons time out on FEMA's side (HTTP 500)


# ---------------------------------------------------------------- download


def _bbox(conn, town_id: str) -> tuple[float, float, float, float]:
    with tuple_cursor(conn) as cur:
        cur.execute(
            "SELECT ST_XMin(geometry), ST_YMin(geometry), ST_XMax(geometry), ST_YMax(geometry) "
            "FROM jurisdiction WHERE id = %s AND type <> 'state'",
            (town_id,),
        )
        row = cur.fetchone()
    if row is None:
        raise ValueError(f"unknown town {town_id}")
    return row


def _query(layer: int, fields: str, bbox, offset: int, count: int = PAGE, generalize: float | None = None) -> dict:
    params = {
        "geometry": ",".join(f"{v:.6f}" for v in bbox),
        "geometryType": "esriGeometryEnvelope",
        "inSR": 4326,
        "outSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": fields,
        "returnGeometry": "true",
        "orderByFields": "OBJECTID",
        "resultOffset": offset,
        "resultRecordCount": count,
        "f": "geojson",
    }
    if generalize:
        params["maxAllowableOffset"] = generalize
    req = urllib.request.Request(f"{NFHL}/{layer}/query", data=urllib.parse.urlencode(params).encode())
    http_500 = 0
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            # A repeated 500 means the request is too heavy: let the caller shrink it.
            http_500 += 1
            if e.code < 500 or http_500 == 2:
                raise
            time.sleep(5)
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):
            # Resets and timeouts: FEMA throttling or a dropped connection; back off and retry.
            if attempt == 5:
                raise
            time.sleep(10 * (attempt + 1))


GENERALIZE = 0.00001  # degrees, about 1 m: only for single features FEMA cannot return whole


def _page(layer: int, fields: str, bbox, offset: int, log=print) -> list:
    """One page of features. FEMA times out (HTTP 500) on large polygons: shrink the page, and as a last
    resort fetch a single feature with about 1 m of simplification."""
    for count in (PAGE, 20, 1):
        try:
            return _query(layer, fields, bbox, offset, count).get("features", [])
        except urllib.error.HTTPError as e:
            if e.code < 500:
                raise
    log(f"  feature at offset {offset} of layer {layer} fetched simplified to about 1 m")
    return _query(layer, fields, bbox, offset, 1, GENERALIZE).get("features", [])


def fetch_town(conn, town_id: str, directory: Path = FEMA_DIR, store: ContentStore | None = None, log=print):
    """Download the NFHL zones and panels around a town (once), store them and record provenance."""
    store = store or ContentStore()
    directory.mkdir(parents=True, exist_ok=True)
    bbox = _bbox(conn, town_id)
    out = {}
    for kind, (layer, fields) in LAYERS.items():
        path = directory / f"{town_id}-{kind}.geojson"
        if not path.exists():
            log(f"downloading NFHL layer {layer} ({kind}) for {town_id}")
            features, offset = [], 0
            while True:
                try:
                    page = _page(layer, fields, bbox, offset, log)
                except urllib.error.HTTPError as e:
                    raise RuntimeError(f"NFHL layer {layer} for {town_id} failed at offset {offset}: {e}") from e
                features += page
                if not page:
                    break
                offset += len(page)
            tmp = path.with_suffix(".part")
            tmp.write_text(json.dumps({"type": "FeatureCollection", "features": features}))
            tmp.rename(path)
        digest = store.put(path)
        retrieved = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        with tuple_cursor(conn) as cur:
            cur.execute(
                """INSERT INTO source_file (digest, filename, size_bytes, origin_url, licence_note, retrieved_at)
                   VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (digest) DO NOTHING""",
                (digest, f"fema/{path.name}", path.stat().st_size, f"{NFHL}/{layer}/query", NFHL_LICENCE, retrieved),
            )
        out[kind] = (path, digest)
    return out


# ---------------------------------------------------------------- load


def load_flood(conn, town_id: str, files: dict) -> dict[str, int]:
    """Replace the town's flood zones and panels with the downloaded ones, clipped to the town."""
    counts = {}
    with conn, tuple_cursor(conn) as cur:
        cur.execute("DELETE FROM flood_zone WHERE jurisdiction_id = %s", (town_id,))
        cur.execute("DELETE FROM firm_panel WHERE jurisdiction_id = %s", (town_id,))
        for kind, (path, digest) in files.items():
            n = 0
            for f in json.loads(path.read_text())["features"]:
                if not f.get("geometry"):
                    continue
                p = {k.upper(): v for k, v in f["properties"].items()}
                geom = json.dumps(f["geometry"])
                clip = """ST_Multi(ST_CollectionExtract(ST_MakeValid(ST_Intersection(
                              ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)),
                              (SELECT geometry FROM jurisdiction WHERE id = %s))), 3))"""
                if kind == "zones":
                    bfe = p.get("STATIC_BFE")
                    cur.execute(
                        f"""INSERT INTO flood_zone (jurisdiction_id, fld_zone, zone_subty, sfha, static_bfe, dfirm_id,
                                source_digest, geometry)
                            SELECT %s, %s, %s, %s, %s, %s, %s, g FROM (SELECT {clip} AS g) c
                            WHERE NOT ST_IsEmpty(g)""",
                        (town_id, p.get("FLD_ZONE") or "UNKNOWN", p.get("ZONE_SUBTY"), p.get("SFHA_TF") == "T",
                         bfe if bfe is not None and bfe > -9000 else None, p.get("DFIRM_ID"), digest, geom,
                         town_id),
                    )  # fmt: skip
                else:
                    eff = p.get("EFF_DATE")
                    eff = datetime.fromtimestamp(eff / 1000, timezone.utc).date() if isinstance(eff, int) else None
                    cur.execute(
                        f"""INSERT INTO firm_panel (jurisdiction_id, firm_pan, eff_date, panel_typ, source_digest,
                                geometry)
                            SELECT %s, %s, %s, %s, %s, g FROM (SELECT {clip} AS g) c WHERE NOT ST_IsEmpty(g)""",
                        (town_id, p.get("FIRM_PAN"), eff, p.get("PANEL_TYP"), digest, geom, town_id),
                    )
                n += cur.rowcount
            counts[kind] = n
    return counts


def load_values(conn, path: Path = HAZARDS) -> int:
    """Replace the curated design values with those in hazards.toml."""
    with open(path, "rb") as f:
        data = tomllib.load(f)
    rows = data.get("hazard", [])
    with conn, tuple_cursor(conn) as cur:
        cur.execute("DELETE FROM hazard_value")
        for h in rows:
            cur.execute(
                """INSERT INTO hazard_value (jurisdiction_id, attribute, value, unit, basis, source_url,
                       verification, notes) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (h["jurisdiction"], h["attribute"], str(h["value"]), h.get("unit"), h["basis"], h["source_url"],
                 h["verification"], h.get("notes")),
            )  # fmt: skip
    return len(rows)


def flood_towns(path: Path = HAZARDS) -> list[str]:
    with open(path, "rb") as f:
        return tomllib.load(f).get("flood", {}).get("towns", [])


def load_all(conn, log=print) -> None:
    for town in flood_towns():
        counts = load_flood(conn, town, fetch_town(conn, town, log=log))
        log(f"{town}: {counts['zones']} flood zone areas, {counts['panels']} FIRM panels")
    log(f"design values: {load_values(conn)}")


# ---------------------------------------------------------------- lookup


@dataclass
class HazardValue:
    attribute: str
    value: str
    unit: str | None
    basis: str
    source_url: str
    verification: str
    notes: str | None


@dataclass
class FloodResult:
    loaded: bool
    point: tuple[float, float] | None = None  # (lat, lon) asked about
    zone: str | None = None  # at the point
    zone_subtype: str | None = None
    sfha: bool | None = None
    base_flood_elevation: float | None = None
    firm_panel: str | None = None
    firm_effective: str | None = None
    zones_in_town: dict[str, float] = field(default_factory=dict)  # zone -> share of town area
    sfha_share: float | None = None
    note: str = ""


@dataclass
class Hazards:
    jurisdiction_id: str
    values: list[HazardValue]
    flood: FloodResult
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def hazards_for(conn, town_id: str, lat: float | None = None, lon: float | None = None) -> Hazards:
    with tuple_cursor(conn) as cur:
        cur.execute(
            """SELECT attribute, value, unit, basis, source_url, verification, notes FROM hazard_value
               WHERE jurisdiction_id = %s ORDER BY attribute""",
            (town_id,),
        )
        values = [HazardValue(*r) for r in cur.fetchall()]
    h = Hazards(town_id, values, _flood(conn, town_id, lat, lon))
    if not values:
        h.notes.append(f"No design values are recorded for {town_id}; ask the building official for the local "
                       "climatic and geographic design criteria (IRC Table R301.2).")  # fmt: skip
    return h


def _flood(conn, town_id: str, lat, lon) -> FloodResult:
    with tuple_cursor(conn) as cur:
        cur.execute("SELECT count(*) FROM flood_zone WHERE jurisdiction_id = %s", (town_id,))
        if cur.fetchone()[0] == 0:
            return FloodResult(False, note="FEMA flood zones are not loaded for this town (loaded for Bedford, "
                               "Boston and Montpelier only); see https://msc.fema.gov for the flood map.")  # fmt: skip
        cur.execute(
            """WITH t AS (SELECT ST_Area(geometry::geography) AS a FROM jurisdiction WHERE id = %s)
               SELECT fld_zone, coalesce(zone_subty, ''), bool_or(sfha), sum(ST_Area(geometry::geography)) / t.a
               FROM flood_zone, t WHERE jurisdiction_id = %s GROUP BY 1, 2, t.a ORDER BY 4 DESC""",
            (town_id, town_id),
        )
        rows = cur.fetchall()
        res = FloodResult(True)
        for zone, sub, _, share in rows:
            label = f"{zone} ({sub.lower()})" if sub else zone
            res.zones_in_town[label] = round(share, 4)
        res.sfha_share = round(sum(share for _, _, sfha, share in rows if sfha), 4)
        unmapped = 1 - sum(share for *_, share in rows)
        if unmapped > 0.01:
            # Census town boundaries include water (Boston Harbor) that the NFHL does not always map.
            res.zones_in_town["not mapped in the NFHL (mostly open water in the Census boundary)"] = round(unmapped, 4)
        if lat is None or lon is None:
            res.note = ("A flood zone depends on the exact location: give lat/lon for the zone at a site. "
                        "Shares are of the town's area, from FEMA's NFHL.")  # fmt: skip
            return res
        res.point = (lat, lon)
        pt = "ST_SetSRID(ST_MakePoint(%s, %s), 4326)"
        # FEMA maps are per county (DFIRM id = state FIPS + county FIPS + 'C'); neighbouring counties' panels
        # overlap the town near the line, so prefer the town's own county study.
        cur.execute("SELECT left(geoid, 2) || county_fips || 'C' FROM jurisdiction WHERE id = %s", (town_id,))
        dfirm = cur.fetchone()[0]
        cur.execute(
            f"""SELECT fld_zone, zone_subty, sfha, static_bfe FROM flood_zone
                WHERE jurisdiction_id = %s AND ST_Covers(geometry, {pt})
                ORDER BY dfirm_id = %s DESC, sfha DESC, static_bfe DESC NULLS LAST LIMIT 1""",
            (town_id, lon, lat, dfirm),
        )
        z = cur.fetchone()
        cur.execute(
            f"""SELECT firm_pan, eff_date FROM firm_panel WHERE jurisdiction_id = %s AND ST_Covers(geometry, {pt})
                ORDER BY left(firm_pan, 6) = %s DESC, eff_date DESC NULLS LAST LIMIT 1""",
            (town_id, lon, lat, dfirm),
        )
        p = cur.fetchone()
    if z:
        res.zone, res.zone_subtype, res.sfha, res.base_flood_elevation = z
    if p:
        res.firm_panel, res.firm_effective = p[0], p[1].isoformat() if p[1] else None
    if not z:
        res.note = ("No mapped flood zone at this point in FEMA's NFHL (the point may be outside the town, or the "
                    "area unmapped). Check https://msc.fema.gov.")  # fmt: skip
    else:
        res.note = (
            "From FEMA's NFHL; the FIRM panel and a Letter of Map Change can override it. Confirm at msc.fema.gov."
        )
    return res
