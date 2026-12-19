-- Double ABC (revenue x margin), ROI/GMROI columns on mrt_abc_xyz_analysis and product notes/hypotheses journal.

ALTER TABLE mrt_abc_xyz_analysis ADD COLUMN IF NOT EXISTS margin_60d Float64 DEFAULT 0;
ALTER TABLE mrt_abc_xyz_analysis ADD COLUMN IF NOT EXISTS margin_share_pct Float32 DEFAULT 0;
ALTER TABLE mrt_abc_xyz_analysis ADD COLUMN IF NOT EXISTS margin_cum_share_pct Float32 DEFAULT 0;
ALTER TABLE mrt_abc_xyz_analysis ADD COLUMN IF NOT EXISTS abc_margin_class LowCardinality(String) DEFAULT '';
ALTER TABLE mrt_abc_xyz_analysis ADD COLUMN IF NOT EXISTS stock_qty Float64 DEFAULT 0;
ALTER TABLE mrt_abc_xyz_analysis ADD COLUMN IF NOT EXISTS stock_cost_rub Nullable(Float64) DEFAULT NULL;
ALTER TABLE mrt_abc_xyz_analysis ADD COLUMN IF NOT EXISTS cogs_60d Nullable(Float64) DEFAULT NULL;
ALTER TABLE mrt_abc_xyz_analysis ADD COLUMN IF NOT EXISTS net_profit_60d Nullable(Float64) DEFAULT NULL;
ALTER TABLE mrt_abc_xyz_analysis ADD COLUMN IF NOT EXISTS roi_pct Nullable(Float64) DEFAULT NULL;
ALTER TABLE mrt_abc_xyz_analysis ADD COLUMN IF NOT EXISTS gmroi Nullable(Float64) DEFAULT NULL;
ALTER TABLE mrt_abc_xyz_analysis ADD COLUMN IF NOT EXISTS turnover_days Nullable(Float64) DEFAULT NULL;

CREATE TABLE IF NOT EXISTS dim_product_notes
(
  note_id String,
  organization_id LowCardinality(String),
  marketplace LowCardinality(String),
  account_id LowCardinality(String),
  product_id String,
  offer_id String DEFAULT '',
  note_date Date,
  note_type LowCardinality(String) DEFAULT 'hypothesis',
  title String,
  hypothesis_text String DEFAULT '',
  result_text String DEFAULT '',
  status LowCardinality(String) DEFAULT 'active',
  ab_hold_enabled UInt8 DEFAULT 0,
  ab_start_date Nullable(Date) DEFAULT NULL,
  ab_end_date Nullable(Date) DEFAULT NULL,
  is_deleted UInt8 DEFAULT 0,
  created_by String DEFAULT '',
  created_at DateTime DEFAULT now(),
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (organization_id, note_id);
