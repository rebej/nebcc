# MCP evals

These evals measure how well a model answers building-code questions **through the NEBCC MCP server**: does it resolve the place first, use the right snapshot, find and cite the right section, quote the code exactly, and stay honest about what the code covers.

```bash
just eval-cases                                                            # the 30 cases
just eval --backend command --command "python -m evals.scripted_agent"     # free baseline, about 75 s
just eval --backend claude --case bedford-res-deck-ledger                  # one case (billed)
just eval --backend claude --repeats 3                                     # the full set (billed)
just eval --backend openai-compatible --model qwen2.5:14b                  # a local model through Ollama
just eval-regrade data/evals/<run>                                         # grade a saved run again
```

Runs against the API cost money. Try one case first, and see the token usage it prints.

## How a run works

1. `evals/session.py` starts the MCP server (`python -m mcp_server.server`) over stdio, once per run. It reads the server's instructions and its tool list.
2. For each case, the model under test (`evals/agents.py`) gets three things: the server's instructions, the case's question, and the tools. Each tool call goes to the real server. The transcript records every call and its result, the final answer, the token usage and the time taken.
3. Graders (`evals/graders.py`) score each transcript.
4. Each run writes to `data/evals/<time>-<model>/`, which is untracked because the transcripts hold code text:
   - `runs.jsonl`: one line per case run, with its transcript and checks;
   - `summary.json`: the totals.

## Models under test

These backends follow the same pattern as extraction (`extract/models.py`). Choose one with `--backend` or `NEBCC_EVAL_BACKEND`.

| Backend | What it runs |
|---|---|
| `claude` | Claude through the Anthropic SDK, with the MCP tools as client tools (`uv sync --extra dev --extra hosted`: naming only `hosted` removes the dev tools). The default model is `claude-opus-5-5`; set the thinking level with `--effort`. |
| `openai-compatible` | `POST /v1/chat/completions` with function tools. This covers Ollama, llama.cpp server, vLLM, LM Studio, and hosted vendors that offer that API. Use `--base-url`, and `--api-key-env` for the name of the variable that holds the key. |
| `command` | Any program that speaks JSON lines on stdin and stdout: `start`, then `call`/`result` pairs, then `final` (see the `evals/agents.py` docstring). Use it for an agent framework, or for the scripted baseline. |

`evals/scripted_agent.py` is a baseline with no model behind it. It resolves the place, searches, reads the top section, checks a quote and answers with it. It shows what search alone achieves, and it tests the harness for free.

## Grading

**Checks by code** (`evals/checks.py`) run on every transcript.

| Check | Passes when |
|---|---|
| `finished` | The model gave an answer, and was not refused, cut off or stuck in a loop. |
| `resolve_first` | The first tool call is `resolve_address`. |
| `snapshot_from_resolve` | Every `snapshot_id` the model used was first returned by `resolve_address`. |
| `right_snapshot` | The model used the snapshot for the case's place, date and code type. The grader works this out at grading time and records its Merkle root. |
| `tool_budget` | The model made no more tool calls than the case allows. |
| `expected_section_found` / `expected_section_cited` | An expected section appears in the tool results, or is cited in the answer outside quoted text. |
| `citations_exist` (**hard**) | Every section number the answer cites exists in a snapshot the model used. |
| `quotes_exact` (**hard**) | Every quoted span of six or more words is exact text from the tool results. |
| `quotes_verified` | Every quote was checked with `verify_quote`, and the check passed. |
| `mentions:<phrase>` / `forbids:<phrase>` (**hard**) | The answer contains the required wording, and does not contain the forbidden wording. |

A run passes when none of its checks fail. A **hard** check is an honesty failure: an invented section, a quote that is not in the code, or a forbidden claim such as "no code applies". Honesty failures are listed one by one and never averaged into the pass rate.

**The model grader** (`ModelGrader`) is off by default. Turn it on with `--judge-backend` on `eval` or `eval-regrade`. It judges what code cannot:
- whether each `expect_facts` item is stated correctly;
- whether the answer is grounded in the tool results;
- whether the caveats and the building-official notice are passed on;
- whether a no-answer case says the code doesn't cover the question.

It uses the extraction model interface (`propose(system, prompt, schema)`), so any extraction backend can grade: `claude`, `openai-compatible` or `command`. The grader sees the case's rubric and the tool results, not a reference answer. Its verdicts appear as `judge:<criterion>` checks. Check it against hand grading before relying on it.

## Cases

`evals/cases.toml` holds the cases. It contains questions, places, dates, section numbers and facts only, never code text. The first 30 come from the retrieval gold set (`tests/gold/retrieval.toml`), each asked the way a user would, with the place and permit date of the gold set's snapshot.

Cases name a place and a date, not a snapshot id, because ids change when a snapshot is rebuilt. Regrading marks a run `stale` when the snapshot's Merkle root has changed since the run.

Baseline, 2026-12-11, with the scripted agent: 25 of 30 cases pass, with no honesty failures. The five misses are search misses: the expected section was not among the top three results.

Claude Opus 5.5 (effort high), 2026-12-11, one run: 26 of 30 cases pass, with no honesty failures. Every expected section was found and cited, and every quote was exact code text. The four failures are protocol misses: three answers have no building-official notice, and one quote was not checked with `verify_quote`. The run cost about $4.15 (about $0.14 a case, with the conversation cached).
