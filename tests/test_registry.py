"""
Registry tests. Unit tests run anywhere; integration tests need the
database loaded (`just db-up && just registry-load`) and skip otherwise.
"""

from datetime import date

import pytest

from conftest import connect_or_skip

from registry.address_lookup import parse_address
from registry.adoption_records import Adoption
from registry.jurisdiction import Jurisdiction, PrecedenceModel
from registry.names import norm, parse_state
from registry.resolver import _apply

# ------------------------------------------------------------------ unit


@pytest.mark.parametrize(
    "text, street, town, state, zip_",
    [
        ("15 Jenkins Rd, Bedford, NH 03110", "15 Jenkins Rd", "Bedford", "NH", "03110"),
        ("1 Main St, Boston, Massachusetts", "1 Main St", "Boston", "MA", None),
        ("39 Main St, Montpelier VT 05602-1234", "39 Main St", "Montpelier", "VT", "05602"),
        ("Apt 2, 5 Elm St, St. Albans, Vermont", "Apt 2, 5 Elm St", "St. Albans", "VT", None),
        ("12 Main St Bedford NH", "12 Main St Bedford", None, "NH", None),
        ("Portland, ME", None, "Portland", "ME", None),
    ],
)
def test_parse_address(text, street, town, state, zip_):
    a = parse_address(text)
    assert (a.street, a.town, a.state, a.zip) == (street, town, state, zip_)


def test_parse_address_outside_new_england_has_no_state():
    a = parse_address("1 Main St, Albany, NY 12207")
    assert a.state is None and a.zip == "12207"


def test_names():
    assert norm("St. Albans") == norm("Saint Albans") == "st albans"
    assert norm("Manchester-by-the-Sea") == "manchester by the sea"
    assert [parse_state(t) for t in ["NH", "n.h.", "New Hampshire", "Mass", "NY"]] == ["NH", "NH", "NH", "MA", None]


def _adoption(applies_to=None):
    return Adoption(
        "k",
        "ME",
        "IBC-2021",
        "International Building Code",
        "2021",
        "building",
        "MUBEC",
        date(2025, 4, 7),
        None,
        None,
        applies_to,
        None,
        "https://example.org",
        "primary",
        None,
    )


def _town(pop):
    return Jurisdiction("ME-X", "X", "town", "ME", "ME", population=pop, population_year=2025)


@pytest.mark.parametrize("pop, status", [(4001, "applies"), (4000, "not-required"), (120, "not-required")])
def test_threshold_is_strictly_more_than(pop, status):
    c = _apply(PrecedenceModel.THRESHOLD, {"population_threshold": 4000}, _adoption(), "state", _town(pop))
    assert c.status == status


def test_partial_scope_and_town_local_option():
    c = _apply(PrecedenceModel.PARTIAL, {}, _adoption("Public buildings only"), "state", _town(5000))
    assert (c.status, c.reason) == ("applies-limited", "Public buildings only")
    c = _apply(PrecedenceModel.UNIFORM, {}, _adoption(), "town", _town(5000))
    assert c.status == "applies" and "local option" in c.reason


def test_adoption_in_force_window():
    a = _adoption()
    a.in_force_end = date(2026, 7, 1)
    assert a.in_force(date(2025, 4, 7)) and a.in_force(date(2026, 6, 30))
    assert not a.in_force(date(2025, 4, 6)) and not a.in_force(date(2026, 7, 1))


# ------------------------------------------------------------------ integration


@pytest.fixture(scope="module")
def reg():
    from registry.jurisdiction import JurisdictionRegistry

    conn = connect_or_skip("zcta_town")
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM jurisdiction WHERE type = 'town'")
        if cur.fetchone()["n"] < 1000:
            pytest.skip("registry not loaded (just registry-load)")
    yield JurisdictionRegistry(conn)
    conn.close()


def resolve(reg, *args, **kw):
    from registry.resolver import resolve as do_resolve

    return do_resolve(*args, registry=reg, **kw)


@pytest.mark.parametrize(
    "address, chain, model",
    [
        ("15 Jenkins Rd, Bedford, NH 03110", ["NH", "NH-BEDFORD"], PrecedenceModel.FLOOR),
        ("1 City Hall Square, Boston, MA 02201", ["MA", "MA-BOSTON"], PrecedenceModel.UNIFORM),
        ("39 Main St, Montpelier, VT 05602", ["VT", "VT-MONTPELIER"], PrecedenceModel.PARTIAL),
    ],
)
def test_example_towns_resolve(reg, address, chain, model):
    res = resolve(reg, address, as_of=date(2026, 12, 10))
    assert [j.id for j in res.chain] == chain
    assert res.chain[0].precedence.model is model
    assert res.codes, "at least one code in force"
    assert all(c.adoption.source_url.startswith("https://") for c in res.codes)


def test_every_state_record_cites_source(reg):
    for st in ["CT", "ME", "MA", "NH", "RI", "VT"]:
        p = reg.get_jurisdiction(st).precedence
        assert p is not None, st
        assert p.source_url.startswith("https://") and p.citation and p.verification, st
    with reg.conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM adoption WHERE expired_at IS NULL AND source_url IS NULL")
        assert cur.fetchone()["n"] == 0


def test_same_name_in_two_states(reg):
    nh = resolve(reg, "1 Main St, Bedford, NH")
    ma = resolve(reg, "1 Main St, Bedford, MA")
    assert nh.chain[-1].id == "NH-BEDFORD" and ma.chain[-1].id == "MA-BEDFORD"


def test_village_placed_by_zip(reg):
    res = resolve(reg, "5 Adams St, Dorchester, MA 02124")
    assert res.chain[-1].id == "MA-BOSTON" and res.match.method == "zip"


def test_city_and_town_with_same_name_is_ambiguous(reg):
    res = resolve(reg, "1 Main St, Barre, VT")
    assert not res.resolved
    assert {t.id for t in res.match.candidates} == {"VT-BARRE-CITY", "VT-BARRE-TOWN"}


def test_permit_date_picks_edition(reg):
    def editions(d):
        return {c.adoption.document_id for c in resolve(reg, "1 Main St, Bedford, NH", as_of=d).codes}

    assert editions(date(2024, 3, 1)) == {"IBC-2018", "IRC-2018", "IECC-2018"}
    assert editions(date(2025, 3, 1)) == {"IBC-2021", "IRC-2021", "IECC-2018"}
    # RSA 155-A:2 I concurrency: the 2021 codes may still be chosen through 2026-12-31.
    # The town's zoning ordinance is recorded from its last amendment, 2026-03-10.
    zoning = {"NH-BEDFORD-ZONING"}
    assert editions(date(2026, 12, 10)) == {"IBC-2021", "IRC-2021", "IBC-2024", "IRC-2024", "IECC-2018"} | zoning
    assert editions(date(2027, 2, 1)) == {"IBC-2024", "IRC-2024", "IECC-2018"} | zoning


def test_point_in_polygon(reg):
    assert resolve(reg, lat=44.2601, lon=-72.5754).chain[-1].id == "VT-MONTPELIER"
    assert not resolve(reg, lat=42.6526, lon=-73.7562).resolved  # Albany, NY


def test_maine_threshold_uses_population(reg):
    small = resolve(reg, "1 Main St, Bristol, ME")
    big = resolve(reg, "1 Main St, Portland, ME")
    assert {c.status for c in small.codes if c.level == "state"} == {"not-required"}
    assert {c.status for c in big.codes if c.level == "state"} == {"applies"}


# ------------------------------------------------------------------ hazards


def test_hazard_values_file_is_cited():
    import tomllib

    from registry.hazards import HAZARDS

    data = tomllib.load(open(HAZARDS, "rb"))
    levels = {"primary", "primary-snippet", "secondary", "unverified"}
    seen = set()
    for h in data["hazard"]:
        assert h["source_url"].startswith("http") and h["basis"] and h["verification"] in levels, h
        assert (h["jurisdiction"], h["attribute"]) not in seen, h
        seen.add((h["jurisdiction"], h["attribute"]))
    assert set(data["flood"]["towns"]) == {"NH-BEDFORD", "MA-BOSTON", "VT-MONTPELIER"}


@pytest.fixture(scope="module")
def flood_loaded(reg):
    with reg.conn.cursor() as cur:
        cur.execute("SELECT count(DISTINCT jurisdiction_id) AS n FROM flood_zone")
        if cur.fetchone()["n"] < 2:
            pytest.skip("flood zones not loaded (just hazards-load)")
    return reg.conn


def test_flood_zone_at_a_point(flood_loaded):
    from registry.hazards import hazards_for

    h = hazards_for(flood_loaded, "NH-BEDFORD", 42.9388, -71.45897)  # on the Merrimack River floodway
    assert h.flood.zone == "AE" and h.flood.sfha and h.flood.firm_panel.startswith("33011C")
    assert h.flood.firm_effective == "2009-09-25"  # agrees with FEMA's Community Status Book value
    dry = hazards_for(flood_loaded, "NH-BEDFORD", 42.93988, -71.47609)
    assert dry.flood.zone == "X" and dry.flood.sfha is False


def test_town_hazards_without_a_point(flood_loaded):
    from registry.hazards import hazards_for

    h = hazards_for(flood_loaded, "NH-BEDFORD")
    values = {v.attribute: v.value for v in h.values}
    assert values["ground_snow_load"] == "70" and values["climate_zone"] == "5A"
    assert h.flood.loaded and h.flood.zone is None and "lat/lon" in h.flood.note
    assert 0 < h.flood.sfha_share < 0.5 and abs(sum(h.flood.zones_in_town.values()) - 1) < 0.02
    # A town with no hazard data loaded: no flood data and no design values, said plainly.
    other = hazards_for(flood_loaded, "NH-AMHERST")
    assert not other.flood.loaded and other.values == [] and other.notes


def test_boston_coastal_flood_and_county_panel(flood_loaded):
    from registry.hazards import hazards_for

    coast = hazards_for(flood_loaded, "MA-BOSTON", 42.36161, -71.04001)
    assert coast.flood.zone == "VE" and coast.flood.base_flood_elevation
    # Boston Common: a Middlesex County panel overlaps it, but Boston's own (Suffolk, 25025C) panel is used.
    common = hazards_for(flood_loaded, "MA-BOSTON", 42.3557, -71.0656)
    assert common.flood.zone == "X" and common.flood.firm_panel.startswith("25025C")
    town = hazards_for(flood_loaded, "MA-BOSTON").flood
    assert abs(sum(town.zones_in_town.values()) - 1) < 0.02
    assert any(z.startswith("not mapped") for z in town.zones_in_town)


# ------------------------------------------------------------------ zoning


@pytest.fixture(scope="module")
def zoning_loaded(reg):
    with reg.conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM zoning_district WHERE jurisdiction_id = 'NH-BEDFORD'")
        if cur.fetchone()["n"] == 0:
            pytest.skip("zoning maps not loaded (just zoning-load)")
    return reg.conn


def test_bedford_zoning_district_at_a_point(zoning_loaded):
    from registry.zoning import zoning_for

    centre = zoning_for(zoning_loaded, "NH-BEDFORD", 42.9465, -71.5155)
    assert centre.district == "RA" and centre.overlays == ["Historic District (overlay)"]
    river = zoning_for(zoning_loaded, "NH-BEDFORD", 42.9388, -71.45897)  # in the Merrimack River
    assert river.district is None and "No zoning district" in river.note
    town = zoning_for(zoning_loaded, "NH-BEDFORD")
    base = {k: v for k, v in town.districts_in_town.items() if "overlay" not in k.lower()}
    assert abs(sum(base.values()) - 1) < 0.01 and max(base, key=base.get).startswith("RA")
    assert not zoning_for(zoning_loaded, "NH-AMHERST").loaded


def test_boston_and_montpelier_zoning_at_a_point(zoning_loaded):
    from registry.zoning import zoning_for

    boston = zoning_for(zoning_loaded, "MA-BOSTON", 42.3497, -71.0786)  # Back Bay
    if not boston.loaded:
        pytest.skip("Boston zoning map not loaded (just zoning-load)")
    assert boston.district_label == "Boston Proper: B-6-90b [article: Underlying Zoning]"
    assert boston.overlays == ["Groundwater Conservation Overlay District"]
    assert zoning_for(zoning_loaded, "VT-MONTPELIER", 44.2623, -72.5809).district_label == "Urban Center 1"


def test_zoning_layer_names_and_labels():
    from registry.zoning import _name, label_for

    svc = "https://example.org/arcgis/rest/services/Overlays/FeatureServer"
    assert _name({"town": "MA-BOSTON", "url": f"{svc}/0"}) == "MA-BOSTON-Overlays.geojson"
    assert _name({"town": "MA-BOSTON", "url": f"{svc}/4"}) == "MA-BOSTON-Overlays-4.geojson"
    props = {"D": "Boston Proper", "S": "B-1", "A": None}
    assert label_for({"label_format": "{D}: {S} [article: {A}]"}, props, "x") == "Boston Proper: B-1 [article: ]"
    assert label_for({"label": "Fixed"}, props, "x") == "Fixed"
    assert label_for({"label_field": "S"}, props, "x") == "B-1"
    assert label_for({}, props, "x") == "x"


def test_zoning_is_town_only(reg):
    from corpus.snapshot_builder import CODE_TYPES, NoAdoptionRecord, plan_snapshot

    assert "zoning" not in CODE_TYPES  # not part of the statewide coverage sweep
    with pytest.raises(NoAdoptionRecord, match="loaded per town on demand"):
        plan_snapshot(reg.conn, "NH-AMHERST", "zoning", date(2026, 12, 10))
