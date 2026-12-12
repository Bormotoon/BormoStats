-- TZ 1.3: Separate YM money vs bonus netting contours and store united-marketplace-services details.

ALTER TABLE raw_ym_finance
    ADD COLUMN IF NOT EXISTS transaction_source LowCardinality(String) DEFAULT '',
    ADD COLUMN IF NOT EXISTS payment_status LowCardinality(String) DEFAULT '',
    ADD COLUMN IF NOT EXISTS bonus_account_year_month String DEFAULT '',
    ADD COLUMN IF NOT EXISTS service_name String DEFAULT '';

CREATE TABLE IF NOT EXISTS raw_ym_netting_bonuses
(
    run_id UUID,
    account_id String,
    transaction_id String,
    event_date Date,
    order_id Nullable(UInt64),
    offer_id String,
    transaction_type LowCardinality(String),
    transaction_source LowCardinality(String),
    payment_status LowCardinality(String),
    bonus_status LowCardinality(String),
    bonus_account_year_month String,
    service_name String,
    amount Float64,
    payload String,
    ingested_at DateTime
)
ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (account_id, event_date, transaction_id);

CREATE TABLE IF NOT EXISTS raw_ym_marketplace_services
(
    run_id UUID,
    account_id String,
    service_row_id String,
    service_sheet LowCardinality(String),
    service_category LowCardinality(String),
    event_date Date,
    order_id Nullable(UInt64),
    offer_id String,
    campaign_id String,
    cost_after_netting Float64,
    netted_bonuses Float64,
    promo_bonuses Float64,
    loyalty_discount Float64,
    cost_before_netting Float64,
    record_type LowCardinality(String),
    payload String,
    ingested_at DateTime
)
ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (account_id, service_sheet, service_row_id);
