"""
Hashing utilities: file and section SHA-256, Merkle roots.

- Files are named by the SHA-256 of their bytes.
- Sections are hashed over normalized text, so reflowing a PDF does not
  change a section's digest but any change to its words does.
- A document's or snapshot's hash is the Merkle root of its section digests.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path
from typing import BinaryIO, Iterable

CHUNK = 1 << 20  # 1 MiB
EMPTY_ROOT = hashlib.sha256(b"").hexdigest()


def sha256_stream(stream: BinaryIO) -> str:
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(CHUNK), b""):
        h.update(chunk)
    return h.hexdigest()


def calculate_sha256(file_path: str | Path) -> str:
    """SHA-256 of a file's bytes, as lowercase hex."""
    with open(file_path, "rb") as f:
        return sha256_stream(f)


def calculate_sha256_string(content: str) -> str:
    """SHA-256 of a string's UTF-8 bytes (no normalization)."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def verify_file_integrity(file_path: str | Path, expected_hash: str) -> bool:
    return calculate_sha256(file_path) == expected_hash.lower()


def normalize_text(text: str) -> str:
    """Canonical form of section text: NFKC, straight quotes and dashes, single spaces."""
    text = unicodedata.normalize("NFKC", text)
    text = text.translate({0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"', 0x2013: "-", 0x2014: "-", 0xAD: None})
    return re.sub(r"\s+", " ", text).strip()


def section_sha256(text: str) -> str:
    """Digest of a section version: SHA-256 over its normalized text."""
    return calculate_sha256_string(normalize_text(text))


def merkle_root(digests: Iterable[str]) -> str:
    """
    Merkle root over hex SHA-256 digests, in the order given.

    Leaves and inner nodes are domain-separated (0x00 / 0x01 prefixes) so a
    leaf can never be confused with a node; an odd node is promoted unchanged.
    The root of no digests is SHA-256 of the empty string.
    """
    level = [hashlib.sha256(b"\x00" + bytes.fromhex(d)).digest() for d in digests]
    if not level:
        return EMPTY_ROOT
    while len(level) > 1:
        nxt = [hashlib.sha256(b"\x01" + level[i] + level[i + 1]).digest() for i in range(0, len(level) - 1, 2)]
        if len(level) % 2:
            nxt.append(level[-1])
        level = nxt
    return level[0].hex()
