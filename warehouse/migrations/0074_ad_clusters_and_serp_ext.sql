-- WB search clusters / normquery stats, unified cluster mart, and SERP organic/ad split.

CREATE TABLE IF NOT EXISTS raw_wb_ad_clusters_daily
(
    ingested_at DateTime DEFAULT now(),
    run_id UUID,
    account_id LowCardinality(String),
    day Date,
    campaign_id String,
    product_id String DEFAULT '',
    cluster_id String,
    norm_query String DEFAULT '',
    impressions UInt64 DEFAULT 0,
    clicks UInt64 DEFAULT 0,
    adds_to_cart UInt64 DEFAULT 0,
    orders UInt64 DEFAULT 0,
    cost Float64 DEFAULT 0,
    revenue Float64 DEFAULT 0,
    avg_pos Float64 DEFAULT 0,
    current_bid Float64 DEFAULT 0,
    status LowCardinality(String) DEFAULT 'active',
    payload String DEFAULT ''
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(day)
ORDER BY (account_id, day, campaign_id, product_id, cluster_id);

CREATE TABLE IF NOT EXISTS mrt_ad_cluster_stats
(
    day Date,
    marketplace LowCardinality(String),
    account_id LowCardinality(String),
    campaign_id String,
    product_id String DEFAULT '',
    cluster_id String,
    norm_query String DEFAULT '',
    impressions UInt64 DEFAULT 0,
    clicks UInt64 DEFAULT 0,
    adds_to_cart UInt64 DEFAULT 0,
    orders UInt64 DEFAULT 0,
    cost_rub Float64 DEFAULT 0,
    revenue_rub Float64 DEFAULT 0,
    ctr_pct Float64 DEFAULT 0,
    cr_pct Float64 DEFAULT 0,
    cpo_rub Nullable(Float64) DEFAULT NULL,
    drr_pct Nullable(Float64) DEFAULT NULL,
    avg_pos Nullable(Float64) DEFAULT NULL,
    current_bid Nullable(Float64) DEFAULT NULL,
    status LowCardinality(String) DEFAULT 'active',
    maturity_tier LowCardinality(String) DEFAULT 'GAP',
    updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(day)
ORDER BY (marketplace, account_id, day, campaign_id, product_id, cluster_id);

ALTER TABLE raw_serp_positions ADD COLUMN IF NOT EXISTS organic_position Nullable(UInt16) DEFAULT NULL;
ALTER TABLE raw_serp_positions ADD COLUMN IF NOT EXISTS ad_position Nullable(UInt16) DEFAULT NULL;
ALTER TABLE raw_serp_positions ADD COLUMN IF NOT EXISTS is_promoted UInt8 DEFAULT 0;
ALTER TABLE raw_serp_positions ADD COLUMN IF NOT EXISTS competitor_positions_json String DEFAULT '';
