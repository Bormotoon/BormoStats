INSERT INTO mrt_competitor_keyword_daily
SELECT
    toDate(snapshot_ts, 'Europe/Moscow') AS day,
    marketplace,
    query,
    position,
    argMax(product_id, snapshot_ts) AS product_id,
    argMax(price_rub, snapshot_ts) AS price_rub
FROM raw_competitor_search FINAL
WHERE snapshot_ts >= toDate(now(), 'Europe/Moscow') - 1
GROUP BY day, marketplace, query, position
ORDER BY day, marketplace, query, position
