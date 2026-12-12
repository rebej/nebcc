"""Snapshot references: an id or a label, optionally pinned to a Merkle prefix. Needs the database and Bedford."""

import pytest

from conftest import connect_or_skip
from corpus.snapshot_builder import SNAPSHOT_LABEL, snapshot_id_for


def test_label_format():
    m = SNAPSHOT_LABEL.fullmatch("NH-BEDFORD/residential/2025-03-01/871fdde50019")
    assert (m["where"], m["code"], m["date"], m["root"]) == ("NH-BEDFORD", "residential", "2025-03-01", "871fdde50019")
    assert SNAPSHOT_LABEL.fullmatch("NH-BEDFORD/residential/2025-03-01")["root"] is None
    assert SNAPSHOT_LABEL.fullmatch("NH-BEDFORD/residential") is None


@pytest.fixture(scope="module")
def bedford():
    from corpus.snapshot_builder import NoSnapshot, build_snapshot

    conn = connect_or_skip("snapshot")
    from datetime import date

    try:
        snap = build_snapshot(conn, "NH-BEDFORD", "residential", date(2025, 3, 1))
    except (ValueError, NoSnapshot) as e:
        pytest.skip(f"Bedford residential snapshot not buildable here: {e}")
    return conn, snap


def test_ids_and_labels_resolve(bedford):
    conn, snap = bedford
    assert snapshot_id_for(conn, str(snap.id)) == snap.id
    assert snapshot_id_for(conn, "NH-BEDFORD/residential/2025-03-01") == snap.id
    assert snapshot_id_for(conn, snap.label) == snap.id
    assert snapshot_id_for(conn, f"NH-BEDFORD/residential/2025-03-01/{snap.merkle_root[:6]}") == snap.id


def test_bad_references_say_why(bedford):
    conn, snap = bedford
    wrong = "0000" if not snap.merkle_root.startswith("0000") else "ffff"
    with pytest.raises(ValueError, match="not stored here"):
        snapshot_id_for(conn, f"NH-BEDFORD/residential/2025-03-01/{wrong}")
    with pytest.raises(ValueError, match="is not a snapshot id"):
        snapshot_id_for(conn, "Bedford residential")
    with pytest.raises(ValueError, match="not a date"):
        snapshot_id_for(conn, "NH-BEDFORD/residential/2025-02-30")
