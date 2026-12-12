# search: snapshot-scoped code search

`engine.py` searches the effective sections of one snapshot (base code, then
state amendments, then town amendments) or the live sections of some documents.
Everything runs locally: Postgres full-text search, pgvector, and ONNX models via
fastembed on the CPU.

```bash
just search-eval                  # gold set: top-5 rate, top-1, out-of-snapshot results
just search-eval --misses         # also list each question whose answer is not in the top five
just search-eval --snapshot NH-BEDFORD/residential/2025-03-01     # one snapshot (id or label)
just search-eval --no-rerank      # fusion only, for comparison
```

## How a query runs

1. **Scope.** The snapshot's sections are a join on (section number, section
   hash) against `snapshot_section`. A section outside the snapshot cannot be
   produced at all, so there is nothing to filter out afterwards.
2. **Index on first use.** Sections are split into chunks of 1,200 characters
   with 200 characters of overlap. Each chunk starts with a label: code, number,
   the titles of up to four enclosing sections, the section's own title, and
   the chapter heading (for example "IRC R311.7.5.1 Means of egress > Stairways >
   Treads and risers > Risers. SECTION R311 ..."). Chunks record the label
   version they were built with; changing the label (`LABEL_VERSION`) rebuilds
   them on the next index. Chunks and embeddings are keyed by hash, so text
   shared by editions and snapshots is indexed once. A new snapshot is indexed
   the first time it is searched (Bedford residential takes about 2 minutes;
   an unamended snapshot reuses the edition's chunks).
3. **Two rankings.** Postgres full text (`ts_rank_cd` over an OR of the query
   words) and exact cosine distance on bge-small embeddings. The two are merged
   by reciprocal rank fusion (k = 60), with full text at weight 0.3.
4. **Rerank.** jina-reranker-v2 (a cross-encoder) re-orders the top 30 fused
   candidates, reading each candidate's best-matching chunk.
5. **Named sections.** A section number in the query ("R507.9.1.3") goes first.

## Gold set

`tests/gold/retrieval.toml` holds 52 questions, written as a homeowner,
contractor or plan reviewer would ask them, with the expected sections. It holds
no code text, only questions and section numbers.

- **Snapshots covered:** Bedford residential (27 questions), Bedford building
  (15), Boston residential (5) and Montpelier building (5).
- **Amended answers:** 21 questions have their answer in an NH- or
  Bedford-amended section.
- **Out-of-snapshot check:** one question has no answer. It asks about bathroom
  GFCI for Bedford, where NH deleted the IRC electrical chapters, and only checks
  that nothing outside the snapshot comes back.
- **Fair test:** the residential questions (snapshots 1 and 5) were used to
  choose models. The building questions (snapshots 4 and 6) were not, so they
  show whether the choice holds on new questions.
- **Snapshot ids:** the findings below were measured on snapshots 1, 4, 5 and
  6. After the table fixes (see below) the gold set points at the rebuilt
  snapshots 7, 27, 11 and 25, which hold the same places and dates with the
  corrected text. The old snapshots are kept, so the earlier runs can be repeated.

## Findings (2026-12-10)

Target: the expected section in the top five for at least 90% of
questions, and no result from outside the snapshot. `just search-eval` checks
the accepted 82% (below), not 90%.

### Result accepted: 82%, no leaks (2026-12-10; now 86% with the glossary, below)

| | Top 5 | Top 1 |
|---|---|---|
| All 51 answerable questions | 42 (82%) | 29 |
| Residential (used to choose) | 26/31 (84%) | |
| Building (not used to choose) | 16/20 (80%) | |
| Results from outside the snapshot | 0 | |

### Everyday-words glossary: 80% to 86% (44/51), no leaks

`search/glossary.toml` maps about 80 everyday phrases to the codes' words
(pickets → baluster, guard; drywall → gypsum board; outdoor faucet → hose bibb).
When a question contains one, its code terms are appended to the query before
full-text search, the embedding and the reranker (`search/glossary.py`).
`just search-glossary-check` confirms every code term occurs in the ingested
text. Compare with `just search-eval --no-glossary`.

| | Top 5 | Top 1 |
|---|---|---|
| Without the glossary | 41 (80%) | 29 |
| With the glossary | 44 (86%) | 30 |
| Results from outside the snapshot | 0 | |

Fixed: plumbing vent above the roof (P3103.1.1), drywall under floor joists
(R302.13) and the office floor load (Table 1607.1). Nothing that passed before
was lost.

**Caveat:** the glossary was written knowing these misses, and several entries
("above the roof", "underside of the floor", "floor load") cover them. The
entries are ordinary vocabulary rather than gold-set wording, and the building
questions also gained one, but this is not a clean held-out result. A fresh set
of questions would show how much of the gain is general.

Still missed (7): deck railing pickets (R312.1.3; stair sections now come back
instead of deck sections), the two "which rules cover …" pointer questions
(G2401.1, N1101.1), escape openings for R-3 (1031.2), accessible entrances
(1105.1, a child section ranks first), and Montpelier's stair width (1011.2) and
travel distance (1017.2).

### After the table-cell fix: 80% (41/51), no leaks

The section parser used to drop every line that was only a number, or only a
feet-inches value such as `12-6`, as if it were a page number. Those lines are
table cells, so about 400 sections lost their values (for example the fastener
spacings in Table R507.9.1.3(1) and the office row of Table 1607.1). The parser
now drops only the page's own number. Re-run on the rebuilt snapshots:

| | Top 5 | Top 1 |
|---|---|---|
| All 51 answerable questions | 41 (80%) | 29 |
| Results from outside the snapshot | 0 | |

One question changed: "design floor load in pounds per square foot for an
office" (Table 1607.1) dropped out of the top five. Its chunks now hold the
right values ("Offices 50"), but number-dense foundation tables (Table
1807.1.6.x) now rank above it on "pounds per square foot". The other nine
misses are the ones listed below.

### Parent titles in the label: 75% to 82%

| Step | All 51 | Residential | Building | Top 1 |
|---|---|---|---|---|
| bge-small + jina reranker | 38 (75%) | 24/31 | 14/20 | 28 |
| + parent titles in the chunk label | 42 (82%) | 26/31 | 16/20 | 29 |

The questions it fixed are listed under Remaining misses. It gained as much on
the building questions, which played no part in the change, as on the
residential ones.

One caveat: chunks are shared by (section number, text hash), so a section's
label is built from the parent titles in the first snapshot that indexed it. If
a town amendment renamed a parent but left the child alone, another snapshot
would show the other title in the child's label. The section text and the scope
are unaffected; only the label words differ.

A full run of 52 questions takes about 100 seconds on 32 cores.

### Old search versus new

The old SQLite search scores 15/26 on the Bedford residential questions, and
the new search started at 14/26 without the reranker. The engines are about
equal; the questions in everyday wording are much harder than the earlier
12-question check (92%), which used code vocabulary.

### The two rankings

Measured on snapshot 1: the position of the expected section in each ranking.

- **Vector ranking:** first place for 13 of 26 questions.
- **Full-text ranking:** usually far down, often below 100. Everyday words
  ("pickets", "grab rail", "shingles") are not the code's words, and common
  words ("house", "new") match everywhere.
- **Fusion at equal weight hurts.** For example, the dryer duct section is first
  by vector and 281st by full text, so it fell out of the top five.

Fusion variants on snapshots 1 and 5 (31 questions, top five):

| Ranking | Top 5 |
|---|---|
| Vector only | 21 |
| Full text only | 8–10 |
| Fusion, full text at weight 1.0 | 19 |
| Fusion, full text at weight 0.3 | 21–22 |

`ts_rank` with length normalisation did not change the picture. The full-text
ranking is kept at weight 0.3 because it still helps with exact terms and
section titles.

### Embedding models

Snapshots 1 and 5, 31 questions. Vector ranking only, then the same candidates
reranked. Indexing time is for these two snapshots on CPU (about 6,200 chunks).

| Model | Top 5 | Top 30 | Index time | + jina reranker (top 5 / top 1) |
|---|---|---|---|---|
| **BAAI/bge-small-en-v1.5** (384 dims) | 21 | 28 | 4.4 min | **24 / 16** |
| BAAI/bge-base-en-v1.5 (768) | 22 | 27 | 6 min | 24 / 17 |
| BAAI/bge-large-en-v1.5 (1024) | 23 | 27 | 16 min | 24 / 16 |
| mixedbread-ai/mxbai-embed-large-v1 (1024) | 23 | 27 | 16 min | 24 / 16 |
| snowflake/snowflake-arctic-embed-m (768) | 6 | 7 | 5 min | — |

- **Larger models gain one or two questions on their own, at up to 4× the
  indexing time.** With the reranker, all of them land at 24.
- **arctic-embed-m's score is a setup fault, not a real result.** It expects a
  fixed instruction in front of each query, which fastembed's default did not
  add. It was not retried, because the other models show the ceiling.

**Choice: bge-small.** With the reranker it matches every larger model, and it
indexes fastest.

### Rerankers

Top 30 vector candidates re-ordered by a cross-encoder (top 5 / top 1, out of 31).

| Reranker | bge-small | bge-base | bge-large | mxbai-large | Time for 31 questions |
|---|---|---|---|---|---|
| **jinaai/jina-reranker-v2-base-multilingual** | **24 / 16** | 24 / 17 | 24 / 16 | 24 / 16 | ~60 s |
| Xenova/ms-marco-MiniLM-L-12-v2 | 23 / 12 | 22 / 13 | 22 / 13 | 22 / 13 | ~22 s |
| BAAI/bge-reranker-base | 22 / 12 | 23 / 12 | 22 / 12 | 23 / 12 | ~50 s |

**Choice: jina-reranker-v2.** It is the best on every embedding model, at about
2 seconds per query on CPU. An earlier test on the 12-question check found that
reranking hurt; on these harder questions it helps.

### Why 90% was out of reach without changing the candidates

The expected section is in the top 30 candidates for only 27–28 of the 31
residential questions. So even a perfect reranker tops out at about 90%, and a
real one is well short of that. To pass, the right sections have to get into
the candidate list. Ideas, not yet tried:

- **Parent context:** done (see above).
- **A glossary of everyday words:** for example, pickets → balusters or guard,
  grab rail → handrail, outdoor faucet → hose bibb, vent above the shingles →
  vent terminal. Glossary entries should come from the code's definitions, not
  from the gold misses, and be checked on the building questions.
- **Pointer sections:** answers like N1101.1 and G2401.1 ("this chapter governs
  …") say little themselves. Weighting chapter-scope sections for "which rules
  cover …" questions could help.
- **The target:** questions in everyday wording are harder than ones in code
  vocabulary. Whether 90% suits them is an open question.

### Remaining misses (bge-small + jina + parent titles, 9)

Fixed by parent titles: footing frost depth (R403.1.4.1), staircase handrail
height (R311.7.8.1), NFPA 13 design standard (903.3.1.1) and office travel
distance in Bedford (1017.2).

| Question | Expected | What came back instead |
|---|---|---|
| deck railing pickets | R312.1.3 | deck sections (R507) |
| plumbing vent above roof | P3103.1.1 | other vent sections |
| which rules cover gas piping | G2401.1, R102.4.4 | appendix and permit sections |
| insulation and energy rules | N1101.1, R102.4.9 | scattered |
| drywall under floor joists | R302.13 | floor framing sections |
| escape windows, R-3 occupancy | 1031.2 | unrelated |
| accessible public entrances | 1105.1 | 1105.1.10 and nearby sections |
| exit stair width (Montpelier) | 1011.2 | 1027 sections |
| shop travel distance (Montpelier) | 1017.2 | 1006 sections |

The misses fall into three kinds:

- **Vocabulary:** pickets, shingles, drywall under joists. A glossary from the
  code's definitions is the next idea.
- **Pointer sections:** "which rules cover ..." questions, where the answer
  (G2401.1, N1101.1) only names another code.
- **Near misses:** the answer's child or neighbour came back (1105.1.10 for
  1105.1). Someone reading would find it, but the gold set counts these as
  misses.

To pass 90%, at most 5 of the 51 questions can miss, so 4 more must be fixed.

## Reproducing

The comparison scripts were one-off. To repeat a model comparison, change
`DEFAULT_MODEL` or `DEFAULT_RERANKER` in `engine.py` and run `just
search-eval`. Embeddings are stored per model, so switching back costs nothing.
Models download once into `.cache/fastembed/` (gitignored).
