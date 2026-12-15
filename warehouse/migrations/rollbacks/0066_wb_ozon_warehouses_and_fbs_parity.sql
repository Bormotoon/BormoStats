ALTER TABLE stg_stocks
    DROP COLUMN IF EXISTS fulfillment_model;

ALTER TABLE raw_ozon_stocks
    DROP COLUMN IF EXISTS fulfillment_model;

CREATE TABLE IF NOT EXISTS raw_wb_stocks_old
(
    ingested_at DateTime DEFAULT now(),
    run_id UUID,
    account_id LowCardinality(String),
    snapshot_ts DateTime,
    nm_id Nullable(UInt64),
    chrt_id UInt64,
    sku Nullable(String),
    warehouse_id Nullable(UInt64),
    amount Int32,
    payload String
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(snapshot_ts)
ORDER BY (account_id, snapshot_ts, chrt_id);

INSERT INTO raw_wb_stocks_old
SELECT
    ingested_at,
    run_id,
    account_id,
    snapshot_ts,
    nm_id,
    chrt_id,
    sku,
    if(warehouse_id >= 0, toUInt64(warehouse_id), NULL),
    amount,
    payload
FROM raw_wb_stocks;

DROP TABLE raw_wb_stocks;
RENAME TABLE raw_wb_stocks_old TO raw_wb_stocks;

DROP TABLE IF EXISTS raw_ozon_warehouses;
DROP TABLE IF EXISTS raw_wb_warehouses;
