"""Tests for hashing utilities."""

import hashlib

from utils.hashing import (
    EMPTY_ROOT,
    calculate_sha256,
    merkle_root,
    normalize_text,
    section_sha256,
    verify_file_integrity,
)


def h(s):
    return hashlib.sha256(s.encode()).hexdigest()


def test_file_hash_matches_hashlib(tmp_path):
    p = tmp_path / "f.bin"
    p.write_bytes(b"x" * 3_000_000)  # spans several read chunks
    assert calculate_sha256(p) == hashlib.sha256(b"x" * 3_000_000).hexdigest()
    assert verify_file_integrity(p, calculate_sha256(p).upper())


def test_section_hash_ignores_layout_but_not_words():
    a = "Sample rails\n  run beside   open walkways."
    b = "Sample rails run beside open walkways."
    assert section_sha256(a) == section_sha256(b)
    assert section_sha256(b) != section_sha256(b.replace("rails", "posts"))
    assert normalize_text("ship’s ladder — “a”") == 'ship\'s ladder - "a"'


def test_merkle_root_properties():
    d = [h(str(i)) for i in range(5)]
    assert merkle_root([]) == EMPTY_ROOT
    assert merkle_root(d) == merkle_root(list(d))  # deterministic
    assert merkle_root(d) != merkle_root(d[::-1])  # order matters
    assert merkle_root(d) != merkle_root(d[:4])  # odd node is not dropped
    changed = d[:2] + [h("changed")] + d[3:]
    assert merkle_root(d) != merkle_root(changed)
    # A single leaf is still domain-separated from its own digest.
    assert merkle_root(d[:1]) != d[0]
