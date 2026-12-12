"""Massachusetts 780 CMR reader (corpus/amend/readers/ma_780cmr.py), on synthetic text shaped like the PDFs."""

from datetime import date

import pytest

from corpus.amend.core import body_sections
from corpus.amend.readers.ma_780cmr import build_ops, parse_items
from sources.manifest import source_by_id

BASE = {
    "R101.1": ("Title", "These provisions shall be known as the Residential Code."),
    "R102.1": ("General", "Where there is a conflict, the most restrictive governs."),
    "AS101.1": ("General", "Strawbale construction."),  # an appendix: never part of Chapter 1
    "AR101.1": ("General", "Light straw-clay construction."),
    "R202:BUILDING OFFICIAL": ("BUILDING OFFICIAL", "The officer charged with enforcement."),
    "R302.1": ("Exterior walls", "Walls in accordance with Section P2904 shall comply with Table R302.1(2)."),
    "R311.7.5.1": ("Risers", "The riser height shall be not more than 73/4 inches. Risers shall be vertical."),
    "R314.3": ("Location", "Smoke alarms shall be installed: 1. In each sleeping room."),
    "R314.6": ("Power source", "Smoke alarms shall receive power from the building wiring. Exceptions: 1. A. 2. B."),
    "R328": ("Energy storage systems", "ESS shall comply."),
    "R328.1": ("General", "ESS shall comply with this section."),
    "R328.9": ("Fire detection", "Old text."),
    "R602.10.1": ("Braced wall lines", "a"),
    "R602.10.2": ("Braced wall panels", "b"),
    "R602.10.3": ("Required length", "c"),
    "Table R301.2": (None, "GROUND SNOW LOAD WIND DESIGN"),
}
BASE = {k: (t, x, "0" * 64) for k, (t, x) in BASE.items()}

PDF_TEXT = """\
780 CMR 51.00:  MASSACHUSETTS RESIDENTIAL CODE (Unique to Massachusetts)
Chapter 1 Delete in its entirety and replace with the following:
PART 1 - SCOPE AND APPLICATION
SECTION 101 GENERAL
R101.1 Adoption and Title.  The BBRS adopts the International Residential Code, 2021, with
the modifications set forth, as 780 CMR 51.00, as provided in section
R322. For the purpose of this chapter the definitions apply.
R101.4.13 - Reserved
CHAPTER 2  DEFINITIONS  - AMENDMENTS
R202 Add and/or revise definitions to read as follows:
Building Official.  The building commissioner under 780 CMR 110.R4:  Registration of Native Lumber
Producers. Such wood is stamped.
Add the following
STATE BUILDING INSPECTOR.  An "inspector" as described in M.G.L. c. 143, § 3A.
CHAPTER 3 BUILDING PLANNING
Add new Table 301.2(2)
Table 301.2(2) SNOW LOADS AND WIND SPEEDS
City/Town |Ground Snow
Boston |40 |30 |120
Revise section R302.1 Exterior Walls by deleting "Section P2904" and replacing with "NFPA
13D".
Revise and replace the first sentence in R311.7.5.1 Risers as follows:
R311.7.5.1 Risers.  The riser height shall be not more than 8 1/4 inches (210 mm).
Add Item # 6 and 7 to section R314.3 Location as follows:
6.   In the garage.
Delete Exception #2 in section R314.6 Power source.
Add section R314.8 Heat detector as follows:
R314.8 Heat detector.  A heat detector shall be installed in each attached garage.
Revise and replace the entirety of Section R328 as follows:
R328.1 General.  ESS shall be permitted by the building official.
Delete subsections R602.10.1 through R602.10.2
APPENDIX AR - LIGHT STRAW-CLAY CONSTRUCTION - RESERVED
  APPENDIX AS - STRAWBALE CONSTRUCTION - ADOPT IN FULL
"""


@pytest.fixture(scope="module")
def generated():
    lines = [(1, ln) for ln in PDF_TEXT.splitlines() if ln.strip()]
    chapter1, items = parse_items(lines)
    gen = build_ops(chapter1, items, "IRC", BASE, "780 CMR 51.00")
    return {o.target_number: o for o in gen.ops}, gen.warnings


def test_chapter1_is_replaced_but_appendices_stay(generated):
    ops, _ = generated
    assert ops["R101.1"].operation == "replace" and ops["R101.1"].new_title == "Adoption and Title"
    assert ops["R102.1"].operation == "delete"
    assert "AS101.1" not in ops  # chapter_of("AS101.1") == 1, but it is an appendix
    assert "R322" not in ops  # a wrapped reference at the start of a line is not a heading
    assert ops["R101.4.13"].new_text == "Reserved."


def test_definitions(generated):
    ops, _ = generated
    assert ops["R202:BUILDING OFFICIAL"].operation == "replace"
    assert "Producers. Such wood" in ops["R202:BUILDING OFFICIAL"].new_text  # a wrapped line, not a term
    assert "R202:PRODUCERS" not in ops
    assert ops["R202:STATE BUILDING INSPECTOR"].operation == "add"


def test_instruction_forms(generated):
    ops, warnings = generated
    assert ops["Table R301.2(2)"].operation == "add" and "Boston |40 |30 |120" in ops["Table R301.2(2)"].new_text
    assert "NFPA 13D" in ops["R302.1"].new_text and "P2904" not in ops["R302.1"].new_text
    risers = "The riser height shall be not more than 8 1/4 inches (210 mm). Risers shall be vertical."
    assert ops["R311.7.5.1"].new_text == risers
    assert ops["R314.3"].new_text.endswith("1. In each sleeping room. 6. In the garage.")
    assert ops["R314.8"].operation == "add" and ops["R314.8"].new_title == "Heat detector"
    assert ops["R328.1"].operation == "replace" and ops["R328.9"].operation == "delete"
    assert ops["R602.10.1"].operation == ops["R602.10.2"].operation == "delete" and "R602.10.3" not in ops
    assert all(o.operation == "delete" for k, o in ops.items() if k.startswith("AR"))
    # Partial edits it cannot locate are reported, never applied silently.
    assert "R314.6" not in ops and any("R314.6" in w and "not applied" in w for w in warnings)


def test_mass_gov_instruction_forms():
    from corpus.amend.readers.ma_780cmr import SECTION_RUN_ON_RE, _is_instruction, parse_items

    assert _is_instruction("406.6.4 Mechanical-access enclosed parking garages. Revise as follows.")
    assert _is_instruction("[F] 508.5.7 Change Section 903.2.8 to Chapter 9 at end of section.")
    assert _is_instruction("1610 Replace section as follows:")
    assert not _is_instruction("3001.5 Change in Use. A change in use of an elevator from freight to passenger")
    m = SECTION_RUN_ON_RE.match("SECTION 1610 LATERAL SOIL AND HYDROSTATIC LOADS 1610.1 General. Basement walls")
    assert m and m.group("head").startswith("1610.1 General.")
    _, items = parse_items([(1, "CHAPTER 4 SPECIAL"), (1, "406.6.4 Garages. Revise as follows."), (1, "New text.")])
    assert items[-1].instruction == "406.6.4 Revise as follows." and items[-1].body == ["New text."]


def test_body_sections_titles():
    assert body_sections(["R311.2: Egress Doors:  A primary egress door shall be provided."]) == [
        ("R311.2", "Egress Doors", "A primary egress door shall be provided.")
    ]
    assert body_sections(["AT101.1 (RB101.1) General. These provisions apply."]) == [
        ("AT101.1", "General", "These provisions apply.")
    ]


@pytest.mark.skipif(not source_by_id("MA-780CMR51").downloaded(), reason="780 CMR 51.00 not downloaded")
def test_boston_residential_snapshot_is_amended():
    from corpus.snapshot_builder import build_snapshot
    from database.connection import connect

    conn = connect()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM amendment_op o JOIN adoption a ON a.id = o.adoption_id AND o.expired_at IS NULL "
            "WHERE a.record_key = 'MA-780CMR10-IRC'"
        )
        if cur.fetchone()["n"] == 0:
            pytest.skip("MA amendments not loaded (just amendments-load)")
    snap = build_snapshot(conn, "MA-BOSTON", "residential", date(2026, 12, 10))
    assert "MA-780CMR10-IRC" in snap.layers and snap.origins.get("state", 0) > 300
    from search.engine import Scope, get_section

    risers = get_section(conn, Scope(snapshot_id=snap.id), "R311.7.5.1")
    assert risers.origin == "state" and "8 ¼ inches" in risers.text
    assert "Boston 40 30 120" in get_section(conn, Scope(snapshot_id=snap.id), "Table R301.2(2)").text
