-- Migration 0079: Schema hardening, ReplacingMergeTree version column, TTL, and returns_rub
-- Covers DATA-04, DATA-06, FIN-12, CODE-04.
-- Zero-downtime: EXCHANGE TABLES for mrt_profit_daily preserves existing rows atomically.

-- 1. Add returns_rub to mrt_sales_daily (for net revenue KPIs and net ABC/XYZ)
ALTER TABLE mrt_sales_daily
  ADD COLUMN IF NOT EXISTS returns_rub Float64 DEFAULT 0 AFTER returns_qty;

-- 2. Update v_kpi_sales_30d to expose returns_rub_30d and net_revenue_30d
CREATE OR REPLACE VIEW v_kpi_sales_30d AS
SELECT
  marketplace,
  account_id,
  sum(revenue) AS revenue_30d,
  sum(returns_rub) AS returns_rub_30d,
  greatest(sum(revenue) - sum(returns_rub), 0) AS net_revenue_30d,
  sum(qty) AS qty_30d,
  sum(returns_qty) AS returns_30d
FROM mrt_sales_daily FINAL
WHERE day > toDate(now(), 'Europe/Moscow') - 30
GROUP BY marketplace, account_id;

-- 3. Upgrade mrt_profit_daily to ReplacingMergeTree(updated_at) atomically
CREATE TABLE IF NOT EXISTS mrt_profit_daily_v0079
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
  return_qty UInt32,
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(day)
ORDER BY (day, marketplace, account_id, product_id, fulfillment_model);

INSERT INTO mrt_profit_daily_v0079
(
  day, marketplace, account_id, product_id, fulfillment_model,
  nm_id, ozon_product_id, product_name,
  revenue_rub, payout_rub, cost_price_rub, total_cost_rub,
  profit_rub, margin_pct, quantity, return_qty, updated_at
)
SELECT
  day, marketplace, account_id, product_id, fulfillment_model,
  nm_id, ozon_product_id, product_name,
  revenue_rub, payout_rub, cost_price_rub, total_cost_rub,
  profit_rub, margin_pct, quantity, return_qty, now()
FROM mrt_profit_daily FINAL;

EXCHANGE TABLES mrt_profit_daily AND mrt_profit_daily_v0079;
DROP TABLE IF EXISTS mrt_profit_daily_v0079;

-- 4. TTL retention policies on unbounded raw competitor/SERP tables
ALTER TABLE raw_serp_positions
  MODIFY TTL search_ts + INTERVAL 90 DAY;

ALTER TABLE raw_competitor_prices
  MODIFY TTL snapshot_ts + INTERVAL 180 DAY;

ALTER TABLE raw_competitor_search
  MODIFY TTL snapshot_ts + INTERVAL 90 DAY;

ALTER TABLE raw_competitor_price_tracker
  MODIFY TTL snapshot_ts + INTERVAL 180 DAY;
