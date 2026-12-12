"""
Content-addressed store for source files.

Each file is saved once under its SHA-256: ``<root>/sha256/ab/abcdef...``.
Writes go to a temporary file and are renamed into place, so a reader never
sees a partial file. Reads re-hash the bytes and refuse a file whose digest
no longer matches its name.

The default root is ``data/store``, which is untracked: licensed sources such
as ICC codes only ever enter it from the user's own download
(docs/licensing.md).

    python -m corpus.content_store put FILE      # prints the digest
    python -m corpus.content_store get DIGEST    # prints the stored path, after verifying
    python -m corpus.content_store verify        # re-hash every stored file
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path
from typing import BinaryIO, Iterator

from utils.hashing import calculate_sha256, sha256_stream

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STORE = Path(os.environ.get("NEBCC_STORE", ROOT / "data" / "store"))
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class IntegrityError(Exception):
    """A stored file's bytes no longer match its digest."""


class ContentStore:
    def __init__(self, root: str | Path = DEFAULT_STORE):
        self.root = Path(root)

    def path_for(self, digest: str) -> Path:
        if not DIGEST_RE.match(digest):
            raise ValueError(f"not a lowercase SHA-256 hex digest: {digest!r}")
        return self.root / "sha256" / digest[:2] / digest

    def has(self, digest: str) -> bool:
        return self.path_for(digest).is_file()

    def put_stream(self, stream: BinaryIO) -> str:
        """Store bytes from a stream; returns their digest. Idempotent."""
        tmp_dir = self.root / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=tmp_dir)
        try:
            with os.fdopen(fd, "wb") as out:
                digest = sha256_stream(_tee(stream, out))
                out.flush()
                os.fsync(out.fileno())
            dest = self.path_for(digest)
            if dest.exists():
                os.unlink(tmp_name)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.chmod(tmp_name, 0o444)  # stored content is immutable
                os.replace(tmp_name, dest)
            return digest
        except BaseException:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def put(self, file_path: str | Path) -> str:
        with open(file_path, "rb") as f:
            return self.put_stream(f)

    def put_bytes(self, data: bytes) -> str:
        import io

        return self.put_stream(io.BytesIO(data))

    def get(self, digest: str) -> Path:
        """Path of a stored file, after checking its bytes still match the digest."""
        path = self.path_for(digest)
        if not path.is_file():
            raise KeyError(digest)
        actual = calculate_sha256(path)
        if actual != digest:
            raise IntegrityError(f"{path} has digest {actual}")
        return path

    def read_bytes(self, digest: str) -> bytes:
        data = self.get(digest).read_bytes()
        return data

    def digests(self) -> Iterator[str]:
        base = self.root / "sha256"
        if base.is_dir():
            for p in sorted(base.glob("??/*")):
                if DIGEST_RE.match(p.name):
                    yield p.name

    def verify_all(self) -> list[str]:
        """Digests whose stored bytes no longer match. Empty means all good."""
        bad = []
        for digest in self.digests():
            try:
                self.get(digest)
            except IntegrityError:
                bad.append(digest)
        return bad


def _tee(stream: BinaryIO, out: BinaryIO) -> BinaryIO:
    """Wrap a stream so everything read from it is also written to out."""

    class Tee:
        def read(self, n: int = -1) -> bytes:
            chunk = stream.read(n)
            out.write(chunk)
            return chunk

    return Tee()  # type: ignore[return-value]


def main(argv: list[str]) -> int:
    store = ContentStore()
    if len(argv) == 2 and argv[0] == "put":
        print(store.put(argv[1]))
    elif len(argv) == 2 and argv[0] == "get":
        print(store.get(argv[1]))
    elif argv == ["verify"]:
        bad = store.verify_all()
        for digest in bad:
            print(f"CORRUPT {digest}")
        print(f"{sum(1 for _ in store.digests())} files, {len(bad)} corrupt")
        return 1 if bad else 0
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
