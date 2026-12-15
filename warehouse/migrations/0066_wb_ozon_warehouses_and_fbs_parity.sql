-- Seller warehouse directories for WB and Ozon + fulfillment_model parity across raw/stg stocks.

CREATE TABLE IF NOT EXISTS raw_wb_warehouses
(
    run_id String,
    account_id String,
    warehouse_id Int64,
    office_id Int64,
    name String,
    delivery_type UInt8,
    fulfillment_model LowCardinality(String),
    is_deleting UInt8,
    is_processing UInt8,
    snapshot_ts DateTime,
    payload String
)
ENGINE = ReplacingMergeTree(snapshot_ts)
ORDER BY (account_id, warehouse_id);

CREATE TABLE IF NOT EXISTS raw_ozon_warehouses
(
    run_id String,
    account_id String,
    warehouse_id Int64,
    name String,
    status LowCardinality(String),
    is_rfbs UInt8,
    fulfillment_model LowCardinality(String),
    snapshot_ts DateTime,
    payload String
)
ENGINE = ReplacingMergeTree(snapshot_ts)
ORDER BY (account_id, warehouse_id);

CREATE TABLE IF NOT EXISTS raw_wb_stocks_new
(
    ingested_at DateTime DEFAULT now(),
    run_id UUID,
    account_id LowCardinality(String),
    snapshot_ts DateTime,
    nm_id Nullable(UInt64),
    chrt_id UInt64,
    sku Nullable(String),
    warehouse_id Nullable(Int64),
    amount Int32,
    payload String,
    fulfillment_model LowCardinality(String) DEFAULT ''
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(snapshot_ts)
ORDER BY (account_id, snapshot_ts, chrt_id, warehouse_id)
SETTINGS allow_nullable_key = 1;

INSERT INTO raw_wb_stocks_new
SELECT
    ingested_at,
    run_id,
    account_id,
    snapshot_ts,
    nm_id,
    chrt_id,
    sku,
    toInt64OrNull(toString(warehouse_id)),
    amount,
    payload,
    ''
FROM raw_wb_stocks;

DROP TABLE raw_wb_stocks;
RENAME TABLE raw_wb_stocks_new TO raw_wb_stocks;

ALTER TABLE raw_ozon_stocks
    ADD COLUMN IF NOT EXISTS fulfillment_model LowCardinality(String) DEFAULT '';

ALTER TABLE stg_stocks
    ADD COLUMN IF NOT EXISTS fulfillment_model LowCardinality(String) DEFAULT '';
