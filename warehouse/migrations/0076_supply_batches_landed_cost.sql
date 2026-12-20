-- Supply batches with landed cost breakdown and organization accounting settings.

CREATE TABLE IF NOT EXISTS dim_supply_batch
(
  batch_id String,
  organization_id LowCardinality(String),
  marketplace LowCardinality(String) DEFAULT '',
  account_id LowCardinality(String) DEFAULT '',
  product_id String DEFAULT '',
  offer_id String,
  size String DEFAULT '',
  batch_date Date,
  stage LowCardinality(String) DEFAULT 'own_warehouse',
  qty_initial Float64 DEFAULT 0,
  qty_remaining Float64 DEFAULT 0,
  purchase_rub Float64 DEFAULT 0,
  inbound_logistics_rub Float64 DEFAULT 0,
  fulfillment_rub Float64 DEFAULT 0,
  packaging_rub Float64 DEFAULT 0,
  other_cost_rub Float64 DEFAULT 0,
  unit_landed_cost_rub Float64 DEFAULT 0,
  source LowCardinality(String) DEFAULT 'manual',
  external_ref String DEFAULT '',
  comment String DEFAULT '',
  is_deleted UInt8 DEFAULT 0,
  created_at DateTime DEFAULT now(),
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(batch_date)
ORDER BY (organization_id, batch_id);

CREATE TABLE IF NOT EXISTS dim_org_accounting_settings
(
  organization_id LowCardinality(String),
  cogs_method LowCardinality(String) DEFAULT 'flat',
  ebitda_multiplier Float64 DEFAULT 2.0,
  headcount UInt32 DEFAULT 1,
  payroll_monthly_rub Float64 DEFAULT 0,
  tax_reserve_rate_pct Float64 DEFAULT 0,
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (organization_id);
