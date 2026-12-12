"""Shared test helpers. Tests that need the database or downloaded files skip with the command that fixes it;
`just test` lists every skip and its reason (-rs)."""

from __future__ import annotations

import psycopg2
import pytest


def connect_or_skip(table: str):
    """A database connection, or skip: the database is not running, or `table` is missing (not migrated).

    Only a refused connection or a missing table skips. Any other database error fails the test, so a broken
    schema is never mistaken for "no database"."""
    from database.connection import connect

    try:
        conn = connect()
    except psycopg2.OperationalError:
        pytest.skip("database not running (just db-up)")
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (table,))
        if not cur.fetchone()["ok"]:
            conn.close()
            pytest.skip(f"database not migrated: no {table} table (just migrate)")
    return conn
