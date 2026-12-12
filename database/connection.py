"""The database connection every package uses, and a cursor that returns plain tuples."""

from __future__ import annotations

import os

import psycopg2
import psycopg2.extensions
import psycopg2.extras

from database.migrate import DEFAULT_URL


def connect(url: str | None = None):
    """A connection to DATABASE_URL (default: the local container). Rows come back as dicts by default."""
    conn = psycopg2.connect(url or os.environ.get("DATABASE_URL", DEFAULT_URL))
    conn.cursor_factory = psycopg2.extras.RealDictCursor
    return conn


def tuple_cursor(conn):
    """A cursor returning tuple rows, whatever the connection's default cursor factory."""
    return conn.cursor(cursor_factory=psycopg2.extensions.cursor)
