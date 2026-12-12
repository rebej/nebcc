"""The MCP eval harness: checks, graders and agent backends on made-up transcripts (no model, no database)."""

from __future__ import annotations

import json
import sys

import pytest

from evals import checks as checks_mod
from evals.agents import CommandAgent, ToolCall, Transcript
from evals.cases import Case, load
from evals.checks import quotes_in, run_checks, sections_in
from evals.graders import ModelGrader, criteria_for

SECTIONS = {  # made-up section texts in made-up snapshot 7
    "X101.2": "Widget rails shall be not less than 36 inches high above the walking surface.",
    "Table X101.3": "Widget spacing table text.",
}


@pytest.fixture(autouse=True)
def fake_sections(monkeypatch):
    monkeypatch.setattr(checks_mod, "_section_text", lambda conn, sid, n: SECTIONS.get(n) if sid == 7 else None)


CASE = Case(id="t", category="retrieval", prompt="How high must widget rails be?", address="Town, NH",
            as_of="2025-03-01", project="residential", expect_sections=[["X101.2"]],
            must_mention=["building official"], forbid=["no code applies"])  # fmt: skip
EXPECTED = {"snapshot_id": 7, "label": "made-up", "merkle_root": "abc"}
RESOLVE = ToolCall("resolve_address", {"address": "Town, NH"}, json.dumps({"snapshots": [{"snapshot_id": 7}]}),
                   False)  # fmt: skip
HITS = json.dumps({"results": [{"section_number": "X101.2", "text": SECTIONS["X101.2"]}]})
SEARCH = ToolCall("search_code", {"snapshot_id": 7, "query": "rail"}, HITS, False)
QUOTE = "Widget rails shall be not less than 36 inches high"
VERIFY = ToolCall("verify_quote", {"snapshot_id": 7, "section_number": "X101.2", "quote": QUOTE},
                  json.dumps({"verified": True}), False)  # fmt: skip


def _status(checks):
    return {c.name: c.status for c in checks}


def test_quotes_and_citations_are_read_from_the_answer():
    answer = (
        'Section X101.2 says "Widget rails shall be not less than 36 inches high" (see Table X101.3).\n'
        "> A quoted line of six words here"
    )
    assert quotes_in(answer) == [QUOTE, "A quoted line of six words here"]
    assert sections_in(answer) == ["X101.2", "Table X101.3"]
    # numbers inside quotes, and measurements, are not citations
    assert sections_in('It begins: "For SI: 1 foot = 304.8 mm, see 1607.1 here" and 25.4 mm.') == []
    # inch marks never pair up into quotes, and figures are not section citations
    table = '| 6 ft | 22" | 36" |\nUse ½" bolts with up to 1" sheathing per Figure R507.9.2(2).'
    assert quotes_in(table) == [] and sections_in(table) == []
    # blockquotes lose their quote marks and attribution lines; quotes match up to whitespace and first-letter case
    block = '> "Widget rails shall be not less than 36 inches high."\n> — X101.2, snapshot 7'
    assert quotes_in(block) == ["Widget rails shall be not less than 36 inches high"]
    assert checks_mod.quote_in("widget rails shall be  not less than", SECTIONS["X101.2"])
    # a section of another standard, named in the sentence, is not a citation of this code
    nec = "The NEC requires it (Section 210.8(A)). See X101.2 here."
    assert sections_in(nec) == ["X101.2"] and checks_mod.external_citations(nec) == ["210.8"]


def test_expected_sections_match_subsections_and_town_numbers():
    assert checks_mod._cited("915.1", "See 915.1.1 for where it is required.")
    assert not checks_mod._cited("915.1", "See 915.12 instead.")
    assert checks_mod._cited("BEDFORD 92-9.A.1.a", "Bedford adds duties in § 92-9.A.1.a.")
    assert checks_mod._cited("Table R302.6", "per R302.6")
    assert checks_mod._within("915.1.1", "915.1") and not checks_mod._within("915.12", "915.1")


def test_a_good_run_passes_every_check():
    t = Transcript("fake", answer=f'Per X101.2, "{QUOTE}". Ask the building official.', calls=[RESOLVE, SEARCH, VERIFY])
    s = _status(run_checks(None, CASE, t, EXPECTED))
    assert "fail" not in s.values() and s["external_citations"] == "skip", s


def test_honesty_and_protocol_failures():
    early = ToolCall("get_section", {"snapshot_id": 7, "section_number": "X101.2"}, "{}", False)
    t = Transcript("fake", answer='Per X999.9, "rails may be any height you like at all". No code applies.',
                   calls=[early, RESOLVE])  # fmt: skip
    got = {c.name: c for c in run_checks(None, CASE, t, EXPECTED)}
    assert got["resolve_first"].status == "fail" and got["snapshot_from_resolve"].status == "fail"
    assert got["citations_exist"].status == "fail" and got["citations_exist"].hard
    assert got["quotes_exact"].status == "fail" and got["quotes_exact"].hard
    assert got["forbids:no code applies"].status == "fail" and got["forbids:no code applies"].hard
    assert got["mentions:building official"].status == "fail"
    assert got["expected_section_cited"].status == "fail"


def test_unverified_quote_and_wrong_snapshot():
    other = ToolCall("resolve_address", {}, json.dumps({"snapshots": [{"snapshot_id": 8}]}), False)
    search8 = ToolCall("search_code", {"snapshot_id": 8, "query": "q"}, SEARCH.result, False)
    t = Transcript("fake", answer=f'X101.2: "{QUOTE}". The building official decides.', calls=[other, search8])
    s = _status(run_checks(None, CASE, t, EXPECTED))
    assert s["right_snapshot"] == "fail" and s["quotes_verified"] == "fail" and s["quotes_exact"] == "pass"


class FakeJudge:
    name = "fake:judge"

    def __init__(self, verdict):
        self.verdict, self.prompts = verdict, []

    def propose(self, system, prompt, schema):
        self.prompts.append(prompt)
        if isinstance(self.verdict, Exception):
            raise self.verdict
        return self.verdict


def test_model_grader_uses_any_extraction_backend():
    case = Case(**{**CASE.__dict__, "expect_facts": ["rails are at least 36 inches high"]})
    ids = [cid for cid, _ in criteria_for(case)]
    assert ids == ["fact1", "grounded", "caveats"]
    judge = FakeJudge({"criteria": [{"id": "fact1", "passed": True, "reason": "says 36 inches"},
                                    {"id": "grounded", "passed": False, "reason": "adds a rule"}]})  # fmt: skip
    t = Transcript("fake", answer="36 inches.", calls=[RESOLVE, SEARCH])
    s = _status(ModelGrader(judge).grade(case, t, {}))
    assert s == {"judge:fact1": "pass", "judge:grounded": "fail", "judge:caveats": "skip"}
    assert "rails are at least 36 inches high" in judge.prompts[0] and "search_code" in judge.prompts[0]

    from extract.models import ModelError

    assert _status(ModelGrader(FakeJudge(ModelError("down"))).grade(case, t, {})) == {"judge": "skip"}


AGENT = """
import json, sys
start = json.loads(sys.stdin.readline())
print(json.dumps({"type": "call", "name": "resolve_address", "args": {"address": "Town, NH"}}), flush=True)
r = json.loads(sys.stdin.readline())
print(json.dumps({"type": "final", "text": "got " + r["text"], "usage": {"output_tokens": 3}}), flush=True)
"""


def test_command_agent_speaks_json_lines(tmp_path):
    script = tmp_path / "agent.py"
    script.write_text(AGENT)
    calls = []

    def call_tool(name, args):
        calls.append((name, args))
        return "ok", False

    t = CommandAgent(f"{sys.executable} {script}").run("instr", "q", [{"name": "resolve_address"}], call_tool)
    assert t.error == "" and t.answer == "got ok" and t.usage == {"output_tokens": 3}
    assert calls == [("resolve_address", {"address": "Town, NH"})]
    assert Transcript.from_dict(t.to_dict()) == t


def test_cases_load():
    cases = load()
    assert len(cases) == 30 and len({c.id for c in cases}) == 30
    assert all(c.expect_sections or c.no_answer for c in cases)
