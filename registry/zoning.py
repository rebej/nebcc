"""
Zoning, on demand per town.

- District maps: the town's public ArcGIS feature services, listed in
  registry/data/zoning.toml, downloaded once into downloads/_datasets/zoning-maps/, stored in
  the content store and loaded into PostGIS. A district needs a point (the
  address lookup stops at the town); without one the answer lists the districts
  in the town.
- Ordinance text: a town-adopted corpus document of code type "zoning"
  (records.toml), searched through a snapshot like the building codes.
"""

from __future__ import annotations

import json
import tomllib
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path


from corpus.content_store import ContentStore
from database.connection import tuple_cursor

ROOT = Path(__file__).resolve().parent.parent
ZONING = Path(__file__).resolve().parent / "data" / "zoning.toml"
ZONING_DIR = ROOT / "downloads" / "_datasets" / "zoning-maps"


def layers(path: Path = ZONING) -> list[dict]:
    with open(path, "rb") as f:
        return tomllib.load(f).get("layer", [])


def _name(layer: dict) -> str:
    """Town, service and (when not 0) layer id: several layers of one service get their own files."""
    parts = layer["url"].rstrip("/").split("/")
    return f"{layer['town']}-{parts[-3]}" + (f"-{parts[-1]}" if parts[-1] != "0" else "") + ".geojson"


def _query_all(url: str, page: int = 1000) -> dict:
    """All features of a layer as one GeoJSON collection, in pages (services cap a query at maxRecordCount)."""
    features: list = []
    while True:
        params = {"where": "1=1", "outFields": "*", "outSR": 4326, "returnGeometry": "true", "f": "geojson",
                  "resultOffset": len(features), "resultRecordCount": page}  # fmt: skip
        with urllib.request.urlopen(f"{url}/query?{urllib.parse.urlencode(params)}", timeout=120) as resp:
            data = json.load(resp)
        if "error" in data:
            raise RuntimeError(f"{url}: {data['error']}")
        batch = data.get("features", [])
        features += batch
        more = data.get("exceededTransferLimit") or (data.get("properties") or {}).get("exceededTransferLimit")
        if not batch or not more:
            return {"type": "FeatureCollection", "features": features}


def label_for(layer: dict, props: dict, code: str) -> str:
    """A fixed label, a format over the feature's fields, or one field; the code when none is set."""
    if layer.get("label"):
        return layer["label"]
    if layer.get("label_format"):
        return layer["label_format"].format_map({k: ("" if v is None else v) for k, v in props.items()}).strip()
    return (props.get(layer["label_field"]) if layer.get("label_field") else None) or code


def fetch_layer(conn, layer: dict, directory: Path = ZONING_DIR, store: ContentStore | None = None, log=print):
    """Download one layer as GeoJSON (once), store it and record its provenance."""
    store = store or ContentStore()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / _name(layer)
    if not path.exists():
        log(f"downloading {layer['url']}")
        data = _query_all(layer["url"])
        tmp = path.with_suffix(".part")
        tmp.write_text(json.dumps(data))
        tmp.rename(path)
    digest = store.put(path)
    retrieved = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    with tuple_cursor(conn) as cur:
        cur.execute(
            """INSERT INTO source_file (digest, filename, size_bytes, origin_url, licence_note, retrieved_at)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (digest) DO NOTHING""",
            (digest, f"zoning/{path.name}", path.stat().st_size, layer["url"], layer["licence"], retrieved),
        )
    return path, digest


def load_town(conn, town: str, log=print) -> int:
    """Replace a town's districts with its layers from zoning.toml."""
    town_layers = [lay for lay in layers() if lay["town"] == town]
    if not town_layers:
        raise ValueError(f"no zoning layers for {town} in {ZONING}")
    fetched = [(lay, *fetch_layer(conn, lay, log=log)) for lay in town_layers]
    n = 0
    with conn, tuple_cursor(conn) as cur:
        cur.execute("DELETE FROM zoning_district WHERE jurisdiction_id = %s", (town,))
        for lay, path, digest in fetched:
            for f in json.loads(path.read_text())["features"]:
                props = f.get("properties") or {}
                code = str(lay.get("district") or props.get(lay["code_field"]) or "").strip()
                if not f.get("geometry") or not code or code in lay.get("skip", []):
                    continue
                label = label_for(lay, props, code)
                cur.execute(
                    """INSERT INTO zoning_district (jurisdiction_id, district, label, overlay, source_url,
                           source_digest, geometry)
                       VALUES (%s, %s, %s, %s, %s, %s,
                               ST_Multi(ST_CollectionExtract(ST_MakeValid(
                                   ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)), 3)))""",
                    (town, code, label, bool(lay.get("overlay")), lay["url"], digest, json.dumps(f["geometry"])),
                )
                n += 1
    return n


def load_all(conn, log=print) -> None:
    for town in sorted({lay["town"] for lay in layers()}):
        log(f"{town}: {load_town(conn, town, log)} zoning areas")


# ---------------------------------------------------------------- lookup


@dataclass
class Zoning:
    jurisdiction_id: str
    loaded: bool
    point: tuple[float, float] | None = None
    district: str | None = None  # base district at the point
    district_label: str | None = None
    overlays: list[str] = field(default_factory=list)  # overlay districts at the point
    districts_in_town: dict[str, float] = field(default_factory=dict)  # label -> share of the mapped area
    map_notes: list[str] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def zoning_for(conn, town: str, lat: float | None = None, lon: float | None = None) -> Zoning:
    town_layers = [lay for lay in layers() if lay["town"] == town]
    with tuple_cursor(conn) as cur:
        cur.execute("SELECT count(*) FROM zoning_district WHERE jurisdiction_id = %s", (town,))
        if cur.fetchone()[0] == 0:
            note = ("No zoning map is loaded for this town (zoning is loaded on demand; loaded for Bedford, "
                    "Boston and Montpelier). Ask the town's planning or zoning office.")  # fmt: skip
            return Zoning(town, False, note=note)
        z = Zoning(town, True, map_notes=[lay["notes"] for lay in town_layers if lay.get("notes")])
        cur.execute(
            """WITH a AS (SELECT label, overlay, ST_Area(geometry::geography) AS m2 FROM zoning_district
                          WHERE jurisdiction_id = %s)
               SELECT label, overlay, sum(m2) / (SELECT sum(m2) FROM a WHERE NOT overlay) FROM a
               GROUP BY 1, 2 ORDER BY 2, 3 DESC""",
            (town,),
        )
        for label, overlay, share in cur.fetchall():
            z.districts_in_town[label + (" [overlay]" if overlay and "overlay" not in label.lower() else "")] = round(
                share, 4
            )
        if lat is None or lon is None:
            z.note = ("A zoning district depends on the lot: give lat/lon for the district at a site. Shares are "
                      "of the mapped area.")  # fmt: skip
            return z
        z.point = (lat, lon)
        cur.execute(
            """SELECT district, label, overlay FROM zoning_district
               WHERE jurisdiction_id = %s AND ST_Covers(geometry, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
               ORDER BY overlay, district""",
            (town, lon, lat),
        )
        rows = cur.fetchall()
    base = [r for r in rows if not r[2]]
    if base:
        z.district, z.district_label = base[0][0], base[0][1]
    z.overlays = [r[1] for r in rows if r[2]]
    if len(base) > 1:
        z.note = "The point is on a boundary between districts " + ", ".join(r[0] for r in base) + "; check the lot."
    elif not base:
        z.note = "No zoning district is mapped at this point (it may be in the river or outside the town)."
    else:
        z.note = "From the town's zoning map; confirm the lot's district with the planning office."
    return z
