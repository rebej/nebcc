# Database

NEBCC keeps everything in one Postgres 16 database with PostGIS and pgvector. The schema is `database/migrations/0001_schema.sql`, plus any later migrations in that folder, applied in order by `just db-up`.

The diagrams show each table with its keys and the columns that join it to other tables. A solid line is a foreign key that Postgres enforces. A dotted line is a join by content hash that the code makes but Postgres does not enforce, because the hash can live in more than one table.

## Code text, snapshots, controls and search

```mermaid
erDiagram
    source_file {
        sha256_hex digest PK
        text filename
        text origin_url
    }
    jurisdiction {
        text id PK "NH, NH-BEDFORD"
        text parent_id FK
        char state
        text type
        text precedence_model
        jsonb precedence_params
    }
    document {
        text id PK "IRC-2021"
        text code_type
        text edition
        sha256_hex source_file_digest FK
    }
    section {
        bigserial id PK
        text document_id FK
        text number "UK with document_id, sha256"
        sha256_hex sha256
        text text
        timestamptz expired_at "one live row per number"
    }
    section_text {
        sha256_hex sha256 PK
        text text "amended text only"
    }
    adoption {
        bigserial id PK
        text record_key UK
        text jurisdiction_id FK
        text document_id FK
        date in_force_start
        date in_force_end
        text scope
        timestamptz expired_at
    }
    amendment_set {
        bigint adoption_id PK, FK
        sha256_hex source_digest FK
        jsonb source_files
        jsonb caveats
    }
    amendment_op {
        bigserial id PK
        bigint adoption_id FK "one live row per ord"
        int ord
        text operation
        text target_number
        sha256_hex target_sha256
        date in_force_start
        timestamptz expired_at
    }
    snapshot {
        bigserial id PK
        text jurisdiction_id FK
        text document_id FK
        int section_list_id FK
        text code_type
        date as_of
        sha256_hex merkle_root "UK with jurisdiction, code_type, as_of"
        jsonb warnings
        timestamptz layers_recorded_at
    }
    section_list {
        serial id PK
        sha256_hex digest UK "hash of the entries"
        int sections
    }
    section_list_entry {
        int list_id PK, FK
        text number PK
        sha256_hex section_sha256
        text origin "base, state, town"
    }
    snapshot_layer {
        bigint snapshot_id PK, FK
        int position PK
        bigint adoption_id FK
        text origin "state, town"
    }
    snapshot_op {
        bigint snapshot_id PK, FK
        bigint op_id PK, FK
        int position FK
    }
    control {
        bigserial id PK
        text statement
        jsonb applicability
        text evidence_quote
        text review_state
        text model_name
        text prompt_version
    }
    control_source {
        bigint control_id PK, FK
        text document_id PK, FK
        text section_number PK
        sha256_hex section_sha256
    }
    control_exception {
        bigserial id PK
        bigint control_id FK
        text document_id FK
        text section_number
        bigint target_control_id FK
    }
    extraction_run {
        bigserial id PK
        text document_id FK
        text section_number
        sha256_hex section_sha256 "UK with model_name, prompt_version"
        text model_name
        text prompt_version
    }
    search_chunk {
        bigserial id PK
        sha256_hex text_sha256 "UK with number, ord, label_version"
        text number
        int ord
        sha256_hex content_sha256
        int label_version
    }
    search_embedding {
        sha256_hex content_sha256 PK
        text model
        vector embedding
    }

    jurisdiction ||--o{ jurisdiction : "parent of"
    source_file ||--o{ document : "local copy of"
    document ||--o{ section : contains
    jurisdiction ||--o{ adoption : adopts
    document ||--o{ adoption : "adopted as"
    adoption ||--o| amendment_set : "described by"
    source_file ||--o{ amendment_set : "read from"
    adoption ||--o{ amendment_op : amends
    jurisdiction ||--o{ snapshot : "resolved to"
    document ||--o{ snapshot : "base of"
    section_list ||--|{ snapshot : "shared by"
    section_list ||--|{ section_list_entry : lists
    section }o..o{ section_list_entry : "sha256"
    section_text |o..o{ section_list_entry : "sha256"
    snapshot ||--o{ snapshot_layer : "built from"
    adoption ||--o{ snapshot_layer : "applied as"
    snapshot_layer ||--|{ snapshot_op : applies
    amendment_op ||--o{ snapshot_op : "used in"
    control ||--|{ control_source : "derived from"
    document ||--o{ control_source : cites
    section }o..o{ control_source : "number, sha256"
    control ||--o{ control_exception : "lifted by"
    control |o--o{ control_exception : "target of"
    document ||--o{ extraction_run : "run on"
    section }o..o{ extraction_run : "sha256"
    section }o..o{ search_chunk : "text_sha256"
    section_text |o..o{ search_chunk : "text_sha256"
    search_chunk }o..o| search_embedding : "content_sha256"
```

Text is stored once per content hash. A base section's text is in `section`, and the text of a section that an amendment changed or added is in `section_text`. Search chunks, their embeddings and extraction runs are keyed by text hash too, so a section that many snapshots share is chunked, embedded and extracted one time.

A snapshot points to a section list: its (section number, text hash, origin) entries, with a Merkle root over the numbers and hashes. Snapshots with the same entries share one list, which is identified by a hash of those entries. The view `snapshot_section` (snapshot id, number, section hash, origin) joins the two, and most queries read it.

Nothing that a snapshot was built from is deleted. Sections are expired when their text changes, and amendment operations are expired when a changed set is loaded. `snapshot_layer` and `snapshot_op` record the amendment sets and the exact operations that each snapshot applied, so `just amendments-view` can replay a stored snapshot by its pinned label and check the replay against its Merkle root. A snapshot stored before these records existed (`layers_recorded_at` is empty) can be replayed only from today's corpus.

## Places, hazards and zoning

```mermaid
erDiagram
    jurisdiction {
        text id PK
        text geoid UK "Census GEOID"
        text parent_id FK
        geometry geometry "town boundary"
        int population
    }
    zcta_town {
        char zcta PK "ZIP code area"
        text jurisdiction_id PK, FK
        bigint land_m2
    }
    flood_zone {
        serial id PK
        text jurisdiction_id FK
        text fld_zone
        boolean sfha
        sha256_hex source_digest FK
        geometry geometry
    }
    firm_panel {
        serial id PK
        text jurisdiction_id FK
        text firm_pan
        sha256_hex source_digest FK
        geometry geometry
    }
    hazard_value {
        text jurisdiction_id PK, FK
        text attribute PK
        text value
        text basis
        text verification
    }
    zoning_district {
        serial id PK
        text jurisdiction_id FK
        text district
        boolean overlay
        sha256_hex source_digest FK
        geometry geometry
    }
    source_file {
        sha256_hex digest PK
    }

    jurisdiction ||--o{ zcta_town : "overlaps ZIP"
    jurisdiction ||--o{ flood_zone : contains
    jurisdiction ||--o{ firm_panel : contains
    jurisdiction ||--o{ hazard_value : "design values"
    jurisdiction ||--o{ zoning_district : contains
    source_file ||--o{ flood_zone : "read from"
    source_file ||--o{ firm_panel : "read from"
    source_file ||--o{ zoning_district : "read from"
```

The town boundaries, flood zones, FIRM panels and zoning districts are MultiPolygons in WGS 84 (SRID 4326), each with a GiST index for point-in-polygon lookups.
