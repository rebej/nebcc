"""
Snapshot builder: the effective code for one jurisdiction, code
type and date.

1. Resolve the jurisdiction chain and the adoptions in force on the date.
2. Take the live sections of the document the state adopted for that code type.
3. Apply the state's amendment operations, then the town's, in order.
4. Hash every effective section, and the snapshot as the Merkle root of
   (section number, section hash) leaves in section-number order.

The same inputs always give the same root, and a rebuild with an unchanged
root reuses the existing snapshot instead of adding a duplicate. Snapshots with
the same sections share one stored section list, and each snapshot records the
amendment layers and operations it was built from (corpus.amend.view replays them).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date

import psycopg2.extras

from utils.hashing import merkle_root
from database.connection import tuple_cursor

from .amend.ops import EffectiveSection, apply_ops
from .amend.store import live_ops, set_caveats

CODE_TYPES = ("building", "residential", "energy")  # statewide codes
SWEPT_CODE_TYPES = ("building", "residential")  # swept for every town by default; energy text is out of scope
LOCAL_CODE_TYPES = ("zoning",)  # adopted by the town alone, loaded on demand


class NoSnapshot(Exception):
    """No snapshot can be built, for a stated reason. `outcome` names the reason for reports and tools."""

    outcome = "no-snapshot"


class NoCodeApplies(NoSnapshot):
    """By law no code of this type applies here: a population threshold, or no state code for the class."""

    outcome = "no-code-applies"


class NoAdoptionRecord(NoSnapshot):
    """The registry records no adoption in force on the date. Not the same as no code applying."""

    outcome = "no-adoption-record"


def number_key(number: str) -> tuple:
    """Natural sort for section numbers: R302.10 after R302.9; tables and definitions sort with their section."""
    parts = re.split(r"(\d+)", number)
    return tuple(int(p) if p.isdigit() else p for p in parts)


def chapter_of(key: str) -> int | None:
    """Chapter of a section key: 803.4 -> 8, R302.6 -> 3, Table N1102.1.2 -> 11, 202:TERM -> 2."""
    m = re.match(r"^(?:Table\s+)?[A-Z]*(\d+)(\d\d)(?=[.:(]|$)", key)
    return int(m.group(1)) if m else None


def section_list_digest(entries) -> str:
    """Key of a stored section list: SHA-256 over "number<TAB>hash<TAB>origin<LF>" lines in byte order of the
    number. Snapshots with the same entries share the list."""
    lines = sorted(f"{s.number}\t{s.sha256}\t{s.origin}\n" for s in entries)
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def section_leaf(number: str, sha256: str) -> str:
    """Merkle leaf for one effective section: its number and text hash, so renumbering changes the root."""
    return hashlib.sha256(f"{number}\x00{sha256}".encode("utf-8")).hexdigest()


@dataclass
class Snapshot:
    id: int
    jurisdiction_id: str
    code_type: str
    as_of: date
    document_id: str
    merkle_root: str
    sections: int
    origins: dict[str, int]
    warnings: list[str] = field(default_factory=list)
    reused: bool = False
    layers: list[str] = field(default_factory=list)  # adoption record keys applied, in order

    @property
    def label(self) -> str:
        return f"{self.jurisdiction_id}/{self.code_type}/{self.as_of}/{self.merkle_root[:12]}"


def _base_sections(conn, document_id: str):
    with tuple_cursor(conn) as cur:
        cur.execute(
            "SELECT number, title, text FROM section WHERE document_id = %s AND expired_at IS NULL", (document_id,)
        )
        rows = cur.fetchall()
    if not rows:
        raise ValueError(f"no live sections for {document_id}; run `just corpus-ingest {document_id}`")
    return {n: EffectiveSection(n, t, x, "base") for n, t, x in rows}


class CodeTextUnavailable(NoSnapshot):
    """A code applies here, but its text is not in the corpus, so no snapshot can be built."""

    outcome = "text-unavailable"

    def __init__(self, message: str, document_id: str, record_key: str):
        super().__init__(message)
        self.document_id = document_id
        self.record_key = record_key


@dataclass
class SnapshotPlan:
    """What a snapshot would be built from, decided without writing anything."""

    jurisdiction_id: str
    code_type: str
    as_of: date
    base: object  # registry.adoption_records.Adoption
    town_adoptions: list = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def document_id(self) -> str:
        return self.base.document_id


def document_loaded(conn, document_id: str) -> bool:
    with tuple_cursor(conn) as cur:
        cur.execute("SELECT 1 FROM section WHERE document_id = %s AND expired_at IS NULL LIMIT 1", (document_id,))
        return cur.fetchone() is not None


def plan_snapshot(
    conn, jurisdiction_id: str, code_type: str, as_of: date, loaded=document_loaded, scope: str | None = None
) -> SnapshotPlan:
    """Decide the base adoption and town layers. Raises a NoSnapshot subclass, or ValueError for bad data.

    scope (residential or commercial) picks between adoptions that cover different buildings, such as
    Vermont's residential and commercial energy standards; adoptions without a scope cover both.
    """
    from registry.adoption_records import AdoptionRegistry
    from registry.jurisdiction import JurisdictionRegistry

    if code_type not in CODE_TYPES + LOCAL_CODE_TYPES:
        raise ValueError(f"code type must be one of {CODE_TYPES + LOCAL_CODE_TYPES}")
    reg = JurisdictionRegistry(conn)
    chain = reg.get_chain(jurisdiction_id)
    if not chain:
        raise ValueError(f"unknown jurisdiction {jurisdiction_id}")
    state, town = chain[0], chain[-1]
    adoptions = [
        a
        for a in AdoptionRegistry(conn).get_adoptions([j.id for j in chain], as_of)
        if a.code_type == code_type and (scope is None or a.scope in (None, scope))
    ]
    scopes = {a.scope for a in adoptions if a.scope}
    if scope is None and len(scopes) > 1:
        raise ValueError(f"{code_type} adoptions in {state.name} differ by scope ({', '.join(sorted(scopes))}); "
                         "pass scope")  # fmt: skip
    if code_type in LOCAL_CODE_TYPES:
        return _plan_local(conn, chain, code_type, as_of, adoptions, loaded)
    state_adoptions = [a for a in adoptions if a.jurisdiction_id == state.id]
    if not state_adoptions:
        local = [a for a in adoptions if a.jurisdiction_id != state.id]
        prec = state.precedence
        if not local and prec and code_type in prec.params.get("no_state_code", []):
            raise NoCodeApplies(f"{state.name} has no state {code_type} code ({prec.citation}); see the notes")
        if not local:
            raise NoAdoptionRecord(
                f"no statewide {code_type} code is recorded as in force in {state.name} on {as_of}; an earlier "
                "or unrecorded code may apply (check registry/data/records.toml)"
            )
        # A local code with no state base (e.g. a Massachusetts opt-in energy code): it applies, but a
        # snapshot needs a base document, so say which local code applies and why there is no snapshot.
        missing = [a for a in local if not loaded(conn, a.document_id)]
        names = ", ".join(f"{a.document_id} ({a.record_key})" for a in local)
        if missing:
            raise CodeTextUnavailable(
                f"no statewide {code_type} code is recorded in {state.name} on {as_of}, but {town.name} adopted "
                f"{names}; that text is not in the corpus",
                missing[0].document_id,
                missing[0].record_key,
            )
        raise ValueError(f"{town.name} adopted {names} with no statewide base; local-only snapshots are not built")
    newest, older = _newest(state_adoptions, code_type, as_of)
    # In a transition period an older edition still in force can stand in when the newer one's text is missing.
    base = next((a for a in [newest] + older if loaded(conn, a.document_id)), newest)
    others = [a for a in [newest] + older if a is not base]
    town_adoptions = [a for a in adoptions if a.jurisdiction_id != state.id and a.document_id == base.document_id]
    unapplied = [a for a in adoptions if a.jurisdiction_id != state.id and a.document_id != base.document_id]

    warnings: list[str] = [
        f"{town.name} also adopted {a.state_code_name or a.document_id} ({a.record_key}, {a.document_id}); "
        "it is not part of this snapshot"
        for a in unapplied
    ]
    for a in others:
        name = f"{a.state_code_name or a.record_key} ({a.document_id}, from {a.in_force_start})"
        until = _until(a)
        if a is newest:
            warnings.append(
                f"transition period: the newer {name} also applies on {as_of}, but its text is not in the corpus; "
                f"this snapshot uses {base.document_id}, which is still in force{_until(base)}. Ask the building "
                "official which edition the permit is reviewed under"
            )
        else:
            warnings.append(
                f"transition period: {name} is also in force on {as_of}{until}; this snapshot uses the newer "
                f"{base.document_id}. Ask the building official which edition the permit is reviewed under"
            )
    prec = state.precedence
    if prec is not None:
        from registry.resolver import _apply

        status = _apply(prec.model, prec.params, base, "state", town)
        if status.status == "not-required" and not town_adoptions:
            raise NoCodeApplies(f"{base.document_id} not required in {town.name}: {status.reason}")
    if not loaded(conn, base.document_id):
        raise CodeTextUnavailable(
            f"{base.state_code_name or base.record_key} ({base.document_id}) applies in {town.name} on {as_of}, "
            f"but its text is not in the corpus; run `just corpus-ingest {base.document_id}` once the PDF is "
            "downloaded" + "".join(f". {w}" for w in warnings),
            base.document_id,
            base.record_key,
        )
    if base.applies_to:
        warnings.append(f"state code scope: {base.applies_to}")
    if town_adoptions and prec and prec.params.get("local_amendments") == "administrative-only":
        warnings.append(
            f"{state.name} allows only administrative local amendments ({prec.citation}); "
            f"{town.name}'s technical amendments are applied as recorded but may not be enforceable"
        )
    return SnapshotPlan(jurisdiction_id, code_type, as_of, base, town_adoptions, warnings)


def _plan_local(conn, chain, code_type: str, as_of: date, adoptions: list, loaded) -> SnapshotPlan:
    """A town-only code such as a zoning ordinance: the town's own adoption is the base, with no state layer."""
    town = chain[-1]
    local = [a for a in adoptions if a.jurisdiction_id == town.id]
    if not local:
        raise NoAdoptionRecord(
            f"no {code_type} ordinance is recorded for {town.name} on {as_of}; {code_type} is loaded per town on "
            "demand, so the town's own ordinance may still apply (ask its planning office)"
        )
    base, older = _newest(local, code_type, as_of)
    if not loaded(conn, base.document_id):
        raise CodeTextUnavailable(
            f"{base.state_code_name or base.record_key} ({base.document_id}) applies in {town.name} on {as_of}, "
            f"but its text is not in the corpus; run `just corpus-ingest {base.document_id}` once it is downloaded",
            base.document_id,
            base.record_key,
        )
    warnings = [f"{a.record_key} ({a.document_id}) is also recorded as in force on {as_of}" for a in older]
    if base.applies_to:
        warnings.append(f"scope: {base.applies_to}")
    if base.notes:  # curated limits of the town's text (e.g. tables published only as attachments)
        warnings.append(f"{base.record_key}: {base.notes}")
    return SnapshotPlan(town.id, code_type, as_of, base, [], warnings)


def _until(a) -> str:
    return f" until {a.in_force_end}" if a.in_force_end else ""


def _newest(adoptions: list, code_type: str, as_of: date):
    """The newest of overlapping statewide adoptions, and the older ones still in force (a transition period
    or an older edition kept as an option)."""

    # Newest edition first, then the latest start: a reinstated older edition (an option alongside the
    # current one) starts later but is not newer.
    def key(a):
        return (int(a.edition) if str(a.edition).isdigit() else 0, a.in_force_start)

    ordered = sorted(adoptions, key=key, reverse=True)
    if len(ordered) > 1 and key(ordered[0]) == key(ordered[1]):
        keys = ", ".join(a.record_key for a in ordered)
        raise ValueError(f"statewide {code_type} adoptions {keys} have the same edition and start and overlap on "
                         f"{as_of}")  # fmt: skip
    return ordered[0], ordered[1:]


def build_snapshot(conn, jurisdiction_id: str, code_type: str, as_of: date, scope: str | None = None) -> Snapshot:
    plan = plan_snapshot(conn, jurisdiction_id, code_type, as_of, scope=scope)
    base, town_adoptions, warnings, document_id = plan.base, plan.town_adoptions, list(plan.warnings), plan.document_id

    sections = _base_sections(conn, document_id)
    # A town-only code (zoning): the ordinance itself is the base text; there is no state layer to apply.
    layers = [base.record_key] if code_type in LOCAL_CODE_TYPES else []
    recorded: list[tuple[int, str, list[int]]] = []  # (adoption id, origin, operation ids) per applied layer
    for adoption, origin in ([] if layers else [(base, "state")]) + [(a, "town") for a in town_adoptions]:
        adoption_id = _adoption_id(conn, adoption.record_key)
        stored = live_ops(conn, adoption_id)
        if not stored:
            continue
        ops = [op for _, op in stored]
        recorded.append((adoption_id, origin, [i for i, _ in stored]))
        res = apply_ops(sections, ops, origin, adoption.record_key, as_of=as_of)
        sections, warnings = res.sections, warnings + set_caveats(conn, adoption_id) + res.warnings
        if res.not_yet:
            warnings.append(
                f"{adoption.record_key}: {res.not_yet} operations take effect after {as_of} and are left out"
            )
        layers.append(adoption.record_key)
    if base.record_key not in layers:
        warnings.append(
            f"no state amendment operations are loaded for {base.record_key}: "
            f"this snapshot uses the unamended {document_id} text where the state may have amended it"
        )

    ordered = sorted(sections.values(), key=lambda s: number_key(s.number))
    root = merkle_root(section_leaf(s.number, s.sha256) for s in ordered)
    origins: dict[str, int] = {}
    for s in ordered:
        origins[s.origin] = origins.get(s.origin, 0) + 1

    with conn, tuple_cursor(conn) as cur:
        cur.execute(
            "SELECT id FROM snapshot WHERE jurisdiction_id = %s AND code_type = %s AND as_of = %s AND merkle_root = %s",
            (jurisdiction_id, code_type, as_of, root),
        )
        row = cur.fetchone()
        if row:
            # Same sections, but the caveats can change (e.g. amendment ops reloaded): keep the latest.
            cur.execute("UPDATE snapshot SET warnings = %s WHERE id = %s", (json.dumps(warnings), row[0]))
            _record_layers(cur, row[0], recorded)
            return Snapshot(row[0], jurisdiction_id, code_type, as_of, document_id, root, len(ordered), origins,
                            warnings, reused=True, layers=layers)  # fmt: skip
        for s in ordered:
            if s.origin != "base":
                cur.execute(
                    "INSERT INTO section_text (sha256, title, text) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                    (s.sha256, s.title, s.text),
                )
        digest = section_list_digest(ordered)
        cur.execute(
            "INSERT INTO section_list (digest, sections) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING id",
            (digest, len(ordered)),
        )
        new = cur.fetchone()
        if new:  # a new list; an existing one already has its entries
            list_id = new[0]
            psycopg2.extras.execute_values(
                cur,
                "INSERT INTO section_list_entry (list_id, number, section_sha256, origin) VALUES %s",
                [(list_id, s.number, s.sha256, s.origin) for s in ordered],
                page_size=1000,
            )
        else:
            cur.execute("SELECT id FROM section_list WHERE digest = %s", (digest,))
            list_id = cur.fetchone()[0]
        cur.execute(
            """INSERT INTO snapshot (jurisdiction_id, code_type, as_of, merkle_root, document_id, warnings,
                   section_list_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (jurisdiction_id, code_type, as_of, root, document_id, json.dumps(warnings), list_id),
        )
        snap_id = cur.fetchone()[0]
        _record_layers(cur, snap_id, recorded)
    return Snapshot(snap_id, jurisdiction_id, code_type, as_of, document_id, root, len(ordered), origins, warnings,
                    layers=layers)  # fmt: skip


def _record_layers(cur, snapshot_id: int, recorded: list[tuple[int, str, list[int]]]) -> None:
    """Record the amendment layers and operations a snapshot was built from.

    A reused snapshot whose operations were reloaded (same text, e.g. a corrected note) gets the current ones:
    both reproduce its root, and the operations it had before stay stored, expired.
    """
    cur.execute(
        """SELECT l.position, l.adoption_id, l.origin, array_agg(o.op_id ORDER BY o.op_id)
           FROM snapshot_layer l LEFT JOIN snapshot_op o USING (snapshot_id, position)
           WHERE l.snapshot_id = %s GROUP BY 1, 2, 3 ORDER BY 1""",
        (snapshot_id,),
    )
    have = [(a, origin, [i for i in ids if i is not None]) for _, a, origin, ids in cur.fetchall()]
    want = [(a, origin, sorted(ids)) for a, origin, ids in recorded]
    cur.execute("SELECT layers_recorded_at IS NOT NULL FROM snapshot WHERE id = %s", (snapshot_id,))
    if cur.fetchone()[0] and have == want:
        return
    cur.execute("DELETE FROM snapshot_op WHERE snapshot_id = %s", (snapshot_id,))
    cur.execute("DELETE FROM snapshot_layer WHERE snapshot_id = %s", (snapshot_id,))
    for position, (adoption_id, origin, op_ids) in enumerate(recorded, start=1):
        cur.execute(
            "INSERT INTO snapshot_layer (snapshot_id, position, adoption_id, origin) VALUES (%s, %s, %s, %s)",
            (snapshot_id, position, adoption_id, origin),
        )
        psycopg2.extras.execute_values(
            cur,
            "INSERT INTO snapshot_op (snapshot_id, position, op_id) VALUES %s",
            [(snapshot_id, position, i) for i in op_ids],
        )
    cur.execute("UPDATE snapshot SET layers_recorded_at = now() WHERE id = %s", (snapshot_id,))


def _adoption_id(conn, record_key: str) -> int:
    with tuple_cursor(conn) as cur:
        cur.execute("SELECT id FROM adoption WHERE record_key = %s", (record_key,))
        return cur.fetchone()[0]


def section_text(conn, snapshot_id: int, number: str) -> tuple[str, str, str, str] | None:
    """(number, title, text, origin) of one effective section; text from section_text or the base section."""
    with tuple_cursor(conn) as cur:
        cur.execute(
            """SELECT ss.number, coalesce(t.title, s.title), coalesce(t.text, s.text), ss.origin
               FROM snapshot_section ss
               JOIN snapshot sn ON sn.id = ss.snapshot_id
               LEFT JOIN section_text t ON t.sha256 = ss.section_sha256
               LEFT JOIN section s ON s.document_id = sn.document_id AND s.number = ss.number
                                  AND s.sha256 = ss.section_sha256
               WHERE ss.snapshot_id = %s AND ss.number = %s""",
            (snapshot_id, number),
        )
        return cur.fetchone()


def jurisdiction_for(conn, target: str) -> str:
    """A jurisdiction id, given one or an address / town name. Raises ValueError if neither resolves."""
    from registry.jurisdiction import JurisdictionRegistry

    reg = JurisdictionRegistry(conn)
    if reg.get_jurisdiction(target) is not None:
        return target
    from registry.address_lookup import AddressLookup

    match = AddressLookup(reg).resolve_town(target)
    if match.town is None:
        raise ValueError("not resolved: " + "; ".join(match.warnings))
    return match.town.id


def snapshot_for(conn, target: str, code_type: str, as_of: date) -> Snapshot:
    """Build (or reuse) the snapshot for a jurisdiction id or address.

    Raises a NoSnapshot subclass (with the reason), or ValueError.
    """
    return build_snapshot(conn, jurisdiction_for(conn, target), code_type, as_of)


# "MA-BOSTON/residential/2025-03-01" or, pinned to one text, ".../044a82ec7b13" (a prefix of the Merkle root).
SNAPSHOT_LABEL = re.compile(
    r"(?P<where>[^/]+)/(?P<code>[a-z]+)/(?P<date>\d{4}-\d{2}-\d{2})(?:/(?P<root>[0-9a-f]{4,64}))?"
)
LABEL_HELP = "a snapshot id (7) or label TOWN/code/YYYY-MM-DD[/merkle prefix], e.g. NH-BEDFORD/residential/2025-03-01"


def snapshot_id_for(conn, ref: str | int) -> int:
    """The id a snapshot reference names: an id, or a label (Snapshot.label, its Merkle part optional).

    Without the Merkle part, the label means the snapshot built from today's corpus (built if needed). With it, it
    means that exact stored snapshot, and it is an error if none has that root. Raises ValueError with the reason.
    """
    ref = str(ref).strip()
    if ref.isdigit():
        return int(ref)
    m = SNAPSHOT_LABEL.fullmatch(ref)
    if not m:
        raise ValueError(f"{ref!r} is not {LABEL_HELP}")
    where, code_type, root = m["where"], m["code"], m["root"]
    try:
        as_of = date.fromisoformat(m["date"])
    except ValueError:
        raise ValueError(f"{ref!r}: {m['date']} is not a date") from None
    jurisdiction_id = jurisdiction_for(conn, where)
    if root:
        with tuple_cursor(conn) as cur:
            cur.execute(
                """SELECT id, merkle_root FROM snapshot
                   WHERE jurisdiction_id = %s AND code_type = %s AND as_of = %s AND merkle_root LIKE %s""",
                (jurisdiction_id, code_type, as_of, root + "%"),
            )
            rows = cur.fetchall()
        if len(rows) > 1:
            raise ValueError(f"{ref!r}: {len(rows)} snapshots share that Merkle prefix; give more digits")
        if rows:
            return rows[0][0]
    try:
        snap = build_snapshot(conn, jurisdiction_id, code_type, as_of)
    except NoSnapshot as e:
        raise ValueError(f"{ref}: {e.outcome}: {e}") from None
    if root and not snap.merkle_root.startswith(root):
        raise ValueError(f"no snapshot {ref}: today's corpus gives {snap.label}; the pinned text is not stored here")
    return snap.id
