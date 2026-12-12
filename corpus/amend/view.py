"""
What the state and the town changed: a snapshot replayed one layer at a time.

A snapshot stores only each section's final text and origin, plus the
amendment layers and operations it was built from. history_of() replays those
(base document as it was then, the state amendment set, then each town's),
keeping every section's text after each layer and the operations that changed
it. It checks the result against the snapshot's Merkle root, so the view always
describes exactly the text that search, the MCP server and the control tests
use. history() does the same for the snapshot built from today's corpus.

word_diff() marks the words an amendment removed and added.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from datetime import date

from database.connection import tuple_cursor

from ..snapshot_builder import (
    LOCAL_CODE_TYPES,
    Snapshot,
    build_snapshot,
    merkle_root,
    number_key,
    section_leaf,
)
from .ops import AmendmentOp, EffectiveSection, apply_ops
from .store import ops_by_id


@dataclass
class Layer:
    origin: str  # base, state or town
    name: str  # the document id for the base, the adoption record key for an amendment set
    citation: str | None
    source_url: str | None
    sections: dict[str, EffectiveSection]
    ops: list[AmendmentOp] = field(default_factory=list)  # operations in force on the date, in order
    warnings: list[str] = field(default_factory=list)


@dataclass
class Change:
    number: str
    kind: str  # added, replaced, deleted
    by: list[tuple[Layer, AmendmentOp]]  # each operation that touched the section, layer by layer


@dataclass
class History:
    snapshot: object  # corpus.snapshot_builder.Snapshot
    layers: list[Layer]

    def versions(self, number: str) -> list[tuple[Layer, EffectiveSection | None]]:
        """The section after each layer: None where it does not exist (not yet added, or deleted)."""
        return [(layer, layer.sections.get(number)) for layer in self.layers]

    def ops_for(self, number: str) -> list[tuple[Layer, AmendmentOp]]:
        return [(layer, op) for layer in self.layers[1:] for op in layer.ops if op.target_number == number]

    def changes(self) -> list[Change]:
        base, final = self.layers[0].sections, self.layers[-1].sections
        out = []
        for number in sorted(set(base) | set(final), key=number_key):
            b, f = base.get(number), final.get(number)
            if b is not None and f is not None and b.sha256 == f.sha256 and f.origin == "base":
                continue
            kind = "added" if b is None else "deleted" if f is None else "replaced"
            by = self.ops_for(number)
            if kind == "replaced" and not by:
                continue
            out.append(Change(number, kind, by))
        return out


def history(conn, jurisdiction_id: str, code_type: str, as_of: date) -> History:
    """The layers of the snapshot built (or reused) from today's corpus."""
    if code_type in LOCAL_CODE_TYPES:
        raise ValueError(f"{code_type} is a town ordinance with no state layer; use `just snapshot-section`")
    return history_of(conn, build_snapshot(conn, jurisdiction_id, code_type, as_of).id)


def history_of(conn, snapshot_id: int) -> History:
    """The layers of a stored snapshot, replayed from the base text and operations it was built from."""
    with tuple_cursor(conn) as cur:
        cur.execute(
            """SELECT jurisdiction_id, code_type, as_of, document_id, merkle_root, warnings, layers_recorded_at
               FROM snapshot WHERE id = %s""",
            (snapshot_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise ValueError(f"no snapshot {snapshot_id}")
        jurisdiction_id, code_type, as_of, document_id, root, warnings, recorded_at = row
        if code_type in LOCAL_CODE_TYPES:
            raise ValueError(f"{code_type} is a town ordinance with no state layer; use `just snapshot-section`")
        if recorded_at is None:
            raise ValueError(
                f"snapshot {snapshot_id} was built before snapshots recorded their amendment operations; "
                "only the snapshot built from today's corpus can be replayed (give a date, not a pinned label)"
            )
        cur.execute(  # the base text that was live when the layers were recorded
            """SELECT number, title, text FROM section
               WHERE document_id = %s AND ingested_at <= %s AND (expired_at IS NULL OR expired_at > %s)""",
            (document_id, recorded_at, recorded_at),
        )
        sections = {n: EffectiveSection(n, t, x, "base") for n, t, x in cur.fetchall()}
        cur.execute(
            """SELECT l.position, l.origin, a.record_key, a.citation, a.source_url, array_agg(o.op_id)
               FROM snapshot_layer l JOIN adoption a ON a.id = l.adoption_id
               JOIN snapshot_op o USING (snapshot_id, position)
               WHERE l.snapshot_id = %s GROUP BY 1, 2, 3, 4, 5 ORDER BY 1""",
            (snapshot_id,),
        )
        recorded = cur.fetchall()
        cur.execute("SELECT origin, count(*) FROM snapshot_section WHERE snapshot_id = %s GROUP BY 1", (snapshot_id,))
        origins = dict(cur.fetchall())
    snap = Snapshot(snapshot_id, jurisdiction_id, code_type, as_of, document_id, root, sum(origins.values()), origins,
                    list(warnings), reused=True, layers=[r[2] for r in recorded])  # fmt: skip
    layers = [Layer("base", document_id, None, None, sections)]
    for _, origin, record_key, citation, source_url, op_ids in recorded:
        ops = ops_by_id(conn, op_ids)
        res = apply_ops(sections, ops, origin, record_key, as_of=as_of)
        in_force = [o for o in ops if not (o.in_force_start and o.in_force_start > as_of)]
        sections = res.sections
        layers.append(Layer(origin, record_key, citation, source_url, sections, in_force, res.warnings))
    ordered = sorted(sections.values(), key=lambda s: number_key(s.number))
    if merkle_root(section_leaf(s.number, s.sha256) for s in ordered) != root:
        raise ValueError(f"replaying the recorded layers does not reproduce snapshot {snapshot_id} ({snap.label})")
    return History(snap, layers)


_TOKEN = re.compile(r"\s+|[^\s]+")


def word_diff(old: str, new: str) -> list[tuple[str, str]]:
    """(tag, text) runs: tag is "same", "del" or "ins". Whitespace is compared as a single space."""
    a = [t if t.strip() else " " for t in _TOKEN.findall(old)]
    b = [t if t.strip() else " " for t in _TOKEN.findall(new)]
    out: list[tuple[str, str]] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            out.append(("same", "".join(a[i1:i2])))
            continue
        if op in ("delete", "replace"):
            out.append(("del", "".join(a[i1:i2])))
        if op in ("insert", "replace"):
            out.append(("ins", "".join(b[j1:j2])))
    return out
