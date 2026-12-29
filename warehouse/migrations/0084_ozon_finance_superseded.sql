-- Preserve obsolete versions before refreshing a fully verified API day.
CREATE TABLE IF NOT EXISTS raw_ozon_finance_superseded
(
 ingested_at DateTime,
 run_id UUID,
 account_id LowCardinality(String),
 operation_id String,
 operation_ts DateTime,
 type LowCardinality(String),
 amount Float64,
 currency LowCardinality(String),
 payload String,
 source LowCardinality(String),
 superseded_at DateTime64(3) DEFAULT now64(3),
 replacement_run_id UUID,
 source_day Date,
 balance_proof String
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(source_day)
ORDER BY (account_id, source_day, operation_id, superseded_at);
