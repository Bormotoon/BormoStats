-- Rollback 0055_ym_sync_and_ads_bonuses.sql

DROP TABLE IF EXISTS sys_sync_settings;

ALTER TABLE mrt_ads_daily
  DROP COLUMN IF EXISTS promo_type,
  DROP COLUMN IF EXISTS bonus_compensated,
  DROP COLUMN IF EXISTS bonus_accrued,
  DROP COLUMN IF EXISTS cost_bonuses,
  DROP COLUMN IF EXISTS cost_cash_rub;

ALTER TABLE stg_ads_daily
  DROP COLUMN IF EXISTS promo_type,
  DROP COLUMN IF EXISTS bonus_compensated,
  DROP COLUMN IF EXISTS bonus_accrued,
  DROP COLUMN IF EXISTS cost_bonuses,
  DROP COLUMN IF EXISTS cost_cash_rub;

ALTER TABLE raw_ym_ads
  DROP COLUMN IF EXISTS order_id,
  DROP COLUMN IF EXISTS promo_type,
  DROP COLUMN IF EXISTS bonus_compensated,
  DROP COLUMN IF EXISTS bonus_accrued,
  DROP COLUMN IF EXISTS cost_bonuses,
  DROP COLUMN IF EXISTS cost_cash_rub;
