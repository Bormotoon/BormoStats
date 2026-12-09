INSERT INTO stg_ads_daily
(
  day,
  marketplace,
  account_id,
  campaign_id,
  impressions,
  clicks,
  cost,
  orders,
  revenue,
  cost_cash_rub,
  cost_bonuses,
  bonus_accrued,
  bonus_compensated,
  promo_type,
  meta_json,
  ingested_at
)
SELECT
  day,
  'ozon' AS marketplace,
  account_id,
  campaign_id,
  impressions,
  clicks,
  cost,
  orders,
  revenue,
  cost AS cost_cash_rub,
  0 AS cost_bonuses,
  0 AS bonus_accrued,
  0 AS bonus_compensated,
  'ozon_performance' AS promo_type,
  payload AS meta_json,
  ingested_at
FROM raw_ozon_ads_daily FINAL
WHERE day >= toDate(now(), 'Europe/Moscow') - %(days)s
