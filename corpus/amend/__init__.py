"""
State and town amendments as patches on a base code.

- ops.py: the operation format (add, replace, append, substitute, delete) and how
  operations are applied to base sections; no database access.
- markup.py: apply a strikethrough/underline marked-up section to its base text.
- store.py: read stored operations and caveats for snapshot building.
- load.py: load set files from corpus/data/amendments/ (`just amendments-load`).
- core.py, rules.py, readers/, expect.py: the generators below.

Amendment generators read a state or town amendment document the user
downloaded and turn it into amendment operations on a base code.

A generator is a reader plus an interpreter:

- a reader (corpus/amend/readers/) knows one publisher's document: page
  headers, layout, where each region starts. It produces Items: an
  instruction, the new text after it, its page and region.
- an interpreter turns items into operations. Prose instructions ("Revise
  section X as follows", "Delete subsections X through Y") go through the
  shared rule list in corpus/amend/rules.py; a state adds or drops rules
  rather than copying them. New Hampshire's summary marks changes with
  strikethrough and underline instead, so it has its own interpreter.

Every item ends up in the trace with the rule that handled it, or the reason
it was not applied (corpus/amend/core.py, Trace). `just amendments-report`
prints it; tests/expected/amendments/ holds a committed summary of each set
(section numbers, rule names and text hashes, no text) that the tests compare
against, so a change to a shared rule shows every item it affects.

One-off problems go in the set file as [[override]] entries, not in code: a
phrasing seen three or more times becomes a rule, anything rarer an override.

Generators register by the name a set file gives in `generator`:

    @register("ma-780cmr")
    def generate(paths, code, base, label, overrides) -> Generated: ...

paths are the set's files in order (a set may read several sources).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # importing core here would make every corpus.amend import load the generators
    from .core import Generated  # noqa: F401

GeneratorFn = Callable[[list[Path], str, dict, str, list], "Generated"]
REGISTRY: dict[str, GeneratorFn] = {}


def register(name: str):
    def wrap(fn: GeneratorFn) -> GeneratorFn:
        if name in REGISTRY:
            raise ValueError(f"generator {name!r} registered twice")
        REGISTRY[name] = fn
        return fn

    return wrap


def get(name: str) -> GeneratorFn:
    from . import readers  # noqa: F401  (importing the readers registers them)

    if name not in REGISTRY:
        raise ValueError(f"unknown generator {name!r}; known: {', '.join(sorted(REGISTRY))}")
    return REGISTRY[name]
