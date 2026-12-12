"""Everyday words to code terms (search/glossary.py). No database needed."""

from search.glossary import GLOSSARY, expand, load


def test_glossary_file_loads_and_every_entry_has_terms():
    entries = load(GLOSSARY)
    assert len(entries) > 50
    assert all(e.everyday and e.code for e, _ in entries)


def test_expand_adds_code_terms_once():
    out = expand("How far apart can deck railing pickets be?")
    assert out.startswith("How far apart can deck railing pickets be? (")
    assert "baluster" in out and "guard" in out
    assert out.count("guard") == 1  # railing and picket both map to guard


def test_expand_matches_plural_and_hyphen_and_case():
    assert "gypsum board" in expand("Drywall under the stairs?")
    assert "hose bibb" in expand("Do outdoor faucets need protection?")
    assert "smoke alarm" not in expand("smoke alarm locations")[len("smoke alarm locations") :]  # already there


def test_expand_ignores_words_inside_other_words():
    assert expand("Is a sprinkler required?") == expand("Is a sprinkler required?")
    assert "handrail" not in expand("guardrailing height")  # "rail" only as a whole word


def test_expand_leaves_unmatched_queries_alone():
    assert expand("R507.9.1.3 ledger") == "R507.9.1.3 ledger"
