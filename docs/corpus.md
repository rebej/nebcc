# Corpus: documents, versioned sections, amendments and snapshots

`corpus/` turns the documents you downloaded into versioned sections in Postgres, applies state and town amendments as patches, and builds one snapshot per jurisdiction, code type and date.

## Downloads

Every document the project reads is listed in `sources/documents/`, one TOML file per scope (`icc`, `ct`, `ma`, `me`, `nh`, `ri`, `vt`); the schema is at the top of `icc.toml`. Each entry gives the publisher's page, the direct URL of each file where there is a stable one, how to get it, the folder it goes in and what uses it. Nothing else needs to list them, so add a new document there and nowhere else.

| `get` | Meaning | What to do |
| --- | --- | --- |
| `direct` | The publisher serves the file to plain downloads | `just fetch` (or `just fetch <ID>`) |
| `manual` | The publisher blocks automated downloads; the project does not work around that | Download from the page, then `just sources --adopt ~/Downloads`: files are matched by the publisher's file name and moved into place |
| `purchase` | ICC codes, under ICC's terms | Save your copy in `downloads/icc/` |

`just sources` lists every source with its page, folder, status and files, plus the datasets the loaders download (census, FEMA, zoning maps). `--missing` shows only what is still needed and `--state ma` one scope. It records each file's SHA-256 the first time it is seen in `data/sources.lock` (local) and reports a file that later changes.

Files go in `downloads/` (never committed; see `docs/licensing.md`), under one rule: `downloads/<state>/state/<source>/` for state documents, `downloads/<state>/<town>/<source>/` for town documents and `downloads/icc/` for model codes, with short file names chosen in the manifest:

```
downloads/
  icc/                      2021_International_Building_Code.pdf, 2021_International_Residential_Code.pdf
  ct/state/csbc-2022/       code.pdf, errata-1.pdf, errata-2.pdf
  ma/boston/zoning-code/    zoning-code.docx
  ma/state/780cmr-1/        780001.pdf
  ma/state/780cmr-51/       780051.pdf
  ma/state/780cmr-ibc/      ch02-definitions.pdf … ch35-referenced-standards.pdf
  me/state/mubec/           ch3-ibc.pdf, ch5-irc.pdf, standards-list.pdf
  nh/state/amend-2021/      summary.pdf
  nh/bedford/zoning-ch275/  ordinance.pdf, table-1.pdf … table-6.pdf
  ri/state/sbc/             sbc-1.pdf, sbc-2.pdf
  vt/montpelier/udr-2025/   udr.pdf
  _datasets/                census/, fema/, zoning-maps/ (filled by `just registry-load`, `hazards-load`, `zoning-load`)
```

Energy codes (IECC 2015, 2018, 2021 and 2024, Vermont RBES and CBES, the Massachusetts Stretch and Specialized codes) are recorded but their text is out of scope (decided 2026-12-11), so they have no source entry and every town reports `text-unavailable` for them; `just coverage` leaves them out unless asked with `--code energy`. The editions before the current ones are recorded but have no source entry yet.

## Storage and versioning

- **Database:** one container with PostGIS and pgvector. `database/migrations/` holds the data model: jurisdictions, documents, versioned sections with full-text index, adoptions, amendment ops, snapshots, controls with sources and exceptions, hazard values, zoning districts, source files. Every version has in-force dates and ingested/expired timestamps; at most one live version of a section number per document.
- **Migrations:** numbered SQL files, each applied once in a transaction and recorded with its checksum; editing an applied migration is refused.
- **Content store:** files saved under their SHA-256 (`data/store/sha256/ab/abcd...`), written atomically, read-only, and re-verified on every read.
- **Hashing:** section digests over normalized text; Merkle roots with leaf/node domain separation.
- **Versioned sections:** re-ingesting a document keeps unchanged sections, expires changed or removed ones (never deletes them) and lists what changed. Each document's hash is the Merkle root of its live sections.
- **Amendments:** ordered `add`, `replace`, `append`, `substitute` and `delete` operations per adoption. They carry the amending body's own text and locate edits in model-code sections by short phrases plus the hash of the text they were written against (see `docs/licensing.md`). Anything that does not apply cleanly is reported as a warning.
- **Snapshots:** base document, then state, then town amendments, for one jurisdiction, code type and date. The snapshot hash is the Merkle root of (section number, section hash) in section order, so a clean rebuild gives the same root and is reused. Maine towns under the threshold and Vermont homes get "no code applies". When there is no snapshot for another reason, the builder says so instead: no adoption is recorded for the date, or the adopted code's text is not ingested (see `just coverage` in the README).
- **New Hampshire amendments:** generated from the state's courtesy summary, which you download (`just sources --state nh` shows where and where it goes). The summary marks deletions with strikethrough and insertions with underline; `corpus/pdf_markup.py` reads those marks and `corpus/amend/readers/nh_summary.py` applies each marked change to the matching base section, including renumbered, struck and replaced-chapter sections. Amendments approved in 2025 apply only from 2025-07-01. Anything that cannot be placed exactly is listed as a warning on every snapshot that uses the set.
- **Bedford (2025 permit date):** 2021 IRC + NH amendments (36 sections changed or added; chapters 11, 24 and 34–43 replaced by references to the state energy, fire and electrical codes) + Bedford § 92-9 (design values in Table R301.2, stair lighting in R303.7, 5/8" Type X in Table R302.6). 2021 IBC + NH amendments + Bedford's three additions.

## State amendments

Loaded for New Hampshire (generated from the Board's summary), Massachusetts, Rhode Island, Connecticut and Maine; Vermont has no amendment set, so where its snapshots use an ICC code it is the unamended text, with a caveat saying so.

- **Massachusetts** (10th edition, 780 CMR): read by `corpus/amend/readers/ma_780cmr.py` from the Secretary of the Commonwealth's PDFs (listed in `sources/documents/ma.toml`), then `just amendments-load`. 780 CMR states each change in prose ("Revise and replace section R311.2 … as follows:", "Add section R314.8 …", "by deleting "Section P2904" and replacing with "NFPA 13D"", "Delete subsections … through …"); the shared rules in `corpus/amend/rules.py` turn these into operations (see "Amendment generators" below). Like the NH set, the text is built from your local copy and never committed.
  - **Residential (780 CMR 51.00):** 559 operations: Chapter 1 replaced by Massachusetts' administration chapter, revised definitions, the town-by-town snow and wind Table R301.2(2), stairs (8¼" risers), smoke, heat and CO alarms, flood-resistant construction and coastal dunes, Appendix J, and the appendices Massachusetts does not adopt (AA–AD, AG, AL–AN, AP, AR, AV) removed.
  - **Not applied, listed as snapshot caveats (18):** edits to a numbered item or exception that cannot be located automatically (e.g. "Delete Exception #2 in R314.6"), notes to figures, two quoted phrases that are not in the 2021 IRC text, and Chapter R11 (energy, answered by the energy code type). Fuel gas, plumbing and electrical stay as the IRC has them: 780 CMR points to 248 CMR and 527 CMR 12.00 but keeps the IRC provisions where they do not conflict.
  - **Building (780 CMR, IBC):** 632 operations. Chapter 1 (Scope and Administration, "Unique to Massachusetts") from the Secretary of the Commonwealth's PDF, and chapters 2–33 and 35 from mass.gov's chapter copies (`MA-780CMR-IBC`, `just fetch`), which the Commonwealth marks unofficial; a caveat says so. Among them: the town-by-town snow, wind and seismic Table 1604.11 and the sections that point to it, sprinkler thresholds (903.2), parking garages, laboratory suites, foundations and piles (Chapter 18), and references changed from the International Fire, Plumbing and Mechanical Codes to 527 CMR, 248 CMR and the like ("Change International Fire Code to 527 CMR 1.00").
  - **Not applied, listed as snapshot caveats (38):** edits to a numbered item, exception or list entry; text inserted "after the first sentence of the second paragraph"; ASCE 7 and TMS 402 amendments (not in the corpus); Chapter 13 (energy, answered by the energy code type); and Chapter 34, which amends the International Existing Building Code, not the IBC.

- **Rhode Island** (510-RICR-00-00-1 and -2, SBC-1 and SBC-2, effective 2025-12-01): read by `corpus/amend/readers/ri_sbc.py`. The regulation goes chapter by chapter and words each change in a few fixed ways ("Delete IBC section 906 in its entirety … and substitute the following:", "… without substitution", "Chapter 27 is deleted"); the reader rewrites these into the shared rules' wording and handles the chapter, appendix and table statements itself.
  - **Building (SBC-1):** 454 operations: administration (101, 103–116), sections 906, 907 and 915 replaced by references to the state Fire Safety Code, frost protection (1809.5), Chapters 27–29 (electrical, mechanical, plumbing) deleted, appendices other than C, E, F, G, H and I removed, and the state's town-by-town snow, wind and frost table in place of Table 1608.2. One item is skipped on purpose (a general statement before the referenced standards).
  - **Residential (SBC-2):** 1,199 operations, most of them deletions: Chapter 11 (energy) and Chapters 34–43 (electrical), R313 (sprinklers) and R315 (CO alarms) deleted, appendices other than AE, AH, AK, AM, AO, AQ, AR, AS and AW removed. Also egress, stairs, flood, re-siding, plumbing and frost-closure changes, and the climatic criteria and town table in Table R301.2. One partial edit (an exception) is listed as not applied.
- **Connecticut** (2022 Connecticut State Building Code, which already includes Errata #1, then Errata #2 dated 2026-11-06): read by `corpus/amend/readers/ct_sbc.py`. The code marks every change "(Add)", "(Amd)" or "(Del)" and prints the whole new text, so this reader needs none of the prose rules. The errata are read as corrections to the amended text ("Reference to Section 1030 should be Section 1031", "should now read: …").
  - **Building:** 400 operations, including Appendix P (the municipality-specific wind, snow and seismic values that 1608.2 points to), stored under the key "Appendix P" because it has no section numbers. All 7 Errata #2 corrections are applied.
  - **Residential:** 863 operations, including the electrical chapters replaced and the Connecticut Table R301.2; 2 footnote edits are listed as not applied. All 3 Errata #2 corrections are applied.
  - Changes to the Referenced Standards chapters are rows of a standards list, not sections, and are not applied.
- **Maine** (16-642 CMR Chapters 3 and 5, MUBEC, as amended 2025-03-04): read by `corpus/amend/readers/me_mubec.py`. Each numbered revision names a section and quotes the words to delete and insert. "Generally all sections" changes the phrase wherever it occurs (for example "International Fire Code" becomes the state fire codes).
  - **Building:** 232 operations. 3 changes are listed as not applied: quoted phrases that the 2021 text does not contain.
  - **Residential:** 61 operations. 5 changes are listed as not applied: two quoted phrases not in the 2021 text, a statement of what a reference means, and two edits to parts of R101.2 and R105.2 that quote no words.

**Amendment code** (`corpus/amend/`): `ops.py` is the operation format and how operations apply to base sections (no database), `markup.py` applies a strikethrough/underline marked-up section, `store.py` reads stored operations for snapshot building, `load.py` loads set files, and `view.py` with `render.py` replays a snapshot layer by layer for `just amendments-view` (checked against the snapshot's Merkle root). The rest are the generators.

**Amendment generators.** A generated set file names a `generator`; each is a reader plus an interpreter:

- **Readers** (`corpus/amend/readers/<format>.py`) know one publisher's document: running headers, layout, where each region starts. They produce items: an instruction, the new text after it, its page and region. A new state is a new reader.
- **Rules** (`corpus/amend/rules.py`): the shared interpreter for prose instructions. Each rule has a name and handles one kind of instruction (`replace-sections`, `substitute-quoted`, `change-text`, `words`, `delete-sections`, `append-text`, ...); a reader passes `DEFAULT_RULES` or a copy with rules added or removed. New Hampshire's summary and Connecticut's code mark their changes instead, and Maine's revisions quote every phrase, so those readers have their own small interpreters.
- **Overrides** in the set file handle one-off items: `[[override]]` with `match` (a phrase of the instruction, optionally `page`) and `skip = "reason"`, `target = "R302.2.2"` or `rule = "replace-sections"`. NH overrides use the amendment `id`. A phrasing seen three or more times becomes a rule; anything rarer, an override.
- **Trace and expected summaries.** Every item is recorded with the rule that handled it, or why it was not applied: `just amendments-report MA-780CMR10-IRC` (add `--outcome skipped` for the gaps). `tests/expected/amendments/<set>.json` holds a summary of each set (source SHA-256, rule per item, operation targets and text hashes, no text); the tests regenerate each set whose source is downloaded and compare. After a reviewed change, `just amendments-expect --update` rewrites them.

## Town ordinances (zoning text)

- **Ordinance text, Boston**: the Boston Zoning Code is published only on Municode, which has no whole-code download. Its "Download (Docx)" panel takes a set of articles and returns one Word file: `ma/boston/zoning-code/zoning-code.docx` holds the citywide Articles 1-3, 8, 13-24, 25A and 32 (Update 47, 2026-10-08, through Text Amendment No. 503). The neighborhood district articles are not downloaded. The `municode-docx` reader (`corpus/municode_docx.py`) reads Municode's paragraph styles: one section per "Section N-N.", one per Article 2 defined term (`2-1:TERM`), one per Article 8 use item ("8 Use Item 1A", with the district letters and A/C/F status), and one per named table ("8 Table A", "13 Table B") holding its key and notes. A long table also gets one section per row ("13 Table B R-.5", "8 Table A Cemetery"), so a question about one district or use finds its row. Amendment history notes are dropped.

  ```bash
  just registry-records                       # the MA-BOSTON-ZONING document and adoption
  just corpus-ingest MA-BOSTON-ZONING         # 621 sections: 105 sections, 284 defined terms, 105 use items, 127 table rows
  just snapshot "Boston, MA" --code zoning
  just ask --at "Boston, MA" --code zoning "minimum lot size in an R-.5 district"
  ```
- **Ordinance text, Montpelier**: the Unified Development Regulations as amended through 2025-07-09, from the city's site (`just fetch VT-MONTPELIER-ZONING`):

  ```bash
  just registry-records                       # the VT-MONTPELIER-ZONING document and adoption
  just corpus-ingest VT-MONTPELIER-ZONING     # 841 sections: 625 subsections, 28 figures that are tables, 188 defined terms
  just snapshot "Montpelier, VT" --code zoning
  just ask --at "Montpelier, VT" --code zoning "maximum building height in Urban Center 1"
  ```

  The reader (`corpus/udr_sections.py`) splits at "Section NNNN." and "NNNN.A" headings, drops the explanatory boxes marked with an "i" (not part of the rule), and makes each figure that is a table its own section ("Figure 2-05", the district dimensional standards; "Figure 2-15", the use table, read by column position because its grid confuses the table finder). Chapter 510's defined terms are one section each ("5101:BASEMENT"). Illustrations that are only drawings are not read.
- **Ordinance text, Bedford**: Town Code ch. 275, published only on eCode360, which refuses automated downloads. Download it yourself (the page is in `sources/documents/nh.toml`; `get = "manual"`), then:

  ```bash
  just registry-records                     # the NH-BEDFORD-ZONING document and adoption
  just corpus-ingest NH-BEDFORD-ZONING      # ch. 275 out of the eCode360 PDF: 106 sections + 97 defined terms, and Tables 1-6
  just snapshot "Bedford, NH" --code zoning
  just ask --at "Bedford, NH" --code zoning "home occupation rules"
  ```

  It is a town-only `zoning` code: the ordinance is the base text, with no state layer. `resolve_address` returns its snapshot under `zoning.ordinance`, so `search_code`, `get_section` and controls work on it. The text is as amended through 2026-03-10 (the last ch. 275 entries in the disposition list). **Tables:** eCode360 publishes Tables 1-6 (dimensional regulations, uses, performance standards, landscaping, signs) as separate attachments (`tables` in the manifest, downloaded with `just fetch`). Each becomes one section, "Table 1" to "Table 6" (`corpus/ecode_tables.py`): a line per row led by its first column, every column named in full, superscript note numbers written "(note 5)", and the notes at the end. The figures are not loaded.
