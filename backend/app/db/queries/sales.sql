WITH names AS (
  SELECT
    marketplace, account_id, product_id,
    anyLast(title) AS name, anyLast(offer_id) AS article, anyLast(image_url) AS image
  FROM dim_product FINAL
  WHERE title IS NOT NULL
  GROUP BY marketplace, account_id, product_id
)
SELECT
  s.day AS day,
  s.marketplace AS marketplace,
  s.account_id AS account_id,
  s.product_id AS product_id,
  s.fulfillment_model AS fulfillment_model,
  any(n.name) AS title,
  any(n.article) AS offer_id,
  any(n.image) AS image_url,
  sum(s.qty) AS qty,
  sum(s.revenue) AS revenue,
  sum(s.returns_qty) AS returns_qty,
  sum(s.returns_rub) AS returns_rub,
  if(
    countIf(s.payout IS NOT NULL) > 0,
    sumIf(s.payout, s.payout IS NOT NULL),
    CAST(NULL, 'Nullable(Float64)')
  ) AS payout,
  toUInt8(max(s.has_unconfirmed_payout) > 0 OR countIf(s.payout IS NULL) > 0) AS has_unconfirmed_payout
FROM mrt_sales_daily AS s FINAL
LEFT JOIN names AS n ON n.marketplace = s.marketplace AND n.account_id = s.account_id AND n.product_id = s.product_id
WHERE s.day BETWEEN %(date_from)s AND %(date_to)s
  AND (%(marketplace)s = '' OR s.marketplace = %(marketplace)s)
  AND (%(account_id)s = '' OR s.account_id = %(account_id)s)
  AND (
    %(fulfillment_model)s = ''
    OR (%(fulfillment_model)s = 'fbo' AND s.fulfillment_model IN ('FBO', 'FBW', 'FBY'))
    OR (%(fulfillment_model)s = 'fbs' AND s.fulfillment_model IN ('FBS'))
    OR (%(fulfillment_model)s = 'dbs' AND s.fulfillment_model IN ('DBS', 'RFBS', 'DBW', 'EXPRESS', 'PICKUP', 'EDBS'))
  )
  AND (s.marketplace, s.account_id) IN (
    SELECT marketplace, account_id FROM dim_account FINAL WHERE organization_id = %(organization_id)s
  )
GROUP BY s.day, s.marketplace, s.account_id, s.product_id, s.fulfillment_model
ORDER BY s.day, revenue DESC, s.fulfillment_model
LIMIT %(limit)s
OFFSET %(offset)s
