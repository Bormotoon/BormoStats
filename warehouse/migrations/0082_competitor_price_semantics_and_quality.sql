-- Migration 0082: Competitor price semantics (wallet/card/pay), source provenance,
-- crawl run statistics, and opt-in crawl logs (WB / Ozon / YM parity).

ALTER TABLE raw_competitor_prices
    ADD COLUMN IF NOT EXISTS price_wallet_rub Nullable(Float64) DEFAULT NULL AFTER price_rub,
    ADD COLUMN IF NOT EXISTS price_wallet_kind LowCardinality(String) DEFAULT '' AFTER price_wallet_rub,
    ADD COLUMN IF NOT EXISTS source_tier LowCardinality(String) DEFAULT 'public_http' AFTER in_stock;

ALTER TABLE mrt_competitor_daily
    ADD COLUMN IF NOT EXISTS price_wallet_rub Nullable(Float64) DEFAULT NULL AFTER price_rub,
    ADD COLUMN IF NOT EXISTS price_wallet_kind LowCardinality(String) DEFAULT '' AFTER price_wallet_rub,
    ADD COLUMN IF NOT EXISTS source_tier LowCardinality(String) DEFAULT 'public_http' AFTER in_stock;

CREATE TABLE IF NOT EXISTS raw_competitor_crawl_runs
(
    run_id String,
    marketplace LowCardinality(String),
    task_name LowCardinality(String),
    source_tier LowCardinality(String),
    started_at DateTime,
    finished_at DateTime,
    duration_ms UInt32,
    requested_count UInt32,
    succeeded_count UInt32,
    failed_count UInt32,
    status LowCardinality(String),
    error_counts_json String,
    warnings_json String,
    ingested_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(started_at)
ORDER BY (marketplace, started_at, run_id)
TTL started_at + INTERVAL 90 DAY;

CREATE TABLE IF NOT EXISTS raw_competitor_crawl_logs
(
    ts DateTime,
    run_id String,
    marketplace LowCardinality(String),
    source_tier LowCardinality(String),
    target_type LowCardinality(String),
    target_id String,
    http_status UInt16,
    outcome LowCardinality(String),
    latency_ms UInt32,
    items_extracted UInt32,
    message String
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(ts)
ORDER BY (marketplace, ts, run_id, target_id)
TTL ts + INTERVAL 30 DAY;
