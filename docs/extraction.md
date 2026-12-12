# Control extraction

Extraction proposes control tests for code sections. It is the only part of
NEBCC where a language model's output becomes data. Evals also call models, but
only to measure them, and search uses small local embedding and reranking models
that rank sections but never write text. Extraction is vendor-agnostic: every
model gets the same instructions, section prompt and JSON schema (`extract/prompt.py`), and every
answer goes through the same checks in code before anything is stored:

- the evidence quote must be an exact substring of the section,
- exception links must point to real sections (and their quotes must match),
- applicability labels are cleaned: placeholders such as "none" or "all" are
  dropped, and occupancy groups and construction types must be named by the
  section, its title or a parent section (`extract/labels.py`),
- valid controls are stored as **proposed**; nothing is served until a person
  accepts it (`just controls ...`).

Runs are keyed by section hash, model name and prompt version, so re-running
does no repeat work, and a different model or a new prompt version re-proposes
only what it has not seen. The model name is recorded as `<backend>:<model>` on
every run and control, so results from different models can be compared.

> **Licensing.** Prompts contain section text from your own copy of the code.
> A local model keeps it on your machine. Sending it to a hosted provider is
> your decision under the publisher's terms (see `licensing.md`).

## Pipeline

1. **Select.** Pick sections that are new or whose SHA-256 changed since the last run (`extract/run.py`).
2. **Assemble context.** Send each section with its parent headings, the sections it cross-references and
   the defined terms it uses (`extract/context.py`).
3. **Propose.** The model returns zero or more control records against the JSON schema in
   `extract/prompt.py`. Definitions and scoping sections legitimately yield none, and that result is recorded.
4. **Validate.** Code rejects any record whose evidence quote is not an exact substring of the section, or
   whose exception links do not point to real sections (`extract/validate.py`). It also cleans the
   applicability labels. An occupancy or construction-type key that holds a label the text does not name,
   such as a made-up "Group K", is cleared, so that the control is not limited on that key. A cleared key
   widens where the control shows up; it never hides it. `just controls check-labels [--fix]` applies the
   same rule to stored controls.
5. **Store.** Valid records are saved as proposed, with the model name, prompt version and source section
   hashes.
6. **Review.** A person accepts, edits or rejects each proposal (`just controls ...`); only accepted controls
   are served.

## Workflow

```bash
just extract-run IBC-2021 --chapter 8 --limit 3 ...    # try a few sections first (backend flags below)
just extract-status IBC-2021 --chapter 8               # sections done, controls proposed / rejected
just extract-revalidate IBC-2021                       # after a validator fix: recheck stored rejections
just controls list --state proposed --chapter 8 --full # review
just controls accept 12 13 14
just controls reject 15 --note "restates the scope"
just controls edit 16 --statement "..."                # returns to proposed; accept it after
just controls add IBC-2021 803.4 --statement "..." --quote "..." --exception 2603.9   # by hand
just controls add IRC-2021 AQ107.1 --snapshot MA-BOSTON/residential/2025-03-01 --statement "..." --quote "..."  # state text
just controls snapshot NH-BEDFORD/residential/2025-03-01   # accepted controls that apply to a snapshot
just controls-export --state accepted                  # back up to data/exports/controls-<timestamp>.jsonl
```

A run stores every rejected answer with its reasons, and a section that has a
run is not sent to the model again. After the validator changes,
`just extract-revalidate` checks those stored answers again without calling a
model, and stores the ones that now pass as proposed. Exceptions written as
empty placeholders (`{"section": "", "quote": ""}`) are dropped, and a quoted
exception with no section number is read in the section itself.

Controls and review decisions live only in the local database, and `just
db-reset` erases them. `just controls-export` writes them to JSON Lines (a
header line, then one control per line with its sources, exceptions, reviewer
and dates). Filter with `--state`, `--document` and `--chapter`; `--out -`
prints to stdout. The quotes are verbatim code text, so keep exports local.

`just controls-import FILE` restores an export (add `--dry-run` to see what it
would do first). After `just db-reset`, reload the registry, ingest the same
documents and load the amendments first, then import:

- controls already present are skipped; if the database copy is still
  proposed and the file holds a review, the review is restored onto it;
- a control whose source text changed since the export comes back as proposed;
- a control whose document is not ingested is left out and listed;
- a copy reviewed differently in the database is kept as it is and listed as
  a conflict.

Re-ingesting a document whose section text changed returns that section's
accepted controls to proposed (`just corpus-ingest` reports how many).

## Amended sections (state and town text)

State and town amendments produce text the base document does not hold, so
extraction over `IRC-2021` never sees it. Point any command at a snapshot instead
of a document to cover its state- and town-amended sections:

```bash
just snapshot NH-BEDFORD --code residential --date 2025-03-01          # prints the snapshot id, e.g. 7
python -m extract.cli run --snapshot NH-BEDFORD/residential/2025-03-01 --backend openai-compatible --model qwen2.5:14b
python -m extract.cli prepare --snapshot NH-BEDFORD/residential/2025-03-01 --model agent:claude-code --out data/extract/snap7
python -m extract.cli import data/extract/snap7/answers.jsonl --model agent:claude-code
python -m extract.cli status --snapshot NH-BEDFORD/residential/2025-03-01
```

- The model sees the amended text, with its parents, references and definitions
  taken from the same snapshot (sections the amendments deleted are left out).
- Controls cite the base document id and the amended text's hash, so
  `list_controls` in the MCP server returns them for every snapshot holding
  that text, and only for those.
- Runs are keyed by text hash: snapshots that share amended text (two dates under
  the same amendments) are extracted once.
- When the amendments change, the amended text gets a new hash: its controls stay
  with the old snapshots, and `status --snapshot` on a new one lists the sections
  still to extract.
- `controls-import` treats amended text held by any snapshot as live, so build
  the snapshots before importing a backup.

## Choosing a model

Pass flags to `just extract-run`, or set them once in the environment:

| Variable | Flag | Meaning |
| --- | --- | --- |
| `NEBCC_LLM_BACKEND` | `--backend` | `openai-compatible` (default), `claude` or `command` |
| `NEBCC_LLM_MODEL` | `--model` | the model id for that backend |
| `NEBCC_LLM_BASE_URL` | `--base-url` | openai-compatible server URL (default `http://localhost:11434/v1`, Ollama) |
| `NEBCC_LLM_API_KEY_ENV` | `--api-key-env` | name of the variable that holds the key, for servers that need one |
| `NEBCC_LLM_COMMAND` | `--command` | the program the command backend runs |

### A local model (Ollama, llama.cpp, vLLM, LM Studio)

Any server with an OpenAI-style `/v1/chat/completions` endpoint works, with
no extra Python packages. Example with Ollama:

```bash
ollama pull qwen2.5:14b          # any instruction-tuned model; larger is better at exceptions and exact quotes
ollama serve                     # if it is not already running
just extract-run IBC-2021 --chapter 8 --backend openai-compatible --model qwen2.5:14b --limit 3
```

For llama.cpp (`llama-server`), vLLM or LM Studio, add `--base-url`, e.g.
`--base-url http://localhost:8080/v1`. NEBCC asks for JSON-schema constrained
output; if the server does not support it, it falls back to putting the schema
in the prompt and parsing the JSON from the answer. Expect more rejections from
small models: they are caught by validation, never stored.

The same backend reaches hosted vendors that offer an OpenAI-compatible API:
set `--base-url` to the vendor's URL and `--api-key-env` to the variable that
holds your key.

### Claude

```bash
uv sync --extra dev --extra hosted        # installs the anthropic package
ant auth login                            # or export ANTHROPIC_API_KEY=...
just extract-run IBC-2021 --chapter 8 --backend claude --limit 3
just extract-run IBC-2021 --chapter 8 --backend claude              # the rest
```

Defaults to `claude-opus-5-5` at `--effort high`, with structured output (the
answer always parses), the instructions cached across sections, and the API's
refusal fallback turned on. Choose another Claude model with `--model`.

### A local agent

Two ways, depending on how the agent works.

**One section at a time (command backend).** Any program can be the model: it
receives `{"instructions", "prompt", "schema"}` as JSON on stdin and prints the
JSON answer. For a CLI agent that takes a text prompt on stdin, the adapter
does the conversion:

```bash
just extract-run IBC-2021 --chapter 8 --backend command --limit 3 \
    --command "python -m extract.agent_adapter claude -p"
```

Replace `claude -p` with your agent's non-interactive command line (check its
own docs for the flag that reads the prompt from stdin and prints only the
answer). Run the agent without tool permissions: it only needs to read the
prompt it is given.

**Whole batches (file round trip).** For an agent that works on files, such as
a Claude Code subagent, write the tasks out and import the answers:

```bash
just extract-prepare IBC-2021 --chapter 8 --model agent:claude-code --out data/extract/ibc8
#   data/extract/ibc8/instructions.md   the instructions
#   data/extract/ibc8/schema.json       the answer schema
#   data/extract/ibc8/tasks.jsonl       {"task_id", "prompt"} per section
# Have the agent write data/extract/ibc8/answers.jsonl: {"task_id", "response"} per task,
# answering each prompt from its text alone.
just extract-import data/extract/ibc8/answers.jsonl --model agent:claude-code
```

Use the same `--model` name for prepare and import: prepare skips sections
that name has already answered. `data/` is untracked, so task files containing
code text stay local.

## Comparing models

Run the same chapter with two backends under different model names, then
compare `just extract-status` and the proposals side by side with
`just controls list --chapter 8 --full`. Reject or accept per control; each
records which model proposed it.
