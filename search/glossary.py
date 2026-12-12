"""
Everyday words to code terms (search/glossary.toml).

People ask about "pickets" and "drywall"; the codes say "baluster" and "gypsum
board". expand() appends the code terms for every everyday phrase in a query,
so full-text search, the embedding and the reranker all see the code's words.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

GLOSSARY = Path(__file__).with_name("glossary.toml")


@dataclass(frozen=True)
class Entry:
    everyday: tuple[str, ...]
    code: tuple[str, ...]


def _phrase_re(phrase: str) -> re.Pattern:
    words = [re.escape(w) for w in phrase.lower().split()]
    words[-1] += r"(?:e?s)?"  # pickets, shutoff valves
    return re.compile(r"(?<![\w-])" + r"[\s-]+".join(words) + r"(?![\w-])", re.I)


@lru_cache(maxsize=4)
def load(path: Path = GLOSSARY) -> tuple[tuple[Entry, tuple[re.Pattern, ...]], ...]:
    data = tomllib.loads(path.read_text())
    out = []
    for e in data.get("entry", []):
        entry = Entry(tuple(e["everyday"]), tuple(e["code"]))
        out.append((entry, tuple(_phrase_re(p) for p in entry.everyday)))
    return tuple(out)


def expand(query: str, path: Path = GLOSSARY) -> str:
    """The query with the code terms of every matched everyday phrase appended, each term once."""
    lowered = query.lower()
    extra: list[str] = []
    for entry, patterns in load(path):
        if any(p.search(query) for p in patterns):
            for term in entry.code:
                if term.lower() not in lowered and term not in extra:
                    extra.append(term)
    return f"{query} ({', '.join(extra)})" if extra else query


def code_terms(path: Path = GLOSSARY) -> list[str]:
    return sorted({t for entry, _ in load(path) for t in entry.code})
