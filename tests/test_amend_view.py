"""The amendment view: word diffs and grouping (made-up text), and a replay of the Bedford snapshot."""

from datetime import date

import pytest

from conftest import connect_or_skip
from corpus.amend.ops import AmendmentOp
from corpus.amend.render import _marked, items
from corpus.amend.view import Layer, word_diff


def test_word_diff_marks_changed_words():
    runs = word_diff(
        "There shall be a switch at each level.", "Where outlets exist, there shall be a switch at each level."
    )
    assert ("del", "There") in runs and any(tag == "ins" and "Where outlets exist, there" in t for tag, t in runs)
    assert "".join(t for tag, t in runs if tag != "ins") == "There shall be a switch at each level."


def test_unchanged_text_is_collapsed_around_changes():
    old = " ".join(f"w{i}" for i in range(100))
    new = old.replace("w50", "CHANGED")
    short = _marked(word_diff(old, new))
    assert "[-w50-]{+CHANGED+}" in short and short.startswith("…") and short.endswith("…") and "w5 " not in short
    assert _marked(word_diff(old, new), full=True).startswith("w0 w1")


def test_items_group_by_reference_in_first_seen_order():
    ops = [AmendmentOp(1, "delete", "E1"), AmendmentOp(2, "replace", "R1", new_text="x"),
           AmendmentOp(3, "delete", "E2"), AmendmentOp(4, "add", "C1", new_text="y")]  # fmt: skip
    ops[0].source_ref = ops[2].source_ref = ops[3].source_ref = "item 15"
    ops[1].source_ref = "item 1"
    layer = Layer("state", "S", None, None, {}, ops)
    assert items(layer) == [("item 15", [("delete", ["E1", "E2"]), ("add", ["C1"])]), ("item 1", [("replace", ["R1"])])]


def test_bedford_history_reproduces_the_snapshot():
    from corpus.amend.view import history
    from corpus.snapshot_builder import NoSnapshot

    conn = connect_or_skip("amendment_op")
    try:
        h = history(conn, "NH-BEDFORD", "residential", date(2025, 3, 1))
    except (ValueError, NoSnapshot) as e:  # only a missing corpus skips; a replay mismatch fails
        if "corpus-ingest" in str(e) or "not in the corpus" in str(e):
            pytest.skip(str(e))
        raise
    assert [layer.origin for layer in h.layers] == ["base", "state", "town"]
    town_ops = [op for layer, op in h.ops_for("R303.7") if layer.origin == "town"]
    assert town_ops and town_ops[0].operation == "substitute"
    kinds = {c.kind for c in h.changes()}
    assert kinds == {"added", "deleted", "replaced"}
