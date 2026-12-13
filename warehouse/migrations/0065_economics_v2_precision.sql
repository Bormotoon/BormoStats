-- Economics v2 precision: confirmed zero cost, atomic Ozon accrual snapshots, and snapshot registry.

ALTER TABLE dim_offer_cost
    ADD COLUMN IF NOT EXISTS is_confirmed_zero UInt8 DEFAULT 0;

ALTER TABLE dim_offer_cost_history
    ADD COLUMN IF NOT EXISTS is_confirmed_zero UInt8 DEFAULT 0;

CREATE TABLE IF NOT EXISTS raw_ozon_accrual_snapshots
(
    run_id UUID,
    account_id String,
    snapshot_version String,
    operation_day Date,
    accrual_id String,
    component_key String,
    occurrence_idx UInt32,
    service_group String,
    operation_type String,
    offer_id String,
    sku String,
    quantity Int32,
    qty_contribution Int32,
    amount Decimal(18, 4),
    currency LowCardinality(String),
    order_date Nullable(Date),
    source LowCardinality(String),
    payload String,
    ingested_at DateTime
)
ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (account_id, snapshot_version, operation_day, component_key, occurrence_idx);

CREATE TABLE IF NOT EXISTS sys_snapshot_registry
(
    account_id String,
    source LowCardinality(String),
    period_key String,
    active_snapshot_version String,
    status LowCardinality(String),
    row_count UInt64,
    last_error String,
    synced_at DateTime,
    updated_at DateTime
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (account_id, source, period_key);
