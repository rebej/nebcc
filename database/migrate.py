"""
Apply numbered SQL migrations from database/migrations/ in order.

Each file ``NNNN_name.sql`` runs once, in its own transaction, and is recorded
in ``schema_migrations`` with its SHA-256. Editing a migration after it has
been applied is refused: add a new one instead.

    python -m database.migrate            # apply pending migrations
    python -m database.migrate status     # list applied and pending
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg2

from utils.hashing import calculate_sha256

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
DEFAULT_URL = "postgresql://nebcc:nebcc@localhost:5433/nebcc"
NAME_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path

    @property
    def checksum(self) -> str:
        return calculate_sha256(self.path)


def discover(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    migrations = []
    for path in sorted(directory.glob("*.sql")):
        m = NAME_RE.match(path.name)
        if not m:
            raise ValueError(f"bad migration file name: {path.name} (want NNNN_name.sql)")
        migrations.append(Migration(int(m[1]), path.stem, path))
    versions = [m.version for m in migrations]
    if len(versions) != len(set(versions)):
        raise ValueError(f"duplicate migration versions in {directory}")
    return migrations


def _ensure_table(conn) -> None:
    with conn, conn.cursor() as cur:
        cur.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                   version     int PRIMARY KEY,
                   name        text NOT NULL,
                   checksum    text NOT NULL,
                   applied_at  timestamptz NOT NULL DEFAULT now()
               )""")


def applied(conn) -> dict[int, tuple[str, str]]:
    _ensure_table(conn)
    with conn.cursor() as cur:
        cur.execute("SELECT version, name, checksum FROM schema_migrations")
        return {v: (n, c) for v, n, c in cur.fetchall()}


def migrate(conn, directory: Path = MIGRATIONS_DIR, log=print) -> list[Migration]:
    """Apply pending migrations. Returns the ones applied."""
    done = applied(conn)
    ran = []
    for mig in discover(directory):
        if mig.version in done:
            if done[mig.version][1] != mig.checksum:
                raise RuntimeError(f"{mig.path.name} changed after it was applied; add a new migration instead")
            continue
        with conn, conn.cursor() as cur:  # one transaction per migration
            cur.execute(mig.path.read_text())
            cur.execute(
                "INSERT INTO schema_migrations (version, name, checksum) VALUES (%s, %s, %s)",
                (mig.version, mig.name, mig.checksum),
            )
        log(f"applied {mig.path.name}")
        ran.append(mig)
    return ran


def main(argv: list[str]) -> int:
    url = os.environ.get("DATABASE_URL", DEFAULT_URL)
    conn = psycopg2.connect(url)
    try:
        if argv[:1] == ["status"]:
            done = applied(conn)
            for mig in discover():
                print(f"{'applied' if mig.version in done else 'pending'}  {mig.path.name}")
        elif not argv:
            if not migrate(conn):
                print("database is up to date")
        else:
            print(__doc__)
            return 2
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
