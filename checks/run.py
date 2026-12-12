"""
Run a project's facts against the accepted controls of its snapshot.

A project file (TOML) gives the address, permit date and project type, the
building elements the work touches, and the facts the rules read:

    address = "15 Jenkins Rd, Bedford, NH"
    permit_date = "2025-03-01"
    project_type = "residential"
    elements = ["photovoltaic array", "interior stairway"]

    [facts.pv]
    present = true
    roof_coverage_pct = 42

Each rule gets one outcome per control it links to:

    PASS        the check holds
    FAIL        the check does not hold and no waiver applies
    WAIVED      an exception of the control applies (cited)
    NEEDS DATA  a fact the precondition, check or a deciding waiver reads is not given
    N/A         the precondition does not hold, or the project gives no facts for that part
                (no [facts.pv] at all: the project has no solar array to check)
    STALE       the rule links to no accepted control in this snapshot

Accepted controls that apply to the project's elements but have no rule are
listed as MANUAL: a person checks them.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .expr import evaluate, explain, missing
from .rules import Rule, link, rules_for

ORDER = ("FAIL", "NEEDS DATA", "STALE", "WAIVED", "PASS", "N/A", "MANUAL")


@dataclass
class Outcome:
    status: str
    rule: Rule | None
    control: object | None = None  # controls.review.ControlView
    origin: str | None = None  # base, state or town: where the section's text comes from
    detail: str = ""
    cite: str | None = None  # the waiver's section


@dataclass
class Report:
    project: dict
    resolution: dict
    snapshot: dict | None
    outcomes: list[Outcome] = field(default_factory=list)
    problem: str | None = None

    def counts(self) -> dict[str, int]:
        out = {s: 0 for s in ORDER}
        for o in self.outcomes:
            out[o.status] += 1
        return {k: v for k, v in out.items() if v}

    @property
    def failed(self) -> bool:
        return any(o.status == "FAIL" for o in self.outcomes)


def load_project(path: Path) -> dict:
    project = tomllib.loads(path.read_text())
    for key in ("address", "project_type"):
        if not project.get(key):
            raise ValueError(f"{path.name}: {key} is required")
    project.setdefault("facts", {})
    project.setdefault("elements", [])
    return project


def evaluate_rule(rule: Rule, control, facts: dict) -> tuple[str, str, str | None]:
    """(status, detail, waiver section) for one rule against one control and the project's facts."""
    gaps = missing(rule.when, facts)
    if gaps and all(g.split(".")[0] not in facts for g in gaps):
        # the project says nothing about this part of a building (no [facts.pv] at all): not in scope
        return "N/A", "the project gives no " + ", ".join(sorted({g.split(".")[0] for g in gaps})) + " facts", None
    if gaps:
        return "NEEDS DATA", "precondition needs " + ", ".join(gaps), None
    if not evaluate(rule.when, facts):
        return "N/A", explain(rule.when, facts), None

    own = {sec for sec, _q, _n in control.exceptions}
    undecided = []
    for w in rule.waivers:
        if w.section not in own:
            raise ValueError(f"rule {rule.section} ({rule.about!r}) waives by {w.section}, "
                             f"which is not an exception of control #{control.id}")  # fmt: skip
        gaps = missing(w.when, facts)
        if gaps:
            undecided += gaps
        elif evaluate(w.when, facts):
            return "WAIVED", explain(w.when, facts), w.section

    gaps = missing(rule.check, facts)
    if gaps:
        return "NEEDS DATA", "check needs " + ", ".join(gaps), None
    if evaluate(rule.check, facts):
        return "PASS", explain(rule.check, facts), None
    if undecided:
        return (
            "NEEDS DATA",
            f"fails ({explain(rule.check, facts)}) unless a waiver applies; it needs " + ", ".join(undecided),
            None,
        )
    return "FAIL", f"{explain(rule.check, facts)}; needs {rule.check}", None


def applies_to_elements(control, elements: list[str]) -> bool:
    """Whether a control's element labels meet any of the project's elements (words either way round)."""
    labels = [x.lower() for x in control.applicability.get("element") or []]
    want = [e.lower() for e in elements]
    return any(a in b or b in a for a in labels for b in want)


def run(conn, project: dict, proposed: bool = False) -> Report:
    """Check the project. With proposed, unreviewed controls are used too (to try rules); their outcomes say so."""
    from controls.review import for_snapshot, load
    from database.connection import tuple_cursor
    from mcp_server.tools import resolve_address

    when = project.get("permit_date") or date.today().isoformat()
    res = resolve_address(conn, project["address"], str(when), project["project_type"])
    report = Report(project, res, None)
    if not res.get("resolved"):
        report.problem = "; ".join(res.get("problems") or ["address not resolved"])
        return report
    if not res["snapshots"]:
        gone = res["no_code_applies"] + res["no_snapshot"]
        report.problem = "; ".join(g["reason"] for g in gone) or "no snapshot"
        return report
    snap = report.snapshot = res["snapshots"][0]

    ids = for_snapshot(conn, snap["snapshot_id"])
    if proposed:
        ids += for_snapshot(conn, snap["snapshot_id"], "proposed")
    controls = load(conn, ids)
    with tuple_cursor(conn) as cur:
        cur.execute("SELECT number, origin FROM snapshot_section WHERE snapshot_id = %s", (snap["snapshot_id"],))
        origin = dict(cur.fetchall())

    facts, checked = project["facts"], set()
    for rule in rules_for(snap["base_document"]):
        linked = link(rule, controls)
        gaps = missing(rule.when, facts)
        if gaps and all(g.split(".")[0] not in facts for g in gaps):
            continue  # the project has no such part (no [facts.deck]): the rule is not about this project
        if not linked:
            kind = "accepted or proposed" if proposed else "accepted"
            detail = f"no {kind} control in {rule.section} says {rule.about!r}"
            report.outcomes.append(Outcome("STALE", rule, detail=detail))
            continue
        for c in linked:
            checked.add(c.id)
            status, detail, cite = evaluate_rule(rule, c, facts)
            report.outcomes.append(Outcome(status, rule, c, origin.get(rule.section), detail, cite))

    for c in controls:
        if c.id not in checked and applies_to_elements(c, project["elements"]):
            n = c.sources[0][1]
            report.outcomes.append(Outcome("MANUAL", None, c, origin.get(n), "no automated check; review by hand"))
    report.outcomes.sort(key=lambda o: ORDER.index(o.status))
    return report
