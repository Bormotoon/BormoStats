-- Monthly P&L per account and fulfillment_model from the finance block:
--   Unattributed cabinet expenses and ads (mrt_ads_daily) live strictly under
--   fulfillment_model = '' so they are never duplicated across FBO/FBS/DBS slices.
INSERT INTO mrt_pnl_monthly
(
  month, organization_id, marketplace, account_id, fulfillment_model,
  revenue_rub, commission_rub, logistics_rub, returns_cost_rub, storage_rub, other_costs_rub,
  net_accrued_rub, cogs_rub, gross_profit_rub, ad_cost_rub, additional_expenses_rub,
  operating_profit_rub, ebitda_rub, net_profit_rub, margin_pct, updated_at
)
WITH
  toStartOfMonth(toDate(now(), 'Europe/Moscow') - %(days)s) AS from_month,
  finance AS
  (
    SELECT
      toStartOfMonth(day) AS month,
      marketplace,
      account_id,
      fulfillment_model,
      sum(sales) AS sales,
      sum(returns) AS returns,
      sum(commission + acquiring) AS commission,
      sum(logistics + reverse_logistics + acceptance) AS logistics,
      sum(storage) AS storage,
      sum(penalties + other) AS other,
      sum(net_accrued) AS net_accrued
    FROM mrt_finance_daily FINAL
    WHERE day >= from_month
    GROUP BY month, marketplace, account_id, fulfillment_model
  ),
  cogs AS
  (
    SELECT
      toStartOfMonth(s.day) AS month,
      s.marketplace AS marketplace,
      s.account_id AS account_id,
      s.fulfillment_model AS fulfillment_model,
      sum(s.qty * if(ifNull(oc.cost_price_rub, 0) > 0, oc.cost_price_rub,
        if(da.organization_id = 'default', ifNull(c.cost_price_rub, 0), 0))) AS cogs
    FROM stg_sales AS s FINAL
    LEFT JOIN dim_account AS da FINAL
      ON s.marketplace = da.marketplace
      AND s.account_id = da.account_id
    LEFT JOIN dim_product_cost AS c FINAL
      ON s.marketplace = c.marketplace
      AND s.product_id = toString(c.product_id)
    LEFT JOIN v_offer_cost AS oc
      ON s.marketplace = oc.marketplace
      AND s.account_id = oc.account_id
      AND s.product_id = oc.product_id
    WHERE s.day >= from_month
    GROUP BY month, s.marketplace, s.account_id, s.fulfillment_model
  ),
  ads AS
  (
    SELECT toStartOfMonth(day) AS month, marketplace, account_id, '' AS fulfillment_model, sum(cost) AS cost
    FROM mrt_ads_daily FINAL
    WHERE day >= from_month
    GROUP BY month, marketplace, account_id
  ),
  ym_netting_ads AS
  (
    SELECT
      toStartOfMonth(event_date) AS month,
      'ym' AS marketplace,
      account_id,
      '' AS fulfillment_model,
      sumIf(
        -amount,
        amount < 0
        AND payout = 0
        AND match(
          lowerUTF8(trim(concat(service_type, ' ', transaction_type))),
          'буст.*продаж|продаж.*буст|boost|буст|продвижен'
        )
      ) AS deducted_cost
    FROM raw_ym_finance FINAL
    WHERE event_date >= from_month
    GROUP BY month, account_id
  ),
  ym_service_ads AS
  (
    SELECT
      toStartOfMonth(event_date) AS month,
      'ym' AS marketplace,
      account_id,
      '' AS fulfillment_model,
      sumIf(netted_bonuses, service_sheet = 'boost_impressions' AND netted_bonuses > 0) AS joint_promo_discount
    FROM raw_ym_marketplace_services FINAL
    WHERE event_date >= from_month
    GROUP BY month, account_id
  ),
  keys AS
  (
    SELECT DISTINCT month, marketplace, account_id, fulfillment_model FROM finance
    UNION DISTINCT
    SELECT DISTINCT month, marketplace, account_id, fulfillment_model FROM cogs
    UNION DISTINCT
    SELECT DISTINCT month, marketplace, account_id, fulfillment_model FROM ads
  )
SELECT
  k.month,
  a.organization_id,
  k.marketplace,
  k.account_id,
  k.fulfillment_model,
  ifNull(f.sales, 0) AS revenue_rub,
  -ifNull(f.commission, 0) AS commission_rub,
  -ifNull(f.logistics, 0) AS logistics_rub,
  -ifNull(f.returns, 0) AS returns_cost_rub,
  -ifNull(f.storage, 0) AS storage_rub,
  -ifNull(f.other, 0) AS other_costs_rub,
  ifNull(f.net_accrued, 0) AS net_accrued_rub,
  ifNull(cg.cogs, 0) AS cogs_rub,
  net_accrued_rub - cogs_rub AS gross_profit_rub,
  if(
    k.fulfillment_model = '',
    if(
      k.marketplace = 'ym',
      greatest(ifNull(ad.cost, 0) - ifNull(ya.deducted_cost, 0) - ifNull(ysa.joint_promo_discount, 0), 0),
      ifNull(ad.cost, 0)
    ),
    0
  ) AS ad_cost_rub,
  0 AS additional_expenses_rub,
  gross_profit_rub - ad_cost_rub AS operating_profit_rub,
  operating_profit_rub AS ebitda_rub,
  operating_profit_rub AS net_profit_rub,
  if(revenue_rub - returns_cost_rub > 0,
     gross_profit_rub / (revenue_rub - returns_cost_rub) * 100, 0) AS margin_pct,
  now() AS updated_at
FROM keys AS k
INNER JOIN (SELECT marketplace, account_id, organization_id FROM dim_account FINAL) AS a
  ON k.marketplace = a.marketplace AND k.account_id = a.account_id
LEFT JOIN finance AS f
  ON k.month = f.month AND k.marketplace = f.marketplace AND k.account_id = f.account_id AND k.fulfillment_model = f.fulfillment_model
LEFT JOIN cogs AS cg
  ON k.month = cg.month AND k.marketplace = cg.marketplace AND k.account_id = cg.account_id AND k.fulfillment_model = cg.fulfillment_model
LEFT JOIN ads AS ad
  ON k.month = ad.month AND k.marketplace = ad.marketplace AND k.account_id = ad.account_id AND k.fulfillment_model = ad.fulfillment_model
LEFT JOIN ym_netting_ads AS ya
  ON k.month = ya.month AND k.marketplace = ya.marketplace AND k.account_id = ya.account_id AND k.fulfillment_model = ya.fulfillment_model
LEFT JOIN ym_service_ads AS ysa
  ON k.month = ysa.month AND k.marketplace = ysa.marketplace AND k.account_id = ysa.account_id AND k.fulfillment_model = ysa.fulfillment_model
SETTINGS join_use_nulls = 1
