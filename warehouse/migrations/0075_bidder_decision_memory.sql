-- Explainable bidder decision audit trail (180-day TTL).

CREATE TABLE IF NOT EXISTS fct_bidder_decisions
(
    decision_id String,
    run_id String,
    organization_id LowCardinality(String),
    marketplace LowCardinality(String),
    account_id LowCardinality(String),
    campaign_id String,
    product_id String DEFAULT '',
    cluster_id String DEFAULT '',
    rule_id String,
    strategy LowCardinality(String),
    action_type LowCardinality(String),
    before_bid Nullable(Float64) DEFAULT NULL,
    after_bid Nullable(Float64) DEFAULT NULL,
    resolve_cpo_rub Nullable(Float64) DEFAULT NULL,
    estimated_ctr Nullable(Float64) DEFAULT NULL,
    estimated_cr Nullable(Float64) DEFAULT NULL,
    window_days_used UInt16 DEFAULT 0,
    maturity_tier LowCardinality(String) DEFAULT 'GAP',
    reason_code LowCardinality(String),
    reason_human String,
    metrics_snapshot_json String DEFAULT '{}',
    dry_run UInt8 DEFAULT 1,
    status LowCardinality(String),
    created_at DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(created_at)
ORDER BY (organization_id, created_at, decision_id)
TTL created_at + INTERVAL 180 DAY;
