-- stg_gdelt_mention_raw -> stg_gdelt_mention: the articles that mention an event kept in stg_gdelt_event.
-- Run after the stg_gdelt_event quality gate, so that mentions of quarantined events are left out too.

CREATE OR REPLACE TABLE stg_gdelt_mention AS
WITH typed AS (
    SELECT m.*,
           e.event_date,
           strptime(m.MentionTimeDate::VARCHAR, '%Y%m%d%H%M%S') AS mention_time
    FROM stg_gdelt_mention_raw AS m
    -- Only the events kept by the rules: mentions of rejected events are ignored.
    JOIN stg_gdelt_event AS e ON e.gdelt_event_id = m.GlobalEventID
)
SELECT GlobalEventID                                     AS gdelt_event_id,
       mention_time,
       date_diff('day', event_date, mention_time::DATE)  AS days_after_event,
       MentionSourceName                                 AS source_name,   -- outlet, e.g. lemonde.fr
       MentionIdentifier                                 AS mention_url,   -- the article
       MentionType                                       AS mention_type,  -- 1 web
       -- How sure GDELT is that the article describes the event (10..100); the highest of the article's sentences.
       max(Confidence) OVER (PARTITION BY GlobalEventID, MentionIdentifier) AS confidence,
       source_file
FROM typed
-- Same bound as R2: seen from the event day to 30 days after it, so that coverage is counted over the same span for every event.
WHERE date_diff('day', event_date, mention_time::DATE) BETWEEN 0 AND 30
-- One row per event and article: an article that mentions the event in several sentences counts once; the first seen is kept.
QUALIFY row_number() OVER (
    PARTITION BY GlobalEventID, MentionIdentifier
    ORDER BY MentionTimeDate, SentenceID
) = 1;
