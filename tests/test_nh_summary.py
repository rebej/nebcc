"""
Tests for marked-up amendment documents: applying a marked reprint to base
text, and turning NH summary items into operations. Synthetic lines only; no
PDF or database needed (text here is invented, not ICC text).
"""

from datetime import date

from corpus.amend.markup import apply_markup
from corpus.amend.readers.nh_summary import build_ops, parse_items
from corpus.pdf_markup import MarkedLine


def L(*segs, page=1):
    """A marked line from (kind, text) pairs; a bare string is unmarked text."""
    return MarkedLine(page, [("eq", s) if isinstance(s, str) else s for s in segs])


# ------------------------------------------------------------------ apply_markup


def test_markup_value_change_and_partial_reprint():
    base = "Pipes shall end not less than 6 inches above the roof. Other rules follow here."
    new, failed = apply_markup(base, [("eq", "Pipes shall end not less than "), ("del", "6 "), ("ins", "18 "),
                                      ("eq", "inches above")])  # fmt: skip
    assert new == "Pipes shall end not less than 18 inches above the roof. Other rules follow here." and not failed


def test_markup_change_inside_a_word_boundary():
    base = "A unit of 400 square feet (37 m2) or less."
    segs = [("eq", "A unit of "), ("del", "400 "), ("ins", "600 "), ("eq", "square feet ("), ("del", "37 "),
            ("ins", "56 "), ("eq", "m2) or less.")]  # fmt: skip
    assert apply_markup(base, segs) == ("A unit of 600 square feet (56 m2) or less.", [])


def test_markup_insert_append_and_delete_sentence():
    base = "Systems shall be installed in homes. Exception: not in additions."
    segs = [("eq", "Systems shall "), ("ins", "not "), ("eq", "be "), ("del", "installed "), ("ins", "required "),
            ("eq", "in homes. "), ("del", "Exception: not in additions."), ("ins", "New sentence.")]  # fmt: skip
    assert apply_markup(base, segs) == ("Systems shall not be required in homes. New sentence.", [])


def test_markup_wording_drift_is_placed_but_reported():
    base = "Hose valves shall drain during cold periods. Exception: frostproof valves in semiconditioned space."
    segs = [("eq", "drain during cold periods. "), ("del", "Exception: frostproof valves in semi-conditioned space.")]
    new, failed = apply_markup(base, segs)
    assert new == "Hose valves shall drain during cold periods."
    assert len(failed) == 1 and "approximately" in failed[0]


def test_markup_unplaceable_change_is_reported_not_guessed():
    new, failed = apply_markup("Completely different text.", [("eq", "Nothing alike "), ("del", "here at all")])
    assert new == "Completely different text." and "could not place" in failed[0]


def test_markup_false_underline_is_not_inserted_twice():
    # A table rule under a cell reads as an underline: the word is already in the base.
    base = "USE-OPEN SYSTEMSb Solid pounds (cubic feet) Liquid gallons"
    segs = [("eq", "USE-OPEN "), ("ins", "SYSTEMS"), ("eq", "b Solid pounds (cubic "), ("ins", "feet) "),
            ("eq", "Liquid gallons")]  # fmt: skip
    assert apply_markup(base, segs) == (base, [])


def test_markup_reordered_blocks_align_in_a_second_pass():
    # The base holds the table's footnotes before its body; the reprint has the body first.
    base = (
        "a. Sprinklered buildings with rescue openings qualify. b. Use the other table for sleeping units. "
        "STORY OCCUPANCY Basement, first, second or third story R-2 4 dwelling units Fourth story and higher NP"
    )
    segs = [("eq", "STORY OCCUPANCY Basement, first, second "), ("del", "or"), ("eq", ", third "),
            ("ins", "or fourth "), ("eq", "story R-2 4 dwelling units "), ("del", "Fourth "), ("ins", "Fifth "),
            ("eq", "story and higher NP a. Sprinklered buildings with rescue openings qualify. "
                   "b. Use the other table for sleeping units.")]  # fmt: skip
    new, failed = apply_markup(base, segs)
    assert not failed
    assert new.endswith("Basement, first, second, third or fourth story R-2 4 dwelling units Fifth story and higher NP")


def test_markup_heading_insertion_already_in_title_is_skipped():
    base = "STORY OCCUPANCY rows follow here"
    segs = [("eq", "ROOMS WITH ONE EXIT "), ("ins", "OR ACCESS TO ONE EXIT FOR R-2 "), ("eq", "STORY OCCUPANCY")]
    assert apply_markup(base, segs, title="ROOMS WITH ONE EXIT OR ACCESS TO ONE EXIT FOR R-2") == (base, [])


def test_markup_cell_between_repeated_cells_is_reported_not_misplaced():
    # Only repeated "NA" cells before the new value: it could belong to any row, so it is left out.
    base = "Gas H-2 NA NA 1,000 NA NA Liquid NA NA NL NA NA Solid H-3 NA NA NA"
    segs = [("eq", "NA NA "), ("ins", "(10,000)")]
    new, failed = apply_markup(base, segs)
    assert new == base and len(failed) == 1 and "(10,000)" in failed[0]


def test_markup_insertion_merged_into_a_base_token_is_already_there():
    base = "Water-reactive solids 3 Not Required Required 2g Not Required Required SPECIAL USES"
    segs = [("eq", "Water-reactive solids 3 Not Required Required "), ("ins", "2"),
            ("eq", "g Not Required Required SPECIAL USES")]  # fmt: skip
    assert apply_markup(base, segs) == (base, [])


# ------------------------------------------------------------------ NH summary items

BASE = {
    "R101.1": ("Title", "These provisions are the code of [NAME OF JURISDICTION].", "h1"),
    "R313.2": ("Sprinklers", "A sprinkler system shall be installed in dwellings.", "h2"),
    "R202:DRAIN": ("DRAIN", "The lowest pipe.", "h3"),
    "N1101.1": ("Scope", "Energy scope text.", "h4"),
    "N1101.2": ("Compliance", "Energy compliance text.", "h5"),
    "R401.1": ("Old one", "First text.", "h6"),
    "R401.2": ("Old two", "Second text.", "h7"),
    "R401.3": ("Gone", "Removed text.", "h8"),
}


def summary_lines():
    return [
        L("International Residential Code® 2021 amendments", page=10),
        L("Amend Section R101.1 as follows (RE-21-01-23):"),
        L("R101.1 Title. These provisions are the code of ", ("del", "[NAME OF JURISDICTION]"),
          ("ins", "New Hampshire"), "."),  # fmt: skip
        L("Amend Section R202 adding the definitions as follows (RE-21-04-23-R1 and RE-21-32-23-"),
        L("R2):"),
        L(("ins", "WIDGET. A small device.")),
        L("DRAIN. The lowest pipe. ", ("ins", "Includes extensions.")),
        L("Amend Section R313.2 as follows (RE-21-07-25):"),
        L("R313.2 Sprinklers. A sprinkler system shall ", ("ins", "not "), "be ", ("del", "installed "),
          ("ins", "required "), "in dwellings."),  # fmt: skip
        L("Amend Section R401 as follows (RE-21-09-23):"),
        L(("ins", "R401.1 New one. Inserted section text.")),
        L("R401.", ("del", "1"), ("ins", "2 "), "Old one."),
        L("R401.", ("del", "2"), ("ins", "3 "), "Old two."),
        L(("del", "R401.3 Gone. Removed text.")),
        L("Delete Chapter 11 in its entirety and add the following (RE-21-26-23):"),
        L("CHAPTER 11"),
        L(("ins", "Delete Chapter 11 in its entirety and replace with the following:")),
        L(("ins", "N1101.1 Buildings shall follow the energy code as amended.")),
        L("End of International Residential Code® 2021 amendments"),
        L("International Building Code® 2021 amendments"),
        L("Amend Section 101.1 as follows (BD-21-01-23):"),
        L("101.1 Title. ", ("ins", "IBC text.")),
    ]


def test_parse_items_parts_headings_and_wrapped_ids():
    items = parse_items(summary_lines())
    irc = [i for i in items if i.code == "IRC"]
    assert [i.verb for i in irc] == ["Amend", "Amend", "Amend", "Amend", "Delete"]
    assert irc[1].ids == ["RE-21-04-23-R1", "RE-21-32-23-R2"]  # heading wrapped mid-id
    assert irc[2].effective == date(2025, 7, 1) and irc[0].effective is None
    assert [i.code for i in items].count("IBC") == 1


def test_build_ops_end_to_end():
    gen = build_ops(parse_items(summary_lines()), "IRC", BASE)
    ops = {o.target_number: o for o in gen.ops}
    assert ops["R101.1"].operation == "replace" and ops["R101.1"].new_text.endswith("of New Hampshire.")
    assert ops["R313.2"].new_text == "A sprinkler system shall not be required in dwellings."
    assert ops["R313.2"].in_force_start == date(2025, 7, 1)
    assert ops["R202:WIDGET"].operation == "add" and ops["R202:WIDGET"].new_text == "A small device."
    assert ops["R202:DRAIN"].new_text == "The lowest pipe. Includes extensions."
    # Renumbering: R401.1 -> R401.2 -> R401.3, a new R401.1, and the old R401.3 struck.
    assert ops["R401.1"].new_text == "Inserted section text."
    assert ops["R401.2"].new_text == "First text." and ops["R401.3"].new_text == "Second text."
    # Chapter 11 replaced: every N11 section deleted except the one re-added.
    assert ops["N1101.2"].operation == "delete"
    assert ops["N1101.1"].operation == "replace" and "energy code as amended" in ops["N1101.1"].new_text
    assert gen.warnings == []
    assert "IBC text." not in str([o.new_text for o in gen.ops])  # other parts are not mixed in


def test_tagged_table_heading_starts_a_chunk_and_new_table_is_added():
    base = {"414.2.5": ("Storage", "Materials shall follow Sections 414.2.5.1 through 414.2.5.3.", "h1")}
    lines = [
        L("International Building Code® 2021 amendments"),
        L("Amend Section 414 as follows (BD-21-13-23):"),
        L("414.2.5 Storage. Materials shall follow Sections 414.2.5.1 through ", ("del", "414.2.5.3"),
          ("ins", "414.2.5.4"), "."),  # fmt: skip
        L("[F] TABLE 414.2.5(3) "),
        L("GAS LIMITS ", ("ins", "PER CONTROL AREA")),
        L(("ins", "Gaseous 390,000 cu. ft. Liquefied 40,000 lbs. Notes follow for each row here.")),
        L("End of International Building Code® 2021 amendments"),
    ]
    gen = build_ops(parse_items(lines), "IBC", base)
    ops = {o.target_number: o for o in gen.ops}
    assert ops["414.2.5"].new_text.endswith("through 414.2.5.4.")
    assert ops["Table 414.2.5(3)"].operation == "add" and "390,000" in ops["Table 414.2.5(3)"].new_text
    assert "390,000" not in ops["414.2.5"].new_text and gen.warnings == []


def test_wrapped_section_reference_is_not_a_heading():
    sample = "Sample text. Increases apply where sprinklered in accordance with Section 903.3."
    base = {"101.5": ("Sample", sample, "h1"), "903.3": ("Sprinklers", "Install sprinklers.", "h2")}
    lines = [
        L("International Building Code® 2021 amendments"),
        L("Amend Section 101.5 as follows (BD-21-02-23):"),
        L("101.5 Sample. Sample text. Increases apply where sprinklered in accordance with Section "),
        L("903.3. ", ("ins", "A new note.")),
        L("End of International Building Code® 2021 amendments"),
    ]
    ops = {o.target_number: o for o in build_ops(parse_items(lines), "IBC", base).ops}
    assert set(ops) == {"101.5"} and ops["101.5"].new_text.endswith("A new note.")


def test_build_ops_skip_override_is_reported():
    gen = build_ops(parse_items(summary_lines()), "IRC", BASE, {"RE-21-07-25": "not wanted"})
    assert "R313.2" not in {o.target_number for o in gen.ops}
    assert any("not wanted" in w for w in gen.warnings)
