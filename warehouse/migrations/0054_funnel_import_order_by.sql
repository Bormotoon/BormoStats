CREATE TABLE IF NOT EXISTS raw_ozon_funnel_import_v2
(
  account_id LowCardinality(String),
  marketplace LowCardinality(String) DEFAULT 'ozon',
  day Date,
  sku String,
  scheme LowCardinality(String),
  offer_id String,
  title String,
  position Float64,
  impressions UInt64,
  search_impressions UInt64,
  clicks UInt64,
  carts UInt64,
  imported_at DateTime64(6, 'UTC') DEFAULT now64(6)
)
ENGINE = ReplacingMergeTree(imported_at)
PARTITION BY toYYYYMM(day)
ORDER BY (marketplace, account_id, day, sku, scheme);

INSERT INTO raw_ozon_funnel_import_v2
SELECT
  account_id,
  marketplace,
  day,
  sku,
  scheme,
  offer_id,
  title,
  position,
  impressions,
  search_impressions,
  clicks,
  carts,
  imported_at
FROM raw_ozon_funnel_import;

EXCHANGE TABLES raw_ozon_funnel_import AND raw_ozon_funnel_import_v2;
DROP TABLE IF EXISTS raw_ozon_funnel_import_v2;
