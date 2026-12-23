CREATE TABLE IF NOT EXISTS dim_tax_settings
(
  organization_id LowCardinality(String),
  marketplace LowCardinality(String),
  account_id String,
  tax_regime LowCardinality(String) DEFAULT 'usn_income',
  tax_rate_pct Float64 DEFAULT 6.0,
  vat_enabled UInt8 DEFAULT 0,
  vat_rate_pct Float64 DEFAULT 0.0,
  vat_mode LowCardinality(String) DEFAULT 'included',
  min_tax_rate_pct Float64 DEFAULT 1.0,
  enabled UInt8 DEFAULT 1,
  updated_by String DEFAULT '',
  updated_at DateTime DEFAULT now(),
  is_deleted UInt8 DEFAULT 0
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (organization_id, marketplace, account_id);
