"""Rhode Island, Connecticut and Maine amendment readers, on made-up section text."""

from corpus.amend.core import Builder, body_sections, chapter_keys, is_appendix
from corpus.amend.readers import ct_sbc, me_mubec, ri_sbc

IBC = {
    "101.1": ("Title", "These regulations shall be known as the Building Code of [NAME OF JURISDICTION].", "a" * 64),
    "104.1": ("General", "The official shall enforce this code.", "b" * 64),
    "104.2": ("Applications", "The official shall receive applications.", "c" * 64),
    "104.2.1": ("Floods", "Flood rules apply.", "d" * 64),
    "104.3": ("Notices", "The official shall issue notices.", "e" * 64),
    "906.1": ("Where required", "Extinguishers are required in Group A.", "f" * 64),
    "906.2": ("General", "Extinguishers shall be listed.", "g" * 64),
    "1010.2.11": ("Locks", "Locks are permitted in any occupancy except Group H where approved.", "h" * 64),
    "903.2.1.2": (
        "Group A-2",
        "1. The fire area exceeds 5,000 square feet. 2. The occupant load is 100 or more.",
        "i" * 64,
    ),
    "2701.1": ("Scope", "Electrical systems shall comply with NFPA 70.", "j" * 64),
    "G101.1": ("Purpose", "Flood resistant construction.", "k" * 64),
    "K101.1": ("General", "Electrical administration.", "l" * 64),
    "202:SPA": ("SPA", "A vessel for bathers.", "m" * 64),
    "Table 1608.2": (None, "Snow loads by figure.", "n" * 64),
}


def test_appendix_and_chapter_helpers():
    assert is_appendix("G101.1", "IBC") and not is_appendix("906.1", "IBC")
    assert is_appendix("AJ101.1", "IRC") and not is_appendix("R302.1", "IRC") and not is_appendix("G2401.1", "IRC")
    assert chapter_keys(IBC, "IBC", 27) == ["2701.1"]
    assert body_sections(["906 Portable Fire Extinguishers", "Shall comply with the state code."], bare=True) == [
        ("906", "Portable Fire Extinguishers", "Shall comply with the state code.")
    ]
    assert body_sections(["906 Portable Fire Extinguishers", "Shall comply."])[0][0] == ""  # off by default


def test_rhode_island_wording_becomes_shared_rule_wording():
    i = ri_sbc._instruction
    assert i("906 Delete IBC section 906 in its entirety (including 906.1 through 906.10) and substitute the "
             "following:") == "Replace the entirety of section 906 as follows:"  # fmt: skip
    assert i("R101.1 Delete and substitute the following:") == "Replace section R101.1 as follows:"
    assert (
        i("101.1 Delete IBC section 101.1 Title and substitute the following:") == "Replace section 101.1 as follows:"
    )
    assert i("104.1 through 104.8, Delete IBC sections 104.1 through 104.8 without substitution.") == (
        "Delete sections 104.1 through 104.8."
    )
    assert "exception" in i("P3003.9.2 Delete the exception to IRC section P3003.9.2 without substitution.")
    assert ri_sbc._heading_lines(["429", "Manufactured Homes.", "Text."]) == ["429 Manufactured Homes.", "Text."]
    assert ri_sbc._heading_lines(["P2603.5.1Sewer Depth.", "Text."])[0] == "P2603.5.1 Sewer Depth."


def test_rhode_island_statements_and_rules():
    lines = [
        (1, "IBC 2021 is Adopted with the Following Amendments"),
        (1, "Chapter 1: Administration"),
        (1, "104.1 through 104.3, Delete IBC sections 104.1 through 104.3 without"),
        (1, "substitution."),
        (1, "Chapter 9: Fire Protection"),
        (1, "906 Delete IBC section 906 in its entirety (including 906.1 through 906.2) and"),
        (1, "substitute the following:"),
        (1, "906 Portable Fire Extinguishers"),
        (1, "Portable fire extinguishers shall comply with the state fire code."),
        (1, "1608.2 Delete all Tables and Figures in IBC section 1608.2 and substitute the Table below in § 1.4."),
        (1, "Chapter 27 is deleted and not adopted as part of the Rhode Island Building Code."),
        (2, "Appendices to IBC 2021"),
        (2, "The following Appendices to IBC 2021 are adopted: C, E, F, G, H, and I."),
        (2, "1.4 Rhode Island Snow Load, Wind Speed and Frost Depth Table"),
    ]
    items, stmts = ri_sbc.parse(lines)
    gen = ri_sbc.build_ops(items, stmts, (3, "Town 40 30"), "IBC", IBC, "SBC-1")
    ops = {o.target_number: o for o in gen.ops}
    assert {k for k, o in ops.items() if o.operation == "delete"} >= {"104.1", "104.2", "104.2.1", "104.3", "906.1"}
    assert ops["906"].new_title == "Portable Fire Extinguishers" and ops["906"].operation == "add"
    assert ops["Table 1608.2"].new_text == "Town 40 30"
    assert ops["2701.1"].operation == "delete" and ops["K101.1"].operation == "delete" and "G101.1" not in ops


def test_connecticut_entries():
    b = Builder(IBC, "IBC")
    E = ct_sbc.Entry
    for e in (
        E(1, "Amd", ["104.1 General. The building official shall enforce this code and the statutes."]),
        E(1, "Add", ["104.4 Records. The official shall keep records.", "Exceptions:", "1. Old records."]),
        E(1, "Del", ["104.3 Notices. Delete without substitution."]),
        E(1, "Add", ["SPA, EXERCISE (Also known as a swim spa). A spa for exercise."]),
        E(1, "Del", ["Table 1608.2. Delete table."]),
        E(1, "Del", ["Figures 1608.2 (1) and (2). Delete figures."]),
        E(1, "Amd", ["Table 1608.2, Footnote b. New footnote."]),
        E(1, "Del", ["CHAPTER 27 – ELECTRICAL. Delete chapter in its entirety."]),
        E(1, "Amd", ["A17.1-2013 Elevators"], "CHAPTER 35 – REFERENCED STANDARDS"),
    ):
        ct_sbc.apply_entry(b, e, "IBC", "CSBC")
    ops = {o.target_number: o for o in b.ops()}
    assert ops["104.1"].new_text.endswith("and the statutes.") and ops["104.1"].operation == "replace"
    assert ops["104.4"].new_text == "The official shall keep records. Exceptions: 1. Old records."
    assert ops["104.3"].operation == "delete" and ops["Table 1608.2"].operation == "delete"
    assert ops["202:SPA, EXERCISE"].new_text.startswith("(Also known as a swim spa) A spa")
    assert ops["2701.1"].operation == "delete"
    assert any("footnote" in w for w in b.warnings)


def test_connecticut_errata_corrections():
    b = Builder(IBC, "IBC")
    C = ct_sbc.Correction
    ct_sbc.apply_correction(b, C(1, "104.2", "Reference to Section 104.1 should be Section 104.3."), "IBC", "E2")
    ct_sbc.apply_correction(b, C(1, "906.2", "Delete and replace section in its entirety: “Listed and labeled.”"),
                            "IBC", "E2")  # fmt: skip
    ct_sbc.apply_correction(
        b, C(1, "906.1", "The title “Where required” should be removed and new title should read: “Location.” "
                         "Section 906.1 should now read: “In every story.”"), "IBC", "E2"
    )  # fmt: skip
    ops = {o.target_number: o for o in b.ops()}
    assert "104.2" not in ops and b.warnings  # "Section 104.1" is not in 104.2's text
    assert ops["906.2"].new_text == "Listed and labeled."
    assert (ops["906.1"].new_title, ops["906.1"].new_text) == ("Location", "In every story.")


def test_maine_clauses():
    assert me_mubec._quotes('Delete "Table 1.”') == "Delete “Table 1.”"
    assert me_mubec.split_clauses("Delete “a”; and Insert “b” in its place. Delete “c”") == [
        "Delete “a”; and Insert “b” in its place.",
        "Delete “c”",
    ]
    b = Builder(IBC, "IBC")
    run = me_mubec.apply_clause
    run(b, "key", "101.1", "Delete [NAME OF JURISDICTION]; and Insert “State of Maine” in its place.", "r")
    run(b, "key", "1010.2.11", "Insert (within the first paragraph, after “except group H”) “and group E”", "r")
    run(b, "key", "903.2.1.2", "Delete “100”; and Insert “300”", "r")
    run(b, "key", "104.1", "Delete all language in Section 104.1; and Insert “14 MRSA §8101” in its place.", "r")
    run(b, "section", "906", "Delete Section 906 “Fees” in its entirety, without substitution.", "r")
    run(b, "all", None, "Delete all references to “NFPA 70”; and Insert “the state electrical code” in its place.", "r")
    run(b, "key", "104.2", "Insert a new Section 104.2.2 to read: “Applications may be electronic.”", "r")
    ops = {o.target_number: o for o in b.ops()}
    assert ops["101.1"].new_text.endswith("Building Code of State of Maine.")
    assert "except Group H and group E where" in ops["1010.2.11"].new_text
    assert "occupant load is 300 or more" in ops["903.2.1.2"].new_text
    assert ops["104.1"].new_text == "14 MRSA §8101"
    assert ops["906.1"].operation == "delete" and ops["906.2"].operation == "delete"
    assert ops["2701.1"].new_text == "Electrical systems shall comply with the state electrical code."
    assert ops["104.2.2"].operation == "add"
