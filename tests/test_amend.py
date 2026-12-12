"""The shared amendment layer: registry, rules, overrides, expected summaries."""

import pytest

from corpus.amend import expect, get
from corpus.amend.core import Builder, Generated, Item, targets_in
from corpus.amend.rules import DEFAULT_RULES, Rule, interpret, with_rules, without_rules

BASE = {
    "R101.1": ("Title", "These provisions shall be known as the Residential Code.", "a" * 64),
    "R302.1": ("Exterior walls", "Walls shall comply with Section P2904.", "b" * 64),
    "R302.2": ("Townhouses", "Walls separating townhouses shall be fire-resistant.", "c" * 64),
    "R302.2.1": ("Continuity", "The wall shall be continuous.", "d" * 64),
}


def run(instruction, body=(), overrides=(), rules=DEFAULT_RULES):
    b = Builder(BASE, "IRC")
    item = Item(7, instruction, list(body))
    targets = [b.key(t) for t in targets_in(instruction)]
    interpret(b, item, targets, "TEST", rules, list(overrides))
    return b, {o.target_number: o for o in b.ops()}


def test_registry_knows_the_generators():
    assert get("ma-780cmr") and get("nh-summary")
    with pytest.raises(ValueError, match="unknown generator"):
        get("nope")


def test_rule_names_are_unique():
    names = [r.name for r in DEFAULT_RULES]
    assert len(names) == len(set(names))


def test_each_outcome_is_traced():
    b, ops = run('Revise section R302.1 by deleting "Section P2904" and replacing with "NFPA 13D"')
    assert ops["R302.1"].new_text == "Walls shall comply with NFPA 13D."
    assert [(t.rule, t.outcome, t.targets) for t in b.trace] == [("substitute-quoted", "applied", ["R302.1"])]

    b, _ = run('Revise section R302.1 by deleting "no such words" and replacing with "x"')
    assert b.trace[0].outcome == "skipped" and "not found" in b.warnings[0]

    b, ops = run("Delete subsections R302.2 through R302.2.1")
    assert {k for k, o in ops.items() if o.operation == "delete"} == {"R302.2", "R302.2.1"}
    assert b.trace[0].rule == "delete-sections"


def test_overrides_skip_retarget_or_force_a_rule():
    b, ops = run("Delete section R302.2", overrides=[{"match": "Delete section R302.2", "skip": "kept on purpose"}])
    assert not ops and "kept on purpose" in b.warnings[0] and b.trace[0].rule == "override"

    b, ops = run("Delete the section", overrides=[{"match": "Delete the section", "target": "R302.2.1"}])
    assert ops["R302.2.1"].operation == "delete"

    b, ops = run(
        "Replace R101.1 as follows:",
        ["R101.1 Title. These provisions shall be known as the Massachusetts Residential Code."],
        overrides=[{"match": "Replace R101.1", "page": 7, "rule": "replace-sections"}],
    )
    assert "Massachusetts" in ops["R101.1"].new_text and b.trace[0].rule == "replace-sections"


def test_rule_lists_can_be_extended_and_trimmed():
    def insert_at_end(c):
        if "insert at the end" not in c.low:
            return False
        title, text = c.need_target()
        c.b.put(c.target, title, text + " Where required by ordinance.", c.ref)
        return True

    rules = with_rules(DEFAULT_RULES, Rule("insert-at-end", insert_at_end), before="replace-sections")
    b, ops = run("Section R302.2.1 insert at the end", rules=rules)
    assert ops["R302.2.1"].new_text.endswith("ordinance.") and b.trace[0].rule == "insert-at-end"

    b, _ = run("Delete section R302.2", rules=without_rules(DEFAULT_RULES, "delete-sections", "replace-sections"))
    assert b.trace[0].rule == "unrecognised" and "not recognised" in b.warnings[0]
    with pytest.raises(ValueError):
        without_rules(DEFAULT_RULES, "no-such-rule")


def test_phrase_change_and_word_rules():
    b, ops = run("R302.1 Change Section P2904 to NFPA 13D.")
    assert ops["R302.1"].new_text == "Walls shall comply with NFPA 13D."
    assert b.trace[0].rule == "change-text"

    _, ops = run("R302.2 Add the words and continuous to end of section.")
    assert ops["R302.2"].new_text == "Walls separating townhouses shall be fire-resistant and continuous."

    _, ops = run("R302.1 Delete the words with Section P2904 replace with NFPA 13D")
    assert ops["R302.1"].new_text == "Walls shall comply NFPA 13D."

    b, ops = run("R302.1 Change Section P9999 to NFPA 13D.")
    assert not ops and "not found" in b.warnings[0]


def test_numbered_instruction_takes_unnumbered_text():
    _, ops = run("R302.2.1 Revise subsection as follows.", ["The wall shall be continuous to the roof."])
    assert ops["R302.2.1"].new_text == "The wall shall be continuous to the roof."
    b, ops = run("R302.2.1 Revise subsection as follows.", ["Strike the words to the roof."])
    assert not ops


def test_expected_summary_round_trip_and_compare(tmp_path):
    b, _ = run("Delete subsections R302.2 through R302.2.1")
    summary = expect.summarize(Generated(b.ops(), b.warnings, 1, b.trace), "f" * 64)
    assert "fire-resistant" not in str(summary)  # no text, only numbers, rule names and hashes
    expect.write("X", summary, tmp_path)
    assert expect.compare(expect.read("X", tmp_path), summary) == []
    changed = dict(summary, ops=summary["ops"][:1], items=[[7, "", "replace-sections", "applied", []]])
    diffs = expect.compare(summary, changed)
    assert any("op gone" in d for d in diffs) and any("item 0" in d for d in diffs)
    assert expect.compare(summary, dict(summary, source_sha256="0" * 64))[0].startswith("the source document")


@pytest.mark.parametrize("set_name", expect.generated_sets())
def test_generated_set_matches_expected_summary(set_name):
    """Regenerates each set from the user's copy of its source; skipped when it is not downloaded."""
    from corpus.amend.load import generate_set
    from database.connection import connect
    from sources.manifest import sha256_of

    old = expect.read(set_name)
    assert old is not None, f"no tests/expected/amendments/{set_name}.json; run `just amendments-expect --update`"
    try:
        gen, inputs = generate_set(connect(), expect.SETS_DIR / f"{set_name}.toml")
    except FileNotFoundError:
        pytest.skip(f"source of {set_name} not downloaded")
    digest = expect.inputs_sha256([sha256_of(i.path) for i in inputs])
    diffs = expect.compare(old, expect.summarize(gen, digest))
    assert diffs == [], "\n".join(diffs)


def _run_on(base, instruction, body=(), region=""):
    b = Builder(base, "IRC")
    item = Item(7, instruction, list(body), region)
    interpret(b, item, [b.key(t) for t in targets_in(instruction)], "TEST", DEFAULT_RULES)
    return b, {o.target_number: o for o in b.ops()}


SAMPLE = {
    "R311.3.1": (
        "Landings",
        "Landings shall be at most 1 inch low. Exception: The outside landing shall be at most "
        "7 inches low where the door swings in. Landings not at grade need a stair.",
        "e" * 64,
    ),
    "R324.6.2.1": (
        "Setback",
        "Where sprinklered per NFPA 13D or P2904, setbacks shall comply with one of the "
        "following: 1. Small arrays: 18 inches. 2. Large arrays: 36 inches.",
        "f" * 64,
    ),
    "R107.1": ("General", "Temporary permits are allowed.", "g" * 64),
}


def test_only_the_exception_is_replaced():
    _, ops = _run_on(
        SAMPLE,
        "Revise and replace section R311.3.1 Landings - Exception as follows:",
        ["Exception: The outside landing shall be at most 8 inches low where the door swings in."],
    )
    assert ops["R311.3.1"].new_text == ("Landings shall be at most 1 inch low. Exception: The outside landing shall be "
                                        "at most 8 inches low where the door swings in. Landings not at grade need a "
                                        "stair.")  # fmt: skip


def test_new_lead_in_keeps_the_base_list():
    _, ops = _run_on(SAMPLE, "Revise and replace section R324.6.2.1 as follows:",
                     ["R324.6.2.1 Setback. Where sprinklered per NFPA 13D, setbacks shall comply with one of the "
                      "following:"])  # fmt: skip
    assert ops["R324.6.2.1"].new_text == (
        "Where sprinklered per NFPA 13D, setbacks shall comply with one of the "
        "following: 1. Small arrays: 18 inches. 2. Large arrays: 36 inches."
    )


def test_appendix_numbers_and_unnamed_sections():
    _, ops = _run_on(
        SAMPLE,
        "Add a new section AQ 107 and subsection 107.1 as follows:",
        ["107.1 Egress. Only one door is needed."],
        region="APPENDIX AQ - TINY HOUSES",
    )
    assert "AQ107.1" in ops and "R107.1" not in ops
    b, ops = _run_on(
        SAMPLE,
        "Revise and replace section R311.3.1 as follows:",
        ["R311.3.1 Landings. New landing rule.", "R405.3 Other code. Not this section."],
    )
    assert set(ops) == {"R311.3.1"} and "R405.3" in b.warnings[0]
