# Demo walkthrough

A tour of NEBCC built on one address: 15 Jenkins Rd, Bedford, NH, permit date 2025-03-01. Each step is one
command and what its output shows. `just demo` runs steps 1 to 7 and 10 in a row.

Steps 1 to 6 answer the question one part at a time, following the first diagram of `docs/approach.md`. Steps 7
to 10 show why the answers can be trusted and why the system can keep improving.

| Step | Part of the question | What makes the answer checkable |
| --- | --- | --- |
| 1 | Where is it? Which code is in force? | the town, the state rule, the adoption record and its dates |
| 2 | What does the text say there? | a replay of base, state and town layers that reproduces the Merkle root |
| 3 | (searching that text) | only the snapshot's sections can be found |
| 4 | What must be done? | each control's exact quote, at its section hash |
| 5, 6 | Does this project comply? | each result cites the section, its hash and the control |
| 7, 8 | Other places, every town | the same parts give a different, still cited answer, or an explicit reason |
| 9 | A model using the parts | the model must resolve before it can search, and checks its own quotes |
| 10 | Why it can keep improving | stable contracts: decisions, tests and past answers survive changes to any part |

The images are drawn from this repository's own local data by `just screenshots`. Output that quotes code
text is removed from them and marked as not shown.

Requirements: the database is up (`just db-up`), and the registry, the 2021 IRC and IBC, the amendments and the
accepted controls are loaded (README, "Installation and use"). The outputs quote code text from the local copy of
the codes, so they are not for publication.

## 1. Which code applies here, and why

```bash
just resolve --date 2025-03-01 "15 Jenkins Rd, Bedford, NH 03110"
```

![just resolve output for 15 Jenkins Rd, Bedford, NH](images/resolve.svg)

What it shows:

- The jurisdiction chain (New Hampshire > Bedford) and the state's precedence model: a statewide **floor**, with
  the statute that says so (RSA 155-A).
- Each code in force on that date, with its source document and the date range it applies.
- The town notes: Bedford's ordinance adopts the state code and adds its own amendments. The registry says what it
  could and could not confirm.

## 2. What the state and the town changed

```bash
just amendments-view NH-BEDFORD --code residential --date 2025-03-01
just amendments-view NH-BEDFORD --code residential --date 2025-03-01 R303.7
just amendments-view NH-BEDFORD --code residential --date 2025-03-01 "Table R301.2"
```

![just amendments-view summary for Bedford residential](images/amendments.svg)

What it shows:

- The summary groups about 1,400 New Hampshire operations by amendment item. One item deletes the IRC electrical
  chapters, and others replace the solar access rules (R324.6), egress (R310.1) and more.
- R303.7 shows Bedford's stair-lighting edit, word by word, on top of the IRC text, with the ordinance reference
  and a note on how it was placed.
- Table R301.2 shows two layers: New Hampshire changes the snow load reference, then Bedford adds its design values
  (90 mph wind, 70 psf snow, 48 in frost depth). Step 6 uses that frost depth.
- The first lines say the replay reproduces the snapshot's Merkle root: this is exactly the text that the search,
  the MCP server and the checks use.

## 3. Search inside that code only

```bash
just ask --at "15 Jenkins Rd, Bedford, NH" --date 2025-03-01 "how must the stair lights be switched"
just ask --at "15 Jenkins Rd, Bedford, NH" --date 2025-03-01 "what size wire for a 20 amp branch circuit"
just ask --document IRC-2021 "what size wire for a 20 amp branch circuit"
```

What it shows:

- The first answer is R303.7, marked `[town amendment]`, with its hash.
- The wiring question finds no electrical section in Bedford, because New Hampshire deleted those chapters and
  refers to the National Electrical Code instead. The same question on the unamended IRC finds E3702.3. A search
  can only see the snapshot's sections; it does not filter results afterwards.

## 4. The requirements that apply

```bash
just controls snapshot NH-BEDFORD/residential/2025-03-01
just controls list --section R303.7 --full
```

What it shows:

- A control is one requirement: a plain statement, the exact words it comes from, the conditions it applies under,
  and its exceptions. Each one was reviewed and accepted by a person.
- The R303.7 controls come from Bedford's amended text. If the town changed that section again, these controls would
  go back to proposed for review.

## 5. Automated control tests on a project

```bash
just check-project examples/bedford-pv-basement.toml
```

![just check-project output for the Bedford solar and basement example](images/check-project.svg)

What it shows:

- The project file is facts, not code text: roof coverage, setbacks, risers, sewer depth.
- 2 FAIL (PV ridge setback, basement bedroom with no escape opening), 1 NEEDS DATA (stair lighting not measured),
  4 WAIVED (each cites the control's own exception), 4 PASS.
- Each line gives the section, its hash and its origin. The PV rules come from New Hampshire's amended R324.6, the
  stair lighting from Bedford's R303.7. The command exits 1 on a failure, so it can gate a CI build.

## 6. A deck: the most common homeowner permit

```bash
just check-project examples/bedford-deck.toml
```

What it shows:

- The footing is 42 in deep. That passes the IRC's 12 in minimum (R507.3.2), but R507.3.3 sends frost depth to
  Table R301.2, where Bedford sets 48 in. The town amendment decides the result.
- The beam cantilever is more than a quarter of the span (R507.5).
- The rules run only on accepted controls. `--proposed` also runs them on controls not yet reviewed, and marks
  each such result as unreviewed.

## 7. Other places, other answers

```bash
just amendments-view MA-BOSTON --code residential --date 2025-03-01
just check-project examples/boston-short-term-rental.toml
just snapshot VT-MONTPELIER --code residential --date 2025-12-01
just snapshot VT-MONTPELIER --code building --date 2025-12-01
```

![just check-project output for the Boston short-term rental example](images/boston-str.svg)

What it shows:

- Boston is the most complex corpus: 337 residential sections carry Massachusetts text (Bedford: 39), from
  559 operations in 780 CMR 51.00. The replay still reproduces the snapshot's Merkle root, and the same
  questions give different sections.
- A Boston short-term rental in an owner-occupied two-family house fails the Massachusetts sprinkler rule
  (R313.2, state origin). Move the same project file to Bedford and those rules show STALE: no New Hampshire
  control says it.
- Montpelier, a house: `no-code-applies`, with the Vermont statute. That is an answer, not a gap.
- Montpelier, a commercial building: the IBC-2021 under Vermont's 2025 Fire and Building Safety Code (from
  2025-11-04), with no state amendments.

## 8. Every town, not only three

```bash
just coverage --date 2025-12-01
just snapshot NH-MANCHESTER --code residential --date 2025-03-01
```

![just coverage output: every town in the six states](images/coverage.svg)

What it shows:

- All 1,603 towns in the six states get an outcome for each code type: a snapshot, or the reason there is none.
  No town returns an error or a silent gap.
- The outcome follows the state's precedence model (`docs/approach.md`, section 5). Connecticut, Massachusetts
  and Rhode Island apply one state code in every town. Maine's 439 towns of 4,000 people or fewer get
  `no-code-applies`, with the statute. Vermont homes get `no-code-applies`; its commercial buildings get the
  state code.
- Manchester has no town data loaded, and still gets a complete New Hampshire snapshot. Bedford differs from it
  only by its three town operations. Adding a town is data: an adoption record, plus an amendment set only where
  the law lets the town change the text.

## 9. A model that uses the same tools

With an MCP client connected (`docs/mcp.md`), the question is:

> I am adding a deck with a ledger to my house at 15 Jenkins Rd, Bedford, NH, permit date March 2025. How deep do
> the footings need to be? Quote the code and check your quotes.

The model has to call `resolve_address` before it can search. It then cites sections with hashes and
confirms its quotes with `verify_quote`. `just eval` measures the same behaviour across models (`evals/README.md`).

## 10. Why it can keep improving

```bash
just controls show 1599
just controls add IRC-2021 R313.2 --snapshot MA-BOSTON/residential/2025-03-01 \
    --statement "Rentals need sprinklers" --quote "Owner occupied rentals need sprinklers."
just extract-status --snapshot MA-BOSTON/residential/2025-03-01
just amendments-expect
just controls snapshot MA-BOSTON/residential/2025-03-01/044a82ec7b13
just controls snapshot MA-BOSTON/residential/2025-03-01
```

![amendments-expect and controls snapshot output](images/guarantees.svg)

Each command shows one guarantee from "Stable contracts, replaceable parts" in `docs/approach.md`:

- **Traceable.** A control records the model that proposed it, the person who reviewed it and their note.
  Replacing the model later does not lose that record.
- **Guarded.** A paraphrase is refused: "evidence quote is not an exact substring". Nothing, from a model or a
  person, is stored unless the text contains it.
- **Recoverable.** The extraction status keeps every run, including rejected answers and their reasons, so an
  improved validator can recheck them without a new model run (`just extract-revalidate`).
- **No regressions.** `amendments-expect` checks every state's generated amendments against a reviewed summary
  in a few seconds, so a reader fix for one state cannot quietly break another.
- **Bounded rework.** In the most complex corpus, an earlier Boston snapshot, named by its Merkle prefix, still
  reproduces and keeps its accepted controls. Compare the two counts: only sections whose text changed differ.
