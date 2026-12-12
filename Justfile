# New England Building Code Controls. Run `mise install` once, then `just setup`.

python := "3.12.3"

export DATABASE_URL := env_var_or_default("DATABASE_URL", "postgresql://nebcc:nebcc@localhost:5433/nebcc")

[doc('List every recipe')]
default:
	@just --list

[group('setup')]
[doc('Create .venv and install runtime and dev dependencies from uv.lock')]
setup:
	uv sync --python {{python}} --extra dev

[group('setup')]
[doc('Delete .venv, caches and generated files')]
clean:
	rm -rf .venv .pytest_cache .cache data
	find . -name __pycache__ -type d -prune -exec rm -rf {} +

[group('database')]
[doc('Start Postgres (PostGIS + pgvector) on localhost:5433 and apply migrations')]
db-up:
	docker compose up -d --build --wait db
	uv run python -m database.migrate

[group('database')]
[doc('Stop the database container; data is kept')]
db-down:
	docker compose down

[group('database')]
[doc('Delete all database data and start again empty')]
db-reset:
	docker compose down -v
	just db-up

[group('database')]
[doc('Apply pending migrations')]
migrate:
	uv run python -m database.migrate

[group('database')]
[doc('List applied and pending migrations')]
migrate-status:
	uv run python -m database.migrate status

[group('database')]
[doc('Open psql in the database container')]
db-shell:
	docker compose exec db psql -U nebcc -d nebcc

[group('registry')]
[doc('Load Census towns, population and ZIPs, then registry/data/records.toml (needs `just db-up`)')]
registry-load:
	uv run python -m registry.cli load

[group('registry')]
[doc('Download FEMA flood zones for the towns in registry/data/hazards.toml and load registry/data/hazards.toml (add --values-only)')]
[positional-arguments]
hazards-load *args:
	uv run python -m registry.cli hazards-load "$@"

[group('registry')]
[doc('Hazard attributes for a town, e.g. `just hazards "Bedford, NH" --lat 42.94 --lon -71.52`')]
[positional-arguments]
hazards *args:
	uv run python -m registry.cli hazards "$@"

[group('registry')]
[doc('Download and load the town zoning maps in registry/data/zoning.toml')]
zoning-load:
	uv run python -m registry.cli zoning-load

[group('registry')]
[doc('Zoning districts for a town, e.g. `just zoning "Bedford, NH" --lat 42.9465 --lon -71.5155`')]
[positional-arguments]
zoning *args:
	uv run python -m registry.cli zoning "$@"

[group('registry')]
[doc('Reload only the curated records in registry/data/records.toml')]
registry-records:
	uv run python -m registry.cli load --records-only

[group('registry')]
[doc('Resolve an address to its jurisdiction chain and codes, e.g. `just resolve "1 Main St, Bedford, NH 03110"` (add --date YYYY-MM-DD, --json)')]
[positional-arguments]
resolve +args:
	uv run python -m registry.cli resolve "$@"

[group('registry')]
[doc('List each state precedence model with its citation and verification level')]
states:
	uv run python -m registry.cli states

[group('corpus')]
[doc('Versioned ingest of downloaded editions into Postgres, e.g. `just corpus-ingest IRC-2021` (add --list)')]
[positional-arguments]
corpus-ingest *args:
	uv run python -m corpus.cli ingest "$@"

[group('corpus')]
[doc('Load the curated amendment sets in corpus/data/amendments/')]
amendments-load:
	uv run python -m corpus.cli amendments

[group('corpus')]
[doc('Every item of a generated amendment set and the rule that handled it, e.g. `just amendments-report MA-780CMR10-IRC --outcome skipped`')]
[positional-arguments]
amendments-report *args:
	uv run python -m corpus.cli amendments-report "$@"

[group('corpus')]
[doc('What the state and town changed, e.g. `just amendments-view NH-BEDFORD --code residential --date 2025-03-01 [R303.7] [--html]`')]
[positional-arguments]
amendments-view +args:
	uv run python -m corpus.cli amendments-view "$@"

[group('corpus')]
[doc('Compare generated amendment sets with tests/expected/amendments/ (add --update after reviewing a change)')]
[positional-arguments]
amendments-expect *args:
	uv run python -m corpus.cli amendments-expect "$@"

[group('corpus')]
[doc('Build a snapshot, e.g. `just snapshot NH-BEDFORD --code residential --date 2025-03-01` (or an address)')]
[positional-arguments]
snapshot +args:
	uv run python -m corpus.cli snapshot "$@"

[group('corpus')]
[doc('Check every town resolves to a snapshot or an explicit reason, e.g. `just coverage --date 2025-03-01 --state ME --list no-code-applies`')]
[positional-arguments]
coverage *args:
	uv run python -m corpus.cli coverage "$@"

[group('corpus')]
[doc('Print one effective section of a snapshot (id or label), e.g. `just snapshot-section NH-BEDFORD/residential/2025-03-01 R303.7`')]
[positional-arguments]
snapshot-section snapshot number:
	uv run python -m corpus.cli section "$@"

[group('controls')]
[doc('Write extraction tasks for answering elsewhere, e.g. `just extract-prepare IBC-2021 --chapter 8 --model NAME --out data/extract/ibc8`')]
[positional-arguments]
extract-prepare +args:
	uv run python -m extract.cli prepare "$@"

[group('controls')]
[doc('Validate and store answers, e.g. `just extract-import data/extract/ibc8/answers.jsonl --model NAME`')]
[positional-arguments]
extract-import +args:
	uv run python -m extract.cli import "$@"

[group('controls')]
[doc('Extract with a model backend, e.g. `just extract-run IBC-2021 --chapter 8 --backend openai-compatible --model qwen2.5:14b --limit 5` (docs/extraction.md)')]
[positional-arguments]
extract-run +args:
	uv run python -m extract.cli run "$@"

[group('controls')]
[doc('Check stored rejected answers again after a validator fix (no model call), e.g. `just extract-revalidate --snapshot MA-BOSTON/residential/2025-03-01`')]
[positional-arguments]
extract-revalidate *args:
	uv run python -m extract.cli revalidate "$@"

[group('controls')]
[doc('Extraction runs and control counts, e.g. `just extract-status IBC-2021 --chapter 8`')]
[positional-arguments]
extract-status +args:
	uv run python -m extract.cli status "$@"

[group('controls')]
[doc('Review controls: `just controls list --state proposed --chapter 8`, `just controls accept 12 13`, `just controls snapshot 7`')]
[positional-arguments]
controls +args:
	uv run python -m controls.cli "$@"

[group('controls')]
[doc('Draw the terminal screenshots in docs/images/ from the local data, with code text removed')]
screenshots *args:
	uv run python -m utils.screenshots {{args}}

[group('controls')]
[doc('Run the command-line steps of the demo walkthrough (docs/demo.md)')]
demo:
	#!/usr/bin/env bash
	set -u
	step() { printf '\n\033[1m=== %s ===\033[0m\n$ %s\n' "$1" "$2"; eval "$2" || true; }
	A="15 Jenkins Rd, Bedford, NH"
	step "1 Which code applies" 'uv run python -m registry.cli resolve --date 2025-03-01 "$A 03110"'
	step "2 What the state and town changed" 'uv run python -m corpus.cli amendments-view NH-BEDFORD --code residential --date 2025-03-01'
	step "2 One section, layer by layer" 'uv run python -m corpus.cli amendments-view NH-BEDFORD --code residential --date 2025-03-01 R303.7'
	step "3 Search inside that code" 'uv run python -m search.cli ask --at "$A" --date 2025-03-01 "how must the stair lights be switched"'
	step "3 Deleted chapters are not searchable" 'uv run python -m search.cli ask --at "$A" --date 2025-03-01 "what size wire for a 20 amp branch circuit"'
	step "4 Requirements that apply" 'uv run python -m controls.cli list --section R303.7 --full'
	step "5 Automated control tests" 'uv run python -m checks.cli examples/bedford-pv-basement.toml'
	step "6 A deck" 'uv run python -m checks.cli examples/bedford-deck.toml'
	step "7 Boston, a short-term rental" 'uv run python -m checks.cli examples/boston-short-term-rental.toml'
	step "7 Montpelier, a house" 'uv run python -m corpus.cli snapshot VT-MONTPELIER --code residential --date 2025-12-01'
	step "10 Traceable: who proposed and who reviewed" 'uv run python -m controls.cli show 1599'
	step "10 Guarded: a paraphrase is refused" 'uv run python -m controls.cli add IRC-2021 R313.2 --snapshot MA-BOSTON/residential/2025-03-01 --statement "Rentals need sprinklers" --quote "Owner occupied rentals need sprinklers."'
	step "10 No regressions: every state amendment set checked" 'uv run python -m corpus.cli amendments-expect'
	step "10 Bounded rework: an earlier snapshot keeps its controls" 'uv run python -m controls.cli snapshot MA-BOSTON/residential/2025-03-01/044a82ec7b13 | tail -1; uv run python -m controls.cli snapshot MA-BOSTON/residential/2025-03-01 | tail -1'

[group('controls')]
[doc('Run automated control tests on a project file, e.g. `just check-project examples/bedford-pv-basement.toml [--manual] [--json]`')]
[positional-arguments]
check-project +args:
	uv run python -m checks.cli "$@"

[group('controls')]
[doc('Export controls to JSON Lines (default data/exports/controls-<timestamp>.jsonl), e.g. `just controls-export --state accepted --chapter 8`')]
[positional-arguments]
controls-export *args:
	uv run python -m controls.cli export "$@"

[group('controls')]
[doc('Import a controls export, restoring review decisions, e.g. `just controls-import data/exports/controls-....jsonl --dry-run`')]
[positional-arguments]
controls-import +args:
	uv run python -m controls.cli import "$@"

[group('mcp')]
[doc('Run the MCP server over stdio (for an MCP client; see docs/mcp.md)')]
mcp:
	uv run --quiet python -m mcp_server.server

[group('store')]
[doc('Add a file to the content store and print its SHA-256, e.g. `just store-put downloads/x.pdf`')]
[positional-arguments]
store-put file:
	uv run python -m corpus.content_store put "$@"

[group('store')]
[doc('Re-hash every file in the content store and report corruption')]
store-verify:
	uv run python -m corpus.content_store verify

[group('check')]
[doc('Run the test suite; pass pytest args, e.g. `just test -k address`')]
test *args:
	uv run pytest -q -rs {{args}}

[group('check')]
[doc('Lint with flake8')]
lint:
	uv run flake8 --max-line-length 120 --extend-ignore E203 --exclude .venv .

[group('check')]
[doc('Format sources in place with black')]
fmt:
	uv run black --exclude '/\.venv/' .

[group('check')]
[doc('Check formatting without writing')]
fmt-check:
	uv run black --check --exclude '/\.venv/' .

[group('check')]
[doc('Format check, lint and test')]
check: fmt-check lint test

[group('search')]
[doc('Every document in sources/documents/: page, URLs, folder and whether you have it, e.g. `just sources --state ma --missing` or `just sources --adopt ~/Downloads`')]
[positional-arguments]
sources *args:
	uv run python -m sources.cli status "$@"

[group('search')]
[doc('Download the sources marked direct into downloads/, e.g. `just fetch` or `just fetch CT-CSBC-2022` (add --force)')]
[positional-arguments]
fetch *args:
	uv run python -m sources.cli fetch "$@"

[group('search')]
[doc('Search the effective code at a place, e.g. `just ask --at "Bedford, NH" --date 2025-03-01 "deck ledger bolts"`, `--code building`, `--snapshot 1`, `--document IRC-2021`')]
[positional-arguments]
ask +args:
	uv run python -m search.cli ask "$@"

[group('search')]
[doc('Run the retrieval gold set (tests/gold/retrieval.toml) against snapshot-scoped search, e.g. `just search-eval --misses`')]
[positional-arguments]
search-eval *args:
	uv run python -m search.cli eval "$@"

[group('search')]
[doc('Check that every code term in search/glossary.toml occurs in the ingested code text')]
search-glossary-check:
	uv run python -m search.cli glossary-check

# ---------------------------------------------------------------- evals

[doc('Run the MCP evals against a model, e.g. `just eval --backend command --command "python -m evals.scripted_agent"` (evals/README.md)')]
[group('evals')]
[positional-arguments]
eval +args:
	uv run python -m evals.cli run "$@"

[doc('List the eval cases')]
[group('evals')]
eval-cases:
	uv run python -m evals.cli cases

[doc('Grade a saved eval run again without rerunning the model, e.g. `just eval-regrade data/evals/RUN`')]
[group('evals')]
[positional-arguments]
eval-regrade +args:
	uv run python -m evals.cli regrade "$@"
