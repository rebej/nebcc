"""The six MCP tools over real stdio, as an MCP client sees them. Needs the database and the Bedford data."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytest.importorskip("mcp")


def _db_ready():
    import psycopg2

    from database.connection import connect

    try:
        conn = connect()
    except psycopg2.OperationalError:  # not running; any other error fails loudly
        return False
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('snapshot') IS NOT NULL AS ok")
        if not cur.fetchone()["ok"]:
            return False
        cur.execute("SELECT count(*) AS n FROM snapshot WHERE jurisdiction_id = 'NH-BEDFORD'")
        return cur.fetchone()["n"] > 0


def run(calls):
    """Start the server over stdio, make the calls in order, return the results."""
    from mcp import Client, StdioServerParameters

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "mcp_server.server"], cwd=str(ROOT))
        out = []
        async with Client(params) as c:
            for name, args in calls:
                if name == "list_tools":
                    out.append([t.name for t in (await c.list_tools()).tools])
                    continue
                r = await c.call_tool(name, args)
                text = r.content[0].text if r.content else ""
                out.append({"error": text} if r.is_error else json.loads(text))
        return out

    return asyncio.run(go())


def test_six_tools_and_refusals():
    tools, bad_id, no_id, bad_type = run([
        ("list_tools", None),
        ("search_code", {"snapshot_id": 987654321, "query": "deck ledger"}),
        ("get_section", {"snapshot_id": 0, "section_number": "R507.9.1.3"}),
        ("resolve_address", {"address": "Bedford, NH", "project_type": "boat"}),
    ])  # fmt: skip
    assert sorted(tools) == sorted(["resolve_address", "search_code", "get_section", "list_controls", "get_control",
                                    "verify_quote"])  # fmt: skip
    assert "unknown snapshot_id" in bad_id["error"]
    assert "positive integer" in no_id["error"]
    assert "project_type" in bad_type["error"]


@pytest.mark.skipif(
    not _db_ready(),
    reason="Bedford snapshots not built (just snapshot NH-BEDFORD --code residential --date 2025-03-01)",
)
def test_bedford_deck_question_path_with_verified_citations():
    [res] = run([("resolve_address", {"address": "15 Jenkins Rd, Bedford, NH", "as_of": "2025-03-01",
                                      "project_type": "residential"})])  # fmt: skip
    assert res["resolved"] and [j["id"] for j in res["jurisdiction_chain"]] == ["NH", "NH-BEDFORD"]
    assert res["precedence"]["model"] == "floor" and "building official" in res["authority_notice"]
    assert {v["attribute"]: v["value"] for v in res["hazards"]["values"]}["ground_snow_load"] == "70"
    sid = res["snapshots"][0]["snapshot_id"]

    search, section, sprinklers, gone = run([
        ("search_code", {"snapshot_id": sid, "query": "what size bolts and spacing attach a deck ledger to the house"}),
        ("get_section", {"snapshot_id": sid, "section_number": "R507.9.1.3"}),
        ("get_section", {"snapshot_id": sid, "section_number": "R313.2"}),
        ("get_section", {"snapshot_id": sid, "section_number": "E3902.1"}),
    ])  # fmt: skip
    quote = section["section"]["text"][20:80]  # taken from the served text: no code text is stored in the repo
    good, bad = run([
        ("verify_quote", {"snapshot_id": sid, "section_number": "R507.9.1.3", "quote": quote}),
        ("verify_quote", {"snapshot_id": sid, "section_number": "R507.9.1.3", "quote": "nails are fine"}),
    ])  # fmt: skip
    numbers = [r["section_number"] for r in search["results"]]
    assert {"R507.9.1.3", "Table R507.9.1.3(1)"} & set(numbers)  # the gold set accepts either
    assert all(r["snapshot_id"] == sid and len(r["sha256"]) == 64 for r in search["results"])
    assert len(section["section"]["sha256"]) == 64 and "Table R507.9.1.3(1)" in section["cross_references"]
    assert good["verified"] is True, good
    assert bad["verified"] is False and "not a substring" in bad["reason"]
    assert sprinklers["section"]["origin"] == "state"  # NH's amended R313.2
    assert "not in snapshot" in gone["error"]  # NH deleted the IRC electrical chapters


@pytest.mark.skipif(
    not _db_ready(),
    reason="Bedford snapshots not built (just snapshot NH-BEDFORD --code residential --date 2025-03-01)",
)
def test_controls_tools_scope_to_the_snapshot():
    [res] = run([("resolve_address", {"address": "Bedford, NH", "as_of": "2025-08-01", "project_type": "building"})])
    sid = res["snapshots"][0]["snapshot_id"]
    listed, missing = run([
        ("list_controls", {"snapshot_id": sid, "section_prefix": "803"}),
        ("get_control", {"snapshot_id": sid, "control_id": 987654321}),
    ])  # fmt: skip
    assert listed["snapshot"]["snapshot_id"] == sid
    assert all(s["section_number"].startswith("803") for c in listed["controls"] for s in c["sources"])
    assert "not an accepted control" in missing["error"]


@pytest.mark.skipif(
    not _db_ready(),
    reason="Bedford snapshots not built (just snapshot NH-BEDFORD --code residential --date 2025-03-01)",
)
def test_resolve_address_separates_no_code_from_no_snapshot():
    nh, vt = run([
        ("resolve_address", {"address": "Bedford, NH", "as_of": "2027-02-01", "project_type": "residential"}),
        ("resolve_address", {"address": "Montpelier, VT", "as_of": "2026-12-10", "project_type": "residential"}),
    ])  # fmt: skip
    # After the concurrency period only the 2024 IRC applies, and its text is not ingested: not "no code applies".
    assert nh["snapshots"] == [] and nh["no_code_applies"] == []
    assert nh["no_snapshot"][0]["outcome"] == "text-unavailable" and "IRC-2024" in nh["no_snapshot"][0]["reason"]
    # Vermont has no state residential code by statute.
    assert vt["no_code_applies"][0]["outcome"] == "no-code-applies" and vt["no_snapshot"] == []


@pytest.mark.skipif(
    not _db_ready(),
    reason="Bedford snapshots not built (just snapshot NH-BEDFORD --code residential --date 2025-03-01)",
)
def test_resolve_address_flood_zone_at_a_point():
    at, elsewhere = run([
        ("resolve_address", {"address": "Bedford, NH", "as_of": "2025-03-01", "project_type": "residential",
                             "lat": 42.9388, "lon": -71.45897}),
        ("resolve_address", {"address": "Bedford, NH", "lat": 44.26, "lon": -72.58}),
    ])  # fmt: skip
    if not at.get("hazards", {}).get("flood", {}).get("loaded"):
        pytest.skip("flood zones not loaded (just hazards-load)")
    assert at["hazards"]["flood"]["zone"] == "AE" and at["hazards"]["flood"]["sfha"] is True
    assert "not in Bedford" in elsewhere["error"] and "Montpelier" in elsewhere["error"]


def test_resolve_address_zoning_district_and_ordinance():
    (out,) = run([("resolve_address", {"address": "Bedford, NH", "as_of": "2026-12-10", "project_type": "residential",
                                       "lat": 42.9465, "lon": -71.5155})])  # fmt: skip
    z = out["zoning"]
    if not z["loaded"]:
        pytest.skip("zoning maps not loaded (just zoning-load)")
    assert z["district"] == "RA" and z["overlays"] == ["Historic District (overlay)"]
    if "snapshot_id" not in z["ordinance"]:
        assert z["ordinance"]["outcome"] == "text-unavailable"
        pytest.skip("Bedford zoning text not ingested")
    assert z["ordinance"]["base_document"] == "NH-BEDFORD-ZONING"


@pytest.mark.skipif(
    not _db_ready(),
    reason="Bedford snapshots not built (just snapshot NH-BEDFORD --code residential --date 2025-03-01)",
)
def test_tool_calls_leave_no_transaction_open():
    """The server keeps one connection: an open transaction between calls would hold locks on what it read."""
    import psycopg2.extensions as ext

    from mcp_server import server

    try:
        r = server.resolve_address("Bedford, NH", "2025-03-01", "residential")
        assert server._state["conn"].info.transaction_status == ext.TRANSACTION_STATUS_IDLE
        snap = r["snapshots"][0]["snapshot_id"]
        server.get_section(snap, "R303.7")
        assert server._state["conn"].info.transaction_status == ext.TRANSACTION_STATUS_IDLE
    finally:
        server._state.pop("conn").close()
