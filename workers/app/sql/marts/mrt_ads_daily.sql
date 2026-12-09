INSERT INTO mrt_ads_daily
(day, marketplace, account_id, campaign_id, impressions, clicks, cost, orders, revenue,
 acos, romi, updated_at, cost_cash_rub, cost_bonuses, bonus_accrued, bonus_compensated, promo_type)
SELECT
  a.day,
  a.marketplace,
  a.account_id,
  a.campaign_id,
  sum(a.impressions) AS impressions,
  sum(a.clicks) AS clicks,
  sum(a.cost) AS cost,
  sum(a.orders) AS orders,
  sum(a.revenue) AS revenue,
  if(sum(a.revenue) = 0, 0, sum(a.cost) / sum(a.revenue)) AS acos,
  if(sum(a.cost) = 0, 0, (sum(a.revenue) - sum(a.cost)) / sum(a.cost)) AS romi,
  now() AS updated_at,
  sum(a.cost_cash_rub) AS cost_cash_rub,
  sum(a.cost_bonuses) AS cost_bonuses,
  sum(a.bonus_accrued) AS bonus_accrued,
  sum(a.bonus_compensated) AS bonus_compensated,
  any(a.promo_type) AS promo_type
FROM stg_ads_daily a FINAL
WHERE a.day >= toDate(now(), 'Europe/Moscow') - %(days)s
GROUP BY a.day, a.marketplace, a.account_id, a.campaign_id
