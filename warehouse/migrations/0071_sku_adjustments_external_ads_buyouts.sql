-- External ads and self-buyouts adjustments per SKU and date.

CREATE TABLE IF NOT EXISTS dim_sku_adjustment
(
  adjustment_id String,
  organization_id LowCardinality(String),
  marketplace LowCardinality(String),
  account_id LowCardinality(String),
  product_id String,
  offer_id String DEFAULT '',
  size String DEFAULT '',
  event_date Date,
  kind LowCardinality(String),
  channel String DEFAULT '',
  qty Int32 DEFAULT 0,
  unit_buyout_rub Float64 DEFAULT 0,
  extra_cost_rub Float64 DEFAULT 0,
  total_amount_rub Float64 DEFAULT 0,
  comment String DEFAULT '',
  is_deleted UInt8 DEFAULT 0,
  created_by String DEFAULT '',
  created_at DateTime DEFAULT now(),
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (organization_id, adjustment_id);
