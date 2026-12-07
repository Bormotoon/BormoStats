-- Phase 4 & 5: Split YM ads cash vs bonuses and add per-dataset sync schedule settings.

ALTER TABLE raw_ym_ads
  ADD COLUMN IF NOT EXISTS cost_cash_rub Float64 DEFAULT 0,
  ADD COLUMN IF NOT EXISTS cost_bonuses Float64 DEFAULT 0,
  ADD COLUMN IF NOT EXISTS bonus_accrued Float64 DEFAULT 0,
  ADD COLUMN IF NOT EXISTS bonus_compensated Float64 DEFAULT 0,
  ADD COLUMN IF NOT EXISTS promo_type LowCardinality(String) DEFAULT 'boost',
  ADD COLUMN IF NOT EXISTS order_id Nullable(Int64) DEFAULT NULL;

ALTER TABLE stg_ads_daily
  ADD COLUMN IF NOT EXISTS cost_cash_rub Float64 DEFAULT 0,
  ADD COLUMN IF NOT EXISTS cost_bonuses Float64 DEFAULT 0,
  ADD COLUMN IF NOT EXISTS bonus_accrued Float64 DEFAULT 0,
  ADD COLUMN IF NOT EXISTS bonus_compensated Float64 DEFAULT 0,
  ADD COLUMN IF NOT EXISTS promo_type LowCardinality(String) DEFAULT 'boost';

ALTER TABLE mrt_ads_daily
  ADD COLUMN IF NOT EXISTS cost_cash_rub Float64 DEFAULT 0,
  ADD COLUMN IF NOT EXISTS cost_bonuses Float64 DEFAULT 0,
  ADD COLUMN IF NOT EXISTS bonus_accrued Float64 DEFAULT 0,
  ADD COLUMN IF NOT EXISTS bonus_compensated Float64 DEFAULT 0,
  ADD COLUMN IF NOT EXISTS promo_type LowCardinality(String) DEFAULT 'boost';

CREATE TABLE IF NOT EXISTS sys_sync_settings
(
  organization_id String,
  marketplace LowCardinality(String),
  dataset LowCardinality(String),
  enabled UInt8 DEFAULT 1,
  interval_minutes UInt32 DEFAULT 60,
  history_days UInt16 DEFAULT 30,
  overlap_days UInt16 DEFAULT 3,
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (organization_id, marketplace, dataset);
