# The approach

NEBCC answers one question: **what must this project meet, at this address, on this date?** It breaks the
question into parts, gives each part an answer that can be checked, and gives each part to whoever is best at
it: code, a model, or a person. The parts meet at a few stable contracts, so any one of them can be improved or
replaced without losing the work already done. That is what lets the system keep getting better.

## 1. The question, broken down

Each part has one right answer, and a proof that anyone can check without trusting the step before it.

```mermaid
flowchart TB
    Q(["What must this project meet,<br/>at this address, on this date?"])
    Q --> S1
    S1["<b>Where is it?</b><br/>address → one jurisdiction chain<br/><i>proof: the town polygon and the state statute</i>"]
    S1 --> S2["<b>Which code is in force?</b><br/>state rule + town adoption + permit date<br/><i>proof: adoption record, source, effective dates;<br/>or an explicit reason: no-code-applies</i>"]
    S2 --> S3["<b>What does the text say there?</b><br/>base code + state layer + town layer = one snapshot<br/><i>proof: Merkle root of every section's hash;<br/>the replay must reproduce it</i>"]
    S3 --> S4["<b>What must be done?</b><br/>one requirement at a time: a control<br/><i>proof: an exact quote from a section, at its hash</i>"]
    S4 --> S5["<b>Does this project comply?</b><br/>project facts against accepted controls<br/><i>proof: each result cites section @ hash and the control</i>"]
    S5 --> A(["A cited answer:<br/>PASS · FAIL · WAIVED · NEEDS DATA"])

    S1:::code
    S2:::code
    S3:::code
    S4:::shared
    S5:::shared

    classDef code fill:#e8f0fe,stroke:#3367d6,color:#1a1a1a
    classDef shared fill:#fef7e0,stroke:#e8a400,color:#1a1a1a
```

Blue parts are computed: no model takes part, and the same inputs always give the same answer. Yellow parts
need reading and judgment: a model drafts, code checks, and a person decides. Because the snapshot is fixed
before any text is read, a model only ever sees the text that applies. A wrong jurisdiction or edition is ruled
out by construction, not filtered out afterwards.

## 2. Who does what

Each party does what it is best at, and every handoff has a check.

```mermaid
flowchart LR
    subgraph M["Models: read language at scale"]
        M1["Propose controls<br/>from section text"]
        M2["Answer a person's question<br/>through the MCP tools"]
    end
    subgraph C["Code: what can be computed and checked"]
        C1["Resolve address + date<br/>to one snapshot"]
        C2["Validate each proposal:<br/>quote exact, sections real,<br/>labels named in the text"]
        C3["Scope every search<br/>to the snapshot"]
        C4["Run rules on<br/>project facts"]
    end
    subgraph P["People: judgment and responsibility"]
        P1["Accept, correct<br/>or reject controls"]
        P2["Write rules, gold questions<br/>and example projects"]
        P3["Fix a reader or validator<br/>when a review shows a pattern"]
    end

    M1 --> C2 --> P1 --> C4
    P2 --> C4
    C1 --> C3 --> M2
    P1 -. "a pattern of errors" .-> P3 -. "better text and checks" .-> C1

    classDef code fill:#e8f0fe,stroke:#3367d6,color:#1a1a1a
    classDef model fill:#f3e8fd,stroke:#8430ce,color:#1a1a1a
    classDef person fill:#e6f4ea,stroke:#188038,color:#1a1a1a
    class C1,C2,C3,C4 code
    class M1,M2 model
    class P1,P2,P3 person
```

**Nothing a model writes is served until code has checked it and a person has accepted it.** A model that
invents a quote is stopped by the validator. A correct quote with a wrong statement is caught by the reviewer.
Neither has to be trusted alone.

## 3. Stable contracts, replaceable parts

Every part of the system can be improved or swapped: the model, the prompt, the document readers, the validator,
the rules. What holds still is a small set of contracts between them. Work recorded against a contract stays
valid when the parts around it change.

```mermaid
flowchart TB
    subgraph R["Replaceable: improve or swap at any time"]
        direction LR
        R1["Extraction model<br/>and prompt"]
        R2["Document and<br/>amendment readers"]
        R3["Validator and<br/>label checks"]
        R4["Rules and<br/>project facts"]
        R5["The model a<br/>person asks"]
    end
    subgraph K["Stable contracts"]
        direction LR
        K1[("Section<br/>number + SHA-256")]
        K2[("Snapshot<br/>Merkle root")]
        K3[("Control: statement +<br/>exact quote @ hash")]
        K4[("Review decision<br/>on a control")]
    end
    subgraph T["Tests that hold the contracts"]
        direction LR
        T1["Expected amendment<br/>sets per state"]
        T2["Retrieval<br/>gold questions"]
        T3["Example projects<br/>and their results"]
        T4["Model evaluations<br/>through MCP"]
    end
    R --> K
    T --> K

    classDef durable fill:#f1f3f4,stroke:#5f6368,color:#1a1a1a
    class K1,K2,K3,K4 durable
```

- **A better model or prompt** adds proposals next to the existing ones. Runs are keyed by section hash, model
  and prompt version, so models can be compared on the same text, and accepted controls are kept whichever
  model proposed them.
- **A better reader** changes only the sections whose text it corrects. Those sections get new hashes, so only
  their controls go back for review, and everything else stays accepted.
- **A better validator** rechecks the answers it rejected before (`just extract-revalidate`), so a fix
  recovers past work instead of paying for it again.
- **A new rule or project fact** links to accepted controls by section and wording, and is skipped for projects
  it is not about.

Boston is the most complex corpus, and the test of this design. Massachusetts replaces the code's Chapter 1
and writes its amendments as prose instructions in a PDF. In Boston, 337 residential and 599 commercial sections
carry state text, against 39 and 48 in Bedford. The same contracts hold there unchanged: each section has its
hash, the snapshot replays to its Merkle root, and every control quotes the Massachusetts text it came from.

## 4. How improvements accumulate

Review is where the system learns. A decision is stored against the exact text it was made on. A mistake that
repeats becomes a fix to the tool that made it, and the fix becomes a test.

```mermaid
flowchart LR
    propose["Model proposes"] --> check["Code checks"] --> review["Person reviews<br/>accept · correct · reject"]
    review --> decisions[("Decisions,<br/>keyed to the<br/>section hash")]
    decisions --> serve["Served: search,<br/>MCP, control tests"]

    review -- "same mistake<br/>many times" --> fix["Fix the tool:<br/>reader, validator,<br/>label check"]
    fix --> tests[("Regression tests")]
    fix --> recheck["Recheck stored answers<br/>(no new model call)"] --> review

    change["Source text changes"] --> reopen["Only that section's<br/>controls reopen"] --> review

    classDef durable fill:#f1f3f4,stroke:#5f6368,color:#1a1a1a
    class decisions,tests durable
```

What this guarantees over time:

| Property | How it holds |
| --- | --- |
| Decisions last | A review decision is keyed to the section's SHA-256 and holds in every snapshot that has that text. |
| Rework is bounded | A text change reopens only the controls on that section; nothing else is re-reviewed. |
| Fixes do not regress | `just amendments-expect` compares every state's generated amendments with a reviewed summary. |
| Past answers reproduce | Snapshots are never overwritten; a label with its Merkle prefix always names the same text. Each snapshot records the amendment operations it applied, and reloading a set expires operations instead of deleting them, so `amendments-view` can replay a stored snapshot. |
| Past work is recoverable | Rejected answers are kept with their reasons and rechecked when the validator improves. |
| Every answer is traceable | Each control records the model that proposed it, the reviewer and the note; each result cites section @ hash. |

## 5. Any town, any state in scope

Every town in the six states goes through the same pipeline. What a town needs beyond its state's code is set by
state law, and the registry records that law as the state's precedence model, with its statute. Adding a town is
data, not code: an adoption record, and an amendment set only where the law lets the town change the text.

```mermaid
flowchart TB
    T(["Any town + permit date"]) --> P{"State precedence model<br/>(registry, with statute)"}
    P -->|"Uniform<br/>CT · MA · RI"| U["State code as written<br/>town-by-town design values<br/>are in the state layer"]
    P -->|"Threshold<br/>ME"| M{"More than<br/>4,000 residents?"}
    M -->|yes| M1["State code;<br/>no other code allowed"]
    M -->|no| M2["no-code-applies,<br/>unless the town adopts<br/>the state code by reference"]
    P -->|"Floor<br/>NH"| F["State code<br/>+ the town's own amendments,<br/>confirmed by the state board"]
    P -->|"Partial<br/>VT"| V["Commercial: state code<br/>Homes: no-code-applies"]

    U --> S[("Snapshot")]
    M1 --> S
    F --> S
    V --> S
    M2 --> R(["Explicit reason,<br/>with the statute"])
    V --> R

    classDef none fill:#f1f3f4,stroke:#5f6368,color:#1a1a1a
    classDef town fill:#e6f4ea,stroke:#188038,color:#1a1a1a
    class U,M1 none
    class F,M2 town
```

Grey branches need nothing from the town: the state layer covers every town alike. Green branches are where a
town's own action changes the answer, so those are the only places where town data is added.

| What the town has | What is added | What checks it |
| --- | --- | --- |
| Only the state code | nothing | `just coverage` gives the town a snapshot |
| Adopts the state code by reference (Maine, 4,000 or fewer) | an adoption record: source, dates | `just resolve` shows it with its source |
| Its own amendments (New Hampshire) | an amendment set: operations keyed to each target section's hash, in the town's own words | a changed target text or a missing locator is reported as a snapshot warning, never applied silently; the replay must reproduce the snapshot root |
| A zoning ordinance | an adoption record and the ordinance text, through a reader for its publisher's format | readers are shared by every town on the same publisher (Municode, eCode360) |
| Local design values (snow, wind, frost) | registry entries with source and verification level | values not found are listed as gaps, not guessed |

The parts that cost the most are written once per state, not once per town: the state amendment reader, its
expected set, and the controls on the state's amended sections. Every town in that state reuses them. A town's
own work is small and it is checked the same way: Bedford's building ordinance is three operations, each pinned
to the hash of the section it changes. The steps, and the tests that hold them, are in `docs/adding-a-town.md`.

## 6. When a code changes

The ICC publishes new editions and corrections, states adopt editions and revise their amendments, and towns
amend their ordinances. None of these changes overwrites anything. Each change produces new section hashes, and
everything keyed to a hash reacts on its own: work on unchanged text is kept, and work on changed text goes back
for review.

```mermaid
flowchart LR
    C(["A source changes:<br/>ICC, state or town"]) --> D{"Kind of change"}
    D -- "takes effect<br/>on a date" --> R["New adoption record<br/>with its own in-force dates"]
    D -- "corrects<br/>the text" --> V["Corrected text,<br/>same adoption"]
    R --> H["New section hashes<br/>where the text differs"]
    V --> H
    H --> S["New snapshot,<br/>new Merkle root"]
    H --> K["Controls on changed sections<br/>reopen or drop out"]
    H --> X["Extraction runs only<br/>on the new hashes"]
    H --> W["Town operations pinned<br/>to the old text warn"]
    S --> O[("Earlier snapshots<br/>unchanged, still reproducible")]

    classDef durable fill:#f1f3f4,stroke:#5f6368,color:#1a1a1a
    class O durable
```

**Dates decide which version applies.** Every adoption record has its own in-force dates, and an operation can
start later than its adoption. A permit date selects the edition and the amendments in force on that date, so
a new edition or amendment is added next to the old one, never in place of it. A transition period, where
either edition may be chosen, is recorded as overlapping dates with a caveat on the snapshot.

| What changes | What is done | How the system adapts |
| --- | --- | --- |
| The ICC publishes a new edition | A new document and the states' adoption records with their dates; the user's copy is ingested as a new document | Permit dates before the change keep resolving to the old edition. Until the new text is ingested, later dates report `text-unavailable`, not the old text |
| The ICC corrects an edition (errata, reprint) | Re-ingest the corrected copy | Unchanged sections keep their rows and hashes. Changed sections get new versions, and the old ones are expired, never deleted. Accepted controls on a changed section return to proposed |
| A state adopts new amendments or a new edition | A new adoption record and amendment set, with the new dates | Both versions stay available: a permit date selects one. The new text gets new snapshots; snapshots for earlier dates are unchanged |
| A state corrects its amendment document | Download the new version (`just sources` reports the changed file), then `just amendments-load` | `just amendments-expect` shows every operation that changed, for review before the expected set is updated. The replaced operations are expired, not deleted, so earlier snapshots still replay. Sections whose text changed drop their controls in the new snapshot |
| A town amends its ordinance | Edit the amendment set, or add an adoption record for the amended ordinance with its date (`docs/adding-a-town.md`) | `tests/test_town_amendments.py` fails if an operation no longer applies cleanly. Only the town's changed sections need new controls |
| The base text under a town operation changes | Nothing, until a test fails | The operation's `target_sha256` no longer matches, so the snapshot carries a warning and the town test fails, naming the operation to check |

**What a change costs.** The work scales with how much text changed, not with the size of the code or the number
of towns. A snapshot rebuilt from unchanged text gets the same Merkle root and is reused. Controls are reviewed
again only for sections whose hash changed. Extraction runs are keyed by section hash, model and prompt
version, so `just extract-run --snapshot <label>` proposes controls only for the new text. Every earlier
answer stays reproducible: a snapshot label with its Merkle prefix still names the exact text it was built from.
