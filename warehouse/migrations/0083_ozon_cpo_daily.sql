-- One atomic daily snapshot for both official CPO report scopes, including empty days.
CREATE TABLE IF NOT EXISTS raw_ozon_cpo_daily
(
  ingested_at DateTime64(3) DEFAULT now64(3),
  run_id UUID,
  account_id LowCardinality(String),
  day Date,
  row_count UInt32,
  cost Decimal(18, 2),
  payload String
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(day)
ORDER BY (account_id, day);
