# NEBCC — New England Building Code Controls

NEBCC turns a New England street address and a permit date into the exact building code text that applies
there, and into control tests: short, checkable requirements that trace back to that text. It serves both to
any model through an MCP server, and every result carries the section number, snapshot id and SHA-256 needed
to cite and check it.

## The problem

Which building code applies to a project in New England is hard to answer correctly:

- **Six states, six rules.** Each state adopts the ICC model codes (IBC, IRC) with its own amendments, and
  combines them with town rules differently: Massachusetts applies one uniform code, New Hampshire lets towns
  add to it, Maine enforces it only above 4,000 residents, and Vermont has no code at all for most homes.
- **Codes change by date.** A permit is judged against the code in force on its date. New editions overlap
  old ones in transition periods, and amendments take effect on their own dates.
- **The text is scattered.** The base code is a purchased PDF; amendments are state PDFs written as prose
  ("Revise section R311.2 as follows"), marked-up summaries or Word files; town ordinances sit on hosts that
  refuse automated downloads.
- **Models answer confidently from the wrong code.** A general-purpose model mixes editions and
  jurisdictions, and cannot show which version of which section it relied on.

NEBCC resolves first, then retrieves. A deterministic resolver maps the address and date to one effective-code
**snapshot**: the base code with the state's and town's amendments applied. Search and control lookups run only
inside that snapshot, so text from another jurisdiction or edition cannot appear in a result. Everything runs on
one machine, and no language model runs at query time: search ranks with small local embedding and reranking
models, and the language model belongs to whichever client connects.

**Scope.** Connecticut, Maine, Massachusetts, New Hampshire, Rhode Island and Vermont: building and residential
codes for every town, with hazards and zoning loaded for Bedford NH, Boston MA and Montpelier VT. Energy code
adoptions are recorded, but their text is out of scope. NEBCC is not legal or permitting advice: the local
building official decides what applies, and every resolution says so.

**Demo:** `docs/demo.md` walks through one Bedford, NH address in ten steps, from "which code applies" to
automated control tests, a model using the MCP tools, and what keeps it improvable. `just demo` runs
the command-line steps in a row.

For example, the effective code for one address, and automated control tests on a project there (more in
`docs/demo.md`; code text is removed from the images):

![just snapshot output for Bedford, NH](docs/images/snapshot.svg)

![just check-project output for a Bedford, NH project](docs/images/check-project.svg)

## How it works

The question breaks into five parts, each with one checkable answer. The first three are computed, with no model
involved. The last two need reading and judgment: a model drafts, code checks, and a person decides.

```mermaid
flowchart LR
    Q(["What must this project meet,<br/>here, on this date?"]) --> S1["Where is it?<br/><i>town polygon</i>"]
    S1 --> S2["Which code is in force?<br/><i>adoption record + dates</i>"]
    S2 --> S3["What does the text say?<br/><i>snapshot: Merkle root</i>"]
    S3 --> S4["What must be done?<br/><i>control: exact quote @ hash</i>"]
    S4 --> S5["Does the project comply?<br/><i>result cites section @ hash</i>"]

    classDef code fill:#e8f0fe,stroke:#3367d6,color:#1a1a1a
    classDef shared fill:#fef7e0,stroke:#e8a400,color:#1a1a1a
    class S1,S2,S3 code
    class S4,S5 shared
```

The parts meet at a few stable contracts: a section's number and SHA-256, a snapshot's Merkle root, and a
control's exact quote at its section hash. Any part around them (the model, the prompt, a reader, the validator,
the rules) can be improved or replaced, and decisions already made against a contract stay valid. A repeated
mistake becomes a fix and a test; when source text changes, only that section's controls go back for review.

```mermaid
flowchart LR
    propose["Model proposes"] --> check["Code checks"] --> review["Person reviews"]
    review --> decisions[("Decisions keyed<br/>to section hash")]
    review -- "same mistake<br/>many times" --> fix["Fix the tool"] --> tests[("Regression<br/>tests")]
    fix --> recheck["Recheck stored work"] --> review

    classDef durable fill:#f1f3f4,stroke:#5f6368,color:#1a1a1a
    class decisions,tests durable
```

`docs/approach.md` covers who does what, the contracts and the replaceable parts, what the design guarantees
over time, and how it adapts when an ICC, state or town code changes. `docs/adding-a-town.md` gives the steps to add a town's own amendments. The stages that carry it out:

```mermaid
flowchart LR
    init["1 Init"] --> fetch["2 Fetch"] --> load["3 Load"] --> extract["4 Extract"] --> scope["5 Scope"]
    scope --> search["6 Search"] --> mcp["7 MCP"] --> controls["8 Controls"] --> coverage["9 Coverage"]
    coverage --> evals["10 Evaluations"]
```

| Stage | Package | Main commands | Writes |
| --- | --- | --- | --- |
| 1 Init | `database/` | `just setup`, `just db-up` | an empty, migrated database |
| 2 Fetch | `sources/` | `just sources`, `just fetch` | `downloads/` (never committed) |
| 3 Load | `registry/`, `corpus/` | `just registry-load`, `just corpus-ingest`, `just amendments-load` | towns, adoptions, versioned sections, amendment operations |
| 4 Extract | `extract/`, `controls/` | `just extract-run`, `just controls` | proposed and accepted controls |
| 5 Scope | `registry/`, `corpus/` | `just resolve`, `just snapshot`, `just amendments-view` | snapshots (Merkle root of their sections) |
| 6 Search | `search/` | `just ask`, `just search-eval` | the snapshot's search index |
| 7 MCP | `mcp_server/` | `just mcp` | nothing: read-only |
| 8 Controls | `controls/`, `checks/` | `just controls snapshot`, `just check-project`, `just controls-export` | `data/exports/`; a check report |
| 9 Coverage | `corpus/` | `just coverage` | nothing: a report |
| 10 Evaluations | `evals/` | `just eval`, `just eval-regrade` | `data/evals/` |

```
compose.yaml          Postgres 16 + PostGIS + pgvector
database/             Dockerfile, migrations/NNNN_*.sql, migrate.py, connection.py
sources/              the document manifest (documents/*.toml, datasets.toml) and its status/fetch commands
registry/             towns, address lookup, adoptions, precedence models, hazards, zoning maps
corpus/               document readers, versioned ingest, amendments (amend/), snapshots, coverage
search/               hybrid search scoped to a snapshot; gold set in tests/gold/retrieval.toml
extract/ controls/    control extraction, validation and review
checks/               automated control tests: rules (checks/rules/<code>.toml) run on a project's facts
examples/             a made-up project file to check
mcp_server/           the MCP server
evals/                evaluations of models answering through the MCP server
utils/                hashing, and the LLM backends shared by extract/ and evals/
docs/                 registry, corpus, extraction, MCP and licensing details
downloads/ data/      local only, gitignored: your documents, the content store, exports, eval runs
```

## Installation and use

Requirements: [mise](https://mise.jdx.dev) and Docker. mise installs the pinned Python, uv and just
(`.mise.toml`); just runs every task (`Justfile`); uv manages the virtual environment.

```bash
mise install                 # python 3.12, uv, just
just setup                   # .venv with runtime and dev dependencies
just db-up                   # build and start Postgres on localhost:5433, apply migrations
just --list                  # every task, grouped by stage
just check                   # format check, lint and tests
```

To use Claude for extraction or evals, also install the optional `anthropic` package:
`uv sync --extra dev --extra hosted` (naming only `hosted` removes the dev tools).

Database tasks: `just db-down` stops the container and keeps the data, `just db-reset` deletes everything,
`just migrate` applies new migrations, `just db-shell` opens psql. `just test` lists every skipped test with
the command that would make it run (most database tests need data loaded first).

## Bring your own model

NEBCC uses a model in three places, and each accepts any model. Extraction and evals share one set of
backends (`utils/llm.py`):

| Backend | What it reaches | Needs |
| --- | --- | --- |
| `openai-compatible` | any `/v1/chat/completions` server: Ollama, llama.cpp, vLLM, LM Studio, or a hosted vendor with that API | `--model`, optionally `--base-url` and `--api-key-env` (the name of the variable holding the key) |
| `claude` | Claude through the Anthropic SDK; default `claude-opus-5-5` | `uv sync --extra dev --extra hosted`, then `ant auth login` or `ANTHROPIC_API_KEY` |
| `command` | any local program or agent, over stdin/stdout | `--command` |

- **Extraction** (proposing controls): `just extract-run ... --backend <name>`, or set `NEBCC_LLM_BACKEND`,
  `NEBCC_LLM_MODEL`, `NEBCC_LLM_BASE_URL`, `NEBCC_LLM_API_KEY_ENV` and `NEBCC_LLM_COMMAND`. The command backend
  gets `{"instructions", "prompt", "schema"}` on stdin and prints the JSON answer; agents that work on files use
  the round trip `just extract-prepare` / `just extract-import`. Details: `docs/extraction.md`.
- **MCP** (answering questions): the server has no model. Connect any MCP client: Claude Code picks up the
  project's `.mcp.json`; Claude Desktop and other clients run `uv run python -m mcp_server.server` over stdio.
  Details: `docs/mcp.md`.
- **Evaluations** (the model under test, and an optional grader): `just eval --backend <name>`, or the
  `NEBCC_EVAL_*` variables of the same names. The command backend speaks a JSON-lines tool protocol, so any
  agent framework can be evaluated. The grader takes any extraction backend through the `--judge-*` options.
  Details: `evals/README.md`.

## Walkthrough

The examples use Bedford, NH with a permit date of 2025-03-01.

### 1. Init

```bash
mise install && just setup && just db-up
```

One Postgres container (PostGIS for town boundaries and flood zones, pgvector for embeddings, built-in full
text search) holds all state, with source files in a content-addressed store under `data/store/`. Migrations
are numbered SQL files, each applied once and checksummed.

### 2. Fetch

```bash
just sources --missing            # what you still need, where to get it, where it goes
just fetch                        # download every source the publisher serves directly
just sources --adopt ~/Downloads  # move files you downloaded by hand into place
```

Every document is listed in `sources/documents/*.toml` by URL, never stored in the project. ICC codes are
purchased (`get = "purchase"`): save your copies of the 2021 IBC and IRC in `downloads/icc/`. Sites that refuse
automated downloads are `manual`: download those in a browser and adopt them. `just sources` records each
file's SHA-256 in `data/sources.lock` and reports a file that later changes. Details: `docs/corpus.md`.

### 3. Load

```bash
just registry-load                        # Census towns, ZIPs, population, then registry/data/records.toml
just corpus-ingest IRC-2021 IBC-2021      # your PDFs into versioned sections
just amendments-load                      # state and town amendments as patch operations
just hazards-load && just zoning-load     # flood zones, design values and zoning maps (three towns)
```

- **Registry:** all 1,603 New England towns from Census TIGER, and every statewide building, residential and
  energy adoption in force since 2024-01-01, each citing its source and a verification level. Each state's
  precedence model is data on its record. Details: `docs/registry.md`.
- **Sections:** each document is split into sections, each hashed with SHA-256. Re-ingesting keeps unchanged
  sections, expires changed ones (never deletes them) and lists what changed.
- **Amendments:** ordered `add`, `replace`, `append`, `substitute` and `delete` operations per adoption,
  generated from your downloaded copies of the state documents for New Hampshire, Massachusetts, Rhode Island,
  Connecticut and Maine. Anything that cannot be applied exactly becomes a caveat on every snapshot that uses
  it, and `just amendments-report <set>` traces every item. Details: `docs/corpus.md`.

### 4. Extract

```bash
just extract-run IBC-2021 --chapter 8 --backend openai-compatible --model qwen2.5:14b --limit 3
just extract-run --snapshot NH-BEDFORD/residential/2025-03-01 --backend claude   # its state- and town-amended sections
just controls list --state proposed --chapter 8 --full
just controls accept 12 13
```

A model proposes control tests for each section against a JSON schema. Code then rejects any control whose
evidence quote is not an exact substring of the section, or whose exception links do not point to real
sections. Valid controls are stored as **proposed**, and only controls a person accepts are served. Runs are
keyed by section hash, model and prompt version, so nothing is extracted twice. Details:
`docs/extraction.md`.

### 5. Scoping

```bash
just resolve --date 2025-03-01 "15 Jenkins Rd, Bedford, NH 03110"
just snapshot NH-BEDFORD --code residential --date 2025-03-01
just snapshot-section NH-BEDFORD/residential/2025-03-01 R303.7
```

`resolve` gives the jurisdiction chain (state, town), the state's precedence model and every code in force on
the date, as `applies`, `applies-limited` or `not-required`. Project type picks the code (`residential` for one-
and two-family houses, `building` for the rest, or `zoning`), and the permit date picks the edition.

`snapshot` builds the effective code: base document, then state, then town amendments. Its hash is the Merkle
root of (section number, section hash), so a clean rebuild gives the same root and is reused. Where no snapshot
can be built, the reason is explicit: `no-code-applies` (Maine's threshold, Vermont homes), `no-adoption-record`
or `text-unavailable`. It is never a silent gap.

**Naming a snapshot.** Each snapshot has a label: town, code, permit date and the first digits of its Merkle root,
such as `NH-BEDFORD/residential/2025-03-01/871fdde50019`. Every command that takes a snapshot accepts the label
in place of the id:

- **Without the Merkle part** (`NH-BEDFORD/residential/2025-03-01`), the label means the snapshot built from
  today's corpus. It is built if needed, so the same command works on any installation and after re-ingest.
- **With the Merkle part**, the label means exactly that text. It is an error if no stored snapshot has that root.
  Use it for anything you want to reproduce later.

The retrieval gold set names its snapshots by label. The MCP tools keep integer ids, which a model always gets
from `resolve_address`.

**What the state and town changed.** `amendments-view` replays a snapshot one layer at a time. It checks the
replay against the snapshot's Merkle root, so it shows exactly the text that search, the MCP server and the
control tests use:

```bash
just amendments-view NH-BEDFORD --code residential --date 2025-03-01                  # every change, by amendment item
just amendments-view NH-BEDFORD --code residential --date 2025-03-01 R303.7           # one section, layer by layer
just amendments-view NH-BEDFORD --code residential --date 2025-03-01 "Table R301.2" --full
just amendments-view NH-BEDFORD --code residential --date 2025-03-01 --html           # one page, data/exports/
just amendments-view NH-BEDFORD/residential/2025-03-01/871fdde50019                    # one stored snapshot
```

With a pinned label, `amendments-view` replays that stored snapshot from the amendment operations it was built
from, even after the set has been reloaded with changes.

The summary lists each amendment item with what it did: for Bedford, New Hampshire deletes the IRC electrical,
fuel gas and energy chapters, replaces the PV access rules in R324.6, and so on. A section's history shows the
base text, then each layer's operation, source reference and word-level changes (`[-removed-]` `{+added+}`).
Bedford's R303.7 shows the town's stair-lighting edit on top of the unchanged IRC text. Table R301.2 shows New
Hampshire's snow load source, then Bedford's design values. The output holds code text from your copy, and the
HTML page is written under `data/`, which is never committed.

**Editions.** The corpus uses the 2021 IBC and IRC. Where a state has adopted a later edition, the registry
still records it accurately. New Hampshire adopted the 2024 codes from 2026-07-01, with a transition period
through 2026-12-31 in which the 2021 codes may still be chosen. So a Bedford snapshot uses the 2021 text, with a
caveat, through 2026-12-31, and reports `text-unavailable` from 2027-01-01. Boston and Montpelier use 2021-based
codes.

### 6. Search

```bash
just ask --at "Bedford, NH" --date 2025-03-01 "do I need fire sprinklers in a new house"
just ask --at "15 Jenkins Rd, Bedford, NH" --code building "foam plastic interior finish"
just ask --snapshot NH-BEDFORD/residential/2025-03-01 --json "deck ledger bolts"   # JSON for a script
just ask --document IRC-2021 "deck ledger"         # one unamended edition
just search-eval --misses                          # the 52-question retrieval gold set
```

Search runs in Postgres over one snapshot: full text and BGE embeddings fused, then a cross-encoder reranker,
all local. A result from outside the snapshot cannot be returned. On the gold set the expected section is in the
top five for 86% of questions, with no result outside its snapshot. A snapshot is indexed the first time it is
searched (about 2 minutes for Bedford residential). Method and measurements: `search/README.md`.

### 7. MCP

```bash
just mcp
```

The server exposes six read tools over stdio: `resolve_address`, `search_code`, `get_section`, `list_controls`,
`get_control` and `verify_quote`. Every tool except `resolve_address` requires a snapshot id, which is how
scoping is enforced: a model cannot search without first resolving the place. Every result carries the section
number, snapshot id and SHA-256, and `verify_quote` checks any quote against the snapshot. `resolve_address`
reports `no_code_applies` and `no_snapshot` separately, so a records gap is never reported as "no code
applies". Details and client configuration: `docs/mcp.md`.

### 8. Applicable controls and automated control tests

A control is one requirement, stored with the conditions under which it applies:

| Field | Content |
| --- | --- |
| `statement` | the requirement in plain words, for example "Foam plastics shall not be used as interior finish" |
| `applicability` | labels from the text, by kind: `occupancy` ("R-3"), `construction_type` ("Type IIB"), `element` ("interior finish"), `hazard` ("flood hazard area"), `other`; an empty list means the text does not limit it |
| `exceptions` | each way the requirement is lifted: a link to another section, or an exception printed in the section, with its exact words |
| `sources` | the section numbers and the SHA-256 of each section version it came from |
| `evidence_quote` | the words of the section that state the requirement, verified as an exact substring |
| review state | proposed, accepted or rejected, with reviewer, date and the model that proposed it |

Four rules make a control safe to automate:

- **Exceptions are part of the control.** IBC 803.4 forbids foam plastic interior finish except as provided in
  Section 2603.9, so the control carries a link to 2603.9 and is wrong without it.
- **Controls attach to sections, not places.** A snapshot's controls are those whose source section hashes are
  all present in it, so an amendment that replaces a section drops its controls there automatically.
- **A changed section reopens its controls.** When a source section's hash changes on re-ingest, its accepted
  controls return to proposed.
- **Nothing is served unreviewed.** Only accepted controls reach `just controls snapshot`, `list_controls` and
  `get_control`.

```bash
just controls snapshot NH-BEDFORD/residential/2025-03-01   # accepted controls that apply there
just controls-export --state accepted --out -   # JSON Lines: a header, then one control per line
```

**Automated control tests.** `checks/` turns accepted controls into tests and runs them on a project:

```bash
just check-project examples/bedford-pv-basement.toml            # exits 1 when a check fails
just check-project examples/bedford-pv-basement.toml --manual   # also list controls checked by hand
just check-project examples/bedford-pv-basement.toml --json     # for CI
just check-project examples/bedford-deck.toml --proposed        # try rules on controls not yet reviewed
just check-project examples/boston-short-term-rental.toml       # Massachusetts-only rules (780 CMR 51.00)
```

The project file gives the address, permit date, project type and the facts the rules read
(`pv.ridge_setback_in = 12`). The runner resolves the address to a snapshot and links each rule to an accepted
control. It then reports one line per control, with the section, its hash and whether its text is base code
or a state or town amendment:

| Outcome | Meaning |
| --- | --- |
| `FAIL` | the check does not hold and no exception applies; the line shows the facts and the code text |
| `NEEDS DATA` | a fact the check or a deciding exception reads is not in the project file |
| `STALE` | the rule links to no accepted control in this snapshot: an amendment replaced the section, or the control changed |
| `WAIVED` | one of the control's own exceptions applies, and the line cites it |
| `PASS` / `N/A` | the check holds / its precondition does not |
| (not listed) | the rule is about a part the project file gives no facts for, such as a deck rule on a solar project |
| `MANUAL` | the control applies to the project's elements but has no rule: a person checks it |

The example is a made-up Bedford, NH house with rooftop solar and a basement bedroom. It fails the PV ridge setback
and the basement escape opening, and needs a stair lighting measurement. Its pathway checks are waived by the
R324.6.1 exception for arrays on up to half the roof. The run marks R324.6.1 as `state`: the snapshot holds New
Hampshire's amended text of that section, not the base IRC.

Rules map the control fields onto a test:

| Control | Rule (`checks/rules/IRC-2021.toml`) |
| --- | --- |
| snapshot (from address, date and project type) | which rule file and which controls are in play |
| `sources` + `statement` | `section` and `about` (words of the statement) pick the control; no database ids, so a rule file works on any installation |
| `applicability` | `when`, the precondition; `elements` in the project file pick the `MANUAL` list |
| `statement` + `evidence_quote` | `check`, the assertion; a failure prints the quote |
| `exceptions` | `[[rule.waiver]]`, which may cite only the control's own exception links |
| `sources` (SHA-256) | a re-extracted or amended control leaves its rule `STALE`, never silently wrong |

Rules are written in your own words and numbers and never copy code text. Their expressions are a small,
safe language (`checks/expr.py`): comparisons, `and`/`or`/`not`, arithmetic and `max`/`min` over dotted fact
names. Design values that differ by town, such as the frost depth, carry the value in `about`. A town with a
different value then leaves the rule stale, not wrong.

Another tool can use an export (format `nebcc-controls/1`) the same way: `just controls-export --state accepted`.

### 9. Coverage

```bash
just coverage                                     # every town, today: a snapshot or the reason there is none
just coverage --date 2025-03-01 --state ME --list no-code-applies
just coverage --code energy                       # energy adoptions (always text-unavailable)
```

Every one of the 1,603 towns gets one outcome per code type: `snapshot`, `no-code-applies` (the law requires
none), `no-adoption-record` (a gap in the records, not the law), `text-unavailable` (a code applies but its text
is not ingested) or `error` (bad data; the command fails). The records cover every date from 2024-01-01, so
`no-adoption-record` does not occur for permit dates from then on. Zoning is not part of the sweep. Details:
`docs/registry.md`.

### 10. Evaluations

```bash
just eval --backend command --command "python -m evals.scripted_agent"   # free baseline, no model
just eval --backend claude --case bedford-res-deck-ledger                # one case, billed
just eval-regrade data/evals/<run>                                       # grade a saved run again
```

`evals/` measures how well a model answers through the MCP server. Each of the 30 cases is a user's question with
a place and a permit date. The harness starts the real server over stdio, gives its tools to the model under
test, and grades every transcript in code: the place resolved first, the right snapshot, the expected section
found and cited, cited sections that exist, and quotes that are exact and verified. An optional model grader
judges facts and caveats. Results so far: the scripted baseline passes 25 of 30 cases and Claude Opus 5.5 26 of
30, both with no honesty failures. Details: `evals/README.md`.

## Data and licensing

The International Code Council holds copyright in the IBC and IRC. The project never contains their text: it
links to each source by URL, you download your own copy, and ingest builds a private local database from it.
`downloads/` and `data/` are gitignored. Committed amendment files hold only the amending body's own text,
short locator phrases and section hashes, and tests use made-up text. Do not share the database, exports or
eval transcripts: they contain code text. Details: `docs/licensing.md`.

This repository does not accept contributions. `CONTRIBUTING.md` gives the exact steps to build, test, lint and
maintain it within these rules.

**Getting the 2021 IBC and IRC.** ICC offers free read-only access to both at
https://codes.iccsafe.org/codes/i-codes/2021-icodes, which is enough to look up or check a section. Ingest needs
a PDF: buy one from ICC's store (https://shop.iccsafe.org) and save it in `downloads/icc/` under the file name
that `sources/documents/icc.toml` gives. Use only a copy you are licensed to have; the project does not link to
other sources of the text.
