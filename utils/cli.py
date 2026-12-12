"""Shared command-line option types."""

from __future__ import annotations

import click


class SnapshotRef(click.ParamType):
    """A snapshot id or label (corpus.snapshot_builder.snapshot_id_for), converted to the id."""

    name = "snapshot"

    def convert(self, value, param, ctx):
        if isinstance(value, int):
            return value
        from corpus.snapshot_builder import snapshot_id_for
        from database.connection import connect

        try:
            return snapshot_id_for(connect(), value)
        except ValueError as e:
            self.fail(str(e), param, ctx)


SNAPSHOT = SnapshotRef()
