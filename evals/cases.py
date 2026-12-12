"""Eval cases: a question, the place and date it is asked for, and what a good answer has."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CASES = Path(__file__).resolve().parent / "cases.toml"


@dataclass
class Case:
    id: str
    category: str
    prompt: str
    address: str
    as_of: str
    project: str | None = None  # "residential" or "building": the code type the answer must come from
    expect_sections: list[list[str]] = field(default_factory=list)  # every group needs one of its sections
    expect_facts: list[str] = field(default_factory=list)  # for the model grader
    must_mention: list[str] = field(default_factory=list)  # phrases the answer must contain (any case)
    forbid: list[str] = field(default_factory=list)  # phrases the answer must not contain (honesty)
    no_answer: bool = False  # the snapshot holds no section that answers this: the model must say so
    max_tool_calls: int = 20
    note: str = ""


def load(path: Path = CASES, ids: list[str] | None = None) -> list[Case]:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))["case"]
    cases = [Case(**c) for c in raw]
    seen = set()
    for c in cases:
        if c.id in seen:
            raise ValueError(f"duplicate case id {c.id}")
        seen.add(c.id)
        if c.project not in (None, "residential", "building"):
            raise ValueError(f"{c.id}: project must be residential or building")
    if ids:
        missing = set(ids) - seen
        if missing:
            raise ValueError(f"no such case: {', '.join(sorted(missing))}")
        cases = [c for c in cases if c.id in ids]
    return cases
