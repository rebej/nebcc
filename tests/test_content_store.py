"""Tests for the content-addressed store (a stored file reads back with the same SHA-256)."""

import os

import pytest

from corpus.content_store import ContentStore, IntegrityError
from utils.hashing import calculate_sha256


@pytest.fixture
def store(tmp_path):
    return ContentStore(tmp_path / "store")


def test_put_get_roundtrip_same_sha256(store, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(os.urandom(2_500_000))
    digest = store.put(src)
    assert digest == calculate_sha256(src)
    stored = store.get(digest)
    assert stored == store.root / "sha256" / digest[:2] / digest
    assert calculate_sha256(stored) == digest
    assert store.read_bytes(digest) == src.read_bytes()


def test_put_is_idempotent_and_leaves_no_temp_files(store):
    d1 = store.put_bytes(b"same bytes")
    d2 = store.put_bytes(b"same bytes")
    assert d1 == d2
    assert list(store.digests()) == [d1]
    assert list((store.root / "tmp").iterdir()) == []


def test_corruption_is_detected(store):
    digest = store.put_bytes(b"original")
    path = store.path_for(digest)
    os.chmod(path, 0o644)
    path.write_bytes(b"tampered")
    with pytest.raises(IntegrityError):
        store.get(digest)
    assert store.verify_all() == [digest]


def test_bad_digest_and_missing(store):
    with pytest.raises(ValueError):
        store.path_for("../../etc/passwd")
    with pytest.raises(KeyError):
        store.get("0" * 64)
