# Licensing of model code text

Decided 2026-12-10: how the base model code text is sourced and stored.

## Decision

The International Code Council (ICC) holds copyright in the base model codes (IBC, IRC) and has sued over republication. So:

1. **The project never contains ICC text.** No PDFs, no extracted text, and no index built from them is committed, packaged or served by the project.
2. **The project links to each source by URL.** `sources/documents/` lists every source document by title, edition, publisher, page and origin URL (`icc.toml` for the model codes). The user downloads the file themselves, under ICC's terms, and saves it to `downloads/icc/`.
3. **Ingest runs on the user's own copy.** `just corpus-ingest` parses the user's downloaded files into the local Postgres database on their machine. Search results can quote verbatim text because that text comes from the user's copy.
4. **Downloads and derived data stay local.** `downloads/`, `data/` and `*.pdf` are gitignored. Do not share the database or its dumps: they contain the full code text.

## What the project does hold

- Source manifest: URLs, editions, licence notes.
- Parsing and indexing code.
- Section numbers and SHA-256 digests where needed for controls and versioning. A digest identifies a section version without reproducing its text.

## Amendments

Curated amendment files (`corpus/data/amendments/*.toml`) are committed, so they follow the same rule:

- They may quote the amending body's own text (state amendments, town ordinances), which is public.
- They locate edits inside model-code sections only by **short locator phrases** (a few words, e.g. from "There shall be a wall switch" to "six or more risers.") and by the SHA-256 of the section text they were written against. They never carry a model-code section's full wording.
- Effective sections that mix model-code text with an amendment are built locally in the database (`section_text`) from the user's own copy, and are not shared.
- **Generated sets.** Some amendment documents reprint whole ICC sections with the changes marked, e.g. New Hampshire's courtesy summary of amendments. Such a document is treated like an ICC download: it is listed in `sources/documents/` by URL, the user downloads it to `downloads/`, and the operations are generated from it locally (`corpus/amend/readers/nh_summary.py`) into the local database. The committed set file (`corpus/data/amendments/NH-SBC2021-*.toml`) holds only the adoption, the source id, overrides and caveats: no text. The expected summaries in `tests/expected/amendments/` hold section numbers, rule names and hashes of the generated text, never the text.

## Out of scope for this rule

State amendments and town ordinances are generally public records. Each is still checked against its host's terms of use before automated retrieval; sites that refuse automated downloads are fetched by hand (`get = "manual"` in `sources/documents/`).

## Caveats

- Purchased ICC PDFs carry a per-buyer watermark, so the file hash differs between users. The manifest therefore does not pin a file digest; `data/sources.lock` records each user's own digests locally, and section digests are computed after parsing.
- This decision was made for personal and internal local use. It is not legal advice, and any wider distribution needs its own review.
