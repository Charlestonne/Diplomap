-- v_kpi_visit: one row per visit, PRE vs POST indicators computed on v_visit_event.
-- Reading of the measures: warehouse/profiling/gdelt_measures.md (P2-11).
--   tone       = media tone of the articles that reported the events, not the tone of the relationship;
--   goldstein  = mix of event types, not their intensity; a visit mechanically adds cooperative events;
--   coop_share = share of cooperative events (quad class 1-2); same signal as Goldstein, easier to read.
-- The first means are per event. The _w columns weight each event by fact_gdelt_event.weight (square root of the
-- number of outlets that mentioned it): sum(weight * x) / sum(weight). Read them with n_eff and top3_share, which
-- tell how many events the weighted means actually rest on.
-- A window with no event gives NULL means, NULL deltas and NULL n_eff / top3_share.
-- gap_days_* count the days of each window inside a known GDELT outage (ref_source_gap, from
-- ingestion/gdelt_events/downloader.py): no file was published then, so the window is incomplete.

CREATE OR REPLACE VIEW v_kpi_visit AS
WITH e AS (
    SELECT *,
           -- 1 for the most weighted event of its window; ties broken by id so that top3_share is stable.
           row_number() OVER (PARTITION BY visit_key, visit_window ORDER BY weight DESC, gdelt_event_id) AS weight_rank
    FROM v_visit_event
),
w AS (
    SELECT v.visit_key,
           count(e.gdelt_event_id) FILTER (WHERE e.visit_window = 'PRE')        AS n_events_pre,
           count(e.gdelt_event_id) FILTER (WHERE e.visit_window = 'POST')       AS n_events_post,
           avg(e.avg_tone)         FILTER (WHERE e.visit_window = 'PRE')        AS tone_pre,
           avg(e.avg_tone)         FILTER (WHERE e.visit_window = 'POST')       AS tone_post,
           avg(e.goldstein_scale)  FILTER (WHERE e.visit_window = 'PRE')        AS goldstein_pre,
           avg(e.goldstein_scale)  FILTER (WHERE e.visit_window = 'POST')       AS goldstein_post,
           avg(e.is_cooperative::INTEGER) FILTER (WHERE e.visit_window = 'PRE')  AS coop_share_pre,
           avg(e.is_cooperative::INTEGER) FILTER (WHERE e.visit_window = 'POST') AS coop_share_post,
           sum(e.weight)                  FILTER (WHERE e.visit_window = 'PRE')  AS weight_pre,
           sum(e.weight)                  FILTER (WHERE e.visit_window = 'POST') AS weight_post,
           sum(e.weight * e.avg_tone)     FILTER (WHERE e.visit_window = 'PRE')  AS weighted_tone_pre,
           sum(e.weight * e.avg_tone)     FILTER (WHERE e.visit_window = 'POST') AS weighted_tone_post,
           sum(e.weight * e.goldstein_scale) FILTER (WHERE e.visit_window = 'PRE')  AS weighted_goldstein_pre,
           sum(e.weight * e.goldstein_scale) FILTER (WHERE e.visit_window = 'POST') AS weighted_goldstein_post,
           sum(e.weight * e.is_cooperative::INTEGER) FILTER (WHERE e.visit_window = 'PRE')  AS weighted_coop_pre,
           sum(e.weight * e.is_cooperative::INTEGER) FILTER (WHERE e.visit_window = 'POST') AS weighted_coop_post,
           sum(power(e.weight, 2))        FILTER (WHERE e.visit_window = 'PRE')  AS weight_squared_pre,
           sum(power(e.weight, 2))        FILTER (WHERE e.visit_window = 'POST') AS weight_squared_post,
           sum(e.weight) FILTER (WHERE e.visit_window = 'PRE'  AND e.weight_rank <= 3) AS weight_top3_pre,
           sum(e.weight) FILTER (WHERE e.visit_window = 'POST' AND e.weight_rank <= 3) AS weight_top3_post
    FROM fact_visit v
    LEFT JOIN e ON e.visit_key = v.visit_key
    GROUP BY v.visit_key
),
g AS (
    -- Days shared by each window and each gap (0 when they do not meet), summed over the gaps.
    SELECT v.visit_key,
           coalesce(sum(greatest(date_diff('day', greatest(s.first_day, v.pre_window_start),
                                           least(s.last_day, v.pre_window_end)) + 1, 0)), 0)::INTEGER   AS gap_days_pre,
           coalesce(sum(greatest(date_diff('day', greatest(s.first_day, v.post_window_start),
                                           least(s.last_day, v.post_window_end)) + 1, 0)), 0)::INTEGER  AS gap_days_post
    FROM fact_visit v
    LEFT JOIN ref_source_gap s ON TRUE
    GROUP BY v.visit_key
)
SELECT w.visit_key,
       w.n_events_pre,
       w.n_events_post,
       w.coop_share_pre,
       w.coop_share_post,
       w.coop_share_post - w.coop_share_pre                                 AS delta_coop_share,
       w.tone_pre,
       w.tone_post,
       w.tone_post - w.tone_pre                                             AS delta_tone,
       w.goldstein_pre,
       w.goldstein_post,
       w.goldstein_post - w.goldstein_pre                                   AS delta_goldstein,
       -- ponytail: threshold of 10 events proposed in gdelt_measures.md, to revisit on the real visits.
       least(w.n_events_pre, w.n_events_post) < 10                          AS is_low_volume,
       -- Another visit of the same country pair (either direction) whose PRE..POST span meets this one:
       -- some events are attributed to both visits and their effects cannot be separated.
       EXISTS (
           SELECT 1
           FROM fact_visit o
           WHERE o.visit_key <> v.visit_key
             AND least(o.visitor_country_key, o.host_country_key)    = least(v.visitor_country_key, v.host_country_key)
             AND greatest(o.visitor_country_key, o.host_country_key) = greatest(v.visitor_country_key, v.host_country_key)
             AND o.pre_window_start <= v.post_window_end
             AND v.pre_window_start <= o.post_window_end
       )                                                                    AS has_overlap,
       -- Weighted indicators, same order as above.
       w.weighted_coop_pre / w.weight_pre                                   AS coop_share_w_pre,
       w.weighted_coop_post / w.weight_post                                 AS coop_share_w_post,
       w.weighted_coop_post / w.weight_post - w.weighted_coop_pre / w.weight_pre          AS delta_coop_share_w,
       w.weighted_tone_pre / w.weight_pre                                   AS tone_w_pre,
       w.weighted_tone_post / w.weight_post                                 AS tone_w_post,
       w.weighted_tone_post / w.weight_post - w.weighted_tone_pre / w.weight_pre          AS delta_tone_w,
       w.weighted_goldstein_pre / w.weight_pre                              AS goldstein_w_pre,
       w.weighted_goldstein_post / w.weight_post                            AS goldstein_w_post,
       w.weighted_goldstein_post / w.weight_post - w.weighted_goldstein_pre / w.weight_pre AS delta_goldstein_w,
       -- Effective number of events (Kish): (sum of weights)^2 / sum of squared weights. Equals the event count when
       -- all weights are equal, and falls when a few events carry most of the weight.
       power(w.weight_pre, 2) / w.weight_squared_pre                        AS n_eff_pre,
       power(w.weight_post, 2) / w.weight_squared_post                      AS n_eff_post,
       -- Share of the window weight carried by its 3 most weighted events.
       w.weight_top3_pre / w.weight_pre                                     AS top3_share_pre,
       w.weight_top3_post / w.weight_post                                   AS top3_share_post,
       g.gap_days_pre,
       g.gap_days_post,
       g.gap_days_pre + g.gap_days_post > 0                                 AS has_source_gap
FROM w
JOIN fact_visit v ON v.visit_key = w.visit_key
JOIN g ON g.visit_key = w.visit_key;
