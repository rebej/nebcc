# Adding a town

Every one of the 1,603 towns in the six states already resolves: the registry holds each town, its state's
precedence model and the state's adoptions, so `just resolve` and `just snapshot` work for any address. Adding a
town means recording what the **town itself** does on top of its state's code. That is data, not code: no Python
changes are needed. `docs/approach.md` (section 5) shows where state law leaves room for a town to act.

## 1. Decide what the town needs

| State (precedence model) | What a town can do | What to add |
| --- | --- | --- |
| Connecticut, Massachusetts, Rhode Island (uniform) | nothing to the building codes; the state code applies as written | a town note at most |
| Maine (threshold), more than 4,000 residents | nothing: no other building code is allowed | a town note at most |
| Maine (threshold), 4,000 or fewer | adopt the state code by reference | an adoption record and an empty amendment set |
| New Hampshire (floor) | add local amendments, confirmed by the state board | an adoption record and an amendment set |
| Vermont (partial) | not recorded: the registry has no rule for town building codes | a town note; ask before recording more |
| Any state, zoning | adopt a zoning ordinance | an adoption record, a source entry and a reader for its format |

Read the town's ordinance first. The town note records what it says even when nothing else is added.

## 2. The town note

In `registry/data/records.toml`, add a `[[town]]` entry. It holds what the ordinance says about which edition
it enforces and what it changes, what could not be read, the source and how it was verified:

```toml
[[town]]
id = "NH-BEDFORD"
notes = "Town Code ch. 92, § 92-9 (read in full) adopts the edition RSA 155-A names ... The PDF's file metadata is dated 2013, so later amendments may be missing."
source_url = "https://www.bedfordnh.gov/DocumentCenter/View/84/Building-Ordinance-PDF"
verification = "primary"
```

Town ids are `<state>-<NAME>`, as `just resolve` prints them.

## 3. The adoption record

Add one `[[adoption]]` entry for each code the town changes, in the same file:

```toml
[[adoption]]
key = "NH-BEDFORD-CH92-IRC2021"            # town, ordinance, code and edition
jurisdiction = "NH-BEDFORD"
document = "IRC-2021"                      # the base code the state also adopts
state_code_name = "Bedford Town Code ch. 92, § 92-9 (local amendments to the IRC)"
in_force_start = 2024-07-01
in_force_end = 2027-01-01                  # Bedford follows the state's edition window
citation = "Bedford Town Code § 92-9 A(4)(b)"
source_url = "https://www.bedfordnh.gov/DocumentCenter/View/84/Building-Ordinance-PDF"
verification = "primary"
notes = "What was read, and what is unknown: here, the ordinance's own adoption date."
```

Dates come from the ordinance or the state law it follows. Where a date is not known, say so in `notes`;
never estimate it. Load the records:

```bash
just registry-load
just resolve --date 2025-03-01 "15 Jenkins Rd, Bedford, NH 03110"   # the town layer is now listed
```

An adoption of a document that the state also adopts becomes a town layer in every snapshot it is in force
for.

## 4. The amendment set

Create `corpus/data/amendments/<key>.toml`, named for the adoption key. Each operation changes one section:

```toml
[set]
adoption = "NH-BEDFORD-CH92-IRC2021"
source_url = "https://www.bedfordnh.gov/DocumentCenter/View/84/Building-Ordinance-PDF"

[[op]]
ord = 2
operation = "substitute"
target = "R303.7"
target_sha256 = "aa25fab06c9ed281141e513f8e6de66cb20027116907fc5383e1b2f7769bf089"
find = "There shall be a wall switch"
until = "six or more risers."
ref = "Bedford Town Code § 92-9 A(4)(b)[2]"
text = "Where lighting outlets are installed in interior stairways, there shall be ..."
note = "How the operation was placed, and what was left in place."
```

- **`operation`**: `append`, `substitute`, `replace`, `add` or `delete`.
- **`target_sha256`**: the hash of the section text the operation was written against. Get it from
  `just snapshot-section <town>/<code>/<date> <number>`. It is required for every operation except `add`.
- **`find` / `until`**: short phrases that locate the passage to change. They locate ICC text; they do not
  reproduce it (`docs/licensing.md`). Use the shortest phrase that occurs once.
- **`text`**: the town's own words, as the ordinance states them.
- **`ref`**: the ordinance section. **`note`**: how the operation was placed, and anything uncertain.

A town that adopts the state code by reference and changes nothing gets a set file with the `[set]` table and
no operations. That makes "no changes" a recorded fact, not a missing file.

## 5. Load, build and check

```bash
just amendments-load
just snapshot NH-BEDFORD --code residential --date 2025-03-01
just amendments-view NH-BEDFORD --code residential --date 2025-03-01            # the town layer, item by item
just amendments-view NH-BEDFORD --code residential --date 2025-03-01 R303.7     # one section, word by word
just test tests/test_town_amendments.py
```

`amendments-view` replays the layers and confirms that they reproduce the snapshot's Merkle root. An operation
that does not apply cleanly is reported as a warning, never applied silently: a target whose text differs from
`target_sha256`, a locator that is not found or found more than once, a section that does not exist.

`tests/test_town_amendments.py` fails when:

- a town layer has no set file, or a set file names an adoption that is not recorded;
- an operation has no ordinance reference, or no `target_sha256`;
- the database holds different operations from the file (`just amendments-load` was not run);
- the town layer applies with any warning.

Every town set is checked on every `just check`, so a later change to the base code or the state's amendments
that moves a town's target text shows up as a failing test.

## 6. Optional: design values, flood zones, zoning

- **Design values** (snow load, wind speed, frost depth, and the rest of IRC Table R301.2): add `[[hazard]]`
  entries to `registry/data/hazards.toml`, each with its basis, source and verification level, then
  `just hazards-load`. A value that was not found goes in the file's list of gaps, not a guess. In Connecticut,
  Massachusetts and Rhode Island the state amendments already hold town-by-town tables.
- **Flood zones**: add the town to `towns` in `registry/data/hazards.toml` and run `just hazards-load`.
- **Zoning**: add a source entry in `sources/documents/<state>.toml` (`get = "manual"` where the publisher
  refuses automated downloads), an adoption record whose document is the ordinance itself, then
  `just corpus-ingest <document>`. A reader for the publisher's format must exist: Municode Word exports and
  eCode360 pages have one (`docs/corpus.md`, "Town ordinances").

## 7. Controls

A town layer reuses every accepted control on the sections it does not change. The sections it does change have
new hashes, so they have no controls yet:

```bash
just extract-run --snapshot NH-BEDFORD/residential/2025-03-01 --backend claude
just controls list --state proposed --full
```

Review and accept them as for any other section (`docs/extraction.md`).
