INSERT INTO mrt_ads_daily
(day, marketplace, account_id, campaign_id, impressions, clicks, cost, orders, revenue,
 acos, romi, updated_at, cost_cash_rub, cost_bonuses, bonus_accrued, bonus_compensated, promo_type,
 business_id, shop_id, attribution_level, attribution_type, calculated_cost, cart_additions,
 joint_promo_discount)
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
  any(a.promo_type) AS promo_type,
  any(a.business_id) AS business_id,
  any(a.shop_id) AS shop_id,
  any(a.attribution_level) AS attribution_level,
  any(a.attribution_type) AS attribution_type,
  sum(a.calculated_cost) AS calculated_cost,
  sum(a.cart_additions) AS cart_additions,
  sum(a.joint_promo_discount) AS joint_promo_discount
FROM stg_ads_daily a FINAL
WHERE a.day >= toDate(now(), 'Europe/Moscow') - %(days)s
GROUP BY a.day, a.marketplace, a.account_id, a.campaign_id
