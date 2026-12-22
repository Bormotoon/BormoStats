-- Rollback 0079: Revert schema hardening, TTL, and returns_rub

-- 1. Remove TTL policies
ALTER TABLE raw_serp_positions REMOVE TTL;
ALTER TABLE raw_competitor_prices REMOVE TTL;
ALTER TABLE raw_competitor_search REMOVE TTL;
ALTER TABLE raw_competitor_price_tracker REMOVE TTL;

-- 2. Restore mrt_profit_daily without updated_at version column
CREATE TABLE IF NOT EXISTS mrt_profit_daily_rb0079
(
  day Date,
  marketplace LowCardinality(String),
  account_id String,
  product_id String,
  fulfillment_model LowCardinality(String) DEFAULT '',
  nm_id Nullable(UInt64),
  ozon_product_id Nullable(UInt64),
  product_name String,
  revenue_rub Float64,
  payout_rub Float64,
  cost_price_rub Float64,
  total_cost_rub Float64,
  profit_rub Float64,
  margin_pct Float32,
  quantity UInt32,
  return_qty UInt32
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(day)
ORDER BY (day, marketplace, account_id, product_id, fulfillment_model);

INSERT INTO mrt_profit_daily_rb0079
SELECT
  day, marketplace, account_id, product_id, fulfillment_model,
  nm_id, ozon_product_id, product_name,
  revenue_rub, payout_rub, cost_price_rub, total_cost_rub,
  profit_rub, margin_pct, quantity, return_qty
FROM mrt_profit_daily FINAL;

EXCHANGE TABLES mrt_profit_daily AND mrt_profit_daily_rb0079;
DROP TABLE IF EXISTS mrt_profit_daily_rb0079;

-- 3. Restore v_kpi_sales_30d
CREATE OR REPLACE VIEW v_kpi_sales_30d AS
SELECT
  marketplace,
  account_id,
  sum(revenue) AS revenue_30d,
  sum(qty) AS qty_30d,
  sum(returns_qty) AS returns_30d
FROM mrt_sales_daily FINAL
WHERE day > toDate(now(), 'Europe/Moscow') - 30
GROUP BY marketplace, account_id;

-- 4. Drop returns_rub column from mrt_sales_daily
ALTER TABLE mrt_sales_daily
  DROP COLUMN IF EXISTS returns_rub;
