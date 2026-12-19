INSERT INTO stg_ads_daily
(day, marketplace, account_id, campaign_id, impressions, clicks, cost, orders, revenue,
 cost_cash_rub, cost_bonuses, bonus_accrued, bonus_compensated, promo_type, meta_json, ingested_at,
 business_id, shop_id, attribution_level, attribution_type, calculated_cost, cart_additions,
 joint_promo_discount)
SELECT day, 'ym', account_id, campaign_id, sum(impressions), sum(clicks), sum(cost_cash_rub),
  sum(orders), sum(revenue), sum(cost_cash_rub), sum(cost_bonuses), sum(bonus_accrued),
  sum(bonus_compensated), any(promo_type), '', max(ingested_at),
  any(business_id), any(shop_id), any(attribution_level), any(attribution_type),
  sum(calculated_cost), sum(cart_additions), 0 AS joint_promo_discount
FROM raw_ym_ads FINAL
WHERE day >= toDate(now(), 'Europe/Moscow') - %(days)s
  AND attribution_type IN ('CLICKS', '')
GROUP BY day, account_id, campaign_id;
