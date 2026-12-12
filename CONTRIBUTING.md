# Contributing

**This repository does not accept contributions, and there is no plan to.** Issues and pull requests may be
closed without review. The code is under the MIT License (`LICENSE`), so you may fork it. A fork is bound by the
same rules on model code text as this repository (`docs/licensing.md`); this document describes them in
practice.

The rest of this document is how the repository is built, tested, linted and maintained.

## 1. Build

Requirements: [mise](https://mise.jdx.dev) and Docker. mise installs the pinned Python, uv and just
(`.mise.toml`).

```bash
mise install          # Python 3.12.3, uv 0.5.18, just 1.36.0
just setup            # .venv with runtime and dev dependencies, from uv.lock
just db-up            # Postgres 16 + PostGIS + pgvector on localhost:5433, with migrations applied
```

For Claude as an extraction or eval backend, also install the optional `anthropic` package:
`uv sync --extra dev --extra hosted`.

`just clean` removes `.venv`, caches and generated files. `just db-reset` deletes all database data.

## 2. Local data

The code runs on documents you obtain yourself. None of them, and nothing derived from them, is committed.

```bash
just sources --missing                    # every document: where to get it and where it goes
just fetch                                # the documents whose publishers serve them directly
just sources --adopt ~/Downloads          # files downloaded by hand: ICC codes, sites that refuse automation
just registry-load                        # Census towns, ZIPs and population, then registry/data/records.toml
just corpus-ingest IRC-2021 IBC-2021      # your copies of the codes into versioned sections
just amendments-load                      # state and town amendments as patch operations
just hazards-load && just zoning-load     # flood zones, design values, zoning maps
```

The 2021 IBC and IRC are purchased from the International Code Council and saved in `downloads/icc/`
(README, "Data and licensing"). A snapshot's search index is built the first time it is searched.

## 3. Test

```bash
just test                       # the test suite; lists every skipped test and the command that enables it
just test -k amendments         # a subset, with any pytest arguments
```

Tests that need the database or downloaded documents skip, with the reason, when those are missing. With the
data from section 2 loaded, these also check behaviour end to end:

```bash
just amendments-expect          # every generated state amendment set against tests/expected/amendments/
just search-eval                # the retrieval gold set; fails below the target or on any result outside its snapshot
just coverage                   # every town resolves to a snapshot or an explicit reason
just demo                       # the command-line steps of docs/demo.md
```

## 4. Format and lint

```bash
just fmt          # format in place with black (line length 120)
just lint         # flake8
just check        # format check, lint and the test suite: run before every commit
```

## 5. Maintain, within the licensing rules

`docs/licensing.md` is the decision; these are the rules that follow from it for every change.

### What may be committed

- Code, tests, the source manifest (`sources/documents/`: titles, editions, URLs, licence notes), registry
  records, rules, examples and documentation.
- Section numbers and SHA-256 digests of section text.
- In amendment set files (`corpus/data/amendments/`): the amending body's own text (state amendments, town
  ordinances), short locator phrases of a few words inside model-code sections, and the hash of the section
  text each operation was written against. Never a model-code section's wording.
- In generated set files: the adoption, source id, overrides and caveats only. Their operations are generated
  locally from your download.
- In `tests/expected/amendments/`: section numbers, rule names and hashes. Never text.

### What is never committed or shared

- Anything in `downloads/` or `data/`, and any PDF. All three are in `.gitignore`.
- Model-code text in any form: extracted sections, effective sections, search indexes, database dumps,
  controls exports (they hold evidence quotes), eval transcripts, `amendments-view --html` pages.
- Test fixtures copied from a code. Tests use made-up text.
- Controls, rules or documentation that reproduce code wording. Write them in your own words and numbers.

Before each commit, stage files by name and check that nothing local is included:

```bash
git status --short
git diff --cached --name-only | grep -E '^(downloads|data)/|\.pdf$'    # must print nothing
```

### Sources

- Every document is listed in `sources/documents/` by URL and never stored in the repository.
- Check a host's terms of use before automated retrieval. Where a site refuses automated downloads, mark the
  source `get = "manual"` and download it in a browser. Do not work around a refusal with proxies, mirrors or a
  changed User-Agent.
- A changed downloaded file is reported by `just sources` through `data/sources.lock`.

### Recurring tasks

| Task | Steps |
| --- | --- |
| Schema change | Add `database/migrations/NNNN_<name>.sql` with the next number; `just migrate`; `just migrate-status` |
| New or corrected state amendment document | `just fetch` or adopt it; `just amendments-load`; `just amendments-expect`; review each difference, then `just amendments-expect --update` |
| Change to an amendment reader | Add a test with made-up text in `tests/`; `just amendments-expect` must report every state set unchanged, or each difference must be reviewed before `--update` |
| Registry record | Edit `registry/data/records.toml` with citation, source URL and verification level; `just registry-records`. An unknown date stays unknown: never estimate it |
| A town's own amendments | `docs/adding-a-town.md`; `just test tests/test_town_amendments.py` |
| Controls | `docs/extraction.md`: extract, validate, review; only accepted controls are served |
| Keep review decisions across a database reset | `just controls-export` before, `just controls-import` after. The export is local only |
| Search change | `just search-eval` before and after; the gold set is `tests/gold/retrieval.toml` |
| Documentation screenshots | `just screenshots` redraws `docs/images/*.svg` from the local data and removes code text; check every image for code text before committing |
| Rebuild after re-ingest | `just snapshot <town> --code <type> --date <date>`; a clean rebuild of unchanged text gives the same Merkle root |

### Commits

One logical change per commit, with a message that starts with its type: `feat`, `fix`, `docs`, `test`,
`refactor` or `chore`. Run `just check` first.
