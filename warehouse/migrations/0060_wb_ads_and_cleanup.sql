CREATE TABLE IF NOT EXISTS raw_wb_ads_daily
(
  ingested_at DateTime DEFAULT now(),
  run_id UUID,
  account_id LowCardinality(String),
  day Date,
  campaign_id String,
  impressions UInt64,
  clicks UInt64,
  cost Float64,
  orders UInt64,
  revenue Float64,
  payload String
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(day)
ORDER BY (account_id, day, campaign_id);
