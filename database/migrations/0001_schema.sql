-- NEBCC schema. docs/database.md has the relational diagram.
--
-- Versioned rows are never deleted: a superseded section, amendment operation or adoption gets expired_at.
-- Text is stored once per SHA-256 and shared by every document and snapshot that contains it.

-- Geo (town boundaries, flood zones, zoning) and embeddings (scoped search).
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS vector;

-- End sessions left idle inside a transaction: an open transaction holds locks on every table it read and
-- keeps vacuum from removing dead rows. Long work (model calls, embedding) runs between transactions, so ten
-- minutes is far above any pause that is expected. Applies to new connections.
DO $$
BEGIN
    EXECUTE format('ALTER DATABASE %I SET idle_in_transaction_session_timeout = %L', current_database(), '10min');
END $$;

CREATE DOMAIN sha256_hex AS text CHECK (VALUE ~ '^[0-9a-f]{64}$');

-- How a curated fact was checked:
--   primary          the primary source page was read
--   primary-snippet  only a search-engine excerpt of the primary page was seen (page blocked)
--   secondary        only a secondary source (news, trade group, city page) was found
--   unverified       recorded from the spec or memory; must not be relied on
CREATE DOMAIN verification_level AS text
    CHECK (VALUE IN ('primary', 'primary-snippet', 'secondary', 'unverified'));


-- ------------------------------------------------------------------ sources and places

-- A file in the content store, named by its SHA-256. For licensed model codes this row describes the user's
-- own local download (docs/licensing.md).
CREATE TABLE source_file (
    digest        sha256_hex PRIMARY KEY,
    filename      text NOT NULL,
    media_type    text,
    size_bytes    bigint NOT NULL CHECK (size_bytes >= 0),
    origin_url    text,
    licence_note  text,
    retrieved_at  timestamptz,
    stored_at     timestamptz NOT NULL DEFAULT now()
);

-- States and their county subdivisions (Census TIGER), with each state's precedence model and the
-- town-level facts that are not adoptions (who enforces locally, ordinances not read yet).
CREATE TABLE jurisdiction (
    id                       text PRIMARY KEY,              -- e.g. 'NH', 'NH-BEDFORD'
    name                     text NOT NULL,
    type                     text NOT NULL
                               CHECK (type IN ('state', 'town', 'city', 'plantation', 'reservation', 'unorganized')),
    parent_id                text REFERENCES jurisdiction (id),
    state                    char(2) NOT NULL CHECK (state IN ('CT', 'ME', 'MA', 'NH', 'RI', 'VT')),
    geometry                 geometry(MultiPolygon, 4326),
    geoid                    text UNIQUE,                   -- Census GEOID (state 2 digits, town 10)
    census_name              text,                          -- NAMELSAD, e.g. 'Bedford town'
    county_fips              char(3),
    population               int,
    population_year          int,
    precedence_model         text CHECK (precedence_model IN ('uniform', 'floor', 'threshold', 'partial')),
    precedence_params        jsonb NOT NULL DEFAULT '{}',   -- e.g. {"population_threshold": 4000}
    precedence_citation      text,                          -- e.g. 'RSA 155-A:3'
    precedence_source_url    text,
    precedence_quote         text,
    precedence_verification  verification_level,
    precedence_notes         text,
    local_notes              text,
    local_source_url         text,
    local_verification       verification_level,
    source_url               text,
    created_at               timestamptz NOT NULL DEFAULT now(),
    CHECK ((type = 'state') = (parent_id IS NULL)),
    CONSTRAINT jurisdiction_state_cited
        CHECK (type <> 'state' OR precedence_model IS NULL OR precedence_source_url IS NOT NULL),
    CONSTRAINT jurisdiction_precedence_verified
        CHECK (precedence_model IS NULL OR precedence_verification IS NOT NULL),
    CONSTRAINT jurisdiction_local_cited
        CHECK (local_notes IS NULL OR (local_source_url IS NOT NULL AND local_verification IS NOT NULL))
);
CREATE INDEX jurisdiction_geometry_idx ON jurisdiction USING gist (geometry);
CREATE INDEX jurisdiction_state_name_idx ON jurisdiction (state, lower(name));

-- Census 2020 ZCTA to county subdivision relationship: a ZIP may span towns.
CREATE TABLE zcta_town (
    zcta             char(5) NOT NULL,
    jurisdiction_id  text NOT NULL REFERENCES jurisdiction (id),
    land_m2          bigint NOT NULL,                     -- land area of the overlap
    PRIMARY KEY (zcta, jurisdiction_id)
);


-- ------------------------------------------------------------------ code text

CREATE TABLE document (
    id                  text PRIMARY KEY,             -- e.g. 'IRC-2021'
    publisher           text NOT NULL,
    title               text NOT NULL,
    edition             text NOT NULL,
    code_type           text NOT NULL,                -- building, residential, energy, zoning
    merkle_root         sha256_hex,
    source_file_digest  sha256_hex REFERENCES source_file (digest),
    ingested_at         timestamptz NOT NULL DEFAULT now(),
    expired_at          timestamptz
);

-- Base sections, versioned: a re-ingest expires changed sections and adds their new text.
CREATE TABLE section (
    id                bigserial PRIMARY KEY,
    document_id       text NOT NULL REFERENCES document (id),
    number            text NOT NULL,                  -- e.g. 'R507.9.1'
    parent_number     text,
    title             text,
    heading           text,                           -- chapter / part heading, for search labels (not hashed)
    text              text NOT NULL,
    sha256            sha256_hex NOT NULL,            -- over normalized text
    cross_references  text[] NOT NULL DEFAULT '{}',
    page_start        int,
    page_end          int,
    ingested_at       timestamptz NOT NULL DEFAULT now(),
    expired_at        timestamptz,
    tsv               tsvector GENERATED ALWAYS AS
                        (to_tsvector('english', coalesce(title, '') || ' ' || text)) STORED,
    UNIQUE (document_id, number, sha256)
);
-- At most one live version of a section number per document.
CREATE UNIQUE INDEX section_live_idx ON section (document_id, number) WHERE expired_at IS NULL;
CREATE INDEX section_sha256_idx ON section (sha256);
CREATE INDEX section_tsv_idx ON section USING gin (tsv);

-- Text of sections an amendment changed or added, addressed by SHA-256. Base sections keep their text in
-- `section`. Local only: substituted sections contain model-code text from the user's own copy.
CREATE TABLE section_text (
    sha256      sha256_hex PRIMARY KEY,
    title       text,
    text        text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);


-- ------------------------------------------------------------------ adoptions and amendments

-- Adoption records are curated in registry/data/*.toml under a stable key.
CREATE TABLE adoption (
    id               bigserial PRIMARY KEY,
    record_key       text UNIQUE,
    jurisdiction_id  text NOT NULL REFERENCES jurisdiction (id),
    document_id      text NOT NULL REFERENCES document (id),
    state_code_name  text,                                -- e.g. '780 CMR, 10th edition'
    -- Which buildings the adoption covers where a state has two codes of one type (Vermont's residential and
    -- commercial energy standards); NULL means all.
    scope            text CHECK (scope IN ('residential', 'commercial')),
    in_force_start   date NOT NULL,
    in_force_end     date,
    adopted_date     date,
    citation         text,
    source_url       text,
    applies_to       text,                                -- scope note, e.g. 'public buildings only'
    verification     verification_level NOT NULL DEFAULT 'unverified',
    notes            text,
    ingested_at      timestamptz NOT NULL DEFAULT now(),
    expired_at       timestamptz,
    CHECK (in_force_end IS NULL OR in_force_end > in_force_start),
    CONSTRAINT adoption_cited CHECK (source_url IS NOT NULL)
);
CREATE INDEX adoption_jurisdiction_idx ON adoption (jurisdiction_id, in_force_start);
CREATE INDEX adoption_document_idx ON adoption (document_id);

-- An amendment set: curated (generator NULL) or generated from source documents (e.g. the NH amendment
-- summary). source_digest is the first file read; source_files lists every one:
-- [{"digest": ..., "url": ..., "source": "MA-780CMR-IBC", "name": "ch16-structural-design.pdf"}].
CREATE TABLE amendment_set (
    adoption_id    bigint PRIMARY KEY REFERENCES adoption (id),
    generator      text,
    source_digest  sha256_hex REFERENCES source_file (digest),
    source_url     text,
    source_files   jsonb NOT NULL DEFAULT '[]'::jsonb,
    caveats        jsonb NOT NULL DEFAULT '[]'::jsonb,
    loaded_at      timestamptz NOT NULL DEFAULT now()
);

-- Operations never carry copyrighted model-code text. add / replace carry the amending body's own text;
-- append adds text to the end of a section; substitute rewrites the span from find_text to until_text (short
-- locator phrases) inside a section; delete removes a section. Loading a changed set expires the live
-- operations instead of deleting them, so the snapshots built from them can still be replayed.
CREATE TABLE amendment_op (
    id              bigserial PRIMARY KEY,
    adoption_id     bigint NOT NULL REFERENCES adoption (id),
    ord             int NOT NULL,
    operation       text NOT NULL CHECK (operation IN ('add', 'replace', 'append', 'substitute', 'delete')),
    target_number   text NOT NULL,
    new_title       text,
    new_text        text,
    find_text       text,
    until_text      text,
    occurrences     int CHECK (occurrences IS NULL OR occurrences > 0),  -- NULL = all
    target_sha256   sha256_hex,          -- base section text the op was written against
    source_ref      text,                -- e.g. 'Bedford Town Code § 92-9 A(4)(b)[3]'
    note            text,
    in_force_start  date,                -- later than the adoption's start: the op applies only from this date
    loaded_at       timestamptz NOT NULL DEFAULT now(),
    expired_at      timestamptz,
    CHECK ((operation = 'delete') = (new_text IS NULL)),
    CONSTRAINT amendment_op_substitute_find CHECK ((operation = 'substitute') = (find_text IS NOT NULL))
);
CREATE UNIQUE INDEX amendment_op_live_idx ON amendment_op (adoption_id, ord) WHERE expired_at IS NULL;


-- ------------------------------------------------------------------ snapshots

-- A list of effective sections, shared by every snapshot with the same entries. digest is the SHA-256 of one
-- line "number<TAB>section hash<TAB>origin<LF>" per section, in byte order of the number
-- (corpus.snapshot_builder.section_list_digest).
CREATE TABLE section_list (
    id          serial PRIMARY KEY,
    digest      sha256_hex NOT NULL UNIQUE,
    sections    int NOT NULL CHECK (sections >= 0),
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE section_list_entry (
    list_id         int NOT NULL REFERENCES section_list (id),
    number          text NOT NULL,
    section_sha256  sha256_hex NOT NULL,
    origin          text NOT NULL CHECK (origin IN ('base', 'state', 'town')),
    PRIMARY KEY (list_id, number)
);

-- The effective code for one jurisdiction, code type and date. merkle_root is over (section number, section
-- hash) leaves in section-number order; a rebuild from unchanged text reuses the row.
CREATE TABLE snapshot (
    id                  bigserial PRIMARY KEY,
    jurisdiction_id     text NOT NULL REFERENCES jurisdiction (id),
    code_type           text NOT NULL,
    as_of               date NOT NULL,
    document_id         text REFERENCES document (id),
    merkle_root         sha256_hex NOT NULL,
    section_list_id     int NOT NULL REFERENCES section_list (id),
    warnings            jsonb NOT NULL DEFAULT '[]',
    -- When the layers were recorded: a replay reads the base text as it was live then.
    layers_recorded_at  timestamptz,
    built_at            timestamptz NOT NULL DEFAULT now(),
    UNIQUE (jurisdiction_id, code_type, as_of, merkle_root)
);
CREATE INDEX snapshot_section_list_idx ON snapshot (section_list_id);

-- The amendment sets a snapshot applied, in order (its base document is snapshot.document_id).
CREATE TABLE snapshot_layer (
    snapshot_id  bigint NOT NULL REFERENCES snapshot (id),
    position     int NOT NULL,
    adoption_id  bigint NOT NULL REFERENCES adoption (id),
    origin       text NOT NULL CHECK (origin IN ('state', 'town')),
    PRIMARY KEY (snapshot_id, position)
);
CREATE INDEX snapshot_layer_adoption_idx ON snapshot_layer (adoption_id);

-- Every operation of each layer, including those not yet in force on the snapshot date.
CREATE TABLE snapshot_op (
    snapshot_id  bigint NOT NULL,
    position     int NOT NULL,
    op_id        bigint NOT NULL REFERENCES amendment_op (id),
    PRIMARY KEY (snapshot_id, op_id),
    FOREIGN KEY (snapshot_id, position) REFERENCES snapshot_layer (snapshot_id, position)
);
CREATE INDEX snapshot_op_op_idx ON snapshot_op (op_id);

-- Each snapshot's sections, one row per section: what most queries read.
CREATE VIEW snapshot_section AS
SELECT sn.id AS snapshot_id, e.number, e.section_sha256, e.origin
FROM snapshot sn
JOIN section_list_entry e ON e.list_id = sn.section_list_id;


-- ------------------------------------------------------------------ controls

CREATE TABLE control (
    id              bigserial PRIMARY KEY,
    statement       text NOT NULL,
    applicability   jsonb NOT NULL DEFAULT '{}',      -- predicates over occupancy, type, element, hazards
    evidence_quote  text NOT NULL,
    review_state    text NOT NULL DEFAULT 'proposed'
                      CHECK (review_state IN ('proposed', 'accepted', 'rejected')),
    reviewer        text,
    reviewed_at     timestamptz,
    review_note     text,
    model_name      text,                             -- set when proposed by extraction
    prompt_version  text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    CHECK ((review_state = 'proposed') = (reviewed_at IS NULL))
);

-- The section versions a control was derived from.
CREATE TABLE control_source (
    control_id      bigint NOT NULL REFERENCES control (id),
    document_id     text NOT NULL REFERENCES document (id),
    section_number  text NOT NULL,
    section_sha256  sha256_hex NOT NULL,
    PRIMARY KEY (control_id, document_id, section_number)
);
CREATE INDEX control_source_sha256_idx ON control_source (section_sha256);

-- Sections or controls that lift a control's requirement. Inline exceptions ("Exception: ...") point at
-- their own section and carry a verified quote; cross-referenced ones point at another section.
CREATE TABLE control_exception (
    id                 bigserial PRIMARY KEY,
    control_id         bigint NOT NULL REFERENCES control (id),
    document_id        text REFERENCES document (id),
    section_number     text,
    target_control_id  bigint REFERENCES control (id),
    quote              text,
    note               text,
    CHECK ((section_number IS NULL) <> (target_control_id IS NULL)),
    CHECK ((section_number IS NULL) = (document_id IS NULL))
);
CREATE INDEX control_exception_control_idx ON control_exception (control_id);

-- One row per section version, model and prompt version, so repeating a run does no new work. Rejected
-- proposals are kept with their reasons for prompt tuning.
CREATE TABLE extraction_run (
    id                  bigserial PRIMARY KEY,
    document_id         text NOT NULL REFERENCES document (id),
    section_number      text NOT NULL,
    section_sha256      sha256_hex NOT NULL,
    model_name          text NOT NULL,
    prompt_version      text NOT NULL,
    proposed            int NOT NULL,
    rejected            int NOT NULL,
    no_controls_reason  text,
    rejections          jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (section_sha256, model_name, prompt_version)
);


-- ------------------------------------------------------------------ search

-- Chunks and embeddings keyed by text hash, shared by every document and snapshot that contains the same
-- section text. Scoping is a join on (number, section hash) against snapshot_section or live sections.
-- Chunks carry the label version they were built with; search uses only the current one.
CREATE TABLE search_chunk (
    id              bigserial PRIMARY KEY,
    text_sha256     sha256_hex NOT NULL,       -- the section text (section.sha256 or section_text.sha256)
    number          text NOT NULL,             -- the section number it was indexed under
    ord             int NOT NULL,
    label_version   int NOT NULL DEFAULT 1,
    content         text NOT NULL,             -- label + piece of the text
    content_sha256  sha256_hex NOT NULL,
    tsv             tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    UNIQUE (text_sha256, number, ord, label_version)
);
CREATE INDEX search_chunk_scope_idx ON search_chunk (text_sha256, number);
CREATE INDEX search_chunk_tsv_idx ON search_chunk USING gin (tsv);
CREATE INDEX search_chunk_content_idx ON search_chunk (content_sha256);

CREATE TABLE search_embedding (
    content_sha256  sha256_hex PRIMARY KEY,
    model           text NOT NULL,
    embedding       vector NOT NULL
);


-- ------------------------------------------------------------------ hazards and zoning

-- Flood zones and FIRM panels come from FEMA's National Flood Hazard Layer, clipped to each loaded town.
CREATE TABLE flood_zone (
    id               serial PRIMARY KEY,
    jurisdiction_id  text NOT NULL REFERENCES jurisdiction (id),
    fld_zone         text NOT NULL,              -- A, AE, AO, VE, X, D, OPEN WATER, ...
    zone_subty       text,                       -- e.g. 0.2 PCT ANNUAL CHANCE FLOOD HAZARD, FLOODWAY
    sfha             boolean NOT NULL,           -- in the Special Flood Hazard Area (1% annual chance)
    static_bfe       double precision,           -- base flood elevation where FEMA gives one (-9999 dropped)
    dfirm_id         text,
    source_digest    sha256_hex REFERENCES source_file (digest),
    geometry         geometry(MultiPolygon, 4326) NOT NULL
);
CREATE INDEX flood_zone_geom_idx ON flood_zone USING gist (geometry);
CREATE INDEX flood_zone_town_idx ON flood_zone (jurisdiction_id);

CREATE TABLE firm_panel (
    id               serial PRIMARY KEY,
    jurisdiction_id  text NOT NULL REFERENCES jurisdiction (id),
    firm_pan         text NOT NULL,              -- e.g. 33011C0357D
    eff_date         date,
    panel_typ        text,
    source_digest    sha256_hex REFERENCES source_file (digest),
    geometry         geometry(MultiPolygon, 4326) NOT NULL
);
CREATE INDEX firm_panel_geom_idx ON firm_panel USING gist (geometry);

-- Design values (snow, wind, seismic, climate zone, ...) curated per town in registry/data/hazards.toml.
CREATE TABLE hazard_value (
    jurisdiction_id  text NOT NULL REFERENCES jurisdiction (id),
    attribute        text NOT NULL,              -- ground_snow_load, wind_speed, climate_zone, ...
    value            text NOT NULL,
    unit             text,
    basis            text NOT NULL,              -- the code or standard the value is for
    source_url       text NOT NULL,
    verification     verification_level NOT NULL,
    notes            text,
    PRIMARY KEY (jurisdiction_id, attribute)
);

-- Zoning districts from the town's own GIS (registry/data/zoning.toml); the ordinance text is a town
-- document in the corpus (code type zoning), adopted by the town with no state base.
CREATE TABLE zoning_district (
    id               serial PRIMARY KEY,
    jurisdiction_id  text NOT NULL REFERENCES jurisdiction (id),
    district         text NOT NULL,              -- the ordinance's code, e.g. RA, GR, PZ, HD
    label            text NOT NULL,              -- e.g. RA - Residential Agricultural
    overlay          boolean NOT NULL DEFAULT false,
    source_url       text NOT NULL,
    source_digest    sha256_hex REFERENCES source_file (digest),
    geometry         geometry(MultiPolygon, 4326) NOT NULL
);
CREATE INDEX zoning_district_geom_idx ON zoning_district USING gist (geometry);
CREATE INDEX zoning_district_town_idx ON zoning_district (jurisdiction_id);
