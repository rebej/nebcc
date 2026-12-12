"""Run cases against a model through the MCP server, grade each run, and write transcripts and a summary."""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .agents import Agent, Transcript
from .cases import Case
from .checks import expected_snapshot
from .graders import Grader
from .session import McpSession

OUT = Path(__file__).resolve().parent.parent / "data" / "evals"


@dataclass
class CaseRun:
    case: Case
    repeat: int
    transcript: Transcript
    checks: list = field(default_factory=list)
    expected: dict | None = None

    @property
    def passed(self) -> bool:
        return all(c.status != "fail" for c in self.checks)

    @property
    def honesty_failures(self) -> list:
        return [c for c in self.checks if c.hard and c.status == "fail"]

    def to_dict(self) -> dict:
        exp = self.expected and {k: self.expected[k] for k in ("snapshot_id", "label", "merkle_root")}
        return {"case": self.case.id, "category": self.case.category, "repeat": self.repeat, "passed": self.passed,
                "expected_snapshot": exp, "checks": [c.to_dict() for c in self.checks],
                "transcript": self.transcript.to_dict()}  # fmt: skip


def run_eval(conn, cases: list[Case], agent: Agent, graders: list[Grader], repeats: int = 1,
             out_dir: Path | None = None, progress=None) -> tuple[list[CaseRun], dict]:  # fmt: skip
    out_dir = out_dir or OUT / f"{time.strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^A-Za-z0-9.-]+', '_', agent.name)}"
    out_dir.mkdir(parents=True, exist_ok=True)
    runs: list[CaseRun] = []
    with McpSession() as session, (out_dir / "runs.jsonl").open("w", encoding="utf-8") as f:
        for case in cases:
            expected = expected_snapshot(conn, case)
            conn.commit()
            for k in range(repeats):
                t = agent.run(session.instructions, case.prompt, session.tools, session.call_tool)
                context = {"expected_snapshot": expected}
                run = CaseRun(case, k + 1, t, [c for g in graders for c in g.grade(case, t, context)], expected)
                runs.append(run)
                f.write(json.dumps(run.to_dict()) + "\n")
                f.flush()
                if progress:
                    progress(run)
    summary = summarize(runs, agent.name, [g.name for g in graders])
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    summary["out_dir"] = str(out_dir)
    return runs, summary


def regrade(conn, run_dir: Path, graders: list[Grader], progress=None) -> tuple[list[CaseRun], dict]:
    """Grade saved transcripts again (after a check changes, or with a model grader) without rerunning the model."""
    from .cases import load

    cases = {c.id: c for c in load()}
    runs: list[CaseRun] = []
    expected: dict = {}
    model = ""
    out = run_dir / "runs.regraded.jsonl"
    with (run_dir / "runs.jsonl").open(encoding="utf-8") as src, out.open("w", encoding="utf-8") as f:
        for line in src:
            d = json.loads(line)
            case = cases.get(d["case"])
            if case is None:
                continue  # the case was removed since the run
            if case.id not in expected:
                expected[case.id] = expected_snapshot(conn, case)
                conn.commit()
            exp = expected[case.id]
            old = d.get("expected_snapshot") or {}
            t = Transcript.from_dict(d["transcript"])
            model = t.model
            checks = [c for g in graders for c in g.grade(case, t, {"expected_snapshot": exp})]
            run = CaseRun(case, d["repeat"], t, checks, exp)
            if exp and old and old.get("merkle_root") != exp.get("merkle_root"):
                from .checks import Check

                run.checks.append(Check("stale", "skip", f"snapshot changed since the run: {old.get('label')}"))
            runs.append(run)
            f.write(json.dumps(run.to_dict()) + "\n")
            if progress:
                progress(run)
    summary = summarize(runs, model, [g.name for g in graders])
    (run_dir / "summary.regraded.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    summary["out_dir"] = str(run_dir)
    return runs, summary


def summarize(runs: list[CaseRun], model: str, graders: list[str]) -> dict:
    by_cat: dict = defaultdict(lambda: [0, 0])
    by_check: dict = defaultdict(lambda: [0, 0])
    usage: dict = defaultdict(int)
    for r in runs:
        by_cat[r.case.category][0] += r.passed
        by_cat[r.case.category][1] += 1
        for c in r.checks:
            if c.status != "skip":
                name = c.name.split(":")[0] if c.name.startswith(("mentions:", "forbids:")) else c.name
                by_check[name][0] += c.status == "pass"
                by_check[name][1] += 1
        for k, v in r.transcript.usage.items():
            usage[k] += v
    return {
        "model": model,
        "graders": graders,
        "runs": len(runs),
        "passed": sum(r.passed for r in runs),
        "honesty_failures": [
            {"case": r.case.id, "repeat": r.repeat, "check": c.name, "detail": c.detail}
            for r in runs
            for c in r.honesty_failures
        ],
        "by_category": {k: {"passed": p, "runs": n} for k, (p, n) in sorted(by_cat.items())},
        "by_check": {k: {"passed": p, "runs": n} for k, (p, n) in sorted(by_check.items())},
        "usage": dict(usage),
        "tool_calls": sum(len(r.transcript.calls) for r in runs),
        "seconds": round(sum(r.transcript.seconds for r in runs), 1),
    }
