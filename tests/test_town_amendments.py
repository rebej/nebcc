"""Town amendment sets: every town layer has its set file, and every set applies without warnings.

A town layer is a town adoption of a document that its state also adopts (registry/data/records.toml). The
snapshot builder applies it on top of the state layer, so a missing or stale set file would silently drop the
town's changes. docs/adding-a-town.md describes the procedure these tests hold.
"""

from __future__ import annotations

import tomllib
from datetime import date

import pytest

from corpus.amend.load import AMENDMENTS_DIR
from corpus.amend.ops import AmendmentOp
from registry.adoption_records import RECORDS

from conftest import connect_or_skip

DATA = tomllib.loads(RECORDS.read_text())
CODE_TYPE = {d["id"]: d["code_type"] for d in DATA.get("document", [])}
SETS = {p.stem: tomllib.loads(p.read_text()) for p in sorted(AMENDMENTS_DIR.glob("*.toml"))}


def _is_town(jurisdiction: str) -> bool:
    return "-" in jurisdiction


STATE_DOCUMENTS = {a["document"] for a in DATA["adoption"] if not _is_town(a["jurisdiction"])}
TOWN_LAYERS = [a for a in DATA["adoption"] if _is_town(a["jurisdiction"]) and a["document"] in STATE_DOCUMENTS]
SET_FOR = {s["set"]["adoption"]: name for name, s in SETS.items()}


def test_town_layers_are_found():
    assert "NH-BEDFORD-CH92-IRC2021" in {a["key"] for a in TOWN_LAYERS}


@pytest.mark.parametrize("adoption", TOWN_LAYERS, ids=lambda a: a["key"])
def test_every_town_layer_has_a_set_file(adoption):
    assert adoption["key"] in SET_FOR, (
        f"{adoption['key']} layers {adoption['document']} for {adoption['jurisdiction']} but no file in "
        f"corpus/data/amendments/ names it; add one, with no operations if the town adopts by reference "
        "(docs/adding-a-town.md)"
    )


def test_every_set_file_names_a_recorded_adoption():
    keys = {a["key"] for a in DATA["adoption"]}
    unknown = {name: key for key, name in SET_FOR.items() if key not in keys}
    assert not unknown, f"set files name adoptions not in registry/data/records.toml: {unknown}"


@pytest.mark.parametrize("adoption", TOWN_LAYERS, ids=lambda a: a["key"])
def test_town_set_operations_are_complete(adoption):
    data = SETS.get(SET_FOR.get(adoption["key"], ""))
    if data is None:
        pytest.skip("no set file (reported by test_every_town_layer_has_a_set_file)")
    assert not data["set"].get("generator"), "town sets are curated: their operations are listed in the file"
    for o in data.get("op", []):
        where = f"op {o.get('ord')} on {o.get('target')}"
        AmendmentOp(  # raises on an unknown operation or missing text / locator
            ord=o["ord"], operation=o["operation"], target_number=o["target"], new_text=o.get("text"),
            find_text=o.get("find"), until_text=o.get("until"),
        )  # fmt: skip
        assert o.get("ref"), f"{where}: no ordinance reference (ref)"
        if o["operation"] != "add":
            assert o.get("target_sha256"), f"{where}: no target_sha256 for the section it was written against"


@pytest.mark.parametrize("adoption", TOWN_LAYERS, ids=lambda a: a["key"])
def test_town_set_applies_without_warnings(adoption):
    from corpus.amend.view import history
    from corpus.snapshot_builder import NoSnapshot

    data = SETS.get(SET_FOR.get(adoption["key"], ""))
    if data is None:
        pytest.skip("no set file (reported by test_every_town_layer_has_a_set_file)")
    conn = connect_or_skip("amendment_op")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(o.*) AS n FROM adoption a "
            "LEFT JOIN amendment_op o ON o.adoption_id = a.id AND o.expired_at IS NULL "
            "WHERE a.record_key = %s AND a.expired_at IS NULL GROUP BY a.id",
            (adoption["key"],),
        )
        row = cur.fetchone()
    if row is None:
        pytest.skip(f"{adoption['key']} not loaded (just registry-load)")
    assert row["n"] == len(data.get("op", [])), "the database holds other operations: run `just amendments-load`"
    on = adoption["in_force_start"]
    on = on if isinstance(on, date) else date.fromisoformat(str(on))
    try:
        h = history(conn, adoption["jurisdiction"], CODE_TYPE[adoption["document"]], on)
    except (ValueError, NoSnapshot) as e:  # only a missing corpus skips; a replay mismatch fails
        if "corpus-ingest" in str(e) or "not in the corpus" in str(e):
            pytest.skip(str(e))
        raise
    town = [layer for layer in h.layers if layer.name == adoption["key"]]
    if data.get("op"):
        assert town, f"{adoption['key']} is not applied in the snapshot on {on}"
        assert town[0].warnings == [], "\n".join(town[0].warnings)
