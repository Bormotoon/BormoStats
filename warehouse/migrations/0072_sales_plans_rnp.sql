-- Monthly sales plans and competitor benchmarks for operational RNP.

CREATE TABLE IF NOT EXISTS dim_sales_plan
(
  plan_id String,
  organization_id LowCardinality(String),
  marketplace LowCardinality(String),
  account_id LowCardinality(String),
  plan_month Date,
  product_id String,
  offer_id String DEFAULT '',
  group_sku String DEFAULT '',
  plan_margin_rub Float64 DEFAULT 0,
  plan_avg_check_rub Float64 DEFAULT 0,
  plan_buyout_pct Float64 DEFAULT 0,
  plan_margin_pct Float64 DEFAULT 0,
  plan_drr_pct Float64 DEFAULT 0,
  plan_orders_qty UInt64 DEFAULT 0,
  plan_orders_rub Float64 DEFAULT 0,
  plan_revenue_rub Float64 DEFAULT 0,
  plan_ad_spend_rub Float64 DEFAULT 0,
  competitor_ref_url String DEFAULT '',
  competitor_monthly_qty UInt64 DEFAULT 0,
  competitor_avg_check_rub Float64 DEFAULT 0,
  is_deleted UInt8 DEFAULT 0,
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(plan_month)
ORDER BY (organization_id, plan_month, marketplace, account_id, product_id);
