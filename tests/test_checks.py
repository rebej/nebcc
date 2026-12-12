"""Automated control tests: the expression language, rule linking and outcomes (no database)."""

from dataclasses import dataclass, field

import pytest

from checks.expr import ExprError, evaluate, explain, facts_used, missing, parse
from checks.rules import RULES_DIR, Rule, Waiver, link, load_rules
from checks.run import applies_to_elements, evaluate_rule

FACTS = {"pv": {"present": True, "coverage": 42, "setback": 12}, "roof": {"snow": 20}, "vent": 30}


@dataclass
class FakeControl:
    id: int
    statement: str
    sources: list = field(default_factory=list)
    exceptions: list = field(default_factory=list)  # (section, quote, note)
    applicability: dict = field(default_factory=dict)


def test_expressions():
    assert evaluate("pv.present and pv.coverage <= 50", FACTS) is True
    assert evaluate("vent >= max(18, roof.snow + 6)", FACTS) is True
    assert evaluate("not pv.present or 1 < pv.setback < 18", FACTS) is True
    assert evaluate("'x' == 'x' and true", FACTS) is True
    assert facts_used("pv.setback >= max(18, roof.snow + 6)") == ["pv.setback", "roof.snow"]
    assert missing("pv.width >= 36 and pv.present", FACTS) == ["pv.width"]
    assert explain("pv.present and pv.setback >= 18", FACTS) == "pv.present = true; pv.setback = 12"


@pytest.mark.parametrize("bad", ["__import__('os')", "pv.setback.__class__()", "[1, 2]", "x if y else z", "open('f')"])
def test_expressions_refuse_anything_else(bad):
    with pytest.raises(ExprError):
        parse(bad)


def test_link_by_section_and_words():
    a = FakeControl(1, "Setback of 18 in where arrays cover not more than 50 percent", [("D", "R1", "s", True)])
    b = FakeControl(2, "Setback of 36 in where arrays cover more than 50 percent", [("D", "R1", "s", True)])
    c = FakeControl(3, "Setback of 18 in where arrays cover not more than 50 percent", [("D", "R2", "s", True)])
    rule = Rule("R1", "not more than 50", "t", "true")
    assert [x.id for x in link(rule, [a, b, c])] == [1]


def _rule(**kw):
    base = dict(section="R1", about="x", title="t", check="pv.setback >= 18", when="pv.present")
    return Rule(**{**base, **kw})


def test_outcomes():
    ctl = FakeControl(1, "x", exceptions=[("R1", "q", None)])
    assert evaluate_rule(_rule(), ctl, FACTS)[0] == "FAIL"
    assert evaluate_rule(_rule(check="pv.setback >= 10"), ctl, FACTS)[0] == "PASS"
    assert evaluate_rule(_rule(when="not pv.present"), ctl, FACTS)[0] == "N/A"
    assert evaluate_rule(_rule(check="pv.width >= 36"), ctl, FACTS)[:2] == ("NEEDS DATA", "check needs pv.width")
    # a precondition on a part the project never mentions is out of scope; a gap inside a mentioned part is not
    assert evaluate_rule(_rule(when="deck.present"), ctl, FACTS)[:2] == ("N/A", "the project gives no deck facts")
    assert evaluate_rule(_rule(when="pv.other"), ctl, FACTS)[0] == "NEEDS DATA"
    waived = evaluate_rule(_rule(waivers=[Waiver("R1", "pv.coverage <= 50")]), ctl, FACTS)
    assert waived[0] == "WAIVED" and waived[2] == "R1"
    # a failing check whose waiver cannot be decided needs data rather than failing
    assert evaluate_rule(_rule(waivers=[Waiver("R1", "pv.ridge")]), ctl, FACTS)[0] == "NEEDS DATA"


def test_waiver_must_be_an_exception_of_the_control():
    with pytest.raises(ValueError, match="not an exception"):
        evaluate_rule(_rule(waivers=[Waiver("R9", "true")]), FakeControl(1, "x"), FACTS)


def test_elements():
    ctl = FakeControl(1, "x", applicability={"element": ["interior stairway"]})
    assert applies_to_elements(ctl, ["stairway"]) and not applies_to_elements(ctl, ["deck"])


def test_shipped_rule_files_load():
    files = sorted(RULES_DIR.glob("*.toml"))
    assert files
    for f in files:
        assert load_rules(f)
