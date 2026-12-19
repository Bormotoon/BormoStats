SELECT
  a.day,
  a.marketplace,
  a.account_id,
  a.campaign_id,
  sum(a.impressions) AS impressions,
  sum(a.clicks) AS clicks,
  sum(a.cost) AS cost,
  sum(if(a.cost_cash_rub = 0 AND a.cost_bonuses = 0 AND a.cost > 0, a.cost, a.cost_cash_rub)) AS cost_cash_rub,
  sum(a.cost_bonuses) AS cost_bonuses,
  sum(a.bonus_accrued) AS bonus_accrued,
  sum(a.bonus_compensated) AS bonus_compensated,
  any(a.promo_type) AS promo_type,
  any(a.attribution_level) AS attribution_level,
  any(a.shop_id) AS shop_id,
  sum(a.calculated_cost) AS calculated_cost,
  sum(a.cart_additions) AS cart_additions,
  sum(a.joint_promo_discount) AS joint_promo_discount,
  sum(a.orders) AS orders,
  sum(a.revenue) AS revenue,
  if(sum(a.revenue) > 0, sum(a.cost) / sum(a.revenue), NULL) AS acos,
  NULL AS romi
FROM mrt_ads_daily AS a FINAL
WHERE a.day BETWEEN %(date_from)s AND %(date_to)s
  AND (%(marketplace)s = '' OR a.marketplace = %(marketplace)s)
  AND (%(account_id)s = '' OR a.account_id = %(account_id)s)
  AND (a.marketplace, a.account_id) IN (
    SELECT marketplace, account_id FROM dim_account FINAL WHERE organization_id = %(organization_id)s
  )
GROUP BY a.day, a.marketplace, a.account_id, a.campaign_id
ORDER BY a.day, a.campaign_id
LIMIT %(limit)s
OFFSET %(offset)s
