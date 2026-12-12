"""
Source manifest: every document the project reads, where it comes from, and
where it is saved under downloads/. The project never contains the documents
(docs/licensing.md).

The manifest is sources/documents/*.toml, one file per scope (icc, ct, ma, ...);
icc.toml documents the schema. Each source has a landing `page`, a `get` mode
(direct, manual, purchase), a folder `dir` under downloads/ and one or more
files. A file's local path is downloads/<dir>/<name>.

data/sources.lock (local, never committed) records the SHA-256, size, date and
URL of each file the first time it is seen, so a file that later changes on
disk, or a fetch that brings a different file, is reported.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tomllib
import urllib.request
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_DIR = ROOT / "sources" / "documents"
DOWNLOADS = Path(os.environ.get("NEBCC_DOWNLOADS", ROOT / "downloads"))
LOCK = ROOT / "data" / "sources.lock"
DATASETS_DIR = DOWNLOADS / "_datasets"

GET_MODES = ("direct", "manual", "purchase")
KINDS = ("code", "amendments", "ordinance", "document")
ORDINANCE_READERS = ("", "ecode", "montpelier-udr", "municode-docx")

# Datasets the registry loaders download themselves: (folder, command, config).
DATASETS = (
    ("census", "just registry-load", "sources/datasets.toml"),
    ("fema", "just hazards-load", "registry/data/hazards.toml"),
    ("zoning-maps", "just zoning-load", "registry/data/zoning.toml"),
)


@dataclass
class SourceFile:
    name: str
    url: str = ""
    original: str = ""
    role: str = ""
    get: str = ""  # empty: the source's get


@dataclass
class Source:
    id: str
    code: str
    title: str
    edition: str
    publisher: str
    page: str
    get: str
    dir: str
    licence: str
    files: list[SourceFile]
    kind: str = "code"  # code: a model code parsed into sections; amendments: read by an amendment
    # generator; ordinance: a town code chapter from eCode360; document: kept for later use
    status: str = ""
    optional: bool = False  # listed for completeness; never reported as missing
    chapter: str = ""  # ordinance: the chapter of the town code to parse
    definitions: str = ""  # ordinance: the section holding defined terms
    reader: str = ""  # ordinance: "ecode" (default, an eCode360 town code) or "montpelier-udr"
    tables: list[str] = field(default_factory=list)  # ordinance: attachment files read as one table section each
    manifest: str = ""  # the manifest file it came from

    def file(self, name: str | None = None) -> SourceFile:
        """A file by name; the first (main) file when no name is given."""
        if name is None:
            return self.files[0]
        for f in self.files:
            if f.name == name:
                return f
        raise KeyError(f"{self.id} has no file {name!r} ({', '.join(f.name for f in self.files)})")

    def get_of(self, f: SourceFile) -> str:
        return f.get or self.get

    def path(self, name: str | None = None, downloads: Path = DOWNLOADS) -> Path:
        return Path(downloads) / self.dir / self.file(name).name

    def paths(self, downloads: Path = DOWNLOADS) -> list[Path]:
        return [Path(downloads) / self.dir / f.name for f in self.files]

    @property
    def url(self) -> str:
        """Origin recorded with the main file in the content store."""
        return self.files[0].url or self.page

    def downloaded(self, name: str | None = None, downloads: Path = DOWNLOADS) -> bool:
        """The named file is present (default: the main file)."""
        return self.path(name, downloads).is_file()

    def complete(self, downloads: Path = DOWNLOADS) -> bool:
        """Every file of the source is present."""
        return all(p.is_file() for p in self.paths(downloads))

    def how_to_get(self, downloads: Path = DOWNLOADS) -> str:
        where = Path(downloads) / self.dir
        missing = [f for f in self.files if not (where / f.name).is_file()]
        if self.get == "purchase":
            how = f"buy or download it from {self.page or 'the publisher'}"
        elif missing and all(self.get_of(f) == "direct" and f.url for f in missing):
            how = f"run `just fetch {self.id}`"
        else:
            how = f"download it from {self.page}, then run `just sources --adopt ~/Downloads`"
        names = ", ".join(f.name for f in missing) or "nothing"
        return f"{self.title}: {how} (missing in {where}: {names})"


def load_manifest(directory: Path = MANIFEST_DIR) -> list[Source]:
    """Every source in sources/documents/*.toml, in file order."""
    sources = []
    for path in sorted(Path(directory).glob("*.toml")):
        with open(path, "rb") as f:
            data = tomllib.load(f)
        for entry in data.get("source", []):
            entry = dict(entry)
            files = [SourceFile(**f) for f in entry.pop("file", [])]
            sources.append(Source(**entry, files=files, manifest=path.name))
    return sources


def source_by_id(source_id: str, sources: list[Source] | None = None) -> Source:
    for s in sources if sources is not None else load_manifest():
        if s.id == source_id:
            return s
    raise KeyError(f"no source {source_id!r} in sources/documents/")


def check_manifest(sources: list[Source]) -> list[str]:
    """Problems that would make a source unfetchable or ambiguous."""
    problems = []
    seen_ids, seen_paths = set(), {}
    for s in sources:
        where = f"{s.manifest}: {s.id}"
        if s.id in seen_ids:
            problems.append(f"{where}: duplicate id")
        seen_ids.add(s.id)
        if s.get not in GET_MODES:
            problems.append(f"{where}: get must be one of {GET_MODES}")
        if s.kind not in KINDS:
            problems.append(f"{where}: kind must be one of {KINDS}")
        if not s.page:
            problems.append(f"{where}: no page")
        if not s.files:
            problems.append(f"{where}: no files")
        if s.reader not in ORDINANCE_READERS:
            problems.append(f"{where}: reader must be one of {ORDINANCE_READERS}")
        for name in s.tables:
            if name not in {f.name for f in s.files}:
                problems.append(f"{where}: table {name} is not one of its files")
        if not s.dir or s.dir.startswith(("/", "_")) or ".." in s.dir or " " in s.dir:
            problems.append(f"{where}: dir must be a relative path without spaces, not under _datasets")
        for f in s.files:
            if f.get and f.get not in GET_MODES:
                problems.append(f"{where}: {f.name}: get must be one of {GET_MODES}")
            if " " in f.name or "/" in f.name:
                problems.append(f"{where}: {f.name}: file names have no spaces or folders")
            if s.get_of(f) == "direct" and not f.url:
                problems.append(f"{where}: {f.name}: direct files need a url")
            key = f"{s.dir}/{f.name}"
            if key in seen_paths:
                problems.append(f"{where}: {key} is also used by {seen_paths[key]}")
            seen_paths[key] = s.id
    return problems


# --- lock file -------------------------------------------------------------


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_lock(lock: Path = LOCK) -> dict:
    return json.loads(lock.read_text()) if lock.is_file() else {}


def write_lock(entries: dict, lock: Path = LOCK) -> None:
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(json.dumps(dict(sorted(entries.items())), indent=1) + "\n")


def _record(entries: dict, key: str, path: Path, url: str, how: str) -> None:
    entries[key] = {
        "sha256": sha256_of(path),
        "size": path.stat().st_size,
        "recorded": date.today().isoformat(),
        "url": url,
        "how": how,
    }


@dataclass
class FileStatus:
    source: Source
    file: SourceFile
    path: Path
    state: str  # ok, missing, changed, optional (missing, but not needed)
    detail: str = ""


def status(sources: list[Source], downloads: Path = DOWNLOADS, lock: Path = LOCK) -> list[FileStatus]:
    """The state of every file; a file seen for the first time is recorded in the lock."""
    entries = read_lock(lock)
    out, dirty = [], False
    for s in sources:
        for f in s.files:
            path = Path(downloads) / s.dir / f.name
            key = f"{s.dir}/{f.name}"
            if not path.is_file():
                out.append(FileStatus(s, f, path, "optional" if s.optional else "missing"))
                continue
            known = entries.get(key)
            if known is None:
                _record(entries, key, path, f.url or s.page, "found")
                dirty = True
                out.append(FileStatus(s, f, path, "ok"))
            elif known["size"] != path.stat().st_size or known["sha256"] != sha256_of(path):
                out.append(FileStatus(s, f, path, "changed", f"differs from the copy recorded {known['recorded']}"))
            else:
                out.append(FileStatus(s, f, path, "ok"))
    if dirty:
        write_lock(entries, lock)
    return out


# --- getting files -----------------------------------------------------------


class FetchError(Exception):
    pass


def _download(url: str, dest: Path) -> None:
    """Plain download. A page instead of a PDF (a block or login page) is refused, not saved."""
    tmp = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(url, timeout=120) as resp, open(tmp, "wb") as out:
            shutil.copyfileobj(resp, out)
        with open(tmp, "rb") as f:
            head = f.read(5)
        if dest.suffix.lower() == ".pdf" and head != b"%PDF-":
            raise FetchError(f"{url} did not return a PDF (blocked or moved?); download it by hand")
        tmp.replace(dest)
    except OSError as e:  # urllib's HTTPError and URLError are OSErrors
        raise FetchError(f"{url}: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)


def fetch(
    sources: list[Source], downloads: Path = DOWNLOADS, lock: Path = LOCK, force: bool = False, log=print
) -> list[str]:
    """Download the direct files that are missing (all of them with force); returns the problems.

    Only files marked direct are tried. Manual and purchased sources are left to
    a person: the project does not work around a publisher that blocks downloads.
    """
    entries = read_lock(lock)
    problems = []
    for s in sources:
        for f in s.files:
            path = Path(downloads) / s.dir / f.name
            if s.get_of(f) != "direct" or not f.url or (path.is_file() and not force):
                continue
            log(f"fetching {s.id} {f.name}")
            try:
                _download(f.url, path)
            except FetchError as e:
                problems.append(str(e))
                continue
            key = f"{s.dir}/{f.name}"
            old = entries.get(key)
            _record(entries, key, path, f.url, "fetched")
            if old and old["sha256"] != entries[key]["sha256"]:
                log(f"  note: {f.name} differs from the copy recorded {old['recorded']}")
            write_lock(entries, lock)
    return problems


def adopt(sources: list[Source], inbox: Path, downloads: Path = DOWNLOADS, lock: Path = LOCK, log=print) -> list[Path]:
    """Move hand-downloaded files from inbox into place, matched by the publisher's file name."""
    entries = read_lock(lock)
    moved = []
    for s in sources:
        for f in s.files:
            path = Path(downloads) / s.dir / f.name
            if path.is_file():
                continue
            names = [n for n in (f.original, f.name) if n]
            found = next((Path(inbox) / n for n in names if (Path(inbox) / n).is_file()), None)
            if found is None:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(found), path)
            _record(entries, f"{s.dir}/{f.name}", path, f.url or s.page, "adopted")
            log(f"{found} -> {path}")
            moved.append(path)
    if moved:
        write_lock(entries, lock)
    return moved


def dataset_status(datasets_dir: Path = DATASETS_DIR) -> list[tuple[str, int, str, str]]:
    """(folder, files present, command, config) for each loader-managed dataset."""
    out = []
    for name, command, config in DATASETS:
        d = Path(datasets_dir) / name
        count = sum(1 for p in d.iterdir() if p.is_file()) if d.is_dir() else 0
        out.append((name, count, command, config))
    return out
