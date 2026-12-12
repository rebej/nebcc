"""PDF section splitting (corpus.pdf_sections) and search text chunking, on made-up text."""

import pytest

from corpus.pdf_sections import Section, clean_page, document_id_for, normalize, page_label, split_lines
from search.engine import chunk_text
from utils.hashing import section_sha256

PAGE = """FLOORS
2021 INTERNATIONAL RESIDENTIAL CODE®
5-12
SECTION R507
EXTERIOR DECKS
R507.1 Decks. Sample wood framed decks text for the
parser tests.
R507.9.1 (R999.1) Vertical supports for ledgers and
band joists. Sample loads are trans-
ferred to band joists here.
TABLE R507.5
DECK BEAM SPANS
Spans in feet 6 8 10
Copyright © 2020 ICC. ALL RIGHTS RESERVED. Accessed by someone
101167926
"""

DEFS = """SECTION R202
DEFINITIONS
[BS] DECK. Sample definition text used only by
the parser tests.
DWELLING UNIT. Another sample definition.
"""


def split(text, chapter="CHAPTER 5 FLOORS", page=0, document_id="IRC-2021"):
    return split_lines("IRC", [(page, chapter, clean_page(text))], document_id)


def test_clean_page_drops_running_head_page_number_and_footer():
    lines = clean_page(PAGE)
    assert "FLOORS" not in lines
    assert "5-12" not in lines
    assert not any("Copyright" in ln or "101167926" in ln for ln in lines)


TABLE_PAGE = """FLOORS
2021 INTERNATIONAL RESIDENTIAL CODE®
5-40
TABLE R507.99
SAMPLE FASTENER SPACING
LOAD (psf)
40
6
30
5-40
12-6
Copyright © 2020 ICC.
"""


def test_tagged_table_heading_starts_a_table():
    lines = ["414.5 Explosion control. Sample provision text.", "[F] TABLE 414.5.1",
             "SAMPLE CONTROL REQUIREMENTS", "Gas Required"]  # fmt: skip
    secs = {s.number: s for s in split_lines("IBC", [(0, "CHAPTER 4 SPECIAL", lines)])}
    assert secs["414.5"].text == "Sample provision text."
    assert secs["Table 414.5.1"].title == "SAMPLE CONTROL REQUIREMENTS"
    assert secs["Table 414.5.1"].text == "Gas Required"


def test_page_label_from_chapter_or_appendix():
    assert page_label("CHAPTER 5 FLOORS", 3) == "5-3"
    assert page_label("APPENDIX AA SIZING AND CAPACITIES", 2) == "AA-2"
    assert page_label("", 1) is None


def test_clean_page_keeps_table_numbers_and_drops_only_the_page_number():
    lines = [ln.strip() for ln in clean_page(TABLE_PAGE, "5-40")]
    assert lines[:2] == ["TABLE R507.99", "SAMPLE FASTENER SPACING"]
    # Number-only cells and feet-inch spans are table data, including one
    # that happens to equal the page number.
    assert lines[3:] == ["40", "6", "30", "5-40", "12-6"]


def test_clean_page_drops_appendix_page_number():
    lines = clean_page("Sample text.\nAPPENDIX AA-3\n7\n", "AA-3")
    assert lines == ["Sample text.", "7"]


def test_table_section_keeps_its_cells():
    secs = {s.number: s for s in split_lines("IRC", [(0, "CHAPTER 5 FLOORS", clean_page(TABLE_PAGE, "5-40"))])}
    assert secs["Table R507.99"].text == "LOAD (psf) 40 6 30 5-40 12-6"


def test_normalize_joins_hyphenated_lines():
    assert normalize(["shall be trans-", "ferred to"]) == "shall be transferred to"


def test_split_sections_wrapped_title_crossref_and_table():
    secs = {s.number: s for s in split(PAGE)}
    assert list(secs) == ["R507.1", "R507.9.1", "Table R507.5"]
    assert secs["R507.1"].title == "Decks"
    assert secs["R507.1"].heading == "SECTION R507 EXTERIOR DECKS"
    assert secs["R507.9.1"].title == "Vertical supports for ledgers and band joists"
    assert secs["R507.9.1"].text == "Sample loads are transferred to band joists here."
    assert secs["Table R507.5"].title == "DECK BEAM SPANS"
    assert secs["R507.1"].sha256 == section_sha256(secs["R507.1"].text)
    assert secs["R507.1"].id == "IRC-2021-R507.1"


def test_split_definitions():
    secs = split(DEFS, chapter="CHAPTER 2 DEFINITIONS")
    assert [s.id for s in secs] == ["IRC-2021-R202:DECK", "IRC-2021-R202:DWELLING UNIT"]
    assert secs[0].text.startswith("Sample definition text")


def test_sections_do_not_cross_chapters():
    secs = split_lines(
        "IRC",
        [
            (0, "CHAPTER 5", ["R507.1 Decks. Text one."]),
            (1, "CHAPTER 6", ["Stray text with no provision number."]),
        ],
    )
    assert secs[0].text == "Text one."


def test_chunk_text_overlaps_and_covers_text():
    text = " ".join(f"word{i}" for i in range(600))
    chunks = chunk_text(text, size=500, overlap=100)
    assert len(chunks) > 1
    assert all(len(c) <= 500 for c in chunks)
    assert chunks[0].split()[0] == "word0" and chunks[-1].split()[-1] == "word599"


def test_document_id_from_file_name(tmp_path):
    from pathlib import Path

    assert document_id_for(Path("2021_International_Residential_Code.pdf"), "IRC") == "IRC-2021"
    with pytest.raises(ValueError):
        document_id_for(Path("residential.pdf"), "IRC")
    assert isinstance(split(PAGE)[0], Section)
