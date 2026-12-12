"""The example project checked against the Bedford snapshot. Needs the database, the IRC and the accepted controls."""

from pathlib import Path

import pytest

from checks.run import load_project, run
from conftest import connect_or_skip

ROOT = Path(__file__).resolve().parent.parent


def test_example_project():
    conn = connect_or_skip("control")
    report = run(conn, load_project(ROOT / "examples" / "bedford-pv-basement.toml"))
    if report.problem or not any(o.control for o in report.outcomes):
        pytest.skip(f"Bedford residential snapshot or its accepted controls not loaded: {report.problem}")
    by = {(o.rule.section, o.rule.about): o.status for o in report.outcomes if o.rule}
    assert by[("R324.6.2", "not more than 50 percent")] == "FAIL"
    assert by[("R310.1", "basements contain sleeping rooms")] == "FAIL"
    assert by[("R303.7", "1 footcandle")] == "NEEDS DATA"
    assert by[("R324.6.1", "two pathways")] == "WAIVED"
    assert by[("P2603.5.1", "public sewers")] == "PASS"
    assert report.failed


def test_deck_project_with_proposed_controls():
    conn = connect_or_skip("control")
    report = run(conn, load_project(ROOT / "examples" / "bedford-deck.toml"), proposed=True)
    by = {(o.rule.section, o.rule.about): o.status for o in report.outcomes if o.rule}
    if report.problem or ("R507.3.3", "frost-protected structure") not in by:
        pytest.skip("Bedford snapshot or the R507 controls are not loaded")
    if by[("R507.3.3", "frost-protected structure")] == "STALE":
        pytest.skip("no R507 controls (proposed or accepted) in this database")
    assert by[("R507.3.3", "frost-protected structure")] == "FAIL"  # 42 in, Bedford's frost line is 48 in
    assert by[("R507.3.2", "12 inches below")] == "PASS"
    assert by[("R507.5", "one-fourth")] == "FAIL"
    assert not any(o.rule and o.rule.section.startswith("R324") for o in report.outcomes)  # no PV in this project


def test_boston_short_term_rental_uses_massachusetts_controls():
    conn = connect_or_skip("control")
    report = run(conn, load_project(ROOT / "examples" / "boston-short-term-rental.toml"))
    by = {o.rule.section: o.status for o in report.outcomes if o.rule}
    if report.problem or by.get("R313.2") in (None, "STALE"):
        pytest.skip("Boston snapshot or its accepted Massachusetts controls are not loaded")
    assert by["R313.2"] == "FAIL"  # owner-occupied rental since 2023 without an NFPA 13D system
    assert by["R111.5.2"] == "PASS" and by["R314.9"] == "NEEDS DATA"
    assert all(o.origin == "state" for o in report.outcomes if o.rule and o.status != "STALE")
