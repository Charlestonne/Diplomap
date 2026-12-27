# GDELT rules dossier (P2-02, C-06)

The four rules below (R1, R2, R4, R5) are implemented in `warehouse/staging/build_stg_gdelt_event.sql` (`stg_gdelt_raw` → `stg_gdelt_event`,
tested in `warehouse/tests/test_staging_gdelt.py` and `warehouse/tests/test_gdelt_regression.py`). R1–R4 were accepted
at C-06. R5 was added after an audit of what they let through (December 2026), and R3 was removed at the same time
(see R3 below). Each rule gives its options, the number that decided it, and its effect on volume.

The option tables of R1, R2 and R4 come from `gdelt_profiling.ipynb` (section in brackets), run on the spike week
(17–23 Dec 2024) loaded into `stg_gdelt_raw` with `warehouse/staging/load_gdelt_raw.py`. The funnel and the R5 numbers
come from the full GDELT exports of **10 Feb 2025** (96 files), run through the same loader and staging SQL; they are
not in the notebook yet. 10 Feb 2025 is the first day of Narendra Modi's visit to France, used as a known visitor–host
pair (FRA–IND). Visit windows are ±15 days around January–June 2025 visits (checks on `fact_visit` in `schema.sql`), so
the study period is 17/12/2024–15/07/2025.

## Funnel of the rules

Rules in the order the staging SQL applies them. On 10 Feb 2025 they take **118,328 raw events to 11,027 usable
state-pair events (9.3 %)**.

| Step | Rule | Events left | Kept from previous step |
| --- | --- | ---: | ---: |
| 0 | Raw day (10 Feb 2025) | 118,328 | |
| 1 | R1: two different state actors | 21,887 | 18.5 % |
| 2 | R2: event dated inside the study period | 21,654 | 98.9 % |
| 2 | R2: reported within 30 days of the event | 21,654 | 100 % |
| 3 | R5: no actor identified as non-state | 19,181 | 88.6 % |
| 4 | R4: one row per (day, pair, CAMEO code, article) | 11,027 | 57.5 % |

On the spike week as on 10 Feb 2025, the 30-day limit removes nothing once the period bound applies: every event
reported more than 30 days late is also dated before 17/12/2024. It matters for the full period, at the end of the last windows.

The last filter, keeping only visitor–host pairs of `fact_visit`, belongs to C-02 and P4 (`v_visit_event`), not to this dossier.

## R1 — Country of each actor

**Accepted: keep an event only when both `Actor1CountryCode` and `Actor2CountryCode` are real countries and differ.
No fallback on the actor's geography for now.**

| Option | Events | Effect | Source |
| --- | ---: | --- | --- |
| Both actor country codes present | 204,965 | 25.2 % of all events | [9] |
| … minus CAMEO region and city codes (`EUR`, `AFR`, `MEA`, `BAG`, `GZS`, `WSB`…) | 190,819 | −14,146 | [9] |
| … minus same country on both sides (domestic events) | **140,292** | −50,527 | [9] |
| Add actor-geo fallback (`ActorNGeo_CountryCode`, FIPS) | up to +224,360 | +160 %, precision unknown | [9] |

- **Region codes** are in `DB/CAMEO.country.txt` (its first 28 rows) but are not states; a visit is between two states.
- **International organisations** (type `IGO`, e.g. `UNO`) face a country in only 4,117 events (0.5 %) [2b]. Excluded: a visit
  pair is two states.
- **Geo fallback** would more than double the volume, but the actor's geography is the place named in the article, not the
  actor's nationality ("police in Lagos" is Nigerian, "the president in Paris" may not be French). It also needs the FIPS→CAMEO
  mapping of P3-07. Proposed check once P3-07 exists: hand-check 50 rescued events and adopt the fallback only if at least
  90 % are right.
- **Unresolved codes:** one GDELT code is missing from the CAMEO reference, `SSD` (South Sudan, 629 actor mentions) [2c].
  Sent to P3 in `unresolved_country_codes.csv`.

## R2 — Reference date and late events

**Accepted: the event date is `Day` (SQLDATE) and must fall inside 17/12/2024–15/07/2025. Drop events reported more than
30 days after they happened. Ask P1 to extend ingestion by 30 days, to 14/08/2025.**

| Max delay between event and report | State-pair events covered | Source |
| --- | ---: | --- |
| same day | 97.33 % | [9] |
| 7 days | 98.39 % | [9] |
| 15 days | 98.39 % | [9] |
| **30 days** | **99.25 %** | [9] |
| 1 year | 99.99 % | [9] |

- `Day` says when the event happened, which is what a before/after visit window measures. `DATEADDED` says when GDELT
  first saw it; the two agree for 97.8 % of all events [3].
- No event is reported before it happens (0 negative delays), so ingestion does not need to start earlier than 17/12/2024.
- At the end, an event of the last window (up to 15/07/2025) can be reported later. Ingesting up to 14/08/2025 captures
  99.25 % of them, against 98.39 % with no extension and the same 98.39 % with 15 days. **Request to P1 (P1-09).**
- Events reported more than 30 days later are 0.75 % of state pairs. The oldest are parsing errors, not news: rows dated
  2014 point to December 2024 articles (e.g. an Al Jazeera piece of 18/12/2024 on the fall of al-Assad dated 21/12/2014).
- Events dated outside 17/12/2024–15/07/2025 are filtered in staging rather than quarantined, since the extension makes
  them expected. The `fact_gdelt_event` contract still says quarantine: contract change to propose to P4.

## R3 — Removed

**R3 (`NumMentions >= 2`), accepted at C-06, was removed in December 2026. No rule reads `NumMentions` any more;
`num_mentions` stays in `stg_gdelt_event` and `fact_gdelt_event` as a measure. The numbering of R4 and R5 is kept.**

- **What `NumMentions` counts:** only the mentions of the event in the 15-minute file where GDELT first saw it, not its
  later coverage. The threshold therefore dropped events that were simply first seen in one article.
- **The dropped events were not noisier.** On hand-labelled events of 4 days (23 Jan, 10 Feb, 24 Feb, 26 May 2025),
  judged on their article URL and actors, 48 % of 50 events dropped by R3 were relevant against 37 % of 161 kept events;
  on France–host pairs, 72 % of 39 against 60 % of 134.
- **Effect on volume:** +35 % of events on those 4 days (41,498 → 56,091); on 10 Feb 2025, 9,201 → 11,027 (+19.8 %).
- **Root events:** `is_root_event` stays in `stg_gdelt_event` for the P2-04 sensitivity variant (`IsRootEvent = 1` halves
  the volume and shifts tone by +0.48 on the spike week [9]).

## R4 — Deduplication

**Accepted: one row per (`Day`, `Actor1CountryCode`, `Actor2CountryCode`, `EventCode`, `SOURCEURL`), keeping the first
reported (`DATEADDED`, then lowest `GlobalEventID`). Exact `GlobalEventID` uniqueness stays a quality check.**

| Key on state pairs | Events kept | Share | Avg tone after | Source |
| --- | ---: | ---: | ---: | --- |
| `GlobalEventID` (exact) | 140,292 | 100 % | −1.94 | [9] |
| **day + directed pair + `EventCode` + URL** | **81,466** | **58.1 %** | **−1.95** | [9] |
| day + undirected pair + `EventRootCode` + URL | 61,540 | 43.9 % | −2.25 | [9] |
| day + directed pair + `EventCode`, no URL | 50,676 | 36.1 % | −1.52 | [9] |

- **Exact duplicates:** 0 in the week [6]. The contract's check stays, as a guard.
- **Recommended key:** GDELT codes the same action in the same article several times, once per actor sub-code (`USAGOV`,
  `USAMIL`…). At country level those rows are one event. Removing them leaves the tone unchanged (−1.94 → −1.95), the
  sign that they are copies.
- **Undirected + root code** also merges different actions (A threatens B and B accuses A) and shifts tone by −0.31.
- **No URL** merges different articles about the same action. How many outlets cover an event is real signal, and the
  key shifts tone by +0.42, so it removes information, not duplicates. The 66.5 % "near duplicates" of the profiling [6]
  come from this key.

## R5 — Non-state actors

**Accepted: drop an event when any of the six actor type codes (`Actor1Type1Code`…`Actor2Type3Code`) is non-state.
Actors without any type code are kept. Applied before R4.**

R1 keeps any event between two different country codes, but GDELT gives an actor the country it belongs to, whatever
the actor is: an armed group outside the army is coded `TURUAF` (Turkey), Microsoft `MNCUSA` (United States). Those
events then count as relations between the two states.

| Type codes dropped | Meaning |
| --- | --- |
| `REB`, `INS`, `SEP`, `UAF` | Armed groups: rebels, insurgents, separatists, unaligned armed forces |
| `OPP`, `CVL`, `CRM`, `REF`, `SET`, `ELI` | Opposition, civilians, criminals, refugees, settlers, elites (former officials, celebrities) |
| `BUS`, `MNC`, `MED`, `EDU`, `LAB`, `AGR` | Companies, multinationals, media, education, labour, agriculture |
| `NGO`, `NGM`, `HLH`, `HRI`, `ENV`, `DEV`, `REL`, `AMN`, `IRC`, `GRP` | NGOs and civil society |

State types (`GOV`, `MIL`, `LEG`, `JUD`, `COP`, `SPY`) and the modifiers `MOD`/`RAD` are kept.

| Effect on 10 Feb 2025 (R5 on top of R1, R2, R4) | Before | After |
| --- | ---: | ---: |
| Events | 12,585 | 11,020 (−12.4 %) |
| Mean tone | −1.87 | −1.73 |
| Cooperative share | 77.3 % | 77.5 % |
| FRA–IND (day of the visit) | 31 | 30 |
| ISR–PSE | 1,104 | 699 |

- **Most dropped types:** `REB` 433, `MED` 314, `MNC` 202, `ELI` 159, `CVL` 119 actor slots. `GOV` also appears among
  dropped events (359 slots): a government facing a non-state actor of another country.
- **Untyped actors stay** (75.1 % of R1, R2, R4 events have no type on either side): nothing says they are not the state.
- **Before R4:** a non-state row reported first in the same article would otherwise make the state row a copy and drop
  it. Applied in this order, the staging SQL keeps 11,027 events on 10 Feb 2025 (seven more than R5 run after R4).
- **De facto governments typed as armed groups are dropped:** GDELT codes the Taliban `AFGINSTAL` (type `INS`), so
  R5 drops meetings with the de facto government of Afghanistan (for example a Norwegian diplomat meeting Taliban
  officials).
- **Tests:** unit cases in `test_staging_gdelt.py` (type in position 1, 2 and 3; non-state row reported before a state
  row of the same article); two real lines of 10 Feb 2025 in the regression set (`TURUAF`–USA, `MNCUSA`–POL).

## Context columns kept in `stg_gdelt_event`

`stg_gdelt_event` also carries columns that no rule reads yet, so that stricter variants can be measured without
reloading the raw files: `actor1_code`/`actor2_code` (full CAMEO actor code), `actor1_name`/`actor2_name`, the first two
type codes of each actor, `event_base_code`, `num_sources`, `num_articles`, `action_geo_type` and
`action_geo_country_code` (FIPS 10-4: map it through `dim_country.fips_code`). `fact_gdelt_event` and the views select
their columns explicitly and do not carry them.

## Decisions and follow-ups

- [x] R1: state pairs only, region codes and IGOs out, no geo fallback until the P3-07 check
- [x] R2: `Day` as reference date inside the study period, 30-day reporting limit
- [x] R3 removed: `NumMentions` only covers the first 15 minutes; `is_root_event` kept in `stg_gdelt_event` for the P2-04 sensitivity variant
- [x] R4: dedup key (day, directed pair, `EventCode`, URL), first reported kept
- [x] R5: no actor typed non-state, applied before R4
- [x] Context columns kept in `stg_gdelt_event`
- [ ] Ask P1 to extend ingestion to 14/08/2025 (P1-09)
- [ ] Propose to P4 the `fact_gdelt_event` contract change: out-of-period events filtered, not quarantined
- [ ] Geo fallback: hand-check 50 rescued events once P3-07 delivers the FIPS mapping
