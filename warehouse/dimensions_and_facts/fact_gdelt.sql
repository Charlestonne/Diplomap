-- stg_gdelt_event + stg_gdelt_mention + event_relevance + conformed dimensions -> candidate rows for fact_gdelt_event.
-- Missing dimension keys and events without any mention remain NULL so the quality gate can quarantine them
-- with an explicit reason instead of silently dropping the event.

CREATE OR REPLACE TABLE stg_fact_gdelt AS
SELECT e.gdelt_event_id,
       e.event_date                                      AS event_date_key,
       d.date_key                                        AS resolved_date_key,
       c1.country_key                                    AS actor1_country_key,
       c2.country_key                                    AS actor2_country_key,
       t.event_type_key,
       e.source_url,
       e.goldstein_scale,
       e.avg_tone,
       e.num_mentions,
       m.media_count,
       -- Square root: an event covered by more outlets weighs more, but less than in proportion,
       -- so that a few heavily covered events do not carry a whole visit window on their own.
       sqrt(m.media_count)                               AS weight
FROM stg_gdelt_event e
LEFT JOIN (
    -- Distinct outlets that mentioned the event within 30 days (stg_gdelt_mention is already bounded).
    SELECT gdelt_event_id, count(DISTINCT source_name) AS media_count
    FROM stg_gdelt_mention
    GROUP BY gdelt_event_id
) m
       ON m.gdelt_event_id = e.gdelt_event_id
LEFT JOIN dim_date d
       ON d.date_key = e.event_date
LEFT JOIN dim_country c1
       ON c1.cameo_code = e.actor1_country_code
LEFT JOIN dim_country c2
       ON c2.cameo_code = e.actor2_country_code
LEFT JOIN dim_event_type t
       ON t.cameo_code = e.event_code
-- The LLM decision of the event, aggregated over its articles. Events without a decision (no article, or outside every
-- visit window) are kept.
LEFT JOIN event_relevance relevance
       ON relevance.gdelt_event_id = e.gdelt_event_id
WHERE coalesce(relevance.decision, 'keep') <> 'discard';
