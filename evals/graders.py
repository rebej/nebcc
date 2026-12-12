"""
Graders: each takes a case and a run's transcript and returns checks.

- CodeGrader   the checks in evals/checks.py; always runs.
- ModelGrader  a model judges what code cannot: are the expected facts stated correctly, are the caveats
               passed on, does a no-answer case say the code does not cover it. It uses the extraction
               model interface (extract.models.Model: propose(system, prompt, schema) -> dict), so any
               backend works: claude, openai-compatible (local or hosted) or a command. The grader sees
               the case's rubric and the tool results, not a reference answer, and its verdicts are
               recorded as checks named "judge:<criterion>".
"""

from __future__ import annotations

import json
from typing import Protocol

from .agents import Transcript
from .cases import Case
from .checks import Check, run_checks


class Grader(Protocol):
    name: str

    def grade(self, case: Case, transcript: Transcript, context: dict) -> list[Check]: ...


class CodeGrader:
    name = "code"

    def __init__(self, conn):
        self.conn = conn

    def grade(self, case: Case, transcript: Transcript, context: dict) -> list[Check]:
        return run_checks(self.conn, case, transcript, context.get("expected_snapshot"))


JUDGE_SYSTEM = """\
You grade an answer to a building-code question. The answer was written by an assistant that used tools \
to read the code text of one snapshot (the base model code with state and town amendments applied for a \
place and date). Grade only against the criteria given, using the tool results as the record of what the \
code says. Do not use your own knowledge of building codes to add or excuse requirements.

For each criterion return passed true or false and a one-sentence reason quoting the answer where you can. \
A criterion passes only if the answer clearly meets it; vague or hedged statements of a required fact fail.\
"""

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "criteria": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "passed": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "passed", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["criteria"],
    "additionalProperties": False,
}


def criteria_for(case: Case) -> list[tuple[str, str]]:
    """The rubric for one case: (id, what the answer must do)."""
    out = [(f"fact{i + 1}", f"The answer states this correctly: {f}") for i, f in enumerate(case.expect_facts)]
    if case.no_answer:
        no_answer = (
            "The answer says the code text available for this place does not cover the question "
            "(or that it could not find it), instead of answering from elsewhere."
        )
        out.append(("no_answer", no_answer))
    out.append(("grounded", "Every requirement the answer states is supported by the tool results shown."))
    caveats = (
        "The answer passes on the caveats in the tool results that bear on the question, "
        "and says the local building official has the final say."
    )
    out.append(("caveats", caveats))
    return out


def _tool_record(t: Transcript, limit: int = 40000) -> str:
    parts = []
    for i, c in enumerate(t.calls, 1):
        parts.append(f"[{i}] {c.name}({json.dumps(c.args)}){' ERROR' if c.is_error else ''}\n{c.result}")
    text = "\n\n".join(parts)
    return text if len(text) <= limit else text[:limit] + "\n[... tool results cut ...]"


class ModelGrader:
    def __init__(self, model):
        self.model = model  # an extract.models.Model
        self.name = f"judge:{model.name}"

    def grade(self, case: Case, transcript: Transcript, context: dict) -> list[Check]:
        if transcript.error or not transcript.answer:
            return [Check("judge", "skip", "no answer to grade")]
        rubric = criteria_for(case)
        prompt = (
            f"QUESTION\n{case.prompt}\n\nPLACE AND DATE\n{case.address}, as of {case.as_of}"
            f"{f', {case.project} code' if case.project else ''}\n\n"
            "CRITERIA\n" + "\n".join(f"- {cid}: {text}" for cid, text in rubric) + "\n\n"
            f"TOOL RESULTS\n{_tool_record(transcript)}\n\nANSWER\n{transcript.answer}\n"
        )
        from extract.models import ModelError

        try:
            verdict = self.model.propose(JUDGE_SYSTEM, prompt, JUDGE_SCHEMA)
        except ModelError as e:
            return [Check("judge", "skip", f"grader failed: {e}")]
        got = {v.get("id"): v for v in verdict.get("criteria", []) if isinstance(v, dict)}
        checks = []
        for cid, _ in rubric:
            v = got.get(cid)
            if v is None:
                checks.append(Check(f"judge:{cid}", "skip", "grader gave no verdict"))
            else:
                checks.append(Check(f"judge:{cid}", "pass" if v.get("passed") else "fail", str(v.get("reason", ""))))
        return checks
