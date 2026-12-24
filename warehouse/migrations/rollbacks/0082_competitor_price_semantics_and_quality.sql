-- Rollback 0082: Remove competitor price semantics columns and crawl observability tables.

DROP TABLE IF EXISTS raw_competitor_crawl_logs;
DROP TABLE IF EXISTS raw_competitor_crawl_runs;

ALTER TABLE mrt_competitor_daily
    DROP COLUMN IF EXISTS source_tier,
    DROP COLUMN IF EXISTS price_wallet_kind,
    DROP COLUMN IF EXISTS price_wallet_rub;

ALTER TABLE raw_competitor_prices
    DROP COLUMN IF EXISTS source_tier,
    DROP COLUMN IF EXISTS price_wallet_kind,
    DROP COLUMN IF EXISTS price_wallet_rub;
