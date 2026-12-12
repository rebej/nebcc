"""
Integration tests for the database and migrations. They need a running
database (`just db-up`) and are skipped when it cannot be reached.
"""

import os
from pathlib import Path

import pytest

psycopg2 = pytest.importorskip("psycopg2")

from database.migrate import DEFAULT_URL, discover, migrate  # noqa: E402

URL = os.environ.get("DATABASE_URL", DEFAULT_URL)


@pytest.fixture
def conn():
    try:
        c = psycopg2.connect(URL, connect_timeout=2)
    except psycopg2.OperationalError:
        pytest.skip("database not running (just db-up)")
    yield c
    c.rollback()
    c.close()


def test_migrations_applied_and_idempotent(conn):
    migrate(conn, log=lambda _: None)
    assert migrate(conn, log=lambda _: None) == []
    with conn.cursor() as cur:
        cur.execute("SELECT version FROM schema_migrations ORDER BY version")
        assert [r[0] for r in cur.fetchall()] == [m.version for m in discover()]


def test_extensions_and_tables_exist(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT extname FROM pg_extension")
        assert {"postgis", "vector"} <= {r[0] for r in cur.fetchall()}
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        tables = {r[0] for r in cur.fetchall()}
    expected = {
        "jurisdiction",
        "document",
        "section",
        "adoption",
        "amendment_op",
        "snapshot",
        "section_list",
        "section_list_entry",
        "snapshot_layer",
        "snapshot_op",
        "control",
        "control_source",
        "control_exception",
        "source_file",
    }
    assert expected <= tables


def test_one_live_section_version_and_hash_check(conn):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO document (id, publisher, title, edition, code_type) "
            "VALUES ('T-1', 'p', 't', '1', 'building')"
        )
        insert = "INSERT INTO section (document_id, number, text, sha256) VALUES ('T-1', '101.1', %s, %s)"
        cur.execute(insert, ("v1", "a" * 64))
        cur.execute("SAVEPOINT s")
        with pytest.raises(psycopg2.errors.UniqueViolation):
            cur.execute(insert, ("v2", "b" * 64))  # second live version refused
        cur.execute("ROLLBACK TO SAVEPOINT s")
        cur.execute("UPDATE section SET expired_at = now() WHERE number = '101.1'")
        cur.execute(insert, ("v2", "b" * 64))  # allowed once the old one is expired
        cur.execute("SAVEPOINT s2")
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute(insert.replace("101.1", "101.2"), ("x", "not-a-hash"))
        cur.execute("ROLLBACK TO SAVEPOINT s2")
        cur.execute("SELECT count(*) FROM section WHERE tsv @@ to_tsquery('english', 'v2')")
        assert cur.fetchone()[0] == 1
    # conn fixture rolls everything back


def test_migration_dir_has_no_gaps():
    versions = [m.version for m in discover(Path(__file__).resolve().parent.parent / "database" / "migrations")]
    assert versions == list(range(1, len(versions) + 1))
