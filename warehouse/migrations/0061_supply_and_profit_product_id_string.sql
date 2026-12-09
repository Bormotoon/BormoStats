-- Convert product_id from UInt64 to String in mrt_supply_planning_daily and mrt_profit_daily
-- so alphanumeric marketplace product IDs (e.g. Yandex Market) do not collapse to 0.

CREATE TABLE mrt_supply_planning_daily_new
(
  day Date,
  marketplace LowCardinality(String),
  account_id String,
  product_id String,
  product_name String,
  avg_sales_7d Float64,
  avg_sales_14d Float64,
  avg_sales_30d Float64,
  latest_stock Int32,
  days_until_stockout Float64,
  reorder_qty UInt32,
  is_critical UInt8
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(day)
ORDER BY (day, marketplace, account_id, product_id);

INSERT INTO mrt_supply_planning_daily_new
SELECT
  day,
  marketplace,
  account_id,
  toString(product_id) AS product_id,
  product_name,
  avg_sales_7d,
  avg_sales_14d,
  avg_sales_30d,
  latest_stock,
  days_until_stockout,
  reorder_qty,
  is_critical
FROM mrt_supply_planning_daily;

DROP TABLE mrt_supply_planning_daily;
RENAME TABLE mrt_supply_planning_daily_new TO mrt_supply_planning_daily;

CREATE TABLE mrt_profit_daily_new
(
  day Date,
  marketplace LowCardinality(String),
  account_id String,
  product_id String,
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
ORDER BY (day, marketplace, account_id, product_id);

INSERT INTO mrt_profit_daily_new
SELECT
  day,
  marketplace,
  account_id,
  toString(product_id) AS product_id,
  nm_id,
  ozon_product_id,
  product_name,
  revenue_rub,
  payout_rub,
  cost_price_rub,
  total_cost_rub,
  profit_rub,
  margin_pct,
  quantity,
  return_qty
FROM mrt_profit_daily;

DROP TABLE mrt_profit_daily;
RENAME TABLE mrt_profit_daily_new TO mrt_profit_daily;
