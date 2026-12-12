"""
Expected summaries of generated amendment sets (tests/expected/amendments/).

A summary records, for one set: the SHA-256 of the source document it was
made from, how every item was handled (page, rule, outcome, target numbers)
and every operation (kind, target number, a hash of its title and text). It
holds no text, so it can be committed under docs/licensing.md.

When the source PDF is present, tests regenerate each set and compare. A
change to a shared rule then shows exactly which items and operations it
moves; once reviewed, `just amendments-expect --update` rewrites the files.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .core import Generated

ROOT = Path(__file__).resolve().parent.parent.parent
EXPECTED_DIR = ROOT / "tests" / "expected" / "amendments"
SETS_DIR = ROOT / "corpus" / "data" / "amendments"


def _h(*parts: str | None) -> str:
    return hashlib.sha256("\x1f".join(p or "" for p in parts).encode()).hexdigest()[:16]


def inputs_sha256(digests: list[str]) -> str:
    """One digest for the files a set reads: the file's own digest when there is one file."""
    return digests[0] if len(digests) == 1 else hashlib.sha256("\n".join(digests).encode()).hexdigest()


def summarize(gen: Generated, source_sha256: str) -> dict:
    counts: dict[str, int] = {}
    for o in gen.ops:
        counts[o.operation] = counts.get(o.operation, 0) + 1
    rules: dict[str, int] = {}
    for t in gen.trace:
        rules[f"{t.rule} ({t.outcome})"] = rules.get(f"{t.rule} ({t.outcome})", 0) + 1
    return {
        "source_sha256": source_sha256,
        "operations": dict(sorted(counts.items())),
        "warnings": len(gen.warnings),
        "rules": dict(sorted(rules.items())),
        "items": [[t.page, t.item_id, t.rule, t.outcome, t.targets] for t in gen.trace],
        "ops": [[o.operation, o.target_number, _h(o.new_title, o.new_text, str(o.in_force_start or ""))]
                for o in gen.ops],  # fmt: skip
    }


def path_for(set_name: str, directory: Path = EXPECTED_DIR) -> Path:
    return Path(directory) / f"{set_name}.json"


def write(set_name: str, summary: dict, directory: Path = EXPECTED_DIR) -> Path:
    p = path_for(set_name, directory)
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = ["{"]
    keys = list(summary)
    for n, k in enumerate(keys):
        end = "," if n < len(keys) - 1 else ""
        v = summary[k]
        if isinstance(v, list):  # one entry per line: diffs stay readable
            body = ",\n".join("  " + json.dumps(x, ensure_ascii=False) for x in v)
            lines.append(f'"{k}": [\n{body}\n]{end}' if v else f'"{k}": []{end}')
        else:
            lines.append(f'"{k}": {json.dumps(v, ensure_ascii=False)}{end}')
    lines.append("}")
    p.write_text("\n".join(lines) + "\n")
    return p


def read(set_name: str, directory: Path = EXPECTED_DIR) -> dict | None:
    p = path_for(set_name, directory)
    return json.loads(p.read_text()) if p.is_file() else None


def compare(expected: dict, actual: dict, limit: int = 20) -> list[str]:
    """Differences, most useful first; empty when they match."""
    if expected.get("source_sha256") != actual.get("source_sha256"):
        return ["the source document differs from the one the summary was made from (a new edition or copy?)"]
    out = []
    for key in ("operations", "warnings", "rules"):
        if expected.get(key) != actual.get(key):
            out.append(f"{key}: expected {expected.get(key)}, got {actual.get(key)}")
    exp_items, act_items = expected.get("items", []), actual.get("items", [])
    for n, (e, a) in enumerate(zip(exp_items, act_items)):
        if e != a:
            out.append(f"item {n} (p. {a[0]}): expected {e[2]}/{e[3]} {e[4]}, got {a[2]}/{a[3]} {a[4]}")
    if len(exp_items) != len(act_items):
        out.append(f"items: expected {len(exp_items)}, got {len(act_items)}")
    exp_ops = {(o[0], o[1]): o[2] for o in expected.get("ops", [])}
    act_ops = {(o[0], o[1]): o[2] for o in actual.get("ops", [])}
    for k in sorted(set(exp_ops) | set(act_ops), key=str):
        if k not in act_ops:
            out.append(f"op gone: {k[0]} {k[1]}")
        elif k not in exp_ops:
            out.append(f"op new: {k[0]} {k[1]}")
        elif exp_ops[k] != act_ops[k]:
            out.append(f"op text changed: {k[0]} {k[1]}")
    if len(out) > limit:
        out = out[:limit] + [f"... and {len(out) - limit} more"]
    return out


def generated_sets(directory: Path = SETS_DIR) -> list[str]:
    import tomllib

    return [
        p.stem for p in sorted(Path(directory).glob("*.toml")) if tomllib.loads(p.read_text())["set"].get("generator")
    ]
