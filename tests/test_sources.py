"""Tests for the source manifest, fetch and adopt (no downloads needed)."""

import io
from pathlib import Path

import pytest

from sources import manifest as S

MANIFEST = """
[[source]]
id        = "X-DIRECT"
code      = "X-AMEND"
kind      = "amendments"
title     = "Direct document"
edition   = "1"
publisher = "Somewhere"
page      = "https://example.org/page"
get       = "direct"
dir       = "xx/state/direct"
licence   = "Public"

[[source.file]]
name     = "main.pdf"
url      = "https://example.org/main.pdf"
original = "Main Document 2026.pdf"

[[source]]
id        = "X-MANUAL"
code      = "X-AMEND"
kind      = "amendments"
title     = "Manual document"
edition   = "1"
publisher = "Somewhere"
page      = "https://example.org/blocked"
get       = "manual"
dir       = "xx/state/manual"
licence   = "Public"

[[source.file]]
name     = "rule.pdf"
url      = "https://example.org/rule.pdf"
original = "REG_1.pdf"
"""


@pytest.fixture
def env(tmp_path):
    (tmp_path / "manifest").mkdir()
    (tmp_path / "manifest" / "xx.toml").write_text(MANIFEST)
    return tmp_path, S.load_manifest(tmp_path / "manifest"), tmp_path / "downloads", tmp_path / "sources.lock"


def test_project_manifest_is_consistent():
    sources = S.load_manifest()
    assert S.check_manifest(sources) == []
    ids = {s.id for s in sources}
    assert {"IBC-2021", "IRC-2021", "NH-AMEND-2021", "MA-780CMR51", "NH-BEDFORD-ZONING"} <= ids
    for s in sources:
        assert s.licence and s.status
        if s.code in ("IBC", "IRC"):
            assert "ICC" in s.licence and s.get == "purchase"


def test_amendment_sets_name_known_sources():
    import tomllib

    ids = {s.id for s in S.load_manifest()}
    for path in (S.ROOT / "corpus" / "data" / "amendments").glob("*.toml"):
        spec = tomllib.loads(path.read_text())["set"]
        if "source" in spec:
            sources = spec["source"] if isinstance(spec["source"], list) else [spec["source"]]
            assert set(sources) <= ids, path.name
            for name in (
                spec["file"] if isinstance(spec.get("file"), list) else [spec["file"]] if "file" in spec else []
            ):
                S.source_by_id(spec["source"]).file(name)


def test_check_manifest_catches_problems(env):
    _, sources, _, _ = env
    sources[0].files[0].url = ""
    sources[1].dir = sources[0].dir
    sources[1].files[0].name = "main.pdf"
    sources[1].get = "scrape"
    problems = "\n".join(S.check_manifest(sources))
    assert "direct files need a url" in problems
    assert "is also used by X-DIRECT" in problems
    assert "get must be one of" in problems


def test_paths_and_how_to_get(env):
    _, sources, downloads, _ = env
    direct, manual = sources
    assert direct.path(downloads=downloads) == downloads / "xx/state/direct/main.pdf"
    assert not direct.downloaded(downloads=downloads)
    assert "just fetch X-DIRECT" in direct.how_to_get(downloads)
    msg = manual.how_to_get(downloads)
    assert "https://example.org/blocked" in msg and "--adopt" in msg and "rule.pdf" in msg


def test_status_records_and_detects_changes(env):
    _, sources, downloads, lock = env
    path = sources[0].path(downloads=downloads)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"%PDF-1.7 one")
    states = {r.file.name: r.state for r in S.status(sources, downloads, lock)}
    assert states == {"main.pdf": "ok", "rule.pdf": "missing"}
    assert "xx/state/direct/main.pdf" in S.read_lock(lock)
    path.write_bytes(b"%PDF-1.7 two!")
    (changed,) = [r for r in S.status(sources, downloads, lock) if r.file.name == "main.pdf"]
    assert changed.state == "changed"


def test_adopt_moves_files_by_publisher_name(env):
    tmp, sources, downloads, lock = env
    inbox = tmp / "inbox"
    inbox.mkdir()
    (inbox / "REG_1.pdf").write_bytes(b"%PDF-1.7 rule")
    (inbox / "unrelated.pdf").write_bytes(b"%PDF")
    moved = S.adopt(sources, inbox, downloads, lock, log=lambda *_: None)
    assert moved == [downloads / "xx/state/manual/rule.pdf"]
    assert (inbox / "unrelated.pdf").exists() and not (inbox / "REG_1.pdf").exists()
    assert S.read_lock(lock)["xx/state/manual/rule.pdf"]["how"] == "adopted"


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def test_fetch_only_direct_files_and_refuses_html(env, monkeypatch):
    _, sources, downloads, lock = env
    asked = []

    def fake_urlopen(url, timeout):
        asked.append(url)
        return _Resp(b"%PDF-1.7 fetched")

    monkeypatch.setattr(S.urllib.request, "urlopen", fake_urlopen)
    assert S.fetch(sources, downloads, lock, log=lambda *_: None) == []
    assert asked == ["https://example.org/main.pdf"]  # the manual source is never tried
    assert sources[0].path(downloads=downloads).read_bytes() == b"%PDF-1.7 fetched"

    monkeypatch.setattr(S.urllib.request, "urlopen", lambda url, timeout: _Resp(b"<html>Access denied"))
    problems = S.fetch(sources, downloads, lock, force=True, log=lambda *_: None)
    assert problems and "did not return a PDF" in problems[0]
    assert sources[0].path(downloads=downloads).read_bytes() == b"%PDF-1.7 fetched"  # kept, not overwritten
    assert not list(Path(downloads).rglob("*.part"))
