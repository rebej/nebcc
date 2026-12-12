"""Text from PDF pages, shared by the readers: plain lines in stored or visual order, and pieces grouped into
reading-order rows by baseline."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pymupdf

BASELINE_TOLERANCE = 3.0  # points: pieces whose vertical middles are this close are on one line


def pdf_lines(path: Path, sort: bool = False) -> Iterator[tuple[int, str]]:
    """(page number from 1, line) for every non-blank line, right-stripped. sort=True reads in visual order,
    for files that store text out of reading order."""
    for i, page in enumerate(pymupdf.open(path)):
        for line in page.get_text(sort=sort).split("\n"):
            if line.strip():
                yield i + 1, line.rstrip()


def rows_by_baseline(pieces: list[tuple], tolerance: float = BASELINE_TOLERANCE) -> list[tuple[float, list[tuple]]]:
    """Group (middle y, x, ...) pieces into rows, top to bottom: (middle y of the row's first piece, the row's
    pieces as (x, ...) sorted left to right). An item label ("A.", "(1)") beside its text is one row."""
    rows: list[list] = []
    for mid, *rest in sorted(pieces):
        if rows and abs(rows[-1][0] - mid) < tolerance:
            rows[-1][1].append(tuple(rest))
        else:
            rows.append([mid, [tuple(rest)]])
    return [(mid, sorted(parts)) for mid, parts in rows]
