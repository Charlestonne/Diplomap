-- Draw up to 100 distinct article/country-pair candidates for manual labeling.
-- Run against the current warehouse after stg_gdelt_event has been built and quality-gated.
WITH eligible AS (
    SELECT gdelt_event_id,
           event_date,
           least(actor1_country_code, actor2_country_code) AS country_a,
           greatest(actor1_country_code, actor2_country_code) AS country_b,
           event_code,
           num_sources,
           num_articles,
           source_url,
           lower(trim(source_url)) AS normalized_url
    FROM stg_gdelt_event
    WHERE num_sources = 1
      AND actor1_country_code IS NOT NULL
      AND actor2_country_code IS NOT NULL
      AND source_url IS NOT NULL
      AND trim(source_url) <> ''
),
unique_articles AS (
    SELECT *
    FROM eligible
    QUALIFY row_number() OVER (
        PARTITION BY normalized_url, country_a, country_b
        ORDER BY event_date, gdelt_event_id
    ) = 1
),
ranked AS (
    SELECT *,
           row_number() OVER (
               PARTITION BY country_a, country_b
               ORDER BY md5(normalized_url || '|article-relevance-pilot-v1')
           ) AS pair_rank,
           md5(normalized_url || '|article-relevance-pilot-v1') AS sample_order
    FROM unique_articles
)
SELECT gdelt_event_id,
       event_date,
       country_a,
       country_b,
       event_code,
       num_sources,
       num_articles,
       source_url
FROM ranked
ORDER BY pair_rank, sample_order
LIMIT 100;
