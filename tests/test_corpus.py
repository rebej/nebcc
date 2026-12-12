"""
Corpus tests. Unit tests for amendment operations run anywhere.
Integration tests need the database (`just db-up && just registry-load`);
the Bedford snapshot test also needs `just corpus-ingest IRC-2021 && just amendments-load`.
"""

import uuid
from datetime import date

import pytest

from conftest import connect_or_skip

from corpus.amend.ops import AmendmentOp, EffectiveSection, apply_ops, substitute
from corpus.ingest import cross_references, parent_of
from corpus.pdf_sections import Section
from corpus.snapshot_builder import number_key, section_leaf
from sources.manifest import source_by_id
from utils.hashing import section_sha256


def base(**texts):
    return {n: EffectiveSection(n, f"title {n}", t, "base") for n, t in texts.items()}


# ------------------------------------------------------------------ amendment operations


def test_substitute_span_and_occurrences():
    assert substitute("a X b X c", "X", None, "Y", None) == ("a Y b Y c", 2)
    assert substitute("a X b X c", "X", None, "Y", 1) == ("a Y b X c", 1)
    assert substitute("keep. Start here and end. tail", "Start", "end.", "New.", None) == ("keep. New. tail", 1)
    assert substitute("no match", "Z", None, "Y", None) == ("no match", 0)
    assert substitute("Start but no end", "Start", "end.", "New", None) == ("Start but no end", 0)


def test_apply_ops_each_operation_and_origin():
    secs = base(A="alpha 1/2 in 1/2 in", B="bravo", C="charlie")
    ops = [
        AmendmentOp(1, "substitute", "A", new_text="5/8 X", find_text="1/2 in", occurrences=2),
        AmendmentOp(2, "append", "B", new_text="Town values."),
        AmendmentOp(3, "delete", "C"),
        AmendmentOp(4, "add", "T-1", new_title="Local", new_text="Local rule."),
        AmendmentOp(5, "replace", "B", new_text="Replaced."),
    ]
    res = apply_ops(secs, ops, "town", "test")
    s = res.sections
    assert s["A"].text == "alpha 5/8 X 5/8 X" and s["A"].origin == "town"
    assert s["B"].text == "Replaced." and s["B"].title == "title B"
    assert "C" not in s and s["T-1"].title == "Local"
    assert res.applied == 5 and res.warnings == []
    assert secs["A"].text == "alpha 1/2 in 1/2 in"  # input not mutated


def test_apply_ops_reports_problems_instead_of_hiding_them():
    secs = base(A="alpha")
    ops = [
        AmendmentOp(1, "replace", "MISSING", new_text="x"),
        AmendmentOp(2, "substitute", "A", new_text="y", find_text="not there"),
        AmendmentOp(3, "append", "A", new_text="z", target_sha256="0" * 64),
        AmendmentOp(4, "substitute", "A", new_text="Q", find_text="alpha", occurrences=2),
    ]
    res = apply_ops(secs, ops, "state", "test")
    w = " | ".join(res.warnings)
    assert "MISSING" in w and "not found" in w
    assert "locator 'not there' not found" in w
    assert "differs from the version" in w
    assert "expected 2 matches, found 1" in w
    assert res.sections["A"].text == "Q z"


def test_op_validation():
    with pytest.raises(ValueError):
        AmendmentOp(1, "delete", "A", new_text="x")
    with pytest.raises(ValueError):
        AmendmentOp(1, "substitute", "A", new_text="x")  # no find
    with pytest.raises(ValueError):
        AmendmentOp(1, "frobnicate", "A", new_text="x")


def test_number_key_natural_order_and_leaf():
    nums = ["R302.10", "R302.9", "R302.1", "Table R302.6", "R302.6"]
    assert sorted(nums, key=number_key)[:3] == ["R302.1", "R302.6", "R302.9"]
    assert section_leaf("R1", "a" * 64) != section_leaf("R2", "a" * 64)


def test_cross_references_and_parent():
    text = "Comply with Section R302.5. See Sections R302.6, R302.7 and R303.1 through R303.4."
    assert cross_references(text, "R302.1") == ["R302.5", "R302.6", "R302.7", "R303.1", "R303.4"]
    assert parent_of("R302.5.1", {"R302", "R302.5"}) == "R302.5"
    assert parent_of("R302.5.1", set()) is None


# ------------------------------------------------------------------ integration


@pytest.fixture(scope="module")
def conn():

    c = connect_or_skip("section_text")
    yield c
    c.close()


@pytest.fixture
def test_document(conn):
    doc_id = f"TEST-{uuid.uuid4().hex[:8]}"
    with conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO document (id, publisher, title, edition, code_type) "
            "VALUES (%s, 'test', 'test', '1', 'building')",
            (doc_id,),
        )
    yield doc_id
    with conn, conn.cursor() as cur:  # test data only; real sections are never deleted
        cur.execute("DELETE FROM section WHERE document_id = %s", (doc_id,))
        cur.execute("DELETE FROM document WHERE id = %s", (doc_id,))


def sec(number, text, document_id):
    s = Section("IBC", number, f"T {number}", "", "", 1, 1, [text])
    s.document_id = document_id
    return s


def test_reingest_expires_changed_and_lists_them(conn, test_document):
    from corpus.ingest import ingest_sections

    d = test_document
    v1 = [sec("101.1", "one", d), sec("101.2", "two", d), sec("101.3", "three", d)]
    r1 = ingest_sections(conn, d, v1)
    assert r1.added == ["101.1", "101.2", "101.3"]

    assert ingest_sections(conn, d, v1).unchanged == 3  # idempotent

    v2 = [sec("101.1", "one", d), sec("101.2", "two, amended", d), sec("101.4", "four", d)]
    r2 = ingest_sections(conn, d, v2)
    assert (r2.added, r2.changed, r2.expired, r2.unchanged) == (["101.4"], ["101.2"], ["101.3"], 1)
    assert r2.merkle_root != r1.merkle_root

    with conn.cursor() as cur:
        cur.execute(
            "SELECT number, sha256, expired_at IS NOT NULL AS expired FROM section WHERE document_id = %s", (d,)
        )
        rows = cur.fetchall()
    # Old versions are kept, expired; exactly one live row per number.
    assert len(rows) == 5
    live = {r["number"]: r["sha256"] for r in rows if not r["expired"]}
    assert live == {n: section_sha256(t) for n, t in [("101.1", "one"), ("101.2", "two, amended"), ("101.4", "four")]}
    assert {r["number"] for r in rows if r["expired"]} == {"101.2", "101.3"}


@pytest.fixture
def bedford_loaded(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM section WHERE document_id = 'IRC-2021' AND expired_at IS NULL")
        n = cur.fetchone()["n"]
        cur.execute(
            "SELECT count(*) AS n FROM amendment_op o JOIN adoption a ON a.id = o.adoption_id AND o.expired_at IS NULL "
            "WHERE a.record_key = 'NH-BEDFORD-CH92-IRC2021'"
        )
        ops = cur.fetchone()["n"]
    if n < 1000 or ops == 0:
        pytest.skip("IRC-2021 or Bedford amendments not loaded (just corpus-ingest IRC-2021 && just amendments-load)")


def test_bedford_snapshot_rebuild_same_root(conn, bedford_loaded):
    from corpus.snapshot_builder import build_snapshot, section_text

    a = build_snapshot(conn, "NH-BEDFORD", "residential", date(2025, 3, 1))
    b = build_snapshot(conn, "NH-BEDFORD", "residential", date(2025, 3, 1))
    assert a.merkle_root == b.merkle_root and b.reused and a.id == b.id
    assert a.document_id == "IRC-2021" and a.origins.get("town") == 3
    assert "NH-BEDFORD-CH92-IRC2021" in a.layers
    number, _, text, origin = section_text(conn, a.id, "Table R302.6")
    assert origin == "town" and "1/2-inch gypsum board" not in text and text.count("5/8-inch Type X") >= 4
    assert section_text(conn, a.id, "R301.1")[3] == "base"


def test_snapshot_records_its_layers_and_replays_them(conn, bedford_loaded):
    from corpus.amend.view import history_of
    from corpus.snapshot_builder import build_snapshot

    snap = build_snapshot(conn, "NH-BEDFORD", "residential", date(2025, 3, 1))
    with conn.cursor() as cur:
        cur.execute(
            """SELECT a.record_key, l.origin, count(o.op_id) AS ops,
                      count(*) FILTER (WHERE op.expired_at IS NULL) AS live
               FROM snapshot_layer l JOIN adoption a ON a.id = l.adoption_id
               JOIN snapshot_op o USING (snapshot_id, position) JOIN amendment_op op ON op.id = o.op_id
               WHERE l.snapshot_id = %s GROUP BY l.position, 1, 2 ORDER BY l.position""",
            (snap.id,),
        )
        layers = cur.fetchall()
    assert [r["record_key"] for r in layers] == snap.layers
    assert [r["origin"] for r in layers] == ["state", "town"]
    assert all(r["ops"] == r["live"] > 0 for r in layers)  # built from today's operations
    h = history_of(conn, snap.id)  # raises if the replay does not reproduce the Merkle root
    assert [layer.origin for layer in h.layers] == ["base", "state", "town"]


def test_section_lists_are_shared_and_keyed_by_their_entries(conn, bedford_loaded):
    from types import SimpleNamespace

    from corpus.snapshot_builder import section_list_digest

    with conn.cursor() as cur:
        cur.execute("SELECT count(*) AS snapshots, count(DISTINCT section_list_id) AS lists FROM snapshot")
        counts = cur.fetchone()
        cur.execute("SELECT id, digest, sections FROM section_list")
        lists = cur.fetchall()
        for row in lists:  # every stored list is keyed by exactly its entries
            cur.execute(
                "SELECT number, section_sha256 AS sha256, origin FROM section_list_entry WHERE list_id = %s",
                (row["id"],),
            )
            entries = [SimpleNamespace(**r) for r in cur.fetchall()]
            assert len(entries) == row["sections"]
            assert section_list_digest(entries) == row["digest"]
    assert counts["lists"] <= counts["snapshots"]


def test_snapshot_no_code_paths(conn, bedford_loaded):
    from corpus.snapshot_builder import NoCodeApplies, build_snapshot

    with pytest.raises(NoCodeApplies):
        build_snapshot(conn, "VT-MONTPELIER", "residential", date(2026, 12, 10))  # Vermont: no residential code
    with pytest.raises(NoCodeApplies):
        build_snapshot(conn, "ME-BRISTOL", "residential", date(2026, 12, 10))  # Maine: under the threshold


def test_no_snapshot_reasons_are_not_no_code(conn, bedford_loaded):
    """A gap in the records or a missing text must never read as 'no code applies'."""
    from corpus.snapshot_builder import CodeTextUnavailable, NoAdoptionRecord, NoCodeApplies, plan_snapshot

    # The records start with the editions in force on 2024-01-01; nothing is recorded for 2010.
    with pytest.raises(NoAdoptionRecord) as e:
        plan_snapshot(conn, "ME-PORTLAND", "residential", date(2010, 1, 1))
    assert not isinstance(e.value, NoCodeApplies)
    # After New Hampshire's concurrency period only the 2024 IRC applies, and its text is not ingested.
    with pytest.raises(CodeTextUnavailable) as e:
        plan_snapshot(conn, "NH-BEDFORD", "residential", date(2027, 2, 1), loaded=lambda c, d: d != "IRC-2024")
    assert e.value.document_id == "IRC-2024" and e.value.outcome == "text-unavailable"
    # Boston: the statewide base energy code applies; its opt-in codes are named, not applied.
    with pytest.raises(CodeTextUnavailable) as e:
        plan_snapshot(conn, "MA-BOSTON", "energy", date(2026, 12, 10), loaded=lambda c, d: False)
    assert e.value.document_id == "IECC-2021" and "MA-STRETCH-ENERGY" in str(e.value)
    plan = plan_snapshot(conn, "NH-BEDFORD", "residential", date(2025, 3, 1))
    assert plan.document_id == "IRC-2021" and [a.record_key for a in plan.town_adoptions] == ["NH-BEDFORD-CH92-IRC2021"]


def test_transition_periods_and_scopes(conn, bedford_loaded):
    from corpus.snapshot_builder import plan_snapshot

    # NH concurrency (RSA 155-A:2 I): the 2021 IRC may still be chosen through 2026-12-31, so it stands in
    # for the 2024 IRC whose text is missing, with a caveat.
    plan = plan_snapshot(conn, "NH-BEDFORD", "residential", date(2026, 12, 10), loaded=lambda c, d: d != "IRC-2024")
    assert plan.document_id == "IRC-2021" and any("IRC-2024" in w and "transition" in w for w in plan.warnings)
    # MA concurrency: the 10th edition is used, the 9th named as still allowed.
    plan = plan_snapshot(conn, "MA-BOSTON", "building", date(2025, 3, 1), loaded=lambda c, d: True)
    assert plan.document_id == "IBC-2021" and any("IBC-2015" in w for w in plan.warnings)
    # Vermont energy: residential and commercial standards; the reinstated 2020 RBES is an option, not newer.
    res = plan_snapshot(conn, "VT-MONTPELIER", "energy", date(2026, 12, 10), loaded=lambda c, d: True,
                        scope="residential")  # fmt: skip
    com = plan_snapshot(conn, "VT-MONTPELIER", "energy", date(2026, 12, 10), loaded=lambda c, d: True,
                        scope="commercial")  # fmt: skip
    assert res.document_id == "VT-RBES-2024" and any("VT-RBES-2020" in w for w in res.warnings)
    assert com.document_id == "VT-CBES-2024"
    with pytest.raises(ValueError, match="scope"):
        plan_snapshot(conn, "VT-MONTPELIER", "energy", date(2026, 12, 10), loaded=lambda c, d: True)


@pytest.mark.parametrize("as_of", [date(2024, 1, 1), date(2025, 3, 1), date(2026, 12, 10)])
def test_every_town_has_a_snapshot_or_a_reason(conn, bedford_loaded, as_of):
    from corpus.coverage import summarize, sweep

    results = sweep(conn, as_of)
    assert len({r.jurisdiction_id for r in results}) > 1500
    assert [r for r in results if r.outcome == "error"] == []
    # Records cover every statewide adoption from 2024-01-01 on.
    assert [r for r in results if r.outcome == "no-adoption-record"] == []
    table = summarize(results)
    assert set(table[("VT", "residential")]) == {"no-code-applies"}
    if as_of == date(2026, 12, 10):
        me = table[("ME", "building")]
        assert me["snapshot"] and me["no-code-applies"] and me["snapshot"] + me["no-code-applies"] == me.total()


def test_unamended_snapshot_root_equals_document_root(conn, bedford_loaded):
    from corpus.snapshot_builder import build_snapshot

    snap = build_snapshot(conn, "VT-MONTPELIER", "building", date(2026, 12, 10))  # Vermont has no amendment set
    with conn.cursor() as cur:
        cur.execute("SELECT merkle_root FROM document WHERE id = 'IBC-2021'")
        assert snap.merkle_root == cur.fetchone()["merkle_root"]


@pytest.fixture
def nh_loaded(conn, bedford_loaded):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM amendment_op o JOIN adoption a ON a.id = o.adoption_id AND o.expired_at IS NULL "
            "WHERE a.record_key = 'NH-SBC2021-IRC'"
        )
        if cur.fetchone()["n"] == 0:
            pytest.skip("NH amendments not loaded (download the NH summary, then just amendments-load)")


def test_nh_state_layer_under_bedford(conn, nh_loaded):
    from corpus.snapshot_builder import build_snapshot, section_text

    snap = build_snapshot(conn, "NH-BEDFORD", "residential", date(2025, 3, 1))
    assert snap.layers == ["NH-SBC2021-IRC", "NH-BEDFORD-CH92-IRC2021"]
    assert snap.origins["state"] > 20 and snap.origins["town"] == 3
    r313 = section_text(conn, snap.id, "R313.2")
    assert r313[3] == "state" and "shall not be required" in r313[2]
    assert "18 inches" in section_text(conn, snap.id, "P3103.1.1")[2]
    assert section_text(conn, snap.id, "E3401.1") is None  # NH deleted chapters 34-43
    assert section_text(conn, snap.id, "R303.7")[3] == "town"  # Bedford on top of the state
    assert any("courtesy summary" in w for w in snap.warnings)
    assert build_snapshot(conn, "NH-BEDFORD", "residential", date(2025, 3, 1)).reused


def test_nh_amendments_approved_in_2025_wait_for_their_date(conn, nh_loaded):
    from corpus.snapshot_builder import build_snapshot

    before = build_snapshot(conn, "NH-BEDFORD", "building", date(2025, 3, 1))
    after = build_snapshot(conn, "NH-BEDFORD", "building", date(2025, 8, 1))
    assert any("take effect after" in w for w in before.warnings)
    assert not any("take effect after" in w for w in after.warnings)
    assert before.merkle_root != after.merkle_root


def test_overlapping_state_adoptions_pick_the_newest():
    from types import SimpleNamespace as NS

    from corpus.snapshot_builder import _newest

    old = NS(record_key="OLD", edition="2015", in_force_start=date(2017, 10, 20))
    new = NS(record_key="NEW", edition="2021", in_force_start=date(2024, 10, 11))
    assert _newest([old, new], "building", date(2025, 1, 1)) == (new, [old])
    # A reinstated older edition starts later but is not newer (Vermont's 2020 energy standards).
    back = NS(record_key="BACK", edition="2020", in_force_start=date(2025, 9, 17))
    cur = NS(record_key="CUR", edition="2024", in_force_start=date(2024, 7, 1))
    assert _newest([back, cur], "energy", date(2026, 1, 1)) == (cur, [back])
    with pytest.raises(ValueError, match="same edition"):
        _newest([new, NS(record_key="TWIN", edition="2021", in_force_start=date(2024, 10, 11))], "building",
                date(2025, 1, 1))  # fmt: skip


# ------------------------------------------------------------------ town ordinances (eCode360)

BEDFORD_ZONING = source_by_id("NH-BEDFORD-ZONING").path()


@pytest.fixture(scope="module")
def bedford_sections():
    if not BEDFORD_ZONING.exists():
        pytest.skip("Bedford zoning ordinance not downloaded (see `just sources`)")
    from corpus.ecode_sections import parse_ecode

    return parse_ecode(BEDFORD_ZONING, "275", "BEDFORD-ZONING", "NH-BEDFORD-ZONING", definitions="275-6")


def test_ecode_parser_reads_bedford_zoning(bedford_sections):
    from corpus.ingest import section_key

    by = {section_key(s): s for s in bedford_sections}
    assert len(by) == len(bedford_sections)  # unique keys
    numbered = [s.number for s in bedford_sections if not s.definition]
    assert numbered[0] == "275-1" and numbered[-1] == "275-108"
    assert "275-55" not in by and "275-66" not in by  # "(Reserved)"
    # Items in reading order, though the PDF puts them after the next heading.
    assert by["275-4"].text.startswith("This chapter shall apply to: A. All buildings")
    assert "§ 275-6" not in by["275-4"].text
    # A wrapped cross-reference ("§ 275-23. [Amended ...]") is not a heading.
    assert "(3) No portion of said parcel" in by["275-23"].text
    # Definitions, including those whose text starts on the next line.
    assert by["275-6:FRONTAGE"].text.startswith("A. The distance along the lot line")
    assert by["275-6:LOT COVERAGE"].definition
    # Page headers, footers and footnote markers are dropped.
    assert not any("Downloaded from" in s.text or "Editor's Note" in s.text for s in bedford_sections)
    assert by["275-3"].title == "Purpose"


def test_ordinance_chunk_label():
    from search.engine import code_of

    assert code_of("IRC-2021") == "IRC" and code_of("NH-AMEND-2021") == "NH"
    assert code_of("NH-BEDFORD-ZONING") == "Bedford zoning §"


def test_zoning_snapshot_is_town_only(conn):
    from corpus.snapshot_builder import CodeTextUnavailable, document_loaded, plan_snapshot

    try:
        plan = plan_snapshot(conn, "NH-BEDFORD", "zoning", date(2026, 12, 10))
    except CodeTextUnavailable:
        pytest.skip("Bedford zoning text not ingested (just corpus-ingest NH-BEDFORD-ZONING)")
    assert plan.document_id == "NH-BEDFORD-ZONING" and plan.town_adoptions == []
    assert any("attachments" in w for w in plan.warnings)
    assert document_loaded(conn, "NH-BEDFORD-ZONING")
