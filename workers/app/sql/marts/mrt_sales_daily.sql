-- Per Moscow day and product:
--   qty          units sold (returns excluded)
--   revenue      sales at the seller's price (returns excluded)
--   payout       amount due before logistics, net of returns
--   returns_qty  units returned, positive
-- stg_sales holds returns with a negative qty.
INSERT INTO mrt_sales_daily
(day, marketplace, account_id, product_id, fulfillment_model, qty, revenue, buyer_revenue, payout, has_unconfirmed_payout, returns_qty, returns_rub, updated_at)
SELECT
  s.day,
  s.marketplace,
  s.account_id,
  s.product_id,
  s.fulfillment_model,
  sumIf(s.qty, s.is_return = 0) AS qty,
  sumIf(s.price_gross * s.qty, s.is_return = 0) AS revenue,
  if(
    countIf(s.is_return = 0 AND s.buyer_price IS NULL) = 0,
    sumIf(s.buyer_price * s.qty, s.is_return = 0 AND s.buyer_price IS NOT NULL),
    CAST(NULL, 'Nullable(Float64)')
  ) AS buyer_revenue,
  if(
    countIf(s.payout IS NOT NULL) > 0,
    sumIf(s.payout, s.payout IS NOT NULL),
    CAST(NULL, 'Nullable(Float64)')
  ) AS payout,
  toUInt8(countIf(s.payout IS NULL OR position(s.meta_json, '"payout_estimated":true') > 0) > 0) AS has_unconfirmed_payout,
  -sumIf(s.qty, s.is_return = 1) AS returns_qty,
  -sumIf(s.price_gross * s.qty, s.is_return = 1) AS returns_rub,
  now() AS updated_at
FROM stg_sales s FINAL
WHERE s.day >= toDate(now(), 'Europe/Moscow') - %(days)s
GROUP BY s.day, s.marketplace, s.account_id, s.product_id, s.fulfillment_model
