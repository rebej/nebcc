"""Read stored amendment operations and set caveats (what snapshot building needs from an adoption)."""

from __future__ import annotations

from database.connection import tuple_cursor

from .ops import OP_COLUMNS, AmendmentOp


def set_caveats(conn, adoption_id: int) -> list[str]:
    with tuple_cursor(conn) as cur:
        cur.execute("SELECT caveats FROM amendment_set WHERE adoption_id = %s", (adoption_id,))
        row = cur.fetchone()
    return list(row[0]) if row else []


def live_ops(conn, adoption_id: int) -> list[tuple[int, AmendmentOp]]:
    """(id, operation) for the adoption's live operations, in order."""
    with tuple_cursor(conn) as cur:
        cur.execute(
            f"SELECT id, {', '.join(OP_COLUMNS)} FROM amendment_op "
            "WHERE adoption_id = %s AND expired_at IS NULL ORDER BY ord",
            (adoption_id,),
        )
        return [(r[0], AmendmentOp(**dict(zip(OP_COLUMNS, r[1:])))) for r in cur.fetchall()]


def ops_for_adoption(conn, adoption_id: int) -> list[AmendmentOp]:
    return [op for _, op in live_ops(conn, adoption_id)]


def ops_by_id(conn, op_ids: list[int]) -> list[AmendmentOp]:
    """Operations by id, live or expired, in order."""
    with tuple_cursor(conn) as cur:
        cur.execute(
            f"SELECT {', '.join(OP_COLUMNS)} FROM amendment_op WHERE id = ANY(%s) ORDER BY ord, id", (list(op_ids),)
        )
        return [AmendmentOp(**dict(zip(OP_COLUMNS, r))) for r in cur.fetchall()]
