-- stg_gdelt_raw -> stg_gdelt_event: R1-R6, including non-state exclusion and explicit state actors.
-- Options, numbers and effect on volume: warehouse/profiling/gdelt_rules.md.
-- Context columns are kept for analysis and audit without reloading the raw files.

CREATE OR REPLACE TABLE stg_gdelt_event AS
WITH typed AS (
    SELECT *,
           strptime(Day::VARCHAR, '%Y%m%d')::DATE              AS event_date,
           strptime(DATEADDED::VARCHAR, '%Y%m%d%H%M%S')        AS date_added
    FROM stg_gdelt_raw
),
kept AS (
    SELECT *
    FROM typed
    -- R1: two different states. CAMEO region and city codes (first 28 rows of DB/CAMEO.country.txt) are not states.
    WHERE Actor1CountryCode IS NOT NULL
      AND Actor2CountryCode IS NOT NULL
      AND Actor1CountryCode <> Actor2CountryCode
      AND Actor1CountryCode NOT IN ('WSB', 'BAG', 'GZS', 'AFR', 'ASA', 'BLK', 'CRB', 'CAU', 'CFR', 'CAS', 'CEU', 'EIN', 'EAF', 'EEU',
                                    'EUR', 'LAM', 'MEA', 'MDT', 'NAF', 'NMR', 'PGS', 'SCN', 'SAM', 'SAS', 'SEA', 'SAF', 'WAF', 'WST',
                                    'ANT', 'ALA', 'GUF', 'GLP', 'MTQ', 'NFK')
      AND Actor2CountryCode NOT IN ('WSB', 'BAG', 'GZS', 'AFR', 'ASA', 'BLK', 'CRB', 'CAU', 'CFR', 'CAS', 'CEU', 'EIN', 'EAF', 'EEU',
                                    'EUR', 'LAM', 'MEA', 'MDT', 'NAF', 'NMR', 'PGS', 'SCN', 'SAM', 'SAS', 'SEA', 'SAF', 'WAF', 'WST',
                                    'ANT', 'ALA', 'GUF', 'GLP', 'MTQ', 'NFK')
      -- R2: reference date = Day; inside the study period (visit windows, ±15 days around Jan-Jun 2025);
      AND event_date BETWEEN DATE '2024-12-17' AND DATE '2025-07-15'
      AND date_diff('day', event_date, date_added::DATE) BETWEEN 0 AND 30 -- Only events reported after they happened are kept; the 30-day limit is arbitrary.
      -- R3: noise filter.
      AND NumMentions >= 2
      -- R5: no actor identified as non-state. A country code is not the state: an armed group outside the army
      -- (TURUAF) is coded TUR, Microsoft (MNCUSA) USA. Actors without any type (most events) are kept since nothing says they are not the state.
      -- Applied before R4, so that a state row is not dropped as the copy of a non-state row of the same article
      AND NOT list_has_any(
              [Actor1Type1Code, Actor1Type2Code, Actor1Type3Code, Actor2Type1Code, Actor2Type2Code, Actor2Type3Code],
              ['REB', 'INS', 'SEP', 'UAF',                      -- armed groups: rebels, insurgents, separatists, unaligned
               'OPP', 'CVL', 'CRM', 'REF', 'SET', 'ELI',        -- opposition, civilians, criminals, refugees, settlers, elites
               'BUS', 'MNC', 'MED', 'EDU', 'LAB', 'AGR',        -- companies, media, education, labour, agriculture
               'NGO', 'NGM', 'HLH', 'HRI', 'ENV', 'DEV', 'REL', 'AMN', 'IRC', 'GRP'])  -- NGOs and civil society
      -- R6: require positive evidence of a state actor on both sides. Untyped actors are excluded.
      AND list_has_any(
              [Actor1Type1Code, Actor1Type2Code, Actor1Type3Code],
              ['GOV', 'MIL', 'LEG', 'JUD', 'COP', 'SPY'])
      AND list_has_any(
              [Actor2Type1Code, Actor2Type2Code, Actor2Type3Code],
              ['GOV', 'MIL', 'LEG', 'JUD', 'COP', 'SPY'])
)
SELECT GlobalEventID          AS gdelt_event_id,
       event_date,
       date_added,
       Actor1CountryCode      AS actor1_country_code,
       Actor2CountryCode      AS actor2_country_code,
       EventCode              AS event_code,
       EventRootCode          AS event_root_code,
       QuadClass              AS quad_class,
       GoldsteinScale         AS goldstein_scale,
       AvgTone                AS avg_tone,
       NumMentions            AS num_mentions,
       IsRootEvent = 1        AS is_root_event,   -- kept for the P2-04 sensitivity variant
       SOURCEURL              AS source_url,
       source_file,
       -- Context columns kept so that stricter variants (state actors, place of the
       -- action, reposted wire stories) can be measured on stg_gdelt_event without reloading the raw files.
       Actor1Code             AS actor1_code,          -- full CAMEO actor code, e.g. USAGOV, PSEREB
       Actor1Name             AS actor1_name,          -- name as read in the article, e.g. FRANCE, FRENCH, PARIS
       Actor1Type1Code        AS actor1_type1_code,    -- GOV, MIL, REB, BUS, MED...; NULL when GDELT gives none
       Actor1Type2Code        AS actor1_type2_code,
       Actor1Type3Code        AS actor1_type3_code,
       Actor2Code             AS actor2_code,
       Actor2Name             AS actor2_name,
       Actor2Type1Code        AS actor2_type1_code,
       Actor2Type2Code        AS actor2_type2_code,
       Actor2Type3Code        AS actor2_type3_code,
       EventBaseCode          AS event_base_code,
       NumSources             AS num_sources,
       NumArticles            AS num_articles,
       ActionGeo_Type         AS action_geo_type,          -- 1 country, 2-3 US state/city, 4-5 world city/region
       ActionGeo_CountryCode  AS action_geo_country_code   -- FIPS 10-4, not CAMEO: map through dim_country.fips_code
FROM kept
-- R4: one row per action, pair and article; the first reported is kept.
QUALIFY row_number() OVER (
    PARTITION BY Day, Actor1CountryCode, Actor2CountryCode, EventCode, SOURCEURL
    ORDER BY DATEADDED, GlobalEventID
) = 1;
