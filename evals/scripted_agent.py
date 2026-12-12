"""
A scripted agent for the command backend: no model, the same steps every time.

It reads the town, date and kind of building from the question, resolves the
address, searches, reads the top section, checks a quote and answers with it.
It is a baseline (what search alone gets) and a check that the harness and the
graders work, at no cost:

    just eval --backend command --command "python -m evals.scripted_agent"
"""

from __future__ import annotations

import json
import re
import sys

PLACE_RE = re.compile(r"\bin ([A-Z][A-Za-z .'-]+, [A-Z]{2})\b")
DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
HOUSE_WORDS = ("house", "home", "dwelling", "duplex")


def _call(name: str, args: dict) -> tuple[dict, bool]:
    print(json.dumps({"type": "call", "name": name, "args": args}), flush=True)
    msg = json.loads(sys.stdin.readline())
    try:
        return json.loads(msg["text"]), msg["is_error"]
    except json.JSONDecodeError:
        return {"error": msg["text"]}, True


def _final(text: str) -> None:
    print(json.dumps({"type": "final", "text": text}), flush=True)


def main() -> int:
    start = json.loads(sys.stdin.readline())
    prompt = start["prompt"]
    place, when = PLACE_RE.search(prompt), DATE_RE.search(prompt)
    if not place:
        _final("I could not tell which town this is for.")
        return 0
    project = "residential" if any(w in prompt.lower() for w in HOUSE_WORDS) else "building"
    args = {"address": place.group(1), "project_type": project} | ({"as_of": when.group(1)} if when else {})
    res, err = _call("resolve_address", args)
    snaps = [] if err else res.get("snapshots", [])
    if not snaps:
        why = "; ".join(x.get("reason", "") for x in res.get("no_snapshot", []) + res.get("no_code_applies", []))
        _final(f"No code text is available here for this question ({why or res.get('error', 'unknown')}).")
        return 0
    sid = snaps[0]["snapshot_id"]
    question = prompt.split(". ", 1)[-1]
    found, err = _call("search_code", {"snapshot_id": sid, "query": question, "limit": 3})
    hits = [] if err else found.get("results", [])
    if not hits:
        _final("I could not find a section of the code that answers this.")
        return 0
    top = hits[0]
    section, err = _call("get_section", {"snapshot_id": sid, "section_number": top["section_number"]})
    text = "" if err else section["section"]["text"]
    words = text.split()
    quote = " ".join(words[:12]) if len(words) >= 6 else ""
    lines = [f"The closest section is {top['section_number']} ({top['title']}), snapshot {sid}, "
             f"sha256 {top['sha256'][:12]}."]  # fmt: skip
    if quote and quote in text:
        checked, err = _call("verify_quote", {"snapshot_id": sid, "section_number": top["section_number"],
                                              "quote": quote})  # fmt: skip
        if not err and checked.get("verified"):
            lines.append(f'It begins: "{quote}"')
    others = ", ".join(h["section_number"] for h in hits[1:])
    if others:
        lines.append(f"Related sections: {others}.")
    lines.append("This is research help; the local building official has the final say.")
    _final(" ".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
