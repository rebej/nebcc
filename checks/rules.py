"""
Rule files: how an accepted control becomes an automated check.

One TOML file per base code, checks/rules/<document id>.toml:

    [[rule]]
    section = "R324.6.2"                 # the control's source section
    about = "not more than 50 percent"   # words of the control's statement that pick it
    title = "PV ridge setback, arrays up to half the roof"
    when = "pv.present and pv.roof_coverage_pct <= 50"   # precondition (default: always)
    check = "pv.ridge_setback_in >= 18"

    [[rule.waiver]]                      # an exception that lifts the requirement
    section = "R324.6.1"                 # must be one of the control's own exception links
    when = "pv.roof_coverage_pct <= 50 and pv.common_horizontal_ridge"

Rules name a control by section and statement words, not by database id, so the
same file works on any installation. A rule that matches no accepted control in
the snapshot is reported as stale: its section was amended away, or the control
was re-extracted or not accepted, and the rule needs a look. Rules are written
in your own words and numbers; they never copy code text.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .expr import parse

RULES_DIR = Path(__file__).resolve().parent / "rules"


@dataclass
class Waiver:
    section: str
    when: str


@dataclass
class Rule:
    section: str
    about: str
    title: str
    check: str
    when: str = "true"
    waivers: list[Waiver] = field(default_factory=list)


def load_rules(path: Path) -> list[Rule]:
    data = tomllib.loads(path.read_text())
    rules = []
    for i, r in enumerate(data.get("rule", []), 1):
        try:
            rule = Rule(section=r["section"], about=r["about"], title=r.get("title") or r["about"],
                        check=r["check"], when=r.get("when", "true"),
                        waivers=[Waiver(w["section"], w["when"]) for w in r.get("waiver", [])])  # fmt: skip
        except KeyError as e:
            raise ValueError(f"{path.name} rule {i}: missing {e.args[0]}") from None
        for expr in (rule.check, rule.when, *(w.when for w in rule.waivers)):
            parse(expr)  # fail on load, not halfway through a run
        rules.append(rule)
    return rules


def rules_for(document_id: str) -> list[Rule]:
    path = RULES_DIR / f"{document_id}.toml"
    return load_rules(path) if path.exists() else []


def link(rule: Rule, controls: list) -> list:
    """The accepted controls a rule checks: same source section, statement containing its words."""
    words = rule.about.lower()
    return [c for c in controls if any(n == rule.section for _, n, _, _ in c.sources) and words in c.statement.lower()]
