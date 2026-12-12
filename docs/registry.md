# Registry: jurisdictions, adoptions, hazards and zoning

`registry/` answers "which codes apply here, on this date". Everything is offline once the datasets are downloaded.

```bash
just registry-load                   # Census towns, population, ZIPs + curated records
just resolve "15 Jenkins Rd, Bedford, NH 03110"
just resolve --date 2025-03-01 "1 Main St, Bedford, NH"   # permit date picks the edition
just resolve --lat 44.2601 --lon -72.5754                 # point in polygon
just states                          # each state's precedence model, citation and verification
```

- **Towns:** all 1,603 New England county subdivisions from Census TIGER 2025 (towns, cities, Maine plantations, reservations, unorganized territories), with 2025 population estimates. Downloads are stored in the content store with their URL and licence.
- **Address lookup:** offline. The town comes from the address text; a ZIP breaks ties and places village names (Dorchester → Boston) using the Census ZCTA–town file. No street-level geocoding.
- **Records:** `registry/data/records.toml` holds each state's precedence model and the code adoptions, each citing a source with a verification level (`primary`, `primary-snippet`, `secondary`, `unverified`). Removing an adoption expires it; nothing is deleted.
- **Resolution:** chain (state, town), the state's precedence model, and the codes in force on the date, with each one's status: `applies`, `applies-limited` (scope such as public buildings only) or `not-required` (Maine towns of 4,000 or fewer).

## Precedence models

Precedence is data on the state record, not code. The assignments below were checked against state statutes (2026-12-10); each record, its citation and how it was verified are in `registry/data/records.toml`.

| Model | Meaning | Expected states |
| --- | --- | --- |
| Uniform | State code applies as written; towns cannot amend technical provisions | Massachusetts (stricter local rules only if the state board adopts them, M.G.L. c.143 §98), Connecticut (statute text not yet read), Rhode Island |
| Floor | State code is the minimum; towns may add to it | New Hampshire: local amendments are administrative only and must be confirmed by the Building Code Review Board (RSA 155-A:3) |
| Threshold | State code is mandatory only above a town population threshold | Maine: enforced in towns of more than 4,000 residents (10 M.R.S. §9724) |
| Partial | No general code for some building classes, such as owner-occupied single-family homes | Vermont: state code covers public buildings; homes get only the RBES energy code |

Massachusetts also has opt-in energy codes that a town adopts as a whole, which the model treats as a selectable overlay.

## Adoption records

**Records window.** `registry/data/records.toml` holds every statewide building, residential and energy adoption in force at any time from 2024-01-01 (researched 2026-12-10, each with its source and verification level), so `no-adoption-record` does not occur for permit dates from then on; `just coverage --date 2024-01-01` checks it. Two rules follow the law:

- **Transition periods.** Where the law lets applicants choose the previous edition for a while (New Hampshire: 6 months, RSA 155-A:2 I; Massachusetts: 9th or 10th edition through 2025-06-30), the older edition's `in_force_end` is the end of that period. The snapshot uses the newer edition and names the older one in a caveat. If the newer edition's text is not ingested, the older one stands in, still with a caveat. A reinstated older edition (Vermont's 2020 energy standards) is an option, never the newer one.
- **Scope.** Vermont has two statewide energy standards, residential (RBES) and commercial (CBES); `scope` on an adoption says which buildings it covers. `just coverage --code energy` reports energy twice, as `energy:residential` and `energy:commercial`.

Open items from the research (blocked sites and conflicts) are in each record's notes; the pages to check by hand are listed under [Pages to fetch by hand](#pages-to-fetch-by-hand).

## Hazards

Loaded for Bedford, Boston and Montpelier:

```bash
just hazards-load                                    # FEMA flood maps for the towns in registry/data/hazards.toml, and the design values
just hazards "Bedford, NH"                           # design values and the flood zones mapped in the town
just hazards "Bedford, NH" --lat 42.9388 --lon -71.45897   # flood zone and FIRM panel at a point
```

- **Design values** (`registry/data/hazards.toml`): ground snow load, wind speed, seismic design category, IECC climate zone, frost depth, winter design temperature, weathering, termite, ice barrier and the FIRM effective date, each with the code or standard it is for, a source and a verification level. Values that were not found are listed as gaps, not guessed: Montpelier's wind speed, weathering, termite and ice barrier (Vermont has no state residential code to set them), Boston's winter design temperature (the state table points to ACCA Manual J) and Bedford's ice barrier. Montpelier's frost depth (60 in) is the state code's statewide minimum, its winter design temperature (-11 °F) the residential energy code's statewide value, and its seismic design category (B) the USGS ASCE 7-22 value, because no authority sets one. Bedford's 90 mph wind speed is the ordinance's legacy basic speed, not a 2021 ultimate speed.
- **Flood zones**: FEMA's National Flood Hazard Layer, downloaded once per town into `downloads/_datasets/fema/` (public domain, recorded in the content store) and clipped to the town. Address lookup stops at the town, so a flood zone needs a point: with `--lat/--lon` (or `lat`/`lon` on the MCP `resolve_address` tool) you get the zone, SFHA flag and FIRM panel there; without one you get the zones mapped in the town and the share of its area in the Special Flood Hazard Area. A Letter of Map Change can override the map; confirm at msc.fema.gov.
- Other towns get an explicit "not loaded" and no values.

## Zoning maps

Loaded on demand per town; loaded for Bedford, Boston and Montpelier. The ordinance text is in `docs/corpus.md`.

```bash
just zoning-load                                         # town zoning maps in registry/data/zoning.toml
just zoning "Bedford, NH" --lat 42.9465 --lon -71.5155   # → RA - Residential Agricultural, Historic District overlay
just zoning "Boston, MA" --lat 42.3497 --lon -71.0786    # → Boston Proper: B-6-90b, Groundwater Conservation Overlay
just zoning "Montpelier, VT" --lat 44.2623 --lon -72.5809  # → Urban Center 1
```

- **District maps**, each the town's own public GIS layer (`registry/data/zoning.toml`):
  - Bedford: zoning districts ("Updated 2023") and the 2025-2026 Historic District overlay. The town's 2026 colour zoning map may show later rezonings.
  - Boston: Boston Planning's zoning subdistricts (1,639, each with its Zoning Code article) and four overlays: Coastal Flood Resilience, Groundwater Conservation, Neighborhood Design and Institutional Master Plan. Recent rezonings published as separate layers (Neighborhood Housing Zoning, the Allston-Brighton plan) are not loaded.
  - Montpelier: the city's zoning districts layer (last edited 2025-10-02), read from its `District16` field, whose names are the 14 base districts of the current regulations (UC 1 … MUN). The layer's `LABEL` field holds a grouping the regulations do not use.

  With a point you get the district and overlays there; without one, the districts in the town by share of area. The MCP `resolve_address` tool returns the same under `zoning`.
- Zoning is not part of the statewide coverage sweep: a town without a recorded ordinance reports `no-adoption-record`, never "no code applies".

## Pages to fetch by hand

Some state pages refuse automated reads (HTTP 403 or TLS errors), and the project does not work around them. Fetching these by hand lets the records be checked or upgraded. After checking a page, update the record's `verification` and `notes` in `registry/data/records.toml` and run `just registry-records`. Listed 2026-12-10.

### Registry pages that blocked automated reads

**New Hampshire**
- https://www.firemarshal.dos.nh.gov/historical-adoption-dates-nh-state-building-code — best single check of the 2018, 2021 and 2024 start dates and the concurrency rule
- https://firemarshal.dos.nh.gov/laws-rules-regulatory/fire-building-codes
- https://www.firemarshal.dos.nh.gov/laws-rules-regulatory/state-building-code
- https://www.nh.gov/safety/boardsandcommissions/bldgcode/index.html
- https://ecode360.com/BE2952 — Bedford's current codified Town Code ch. 92; the PDF read is dated 2013

**Massachusetts**
- https://www.mass.gov/handbook/ninth-edition-of-the-ma-state-building-code-780 — 9th edition start (2017-10-20) and 2015 bases
- https://www.mass.gov/handbook/tenth-edition-of-the-ma-state-building-code-780
- https://www.mass.gov/info-details/massachusetts-building-energy-codes
- https://www.mass.gov/info-details/2025-massachusetts-building-energy-codes
- https://www.mass.gov/doc/10th-edition-780-cmr-preamble/download
- https://www.mass.gov/doc/2018-eicc-update/download — IECC 2018 start (2020-02-07, only a secondary source so far)
- https://www.mass.gov/doc/225-cmr-23-massachusetts-stretch-code-and-specialized-code-for-commercial-multi-family-and-all-other-construction-2025-amendments-to-iecc2021-and-ashrae-standards-901-2019/download
- https://www.mass.gov/info-details/massachusetts-building-energy-code-adoption-by-municipality — Boston's Stretch (2011-07-01) and Specialized (2024-01-01) start dates

**Maine** (every maine.gov page refused automated reads)
- https://www.maine.gov/dps/fmo/building-codes
- https://www.maine.gov/dps/fmo/building-codes/mubec-rules
- https://www.maine.gov/dps/fmo/sites/maine.gov.dps.fmo/files/inline-files/Maine%20Building%20Codes%20FAQ.pdf
- https://www.maine.gov/dps/fmo/sites/maine.gov.dps.fmo/files/inline-files/CodesPR043025.pdf
- https://www.maine.gov/dps/fmo/sites/maine.gov.dps.fmo/files/inline-files/MUBEC%20Standards%20and%20Amendments.pdf
- https://www.maine.gov/dps/fmo/sites/maine.gov.dps.fmo/files/inline-files/642c006%20IECC.docx — settles the 2015 IECC start (2021-07-01 or 2018-01-23)
- https://www.maine.gov/sos/sites/maine.gov.sos/files/inline-files/642c001.docx — MUBEC chapter 1 scope: unorganized territory and plantations
- https://www.maine.gov/future/sites/maine.gov.dps.fmo/files/inline-files/laws/documents/MUBEC_Ch_4.pdf
- https://www.maine.gov/energy/initiatives/energy-efficiency/building-codes

**Vermont**
- https://firesafety.vermont.gov/buildingcode
- https://firesafety.vermont.gov/sites/firesafety/files/Rules/2025%20Vermont%20Fire%20&%20Building%20Safety%20Code.pdf — the state copy of the 2025 code (read only in a town-hosted copy)
- https://publicservice.vermont.gov/efficiency/building-energy-standards/residential-building-energy-standards
- https://publicservice.vermont.gov/content/building-energy-standards
- https://publicservice.vermont.gov/efficiency/building-energy-standards/building-energy-standards-update
- https://publicservice.vermont.gov/document/041026-dps-adopted-rule-filing-vermont-rbes-amendments — the 2026 rule reinstating the 2020 RBES
- https://publicservice.vermont.gov/sites/dps/files/documents/State_Building_And_Energy_Codes.pdf
- https://publicservice.vermont.gov/sites/dps/files/documents/06.21.23%20-%2022P28%20-%20PSD%20Adopted%20Rule%20Filing%20-%20Residential%20Building%20Energy%20Standards.pdf
- https://publicservice.vermont.gov/sites/dps/files/documents/07.11.23%20-%2022P29%20-%20PSD%20Adopted%20Rule%20Filing%20-%20Commercial%20Building%20Energy%20Standards.pdf
- https://secure.vermont.gov/SOS/rules/display.php?r=1042 — readable, but shows no dates for Rule 25P048 (2020 CBES reinstated); its effective date is needed

**Connecticut**
- https://www.cga.ct.gov/current/pub/chap_541.htm — C.G.S. §§ 29-252 to 29-254, not read (TLS error)
- The 2026 Connecticut State Building Code (2024 I-codes) has no effective date yet; the state's contact is das.codesstandards@ct.gov

### Hazard design values (blocked)

- https://www.mass.gov/doc/10th-edition-chapter-16-structural-design/download — 780 CMR Table 1604.11, Boston row: confirms 40 psf snow, 110/120/128/133 mph wind, Ss 0.27, S1 0.065
- https://www.mass.gov/doc/10th-edition-residential-chapter-3-building-planning/download — 780 CMR 51 Table R301.2(1): frost depth, termite, ice barrier, winter design temperature, weathering
- https://regulations.justia.com/states/massachusetts/780-cmr/chapter-chapter-51/chapter-3/section-r301/subsection-301-1
- https://regulations.justia.com/states/massachusetts/780-cmr/chapter-16/section-1604/subsection-1604-11
- https://ecode360.com/36202312 — live Bedford Code ch. 92: check § 92-9's design values are unchanged since the 2013 PDF
- https://apps.dtic.mil/sti/pdfs/ADA399953.pdf — CRREL TR-02-6, Ground Snow Loads for New Hampshire, Table 1: Bedford's row (NH's amendments point to it for case-study towns)
- https://mm.nh.gov/files/uploads/fmo/remote-docs/state-bldg-code-amendments-summary-2015.pdf
- https://firesafety.vermont.gov/buildingcode — the 2025 code's ground snow load annex, to confirm Montpelier's 50 psf (read by eye from a 2012-era map)

### Readable, but not read in full yet

- Rhode Island: the earlier (2022) versions of RISBC-1 and RISBC-2, from the inactive-version links on https://rules.sos.ri.gov/Regulations/part/510-00-00-1 and https://rules.sos.ri.gov/Regulations/part/510-00-00-2 — confirms the 2018 IBC and IRC bases
- Massachusetts: the 780 CMR 13.00 text (commercial energy), from the Secretary of State regulations, where 780 CMR 1.00 and 51.00 were read
- Maine: 30-A M.R.S. § 2001, whether "municipality" includes plantations
